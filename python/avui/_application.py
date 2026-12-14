"""High-level library Application over the native AVUI runtime."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
import inspect
from threading import get_ident
from types import TracebackType
from typing import TYPE_CHECKING, Literal, TypeVar, overload
from urllib.parse import quote
from uuid import uuid4
import weakref

from avui._bootstrap import BootstrapState, bootstrap_builtins
from avui.dom.view import View
from avui.errors import (
    ArgumentError,
    AvuiError,
    DuplicateIdError,
    LifecycleError,
    WidgetNotFoundError,
)
from avui.widget.widget import Widget

if TYPE_CHECKING:
    from avui.backend.base import Backend
    from avui.commands.registry import CommandContext, CommandRegistry, CommandResult
    from avui.data.binding_engine import BindingEngine
    from avui.data.binding_runtime import Binding
    from avui.data.manager import ProviderManager
    from avui.data.models import JsonValue
    from avui.events.router import EventRouter
    from avui.focus.manager import FocusManager
    from avui.layout.engine import LayoutEngine
    from avui.observability.session import ObservabilitySession
    from avui.render.pipeline import FramePipeline
    from avui.runtime.application import AppState, Application as RuntimeApplication
    from avui.runtime.clock import Clock
    from avui.runtime.diagnostics import RuntimeDiagnostics
    from avui.runtime.event import Event
    from avui.runtime.queue import PostResult
    from avui.runtime.scheduler import TimerFacade
    from avui.runtime.session import RuntimeSession
    from avui.runtime.transition import TransitionEngine
    from avui.runtime.workers import ApplicationWorkers
    from avui.style.engine import StyleEngine
    from avui.style.theme import CompiledTheme
    from avui.tags.index import TagIndex
    from avui.widget.tree import WidgetTree
    from avui.widgets.agent_graph import AgentTaskActionService
    from avui.widgets.dialog import DialogCloseResult, DialogShowHandle
    from avui.widgets.status_surfaces import (
        NotificationCenter,
        NotificationPostResult,
        NotificationSeverity,
    )


W = TypeVar("W", bound=Widget)
R = TypeVar("R")


@dataclass(slots=True)
class _RuntimeOwners:
    backend: Backend
    pipeline: FramePipeline
    layout: LayoutEngine
    tags: TagIndex
    styles: StyleEngine
    focus: FocusManager
    router: EventRouter
    tree: WidgetTree
    session: RuntimeSession


def _validate_application_id(identifier: str | None) -> tuple[str, bool]:
    if identifier is None:
        return f"app-{uuid4().hex}", True
    if (
        not isinstance(identifier, str)
        or not identifier
        or "\x00" in identifier
        or len(identifier.encode("utf-8")) > 256
    ):
        raise ArgumentError(
            "application.identity: id must contain 1..256 non-NUL UTF-8 bytes",
            parameter="id",
            source="avui.Application",
        )
    return identifier, False


def _widget_preorder(root: Widget) -> tuple[Widget, ...]:
    output: list[Widget] = []
    pending = [root]
    while pending:
        current = pending.pop()
        output.append(current)
        pending.extend(reversed(current.children))
    return tuple(output)


# Application notify & dialog facade (WID-058/059) bounds and bookkeeping.
MAX_PENDING_DIALOGS = 8


@dataclass(slots=True)
class _PendingDialogEntry:
    handle: "DialogShowHandle"
    host_id: str
    correlation_id: str
    future: "asyncio.Future[DialogCloseResult] | None"
    on_close: "Callable[[DialogCloseResult], None] | None"


@dataclass(slots=True)
class _ApplicationDialogState:
    pending: list[_PendingDialogEntry] = field(default_factory=list)
    overflow: int = 0
    next_serial: int = 1
    shutdown_hook: int | None = None


class Application:
    """Own a code-constructed AVUI application and its async runtime."""

    def __init__(
        self,
        *,
        id: str | None = None,
        title: str = "",
        backend: Backend | Callable[[], Backend] | None = None,
        clock: Clock | None = None,
        blocking_workers: int = 0,
        blocking_queue_capacity: int = 1024,
        blocking_overflow: Literal["fail-fast", "wait"] = "fail-fast",
        blocking_cancel_grace_ms: int = 2000,
        cpu_workers: int = 0,
        cpu_queue_capacity: int = 16,
        cpu_overflow: Literal["fail-fast", "wait"] = "fail-fast",
        cpu_cancel_grace_ms: int = 2000,
        cpu_payload_limit: int = 16 * 1024 * 1024,
        strict_stdio: bool = False,
        stdio_diagnostic_sink: Callable[[str], None] | None = None,
        observability: "ObservabilitySession | None" = None,
        agent_task_action_service: AgentTaskActionService | None = None,
    ) -> None:
        if not isinstance(title, str):
            raise ArgumentError(
                "Application title must be text",
                parameter="title",
                source="avui.Application",
            )
        identifier, generated = _validate_application_id(id)

        # Construction is the explicit bootstrap boundary. All imports below
        # remain terminal-inert and all registries are application-local.
        from avui.backend.base import Backend
        from avui.commands.registry import (
            CommandExposure,
            CommandRegistry,
            CommandResult,
            CommandStatus,
            HandlerTier,
        )
        from avui.data.manager import ProviderManager
        from avui.data.binding import WidgetBindingRegistry
        from avui.data.binding_engine import BindingEngine
        from avui.data.binding_resolution import BindingContext
        from avui.runtime.application import Application as RuntimeApplication
        from avui.runtime.event import EventEmitter, EventEmitterOrigin
        from avui.runtime.workers import (
            ApplicationWorkers,
            BlockingOverflowPolicy,
            BlockingWorkerConfig,
        )
        from avui.runtime.cpu_workers import CpuOverflowPolicy, CpuWorkerConfig

        if clock is not None:
            try:
                now_ms = clock.now_ms
            except (AttributeError, TypeError) as error:
                raise ArgumentError(
                    "Application clock must implement Clock or be None",
                    parameter="clock",
                    source="avui.Application",
                ) from error
            if type(now_ms) is not int or now_ms < 0:
                raise ArgumentError(
                    "Application clock must expose non-negative integer now_ms",
                    parameter="clock",
                    source="avui.Application",
                )
        if (
            backend is not None
            and not isinstance(backend, Backend)
            and not callable(backend)
        ):
            raise ArgumentError(
                "Application backend must be a Backend, factory, or None",
                parameter="backend",
                source="avui.Application",
            )
        if type(strict_stdio) is not bool:
            raise ArgumentError(
                "Application strict_stdio must be a boolean",
                parameter="strict_stdio",
                source="avui.Application",
            )
        if stdio_diagnostic_sink is not None and not callable(stdio_diagnostic_sink):
            raise ArgumentError(
                "Application stdio diagnostic sink must be callable or None",
                parameter="stdio_diagnostic_sink",
                source="avui.Application",
            )
        from avui.observability.session import ObservabilitySession as _Session

        if observability is not None and not isinstance(
            observability, _Session
        ):
            raise ArgumentError(
                "Application observability must be an ObservabilitySession or None",
                parameter="observability",
                source="avui.Application",
            )

        if agent_task_action_service is not None:
            from avui.widgets.agent_graph import AgentTaskActionService

            if not isinstance(agent_task_action_service, AgentTaskActionService):
                raise ArgumentError(
                    "Application graph actions require an AgentTaskActionService",
                    parameter="agent_task_action_service",
                    source="avui.Application",
                )
        self._agent_task_action_service = agent_task_action_service
        self._id = identifier
        self._id_generated = generated
        self._title = title
        self._backend_source = backend
        self._strict_stdio = strict_stdio
        self._stdio_diagnostic_sink = stdio_diagnostic_sink
        self._stdio_diagnostics: list[str] = []
        self._bootstrap = bootstrap_builtins()
        self._theme = self._bootstrap.default_theme
        self._runtime: RuntimeApplication = RuntimeApplication(identifier, clock)
        try:
            overflow = BlockingOverflowPolicy(blocking_overflow)
        except (TypeError, ValueError) as error:
            raise ArgumentError(
                "Application blocking_overflow must be 'fail-fast' or 'wait'",
                parameter="blocking_overflow",
                source="avui.Application",
            ) from error
        try:
            selected_cpu_overflow = CpuOverflowPolicy(cpu_overflow)
        except (TypeError, ValueError) as error:
            raise ArgumentError(
                "Application cpu_overflow must be 'fail-fast' or 'wait'",
                parameter="cpu_overflow",
                source="avui.Application",
            ) from error
        try:
            blocking_config = BlockingWorkerConfig(
                workers=blocking_workers,
                queue_capacity=blocking_queue_capacity,
                overflow=overflow,
                cancel_grace_ms=blocking_cancel_grace_ms,
            )
        except (TypeError, ValueError) as error:
            raise ArgumentError(
                str(error),
                parameter="blocking_worker_configuration",
                source="avui.Application",
            ) from error
        try:
            cpu_config = CpuWorkerConfig(
                workers=cpu_workers,
                queue_capacity=cpu_queue_capacity,
                overflow=selected_cpu_overflow,
                cancel_grace_ms=cpu_cancel_grace_ms,
                payload_limit=cpu_payload_limit,
            )
        except (TypeError, ValueError) as error:
            raise ArgumentError(
                str(error),
                parameter="cpu_worker_configuration",
                source="avui.Application",
            ) from error
        self.workers: ApplicationWorkers = ApplicationWorkers(
            self._runtime,
            blocking_config,
            cpu_config,
        )
        emitter = EventEmitter(
            self._runtime.next_sequence,
            self._runtime.clock,
            "application:library",
            EventEmitterOrigin.APPLICATION,
        )
        self.commands: CommandRegistry = CommandRegistry(emitter)
        self.providers: ProviderManager = ProviderManager(self._runtime)
        from avui.runtime.diagnostics import (
            InvalidationDiagnostics,
            RuntimeDiagnostics,
        )

        self._observability = observability
        self._diagnostics = RuntimeDiagnostics(
            self._runtime,
            provider_manager=self.providers,
            observability=observability,
            invalidations=InvalidationDiagnostics(),
            application_workers=self.workers,
        )

        async def run_provider_blocking(work: Callable[[], object]) -> object:
            return await self.workers.run_blocking(work)

        self.providers._install_async_blocking_runner(run_provider_blocking)
        self._binding_widgets = WidgetBindingRegistry()
        self._binding_engine: BindingEngine = BindingEngine(
            self._runtime,
            BindingContext(
                providers=self.providers,
                widgets=self._binding_widgets,
            ),
            self._bootstrap.transforms,
        )
        self._binding_widgets_ready = False
        self._next_binding_id = 1
        self._view: View | None = None
        self._timers: TimerFacade | None = None
        self._transitions: TransitionEngine | None = None
        self._owners: _RuntimeOwners | None = None
        self._hooks: list[int] = []
        self._exit_code = 0
        self._pending_stop_reason = ""
        self._running = False
        self._closed = False
        self._context_entered = False

        if not self.commands.register_command("app.quit", "Quit application"):
            raise LifecycleError(
                "application.commands: could not register app.quit",
                code="runtime.application_command_registration",
            )

        def request_quit(_context: CommandContext) -> CommandResult:
            self.stop(reason="app.quit")
            return CommandResult.completed()

        self._quit_handler = self.commands.add_handler(
            "app.quit",
            HandlerTier.APPLICATION,
            identifier,
            None,
            request_quit,
        )

        # Framework-wide Tab/Shift+Tab focus traversal (AVUI-FOC-003).
        def _focus_traverse(forward: bool) -> Callable[[CommandContext], CommandResult]:
            def handler(_context: CommandContext) -> CommandResult:
                owners = getattr(self, "_owners", None)
                if owners is None:
                    return CommandResult(CommandStatus.DISABLED, error="runtime not prepared")
                if forward:
                    moved = owners.focus.focus_next("focus.next")
                else:
                    moved = owners.focus.focus_previous("focus.previous")
                if moved:
                    return CommandResult.completed()
                return CommandResult(CommandStatus.DISABLED, error="no focusable peer")

            return handler

        for name, description, handler in (
            (
                "focus.next",
                "Move focus to the next focusable widget in traversal order",
                _focus_traverse(True),
            ),
            (
                "focus.previous",
                "Move focus to the previous focusable widget in traversal order",
                _focus_traverse(False),
            ),
        ):
            if self.commands.register_command(name, description):
                setattr(
                    self,
                    f"_focus_handler_{name.replace('.', '_')}",
                    self.commands.add_handler(
                        name,
                        HandlerTier.APPLICATION,
                        identifier,
                        None,
                        handler,
                    ),
                )

        # Reversible installed-theme cycling (AVUI-CMD-012): provider-exposed
        # so the operations palette can discover and run them.
        def _theme_cycle(delta: int) -> Callable[[CommandContext], CommandResult]:
            def handler(_context: CommandContext) -> CommandResult:
                return self._cycle_theme(delta)

            return handler

        for name, description, handler in (
            (
                "app.theme_next",
                "Switch to the next installed theme",
                _theme_cycle(1),
            ),
            (
                "app.theme_previous",
                "Switch to the previous installed theme",
                _theme_cycle(-1),
            ),
        ):
            if self.commands.register_command(
                name,
                description,
                exposure=CommandExposure.provider("app"),
            ):
                setattr(
                    self,
                    f"_theme_handler_{name.replace('.', '_')}",
                    self.commands.add_handler(
                        name,
                        HandlerTier.APPLICATION,
                        identifier,
                        None,
                        handler,
                    ),
                )

    @property
    def id(self) -> str:
        return self._id

    @property
    def app_id(self) -> str:
        """Compatibility spelling used by the underlying runtime."""

        return self._id

    @property
    def id_is_generated(self) -> bool:
        return self._id_generated

    @property
    def title(self) -> str:
        return self._title

    @property
    def state(self) -> AppState:
        return self._runtime.state

    @property
    def registries(self) -> BootstrapState:
        return self._bootstrap

    @property
    def view(self) -> View | None:
        return self._view

    @property
    def timers(self) -> TimerFacade:
        """Public scheduling facade (AVUI-RUN-044).

        Handles own scope-bound timers with idempotent cancel, visible
        per-scope overflow, and teardown joins; the facade is bound to the
        application root scope.
        """

        from avui.runtime.scheduler import TimerFacade

        facade = self._timers
        if facade is None:
            facade = TimerFacade(self._runtime.scheduler, self._runtime.root_scope)
            self._timers = facade
        return facade

    @property
    def transitions(self) -> TransitionEngine:
        """Scheduler-driven transition engine (AVUI-RUN-045/046).

        Bounded concurrent transitions over the shared easing corpus, with
        terminal state and completion callbacks at every motion level.
        """

        from avui.runtime.transition import TransitionEngine

        engine = self._transitions
        if engine is None:
            engine = TransitionEngine(self._runtime.scheduler, self._runtime.root_scope)
            self._transitions = engine
        return engine

    @property
    def theme(self) -> CompiledTheme:
        """The current compiled theme, including a choice made before startup."""
        return self._theme

    def set_theme(self, theme: CompiledTheme) -> None:
        """Apply a compiled theme before startup or on the active application loop."""
        from avui.runtime.application import AppState
        from avui.style.theme import CompiledTheme

        if not isinstance(theme, CompiledTheme):
            raise self._argument_error("set_theme", "theme", "Application theme must be a CompiledTheme")
        state = self._runtime.state
        if self._closed or state not in {AppState.CREATED, AppState.STARTING, AppState.RUNNING, AppState.SUSPENDED}:
            raise LifecycleError(
                "application.set_theme: application is closing or closed",
                code="runtime.application_not_configurable",
                context={"application_id": self._id, "state": state.value},
            )
        owners = self._owners
        if owners is not None:
            self._runtime.writer_context.assert_current("application.set_theme")
        if theme is self._theme:
            return
        self._theme = theme
        if owners is not None:
            owners.styles.apply_theme_change(theme)
            owners.session.request_full_repaint()

    def _cycle_theme(self, delta: int) -> CommandResult:
        """Apply the next/previous installed catalog theme (AVUI-CMD-012)."""
        from avui.commands.registry import CommandResult
        from avui.style.theme import builtin_theme_names, load_builtin_theme

        names = builtin_theme_names()
        try:
            index = names.index(self._theme.name)
        except ValueError:
            index = -1
        if index < 0:
            # A non-catalog current theme sits before the catalog: forward
            # enters at the first entry, backward wraps to the last.
            selected = names[0] if delta > 0 else names[-1]
        else:
            selected = names[(index + delta) % len(names)]
        self.set_theme(load_builtin_theme(selected))
        return CommandResult.completed({"theme": selected})

    @property
    def backend(self) -> Backend | None:
        owners = self._owners
        if owners is not None:
            return owners.backend
        from avui.backend.base import Backend

        return (
            self._backend_source if isinstance(self._backend_source, Backend) else None
        )

    @property
    def stdio_diagnostics(self) -> tuple[str, ...]:
        """Return bounded terminal-active standard-stream diagnostics."""

        return tuple(self._stdio_diagnostics)

    @property
    def runtime_diagnostics(self) -> "RuntimeDiagnostics":
        """The schema-versioned runtime diagnostics collector (RUN-041/042)."""

        return self._diagnostics

    # ------------------------------------------------------------------
    # Application notify & dialog facade (WID-058/059)
    # ------------------------------------------------------------------

    @property
    def _dialog_facade(self) -> _ApplicationDialogState:
        state = getattr(self, "_dialog_facade_state", None)
        if state is None:
            state = _ApplicationDialogState()
            self._dialog_facade_state = state
        return state

    @property
    def pending_dialog_count(self) -> int:
        """Dialogs opened through this facade that have not closed yet."""

        state = getattr(self, "_dialog_facade_state", None)
        return 0 if state is None else len(state.pending)

    @property
    def pending_dialog_overflow(self) -> int:
        """Count of dialog opens refused by the pending bound so far."""

        state = getattr(self, "_dialog_facade_state", None)
        return 0 if state is None else state.overflow

    def _on_writer_thread(self) -> bool:
        context = self._runtime.writer_context
        if not context.bound:
            return True
        thread_id = context.thread_id
        return thread_id is None or thread_id == get_ident()

    def _mounted_notification_center(self) -> "NotificationCenter | None":
        from avui.widgets.status_surfaces import NotificationCenter

        view = self._view
        if view is None:
            return None
        return next(
            (
                widget
                for widget in _widget_preorder(view.root)
                if isinstance(widget, NotificationCenter) and widget.mounted
            ),
            None,
        )

    def _notify_on_writer(
        self,
        message: str,
        title: str,
        severity: "NotificationSeverity",
        duration_ms: int | None,
    ) -> "NotificationPostResult":
        from avui.widgets.status_surfaces import NotificationRequest

        center = self._mounted_notification_center()
        if center is None:
            raise AvuiError(
                "application.notify: no mounted NotificationCenter is available",
                code="application.notify.no_center",
                context={"application_id": self._id},
                remediation="Mount a NotificationCenter in the application view.",
                source="avui.Application.notify",
            )
        if not isinstance(message, str):
            raise self._argument_error(
                "notify", "message", "notify message must be text"
            )
        if not isinstance(title, str):
            raise self._argument_error(
                "notify", "title", "notify title must be text"
            )
        if duration_ms is not None and (
            type(duration_ms) is not int or duration_ms < 0
        ):
            raise self._argument_error(
                "notify",
                "duration_ms",
                "notify duration_ms must be None or a non-negative int",
            )
        request = NotificationRequest(
            message,
            severity,
            title=title,
            duration_ms=0 if duration_ms is None else duration_ms,
        )
        return center.post(request)

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: object = None,
        duration_ms: int | None = 5000,
    ) -> "NotificationPostResult | asyncio.Future[NotificationPostResult]":
        """Post a transient notification through the mounted center (WID-058).

        On the UI writer thread this returns the synchronous
        :class:`NotificationPostResult`; from any other thread it hands the
        post to the application loop through the foreign-thread bridge and
        returns the loop Future carrying the result. ``duration_ms=None``
        keeps the notification visible until it is acknowledged.
        """

        from avui.widgets.status_surfaces import NotificationSeverity

        selected = NotificationSeverity.INFO if severity is None else severity
        if not isinstance(selected, NotificationSeverity):
            raise self._argument_error(
                "notify",
                "severity",
                "notify severity must be a NotificationSeverity",
            )
        if self._on_writer_thread():
            return self._notify_on_writer(message, title, selected, duration_ms)
        return self.call_in_loop(
            lambda: self._notify_on_writer(message, title, selected, duration_ms)
        )

    def _validate_dialog_arguments(
        self,
        operation: str,
        title: object,
        body: object,
        actions: object,
        dismiss_policy: object,
        correlation: object,
        on_close: object,
    ) -> None:
        if not isinstance(title, str):
            raise self._argument_error(
                operation, "title", "dialog title must be text"
            )
        if not isinstance(body, str):
            raise self._argument_error(
                operation, "body", "dialog body must be text"
            )
        if not isinstance(actions, (list, tuple)):
            raise self._argument_error(
                operation,
                "actions",
                "dialog actions must be a list or tuple",
            )
        if not isinstance(dismiss_policy, str):
            raise self._argument_error(
                operation,
                "dismiss_policy",
                "dialog dismiss policy must be text",
            )
        if correlation is not None and (
            not isinstance(correlation, str)
            or not correlation
            or "\x00" in correlation
            or len(correlation.encode("utf-8")) > 256
        ):
            raise self._argument_error(
                operation,
                "id",
                "dialog id must contain 1..256 non-NUL UTF-8 bytes",
            )
        if on_close is not None and not callable(on_close):
            raise self._argument_error(
                operation,
                "on_close",
                "dialog on_close must be callable or None",
            )

    def _ensure_dialog_shutdown_hook(self, state: _ApplicationDialogState) -> None:
        if state.shutdown_hook is None:
            state.shutdown_hook = self._runtime.set_step_hook(
                "unmount_tree", self._discard_pending_dialogs
            )

    def _drop_dialog_shutdown_hook(self, state: _ApplicationDialogState) -> None:
        if state.shutdown_hook is not None:
            self._runtime.remove_step_hook(state.shutdown_hook)
            state.shutdown_hook = None

    def _record_dialog_discard(
        self, entry: _PendingDialogEntry, reason: str
    ) -> AvuiError:
        error = AvuiError(
            "application dialog "
            f"{entry.correlation_id!r} result was discarded: {reason}",
            code="application.dialog.result_discarded",
            context={
                "application_id": self._id,
                "correlation_id": entry.correlation_id,
                "host_id": entry.host_id,
                "reason": reason,
            },
            source="avui.Application.show_dialog",
        )
        owners = self._owners
        if owners is not None:
            try:
                owners.tree.diagnose(error.serialize())
            except Exception:
                pass
        return error

    def _resolve_dialog_future(
        self,
        future: "asyncio.Future[DialogCloseResult]",
        result: "DialogCloseResult | None",
        error: AvuiError | None,
    ) -> None:
        def apply() -> None:
            if future.done():
                return
            if error is not None:
                future.set_exception(error)
            else:
                assert result is not None
                future.set_result(result)

        try:
            future.get_loop().call_soon_threadsafe(apply)
        except RuntimeError:
            try:
                apply()
            except Exception:
                pass

    def _retire_pending_slot(
        self, state: _ApplicationDialogState, entry: _PendingDialogEntry
    ) -> None:
        state.pending = [
            candidate for candidate in state.pending if candidate is not entry
        ]
        if not state.pending:
            self._drop_dialog_shutdown_hook(state)

    def _retire_dialog_host(self, entry: _PendingDialogEntry) -> None:
        owners = self._owners
        if owners is None:
            return
        tree = owners.tree

        def cleanup() -> None:
            if tree.find(entry.host_id) is not None:
                tree._retire_framework_owned(entry.host_id)

        dispatching = tree.router is not None and tree.router.dispatch_depth != 0
        if dispatching:
            if not tree.defer_internal(cleanup, f"{entry.host_id}:remove"):
                tree.diagnose(
                    "application dialog host "
                    f"{entry.host_id!r} could not queue removal"
                )
        else:
            cleanup()

    def _diagnose_dialog_callback(self, message: str) -> None:
        owners = self._owners
        if owners is not None:
            try:
                owners.tree.diagnose(message)
            except Exception:
                pass

    def _deliver_pending_result(
        self, correlation_id: str, result: "DialogCloseResult"
    ) -> None:
        state = getattr(self, "_dialog_facade_state", None)
        if state is None:
            return
        entry = next(
            (
                candidate
                for candidate in state.pending
                if candidate.correlation_id == correlation_id
            ),
            None,
        )
        if entry is None:
            return
        self._retire_pending_slot(state, entry)
        if not result.correlation_id:
            from dataclasses import replace

            from avui.widgets.dialog import DialogCloseResult

            result = replace(result, correlation_id=entry.correlation_id)
        entry.handle._deliver(result)
        if entry.on_close is not None:
            entry.handle._mark_consumed()
            try:
                entry.on_close(result)
            except Exception as error:
                self._diagnose_dialog_callback(
                    f"application dialog close callback failed: {error}"
                )
        elif entry.future is not None:
            future = entry.future
            if future.done():
                self._record_dialog_discard(entry, "future-cancelled")
            else:
                entry.handle._mark_consumed()
                self._resolve_dialog_future(future, result, None)
        else:
            self._record_dialog_discard(entry, "unconsumed-handle")
        self._retire_dialog_host(entry)

    def _discard_pending_dialogs(self, _application: "RuntimeApplication") -> None:
        state = getattr(self, "_dialog_facade_state", None)
        if state is None or not state.pending:
            return
        for entry in list(state.pending):
            error = self._record_dialog_discard(entry, "application-shutdown")
            if entry.future is not None and not entry.future.done():
                self._resolve_dialog_future(entry.future, None, error)
            elif entry.on_close is None:
                entry.handle._fail(error)
        state.pending.clear()
        self._drop_dialog_shutdown_hook(state)

    def _open_pending_dialog(
        self,
        title: str,
        body: str,
        actions: "Sequence[Mapping[str, object]]",
        dismiss_policy: str,
        correlation: str | None,
        on_close: "Callable[[DialogCloseResult], None] | None",
        future: "asyncio.Future[DialogCloseResult] | None",
    ) -> "DialogShowHandle":
        from avui.widget.widget import WidgetConfig
        from avui.widgets.dialog import (
            Dialog,
            DialogCloseResult,
            DialogShowHandle,
        )

        state = self._dialog_facade
        if len(state.pending) >= MAX_PENDING_DIALOGS:
            state.overflow += 1
            raise AvuiError(
                "application.show_dialog: pending dialog bound exceeded",
                code="application.dialog.pending_overflow",
                context={
                    "application_id": self._id,
                    "pending": len(state.pending),
                    "bound": MAX_PENDING_DIALOGS,
                },
                remediation="Close or await a pending dialog before opening another.",
                source="avui.Application.show_dialog",
            )
        serial = state.next_serial
        state.next_serial += 1
        owners = self._owners
        view = self._view
        owner = view.root if view is not None else None
        host_id = (
            f"{owner.identifier}/__app_dialog_{serial}"
            if owner is not None
            else f"__app_dialog_{serial}"
        )
        selected_correlation = correlation or f"app-dialog-{serial}"
        handle = DialogShowHandle(selected_correlation)
        entry = _PendingDialogEntry(
            handle, host_id, selected_correlation, future, on_close
        )
        dialog = Dialog(WidgetConfig(host_id))
        dialog.set_title(title)
        dialog.set_body(body)
        dialog.set_modal(True)
        dialog.set_dismiss_policy(dismiss_policy)
        if actions:
            dialog.set_actions(list(actions))
        application_ref = weakref.ref(self)

        def closed(result: "DialogCloseResult") -> None:
            application = application_ref()
            if application is not None:
                application._deliver_pending_result(selected_correlation, result)

        dialog.set_close_callback(closed)
        state.pending.append(entry)
        self._ensure_dialog_shutdown_hook(state)
        failure: Exception | None = None
        if owners is None or owner is None or not owner.mounted:
            failure = LifecycleError(
                "application.show_dialog: the application tree is not mounted",
                code="runtime.application_not_running",
                context={"application_id": self._id},
                source="avui.Application.show_dialog",
            )
        else:
            try:
                owners.tree.mount_owned_overlay_root(owner, dialog)
                return handle
            except Exception as error:
                failure = error
        self._retire_pending_slot(state, entry)
        typed = AvuiError(
            "application.show_dialog: dialog "
            f"{selected_correlation!r} could not be presented: {failure}",
            code="application.dialog.mount_failed",
            context={
                "application_id": self._id,
                "correlation_id": selected_correlation,
                "host_id": host_id,
            },
            source="avui.Application.show_dialog",
        )
        record_owners = self._owners
        if record_owners is not None:
            try:
                record_owners.tree.diagnose(typed.serialize())
            except Exception:
                pass
        handle._fail(typed)
        if on_close is not None:
            try:
                on_close(
                    DialogCloseResult(
                        "failed",
                        None,
                        "",
                        selected_correlation,
                        f"mount-failed: {failure}",
                    )
                )
            except Exception as error:
                self._diagnose_dialog_callback(
                    f"application dialog close callback failed: {error}"
                )
        if future is not None and not future.done():
            self._resolve_dialog_future(future, None, typed)
        return handle

    def show_dialog(
        self,
        title: str,
        *,
        body: str = "",
        actions: Sequence[Mapping[str, object]] = (),
        dismiss_policy: str = "reject",
        id: str | None = None,
        on_close: Callable[["DialogCloseResult"], None] | None = None,
    ) -> "DialogShowHandle":
        """Open a modal dialog without blocking the UI writer (WID-059).

        The returned handle never blocks: poll ``completed`` and take the
        close result with :meth:`DialogShowHandle.consume`, or pass an
        ``on_close`` callback to consume the result as it arrives. The
        call must run on the UI writer thread; use :meth:`show_dialog_async`
        from other threads and tasks.
        """

        self._validate_dialog_arguments(
            "show_dialog", title, body, actions, dismiss_policy, id, on_close
        )
        self._runtime.writer_context.assert_current("application.show_dialog")
        return self._open_pending_dialog(
            title, body, actions, dismiss_policy, id, on_close, None
        )

    async def show_dialog_async(
        self,
        title: str,
        *,
        body: str = "",
        actions: Sequence[Mapping[str, object]] = (),
        dismiss_policy: str = "reject",
        id: str | None = None,
    ) -> "DialogCloseResult":
        """Await a modal dialog's close result from any asyncio task (WID-059).

        The awaiting task's own loop carries the resolution: the dialog
        opens directly on the writer thread when the caller is already
        there, otherwise through the foreign-thread bridge.
        """

        self._validate_dialog_arguments(
            "show_dialog_async", title, body, actions, dismiss_policy, id, None
        )
        caller_loop = asyncio.get_running_loop()
        completed: asyncio.Future[DialogCloseResult] = caller_loop.create_future()
        if self._on_writer_thread():
            self._open_pending_dialog(
                title, body, actions, dismiss_policy, id, None, completed
            )
            return await completed
        opened = self.call_in_loop(
            lambda: self._open_pending_dialog(
                title, body, actions, dismiss_policy, id, None, completed,
            )
        )

        def relay(opened: asyncio.Future["DialogShowHandle"]) -> None:
            if completed.done():
                return
            if opened.cancelled():
                caller_loop.call_soon_threadsafe(completed.cancel)
                return
            error = opened.exception()
            if error is not None:
                caller_loop.call_soon_threadsafe(completed.set_exception, error)

        opened.add_done_callback(relay)
        return await completed

    def _note_widget_invalidation(
        self, invalidation_class: str, widget_id: str
    ) -> None:
        self._diagnostics.note_widget_invalidation(invalidation_class, widget_id)

    def _application_address(self) -> str:
        return f"avui://app/{quote(self._id, safe='-._~')}"

    def _argument_error(
        self,
        operation: str,
        parameter: str,
        message: str,
        *,
        context: dict[str, object] | None = None,
    ) -> ArgumentError:
        return ArgumentError(
            message,
            parameter=parameter,
            context=context,
            address=self._application_address(),
            source=f"avui.Application.{operation}",
        )

    def _record_stdio_diagnostic(self, message: str) -> None:
        if len(self._stdio_diagnostics) < 256:
            self._stdio_diagnostics.append(message)
        sink = self._stdio_diagnostic_sink
        if sink is not None:
            sink(message)

    def _require_configurable(self, operation: str) -> None:
        from avui.runtime.application import AppState

        if self._closed or self._runtime.state is not AppState.CREATED:
            raise LifecycleError(
                f"application.{operation}: application is no longer configurable",
                code="runtime.application_not_configurable",
                context={
                    "application_id": self._id,
                    "state": self._runtime.state.value,
                },
            )

    def set_root(self, root: Widget) -> None:
        """Install the one main View root before startup."""

        self.set_view(View(root, id="main", title=self._title))

    def set_view(self, view: View) -> None:
        self._require_configurable("set_view")
        if not isinstance(view, View):
            raise self._argument_error(
                "set_view", "view", "Application view must be a View"
            )
        if self._view is not None:
            raise LifecycleError(
                "application.set_view: a root View is already installed",
                code="runtime.application_view_already_set",
                context={"application_id": self._id, "view_id": self._view.id},
            )
        if view.owned:
            raise LifecycleError(
                f"application.set_view: View {view.id!r} is already owned",
                code="runtime.view_already_owned",
            )
        claims: dict[str, Widget] = {}
        for widget in _widget_preorder(view.root):
            existing = claims.get(widget.identifier)
            if existing is not None:
                raise DuplicateIdError(
                    f"widget id {widget.identifier!r} appears more than once",
                    context={
                        "application_id": self._id,
                        "view_id": view.id,
                        "duplicate_id": widget.identifier,
                        "existing_type": existing.type_name,
                        "incoming_type": widget.type_name,
                    },
                )
            claims[widget.identifier] = widget
        self._runtime.views.add(view.id)
        view._claim(self)
        self._view = view

    def _find(self, identifier: str) -> Widget | None:
        if not isinstance(identifier, str):
            raise self._argument_error(
                "get", "identifier", "widget identifier must be text"
            )
        owners = self._owners
        if owners is not None:
            mounted = owners.tree.find(identifier)
            if mounted is not None:
                return mounted
        view = self._view
        if view is None:
            return None
        return next(
            (
                widget
                for widget in _widget_preorder(view.root)
                if widget.identifier == identifier
            ),
            None,
        )

    @overload
    def get(self, identifier: str) -> Widget | None: ...

    @overload
    def get(self, identifier: str, expected_type: type[W]) -> W | None: ...

    def get(
        self, identifier: str, expected_type: type[W] | None = None
    ) -> Widget | W | None:
        if expected_type is not None and (
            not isinstance(expected_type, type) or not issubclass(expected_type, Widget)
        ):
            raise self._argument_error(
                "get",
                "expected_type",
                "expected widget type must derive from Widget",
            )
        widget = self._find(identifier)
        if widget is None or (
            expected_type is not None and not isinstance(widget, expected_type)
        ):
            return None
        return widget

    @overload
    def require(self, identifier: str) -> Widget: ...

    @overload
    def require(self, identifier: str, expected_type: type[W]) -> W: ...

    def require(
        self, identifier: str, expected_type: type[W] | None = None
    ) -> Widget | W:
        if expected_type is not None and (
            not isinstance(expected_type, type) or not issubclass(expected_type, Widget)
        ):
            raise self._argument_error(
                "require",
                "expected_type",
                "expected widget type must derive from Widget",
            )
        widget = self._find(identifier)
        if widget is not None and (
            expected_type is None or isinstance(widget, expected_type)
        ):
            return widget
        view = self._view
        candidate_address = self._application_address()
        if view is not None:
            candidate_address += (
                f"/view/{quote(view.id, safe='-._~')}"
                f"/widget/{quote(identifier, safe='-._~')}"
            )
        raise WidgetNotFoundError(
            identifier,
            expected_type=(None if expected_type is None else expected_type.__name__),
            actual_type=None if widget is None else type(widget).__name__,
            address=candidate_address,
        )

    def _prepare_binding_widgets(self) -> None:
        if self._binding_widgets_ready:
            return
        view = self._view
        if view is None:
            raise LifecycleError(
                "application.bind: set_root() or set_view() is required",
                code="runtime.application_root_missing",
                remediation="Install the widget tree before declaring bindings.",
            )
        from avui.data.binding import PropertyAdapter, make_property_adapter
        from avui.widget.property import PropertyAssignStatus
        from avui.widgets.table import Table

        for widget in _widget_preorder(view.root):
            self._binding_widgets.register_widget(widget.id, widget)
            for property_name in widget.properties.property_names:
                property = widget.properties.find(property_name)
                if property is not None:
                    self._binding_widgets.expose(
                        widget.id,
                        property_name,
                        make_property_adapter(property),
                    )
            if isinstance(widget, Table):
                table = widget

                def assign_rows(
                    value: JsonValue, *, target: Table = table
                ) -> PropertyAssignStatus:
                    return (
                        PropertyAssignStatus.CHANGED
                        if target.assign_rows(value)
                        else PropertyAssignStatus.UNCHANGED
                    )

                def current_rows(*, target: Table = table) -> JsonValue:
                    return target.model.value_at("rows")

                def observe_rows(
                    callback: Callable[[], None], *, target: Table = table
                ) -> int:
                    return target.model.subscribe(lambda _model: callback())

                self._binding_widgets.expose(
                    widget.id,
                    "rows",
                    PropertyAdapter(
                        "array",
                        assign_rows,
                        current_rows,
                        observe_rows,
                        table.model.unsubscribe,
                    ),
                )
        self._binding_widgets_ready = True

    def bind(
        self,
        *,
        source: str,
        target: str,
        id: str | None = None,
        transform: Sequence[str] = (),
        stale_after: float | None = None,
    ) -> Binding:
        """Validate and install one bounded live binding before startup."""

        self._require_configurable("bind")
        if not isinstance(source, str) or not source:
            raise self._argument_error(
                "bind", "source", "binding source must be non-empty text"
            )
        if not isinstance(target, str) or not target:
            raise self._argument_error(
                "bind", "target", "binding target must be non-empty text"
            )
        if id is not None and (not isinstance(id, str) or not id):
            raise self._argument_error(
                "bind", "id", "binding id must be non-empty text"
            )
        if isinstance(transform, (str, bytes)) or any(
            not isinstance(item, str) for item in transform
        ):
            raise self._argument_error(
                "bind",
                "transform",
                "binding transform must be a sequence of names",
            )
        from avui.data.binding import BindingDeclaration

        self._prepare_binding_widgets()
        generated = id is None
        if generated:
            while (
                self._binding_engine.lookup(f"binding-{self._next_binding_id}")
                is not None
            ):
                self._next_binding_id += 1
            identifier = f"binding-{self._next_binding_id}"
        else:
            assert id is not None
            identifier = id
        try:
            declaration = BindingDeclaration(
                id=identifier,
                source=source,
                target=target,
                transform=tuple(transform),
                stale_after=stale_after,
            )
        except AvuiError:
            raise
        except (TypeError, ValueError) as error:
            raise self._argument_error(
                "bind",
                "declaration",
                str(error),
                context={"binding_id": identifier},
            ) from error
        binding = self._binding_engine.add(declaration)
        if generated:
            self._next_binding_id += 1
        return binding

    def _resolve_backend(self) -> Backend:
        from avui.backend.base import Backend

        selected = self._backend_source
        if selected is None:
            from avui.config.runtime_host import make_terminal_backend

            return make_terminal_backend(self._runtime)
        candidate = (
            selected()
            if callable(selected) and not isinstance(selected, Backend)
            else selected
        )
        if not isinstance(candidate, Backend):
            raise self._argument_error(
                "run",
                "backend",
                "Application backend factory must return a Backend",
            )
        return candidate

    def _install_runtime_hooks(self, owners: _RuntimeOwners) -> None:
        from avui.focus.manager import ScopeConfig

        view = self._view
        if view is None:
            raise LifecycleError(
                "application.startup: no root View is installed",
                code="runtime.application_root_missing",
            )

        def resolve_theme(_application: RuntimeApplication) -> None:
            capabilities = owners.session.capabilities
            if capabilities is None:
                raise LifecycleError(
                    "application.startup: backend capabilities are unavailable",
                    code="runtime.backend_capabilities_unavailable",
                )
            owners.styles.set_capabilities(capabilities)
            owners.backend.set_title(view.title or self._title)

        def mount_tree(_application: RuntimeApplication) -> None:
            owners.tree.mount_view_root(
                view.root,
                self._runtime.views.lifecycle_scope(view.id),
                (
                    f"avui://app/{quote(self._id, safe='-._~')}"
                    f"/view/{quote(view.id, safe='-._~')}/widget/"
                ),
                active=True,
            )
            self._runtime.views.activate(view.id, "library startup")
            self._runtime.drain(4096)

        async def start_providers(_application: RuntimeApplication) -> None:
            self._binding_engine.synchronize()
            await self.providers.start_all_async()
            self._runtime.drain(4096)

        def establish_focus(_application: RuntimeApplication) -> None:
            owners.focus.push_scope(
                ScopeConfig(view.id, view.root),
                "library startup",
            )

        def first_frame_committed(_application: RuntimeApplication) -> None:
            owners.tree.note_frame_committed()

        async def stop_providers(_application: RuntimeApplication) -> None:
            await self.providers.shutdown_async()

        def unmount_tree(_application: RuntimeApplication) -> None:
            while owners.focus.scope_depth:
                if not owners.focus.pop_scope("application shutdown"):
                    break
            owners.tree.shutdown_unmount_all()

        def enter_event_loop(_application: RuntimeApplication) -> None:
            if self._pending_stop_reason:
                owners.session.request_shutdown(self._pending_stop_reason)

        for name, callback in (
            ("resolve_theme", resolve_theme),
            ("mount_tree", mount_tree),
            ("establish_initial_focus", establish_focus),
            ("commit_first_frame", first_frame_committed),
            ("unmount_tree", unmount_tree),
            ("enter_event_loop", enter_event_loop),
        ):
            self._hooks.append(self._runtime.set_step_hook(name, callback))
        self._hooks.append(
            self._runtime.set_async_step_hook(
                "init_providers_bindings",
                start_providers,
            )
        )
        self._hooks.append(
            self._runtime.set_async_step_hook(
                "cancel_providers_workers",
                stop_providers,
            )
        )

    def _prepare(self) -> _RuntimeOwners:
        if self._owners is not None:
            return self._owners
        if self._view is None:
            raise LifecycleError(
                "application.run: set_root() or set_view() is required",
                code="runtime.application_root_missing",
                context={"application_id": self._id},
                remediation="Call app.set_root(widget) before starting the application.",
            )

        from avui.backend.capabilities import CapabilityProfile
        from avui.events.router import EventRouter
        from avui.focus.manager import FocusManager
        from avui.layout.engine import LayoutEngine, LayoutEngineConfig
        from avui.render.pipeline import FramePipeline
        from avui.runtime.event import EventEmitter, EventEmitterOrigin
        from avui.runtime.session import RuntimeSession, RuntimeSessionConfig
        from avui.style.engine import StyleEngine
        from avui.tags.index import TagIndex
        from avui.widget.tree import WidgetTree, WidgetTreeConfig

        backend = self._resolve_backend()
        tags = TagIndex()
        styles = StyleEngine(self._theme, CapabilityProfile())
        pipeline = FramePipeline(backend, self._runtime.clock)
        layout = LayoutEngine(LayoutEngineConfig(min_size=None))
        emitter = EventEmitter(
            self._runtime.next_sequence,
            self._runtime.clock,
            "application:library-runtime",
            EventEmitterOrigin.APPLICATION,
        )
        focus = FocusManager(emitter)
        router = EventRouter(emitter, self.commands)
        tree: WidgetTree | None = None
        session: RuntimeSession | None = None
        try:
            tree = WidgetTree(
                WidgetTreeConfig(
                    self._runtime.queue,
                    tag_index=tags,
                    style_engine=styles,
                    pipeline=pipeline,
                    layout_engine=layout,
                    parent_scope=self._runtime.views.lifecycle_scope(self._view.id),
                    address_prefix=(
                        f"avui://app/{quote(self._id, safe='-._~')}"
                        f"/view/{quote(self._view.id, safe='-._~')}/widget/"
                    ),
                    scheduler=self._runtime.scheduler,
                    transform_registry=self._bootstrap.transforms,
                    command_registry=self.commands,
                    agent_task_action_service=self._agent_task_action_service,
                    focus_manager=focus,
                    router=router,
                    writer_guard=self._runtime.writer_context.assert_current,
                    widget_workers=self._runtime.widget_workers,
                    provider_manager=self.providers,
                    binding_engine=self._binding_engine,
                    invalidation_sink=self._note_widget_invalidation,
                )
            )
            tree_reference = tree
            pipeline.set_frame_observer(
                lambda _frame: tree_reference.note_frame_committed()
            )
            if self._observability is not None:
                session_frame_sink = self._diagnostics.collect_frame_metrics
            else:
                session_frame_sink = None
            pipeline.set_frame_observer(
                lambda _frame: tree_reference.note_frame_committed()
            )
            application_ref = weakref.ref(self)

            def record_stdio_diagnostic(message: str) -> None:
                application = application_ref()
                if application is not None:
                    application._record_stdio_diagnostic(message)

            session = RuntimeSession(
                self._runtime,
                backend,
                pipeline,
                RuntimeSessionConfig(
                    strict_stdio=self._strict_stdio,
                    stdio_diagnostic_sink=record_stdio_diagnostic,
                ),
            )
            if session_frame_sink is not None:
                session.set_frame_metrics_sink(session_frame_sink)

            def dispatch_event(event: Event) -> None:
                router.dispatch_input(event)

            session.set_event_handler(dispatch_event)
            owners = _RuntimeOwners(
                backend,
                pipeline,
                layout,
                tags,
                styles,
                focus,
                router,
                tree,
                session,
            )
            self._install_runtime_hooks(owners)
        except BaseException as error:
            cleanup: list[BaseException] = []
            if session is not None:
                try:
                    session.close("application preparation failed")
                except BaseException as cleanup_error:
                    cleanup.append(cleanup_error)
            if tree is not None:
                try:
                    tree.close()
                except BaseException as cleanup_error:
                    cleanup.append(cleanup_error)
            if cleanup:
                raise BaseExceptionGroup(
                    "application preparation and cleanup failed",
                    [error, *cleanup],
                ) from error
            raise
        self._owners = owners
        return owners

    def stop(self, exit_code: int = 0, *, reason: str = "application stopped") -> None:
        if type(exit_code) is not int or not 0 <= exit_code <= 255:
            raise self._argument_error(
                "stop",
                "exit_code",
                "application exit code must be an integer in [0, 255]",
            )
        if not isinstance(reason, str) or not reason:
            raise self._argument_error(
                "stop", "reason", "application stop reason must be non-empty text"
            )
        self._exit_code = exit_code
        self._pending_stop_reason = reason
        owners = self._owners
        if owners is not None and self._running:
            owners.session.request_shutdown(reason)

    @overload
    async def suspend_for(self, activity: Callable[[], Awaitable[R]], /) -> R: ...

    @overload
    async def suspend_for(self, activity: Callable[[], R], /) -> R: ...

    async def suspend_for(self, activity: Callable[[], Awaitable[R] | R], /) -> R:
        """Release the active backend for an activity, then reacquire and repaint.

        Call on the application's event loop. Awaitable activities should release
        their terminal resources on cancellation so the application can stop.
        """
        owners = self._owners
        if not self._running or owners is None:
            raise LifecycleError(
                "application.suspend_for: application must be running",
                code="runtime.application_not_running",
            )
        return await owners.session.suspend_for_async(activity)

    def _ui_target_guard(self) -> Callable[[object], bool]:
        application_prefix = f"avui://app/{quote(self._id, safe='-._~')}/"

        def target_is_live(candidate: object) -> bool:
            return (
                isinstance(candidate, Widget)
                and candidate.mounted
                and candidate.address.startswith(application_prefix)
            )

        return target_is_live

    @overload
    def post_to_ui(self, callback: Callable[[], object], /) -> PostResult: ...

    @overload
    def post_to_ui(
        self,
        callback: Callable[[W], object],
        /,
        *,
        target: W,
    ) -> PostResult: ...

    def post_to_ui(
        self,
        callback: Callable[..., object],
        /,
        *,
        target: Widget | None = None,
    ) -> PostResult:
        """Post a synchronous callback from any thread onto the UI writer."""

        if not callable(callback):
            raise self._argument_error(
                "post_to_ui", "callback", "post_to_ui callback must be callable"
            )
        if target is not None and not isinstance(target, Widget):
            raise self._argument_error(
                "post_to_ui",
                "target",
                "post_to_ui target must be a Widget or None",
            )
        bound_target = getattr(callback, "__self__", None)
        selected_target = (
            bound_target
            if target is None
            and inspect.ismethod(callback)
            and isinstance(bound_target, Widget)
            else target
        )
        return self._runtime.foreign_threads.post_to_ui(
            callback,
            target=selected_target,
            target_ready=(None if selected_target is None else self._ui_target_guard()),
        )

    @overload
    def call_in_loop(self, callback: Callable[[], R], /) -> asyncio.Future[R]: ...

    @overload
    def call_in_loop(
        self,
        callback: Callable[[W], R],
        /,
        *,
        target: W,
    ) -> asyncio.Future[R]: ...

    def call_in_loop(
        self,
        callback: Callable[..., R],
        /,
        *,
        target: Widget | None = None,
    ) -> asyncio.Future[R]:
        """Return an application-loop Future for a callback posted by any thread."""

        if not callable(callback):
            raise self._argument_error(
                "call_in_loop", "callback", "call_in_loop callback must be callable"
            )
        if target is not None and not isinstance(target, Widget):
            raise self._argument_error(
                "call_in_loop",
                "target",
                "call_in_loop target must be a Widget or None",
            )
        bound_target = getattr(callback, "__self__", None)
        selected_target = (
            bound_target
            if target is None
            and inspect.ismethod(callback)
            and isinstance(bound_target, Widget)
            else target
        )
        return self._runtime.foreign_threads.call_in_loop(
            callback,
            target=selected_target,
            target_ready=(None if selected_target is None else self._ui_target_guard()),
        )

    def run(self) -> int:
        """Drive a private event loop when the calling thread has none."""

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.run_until_stopped())
        raise LifecycleError(
            "Application.run() cannot be used while an event loop is running",
            code="AVUI-E-LOOP-ACTIVE",
            retry_safe=True,
            context={"application_id": self._id},
            remediation="Use await app.run_until_stopped() inside the host event loop.",
        )

    async def run_until_stopped(self) -> int:
        """Run on the host asyncio loop until shutdown completes."""

        if self._closed:
            raise LifecycleError(
                "application.run: application is closed",
                code="runtime.application_closed",
            )
        if self._running:
            raise LifecycleError(
                "application.run: application is already running",
                code="runtime.application_already_running",
            )
        owners = self._prepare()
        self._running = True
        primary: BaseException | None = None
        try:
            await owners.session.run_async()
        except BaseException as error:
            primary = error
        finally:
            self._running = False
        worker_failure: BaseException | None = None
        try:
            await self.workers.shutdown()
        except BaseException as error:
            worker_failure = error
        cleanup = self._finish_close()
        secondary = ([worker_failure] if worker_failure is not None else []) + cleanup
        if primary is not None and secondary:
            raise BaseExceptionGroup(
                "application runtime and cleanup failed",
                [primary, *secondary],
            ) from primary
        if primary is not None:
            raise primary
        if len(secondary) == 1:
            raise secondary[0]
        if secondary:
            raise BaseExceptionGroup("application cleanup failed", secondary)
        return self._exit_code

    def _finish_close(self) -> list[BaseException]:
        if self._closed:
            return []
        self._closed = True
        errors: list[BaseException] = []
        owners, self._owners = self._owners, None
        if owners is not None:
            try:
                owners.session.close()
            except BaseException as error:
                errors.append(error)
            try:
                owners.tree.close()
            except BaseException as error:
                errors.append(error)
        try:
            self._binding_engine.close()
        except BaseException as error:
            errors.append(error)
        for identifier in tuple(reversed(self._hooks)):
            try:
                self._runtime.remove_step_hook(identifier)
            except BaseException as error:
                errors.append(error)
        self._hooks.clear()
        try:
            self.commands.remove_handler(self._quit_handler)
        except BaseException as error:
            errors.append(error)
        try:
            self.providers.close()
        except BaseException as error:
            errors.append(error)
        try:
            self.workers.close()
        except BaseException as error:
            errors.append(error)
        return errors

    async def __aenter__(self) -> Application:
        if self._closed or self._context_entered:
            raise LifecycleError(
                "application.context: application cannot be entered",
                code="runtime.application_context_invalid",
            )
        self._context_entered = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc_value, traceback
        self._context_entered = False
        if self._running:
            self.stop(reason="application context exited")
            return
        if not self._closed:
            from avui.runtime.application import AppState

            if self._runtime.state is AppState.CREATED:
                self._runtime.run_shutdown("application context exited")
            errors = self._finish_close()
            if len(errors) == 1:
                raise errors[0]
            if errors:
                raise BaseExceptionGroup("application context cleanup failed", errors)


__all__ = ["Application"]

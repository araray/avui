"""High-level library Application over the native AVUI runtime."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
import inspect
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
    from avui.runtime.session import RuntimeSession
    from avui.runtime.workers import ApplicationWorkers
    from avui.style.engine import StyleEngine
    from avui.style.theme import CompiledTheme
    from avui.tags.index import TagIndex
    from avui.widget.tree import WidgetTree
    from avui.widgets.agent_graph import AgentTaskActionService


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

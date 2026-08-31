"""Complete Python declarative runtime host."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote

from avui.backend import (
    AnsiVtConfig,
    Backend,
    CapabilityProfile,
    ColorLevel,
    DiscoveryOptions,
)
from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.data import ProviderFactoryServices
from avui.events import ChannelHub, EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import FramePipeline, PipelineConfig
from avui.runtime import (
    AppState,
    Application,
    Event,
    EventEmitter,
    PostResult,
    RuntimeSession,
)
from avui.style import StyleEngine
from avui.tags import TagIndex
from avui.widget import WidgetTree, WidgetTreeConfig

from .binding_runtime import RuntimeBindingGraph, instantiate_binding_graph
from .command_runtime import (
    RuntimeCommandGraph,
    RuntimeCommandServices,
    instantiate_command_graph,
)
from .construction import ConstructionPlan
from .model_runtime import RuntimeModelGraph, instantiate_model_graph
from .plain_render import PlainRenderError, compile_initial_theme
from .provider_runtime import (
    RuntimeProviderGraph,
    RuntimeProviderServices,
    instantiate_provider_graph,
)
from .source import SourceDocument
from .transform_runtime import RuntimeTransformGraph, instantiate_transform_graph
from .widget_runtime import RuntimeView, RuntimeWidgetForest, instantiate_widget_forest


class RuntimeHostError(RuntimeError):
    """The declarative graph cannot enter or complete a live session."""

    def __init__(
        self,
        object_path: str,
        detail: str,
        *,
        environment_error: bool = False,
    ) -> None:
        message = "config.runtime-host"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.object_path = object_path
        self.environment_error = environment_error


@dataclass(frozen=True, slots=True)
class RuntimeHostConfig:
    view_id: str | None = None
    target_fps: int | None = None
    theme: str | None = None
    force_ascii: bool = False
    colors: str = "auto"
    activate_providers: bool = True
    strict_paint: bool = False

    def __post_init__(self) -> None:
        if self.view_id is not None and not isinstance(self.view_id, str):
            raise TypeError("runtime host view ID must be a string or None")
        if self.target_fps is not None and (
            type(self.target_fps) is not int or not 1 <= self.target_fps <= 120
        ):
            raise ValueError("runtime host target FPS must be in [1, 120]")
        if self.theme is not None and not isinstance(self.theme, str):
            raise TypeError("runtime host theme must be a string or None")
        if type(self.force_ascii) is not bool:
            raise TypeError("runtime host force_ascii must be a boolean")
        if self.colors not in {"auto", "truecolor", "256", "16", "8", "mono"}:
            raise ValueError("runtime host colors has an unknown value")
        if type(self.activate_providers) is not bool:
            raise TypeError("runtime host provider activation must be a boolean")
        if type(self.strict_paint) is not bool:
            raise TypeError("runtime host strict_paint must be a boolean")


def _fail(
    object_path: str,
    detail: str,
    *,
    environment_error: bool = False,
) -> NoReturn:
    raise RuntimeHostError(
        object_path,
        detail,
        environment_error=environment_error,
    )


def _application_value(plan: ConstructionPlan, member: str) -> str:
    application = plan.value.get("application")
    value = application.get(member) if isinstance(application, dict) else None
    if not isinstance(value, str) or not value:
        _fail(f"/application/{member}", "expected a non-empty string")
    return value


def _target_fps(plan: ConstructionPlan, override: int | None) -> int:
    if override is not None:
        return override
    settings = plan.value.get("settings")
    value = settings.get("target_fps", 30) if isinstance(settings, dict) else 30
    if type(value) is not int or not 1 <= value <= 120:
        _fail("/settings/target_fps", "expected an integer in [1, 120]")
    return value


def _selected_view(
    forest: RuntimeWidgetForest, selected: str | None
) -> RuntimeView:
    if not forest.views:
        _fail("/views", "constructed widget forest has no views")
    identifier = forest.views[0].id if selected is None else selected
    view = forest.find_view(identifier)
    if view is None:
        _fail("/runtime/view", f"unknown selected view {identifier!r}")
    if len(view.roots) != 1:
        _fail(
            f"/views/{identifier}/roots",
            "interactive view must contain exactly one root",
        )
    return view


def _color_level(spelling: str) -> ColorLevel | None:
    return {
        "auto": None,
        "truecolor": ColorLevel.TRUECOLOR,
        "256": ColorLevel.COLORS_256,
        "16": ColorLevel.COLORS_16,
        "8": ColorLevel.COLORS_8,
        "mono": ColorLevel.MONO,
    }[spelling]


def make_terminal_backend(
    application: Application,
    colors: str = "auto",
) -> Backend:
    """Create the inert platform terminal backend for one application."""

    if not isinstance(application, Application):
        raise TypeError("terminal backend construction requires an Application")
    config = AnsiVtConfig(
        discovery=DiscoveryOptions(color_level_override=_color_level(colors))
    )
    if os.name == "posix":
        from avui.backend import make_posix_terminal_backend

        return make_posix_terminal_backend(
            config,
            clock=application.clock,
            seq_source=application.next_sequence,
        )
    if os.name == "nt":
        from avui.backend import make_windows_terminal_backend

        return make_windows_terminal_backend(
            config,
            clock=application.clock,
            seq_source=application.next_sequence,
        )
    _fail(
        "/runtime/backend",
        f"interactive terminals are unsupported on platform {os.name!r}",
        environment_error=True,
    )


class DeclarativeRuntimeHost:
    """Own a fully connected declarative graph and terminal session."""

    def __init__(
        self,
        plan: ConstructionPlan,
        document: SourceDocument,
        config_path: Path,
        config: RuntimeHostConfig | None = None,
        backend: Backend | None = None,
    ) -> None:
        if not isinstance(plan, ConstructionPlan):
            raise TypeError("runtime host requires a ConstructionPlan")
        if not isinstance(document, SourceDocument):
            raise TypeError("runtime host requires a SourceDocument")
        if not isinstance(config_path, Path):
            raise TypeError("runtime host config path must be a Path")
        self.plan = plan
        self.document = document
        self.config_path = config_path
        self.config = config or RuntimeHostConfig()
        if not isinstance(self.config, RuntimeHostConfig):
            raise TypeError("runtime host config has the wrong type")
        self.application = Application(_application_value(plan, "id"))
        self.backend = backend or make_terminal_backend(
            self.application, self.config.colors
        )
        if not isinstance(self.backend, Backend):
            raise TypeError("runtime host backend has the wrong type")
        self.diagnostics: list[str] = []
        self._closed = False
        self._hooks: list[int] = []
        self.command_graph: RuntimeCommandGraph | None = None

        self.emitter = EventEmitter(
            self.application.next_sequence,
            self.application.clock,
            "runtime:declarative-host",
        )
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_view_id_provider(lambda: self.view.id)

        self.models: RuntimeModelGraph = instantiate_model_graph(
            plan, self.application
        )
        self.forest: RuntimeWidgetForest = instantiate_widget_forest(
            plan, models=self.models.registry
        )
        self.view = _selected_view(self.forest, self.config.view_id)
        for declared_view in self.forest.views:
            self.application.views.add(declared_view.id)

        self.tags = TagIndex()
        for identifier in self.forest.widget_ids:
            widget = self.forest.find(identifier)
            if widget is None or not self.tags.types.register_type(widget.type_name):
                _fail("/widgets", f"cannot register widget type for {identifier!r}")
        self.transforms: RuntimeTransformGraph = instantiate_transform_graph(plan)
        provider_services = RuntimeProviderServices(
            factories=ProviderFactoryServices(
                channel_hub=ChannelHub(),
                tag_types=self.tags.types,
            )
        )
        self.providers: RuntimeProviderGraph = instantiate_provider_graph(
            plan, self.application, provider_services
        )
        def observe_provider_state(event: Event) -> None:
            self.router.dispatch_direct(event)

        self.providers.manager.set_state_observer(observe_provider_state)
        self.bindings: RuntimeBindingGraph = instantiate_binding_graph(
            plan,
            self.application,
            self.models.registry,
            self.forest,
            self.providers.manager,
            self.transforms.registry,
        )

        try:
            compiled_theme = compile_initial_theme(
                document,
                config_path,
                self.config.theme,
                self.config.force_ascii,
                self.tags,
            )
        except PlainRenderError as error:
            raise RuntimeHostError(
                "/runtime/theme",
                str(error),
                environment_error=error.environment_error,
            ) from error
        self.style_engine = StyleEngine(compiled_theme, CapabilityProfile())
        self.pipeline = FramePipeline(
            self.backend,
            self.application.clock,
            PipelineConfig(
                target_fps=_target_fps(plan, self.config.target_fps),
                strict_paint=self.config.strict_paint,
            ),
        )
        self.layout_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
        view_scope = self.application.views.lifecycle_scope(self.view.id)
        address_prefix = (
            f"avui://app/{quote(self.application.app_id, safe='-._~')}"
            f"/view/{quote(self.view.id, safe='-._~')}/widget/"
        )
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.application.queue,
                tag_index=self.tags,
                style_engine=self.style_engine,
                pipeline=self.pipeline,
                layout_engine=self.layout_engine,
                parent_scope=view_scope,
                address_prefix=address_prefix,
                scheduler=self.application.scheduler,
                transform_registry=self.transforms.registry,
                command_registry=self.commands,
                focus_manager=self.focus,
                router=self.router,
                widget_workers=self.application.widget_workers,
                binding_engine=self.bindings.engine,
                provider_manager=self.providers.manager,
                diagnostic_sink=self.diagnose,
            )
        )
        self._register_application_commands()
        self.session = RuntimeSession(
            self.application,
            self.backend,
            self.pipeline,
        )
        def dispatch_input(event: Event) -> None:
            self.router.dispatch_input(event)

        self.session.set_event_handler(dispatch_input)
        self._install_lifecycle_hooks()

    def diagnose(self, message: str) -> None:
        if isinstance(message, str) and len(self.diagnostics) < 256:
            self.diagnostics.append(message)

    def _register_application_commands(self) -> None:
        for identifier, title in (
            ("app.diagnostics_dump", "Dump diagnostics"),
            ("app.force_quit_confirmation", "Force quit"),
            ("app.interrupt", "Interrupt"),
            ("app.quit", "Quit"),
            ("app.suspend", "Suspend"),
        ):
            if not self.commands.register_command(identifier, title):
                _fail("/runtime/commands", f"cannot register {identifier!r}")

        def request_shutdown(_context: CommandContext) -> CommandResult:
            result = self.session.request_shutdown("command: app.quit")
            if result is PostResult.REJECTED:
                return CommandResult.failed("application shutdown queue is full")
            return CommandResult.completed()

        def dump_diagnostics(_context: CommandContext) -> CommandResult:
            return CommandResult.completed({"diagnostics": list(self.diagnostics)})

        def suspend(_context: CommandContext) -> CommandResult:
            if os.name != "posix":
                return CommandResult.failed("managed suspension is POSIX-only")
            import signal

            self.session.suspend_for(
                lambda: os.kill(os.getpid(), signal.SIGTSTP)
            )
            return CommandResult.completed()

        for identifier in (
            "app.force_quit_confirmation",
            "app.interrupt",
            "app.quit",
        ):
            self.commands.add_handler(
                identifier,
                HandlerTier.APPLICATION,
                "",
                None,
                request_shutdown,
            )
        self.commands.add_handler(
            "app.diagnostics_dump",
            HandlerTier.APPLICATION,
            "",
            None,
            dump_diagnostics,
        )
        self.commands.add_handler(
            "app.suspend",
            HandlerTier.APPLICATION,
            "",
            None,
            suspend,
        )

    def _install_lifecycle_hooks(self) -> None:
        def resolve_theme(_application: Application) -> None:
            capabilities = self.session.capabilities
            if capabilities is None:
                _fail("/runtime/backend", "terminal capabilities are unavailable")
            self.style_engine.set_capabilities(capabilities)
            self.backend.set_title(_application_value(self.plan, "name"))

        def mount_tree(_application: Application) -> None:
            root = self.view.roots[0]
            self.tree.mount_root(root)
            self.application.views.activate(self.view.id, "declarative startup")
            self.application.drain(4096)

        def initialize_services(_application: Application) -> None:
            self.command_graph = instantiate_command_graph(
                self.plan,
                RuntimeCommandServices(
                    self.commands,
                    self.router.keymap,
                    self.forest,
                    self.tags.types,
                    self.diagnose,
                ),
            )
            if self.config.activate_providers:
                self.providers.start()
            self.application.drain(4096)

        def establish_focus(_application: Application) -> None:
            root = self.tree.find(self.view.roots[0].identifier)
            if root is None:
                _fail("/views", "selected root disappeared during mount")
            target = (
                self.tree.find(self.view.focus_entry)
                if self.view.focus_entry is not None
                else None
            )
            self.focus.push_scope(
                ScopeConfig(self.view.id, root, default_target=target),
                "declarative startup",
            )

        def first_frame_committed(_application: Application) -> None:
            self.tree.note_frame_committed()

        def unmount_tree(_application: Application) -> None:
            self.tree.close()

        for name, callback in (
            ("resolve_theme", resolve_theme),
            ("mount_tree", mount_tree),
            ("init_providers_bindings", initialize_services),
            ("establish_initial_focus", establish_focus),
            ("commit_first_frame", first_frame_committed),
            ("unmount_tree", unmount_tree),
        ):
            self._hooks.append(self.application.set_step_hook(name, callback))

    def start(self) -> None:
        self.session.start()

    def run(self) -> None:
        self.session.run()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.session.close()
        finally:
            for identifier in self._hooks:
                self.application.remove_step_hook(identifier)
            self._hooks.clear()
            if self.command_graph is not None:
                self.command_graph.close()
                self.command_graph = None
            self.bindings.close()
            self.providers.close()
            self.tree.close()

    @property
    def running(self) -> bool:
        return self.application.state is AppState.RUNNING

    def __enter__(self) -> DeclarativeRuntimeHost:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


__all__ = [
    "DeclarativeRuntimeHost",
    "RuntimeHostConfig",
    "RuntimeHostError",
    "make_terminal_backend",
]

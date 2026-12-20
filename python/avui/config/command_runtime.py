"""Live declarative command aliases and application keymaps."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, NoReturn

from avui.commands import (
    CommandError,
    CommandExposure,
    CommandRegistry,
    ContextPredicate,
    KeyBinding,
    KeyContext,
    Keymap,
    KeymapLayer,
)
from avui.core import Availability, Enablement, Visibility
from avui.errors import ConfigurationError
from avui.input import parse_key_chord
from avui.style import compile_selector
from avui.tags import (
    DiagnosticSeverity,
    TaggableNode,
    TypeRegistry,
    compile_widget_targeting,
)

from .construction import ConstructionPlan
from .widget_runtime import RuntimeWidgetForest


class CommandConstructionError(ConfigurationError):
    """A declarative alias or keymap cannot form a live route."""

    def __init__(self, command_id: str, object_path: str, detail: str) -> None:
        message = "config.command-construction"
        if command_id:
            message += f": command {command_id!r}"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.command_id = command_id
        self.object_path = object_path


@dataclass(frozen=True, slots=True)
class RuntimeCommandServices:
    commands: CommandRegistry
    keymap: Keymap | None = None
    widgets: RuntimeWidgetForest | None = None
    tag_types: TypeRegistry | None = None
    diagnostic_sink: Callable[[str], None] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.commands, CommandRegistry):
            raise TypeError("runtime command services require a CommandRegistry")
        if self.keymap is not None and not isinstance(self.keymap, Keymap):
            raise TypeError("runtime command keymap has the wrong type")
        if self.widgets is not None and not isinstance(
            self.widgets, RuntimeWidgetForest
        ):
            raise TypeError("runtime command widget forest has the wrong type")
        if self.tag_types is not None and not isinstance(self.tag_types, TypeRegistry):
            raise TypeError("runtime command tag registry has the wrong type")
        if self.diagnostic_sink is not None and not callable(self.diagnostic_sink):
            raise TypeError("runtime command diagnostic sink must be callable")


class RuntimeCommandGraph:
    """Own reversible alias and keymap registrations."""

    def __init__(self, services: RuntimeCommandServices) -> None:
        if not isinstance(services, RuntimeCommandServices):
            raise TypeError("runtime command graph requires typed services")
        self._services: RuntimeCommandServices | None = services
        self._command_order: list[str] = []
        self._registered_aliases: list[str] = []
        self._keymap_bindings: list[int] = []
        self._closed = False

    @property
    def command_order(self) -> tuple[str, ...]:
        return tuple(self._command_order)

    @property
    def keymap_bindings(self) -> tuple[int, ...]:
        return tuple(self._keymap_bindings)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def services(self) -> RuntimeCommandServices:
        services = self._services
        if services is None:
            raise CommandConstructionError("", "", "access services after graph close")
        return services

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        services, self._services = self._services, None
        keymap_bindings = tuple(reversed(self._keymap_bindings))
        aliases = tuple(reversed(self._registered_aliases))
        self._keymap_bindings.clear()
        self._registered_aliases.clear()
        if services is None:
            return
        errors: list[BaseException] = []
        if services.keymap is not None:
            for identifier in keymap_bindings:
                try:
                    services.keymap.remove_binding(identifier)
                except BaseException as error:
                    errors.append(error)
        for alias in aliases:
            try:
                services.commands.remove_alias(alias)
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("command graph close failed", errors)


def _fail(command_id: str, object_path: str, detail: str) -> NoReturn:
    raise CommandConstructionError(command_id, object_path, detail)


def _command_reference(value: object, command_id: str, object_path: str) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("command:")
        or len(value) == 8
    ):
        _fail(command_id, object_path, "expected a whole command: reference")
    return value[8:]


def _command_exposure(
    declaration: dict[str, Any], identifier: str, object_path: str
) -> CommandExposure:
    agent = declaration.get("agent")
    if agent is None:
        return CommandExposure.local_only()
    agent_path = f"{object_path}/agent"
    if not isinstance(agent, dict) or not isinstance(agent.get("exposure"), str):
        _fail(
            identifier,
            agent_path,
            "command agent exposure must be local, safe, or provider",
        )
    unknown = set(agent).difference({"exposure", "provider"})
    if unknown:
        member = min(unknown)
        _fail(
            identifier,
            f"{agent_path}/{member}",
            "command agent declaration contains an unknown field",
        )
    exposure = agent["exposure"]
    if exposure in {"local", "safe"}:
        if "provider" in agent:
            _fail(
                identifier,
                f"{agent_path}/provider",
                "local or safe command exposure cannot name a provider",
            )
        return (
            CommandExposure.safe()
            if exposure == "safe"
            else CommandExposure.local_only()
        )
    provider = agent.get("provider")
    if (
        exposure != "provider"
        or not isinstance(provider, str)
        or not provider.startswith("provider:")
        or len(provider) == len("provider:")
    ):
        _fail(
            identifier,
            agent_path,
            "provider command exposure requires provider:<name>",
        )
    try:
        return CommandExposure.provider(provider.removeprefix("provider:"))
    except CommandError as error:
        _fail(identifier, agent_path, str(error))


def _state_predicate(
    expression: str,
) -> tuple[ContextPredicate | None, str, str]:
    if expression == "state:focused":
        return lambda context: context.focused is not None, "", ""
    state_values: dict[str, tuple[str, Availability | Enablement | Visibility]] = {
        "state:available": ("availability", Availability.AVAILABLE),
        "state:unavailable": ("availability", Availability.UNAVAILABLE),
        "state:loading": ("availability", Availability.LOADING),
        "state:error": ("availability", Availability.ERROR),
        "state:enabled": ("enablement", Enablement.ENABLED),
        "state:disabled": ("enablement", Enablement.DISABLED),
        "state:visible": ("visibility", Visibility.VISIBLE),
        "state:hidden": ("visibility", Visibility.HIDDEN),
        "state:collapsed": ("visibility", Visibility.COLLAPSED),
    }
    selected = state_values.get(expression)
    if selected is None:
        return None, "", ""
    dimension, state_value = selected

    def matches(context: KeyContext) -> bool:
        return (
            context.focused is not None
            and getattr(context.focused, dimension, None) is state_value
        )

    return matches, dimension, state_value.value.lower()


def _compile_when(
    expression: str,
    object_path: str,
    services: RuntimeCommandServices,
) -> tuple[ContextPredicate | None, str, str]:
    if not expression:
        return None, "", ""
    predicate, dimension, value = _state_predicate(expression)
    if predicate is not None:
        return predicate, dimension, value
    # Preserve the focused tag query grammar (including comma conjunctions).
    # A leading dot or hash explicitly selects the theme selector grammar.
    if expression.lstrip().startswith((".", "#")):
        result = compile_selector(expression, services.tag_types)
        selector = result.selector
        if selector is None:
            _fail("", object_path, result.diagnostics[0].message)
        if services.diagnostic_sink is not None:
            for diagnostic in result.diagnostics:
                services.diagnostic_sink(f"{diagnostic.code}: {diagnostic.message}")

        def style_matches(context: KeyContext) -> bool:
            return isinstance(context.focused, TaggableNode) and selector.matches(
                context.focused
            )

        return style_matches, "", ""

    compiled = compile_widget_targeting(expression, services.tag_types)
    for diagnostic in compiled.diagnostics:
        if diagnostic.severity is DiagnosticSeverity.ERROR:
            _fail("", object_path, diagnostic.message)
        if services.diagnostic_sink is not None:
            services.diagnostic_sink(f"{diagnostic.code}: {diagnostic.message}")
    if compiled.matcher is None:
        _fail("", object_path, "selector did not compile to a live matcher")
    matcher = compiled.matcher

    def selector_matches(context: KeyContext) -> bool:
        focused = context.focused
        return (
            focused is not None
            and isinstance(focused, TaggableNode)
            and matcher.matches(focused)
        )

    return selector_matches, "", ""


def instantiate_command_graph(
    plan: ConstructionPlan,
    services: RuntimeCommandServices,
) -> RuntimeCommandGraph:
    """Register aliases and key bindings without invoking a command."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("command graph construction requires a ConstructionPlan")
    if not isinstance(services, RuntimeCommandServices):
        raise TypeError("command graph services have the wrong type")
    declarations = plan.value.get("declarations")
    if not isinstance(declarations, dict):
        _fail("", "/declarations", "plan declarations must be an object")
    commands = declarations.get("commands")
    if not isinstance(commands, dict):
        _fail(
            "",
            "/declarations/commands",
            "plan command declarations must be an object",
        )
    order = plan.value.get("command_order")
    if not isinstance(order, list):
        _fail("", "/command_order", "plan command order must be an array")
    graph = RuntimeCommandGraph(services)
    try:
        constructed: set[str] = set()
        for index, identifier in enumerate(order):
            order_path = f"/command_order/{index}"
            if not isinstance(identifier, str):
                _fail("", order_path, "command order entry must be a string")
            declaration = commands.get(identifier)
            if declaration is None:
                _fail(identifier, order_path, "command order names no declaration")
            if identifier in constructed:
                _fail(identifier, order_path, "duplicate command order entry")
            constructed.add(identifier)
            object_path = f"/declarations/commands/{identifier}"
            if not isinstance(declaration, dict) or "command" not in declaration:
                _fail(identifier, object_path, "command declaration requires command")
            for member in declaration:
                if member not in {
                    "agent",
                    "args",
                    "capabilities",
                    "command",
                    "description",
                    "title",
                } and not member.startswith("x-"):
                    _fail(
                        identifier,
                        f"{object_path}/{member}",
                        "command declaration has no live adapter for this field",
                    )
            target = _command_reference(
                declaration["command"], identifier, f"{object_path}/command"
            )
            args = deepcopy(declaration.get("args", {}))
            if not isinstance(args, dict):
                _fail(
                    identifier,
                    f"{object_path}/args",
                    "fixed arguments must be an object",
                )
            target_resolver: Callable[[], Any] | None = None
            widget_target = args.pop("widget", None)
            if widget_target is not None:
                if not isinstance(widget_target, str):
                    _fail(
                        identifier,
                        f"{object_path}/args/widget",
                        "widget command target must be a string",
                    )
                widget_id = widget_target.removeprefix("widget:")
                if services.widgets is None or services.widgets.find(widget_id) is None:
                    _fail(
                        identifier,
                        f"{object_path}/args/widget",
                        "widget command target does not name a live widget",
                    )

                def resolve_widget_target(selected: str = widget_id) -> Any:
                    return (
                        services.widgets.find(selected)
                        if services.widgets is not None
                        else None
                    )

                target_resolver = resolve_widget_target
            title = declaration.get("title", identifier)
            description = declaration.get("description", "")
            if not isinstance(title, str) or not isinstance(description, str):
                _fail(identifier, object_path, "command metadata must be strings")
            exposure = _command_exposure(declaration, identifier, object_path)
            capabilities = declaration.get("capabilities", [])
            if not isinstance(capabilities, list) or any(
                not isinstance(item, str) for item in capabilities
            ):
                _fail(
                    identifier,
                    f"{object_path}/capabilities",
                    "command capabilities must be a string array",
                )
            if not services.commands.register_alias(
                identifier,
                target,
                args,
                target_resolver,
                title,
                description,
                exposure,
                capabilities,
            ):
                _fail(
                    identifier,
                    object_path,
                    "command alias ID is invalid or already declared",
                )
            graph._registered_aliases.append(identifier)
            graph._command_order.append(identifier)
        if len(constructed) != len(commands):
            missing = min(set(commands) - constructed)
            _fail(
                missing,
                f"/declarations/commands/{missing}",
                "command declaration is absent from command_order",
            )
        for identifier in graph.command_order:
            valid, error = services.commands.validate_alias(identifier)
            if not valid:
                _fail(identifier, f"/declarations/commands/{identifier}", error)

        keymaps = declarations.get("keymaps")
        if not isinstance(keymaps, list):
            _fail(
                "",
                "/declarations/keymaps",
                "plan keymap declarations must be an array",
            )
        if keymaps and services.keymap is None:
            _fail("", "/declarations/keymaps", "a live Keymap is required")
        for index, declaration in enumerate(keymaps):
            path = f"/declarations/keymaps/{index}"
            if (
                not isinstance(declaration, dict)
                or not isinstance(declaration.get("key"), str)
                or "command" not in declaration
            ):
                _fail("", path, "keymap declaration requires key and command")
            for member in declaration:
                if member not in {"command", "key", "when"} and not member.startswith(
                    "x-"
                ):
                    _fail(
                        "",
                        f"{path}/{member}",
                        "keymap declaration has no live adapter for this field",
                    )
            try:
                chord = parse_key_chord(declaration["key"])
            except (TypeError, ValueError) as error:
                _fail("", f"{path}/key", str(error))
            command = _command_reference(declaration["command"], "", f"{path}/command")
            if not services.commands.is_alias(
                command
            ) and not services.commands.is_registered(command):
                _fail(
                    command,
                    f"{path}/command",
                    "reference is not a live command or declarative alias",
                )
            when = declaration.get("when", "")
            if not isinstance(when, str):
                _fail("", f"{path}/when", "keymap selector must be a string")
            predicate, dimension, value = _compile_when(when, f"{path}/when", services)
            assert services.keymap is not None
            registration = services.keymap.add_binding_tracked(
                KeyBinding(
                    KeymapLayer.APPLICATION,
                    chord,
                    command=command,
                    when=predicate,
                    provenance=path,
                    exclusive_dimension=dimension,
                    exclusive_value=value,
                )
            )
            if registration is None:
                if Keymap.is_emergency(chord):
                    _fail(
                        "", f"{path}/key", "reserved emergency chord cannot be rebound"
                    )
                conflict = services.keymap.conflicts
                _fail(
                    "",
                    f"{path}/key",
                    conflict[-1].message if conflict else "keymap binding was rejected",
                )
            graph._keymap_bindings.append(registration)
        return graph
    except BaseException as error:
        try:
            graph.close()
        except BaseException as cleanup_error:
            raise BaseExceptionGroup(
                "command graph construction and cleanup failed",
                [error, cleanup_error],
            )
        raise


__all__ = [
    "CommandConstructionError",
    "RuntimeCommandGraph",
    "RuntimeCommandServices",
    "instantiate_command_graph",
]

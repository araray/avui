"""Semantic command registry and invocation lifecycle (AVUI-CMD-001/002)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum, IntEnum
import json
import math
from threading import RLock
from typing import Any

from avui.runtime import Event, EventEmitter, EventPhase


class CommandError(ValueError):
    """Invalid command metadata, arguments, or invocation contract."""


def _json_copy(value: Any) -> Any:
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":"))
        return json.loads(encoded)
    except (TypeError, ValueError) as error:
        raise CommandError("command value must be exact JSON") from error


def valid_command_id(command_id: str) -> bool:
    if not isinstance(command_id, str):
        return False
    if (
        not command_id
        or command_id.startswith(".")
        or command_id.endswith(".")
        or "." not in command_id
        or ".." in command_id
    ):
        return False
    return all(
        character.isascii()
        and (character.islower() or character.isdigit() or character in "_.")
        for character in command_id
    )


def valid_command_alias_id(alias_id: str) -> bool:
    if (
        not isinstance(alias_id, str)
        or not alias_id
        or len(alias_id) > 128
        or not alias_id[0].isascii()
        or not alias_id[0].isalpha()
    ):
        return False
    return all(
        character.isascii() and (character.isalnum() or character in "._/-")
        for character in alias_id
    )


def valid_capability_id(capability: str) -> bool:
    """Return whether *capability* is a bounded dotted authority name."""

    if (
        not isinstance(capability, str)
        or not 1 <= len(capability) <= 32
        or capability.startswith(".")
        or capability.endswith(".")
        or ".." in capability
    ):
        return False
    return all(
        character.isascii()
        and (character.islower() or character.isdigit() or character in "._-")
        for character in capability
    )


def _validated_capabilities(capabilities: Sequence[str]) -> tuple[str, ...] | None:
    if isinstance(capabilities, (str, bytes)):
        return None
    selected = tuple(capabilities)
    if (
        len(selected) > 64
        or len(set(selected)) != len(selected)
        or any(not valid_capability_id(item) for item in selected)
    ):
        return None
    return selected


class ArgKind(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    OBJECT = "object"
    ARRAY = "array"
    ANY = "any"


@dataclass(frozen=True, slots=True)
class ArgField:
    name: str
    kind: ArgKind = ArgKind.ANY
    required: bool = False
    sensitive: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise CommandError("command argument field name must be non-empty")
        if not isinstance(self.kind, ArgKind):
            raise TypeError("command argument kind must be an ArgKind")
        if type(self.required) is not bool or type(self.sensitive) is not bool:
            raise TypeError("command argument flags must be booleans")


def _kind_matches(kind: ArgKind, value: Any) -> bool:
    if kind is ArgKind.STRING:
        return isinstance(value, str)
    if kind is ArgKind.INTEGER:
        return type(value) is int
    if kind is ArgKind.NUMBER:
        return type(value) in {int, float} and math.isfinite(float(value))
    if kind is ArgKind.BOOLEAN:
        return type(value) is bool
    if kind is ArgKind.OBJECT:
        return isinstance(value, dict)
    if kind is ArgKind.ARRAY:
        return isinstance(value, list)
    return True


def validate_args(schema: Sequence[ArgField], args: Any) -> None:
    if any(not isinstance(field, ArgField) for field in schema):
        raise TypeError("command schema must contain ArgField values")
    if not schema:
        if args is not None and args != {}:
            raise CommandError("command takes no arguments")
        return
    if not isinstance(args, dict):
        raise CommandError("command arguments must be a JSON object")
    fields = {field.name: field for field in schema}
    for key, value in args.items():
        field = fields.get(key)
        if field is None:
            raise CommandError(f"command argument {key!r}: unknown argument")
        if not _kind_matches(field.kind, value):
            raise CommandError(f"command argument {key!r}: expected {field.kind.value}")
    for field in schema:
        if field.required and field.name not in args:
            raise CommandError(
                f"command argument {field.name!r}: required argument missing"
            )


@dataclass(frozen=True, slots=True)
class GroupMember:
    target_address: str
    member_rank: int = 0
    selection_address: str | None = None


@dataclass(slots=True)
class CommandContext:
    args: dict[str, Any] = field(default_factory=dict)
    target: Any = None
    view_id: str = ""
    scope_id: str = ""
    trace_id: str = ""
    group_member: GroupMember | None = None


class CommandStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PENDING = "pending"
    DISABLED = "disabled"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CommandResult:
    status: CommandStatus = CommandStatus.COMPLETED
    value: Any = None
    error: str = ""
    correlation_id: str = ""

    @classmethod
    def completed(cls, value: Any = None) -> CommandResult:
        return cls(CommandStatus.COMPLETED, _json_copy(value))

    @classmethod
    def failed(cls, error: str) -> CommandResult:
        if not isinstance(error, str):
            raise TypeError("command failure diagnostic must be a string")
        return cls(CommandStatus.FAILED, error=error)

    @classmethod
    def pending(cls) -> CommandResult:
        return cls(CommandStatus.PENDING)


class CommandExposureKind(str, Enum):
    LOCAL = "local"
    SAFE = "safe"
    PROVIDER = "provider"


@dataclass(frozen=True, slots=True)
class CommandExposure:
    kind: CommandExposureKind = CommandExposureKind.LOCAL
    provider_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CommandExposureKind):
            raise TypeError("command exposure kind is invalid")
        if self.kind in {CommandExposureKind.LOCAL, CommandExposureKind.SAFE}:
            if self.provider_id:
                raise CommandError(
                    "local/safe command exposure must not name a provider"
                )
            return
        if not valid_command_alias_id(self.provider_id):
            raise CommandError("provider command exposure requires a valid provider ID")

    @classmethod
    def local_only(cls) -> CommandExposure:
        return cls()

    @classmethod
    def safe(cls) -> CommandExposure:
        return cls(CommandExposureKind.SAFE)

    @classmethod
    def provider(cls, provider_id: str) -> CommandExposure:
        return cls(CommandExposureKind.PROVIDER, provider_id)


@dataclass(frozen=True, slots=True)
class AgentInvocationPlan:
    exposure: CommandExposure
    effective_args: dict[str, Any]
    redacted_args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CommandInvocationPlan:
    effective_args: dict[str, Any]
    redacted_args: dict[str, Any]
    capabilities: tuple[str, ...]


class HandlerTier(IntEnum):
    APPLICATION = 0
    VIEW_SCOPE = 1
    WIDGET_LOCAL = 2


EnabledPredicate = Callable[[CommandContext], bool]
CommandHandler = Callable[[CommandContext], CommandResult]
DisabledReason = Callable[[CommandContext], str]


@dataclass(frozen=True, slots=True)
class EnablementResult:
    enabled: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class CommandMetadata:
    id: str
    title: str
    arg_schema: tuple[ArgField, ...]
    exposure: CommandExposure = CommandExposure()
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AliasMetadata:
    id: str
    target: str
    title: str = ""
    description: str = ""
    fixed_args: dict[str, Any] = field(default_factory=dict)
    exposure: CommandExposure = CommandExposure()
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _AliasEntry:
    metadata: AliasMetadata
    target_resolver: Callable[[], Any] | None


@dataclass(frozen=True, slots=True)
class _HandlerEntry:
    id: int
    tier: HandlerTier
    scope_id: str
    enabled: EnabledPredicate | None
    handler: CommandHandler
    disabled_reason: DisabledReason | None


@dataclass(slots=True)
class _PendingInvocation:
    command_id: str
    correlation_id: str
    observer: Callable[[CommandResult], None] | None = None


@dataclass(frozen=True, slots=True)
class _ResolvedInvocation:
    command_id: str
    args: Any
    context: CommandContext


def _target_identifier(target: Any) -> str:
    identifier = getattr(target, "identifier", "")
    return identifier if isinstance(identifier, str) else ""


class CommandRegistry:
    """Registered metadata, enablement, handlers, aliases, and async state."""

    def __init__(self, emitter: EventEmitter) -> None:
        if not isinstance(emitter, EventEmitter):
            raise TypeError("command registry requires an EventEmitter")
        self._emitter = emitter
        self._sink: Callable[[Event], None] | None = None
        self._observers: list[tuple[int, Callable[[Event], None]]] = []
        self._next_observer_id = 1
        self._commands: list[CommandMetadata] = []
        self._aliases: list[_AliasEntry] = []
        self._handlers: list[tuple[str, _HandlerEntry]] = []
        self._next_handler_id = 1
        self._pending: list[_PendingInvocation] = []
        self._admission_lock = RLock()
        self._correlation_counter = 0

    def set_event_sink(self, sink: Callable[[Event], None] | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("command event sink must be callable or None")
        self._sink = sink

    def clear_event_sink_if(self, sink: Callable[[Event], None]) -> bool:
        if not callable(sink):
            raise TypeError("command event sink must be callable")
        if self._sink is not sink:
            return False
        self._sink = None
        return True

    def add_observer(self, observer: Callable[[Event], None]) -> int:
        if not callable(observer):
            raise TypeError("command observer must be callable")
        registration_id = self._next_observer_id
        self._next_observer_id += 1
        self._observers.append((registration_id, observer))
        return registration_id

    def remove_observer(self, observer_id: int) -> bool:
        for index, (registration_id, _observer) in enumerate(self._observers):
            if registration_id == observer_id:
                del self._observers[index]
                return True
        return False

    def register_command(
        self,
        command_id: str,
        title: str,
        arg_schema: Sequence[ArgField] = (),
        exposure: CommandExposure = CommandExposure(),
        capabilities: Sequence[str] = (),
    ) -> bool:
        selected_capabilities = _validated_capabilities(capabilities)
        if (
            not valid_command_id(command_id)
            or self.is_registered(command_id)
            or not isinstance(title, str)
            or any(not isinstance(field, ArgField) for field in arg_schema)
            or not isinstance(exposure, CommandExposure)
            or selected_capabilities is None
        ):
            return False
        with self._admission_lock:
            self._commands.append(
                CommandMetadata(
                    command_id,
                    title,
                    tuple(arg_schema),
                    exposure,
                    selected_capabilities,
                )
            )
        return True

    def lookup(self, command_id: str) -> CommandMetadata | None:
        return next(
            (metadata for metadata in self._commands if metadata.id == command_id),
            None,
        )

    @property
    def metadata(self) -> tuple[CommandMetadata, ...]:
        return tuple(self._commands)

    def is_registered(self, command_id: str) -> bool:
        return self.lookup(command_id) is not None

    def _lookup_alias(self, alias_id: str) -> _AliasEntry | None:
        return next(
            (entry for entry in self._aliases if entry.metadata.id == alias_id),
            None,
        )

    def register_alias(
        self,
        alias_id: str,
        target: str,
        fixed_args: Mapping[str, Any] | None = None,
        target_resolver: Callable[[], Any] | None = None,
        title: str = "",
        description: str = "",
        exposure: CommandExposure = CommandExposure(),
        capabilities: Sequence[str] = (),
    ) -> bool:
        selected_capabilities = _validated_capabilities(capabilities)
        if (
            not valid_command_alias_id(alias_id)
            or not isinstance(target, str)
            or not target
            or self.is_alias(alias_id)
            or (fixed_args is not None and not isinstance(fixed_args, Mapping))
            or (target_resolver is not None and not callable(target_resolver))
            or not isinstance(title, str)
            or not isinstance(description, str)
            or not isinstance(exposure, CommandExposure)
            or selected_capabilities is None
        ):
            return False
        try:
            copied = _json_copy(dict(fixed_args or {}))
        except CommandError:
            return False
        with self._admission_lock:
            self._aliases.append(
                _AliasEntry(
                    AliasMetadata(
                        alias_id,
                        target,
                        title,
                        description,
                        copied,
                        exposure,
                        selected_capabilities,
                    ),
                    target_resolver,
                )
            )
        return True

    def remove_alias(self, alias_id: str) -> bool:
        with self._admission_lock:
            for index, entry in enumerate(self._aliases):
                if entry.metadata.id == alias_id:
                    del self._aliases[index]
                    return True
        return False

    def is_alias(self, alias_id: str) -> bool:
        return self._lookup_alias(alias_id) is not None

    def alias_metadata(self, alias_id: str) -> AliasMetadata | None:
        entry = self._lookup_alias(alias_id)
        return None if entry is None else deepcopy(entry.metadata)

    @property
    def aliases(self) -> tuple[AliasMetadata, ...]:
        return tuple(deepcopy(entry.metadata) for entry in self._aliases)

    def _resolve_invocation(
        self, command_id: str, args: Any, context: CommandContext
    ) -> tuple[_ResolvedInvocation | None, str]:
        chain: list[_AliasEntry] = []
        visited: set[str] = set()
        target = command_id
        while (entry := self._lookup_alias(target)) is not None:
            if target in visited:
                return None, f"declarative command alias cycle at {target!r}"
            visited.add(target)
            chain.append(entry)
            target = entry.metadata.target
            if len(chain) > len(self._aliases):
                return None, "declarative command alias chain exceeds its bound"
        if self.lookup(target) is None:
            return None, f"unregistered command {target!r}"

        resolved_context = replace(context)
        resolved_args = _json_copy(args)
        if chain:
            if resolved_args is not None and not isinstance(resolved_args, dict):
                return (
                    None,
                    "declarative command invocation arguments must be an object",
                )
            merged: dict[str, Any] = {}
            for alias in reversed(chain):
                merged.update(deepcopy(alias.metadata.fixed_args))
                if alias.target_resolver is not None:
                    resolved_target = alias.target_resolver()
                    if resolved_target is None:
                        return (
                            None,
                            f"declarative command alias {alias.metadata.id!r} "
                            "target is unavailable",
                        )
                    resolved_context.target = resolved_target
            if isinstance(resolved_args, dict):
                merged.update(resolved_args)
            resolved_args = merged
        return _ResolvedInvocation(target, resolved_args, resolved_context), ""

    def validate_alias(self, alias_id: str) -> tuple[bool, str]:
        if not self.is_alias(alias_id):
            return False, f"no declarative command alias {alias_id!r}"
        resolved, error = self._resolve_invocation(alias_id, None, CommandContext())
        if resolved is None:
            return False, error
        metadata = self.lookup(resolved.command_id)
        assert metadata is not None
        try:
            validate_args(metadata.arg_schema, resolved.args)
        except CommandError as exception:
            return False, str(exception)
        return True, ""

    def validate_invocation(self, command_id: str, args: Any) -> tuple[bool, str]:
        try:
            resolved, error = self._resolve_invocation(
                command_id, args, CommandContext()
            )
        except CommandError as exception:
            return False, str(exception)
        if resolved is None:
            return False, error
        metadata = self.lookup(resolved.command_id)
        assert metadata is not None
        try:
            validate_args(metadata.arg_schema, resolved.args)
        except CommandError as exception:
            return False, str(exception)
        return True, ""

    def effective_capabilities(self, command_id: str) -> tuple[str, ...]:
        """Return the stable union of alias-chain and target requirements."""

        if not isinstance(command_id, str):
            raise TypeError("command ID must be text")
        selected: list[str] = []
        visited: set[str] = set()
        target = command_id
        while (alias := self._lookup_alias(target)) is not None:
            if target in visited:
                raise CommandError(f"declarative command alias cycle at {target!r}")
            visited.add(target)
            for capability in alias.metadata.capabilities:
                if capability not in selected:
                    selected.append(capability)
            target = alias.metadata.target
            if len(visited) > len(self._aliases):
                raise CommandError("declarative command alias chain exceeds its bound")
        metadata = self.lookup(target)
        if metadata is None:
            raise CommandError(f"unregistered command {target!r}")
        for capability in metadata.capabilities:
            if capability not in selected:
                selected.append(capability)
        return tuple(selected)

    def prepare_invocation(self, command_id: str, args: Any) -> CommandInvocationPlan:
        """Resolve a local invocation without running enablement or a handler."""

        if not isinstance(command_id, str):
            raise TypeError("command ID must be text")
        resolved, error = self._resolve_invocation(command_id, args, CommandContext())
        if resolved is None:
            raise CommandError(error)
        metadata = self.lookup(resolved.command_id)
        assert metadata is not None
        validate_args(metadata.arg_schema, resolved.args)
        normalized = {} if resolved.args is None else resolved.args
        if not isinstance(normalized, dict):
            raise CommandError("command arguments must be a JSON object")
        redacted = deepcopy(normalized)
        for argument_field in metadata.arg_schema:
            if argument_field.sensitive and argument_field.name in redacted:
                redacted[argument_field.name] = "[REDACTED]"
        return CommandInvocationPlan(
            deepcopy(normalized),
            redacted,
            self.effective_capabilities(command_id),
        )

    def set_agent_exposure(self, command_id: str, exposure: CommandExposure) -> bool:
        if not isinstance(command_id, str) or not isinstance(exposure, CommandExposure):
            return False
        with self._admission_lock:
            for index, entry in enumerate(self._aliases):
                if entry.metadata.id == command_id:
                    self._aliases[index] = replace(
                        entry,
                        metadata=replace(entry.metadata, exposure=exposure),
                    )
                    return True
            for index, metadata in enumerate(self._commands):
                if metadata.id == command_id:
                    self._commands[index] = replace(metadata, exposure=exposure)
                    return True
        return False

    def prepare_agent_invocation(
        self, command_id: str, args: Any
    ) -> AgentInvocationPlan:
        if not isinstance(command_id, str):
            raise TypeError("command ID must be text")
        with self._admission_lock:
            public_alias = next(
                (entry for entry in self._aliases if entry.metadata.id == command_id),
                None,
            )
            public_command = next(
                (metadata for metadata in self._commands if metadata.id == command_id),
                None,
            )
            if public_alias is None and public_command is None:
                raise CommandError(f"unregistered command {command_id!r}")
            if public_alias is not None:
                exposure = public_alias.metadata.exposure
            else:
                assert public_command is not None
                exposure = public_command.exposure
            if exposure.kind is CommandExposureKind.LOCAL:
                raise CommandError(f"command {command_id!r} is not agent-exposable")

            chain: list[_AliasEntry] = []
            visited: set[str] = set()
            target = command_id
            while True:
                alias = next(
                    (entry for entry in self._aliases if entry.metadata.id == target),
                    None,
                )
                if alias is None:
                    break
                if target in visited:
                    raise CommandError(f"declarative command alias cycle at {target!r}")
                visited.add(target)
                chain.append(alias)
                target = alias.metadata.target
                if len(chain) > len(self._aliases):
                    raise CommandError(
                        "declarative command alias chain exceeds its bound"
                    )
            metadata = next(
                (item for item in self._commands if item.id == target),
                None,
            )
            if metadata is None:
                raise CommandError(f"unregistered command {target!r}")
            effective = _json_copy(args)
            if chain:
                if effective is not None and not isinstance(effective, dict):
                    raise CommandError(
                        "declarative command invocation arguments must be an object"
                    )
                merged: dict[str, Any] = {}
                for alias in reversed(chain):
                    merged.update(deepcopy(alias.metadata.fixed_args))
                if isinstance(effective, dict):
                    merged.update(effective)
                effective = merged
            validate_args(metadata.arg_schema, effective)
            normalized = {} if effective is None else effective
            if not isinstance(normalized, dict):
                raise CommandError("command arguments must be a JSON object")
            redacted = deepcopy(normalized)
            for argument_field in metadata.arg_schema:
                if argument_field.sensitive and argument_field.name in redacted:
                    redacted[argument_field.name] = "[REDACTED]"
            return AgentInvocationPlan(
                exposure,
                deepcopy(normalized),
                redacted,
            )

    def add_handler(
        self,
        command_id: str,
        tier: HandlerTier,
        scope_id: str,
        enabled: EnabledPredicate | None,
        handler: CommandHandler,
        disabled_reason: DisabledReason | None = None,
    ) -> int:
        if not isinstance(command_id, str) or not isinstance(scope_id, str):
            raise TypeError("command handler ID and scope must be strings")
        if not isinstance(tier, HandlerTier):
            raise TypeError("command handler tier must be a HandlerTier")
        if enabled is not None and not callable(enabled):
            raise TypeError("command enablement predicate must be callable or None")
        if not callable(handler):
            raise TypeError("command handler must be callable")
        if disabled_reason is not None and not callable(disabled_reason):
            raise TypeError("command disabled reason must be callable or None")
        registration_id = self._next_handler_id
        self._next_handler_id += 1
        self._handlers.append(
            (
                command_id,
                _HandlerEntry(
                    registration_id,
                    tier,
                    scope_id,
                    enabled,
                    handler,
                    disabled_reason,
                ),
            )
        )
        return registration_id

    def remove_handler(self, handler_id: int) -> bool:
        for index, (_command_id, entry) in enumerate(self._handlers):
            if entry.id == handler_id:
                del self._handlers[index]
                return True
        return False

    @staticmethod
    def _tier_matches(entry: _HandlerEntry, context: CommandContext) -> bool:
        if not entry.scope_id or entry.tier is HandlerTier.APPLICATION:
            return True
        if entry.tier is HandlerTier.VIEW_SCOPE:
            return entry.scope_id in {context.view_id, context.scope_id}
        return context.target is not None and entry.scope_id == _target_identifier(
            context.target
        )

    def _select_handler(
        self, command_id: str, context: CommandContext
    ) -> _HandlerEntry | None:
        for tier in HandlerTier:
            for registered_id, entry in tuple(self._handlers):
                if (
                    registered_id != command_id
                    or entry.tier is not tier
                    or not self._tier_matches(entry, context)
                ):
                    continue
                if entry.enabled is None or entry.enabled(context):
                    return entry
        return None

    def is_enabled(self, command_id: str, context: CommandContext) -> bool:
        return self.query_enablement(command_id, context).enabled

    def query_enablement(
        self, command_id: str, context: CommandContext
    ) -> EnablementResult:
        resolved, _error = self._resolve_invocation(command_id, None, context)
        if resolved is None:
            return EnablementResult(False, _error or "command is unregistered")
        has_handler = False
        has_scope_match = False
        reason = ""
        for tier in HandlerTier:
            for registered_id, entry in tuple(self._handlers):
                if registered_id != resolved.command_id or entry.tier is not tier:
                    continue
                has_handler = True
                if not self._tier_matches(entry, resolved.context):
                    continue
                has_scope_match = True
                try:
                    if entry.enabled is None or entry.enabled(resolved.context):
                        return EnablementResult(True)
                    if not reason and entry.disabled_reason is not None:
                        reason = entry.disabled_reason(resolved.context)
                except Exception:
                    if not reason:
                        reason = "enablement check failed"
        if reason:
            return EnablementResult(False, reason)
        if not has_handler:
            return EnablementResult(False, "no handler registered")
        if not has_scope_match:
            return EnablementResult(False, "wrong focus scope")
        return EnablementResult(False, "command unavailable")

    def _emit_command_event(
        self,
        event_type: str,
        command_id: str,
        correlation_id: str,
        extra: Mapping[str, Any] | None = None,
    ) -> Event:
        payload: dict[str, Any] = {
            "command": command_id,
            "correlation": correlation_id,
        }
        if extra is not None:
            payload.update(_json_copy(dict(extra)))
        event = self._emitter.emit(
            event_type,
            payload,
            phase=EventPhase.DIRECT,
            trace_id=correlation_id,
        )
        if self._sink is not None:
            self._sink(event)
        for _observer_id, observer in tuple(self._observers):
            observer(event)
        return event

    def invoke(
        self, command_id: str, args: Any = None, context: CommandContext | None = None
    ) -> CommandResult:
        selected_context = context or CommandContext()
        try:
            resolved, resolution_error = self._resolve_invocation(
                command_id, args, selected_context
            )
        except CommandError as exception:
            return CommandResult(CommandStatus.UNKNOWN, error=str(exception))
        if resolved is None:
            return CommandResult(CommandStatus.UNKNOWN, error=resolution_error)
        metadata = self.lookup(resolved.command_id)
        assert metadata is not None
        context = resolved.context
        if not context.trace_id:
            self._correlation_counter += 1
            context.trace_id = f"cmd-{self._correlation_counter}"
        correlation = context.trace_id
        try:
            copied_args = _json_copy(resolved.args)
            validate_args(metadata.arg_schema, copied_args)
        except CommandError as exception:
            result = CommandResult(
                CommandStatus.FAILED,
                error=str(exception),
                correlation_id=correlation,
            )
            self._emit_command_event(
                "command.failed", command_id, correlation, {"error": result.error}
            )
            return result
        context.args = {} if copied_args is None else copied_args

        handler = self._select_handler(resolved.command_id, context)
        if handler is None:
            return CommandResult(
                CommandStatus.DISABLED,
                error=f"no enabled handler for {command_id!r}",
                correlation_id=correlation,
            )

        recorded_args = deepcopy(context.args)
        for argument_field in metadata.arg_schema:
            if argument_field.sensitive and argument_field.name in recorded_args:
                recorded_args[argument_field.name] = "[REDACTED]"
        redacts = getattr(context.target, "redacts_text_input", False)
        if callable(redacts):
            redacts = redacts()
        if redacts and "text" in recorded_args:
            recorded_args["text"] = "[REDACTED]"
        self._emit_command_event(
            "command.invoked", command_id, correlation, {"args": recorded_args}
        )

        try:
            handler_result = handler.handler(context)
            if not isinstance(handler_result, CommandResult):
                raise TypeError("command handler returned a non-CommandResult value")
            if handler_result.status is CommandStatus.COMPLETED:
                handler_result = replace(
                    handler_result, value=_json_copy(handler_result.value)
                )
            elif not isinstance(handler_result.error, str):
                raise TypeError("command handler returned a non-string diagnostic")
        except Exception as exception:
            handler_result = CommandResult.failed(str(exception))
        handler_result = replace(handler_result, correlation_id=correlation)
        if handler_result.status is CommandStatus.COMPLETED:
            self._emit_command_event(
                "command.completed",
                command_id,
                correlation,
                {"result": handler_result.value},
            )
        elif handler_result.status is CommandStatus.PENDING:
            self._pending.append(_PendingInvocation(command_id, correlation))
        elif handler_result.status is CommandStatus.CANCELLED:
            self._emit_command_event(
                "command.cancelled",
                command_id,
                correlation,
                {"reason": handler_result.error},
            )
        else:
            self._emit_command_event(
                "command.failed",
                command_id,
                correlation,
                {"error": handler_result.error},
            )
        return handler_result

    def observe_pending(
        self,
        correlation_id: str,
        observer: Callable[[CommandResult], None],
    ) -> bool:
        if not isinstance(correlation_id, str) or not callable(observer):
            raise TypeError("pending command observer requires text and a callable")
        for pending in self._pending:
            if pending.correlation_id != correlation_id:
                continue
            if pending.observer is not None:
                return False
            pending.observer = observer
            return True
        return False

    def complete(self, correlation_id: str, result: CommandResult) -> bool:
        if not isinstance(result, CommandResult):
            raise TypeError("command completion requires a CommandResult")
        for index, pending in enumerate(self._pending):
            if pending.correlation_id != correlation_id:
                continue
            del self._pending[index]
            command_id = pending.command_id
            result = replace(result, correlation_id=correlation_id)
            if result.status is CommandStatus.COMPLETED:
                self._emit_command_event(
                    "command.completed",
                    command_id,
                    correlation_id,
                    {"result": result.value},
                )
            else:
                self._emit_command_event(
                    "command.failed",
                    command_id,
                    correlation_id,
                    {"error": result.error},
                )
            if pending.observer is not None:
                try:
                    pending.observer(result)
                except Exception:
                    pass
            return True
        return False

    def cancel(self, correlation_id: str, reason: str) -> bool:
        for index, pending in enumerate(self._pending):
            if pending.correlation_id != correlation_id:
                continue
            del self._pending[index]
            command_id = pending.command_id
            result = CommandResult(
                CommandStatus.CANCELLED,
                error=reason,
                correlation_id=correlation_id,
            )
            self._emit_command_event(
                "command.cancelled",
                command_id,
                correlation_id,
                {"reason": reason},
            )
            if pending.observer is not None:
                try:
                    pending.observer(result)
                except Exception:
                    pass
            return True
        return False

    @property
    def pending_count(self) -> int:
        return len(self._pending)

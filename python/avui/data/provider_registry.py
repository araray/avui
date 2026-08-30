"""Stable registered names for native provider factories."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from avui.events import ChannelHub
from avui.secrets import SecretProvider
from avui.tags import TypeRegistry

from .buffers import DEFAULT_RECORD_CAPACITY, EvictionPolicy
from .channel import ChannelProvider
from .combined import CombinedProvider, CombinedSyncPolicy
from .command import CommandExecutor, CommandSpec
from .command_provider import CommandProvider, ShellWarningSink
from .command_stream import (
    CommandStreamExecutor,
    CommandStreamProvider,
)
from .execution import SandboxHookRegistry, StderrDisposition, StderrLogSink
from .file import FileExecutor, FileMode, FileProvider, FileSpec
from .manager import ProviderManager
from .parsers import ParserSpec
from .provider import (
    OverlapPolicy,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
)
from .providers import (
    StaticProvider,
    TestProvider,
    TestStep,
    TestStepKind,
    TimerProvider,
)
from .system import SystemMetric, SystemProvider, SystemSpec


@dataclass(frozen=True, slots=True)
class ProviderFactoryServices:
    secret_provider: SecretProvider | None = None
    sandbox_hooks: SandboxHookRegistry | None = None
    shell_warning: ShellWarningSink | None = None
    stderr_log: StderrLogSink | None = None
    command_executor: CommandExecutor | None = None
    command_stream_executor: CommandStreamExecutor | None = None
    file_executor: FileExecutor | None = None
    channel_hub: ChannelHub | None = None
    tag_types: TypeRegistry | None = None
    provider_manager: ProviderManager | None = None

    def __post_init__(self) -> None:
        if self.secret_provider is not None and not isinstance(
            self.secret_provider, SecretProvider
        ):
            raise TypeError("provider factory secret service has the wrong type")
        if self.sandbox_hooks is not None and not isinstance(
            self.sandbox_hooks, SandboxHookRegistry
        ):
            raise TypeError("provider factory sandbox registry has the wrong type")
        for name in ("shell_warning", "stderr_log"):
            value = getattr(self, name)
            if value is not None and not callable(value):
                raise TypeError(f"provider factory {name} service must be callable")
        if self.command_executor is not None and not isinstance(
            self.command_executor, CommandExecutor
        ):
            raise TypeError("provider factory command executor has the wrong type")
        if self.command_stream_executor is not None and not isinstance(
            self.command_stream_executor, CommandStreamExecutor
        ):
            raise TypeError(
                "provider factory command stream executor has the wrong type"
            )
        if self.file_executor is not None and not isinstance(
            self.file_executor, FileExecutor
        ):
            raise TypeError("provider factory file executor has the wrong type")
        if self.channel_hub is not None and not isinstance(
            self.channel_hub, ChannelHub
        ):
            raise TypeError("provider factory channel hub has the wrong type")
        if self.tag_types is not None and not isinstance(
            self.tag_types, TypeRegistry
        ):
            raise TypeError("provider factory tag types have the wrong type")
        if self.provider_manager is not None and not isinstance(
            self.provider_manager, ProviderManager
        ):
            raise TypeError("provider factory manager has the wrong type")


ProviderFactory = Callable[
    [ProviderConfig, dict[str, Any], ProviderFactoryServices], Provider
]


def valid_provider_type_name(name: str) -> bool:
    if not isinstance(name, str) or not name or name[0] == "-" or name[-1] == "-":
        return False
    return all(
        "a" <= value <= "z" or "0" <= value <= "9" or value == "-" for value in name
    )


@dataclass(frozen=True, slots=True)
class ProviderRegistration:
    name: str
    mode: ProviderMode
    default_merge: str
    configured_factory: ProviderFactory | None = None
    mode_per_instance: bool = False
    origin: str = "core"
    status: str = "implemented"
    override_existing: bool = False

    def __post_init__(self) -> None:
        if not valid_provider_type_name(self.name):
            raise ValueError(f"invalid provider type name {self.name!r}")
        if not isinstance(self.mode, ProviderMode):
            raise TypeError("provider registration mode must be typed")
        if self.default_merge not in {"replace", "append", "declared"}:
            raise ValueError(
                "provider registration merge must be replace, append, or declared"
            )
        if self.configured_factory is not None and not callable(
            self.configured_factory
        ):
            raise TypeError("provider configured factory must be callable or None")
        if type(self.mode_per_instance) is not bool:
            raise TypeError("provider mode_per_instance must be a boolean")
        if not isinstance(self.origin, str) or not self.origin:
            raise ValueError("provider registration origin must be non-empty")
        if not isinstance(self.status, str) or not self.status:
            raise ValueError("provider registration status must be non-empty")
        if type(self.override_existing) is not bool:
            raise TypeError("provider override flag must be a boolean")


@dataclass(frozen=True, slots=True)
class ProviderRegistrationResult:
    ok: bool
    diagnostic: str = ""


class ProviderRegistry:
    """Deterministic provider registry; names never trigger imports."""

    def __init__(self) -> None:
        self._registrations: dict[str, ProviderRegistration] = {}

    def add(self, registration: ProviderRegistration) -> ProviderRegistrationResult:
        if not isinstance(registration, ProviderRegistration):
            raise TypeError("provider registry add requires a registration")
        existing = self._registrations.get(registration.name)
        if existing is not None and not registration.override_existing:
            return ProviderRegistrationResult(
                False,
                f"provider type {registration.name!r} already registered by "
                f"{existing.origin!r}; duplicate origin {registration.origin!r}",
            )
        self._registrations[registration.name] = registration
        if existing is None:
            return ProviderRegistrationResult(True)
        return ProviderRegistrationResult(
            True,
            f"provider type {registration.name!r} overridden from "
            f"{existing.origin!r} to {registration.origin!r}",
        )

    def lookup(self, name: str) -> ProviderRegistration | None:
        if not isinstance(name, str):
            raise TypeError("provider registry lookup name must be a string")
        return self._registrations.get(name)

    def is_registered(self, name: str) -> bool:
        return self.lookup(name) is not None

    def create(
        self,
        name: str,
        config: ProviderConfig,
        type_config: dict[str, Any] | None = None,
        services: ProviderFactoryServices | None = None,
    ) -> Provider:
        registration = self.lookup(name)
        if registration is None:
            raise ProviderError("-", "create unregistered provider type", name)
        if not isinstance(config, ProviderConfig):
            raise TypeError("provider factory requires a ProviderConfig")
        selected = {} if type_config is None else type_config
        if type(selected) is not dict:
            raise TypeError("provider type configuration must be an object")
        selected_services = (
            ProviderFactoryServices() if services is None else services
        )
        if not isinstance(selected_services, ProviderFactoryServices):
            raise TypeError("provider factory services have the wrong type")
        if registration.configured_factory is None:
            raise ProviderError(
                "-",
                f"create code-only type; status: {registration.status}",
                name,
            )
        return registration.configured_factory(
            config, selected, selected_services
        )

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._registrations))

    def __len__(self) -> int:
        return len(self._registrations)


NATIVE_PROVIDER_NAMES = (
    "callable",
    "channel",
    "combined",
    "command",
    "command-stream",
    "file",
    "static",
    "system",
    "test",
    "timer",
)


def _static_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    _services: ProviderFactoryServices,
) -> Provider:
    if "value" not in type_config:
        raise ProviderError("-", "configure static provider without value", "static")
    return StaticProvider(config, type_config["value"])


def _test_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    _services: ProviderFactoryServices,
) -> Provider:
    raw_steps = type_config.get("steps")
    if type(raw_steps) is not list or not raw_steps:
        raise ProviderError("-", "configure test provider without steps", "test")
    steps: list[TestStep] = []
    for index, raw_step in enumerate(raw_steps):
        if type(raw_step) is not dict:
            raise ProviderError(
                "-", f"configure test step {index} as non-object", "test"
            )
        kind_value = raw_step.get("kind", "value")
        try:
            kind = TestStepKind(kind_value)
        except (TypeError, ValueError) as error:
            raise ProviderError(
                "-",
                f"configure test step {index} with unknown kind {kind_value!r}",
                "test",
            ) from error
        steps.append(
            TestStep(
                delay_ms=raw_step.get("delay_ms", 0),
                kind=kind,
                value=raw_step.get("value"),
                error=raw_step.get("error", ""),
                exit_code=raw_step.get("exit_code", 1),
                malformed=raw_step.get("malformed", 0),
                count=raw_step.get("count", 0),
            )
        )
    repeat = type_config.get("repeat", False)
    if type(repeat) is not bool:
        raise ProviderError("-", "configure non-boolean test repeat", "test")
    return TestProvider(config, steps, repeat=repeat)


def _error(provider_type: str, message: str) -> ProviderError:
    return ProviderError("-", f"configure {message}", provider_type)


def _optional_bool(
    value: dict[str, Any], key: str, default: bool, provider_type: str
) -> bool:
    selected = value.get(key, default)
    if type(selected) is not bool:
        raise _error(provider_type, f"non-boolean {key!r}")
    return selected


def _optional_text(
    value: dict[str, Any], key: str, default: str, provider_type: str
) -> str:
    selected = value.get(key, default)
    if not isinstance(selected, str):
        raise _error(provider_type, f"non-string {key!r}")
    return selected


def _optional_int(
    value: dict[str, Any], key: str, default: int, provider_type: str
) -> int:
    selected = value.get(key, default)
    if type(selected) is not int:
        raise _error(provider_type, f"non-integer {key!r}")
    return selected


def _parser_spec(type_config: dict[str, Any], provider_type: str) -> ParserSpec:
    selected = type_config.get("parser")
    if selected is None:
        return ParserSpec()
    if type(selected) is not dict:
        raise _error(provider_type, "with non-object 'parser'")
    parser = selected
    kind = parser.get("kind", "raw")
    if not isinstance(kind, str):
        raise _error(provider_type, "with non-string parser kind")
    keep_raw = parser.get("keep_raw")
    if keep_raw is not None and type(keep_raw) is not bool:
        raise _error(provider_type, "with non-boolean parser keep_raw")
    options = {
        key: value
        for key, value in parser.items()
        if key not in {"kind", "keep_raw"}
    }
    try:
        return ParserSpec(kind, options, keep_raw)
    except (TypeError, ValueError) as error:
        raise _error(provider_type, f"with invalid parser: {error}") from error


def _command_declaration(
    config: ProviderConfig,
    type_config: dict[str, Any],
    provider_type: str,
) -> tuple[ProviderConfig, CommandSpec]:
    shell = _optional_bool(type_config, "shell", False, provider_type)
    has_argv = "argv" in type_config
    has_cmd = "cmd" in type_config
    has_command = "command" in type_config
    if shell:
        if has_argv or int(has_cmd) + int(has_command) != 1:
            raise _error(
                provider_type,
                "shell command with anything other than exactly one "
                "'cmd' or 'command' string",
            )
    elif int(has_argv) + int(has_cmd) != 1 or has_command:
        raise _error(
            provider_type,
            "without exactly one non-shell 'argv' array or 'cmd' string",
        )

    environment_value = type_config.get("env", {})
    if type(environment_value) is not dict or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in environment_value.items()
    ):
        raise _error(provider_type, "with non-string 'env' mapping")
    environment = dict(environment_value)
    exit_codes_value = type_config.get("ok_exit_codes", [0])
    if (
        type(exit_codes_value) is not list
        or not exit_codes_value
        or any(type(code) is not int for code in exit_codes_value)
    ):
        raise _error(provider_type, "with invalid 'ok_exit_codes' array")
    exit_codes = tuple(exit_codes_value)
    stderr_value = type_config.get("stderr", "capture")
    try:
        stderr = StderrDisposition(stderr_value)
    except (TypeError, ValueError) as error:
        raise _error(
            provider_type, "with stderr outside capture|log|merge|ignore"
        ) from error
    overlap_value = type_config.get("overlap", config.overlap.value)
    try:
        overlap = OverlapPolicy(overlap_value)
    except (TypeError, ValueError) as error:
        raise _error(
            provider_type, "with overlap outside skip|queue|parallel|kill"
        ) from error
    selected_config = replace(config, overlap=overlap)
    parser = _parser_spec(type_config, provider_type)
    common: dict[str, Any] = {
        "cwd": _optional_text(type_config, "cwd", "", provider_type),
        "env": environment,
        "env_clear": _optional_bool(
            type_config, "env_clear", False, provider_type
        ),
        "max_output": _optional_int(
            type_config, "max_output", 8 * 1024 * 1024, provider_type
        ),
        "stderr_mode": stderr,
        "ok_exit_codes": exit_codes,
        "kill_grace_ms": _optional_int(
            type_config, "kill_grace_ms", 2_000, provider_type
        ),
        "parser": parser,
        "encoding": _optional_text(
            type_config, "encoding", "utf-8", provider_type
        ),
        "errors": _optional_text(
            type_config, "errors", "replace", provider_type
        ),
        "sandbox_hook": _optional_text(
            type_config, "sandbox_hook", "", provider_type
        ),
        "max_parallel": type_config.get("max_parallel"),
    }
    try:
        if shell:
            key = "cmd" if has_cmd else "command"
            command = type_config.get(key)
            if not isinstance(command, str):
                raise _error(provider_type, f"with non-string {key!r}")
            spec = CommandSpec.from_shell(command, **common)
        elif has_cmd:
            command = type_config.get("cmd")
            if not isinstance(command, str):
                raise _error(provider_type, "with non-string 'cmd'")
            spec = CommandSpec.from_cmd(command, **common)
        else:
            argv_value = type_config.get("argv")
            if type(argv_value) is not list or not all(
                isinstance(item, str) for item in argv_value
            ):
                raise _error(provider_type, "with non-string 'argv' array")
            spec = CommandSpec(tuple(argv_value), **common)
    except ProviderError:
        raise
    except (TypeError, ValueError) as error:
        raise _error(provider_type, f"with invalid command declaration: {error}") from error
    return selected_config, spec


def _command_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    services: ProviderFactoryServices,
) -> Provider:
    selected, spec = _command_declaration(config, type_config, "command")
    return CommandProvider(
        selected,
        spec,
        executor=services.command_executor,
        sandbox_hooks=services.sandbox_hooks,
        shell_warning=services.shell_warning,
        secret_provider=services.secret_provider,
        stderr_log=services.stderr_log,
    )


def _command_stream_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    services: ProviderFactoryServices,
) -> Provider:
    selected, spec = _command_declaration(config, type_config, "command-stream")
    buffer_value = type_config.get("buffer", {})
    if type(buffer_value) is not dict:
        raise _error("command-stream", "with non-object 'buffer'")
    capacity = _optional_int(
        buffer_value, "capacity", DEFAULT_RECORD_CAPACITY, "command-stream"
    )
    eviction_value = buffer_value.get("eviction", EvictionPolicy.DROP_OLDEST.value)
    try:
        eviction = EvictionPolicy(eviction_value)
    except (TypeError, ValueError) as error:
        raise _error(
            "command-stream",
            "with buffer.eviction outside drop-oldest|drop-newest|block|summarize",
        ) from error
    return CommandStreamProvider(
        selected,
        spec,
        executor=services.command_stream_executor,
        buffer_capacity=capacity,
        eviction=eviction,
        sandbox_hooks=services.sandbox_hooks,
        shell_warning=services.shell_warning,
        secret_provider=services.secret_provider,
        stderr_log=services.stderr_log,
    )


def _file_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    services: ProviderFactoryServices,
) -> Provider:
    path = type_config.get("path")
    if not isinstance(path, str) or not path:
        raise _error("file", "without non-empty 'path'")
    mode_value = type_config.get("mode", FileMode.READ.value)
    try:
        mode = FileMode(mode_value)
    except (TypeError, ValueError) as error:
        raise _error("file", "with mode outside read|tail") from error
    buffer_value = type_config.get("buffer", {})
    if type(buffer_value) is not dict:
        raise _error("file", "with non-object 'buffer'")
    capacity = _optional_int(
        buffer_value, "capacity", DEFAULT_RECORD_CAPACITY, "file"
    )
    eviction_value = buffer_value.get("eviction", EvictionPolicy.DROP_OLDEST.value)
    try:
        eviction = EvictionPolicy(eviction_value)
    except (TypeError, ValueError) as error:
        raise _error(
            "file",
            "with buffer.eviction outside drop-oldest|drop-newest|block|summarize",
        ) from error
    try:
        spec = FileSpec(
            path,
            mode,
            max_bytes=_optional_int(
                type_config, "max_bytes", 8 * 1024 * 1024, "file"
            ),
            parser=_parser_spec(type_config, "file"),
            encoding=_optional_text(type_config, "encoding", "utf-8", "file"),
            errors=_optional_text(type_config, "errors", "replace", "file"),
            max_parallel=type_config.get("max_parallel"),
        )
    except (TypeError, ValueError) as error:
        raise _error("file", f"with invalid declaration: {error}") from error
    return FileProvider(
        config,
        spec,
        executor=services.file_executor,
        buffer_capacity=capacity,
        eviction=eviction,
        secret_provider=services.secret_provider,
    )


def _system_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    _services: ProviderFactoryServices,
) -> Provider:
    metric_value = type_config.get("metric", SystemMetric.LOADAVG.value)
    try:
        metric = SystemMetric(metric_value)
    except (TypeError, ValueError) as error:
        choices = "|".join(item.value for item in SystemMetric)
        raise _error("system", f"with metric outside {choices}") from error
    path = type_config.get("path")
    if path is not None and (type(path) is not str or not path):
        raise _error("system", "with non-empty string 'path' when present")
    try:
        spec = SystemSpec(metric, path)
    except ValueError as error:
        raise _error("system", f"with invalid declaration: {error}") from error
    return SystemProvider(config, spec)


def _channel_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    services: ProviderFactoryServices,
) -> Provider:
    selector = type_config.get("channel")
    if not isinstance(selector, str) or not selector:
        raise _error("channel", "without non-empty 'channel'")
    if services.channel_hub is None:
        raise _error("channel", "without an application ChannelHub service")
    return ChannelProvider(config, services.channel_hub, selector, services.tag_types)


def _combined_factory(
    config: ProviderConfig,
    type_config: dict[str, Any],
    services: ProviderFactoryServices,
) -> Provider:
    sync_value = type_config.get("sync", CombinedSyncPolicy.LATEST_ALL.value)
    if sync_value == "sequence-window":
        raise _error(
            "combined",
            "with sequence-window sync: the draft declares no bounded window",
        )
    try:
        sync = CombinedSyncPolicy(sync_value)
    except (TypeError, ValueError) as error:
        raise _error(
            "combined", "with sync outside latest-all|latest-any|sequence-window"
        ) from error
    mode_value = type_config.get("mode", ProviderMode.PUSH.value)
    try:
        mode = ProviderMode(mode_value)
    except (TypeError, ValueError) as error:
        raise _error("combined", "with mode outside pull|push") from error
    sources = type_config.get("sources")
    if type(sources) is not list or len(sources) < 2:
        raise _error("combined", "without at least two 'sources'")
    members: list[str] = []
    for index, source in enumerate(sources):
        if (
            not isinstance(source, str)
            or not source.startswith("provider:")
            or not source.removeprefix("provider:")
        ):
            raise _error(
                "combined",
                f"with source {index} that is not a whole provider: reference",
            )
        members.append(source.removeprefix("provider:"))
    manager = services.provider_manager
    if manager is None:
        raise _error("combined", "without a ProviderManager service")
    for index, member in enumerate(members):
        if manager.lookup(member) is None:
            raise _error(
                "combined",
                f"with source {index} naming unknown provider {member!r}",
            )
    return CombinedProvider(config, manager, tuple(members), sync, mode)


def native_provider_registrations() -> tuple[ProviderRegistration, ...]:
    return (
        ProviderRegistration(
            "callable",
            ProviderMode.PULL,
            "replace",
            status="code-only; serialized callables are forbidden",
        ),
        ProviderRegistration(
            "channel", ProviderMode.PUSH, "append", _channel_factory
        ),
        ProviderRegistration(
            "combined",
            ProviderMode.PUSH,
            "declared",
            _combined_factory,
            mode_per_instance=True,
        ),
        ProviderRegistration(
            "command", ProviderMode.PULL, "replace", _command_factory
        ),
        ProviderRegistration(
            "command-stream",
            ProviderMode.PUSH,
            "append",
            _command_stream_factory,
        ),
        ProviderRegistration(
            "file",
            ProviderMode.PULL,
            "declared",
            _file_factory,
            mode_per_instance=True,
        ),
        ProviderRegistration("static", ProviderMode.PULL, "replace", _static_factory),
        ProviderRegistration("system", ProviderMode.PULL, "replace", _system_factory),
        ProviderRegistration(
            "test",
            ProviderMode.PUSH,
            "declared",
            _test_factory,
            mode_per_instance=True,
        ),
        ProviderRegistration(
            "timer",
            ProviderMode.PUSH,
            "replace",
            lambda config, _type_config, _services: TimerProvider(config),
        ),
    )


def register_native_providers(
    registry: ProviderRegistry,
) -> ProviderRegistrationResult:
    if not isinstance(registry, ProviderRegistry):
        raise TypeError("native provider registration requires a ProviderRegistry")
    for name in NATIVE_PROVIDER_NAMES:
        existing = registry.lookup(name)
        if existing is not None:
            return ProviderRegistrationResult(
                False,
                f"provider registration preflight found {name!r} from "
                f"{existing.origin!r}; no native providers registered",
            )
    for registration in native_provider_registrations():
        result = registry.add(registration)
        if not result.ok:
            return result
    return ProviderRegistrationResult(
        True, f"registered {len(NATIVE_PROVIDER_NAMES)} native provider types"
    )


__all__ = [
    "NATIVE_PROVIDER_NAMES",
    "ProviderFactory",
    "ProviderFactoryServices",
    "ProviderRegistration",
    "ProviderRegistrationResult",
    "ProviderRegistry",
    "native_provider_registrations",
    "register_native_providers",
    "valid_provider_type_name",
]

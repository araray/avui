"""Live Python provider-graph construction from stage-10 plans."""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Any, NoReturn

from avui.errors import ConfigurationError
from avui.data import (
    BackoffKind,
    CoalesceMode,
    OverlapPolicy,
    ProviderConfig,
    ProviderError,
    ProviderFactoryServices,
    ProviderManager,
    ProviderMode,
    Provider,
    ProviderRegistry,
    ProviderState,
    RetryConfig,
    native_provider_registrations,
)
from avui.events import ChannelHub
from avui.runtime import Application

from .construction import ConstructionPlan


class ProviderConstructionError(ConfigurationError):
    """A validated provider declaration cannot form a live provider."""

    def __init__(self, provider_id: str, object_path: str, detail: str) -> None:
        message = "config.provider-construction"
        if provider_id:
            message += f": provider {provider_id!r}"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.provider_id = provider_id
        self.object_path = object_path


@dataclass(frozen=True, slots=True)
class RuntimeProviderServices:
    registry: ProviderRegistry | None = None
    factories: ProviderFactoryServices = ProviderFactoryServices()

    def __post_init__(self) -> None:
        if self.registry is not None and not isinstance(
            self.registry, ProviderRegistry
        ):
            raise TypeError("runtime provider registry has the wrong type")
        if not isinstance(self.factories, ProviderFactoryServices):
            raise TypeError("runtime provider factory services have the wrong type")


class RuntimeProviderGraph:
    """Own provider manager, construction order, and reversible activation."""

    def __init__(self, application: Application) -> None:
        if not isinstance(application, Application):
            raise TypeError("runtime provider graph requires an Application")
        self.manager = ProviderManager(application)
        self._provider_order: list[str] = []
        self._started_order: list[str] = []
        self._started = False
        self._closed = False

    @property
    def provider_order(self) -> tuple[str, ...]:
        return tuple(self._provider_order)

    @property
    def started(self) -> bool:
        return self._started

    @property
    def closed(self) -> bool:
        return self._closed

    def start(self) -> None:
        if self._closed:
            raise ProviderError("-", "start closed graph", "*")
        if self._started:
            raise ProviderError(ProviderState.READY, "start graph twice", "*")
        self._started = True
        try:
            for identifier in reversed(self._provider_order):
                self._started_order.append(identifier)
                self.manager.start(identifier)
        except BaseException as error:
            try:
                self.stop()
            except BaseException as cleanup_error:
                raise BaseExceptionGroup(
                    "provider graph start and cleanup failed",
                    [error, cleanup_error],
                )
            raise

    async def start_async(self) -> None:
        if self._closed:
            raise ProviderError("-", "start closed graph", "*")
        if self._started:
            raise ProviderError(ProviderState.READY, "start graph twice", "*")
        self._started = True
        try:
            for identifier in reversed(self._provider_order):
                self._started_order.append(identifier)
                await self.manager.start_async(identifier)
        except BaseException as error:
            try:
                await self.stop_async()
            except BaseException as cleanup_error:
                raise BaseExceptionGroup(
                    "provider graph async start and cleanup failed",
                    [error, cleanup_error],
                )
            raise

    def stop(self) -> None:
        errors: list[BaseException] = []
        for identifier in self._started_order:
            provider = self.manager.lookup(identifier)
            if provider is not None and provider.state is not ProviderState.STOPPED:
                try:
                    self.manager.stop(identifier)
                except BaseException as error:
                    errors.append(error)
        self._started_order.clear()
        self._started = False
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("provider graph stop failed", errors)

    async def stop_async(self) -> None:
        errors: list[BaseException] = []
        for identifier in self._started_order:
            provider = self.manager.lookup(identifier)
            if provider is not None and provider.state is not ProviderState.STOPPED:
                try:
                    await self.manager.stop_async(identifier)
                except BaseException as error:
                    errors.append(error)
        self._started_order.clear()
        self._started = False
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("provider graph async stop failed", errors)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[BaseException] = []
        try:
            self.stop()
        except BaseException as error:
            errors.append(error)
        try:
            self.manager.close()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("provider graph close failed", errors)


def core_provider_registry() -> ProviderRegistry:
    """Return an isolated registry containing every built-in provider."""

    registry = ProviderRegistry()
    for registration in native_provider_registrations():
        result = registry.add(registration)
        if not result.ok:
            raise RuntimeError(result.diagnostic)
    return registry


def _fail(provider_id: str, object_path: str, detail: str) -> NoReturn:
    raise ProviderConstructionError(provider_id, object_path, detail)


def _milliseconds(
    value: object,
    provider_id: str,
    object_path: str,
    *,
    positive: bool,
) -> int:
    if type(value) not in {int, float}:
        _fail(provider_id, object_path, "expected seconds as a number")
    seconds = float(value) if isinstance(value, (int, float)) else 0.0
    if not math.isfinite(seconds) or seconds < 0 or (positive and seconds == 0):
        _fail(
            provider_id,
            object_path,
            (
                "expected a positive finite duration"
                if positive
                else "expected a non-negative finite duration"
            ),
        )
    scaled = seconds * 1000
    if scaled > 2**63 - 1:
        _fail(provider_id, object_path, "duration exceeds the runtime bound")
    result = math.floor(scaled + 0.5)
    if positive and result <= 0:
        _fail(
            provider_id,
            object_path,
            "duration is below the runtime's one-millisecond resolution",
        )
    return result


def _uint32(
    value: object, provider_id: str, object_path: str, *, positive: bool
) -> int:
    if type(value) is not int or value < 0:
        _fail(provider_id, object_path, "expected a non-negative integer")
    if (positive and value == 0) or value > 2**32 - 1:
        _fail(
            provider_id,
            object_path,
            (
                "expected an integer in [1,4294967295]"
                if positive
                else "integer exceeds the runtime bound"
            ),
        )
    return value


_COMMON_MEMBERS = frozenset(
    {
        "coalesce",
        "initial_delay",
        "interval",
        "interval_from",
        "jitter",
        "merge",
        "overlap",
        "retry",
        "run_on_start",
        "stale_after",
        "timeout",
        "type",
    }
)
_TYPE_MEMBERS = {
    "static": frozenset({"value"}),
    "callable": frozenset({"max_parallel"}),
    "file": frozenset(
        {
            "buffer",
            "encoding",
            "errors",
            "max_bytes",
            "mode",
            "max_parallel",
            "parser",
            "path",
        }
    ),
    "command": frozenset(
        {
            "argv",
            "cmd",
            "command",
            "cwd",
            "encoding",
            "env",
            "env_clear",
            "errors",
            "kill_grace_ms",
            "max_output",
            "max_parallel",
            "ok_exit_codes",
            "parser",
            "sandbox_hook",
            "shell",
            "stderr",
        }
    ),
    "command-stream": frozenset(
        {
            "argv",
            "buffer",
            "cmd",
            "command",
            "cwd",
            "encoding",
            "env",
            "env_clear",
            "errors",
            "kill_grace_ms",
            "max_output",
            "max_parallel",
            "ok_exit_codes",
            "parser",
            "sandbox_hook",
            "shell",
            "stderr",
        }
    ),
    "system": frozenset({"metric", "path"}),
    "channel": frozenset({"channel"}),
    "combined": frozenset({"mode", "sources", "sync"}),
    "test": frozenset({"mode", "repeat", "steps"}),
    "timer": frozenset(),
}


def _reject_unconsumed(
    declaration: dict[str, Any],
    provider_type: str,
    provider_id: str,
    object_path: str,
) -> None:
    allowed = _COMMON_MEMBERS | _TYPE_MEMBERS.get(provider_type, frozenset())
    for member in declaration:
        if member.startswith("x-"):
            continue
        if member not in allowed:
            _fail(
                provider_id,
                f"{object_path}/{member}",
                f"provider type {provider_type!r} has no live adapter for this field",
            )


def _provider_config(
    identifier: str,
    declaration: dict[str, Any],
    mode: ProviderMode,
    default_merge: str,
    object_path: str,
) -> ProviderConfig:
    provider_type = declaration["type"]
    selected_merge = "replace" if default_merge == "declared" else default_merge
    selected_coalesce = (
        CoalesceMode.APPEND_CONCAT
        if selected_merge == "append"
        else CoalesceMode.LATEST_VALUE
    )
    if "mode" in declaration:
        spelling = declaration["mode"]
        if provider_type in {"combined", "test"} and spelling in {"pull", "push"}:
            mode = ProviderMode(spelling)
        elif provider_type == "file" and spelling in {"read", "tail"}:
            mode = ProviderMode.PULL if spelling == "read" else ProviderMode.PUSH
    interval_ms = (
        _milliseconds(
            declaration["interval"],
            identifier,
            f"{object_path}/interval",
            positive=True,
        )
        if "interval" in declaration
        else None
    )
    initial_delay_ms = (
        _milliseconds(
            declaration["initial_delay"],
            identifier,
            f"{object_path}/initial_delay",
            positive=False,
        )
        if "initial_delay" in declaration
        else 0
    )
    timeout_ms = (
        _milliseconds(
            declaration["timeout"],
            identifier,
            f"{object_path}/timeout",
            positive=True,
        )
        if "timeout" in declaration
        else 30_000
    )
    stale_after_ms = (
        _milliseconds(
            declaration["stale_after"],
            identifier,
            f"{object_path}/stale_after",
            positive=True,
        )
        if "stale_after" in declaration
        else None
    )
    retry_value = declaration.get("retry", {})
    if not isinstance(retry_value, dict):
        _fail(identifier, f"{object_path}/retry", "expected an object")
    retry = RetryConfig(
        max_failures=(
            _uint32(
                retry_value["max"],
                identifier,
                f"{object_path}/retry/max",
                positive=True,
            )
            if "max" in retry_value
            else 3
        ),
        backoff=BackoffKind(retry_value.get("backoff", "exponential")),
        base_ms=(
            _milliseconds(
                retry_value["base"],
                identifier,
                f"{object_path}/retry/base",
                positive=True,
            )
            if "base" in retry_value
            else 1000
        ),
        cap_ms=(
            _milliseconds(
                retry_value["cap"],
                identifier,
                f"{object_path}/retry/cap",
                positive=True,
            )
            if "cap" in retry_value
            else 30_000
        ),
    )
    if "merge" in declaration:
        selected_merge = declaration["merge"]
    if "coalesce" in declaration:
        selected_coalesce = CoalesceMode(declaration["coalesce"])
    return ProviderConfig(
        id=identifier,
        mode=mode,
        interval_ms=interval_ms,
        interval_from_start=declaration.get("interval_from", "end") == "start",
        initial_delay_ms=initial_delay_ms,
        run_on_start=declaration.get("run_on_start", True),
        timeout_ms=timeout_ms,
        jitter=float(declaration.get("jitter", 0.10)),
        retry=retry,
        stale_after_ms=stale_after_ms,
        overlap=OverlapPolicy(declaration.get("overlap", "skip")),
        coalesce=selected_coalesce,
        default_merge=selected_merge,
    )


def instantiate_provider_graph(
    plan: ConstructionPlan,
    application: Application,
    services: RuntimeProviderServices | None = None,
) -> RuntimeProviderGraph:
    """Construct all providers exactly once in dependency order."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("provider graph construction requires a ConstructionPlan")
    if not isinstance(application, Application):
        raise TypeError("provider graph construction requires an Application")
    selected_services = services or RuntimeProviderServices()
    if not isinstance(selected_services, RuntimeProviderServices):
        raise TypeError("provider graph services have the wrong type")
    declarations = plan.value.get("declarations")
    if not isinstance(declarations, dict):
        _fail("", "/declarations", "plan declarations must be an object")
    providers = declarations.get("providers")
    if not isinstance(providers, dict):
        _fail(
            "",
            "/declarations/providers",
            "plan provider declarations must be an object",
        )
    order = plan.value.get("provider_order")
    if not isinstance(order, list):
        _fail("", "/provider_order", "plan provider order must be an array")
    registry = selected_services.registry or core_provider_registry()
    graph = RuntimeProviderGraph(application)
    try:
        _populate_provider_graph(
            graph,
            providers,
            order,
            registry,
            selected_services.factories,
        )
    except BaseException as error:
        try:
            graph.close()
        except BaseException as cleanup_error:
            raise BaseExceptionGroup(
                "provider graph construction and cleanup failed",
                [error, cleanup_error],
            )
        raise
    return graph


def _populate_provider_graph(
    graph: RuntimeProviderGraph,
    providers: dict[str, Any],
    order: list[Any],
    registry: ProviderRegistry,
    factories: ProviderFactoryServices,
) -> None:
    constructed: set[str] = set()
    for index, raw_identifier in enumerate(order):
        order_path = f"/provider_order/{index}"
        if not isinstance(raw_identifier, str):
            _fail("", order_path, "provider order entry must be a string")
        identifier = raw_identifier
        declaration = providers.get(identifier)
        if declaration is None:
            _fail(identifier, order_path, "provider order names no declaration")
        if identifier in constructed:
            _fail(identifier, order_path, "duplicate provider order entry")
        constructed.add(identifier)
        object_path = f"/declarations/providers/{identifier}"
        if not isinstance(declaration, dict) or not isinstance(
            declaration.get("type"), str
        ):
            _fail(identifier, object_path, "provider declaration requires a type")
        provider_type = declaration["type"]
        registration = registry.lookup(provider_type)
        if registration is None:
            _fail(
                identifier,
                f"{object_path}/type",
                f"provider type {provider_type!r} is not registered",
            )
        provider: Provider | None = None
        registered = False
        try:
            if registration.origin == "core":
                _reject_unconsumed(
                    declaration, provider_type, identifier, object_path
                )
            config = _provider_config(
                identifier,
                declaration,
                registration.mode,
                registration.default_merge,
                object_path,
            )
            selected_factories = replace(
                factories,
                provider_manager=graph.manager,
            )
            provider = registry.create(
                provider_type, config, declaration, selected_factories
            )
            if not isinstance(provider, Provider):
                raise TypeError("provider factory returned the wrong type")
            if (
                "merge" in declaration
                and provider.config.default_merge != declaration["merge"]
            ):
                _fail(
                    identifier,
                    f"{object_path}/merge",
                    f"provider type {provider_type!r} does not support the declared merge policy",
                )
            if (
                "coalesce" in declaration
                and provider.config.coalesce
                is not CoalesceMode(declaration["coalesce"])
            ):
                _fail(
                    identifier,
                    f"{object_path}/coalesce",
                    f"provider type {provider_type!r} cannot honor the declared coalescing policy",
                )
            graph.manager.add(provider)
            registered = True
        except BaseException as error:
            failure: BaseException = error
            if not isinstance(error, ProviderConstructionError) and isinstance(
                error, (TypeError, ValueError, RuntimeError)
            ):
                failure = ProviderConstructionError(
                    identifier, object_path, str(error)
                )
            if provider is not None and not registered:
                try:
                    provider.stop("construction-failed")
                except BaseException as cleanup_error:
                    raise BaseExceptionGroup(
                        "provider construction and cleanup failed",
                        [failure, cleanup_error],
                    )
            if failure is error:
                raise
            raise failure from error
        graph._provider_order.append(identifier)
    if len(constructed) != len(providers):
        missing = min(set(providers) - constructed)
        _fail(
            missing,
            f"/declarations/providers/{missing}",
            "provider declaration is absent from provider_order",
        )


def application_channel_services(
    channel_hub: ChannelHub,
    services: ProviderFactoryServices | None = None,
) -> ProviderFactoryServices:
    """Attach the mandatory application channel service to factory services."""

    if not isinstance(channel_hub, ChannelHub):
        raise TypeError("application channel services require a ChannelHub")
    selected = services or ProviderFactoryServices()
    return replace(selected, channel_hub=channel_hub)


__all__ = [
    "ProviderConstructionError",
    "RuntimeProviderGraph",
    "RuntimeProviderServices",
    "application_channel_services",
    "core_provider_registry",
    "instantiate_provider_graph",
]

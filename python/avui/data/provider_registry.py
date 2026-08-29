"""Stable registered names for native provider factories."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .provider import Provider, ProviderConfig, ProviderError, ProviderMode
from .providers import (
    StaticProvider,
    TestProvider,
    TestStep,
    TestStepKind,
    TimerProvider,
)


ProviderFactory = Callable[[ProviderConfig, dict[str, Any]], Provider]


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
    ) -> Provider:
        registration = self.lookup(name)
        if registration is None:
            raise ProviderError("-", "create unregistered provider type", name)
        if not isinstance(config, ProviderConfig):
            raise TypeError("provider factory requires a ProviderConfig")
        selected = {} if type_config is None else type_config
        if type(selected) is not dict:
            raise TypeError("provider type configuration must be an object")
        if registration.configured_factory is None:
            raise ProviderError(
                "-",
                f"create code-only type; status: {registration.status}",
                name,
            )
        return registration.configured_factory(config, selected)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._registrations))

    def __len__(self) -> int:
        return len(self._registrations)


NATIVE_PROVIDER_NAMES = ("callable", "static", "test", "timer")


def _static_factory(config: ProviderConfig, type_config: dict[str, Any]) -> Provider:
    if "value" not in type_config:
        raise ProviderError("-", "configure static provider without value", "static")
    return StaticProvider(config, type_config["value"])


def _test_factory(config: ProviderConfig, type_config: dict[str, Any]) -> Provider:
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


def native_provider_registrations() -> tuple[ProviderRegistration, ...]:
    return (
        ProviderRegistration(
            "callable",
            ProviderMode.PULL,
            "replace",
            status="code-only; serialized callables are forbidden",
        ),
        ProviderRegistration("static", ProviderMode.PULL, "replace", _static_factory),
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
            lambda config, _type_config: TimerProvider(config),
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
    "ProviderRegistration",
    "ProviderRegistrationResult",
    "ProviderRegistry",
    "native_provider_registrations",
    "register_native_providers",
    "valid_provider_type_name",
]

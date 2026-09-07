"""Scoped dependency-injection container (AVUI-PLG-017…021).

The framework's own dependencies are injectable services, not hard-wired
singletons (spec file 13 §14.3.5): clock, diagnostics sink, scheduler, worker
executors, filesystem, HTTP client, secrets provider, and application-defined
services resolve through a container with the five normative scopes of
Table 14.15 — ``process``, ``application``, ``view``, ``widget``, and
``command``.

Two container invariants are normative and tested:

- Disposal is deterministic: when a scope ends, its services are disposed in
  exact reverse order of construction, so a service can rely on its
  dependencies still being alive during its own teardown (AVUI-PLG-020).
- Cycles are construction errors: the container builds the dependency graph
  at resolution time and a cycle fails with an error naming the full cycle
  path, never a deadlock or a partially constructed service (AVUI-PLG-021).

There is no ambient service-locator global: every container is constructed
and owned explicitly by the host, and importing this module has no side
effects.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from avui.errors import LifecycleError

DEFAULT_MAX_SERVICES_PER_SCOPE: int = 256
DEFAULT_MAX_RESOLUTION_DEPTH: int = 16
MAX_KEY_BYTES: int = 128
MAX_CONTEXT_KEYS: int = 32


class ServiceScope(str, Enum):
    """The five normative DI scopes of Table 14.15."""

    PROCESS = "process"
    APPLICATION = "application"
    VIEW = "view"
    WIDGET = "widget"
    COMMAND = "command"

    @property
    def rank(self) -> int:
        """Lifetime width: 0 = process (widest) … 4 = command (narrowest)."""

        return _SCOPE_RANK[self]


_SCOPE_RANK: dict[ServiceScope, int] = {
    ServiceScope.PROCESS: 0,
    ServiceScope.APPLICATION: 1,
    ServiceScope.VIEW: 2,
    ServiceScope.WIDGET: 3,
    ServiceScope.COMMAND: 4,
}


class ServiceError(LifecycleError):
    """A service registration, resolution, or disposal contract failure."""

    default_code = "capability.service"


def _checked_key_name(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ServiceError(
            "service key name must be non-empty text",
            code="capability.service.invalid_key",
            context={"field": "name"},
            remediation="Register services under a stable non-empty name.",
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as error:
        raise ServiceError(
            "service key name must be valid Unicode",
            code="capability.service.invalid_key",
            context={"field": "name"},
        ) from error
    if len(encoded) > MAX_KEY_BYTES or any(code < 0x20 for code in encoded):
        raise ServiceError(
            "service key name must be bounded control-free text",
            code="capability.service.invalid_key",
            context={"field": "name"},
        )
    return value


@dataclass(frozen=True, slots=True)
class ServiceKey:
    """A registered service identity: stable name plus declared type."""

    name: str
    service_type: type | None = None

    def __post_init__(self) -> None:
        _checked_key_name(self.name)
        if self.service_type is not None and not isinstance(self.service_type, type):
            raise ServiceError(
                "service key type must be a type or None",
                code="capability.service.invalid_key",
                context={"field": "type"},
            )

    def spelling(self) -> str:
        if self.service_type is None:
            return self.name
        return f"{self.name}:{self.service_type.__name__}"


@dataclass(frozen=True, slots=True)
class ServiceRegistration:
    """One injectable service: scope, factory, and optional disposer."""

    key: ServiceKey
    scope: ServiceScope
    factory: Callable[["ServiceResolver"], object]
    disposer: Callable[[object], None] | None = None
    summary: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.key, ServiceKey):
            raise ServiceError(
                "service registration key must be a ServiceKey",
                code="capability.service.invalid_registration",
            )
        if not isinstance(self.scope, ServiceScope):
            raise ServiceError(
                "service registration scope must be a ServiceScope",
                code="capability.service.invalid_registration",
                context={"service": self.key.spelling()},
            )
        if not callable(self.factory):
            raise ServiceError(
                "service factory must be callable",
                code="capability.service.invalid_registration",
                context={"service": self.key.spelling()},
            )
        if self.disposer is not None and not callable(self.disposer):
            raise ServiceError(
                "service disposer must be callable or None",
                code="capability.service.invalid_registration",
                context={"service": self.key.spelling()},
            )
        if len(self.summary.encode("utf-8", "replace")) > MAX_KEY_BYTES:
            raise ServiceError(
                "service summary must be bounded text",
                code="capability.service.invalid_registration",
                context={"service": self.key.spelling()},
            )


@dataclass(frozen=True, slots=True)
class ServiceOverrideDiagnostic:
    """A never-silent override of an existing registration (Table 14.11)."""

    service: str
    replaced_summary: str
    replacing_summary: str


class ServiceResolver:
    """The factory-facing view of one container hierarchy."""

    def __init__(
        self,
        container: "ServiceContainer",
        chain: tuple[str, ...] = (),
    ) -> None:
        self._container = container
        self._chain = chain

    def resolve(self, key: ServiceKey | str) -> object:
        return self._container._resolve_chain(key, self._chain)

    @property
    def scope(self) -> ServiceScope:
        return self._container.scope

    @property
    def context(self) -> Mapping[str, Any]:
        return self._container.context


class ServiceContainer:
    """One bounded DI scope in a parent-linked container tree."""

    _closed: bool = False

    def __init__(
        self,
        scope: ServiceScope,
        name: str,
        parent: "ServiceContainer | None" = None,
        *,
        context: Mapping[str, Any] | None = None,
        max_services: int = DEFAULT_MAX_SERVICES_PER_SCOPE,
        max_resolution_depth: int = DEFAULT_MAX_RESOLUTION_DEPTH,
    ) -> None:
        if not isinstance(scope, ServiceScope):
            raise ServiceError(
                "container scope must be a ServiceScope",
                code="capability.service.invalid_container",
            )
        if parent is not None:
            if not isinstance(parent, ServiceContainer):
                raise ServiceError(
                    "container parent must be a ServiceContainer or None",
                    code="capability.service.invalid_container",
                )
            if scope.rank <= parent.scope.rank:
                raise ServiceError(
                    "child container scope must be narrower than its parent",
                    code="capability.service.invalid_container",
                    context={
                        "parent_scope": parent.scope.value,
                        "child_scope": scope.value,
                    },
                )
            if parent._closed:
                raise ServiceError(
                    "cannot create a child under a closed container",
                    code="capability.service.closed",
                )
        if type(max_services) is not int or not 1 <= max_services <= 4096:
            raise ServiceError(
                "container service bound is invalid",
                code="capability.service.invalid_container",
            )
        if (
            type(max_resolution_depth) is not int
            or not 1 <= max_resolution_depth <= 64
        ):
            raise ServiceError(
                "container resolution depth bound is invalid",
                code="capability.service.invalid_container",
            )
        _checked_key_name(name)
        selected_context: dict[str, Any] = {}
        if context is not None:
            if not isinstance(context, Mapping) or len(context) > MAX_CONTEXT_KEYS:
                raise ServiceError(
                    "container context must be a bounded mapping",
                    code="capability.service.invalid_container",
                )
            for key, value in context.items():
                _checked_key_name(key)
                selected_context[key] = value
        self._scope = scope
        self._name = name
        self._parent = parent
        self._context: Mapping[str, Any] = dict(selected_context)
        self._max_services = max_services
        self._max_resolution_depth = max_resolution_depth
        self._registrations: dict[str, ServiceRegistration] = {}
        # Construction order is retained: teardown runs in exact reverse.
        self._constructed: list[tuple[ServiceKey, object]] = []
        self._instances: dict[str, object] = {}
        self._children: list[ServiceContainer] = []
        self._closed = False
        if parent is not None:
            parent._children.append(self)

    # -- structure ---------------------------------------------------------

    @property
    def scope(self) -> ServiceScope:
        return self._scope

    @property
    def name(self) -> str:
        return self._name

    @property
    def parent(self) -> "ServiceContainer | None":
        return self._parent

    @property
    def context(self) -> Mapping[str, Any]:
        return self._context

    @property
    def instance_count(self) -> int:
        return len(self._constructed)

    @property
    def child_count(self) -> int:
        return len(self._children)

    def create_child(
        self,
        scope: ServiceScope,
        name: str,
        *,
        context: Mapping[str, Any] | None = None,
    ) -> "ServiceContainer":
        return ServiceContainer(
            scope,
            name,
            self,
            context=context,
            max_services=self._max_services,
            max_resolution_depth=self._max_resolution_depth,
        )

    def resolver(self) -> ServiceResolver:
        return ServiceResolver(self)

    def attach_to_scope(self, runtime_scope: object) -> None:
        """Make this container's teardown participate in a runtime scope.

        The host passes a ``avui.runtime.scope.Scope``; container close is
        registered as a scope cleanup so scope teardown participates in the
        aggregated cleanup of the application shutdown path. The process
        scope (widest lifetime) has no runtime ``ScopeKind`` twin — the
        runtime diagnostics corpus freezes the runtime kind set — so the
        host owns the process container directly.
        """

        attach = getattr(runtime_scope, "on_cleanup", None)
        if not callable(attach):
            raise ServiceError(
                "runtime scope does not support cleanup registration",
                code="capability.service.invalid_container",
            )
        attach(self.close)

    # -- registration ------------------------------------------------------

    def register(
        self,
        registration: ServiceRegistration,
        *,
        override: bool = False,
    ) -> ServiceOverrideDiagnostic | None:
        """Atomically add one registration; duplicates fail naming both.

        An override is never silent: it returns a diagnostic identifying the
        replaced and replacing registrations. An override applies to future
        constructions only; already-constructed instances stay owned until
        this scope closes.
        """

        self._require_open()
        if not isinstance(registration, ServiceRegistration):
            raise ServiceError(
                "register requires a ServiceRegistration",
                code="capability.service.invalid_registration",
            )
        if registration.scope is not self._scope:
            raise ServiceError(
                "registration scope must match the container scope",
                code="capability.service.scope_mismatch",
                context={
                    "service": registration.key.spelling(),
                    "registration_scope": registration.scope.value,
                    "container_scope": self._scope.value,
                },
                remediation=(
                    "Register each service in the container whose scope owns "
                    "its Table 14.15 lifetime."
                ),
            )
        if len(self._registrations) >= self._max_services and (
            registration.key.name not in self._registrations
        ):
            raise ServiceError(
                "service registration bound reached for this scope",
                code="capability.service.bound",
                context={"scope": self._scope.value, "bound": self._max_services},
            )
        existing = self._registrations.get(registration.key.name)
        if existing is not None:
            if not override:
                raise ServiceError(
                    "service already registered in this scope",
                    code="capability.service.duplicate",
                    context={
                        "service": registration.key.spelling(),
                        "existing_summary": existing.summary,
                        "incoming_summary": registration.summary,
                    },
                    remediation=(
                        "Pass override=True to replace the registration "
                        "deliberately; the replacement is diagnosed, never "
                        "silent."
                    ),
                )
            self._registrations[registration.key.name] = registration
            return ServiceOverrideDiagnostic(
                registration.key.spelling(),
                existing.summary,
                registration.summary,
            )
        self._registrations[registration.key.name] = registration
        return None

    def registration(self, key: ServiceKey | str) -> ServiceRegistration | None:
        """Find the registration visible from this scope, or None."""

        name = key.name if isinstance(key, ServiceKey) else _checked_key_name(key)
        container: ServiceContainer | None = self
        while container is not None:
            found = container._registrations.get(name)
            if found is not None:
                return found
            container = container._parent
        return None

    # -- resolution --------------------------------------------------------

    def resolve(self, key: ServiceKey | str) -> object:
        self._require_open()
        name = key.name if isinstance(key, ServiceKey) else _checked_key_name(key)
        return self._resolve_chain(ServiceKey(name), ())

    def _resolve_chain(
        self,
        key: ServiceKey | str,
        chain: Sequence[str],
    ) -> object:
        self._require_open()
        name = key.name if isinstance(key, ServiceKey) else _checked_key_name(key)
        if name in chain:
            cycle = [*chain[chain.index(name) :], name]
            raise ServiceError(
                "dependency cycle detected at resolution time",
                code="capability.service.cycle",
                context={"cycle": cycle},
                remediation=(
                    "Break the cycle: every dependency edge must point from a "
                    "service to a strictly earlier-constructed service."
                ),
            )
        if len(chain) >= self._max_resolution_depth:
            raise ServiceError(
                "service resolution depth bound reached",
                code="capability.service.depth",
                context={"bound": self._max_resolution_depth, "chain": list(chain)},
            )
        registration = self.registration(key)
        if registration is None:
            raise ServiceError(
                "service is not registered",
                code="capability.service.missing",
                context={"service": key.spelling() if isinstance(key, ServiceKey) else key},
                remediation="Register the service before resolving it.",
            )
        if registration.scope.rank > self._scope.rank:
            raise ServiceError(
                "service lifetime is narrower than the requesting scope",
                code="capability.service.lifetime",
                context={
                    "service": (
                        key.spelling() if isinstance(key, ServiceKey) else key
                    ),
                    "service_scope": registration.scope.value,
                    "requesting_scope": self._scope.value,
                },
                remediation=(
                    "Resolve shorter-lived services only from scopes whose "
                    "lifetime is bounded by the service's scope."
                ),
            )
        owner = self._owning_container(registration)
        cached = owner._instances.get(name)
        if cached is not None:
            return cached
        return owner._construct(registration, chain)

    def _owning_container(
        self, registration: ServiceRegistration
    ) -> "ServiceContainer":
        container: ServiceContainer | None = self
        while container is not None:
            if container._registrations.get(registration.key.name) is registration:
                return container
            container = container._parent
        raise ServiceError(
            "service registration lost from the container tree",
            code="capability.service.missing",
            context={"service": registration.key.spelling()},
        )

    def _construct(
        self,
        registration: ServiceRegistration,
        chain: Sequence[str],
    ) -> object:
        if len(self._constructed) >= self._max_services:
            raise ServiceError(
                "service instance bound reached for this scope",
                code="capability.service.bound",
                context={"scope": self._scope.value, "bound": self._max_services},
            )
        if registration.key.name in self._instances:
            # Re-entrant construction of the same key: a cycle through a
            # partially constructed singleton.
            cycle = [*chain, registration.key.name]
            raise ServiceError(
                "dependency cycle detected at resolution time",
                code="capability.service.cycle",
                context={"cycle": cycle},
            )
        factory_resolver = ServiceResolver(
            self, (*chain, registration.key.name)
        )
        try:
            instance = registration.factory(factory_resolver)
        except ServiceError:
            raise
        except Exception as error:
            raise ServiceError(
                "service factory failed",
                code="capability.service.construction_failed",
                context={"service": registration.key.spelling()},
                remediation="Inspect the service factory failure cause.",
            ) from error
        declared = registration.key.service_type
        if declared is not None and not isinstance(instance, declared):
            raise ServiceError(
                "constructed service does not satisfy its declared type",
                code="capability.service.invalid_instance",
                context={
                    "service": registration.key.spelling(),
                    "declared_type": declared.__name__,
                    "actual_type": type(instance).__name__,
                },
                remediation="Return an instance of the declared service type.",
            )
        self._constructed.append((registration.key, instance))
        self._instances[registration.key.name] = instance
        return instance

    # -- teardown ----------------------------------------------------------

    def close(self) -> None:
        """Dispose constructed services in exact reverse construction order.

        Child scopes close before their parent, so a service can rely on its
        dependencies still being alive during its own teardown. Disposal is
        exhaustive: a failing disposer never prevents the remaining teardown,
        and all failures are raised together afterwards. Idempotent.
        """

        if self._closed:
            return
        self._closed = True
        errors: list[BaseException] = []
        for child in self._children:
            try:
                child.close()
            except ServiceDisposalError as error:
                errors.extend(error.errors)
            except Exception as error:  # noqa: BLE001 - teardown is exhaustive
                errors.append(error)
        self._children.clear()
        for key, instance in reversed(self._constructed):
            registration = self._registrations.get(key.name)
            disposer = (
                registration.disposer if registration is not None else None
            )
            try:
                if disposer is not None:
                    disposer(instance)
                else:
                    closer = getattr(instance, "close", None)
                    if callable(closer):
                        closer()
            except Exception as error:  # noqa: BLE001 - teardown is exhaustive
                errors.append(error)
        self._constructed.clear()
        self._instances.clear()
        self._registrations.clear()
        if errors:
            raise ServiceDisposalError(tuple(errors))

    @property
    def closed(self) -> bool:
        return self._closed

    def constructed_keys(self) -> tuple[str, ...]:
        """Construction order key names (retained-owner/leak checks)."""

        return tuple(key.name for key, _instance in self._constructed)

    def __iter__(self) -> Iterator[ServiceContainer]:
        return iter(tuple(self._children))

    def _require_open(self) -> None:
        if self._closed:
            raise ServiceError(
                "service container is closed",
                code="capability.service.closed",
                remediation="Construct a new container for the next scope.",
            )


class ServiceDisposalError(LifecycleError):
    """One or more service disposers failed; teardown still completed."""

    default_code = "capability.service.disposal"

    def __init__(self, errors: tuple[BaseException, ...]) -> None:
        self.errors = errors
        super().__init__(f"{len(errors)} service disposer(s) failed")


__all__ = [
    "DEFAULT_MAX_RESOLUTION_DEPTH",
    "DEFAULT_MAX_SERVICES_PER_SCOPE",
    "MAX_KEY_BYTES",
    "ServiceContainer",
    "ServiceDisposalError",
    "ServiceError",
    "ServiceKey",
    "ServiceOverrideDiagnostic",
    "ServiceRegistration",
    "ServiceResolver",
    "ServiceScope",
]

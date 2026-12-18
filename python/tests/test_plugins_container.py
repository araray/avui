"""Focused tests for the scoped DI container (AVUI-PLG-017…021)."""

from __future__ import annotations

import gc
import weakref

import pytest

from avui.plugins.container import (
    ServiceContainer,
    ServiceDisposalError,
    ServiceError,
    ServiceKey,
    ServiceRegistration,
    ServiceScope,
)


class Clock:
    pass


def _registration(
    name: str,
    scope: ServiceScope,
    factory=None,
    *,
    service_type: type | None = None,
    disposer=None,
    summary: str = "",
) -> ServiceRegistration:
    if factory is None:
        factory = lambda _resolver: Clock()  # noqa: E731 - test factory
    return ServiceRegistration(
        ServiceKey(name, service_type),
        scope,
        factory,
        disposer,
        summary,
    )


def test_five_normative_scopes_exist() -> None:
    assert {scope.value for scope in ServiceScope} == {
        "process",
        "application",
        "view",
        "widget",
        "command",
    }
    ranks = [scope.rank for scope in ServiceScope]
    assert ranks == sorted(ranks)


def test_nested_scope_resolution_walks_to_the_owning_container() -> None:
    process = ServiceContainer(ServiceScope.PROCESS, "process")
    application = process.create_child(ServiceScope.APPLICATION, "app")
    view = application.create_child(ServiceScope.VIEW, "main")

    process.register(_registration("shared", ServiceScope.PROCESS))
    shared = process.resolve("shared")

    assert view.resolve("shared") is shared


def test_child_shadows_parent_registration() -> None:
    process = ServiceContainer(ServiceScope.PROCESS, "process")
    application = process.create_child(ServiceScope.APPLICATION, "app")

    process.register(
        _registration("clock", ServiceScope.PROCESS, lambda _r: "process-clock")
    )
    application.register(
        _registration("clock", ServiceScope.APPLICATION, lambda _r: "app-clock")
    )

    assert application.resolve("clock") == "app-clock"
    assert process.resolve("clock") == "process-clock"


def test_duplicate_registration_fails_atomically_with_both_sides() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")
    container.register(
        _registration("clock", ServiceScope.APPLICATION, summary="existing")
    )
    with pytest.raises(ServiceError) as excinfo:
        container.register(
            _registration("clock", ServiceScope.APPLICATION, summary="incoming")
        )
    error = excinfo.value
    assert error.code == "capability.service.duplicate"
    assert error.context["existing_summary"] == "existing"
    assert error.context["incoming_summary"] == "incoming"
    # Atomic: the original registration is untouched.
    assert container.resolve("clock") is not None


# Covers AVUI-PLG-018: services swap to doubles without monkey-patching.
def test_override_is_explicit_and_never_silent() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")
    container.register(
        _registration("clock", ServiceScope.APPLICATION, summary="first")
    )
    diagnostic = container.register(
        _registration("clock", ServiceScope.APPLICATION, summary="second"),
        override=True,
    )
    assert diagnostic is not None
    assert diagnostic.service == "clock"
    assert diagnostic.replaced_summary == "first"
    assert diagnostic.replacing_summary == "second"
    assert container.resolve("clock") is not None


def test_registration_scope_must_match_container_scope() -> None:
    application = ServiceContainer(ServiceScope.APPLICATION, "app")
    with pytest.raises(ServiceError) as excinfo:
        application.register(_registration("per-view", ServiceScope.VIEW))
    assert excinfo.value.code == "capability.service.scope_mismatch"


# Covers AVUI-PLG-021: cycles fail at resolution naming the full path.
def test_cycle_fails_naming_the_full_path() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")

    def a_factory(resolver: object) -> object:
        return resolver.resolve("b")  # type: ignore[attr-defined]

    def b_factory(resolver: object) -> object:
        return resolver.resolve("a")  # type: ignore[attr-defined]

    container.register(
        ServiceRegistration(ServiceKey("a"), ServiceScope.APPLICATION, a_factory)
    )
    container.register(
        ServiceRegistration(ServiceKey("b"), ServiceScope.APPLICATION, b_factory)
    )
    with pytest.raises(ServiceError) as excinfo:
        container.resolve("a")
    assert excinfo.value.code == "capability.service.cycle"
    assert excinfo.value.context["cycle"] == ["a", "b", "a"]


def test_missing_service_is_a_structured_error() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")
    with pytest.raises(ServiceError) as excinfo:
        container.resolve("nope")
    assert excinfo.value.code == "capability.service.missing"
    assert excinfo.value.context["service"] == "nope"


def test_declared_type_is_enforced_on_construction() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")
    container.register(
        _registration(
            "clock",
            ServiceScope.APPLICATION,
            lambda _r: "not-a-clock",
            service_type=Clock,
        )
    )
    with pytest.raises(ServiceError) as excinfo:
        container.resolve("clock")
    assert excinfo.value.code == "capability.service.invalid_instance"
    assert excinfo.value.context["declared_type"] == "Clock"


def test_lifetime_enforcement_prevents_capturing_shorter_scopes() -> None:
    # Command-scoped services are invisible to the longer-lived application
    # scope: they can never be captured by a wider-lifetime service.
    application = ServiceContainer(ServiceScope.APPLICATION, "app")
    command = application.create_child(ServiceScope.COMMAND, "invocation")
    command.register(_registration("per-invocation", ServiceScope.COMMAND))

    with pytest.raises(ServiceError) as excinfo:
        application.resolve("per-invocation")
    assert excinfo.value.code == "capability.service.missing"
    # The narrower scope may resolve the wider-lifetime service.
    application.register(_registration("wide", ServiceScope.APPLICATION))
    assert command.resolve("wide") is not None


def test_command_scope_singleton_is_cached_per_invocation_container() -> None:
    application = ServiceContainer(ServiceScope.APPLICATION, "app")
    first = application.create_child(ServiceScope.COMMAND, "cmd-1")
    second = application.create_child(ServiceScope.COMMAND, "cmd-2")
    application.register(_registration("ctx", ServiceScope.APPLICATION))
    first.register(_registration("invocation", ServiceScope.COMMAND))
    second.register(_registration("invocation", ServiceScope.COMMAND))

    # Application-scoped service: one instance shared across invocations.
    one = first.resolve("ctx")
    two = second.resolve("ctx")
    assert one is two
    # Command-scoped services: one instance per invocation container.
    assert first.resolve("invocation") is not second.resolve("invocation")
    assert first.resolve("invocation") is first.resolve("invocation")


# Covers AVUI-PLG-020: teardown disposes in exact reverse order.
def test_teardown_is_exact_reverse_construction_order() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")
    disposal: list[str] = []

    def registration(name: str) -> ServiceRegistration:
        def factory(_resolver: object) -> object:
            return object()

        def disposer(_instance: object, name: str = name) -> None:
            disposal.append(name)

        return ServiceRegistration(
            ServiceKey(name), ServiceScope.APPLICATION, factory, disposer
        )

    for index in range(4):
        container.register(registration(f"svc{index}"))
        container.resolve(f"svc{index}")
    container.close()
    assert disposal == ["svc3", "svc2", "svc1", "svc0"]


def test_children_close_before_parent_and_dependencies_stay_alive() -> None:
    process = ServiceContainer(ServiceScope.PROCESS, "process")
    application = process.create_child(ServiceScope.APPLICATION, "app")
    events: list[str] = []

    def parent_factory(_resolver: object) -> object:
        return object()

    def parent_disposer(_instance: object) -> None:
        events.append("parent")

    process.register(
        ServiceRegistration(
            ServiceKey("base"), ServiceScope.PROCESS, parent_factory, parent_disposer
        )
    )

    def child_factory(resolver: object) -> object:
        resolver.resolve("base")  # type: ignore[attr-defined]
        return object()

    def child_disposer(_instance: object) -> None:
        events.append("child")

    application.register(
        ServiceRegistration(
            ServiceKey("leaf"), ServiceScope.APPLICATION, child_factory, child_disposer
        )
    )
    application.resolve("leaf")
    process.close()
    assert events == ["child", "parent"]


def test_disposer_failure_is_contained_and_teardown_is_exhaustive() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")
    disposal: list[str] = []

    def boom(_instance: object) -> None:
        raise RuntimeError("disposer exploded")

    def quiet(_instance: object) -> None:
        disposal.append("quiet")

    container.register(_registration("a", ServiceScope.APPLICATION, disposer=boom))
    container.register(_registration("b", ServiceScope.APPLICATION, disposer=quiet))
    container.resolve("a")
    container.resolve("b")
    with pytest.raises(ServiceDisposalError) as excinfo:
        container.close()
    assert len(excinfo.value.errors) == 1
    assert disposal == ["quiet"]  # teardown continued past the failure
    assert container.closed
    container.close()  # idempotent


def test_closed_container_refuses_use() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")
    container.register(_registration("clock", ServiceScope.APPLICATION))
    container.close()
    with pytest.raises(ServiceError) as excinfo:
        container.resolve("clock")
    assert excinfo.value.code == "capability.service.closed"
    with pytest.raises(ServiceError):
        container.register(_registration("other", ServiceScope.APPLICATION))
    with pytest.raises(ServiceError):
        container.create_child(ServiceScope.COMMAND, "late")


def test_service_bound_is_visible_and_atomic() -> None:
    container = ServiceContainer(
        ServiceScope.APPLICATION, "app", max_services=2
    )
    container.register(_registration("a", ServiceScope.APPLICATION))
    container.register(_registration("b", ServiceScope.APPLICATION))
    with pytest.raises(ServiceError) as excinfo:
        container.register(_registration("c", ServiceScope.APPLICATION))
    assert excinfo.value.code == "capability.service.bound"


def test_resolution_depth_bound_is_bounded() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app", max_resolution_depth=2)

    def chain_factory(name: str) -> object:
        def factory(resolver: object) -> object:
            return getattr(resolver, "resolve")(name)

        return factory

    container.register(
        ServiceRegistration(
            ServiceKey("one"), ServiceScope.APPLICATION, chain_factory("two")
        )
    )
    container.register(
        ServiceRegistration(
            ServiceKey("two"), ServiceScope.APPLICATION, chain_factory("three")
        )
    )
    container.register(_registration("three", ServiceScope.APPLICATION))
    with pytest.raises(ServiceError) as excinfo:
        container.resolve("one")
    assert excinfo.value.code == "capability.service.depth"


def test_factory_failure_is_wrapped_with_cause() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")

    def factory(_resolver: object) -> object:
        raise ValueError("boom")

    container.register(
        ServiceRegistration(ServiceKey("broken"), ServiceScope.APPLICATION, factory)
    )
    with pytest.raises(ServiceError) as excinfo:
        container.resolve("broken")
    assert excinfo.value.code == "capability.service.construction_failed"
    assert isinstance(excinfo.value.__cause__, ValueError)


def test_container_close_participates_in_runtime_scope_teardown() -> None:
    from avui.runtime.scope import Scope, ScopeKind

    application = ServiceContainer(ServiceScope.APPLICATION, "app")
    application.register(_registration("clock", ServiceScope.APPLICATION))
    application.resolve("clock")
    scope = Scope(ScopeKind.APPLICATION, "app-scope")
    application.attach_to_scope(scope)
    scope.teardown()
    assert application.closed

    with pytest.raises(ServiceError) as excinfo:
        application.attach_to_scope(object())
    assert excinfo.value.code == "capability.service.invalid_container"


def test_no_ambient_service_locator_global() -> None:
    import avui.plugins.container as module

    ambient = [
        name
        for name in dir(module)
        if name.lower().startswith(("default_", "global_", "ambient_"))
        and isinstance(getattr(module, name), ServiceContainer)
    ]
    assert ambient == []


def test_constructed_owners_are_released_on_close() -> None:
    container = ServiceContainer(ServiceScope.APPLICATION, "app")

    class Owner:
        pass

    container.register(
        _registration("owned", ServiceScope.APPLICATION, lambda _r: Owner())
    )
    instance = container.resolve("owned")
    reference = weakref.ref(instance)
    del instance
    gc.collect()
    assert reference() is not None  # retained by the owning container
    container.close()
    gc.collect()
    assert reference() is None  # released on close


def test_key_validation_is_structured() -> None:
    with pytest.raises(ServiceError) as excinfo:
        ServiceKey("")
    assert excinfo.value.code == "capability.service.invalid_key"
    with pytest.raises(ServiceError):
        ServiceKey("x" * 200)
    with pytest.raises(ServiceError):
        ServiceKey("bad\u0000name")

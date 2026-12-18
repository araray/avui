"""Reactive property parity for AVUI-STA-002/003/006."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pytest

from avui.widget import (
    MAX_OBSERVER_CHAIN_DEPTH,
    InvalidationClass,
    Property,
    PropertyAssignStatus,
    PropertyCoordinator,
    PropertyDeclaration,
    PropertyError,
    PropertyTransaction,
)


def declaration(
    initial: int = 0,
    *,
    normalize: Callable[[int], int] | None = None,
    equals: Callable[[int, int], bool] | None = None,
    invalidation: InvalidationClass = InvalidationClass.PAINT,
    serializable: bool = False,
    config_eligible: bool = False,
) -> PropertyDeclaration[int]:
    return PropertyDeclaration(
        int,
        initial,
        normalize=normalize,
        equals=equals,
        invalidation=invalidation,
        serializable=serializable,
        config_eligible=config_eligible,
    )


def fixture() -> tuple[
    PropertyCoordinator,
    list[tuple[InvalidationClass, str]],
    list[str],
]:
    host = PropertyCoordinator()
    invalidations: list[tuple[InvalidationClass, str]] = []
    diagnostics: list[str] = []
    host.set_invalidation_sink(
        lambda invalidation, property: invalidations.append(
            (invalidation, property.name)
        )
    )
    host.set_diagnostic_sink(diagnostics.append)
    return host, invalidations, diagnostics


def test_declaration_flags_validation_normalization_and_change_policy() -> None:
    host, invalidations, _diagnostics = fixture()

    width = Property(
        host,
        "width",
        declaration(
            7,
            invalidation=InvalidationClass.MEASURE,
            serializable=True,
            config_eligible=True,
            normalize=lambda value: (
                value
                if 0 <= value <= 100
                else (_ for _ in ()).throw(PropertyError("width outside [0, 100]"))
            ),
        ),
    )
    assert width.get() == 7
    assert width.name == "width"
    assert width.invalidation is InvalidationClass.MEASURE
    assert width.serializable and width.config_eligible
    assert width.set(42)
    with pytest.raises(PropertyError):
        width.set(101)
    assert width.get() == 42

    level = Property(
        host,
        "level",
        declaration(normalize=lambda value: min(max(value, 0), 10)),
    )
    assert level.set(250) and level.get() == 10
    before = len(invalidations)
    assert not level.set(50)
    assert not level.set(10)
    assert len(invalidations) == before

    parity = Property(
        host,
        "parity",
        declaration(equals=lambda first, second: first % 2 == second % 2),
    )
    assert not parity.set(2)
    assert parity.set(3)
    assert invalidations[-1] == (InvalidationClass.PAINT, "parity")


def test_coordinator_sinks_can_detach_themselves_safely() -> None:
    host = PropertyCoordinator()
    value = Property(host, "value", declaration())
    invalidation_calls = 0

    def invalidated(
        _invalidation: InvalidationClass, _property: object
    ) -> None:
        nonlocal invalidation_calls
        host.set_invalidation_sink(None)
        invalidation_calls += 1

    host.set_invalidation_sink(invalidated)
    assert value.set(1)
    assert value.set(2)
    assert invalidation_calls == 1

    diagnostic_calls = 0

    def diagnosed(_message: str) -> None:
        nonlocal diagnostic_calls
        host.set_diagnostic_sink(None)
        diagnostic_calls += 1

    host.set_diagnostic_sink(diagnosed)
    value.add_observer(lambda _old, new: value.set(new + 1))
    assert value.set(3)
    assert value.set(4)
    assert diagnostic_calls == 1
    assert host.cycle_rejections == 2


def test_observers_are_ordered_removable_erased_and_snapshot_safe() -> None:
    host, invalidations, _diagnostics = fixture()
    value = Property(host, "value", declaration())
    seen: list[tuple[str, int, int]] = []

    second_id = 0

    def first(old: int, new: int) -> None:
        seen.append(("first", old, new))
        value.remove_observer(second_id)
        value.add_observer(lambda prior, current: seen.append(("late", prior, current)))

    value.add_observer(first)
    second_id = value.add_observer(lambda old, new: seen.append(("second", old, new)))
    erased = value.add_erased_observer(lambda: seen.append(("erased", -1, -1)))

    assert value.set(1)
    assert seen == [
        ("first", 0, 1),
        ("second", 0, 1),
        ("erased", -1, -1),
    ]
    assert value.remove_erased_observer(erased)
    assert not value.remove_observer(9999)
    assert value.set(2)
    assert seen[-2:] == [("first", 1, 2), ("late", 1, 2)]
    assert invalidations == [
        (InvalidationClass.PAINT, "value"),
        (InvalidationClass.PAINT, "value"),
    ]


def test_transactions_batch_committed_values_net_zero_and_nesting() -> None:
    host, invalidations, _diagnostics = fixture()
    first = Property(host, "first", declaration())
    second = Property(host, "second", declaration())
    seen: list[tuple[int, int]] = []
    first.add_observer(lambda old, new: seen.append((old, new)))

    with PropertyTransaction(host):
        assert host.transaction_active
        first.set(1)
        first.set(2)
        first.set(3)
        second.set(9)
        assert seen == [] and invalidations == []
    assert seen == [(0, 3)]
    assert invalidations == [
        (InvalidationClass.PAINT, "first"),
        (InvalidationClass.PAINT, "second"),
    ]
    assert host.transactions_committed == 1

    invalidations.clear()
    with PropertyTransaction(host):
        first.set(8)
        first.set(3)
    assert seen == [(0, 3)] and invalidations == []

    with PropertyTransaction(host):
        first.set(4)
        with PropertyTransaction(host):
            second.set(10)
        assert invalidations == []
    assert invalidations == [
        (InvalidationClass.PAINT, "first"),
        (InvalidationClass.PAINT, "second"),
    ]
    assert host.transactions_committed == 3
    host.commit_transaction()
    assert host.transactions_committed == 3


def test_observer_cycles_and_depth_are_rejected_with_diagnostics() -> None:
    host, _invalidations, diagnostics = fixture()
    first = Property(host, "first", declaration())
    second = Property(host, "second", declaration())
    first.add_observer(lambda _old, new: second.set(new + 1))
    second.add_observer(lambda _old, new: first.set(new + 1))

    assert first.set(10)
    assert first.get() == 10 and second.get() == 11
    assert host.cycle_rejections == 1
    assert len(diagnostics) == 1
    assert "property.cycle" in diagnostics[0]
    assert "first" in diagnostics[0] and "second" in diagnostics[0]

    depth_host, _depth_invalidations, depth_diagnostics = fixture()
    properties = [
        Property(depth_host, f"p{index}", declaration())
        for index in range(MAX_OBSERVER_CHAIN_DEPTH + 4)
    ]
    for index, property in enumerate(properties[:-1]):
        following = properties[index + 1]
        property.add_observer(
            lambda _old, new, following=following: following.set(new + 1)
        )
    assert properties[0].set(1)
    assert depth_host.depth_rejections == 1
    assert "property.reentrancy-depth" in depth_diagnostics[0]
    assert properties[MAX_OBSERVER_CHAIN_DEPTH].get() == 0


def test_config_and_runtime_assignment_are_typed_validated_and_inspectable() -> None:
    host, _invalidations, _diagnostics = fixture()

    def bounded(value: int) -> int:
        if not 0 <= value <= 10:
            raise PropertyError("count outside [0, 10]")
        return value

    count = Property(
        host,
        "count",
        declaration(2, normalize=bounded, config_eligible=True),
    )
    text = Property(
        host,
        "text",
        PropertyDeclaration(str, "default", config_eligible=True),
    )
    internal = Property(host, "internal", declaration())

    assert host.property_names == ("count", "internal", "text")
    assert host.find("count") is count
    assert host.assign_config("count", 7)
    assert host.assign_config("text", "configured")
    assert text.get() == "configured"
    assert host.config_values() == {"count": 7, "text": "configured"}
    assert count.assign_json(7) is PropertyAssignStatus.UNCHANGED
    assert count.assign_json(8) is PropertyAssignStatus.CHANGED

    for name, value in (
        ("count", "seven"),
        ("count", 11),
        ("internal", 1),
        ("missing", 1),
    ):
        with pytest.raises(PropertyError):
            host.assign_config(name, value)
    with pytest.raises(PropertyError):
        count.assign_json(True)
    assert internal.get() == 0


@dataclass(frozen=True)
class Pair:
    left: int
    right: int


def test_custom_json_conversion_and_defensive_value_copying() -> None:
    pair = Property(
        None,
        "pair",
        PropertyDeclaration(
            Pair,
            Pair(1, 2),
            decode=lambda value: (
                Pair(int(value["left"]), int(value["right"]))
                if isinstance(value, dict)
                else (_ for _ in ()).throw(PropertyError("pair must be an object"))
            ),
            encode=lambda value: {"left": value.left, "right": value.right},
        ),
    )
    assert pair.value_json() == {"left": 1, "right": 2}
    assert pair.assign_json({"left": 3, "right": 4}) is PropertyAssignStatus.CHANGED
    assert pair.get() == Pair(3, 4)

    mapping = Property(None, "mapping", PropertyDeclaration(dict, {"items": [1]}))
    external = mapping.get()
    external["items"].append(2)
    assert mapping.get() == {"items": [1]}
    serialized = mapping.value_json()
    assert serialized == {"items": [1]}
    assert isinstance(serialized, dict)
    serialized["items"] = []
    assert mapping.value_json() == {"items": [1]}


def test_observer_exception_rolls_back_and_restores_notification_stack() -> None:
    host, invalidations, _diagnostics = fixture()
    value = Property(host, "value", declaration())
    throw_now = True

    def observer(_old: int, _new: int) -> None:
        if throw_now:
            raise RuntimeError("observer fault")

    value.add_observer(observer)
    with pytest.raises(RuntimeError, match="observer fault"):
        value.assign_json(4)
    assert value.get() == 0 and invalidations == []

    throw_now = False
    assert value.assign_json(5) is PropertyAssignStatus.CHANGED
    assert value.get() == 5
    assert host.cycle_rejections == 0
    assert invalidations == [(InvalidationClass.PAINT, "value")]


def test_transaction_observer_exception_keeps_value_and_routes_invalidation() -> None:
    host, invalidations, _diagnostics = fixture()
    value = Property(host, "value", declaration())

    def observer(_old: int, _new: int) -> None:
        raise RuntimeError("transaction observer fault")

    value.add_observer(observer)
    with pytest.raises(RuntimeError, match="transaction observer fault"):
        with PropertyTransaction(host):
            assert value.set(4)
    assert value.get() == 4
    assert invalidations == [(InvalidationClass.PAINT, "value")]


def test_property_lifetime_registry_hostless_and_closed_contracts() -> None:
    host = PropertyCoordinator()
    value = Property(host, "value", declaration())
    assert host.find("value") is value
    with pytest.raises(PropertyError, match="property.duplicate"):
        Property(host, "value", declaration())

    value.close()
    value.close()
    assert host.find("value") is None and host.property_names == ()
    with pytest.raises(PropertyError, match="property.closed"):
        value.set(1)

    replacement = Property(host, "value", declaration())
    assert replacement.set(1) and not replacement.set(1)
    replacement.close()

    loose = Property(None, "loose", declaration())
    assert loose.set(1) and not loose.set(1)
    assert loose.assign_json(2) is PropertyAssignStatus.CHANGED

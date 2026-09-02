"""Binding declaration, diagnostics, and widget-endpoint contract tests."""

from __future__ import annotations

from copy import deepcopy

import pytest

from avui import ArgumentError
from avui.data import (
    BINDING_SCHEMA,
    NO_FALLBACK,
    BindingDeclaration,
    BindingDirection,
    BindingError,
    BindingErrorRecord,
    BindingOverflow,
    BindingRefKind,
    ErrorPolicy,
    MergePolicy,
    NullPolicy,
    PropertyAdapter,
    SourceLocation,
    UpdateMode,
    WidgetBindingRegistry,
    make_property_adapter,
    parse_binding_ref,
)
from avui.data.binding import (
    MAX_BINDING_QUEUE_DEPTH,
    MAX_BINDING_TEXT_BYTES,
    MAX_BINDING_TRANSFORMS,
)
from avui.widget import PropertyAssignStatus, PropertyError, WidgetConfig
from avui.widgets import Label, ProgressBar


def minimal(**updates: object) -> dict[str, object]:
    value: dict[str, object] = {
        "id": "cpu-text",
        "source": "provider:cpu.value.percent",
        "target": "widget:panel.text",
    }
    value.update(updates)
    return value


def test_binding_declaration_canonical_round_trip_isolated_from_input() -> None:
    source = minimal(
        **{
            "$schema": BINDING_SCHEMA,
            "type": "string",
            "direction": "two-way",
            "transform": ["clamp", "min(value, 100)"],
            "on_null": "fallback",
            "fallback": {"label": "n/a"},
            "on_error": "assign-fallback",
            "disable_after": 3,
            "merge": "upsert",
            "stale_after": 2.5,
            "update": {"mode": "sample-every-N", "n": 5},
            "queue": {"depth": 32, "overflow": "drop-oldest"},
            "validate": {"min": 0, "max": 100},
            "location": {"file": "app.av", "line": 12, "column": 4},
        }
    )
    declaration = BindingDeclaration.from_json(source)
    canonical = declaration.to_json()
    cast_fallback = source["fallback"]
    assert isinstance(cast_fallback, dict)
    cast_fallback["label"] = "mutated"
    assert declaration.direction is BindingDirection.TWO_WAY
    assert declaration.transform == ("clamp", "min(value, 100)")
    assert declaration.on_null is NullPolicy.FALLBACK
    assert declaration.on_error is ErrorPolicy.ASSIGN_FALLBACK
    assert declaration.merge is MergePolicy.UPSERT
    assert declaration.update_mode is UpdateMode.SAMPLE_EVERY_N
    assert declaration.sample_n == 5
    assert declaration.queue_overflow is BindingOverflow.DROP_OLDEST
    assert declaration.location == SourceLocation("app.av", 12, 4)
    assert canonical["fallback"] == {"label": "n/a"}
    assert BindingDeclaration.from_json(canonical).to_json() == canonical


def test_declared_json_null_fallback_is_not_missing() -> None:
    declaration = BindingDeclaration.from_json(
        minimal(on_null="fallback", fallback=None)
    )
    assert declaration.has_fallback
    assert declaration.fallback is None
    assert declaration.to_json()["fallback"] is None
    absent = BindingDeclaration("b", "model:m", "widget:w.value")
    assert not absent.has_fallback and absent.fallback is NO_FALLBACK


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"$schema": "avui.binding/v2"}, "unsupported schema"),
        ({"direction": "sideways"}, "direction"),
        ({"on_null": "ignore"}, "on_null"),
        ({"on_error": "silent-drop"}, "on_error"),
        ({"on_null": "fallback"}, "requires a declared"),
        ({"on_error": "assign-fallback"}, "requires a declared"),
        ({"disable_after": 0}, "positive integer"),
        ({"stale_after": 0}, "stale_after"),
        ({"stale_after": float("inf")}, "stale_after"),
        ({"stale_after": 10**10_000}, "stale_after"),
        ({"transform": ["ok", 2]}, "entries must be strings"),
        ({"update": {"mode": "sometimes"}}, "update mode"),
        ({"update": {"mode": "sample-every-N"}}, "requires 'n'"),
        ({"update": {"mode": "sample-every-N", "n": 0}}, "'n'"),
        ({"update": {"mode": "window"}}, "requires 'window'"),
        ({"update": {"mode": "window", "window": 0}}, "'window'"),
        ({"update": []}, "update.*object"),
        ({"queue": {"depth": 0}}, "depth"),
        ({"queue": []}, "queue.*object"),
        ({"queue": {"overflow": "explode"}}, "queue overflow"),
        ({"validate": []}, "validate"),
        ({"location": {"line": -1}}, "location line"),
        ({"location": []}, "location.*object"),
        ({"type": ""}, "type.*empty"),
    ],
)
def test_binding_declaration_rejects_invalid_contract(
    updates: dict[str, object], message: str
) -> None:
    with pytest.raises(BindingError, match=message):
        BindingDeclaration.from_json(minimal(**updates))


def test_binding_declaration_requires_object_and_identity_fields() -> None:
    with pytest.raises(BindingError, match="must be an object"):
        BindingDeclaration.from_json([])
    with pytest.raises(BindingError, match="'id'.*required"):
        BindingDeclaration.from_json({"source": "model:m", "target": "widget:w.x"})
    with pytest.raises(BindingError, match="must not be empty"):
        BindingDeclaration.from_json(minimal(id=""))


def test_window_declaration_round_trip_uses_positive_seconds() -> None:
    declaration = BindingDeclaration.from_json(
        minimal(update={"mode": "window", "window": 0.125})
    )
    assert declaration.update_mode is UpdateMode.WINDOW
    assert declaration.update_window_seconds == 0.125
    assert declaration.to_json()["update"] == {
        "mode": "window",
        "window": 0.125,
    }


def test_binding_json_values_reject_cycles_and_nonfinite_numbers() -> None:
    cycle: list[object] = []
    cycle.append(cycle)
    with pytest.raises(BindingError, match="cyclic"):
        BindingDeclaration.from_json(minimal(fallback=cycle))
    with pytest.raises(BindingError, match="finite JSON"):
        BindingDeclaration.from_json(minimal(validate={"enum": [float("nan")]}))
    with pytest.raises(BindingError, match="JSON domain"):
        BindingDeclaration.from_json(minimal(fallback=2**64))


def test_binding_declaration_enforces_resource_and_platform_bounds() -> None:
    with pytest.raises(ArgumentError) as queue_depth:
        BindingDeclaration(
            "bounded",
            "model:source",
            "widget:target.value",
            queue_depth=MAX_BINDING_QUEUE_DEPTH + 1,
        )
    assert queue_depth.value.context == {
        "maximum": MAX_BINDING_QUEUE_DEPTH,
        "minimum": 1,
        "parameter": "queue_depth",
        "source": "avui.data.BindingDeclaration",
    }

    with pytest.raises(BindingError, match="positive integer"):
        BindingDeclaration.from_json(
            minimal(queue={"depth": MAX_BINDING_QUEUE_DEPTH + 1})
        )
    with pytest.raises(ArgumentError) as transforms:
        BindingDeclaration(
            "bounded",
            "model:source",
            "widget:target.value",
            transform=("identity",) * (MAX_BINDING_TRANSFORMS + 1),
        )
    assert transforms.value.context == {
        "maximum_items": MAX_BINDING_TRANSFORMS,
        "parameter": "transform",
        "source": "avui.data.BindingDeclaration",
    }
    with pytest.raises(ArgumentError) as identifier:
        BindingDeclaration(
            "x" * (MAX_BINDING_TEXT_BYTES + 1),
            "model:source",
            "widget:target.value",
        )
    assert identifier.value.context == {
        "maximum_bytes": MAX_BINDING_TEXT_BYTES,
        "parameter": "id",
        "source": "avui.data.BindingDeclaration",
    }
    with pytest.raises(ArgumentError) as location:
        SourceLocation(line=2**32)
    assert location.value.context == {
        "maximum": 2**32 - 1,
        "minimum": 0,
        "parameter": "line",
        "source": "avui.data.SourceLocation",
    }


def test_widget_binding_lookup_validation_is_atomic() -> None:
    label = Label(WidgetConfig(id="label"))
    text = label.properties.find("text")
    assert text is not None
    adapter = make_property_adapter(text)
    registry = WidgetBindingRegistry()
    registry.register_widget("label", label)

    with pytest.raises(ArgumentError):
        registry.expose("label", [], adapter)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        registry.property([], "text")  # type: ignore[arg-type]

    assert registry.widget_ids() == ("label",)
    assert registry.property("label", "text") is None


def test_binding_reference_parsing_and_canonical_node() -> None:
    reference = parse_binding_ref("provider:cpu_load.value.percent")
    assert reference.kind is BindingRefKind.PROVIDER
    assert reference.id == "cpu_load"
    assert reference.path == "value.percent"
    assert reference.node() == "provider:cpu_load.value.percent"
    assert parse_binding_ref("widget:w.text").kind is BindingRefKind.WIDGET
    assert parse_binding_ref("model:m").path == ""
    assert parse_binding_ref("provider:feed./items/0").path == "/items/0"
    for invalid in ("cpu.value", "thing:x", "model:", "model:m."):
        with pytest.raises(BindingError):
            parse_binding_ref(invalid)


def test_binding_error_record_is_canonical_and_omits_absent_context() -> None:
    record = BindingErrorRecord(
        binding_id="cpu-text",
        location=SourceLocation("app.av", 12, 4),
        source="provider:cpu.value",
        target="widget:panel.text",
        received_type="object",
        expected_type="string",
        transform_name="format",
        transform_index=2,
        sample_sequence=41,
        policy=ErrorPolicy.KEEP_LAST_GOOD,
        message="conversion failed",
    )
    assert record.to_json() == {
        "binding_id": "cpu-text",
        "location": {"file": "app.av", "line": 12, "column": 4},
        "source": "provider:cpu.value",
        "target": "widget:panel.text",
        "received_type": "object",
        "expected_type": "string",
        "transform": "format",
        "transform_index": 2,
        "sample_sequence": 41,
        "policy": "keep-last-good",
        "message": "conversion failed",
    }
    minimal_record = BindingErrorRecord(
        "b", "model:m", "widget:w.x", "int", "int", ErrorPolicy.KEEP_LAST_GOOD, "x"
    ).to_json()
    assert "location" not in minimal_record
    assert "transform" not in minimal_record
    assert "sample_sequence" not in minimal_record


def test_property_adapter_preserves_typed_assignment_and_observation() -> None:
    label = Label(WidgetConfig(id="label"))
    text = label.properties.find("text")
    assert text is not None
    adapter = make_property_adapter(text)
    notifications = 0

    def changed() -> None:
        nonlocal notifications
        notifications += 1

    assert adapter.type == "string"
    assert adapter.observe is not None and adapter.unobserve is not None
    observer_id = adapter.observe(changed)
    before = label.properties.invalidation_count
    assert adapter.assign("hello") is PropertyAssignStatus.CHANGED
    assert adapter.current() == "hello"
    assert notifications == 1
    assert label.properties.invalidation_count == before + 1
    assert adapter.assign("hello") is PropertyAssignStatus.UNCHANGED
    with pytest.raises(PropertyError, match="expected str"):
        adapter.assign(4)
    assert adapter.unobserve(observer_id)
    adapter.assign("goodbye")
    assert notifications == 1


def test_widget_binding_registry_is_explicit_sorted_and_type_aware() -> None:
    label = Label(WidgetConfig(id="z-label"))
    progress = ProgressBar(WidgetConfig(id="a-progress"))
    text = label.properties.find("text")
    assert text is not None
    adapter = make_property_adapter(text)
    registry = WidgetBindingRegistry()
    registry.register_widget("z-label", label)
    registry.register_widget("a-progress", progress)
    with pytest.raises(BindingError, match="does not match widget id"):
        registry.register_widget("alias", label)
    with pytest.raises(BindingError, match="duplicate widget"):
        registry.register_widget("z-label", label)
    registry.expose("z-label", "text", adapter)
    assert registry.widget_ids() == ("a-progress", "z-label")
    assert registry.widget("z-label") is label
    assert registry.data_widget("z-label") is None
    assert registry.data_widget("a-progress") is progress
    assert registry.property("z-label", "text") is adapter
    assert registry.property("z-label", "unknown") is None
    assert registry.unregister_widget("z-label")
    assert registry.widget("z-label") is None
    assert not registry.unregister_widget("z-label")
    with pytest.raises(BindingError, match="unknown widget"):
        registry.expose("missing", "text", adapter)


def test_property_adapter_requires_observer_pair() -> None:
    with pytest.raises(BindingError, match="supplied together"):
        PropertyAdapter(
            "string",
            lambda _value: PropertyAssignStatus.UNCHANGED,
            lambda: "",
            observe=lambda _observer: 1,
        )


def test_declaration_json_results_are_independent_copies() -> None:
    declaration = BindingDeclaration.from_json(
        minimal(fallback={"items": [1]}, validate={"enum": [[1]]})
    )
    first = declaration.to_json()
    second = deepcopy(first)
    assert isinstance(first["fallback"], dict)
    first["fallback"]["items"] = []
    assert declaration.to_json() == second

"""Python off-terminal construction parity tests (Table 8.8 stage 10)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

from avui.config import (
    ConstructionPlanOptions,
    ConstructionResult,
    RegistryValidationOptions,
    SecurityValidationOptions,
    TrustStance,
    build_app_construction_plan,
    core_declarative_catalog,
    declarative_catalog,
    load_fully_validated_app,
    parse_app_source,
    validate_app_registry,
)
from avui.registry import WidgetRegistration
from avui.widget import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetRegistry,
    register,
)


def construct(
    source: str, options: ConstructionPlanOptions | None = None
) -> ConstructionResult:
    parsed = parse_app_source(source, "construction-test.yaml")
    assert parsed.document is not None
    result = build_app_construction_plan(parsed.document, options)
    result.source.diagnostics[0:0] = parsed.diagnostics
    return result


def diagnostic_count(result: ConstructionResult, code: str) -> int:
    return sum(item.code == code for item in result.source.diagnostics)


def planned_widget(result: ConstructionResult, widget_id: str) -> dict[str, object]:
    assert result.plan is not None
    widgets = result.plan.value["widgets"]
    assert isinstance(widgets, list)
    return next(widget for widget in widgets if widget["id"] == widget_id)


def test_plan_is_deterministic_and_materializes_effective_defaults() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {target_fps: 60}
x-plan: {keep: true}
persistence:
  fields:
    - {key: status.text, type: string, default: Ready, sensitivity: public}
  path: state/demo.snapshot.json
providers:
  base: {type: static, value: 1}
  other: {type: static, value: 2}
  combined:
    type: combined
    sources: [provider:other, provider:base]
models:
  host: {type: scalar}
  child: {type: selection, host: model:host}
bindings:
  - {id: show, source: model:child.value, target: widget:status.text}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: status, text: Ready, x-note: retained}
          - {type: button, id: apply, text: Apply}
"""
    first = construct(source)
    second = construct(source)
    assert first.ok and second.ok
    assert first.plan is not None and second.plan is not None
    assert json.dumps(first.plan.value, sort_keys=True) == json.dumps(
        second.plan.value, sort_keys=True
    )

    plan = first.plan.value
    assert plan["provider_order"] == ["base", "other", "combined"]
    assert plan["model_order"] == ["host", "child"]
    assert plan["binding_order"] == ["show"]
    assert plan["effective_settings"]["target_fps"] == 60
    assert plan["effective_settings"]["unknown_keys"] == "error"
    assert plan["persistence"]["fields"][0]["key"] == "status.text"
    assert plan["persistence"]["path"] == "state/demo.snapshot.json"
    assert plan["views"][0]["focus_entry"] == "apply"
    assert len(plan["declarations"]["providers"]["combined"]["sources"]) == 2
    assert plan["declarations"]["bindings"][0]["source"] == "model:child.value"
    assert plan["declarations"]["extensions"]["x-plan"]["keep"] is True

    status = planned_widget(first, "status")
    assert status["config"]["align"] == "left"
    assert status["config"]["ellipsis"] == "end"
    assert status["config"]["x-note"] == "retained"
    assert status["parent"] == "root"
    assert status["object_path"] == "/views/main/children/0/children/0"
    assert status["source"]["file"] == "construction-test.yaml"
    assert status["source"]["import_chain"] == []

    detached = first.plan.to_json()
    detached["provider_order"].append("mutated")
    assert "mutated" not in first.plan.value["provider_order"]


def test_widget_schemas_publish_binding_access_metadata() -> None:
    schemas = core_declarative_catalog().widget_config_schemas
    assert schemas["label"]["properties"]["text"]["x-avui-binding"] == "read-write"
    assert schemas["table"]["properties"]["columns"]["x-avui-binding"] == "write"
    assert schemas["stack"]["properties"]["axis"]["x-avui-binding"] == "write"
    assert schemas["flex"]["properties"]["items"]["x-avui-binding"] == "write"
    assert (
        schemas["frame"]["properties"]["title"]["x-avui-binding"]
        == "read-write"
    )
    assert (
        schemas["tabs"]["properties"]["active_index"]["x-avui-binding"]
        == "read-write"
    )
    assert schemas["grid"]["properties"]["placements"]["x-avui-binding"] == "write"
    assert schemas["split"]["properties"]["weights"]["x-avui-binding"] == "write"
    assert "x-avui-binding" not in schemas["label"]["properties"]["id"]


def test_staged_layout_container_plan_materializes_defaults() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: flex
        id: row
        items: [{}]
        children: [{type: label, id: flex-child}]
      - type: grid
        id: cells
        placements: [{row: 0, column: 1}]
        children: [{type: label, id: grid-child}]
      - type: frame
        id: panel
        title: Status
        children: [{type: label, id: frame-child}]
      - type: tabs
        id: pages
        children:
          - {type: label, id: tab-first}
          - {type: label, id: tab-second}
      - type: split
        id: panes
        minima: [3, 4]
        children:
          - {type: label, id: split-first}
          - {type: label, id: split-second}
"""
    )
    assert result.ok
    flex = planned_widget(result, "row")["config"]
    grid = planned_widget(result, "cells")["config"]
    frame = planned_widget(result, "panel")["config"]
    tabs = planned_widget(result, "pages")["config"]
    split = planned_widget(result, "panes")["config"]
    assert flex["axis"] == "horizontal"
    assert flex["justify"] == "start"
    assert flex["align_items"] == "stretch"
    assert flex["items"] == [{"grow": 0, "shrink": 1, "align_self": "auto"}]
    assert grid["rows"] == []
    assert grid["columns"] == []
    assert grid["placements"] == [
        {"row": 0, "column": 1, "row_span": 1, "column_span": 1}
    ]
    assert frame["title"] == "Status"
    assert frame["footer"] == ""
    assert frame["padding"] == 0
    assert tabs["active_index"] == 0
    assert split["axis"] == "horizontal"
    assert split["weights"] == []
    assert split["minima"] == [3, 4]


def test_tabs_active_index_must_select_a_child() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: tabs
        id: pages
        active_index: 2
        children:
          - {type: label, id: first}
          - {type: label, id: second}
"""
    )
    assert diagnostic_count(result, "AVC-PLAN-WIDGET-CONFIG") == 1


def test_split_requires_two_children_and_bounded_per_child_vectors() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: split
        id: one
        children: [{type: label, id: only}]
      - type: split
        id: vectors
        weights: [1, 2, 3]
        minima: [1, 1]
        children:
          - {type: label, id: left}
          - {type: label, id: right}
"""
    )
    assert diagnostic_count(result, "AVC-STRUCTURE-RANGE") == 1
    assert diagnostic_count(result, "AVC-PLAN-WIDGET-CONFIG") == 1


def test_registered_custom_widget_uses_shared_schema_defaults_and_focus() -> None:
    schema = {
        "$id": "avui.widget/sparkline.config/v1",
        "type": "object",
        "required": ["type", "id"],
        "additionalProperties": False,
        "properties": {
            "type": {"const": "sparkline"},
            "id": {"type": "string"},
            "max_points": {
                "type": "integer",
                "minimum": 2,
                "maximum": 1024,
                "default": 64,
            },
        },
    }
    catalog = declarative_catalog(
        [WidgetRegistration("sparkline", focusable=True, config_schema=schema)]
    )
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    focus: chart
    children: [{type: sparkline, id: chart}]
""",
        ConstructionPlanOptions(catalog=catalog),
    )
    assert result.ok
    chart = planned_widget(result, "chart")
    assert chart["focusable"] is True
    chart_config = chart["config"]
    assert isinstance(chart_config, dict)
    assert chart_config["max_points"] == 64

    invalid = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: sparkline, id: chart, max_points: 1}]}}
""",
        ConstructionPlanOptions(catalog=catalog),
    )
    assert diagnostic_count(invalid, "AVC-STRUCTURE-RANGE") == 1


def test_live_custom_registry_snapshots_inertly_then_materializes_factory() -> None:
    schema = {
        "$id": "avui.widget/sparkline.config/v1",
        "type": "object",
        "required": ["type", "id"],
        "additionalProperties": False,
        "properties": {
            "type": {"const": "sparkline"},
            "id": {"type": "string"},
            "max_points": {
                "type": "integer",
                "minimum": 2,
                "maximum": 1024,
                "default": 64,
            },
        },
    }
    registry = WidgetRegistry()
    factory_calls = 0

    @register(
        "sparkline",
        config_schema="avui.widget/sparkline.config/v1",
        config_schema_document=schema,
        state_version=1,
        capabilities={"unicode": "preferred", "unicode_fallback": "ascii"},
        focusable=True,
        slots=("plot",),
        origin="app:test",
        registry=registry,
    )
    class SparklineProbe(Widget):
        def __init__(self, config: WidgetConfig) -> None:
            nonlocal factory_calls
            factory_calls += 1
            super().__init__(config)
            self.max_points_property = Property(
                self.properties,
                "max_points",
                PropertyDeclaration(
                    int,
                    2,
                    invalidation=InvalidationClass.MEASURE,
                    config_eligible=True,
                ),
            )

    catalog = declarative_catalog(registry)
    assert catalog.widget_types == {"sparkline"}
    assert catalog.focusable_widget_types == {"sparkline"}
    assert catalog.profile_independent_widget_types == {"sparkline"}
    assert catalog.widget_slots == {"sparkline": frozenset({"plot"})}
    assert catalog.widget_config_schemas["sparkline"]["$id"] == schema["$id"]
    assert factory_calls == 0

    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    focus: chart
    children: [{type: sparkline, id: chart}]
"""
    parsed = parse_app_source(source, "custom-widget.yaml")
    assert parsed.document is not None
    validated = validate_app_registry(
        parsed.document, RegistryValidationOptions(catalog=catalog)
    )
    assert validated.ok and factory_calls == 0

    result = construct(
        source,
        ConstructionPlanOptions(catalog=catalog),
    )
    assert result.ok and factory_calls == 0
    chart = planned_widget(result, "chart")
    assert chart["focusable"] is True
    chart_config = chart["config"]
    assert isinstance(chart_config, dict)
    max_points = chart_config["max_points"]
    assert type(max_points) is int and max_points == 64

    created = registry.create(
        "sparkline",
        WidgetConfig("chart", focusable=bool(chart["focusable"])),
    )
    assert isinstance(created, SparklineProbe)
    assert factory_calls == 1
    created.properties.assign_config("max_points", max_points)
    assert created.max_points_property.get() == 64

    stored = registry.lookup("sparkline")
    assert stored is not None
    schema_less = WidgetRegistry()
    assert schema_less.add(
        replace(stored, config_schema_document=None)
    ).ok
    missing_schema = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: sparkline, id: chart}]}}
""",
        ConstructionPlanOptions(catalog=declarative_catalog(schema_less)),
    )
    assert diagnostic_count(missing_schema, "AVC-PLAN-WIDGET-SCHEMA") == 1
    assert factory_calls == 1


def test_dialog_body_is_planned_as_a_recursive_named_relation() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: button, id: launch, text: Launch}
          - type: dialog
            id: confirm
            title: Confirm
            actions:
              - {label: Cancel, role: cancel}
              - {label: Continue, role: default, variant: primary}
            body: {type: label, id: prompt, text: "Continue now?"}
"""
    )
    assert result.ok
    dialog = planned_widget(result, "confirm")
    prompt = planned_widget(result, "prompt")
    assert dialog["parent"] == "root"
    assert prompt["parent"] == "confirm"
    assert prompt["relation"] == "slot:body"
    assert prompt["object_path"] == "/views/main/children/0/children/1/body"
    assert dialog["config"]["dismiss_policy"] == "reject"


def test_widget_schemas_reject_typos_enums_and_ranges() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: label, id: title, align: sideways, marquee_speed: 0, max_lenght: 3, x-note: kept}
"""
    )
    assert diagnostic_count(result, "AVC-STRUCTURE-ENUM") == 1
    assert diagnostic_count(result, "AVC-STRUCTURE-RANGE") == 1
    assert diagnostic_count(result, "AVC-STRUCTURE-UNKNOWN") == 1
    assert planned_widget(result, "title")["config"]["x-note"] == "kept"


def test_registered_widget_types_require_config_schemas() -> None:
    catalog = core_declarative_catalog()
    options = ConstructionPlanOptions(
        catalog=replace(catalog, widget_types=catalog.widget_types | {"custom-chart"})
    )
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: custom-chart, id: chart}]}}
""",
        options,
    )
    assert diagnostic_count(result, "AVC-PLAN-WIDGET-SCHEMA") == 1


def test_focus_targets_must_be_focusable_and_stay_in_their_view() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  first:
    focus: later
    children: [{type: button, id: first-button}]
  second:
    focus: plain
    children:
      - {type: button, id: later}
      - {type: label, id: plain}
"""
    )
    assert diagnostic_count(result, "AVC-PLAN-FOCUS") == 2


def test_provider_and_model_dependency_cycles_are_rejected() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  alpha: {type: combined, sources: [provider:beta]}
  beta: {type: combined, sources: [provider:alpha]}
models:
  left: {type: scalar, host: model:right}
  right: {type: scalar, host: model:left}
"""
    )
    assert diagnostic_count(result, "AVC-PLAN-PROVIDER-CYCLE") == 1
    assert diagnostic_count(result, "AVC-PLAN-MODEL-CYCLE") == 1


def test_binding_endpoints_honor_runtime_access_and_direction() -> None:
    invalid = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: 1}}
models: {state: {type: scalar}}
bindings:
  - {id: provider-target, source: model:state, target: provider:source}
  - {id: common-field, source: widget:title.id, target: model:state}
  - {id: missing-field, source: model:state, target: widget:title.text.nested}
  - {id: reverse-provider, source: provider:source, target: widget:title.text, direction: two-way}
views: {main: {children: [{type: label, id: title}]}}
"""
    )
    assert diagnostic_count(invalid, "AVC-PLAN-BINDING") == 4

    valid = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
bindings:
  - {id: write-back, source: widget:layout.axis, target: widget:title.text, direction: one-way-to-source}
views:
  main:
    children:
      - {type: stack, id: layout}
      - {type: label, id: title}
"""
    )
    assert diagnostic_count(valid, "AVC-PLAN-BINDING") == 0


def test_cross_binding_cycles_reject_distinct_bindings_only() -> None:
    cycle = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
bindings:
  - {id: forward, source: widget:first.text, target: widget:second.text}
  - {id: backward, source: widget:second.text, target: widget:first.text}
views:
  main:
    children:
      - {type: label, id: first}
      - {type: label, id: second}
"""
    )
    assert diagnostic_count(cycle, "AVC-PLAN-BINDING-CYCLE") == 1

    two_way = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
bindings:
  - {id: sync, source: widget:first.text, target: widget:second.text, direction: two-way}
views:
  main:
    children:
      - {type: label, id: first}
      - {type: label, id: second}
"""
    )
    assert diagnostic_count(two_way, "AVC-PLAN-BINDING-CYCLE") == 0


def test_cross_field_widget_invariants_are_checked() -> None:
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: progress-bar, id: progress, min: 10, max: 5}
      - type: stack
        id: stack
        tracks: [auto, auto]
        children: [{type: label, id: only}]
"""
    )
    assert diagnostic_count(result, "AVC-PLAN-WIDGET-CONFIG") == 2


def test_structurally_malformed_nodes_remain_safe_and_bounded() -> None:
    result = construct(
        """
schema: avui.app/v1
application: broken
views:
  bad: 7
  main:
    children:
      - {type: label, id: title, align: nowhere, marquee_speed: 0}
""",
        ConstructionPlanOptions(max_diagnostics=1),
    )
    assert result.plan is not None
    assert len(result.source.diagnostics) <= 2
    assert len(result.plan.value["widgets"]) == 1


def test_full_loader_runs_all_ten_stages_with_one_profile_override(
    tmp_path: Path,
) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: label, id: title, text: Ready}
""",
        encoding="utf-8",
    )
    config.chmod(0o600)
    options = ConstructionPlanOptions(profile_override="dashboard")
    first = load_fully_validated_app(config, construction_options=options)
    second = load_fully_validated_app(config, construction_options=options)
    assert first.ok and second.ok
    assert first.plan is not None and second.plan is not None
    assert first.plan.value["application"]["profile"] == "dashboard"
    assert first.plan.value == second.plan.value


def test_full_loader_uses_one_catalog_snapshot_across_stages(tmp_path: Path) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: label, id: title}]}}
""",
        encoding="utf-8",
    )
    config.chmod(0o600)
    catalog = core_declarative_catalog()
    schemas = {
        name: schema
        for name, schema in catalog.widget_config_schemas.items()
        if name != "label"
    }
    registry = RegistryValidationOptions(
        catalog=replace(catalog, widget_config_schemas=MappingProxyType(schemas))
    )
    result = load_fully_validated_app(config, registry_options=registry)
    assert diagnostic_count(result, "AVC-PLAN-WIDGET-SCHEMA") == 1


def test_full_loader_never_executes_declared_providers(tmp_path: Path) -> None:
    marker = tmp_path / "must-not-exist"
    config = tmp_path / "app.yaml"
    config.write_text(
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: trusted}\n"
        "providers:\n"
        f"  inert: {{type: command, argv: [/usr/bin/touch, {marker}]}}\n",
        encoding="utf-8",
    )
    config.chmod(0o600)
    security = SecurityValidationOptions(
        trust=TrustStance.TRUSTED,
        granted_capabilities=frozenset({"process.execute"}),
    )
    result = load_fully_validated_app(config, security_options=security)
    assert result.ok
    assert not marker.exists()

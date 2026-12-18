"""Python registry/reference parity tests (Table 8.8 stages 6-7).

Covers AVUI-AGT-002: agent-repl is selected through
application.profile and gated by the same registry diagnostics as
every other named profile.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

from avui.config import (
    DeclarativeCatalog,
    Diagnostic,
    RegistryValidationOptions,
    SourceDocument,
    SourceResult,
    core_declarative_catalog,
    declarative_catalog,
    load_resolved_app,
    parse_app_source,
    validate_app_references,
    validate_app_registry,
    validate_schema_fragment,
)
from avui.config.transform_syntax import validate_transform_syntax
from avui.registry import (
    ProviderRegistration,
    WidgetRegistration,
    core_widget_registrations,
)

ROOT = Path(__file__).resolve().parents[2]


def registry_validate(
    source: str, options: RegistryValidationOptions | None = None
) -> SourceResult:
    parsed = parse_app_source(source, "registry-test.yaml")
    assert parsed.document is not None
    return validate_app_registry(parsed.document, options)


def reference_validate(
    source: str, options: RegistryValidationOptions | None = None
) -> SourceResult:
    parsed = parse_app_source(source, "registry-test.yaml")
    assert parsed.document is not None
    return validate_app_references(parsed.document, options)


def diagnostic_count(result: SourceResult, code: str) -> int:
    return sum(item.code == code for item in result.diagnostics)


def diagnostic(result: SourceResult, code: str) -> Diagnostic | None:
    return next((item for item in result.diagnostics if item.code == code), None)


# Covers AVUI-CFG-010: declarable types are registered stable names
# independent of implementation classes — an unknown type name is a
# AVC-REGISTRY-TYPE diagnostic, never an arbitrary module import.
def test_core_catalog_is_derived_from_python_typed_registries() -> None:
    catalog = core_declarative_catalog()
    assert {
        "checkbox",
        "canvas",
        "command-palette",
        "dialog",
        "label",
        "menu",
        "notification-center",
        "radio-group",
        "select",
        "status-bar",
        "table",
        "toggle",
        "tree-view",
    } <= (catalog.widget_types)
    assert {"command-stream", "callable"} <= catalog.provider_types
    assert "http" not in catalog.provider_types
    assert "stream-socket" not in catalog.provider_types
    assert {"selection", "table"} <= catalog.model_types
    assert {"jsonl", "regex"} <= catalog.parser_types
    assert {"clamp", "project"} <= catalog.transform_types
    assert {
        "app.diagnostics_dump",
        "app.force_quit_confirmation",
        "app.interrupt",
        "app.quit",
        "app.suspend",
        "approval.allow",
        "approval.cycle_scope",
        "approval.deny",
        "approval.toggle_details",
        "dialog.accept",
        "dialog.cancel",
        "dialog.dismiss",
        "form.select_option",
        "form.toggle",
        "menu.invoke",
        "notifications.open_history",
        "palette.open",
        "select.open",
        "session.new",
        "status.refresh",
        "table.sort",
        "tree.expand",
        "transcript.block.toggle",
        "transcript.timestamps.toggle",
        "composer.submit",
        "composer.external_editor",
        "tool.cancel",
        "tool.retry",
        "widget.activate",
    } <= catalog.command_names
    assert catalog.child_container_types == {
        "dock",
        "flex",
        "frame",
        "grid",
        "overlay",
        "scroll-view",
        "split",
        "stack",
        "tabs",
    }
    assert "label" not in catalog.focusable_widget_types
    assert "agent-transcript" in catalog.widget_types
    assert "agent-transcript" in catalog.focusable_widget_types
    assert "agent-composer" in catalog.widget_types
    assert "agent-composer" in catalog.focusable_widget_types
    assert "agent-tool-inspector" in catalog.widget_types
    assert "agent-tool-inspector" in catalog.focusable_widget_types
    assert "agent-diff-view" in catalog.widget_types
    assert "agent-diff-view" in catalog.focusable_widget_types
    assert "agent-graph" in catalog.widget_types
    assert "agent-graph" in catalog.focusable_widget_types
    assert "agent-approval" in catalog.widget_types
    assert "agent-approval" not in catalog.focusable_widget_types
    assert "markdown-view" in catalog.widget_types
    assert "markdown-view" in catalog.focusable_widget_types
    assert {"diff.apply", "diff.hunk.next"} <= catalog.command_names
    assert {"task.retry", "task.approval.open"} <= catalog.command_names
    assert len(catalog.widget_config_schemas) == 35
    assert (
        catalog.widget_config_schemas["label"]["$id"] == "avui.widget/label.config/v1"
    )


def test_exact_registered_custom_catalog_is_profile_independent_and_inert() -> None:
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
    assert catalog.widget_types == {"sparkline"}
    assert catalog.focusable_widget_types == {"sparkline"}
    assert catalog.profile_independent_widget_types == {"sparkline"}

    custom = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: sparkline, id: chart}]}}
""",
        RegistryValidationOptions(catalog=catalog),
    )
    assert custom.ok
    assert diagnostic_count(custom, "AVC-REGISTRY-PROFILE-DENIED") == 0

    missing_builtin = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: label, id: title}]}}
""",
        RegistryValidationOptions(catalog=catalog),
    )
    assert diagnostic_count(missing_builtin, "AVC-REGISTRY-TYPE") == 1


def test_selection_surfaces_have_agent_profile_and_closed_menu_shape() -> None:
    dashboard = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: command-palette, id: commands}]}}
"""
    )
    assert diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED") == 1

    agent = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
views:
  main:
    children:
      - {type: select, id: choice}
      - {type: menu, id: actions}
      - {type: command-palette, id: commands}
"""
    )
    assert diagnostic_count(agent, "AVC-REGISTRY-PROFILE-DENIED") == 0
    assert diagnostic_count(agent, "AVC-REGISTRY-TYPE") == 0


def test_agent_transcript_is_gated_to_the_agent_and_trusted_profiles() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: PROFILE}
views:
  main:
    children:
      - {type: agent-transcript, id: transcript, timestamp_mode: relative}
"""
    dashboard = registry_validate(source.replace("PROFILE", "dashboard"))
    assert diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED") == 1

    for profile in ("agent-repl", "trusted"):
        selected = registry_validate(source.replace("PROFILE", profile))
        assert selected.ok


def test_agent_composer_is_gated_and_uses_closed_bounded_configuration() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: PROFILE}
views:
  main:
    children:
      - {type: agent-composer, id: composer, history_capacity: 20, max_paste_bytes: 4096, completion_adapter: local.words}
"""
    dashboard = registry_validate(source.replace("PROFILE", "dashboard"))
    assert diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED") == 1
    for profile in ("agent-repl", "trusted"):
        assert registry_validate(source.replace("PROFILE", profile)).ok

    invalid = {
        "type": "agent-composer",
        "id": "composer",
        "max_paste_bytes": 1 << 20,
        "surprise": True,
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid),
        invalid,
        dict(core_declarative_catalog().widget_config_schemas["agent-composer"]),
    )
    assert {item.code for item in diagnostics} == {
        "AVC-STRUCTURE-RANGE",
        "AVC-STRUCTURE-UNKNOWN",
    }


def test_agent_tool_inspector_is_gated_to_agent_and_trusted_profiles() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: PROFILE}
views:
  main:
    children:
      - {type: agent-tool-inspector, id: tools}
"""
    assert (
        diagnostic_count(
            registry_validate(source.replace("PROFILE", "dashboard")),
            "AVC-REGISTRY-PROFILE-DENIED",
        )
        == 1
    )
    for profile in ("agent-repl", "trusted"):
        assert registry_validate(source.replace("PROFILE", profile)).ok


def test_agent_diff_view_is_gated_and_mode_is_closed() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: PROFILE}
views:
  main:
    children:
      - {type: agent-diff-view, id: review, mode: side-by-side}
"""
    assert (
        diagnostic_count(
            registry_validate(source.replace("PROFILE", "dashboard")),
            "AVC-REGISTRY-PROFILE-DENIED",
        )
        == 1
    )
    for profile in ("agent-repl", "trusted"):
        assert registry_validate(source.replace("PROFILE", profile)).ok


def test_agent_graph_is_gated_to_agent_and_trusted_profiles() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: PROFILE}
views:
  main:
    children:
      - {type: agent-graph, id: graph}
"""
    assert (
        diagnostic_count(
            registry_validate(source.replace("PROFILE", "dashboard")),
            "AVC-REGISTRY-PROFILE-DENIED",
        )
        == 1
    )
    for profile in ("agent-repl", "trusted"):
        assert registry_validate(source.replace("PROFILE", profile)).ok


def test_agent_model_provider_is_a_resolved_provider_reference() -> None:
    result = reference_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
settings:
  agent_model: {provider: provider:missing, parameters: {temperature: 0.2}}
providers:
  available: {type: static, value: ready}
views:
  main: {children: [{type: agent-composer, id: composer}]}
"""
    )
    assert diagnostic_count(result, "AVC-REFERENCE-DANGLING") == 1
    item = diagnostic(result, "AVC-REFERENCE-DANGLING")
    assert item is not None
    assert item.object_path == "/settings/agent_model/provider"


def test_dialog_is_agent_profiled_and_action_commands_are_referenced() -> None:
    dashboard = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: dialog, id: confirm, body: "Confirm?"}]}}
"""
    )
    assert diagnostic_count(dashboard, "AVC-REGISTRY-PROFILE-DENIED") == 1

    agent = reference_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
views:
  main:
    children:
      - type: dialog
        id: confirm
        body: {type: label, id: prompt, text: "Confirm?"}
        actions:
          - {label: OK, command: command:missing, role: default}
"""
    )
    assert diagnostic_count(agent, "AVC-REFERENCE-DANGLING") == 1
    item = diagnostic(agent, "AVC-REFERENCE-DANGLING")
    assert item is not None
    assert item.object_path == "/views/main/children/0/actions/0/command"

    catalog = core_declarative_catalog()
    valid_menu = {
        "type": "menu",
        "id": "actions",
        "items": "model:actions",
        "separators": ["divider"],
        "submenus": [{"parent": "file", "items": [{"id": "open"}]}],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(valid_menu),
        valid_menu,
        dict(catalog.widget_config_schemas["menu"]),
    )
    assert diagnostics == []

    unsupported = {
        "type": "select",
        "id": "choice",
        "submenus": [],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(unsupported),
        unsupported,
        dict(catalog.widget_config_schemas["select"]),
    )
    assert {item.code for item in diagnostics} == {"AVC-STRUCTURE-UNKNOWN"}


def test_registered_widget_fragments_use_shared_structural_diagnostics() -> None:
    catalog = core_declarative_catalog()
    value = {
        "type": "label",
        "id": "status",
        "align": "diagonal",
        "marquee_speed": 0,
        "typo": True,
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(value), value, dict(catalog.widget_config_schemas["label"])
    )
    assert {item.code for item in diagnostics} == {
        "AVC-STRUCTURE-ENUM",
        "AVC-STRUCTURE-RANGE",
        "AVC-STRUCTURE-UNKNOWN",
    }


def test_staged_layout_containers_are_core_profiled_and_closed() -> None:
    result = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: flex, id: row, children: [{type: label, id: a}]}
      - {type: grid, id: cells, children: [{type: label, id: b}]}
      - {type: frame, id: panel, title: Status, children: [{type: label, id: c}]}
      - {type: tabs, id: pages, active_index: 1, children: [{type: label, id: d}, {type: label, id: e}]}
      - {type: split, id: panes, weights: [2, 1], minima: [1, 3], children: [{type: label, id: f}, {type: label, id: g}]}
"""
    )
    assert result.ok

    catalog = core_declarative_catalog()
    invalid_flex = {
        "type": "flex",
        "id": "row",
        "items": [{"grow": 10_001, "align_self": "baseline"}],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid_flex),
        invalid_flex,
        dict(catalog.widget_config_schemas["flex"]),
    )
    assert {item.code for item in diagnostics} == {
        "AVC-STRUCTURE-ENUM",
        "AVC-STRUCTURE-RANGE",
    }

    invalid_grid = {
        "type": "grid",
        "id": "cells",
        "placements": [{"row": 0, "column": 0, "row_span": 0}],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid_grid),
        invalid_grid,
        dict(catalog.widget_config_schemas["grid"]),
    )
    assert {item.code for item in diagnostics} == {"AVC-STRUCTURE-RANGE"}

    invalid_split = {
        "type": "split",
        "id": "panes",
        "weights": [0, 1_000_001],
        "children": [
            {"type": "label", "id": "left"},
            {"type": "label", "id": "right"},
        ],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid_split),
        invalid_split,
        dict(catalog.widget_config_schemas["split"]),
    )
    assert [item.code for item in diagnostics].count("AVC-STRUCTURE-RANGE") == 2

    invalid_frame = {
        "type": "frame",
        "id": "panel",
        "padding": -1,
        "children": [
            {"type": "label", "id": "one"},
            {"type": "label", "id": "two"},
        ],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid_frame),
        invalid_frame,
        dict(catalog.widget_config_schemas["frame"]),
    )
    assert [item.code for item in diagnostics].count("AVC-STRUCTURE-RANGE") == 2

    missing_content = {"type": "frame", "id": "empty"}
    diagnostics = validate_schema_fragment(
        SourceDocument(missing_content),
        missing_content,
        dict(catalog.widget_config_schemas["frame"]),
    )
    assert {item.code for item in diagnostics} == {"AVC-STRUCTURE-REQUIRED"}

    invalid_tabs = {
        "type": "tabs",
        "id": "pages",
        "active_index": -1,
        "children": [{"type": "label", "id": "page"}],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid_tabs),
        invalid_tabs,
        dict(catalog.widget_config_schemas["tabs"]),
    )
    assert {item.code for item in diagnostics} == {"AVC-STRUCTURE-RANGE"}


# Covers AVUI-CFG-024 (denial leg): declaring content unavailable in the
# active profile is a validation error; the closed six-profile matrix
# itself is pinned in test_config_schema.py.
def test_staged_form_controls_require_full_catalog_profile() -> None:
    core = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: checkbox, id: agree}]}}
"""
    )
    assert diagnostic_count(core, "AVC-REGISTRY-PROFILE-DENIED") == 1

    trusted = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views: {main: {children: [{type: checkbox, id: agree}]}}
"""
    )
    assert diagnostic_count(trusted, "AVC-REGISTRY-PROFILE-DENIED") == 0
    assert diagnostic_count(trusted, "AVC-REGISTRY-TYPE") == 0


def test_status_surfaces_use_dashboard_and_closed_schemas() -> None:
    core = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: status-bar, id: status}]}}
"""
    )
    assert diagnostic_count(core, "AVC-REGISTRY-PROFILE-DENIED") == 1

    dashboard = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views:
  main:
    children:
      - {type: status-bar, id: status, fields: [{id: mode, width: flex, state: degraded}]}
      - {type: notification-center, id: notices, max_visible: 5, duration: 2.5, muted_severities: [info, warning]}
"""
    )
    assert dashboard.ok

    catalog = core_declarative_catalog()
    invalid_status = {
        "type": "status-bar",
        "id": "status",
        "fields": [{"id": "mode", "width": "sideways", "typo": True}],
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid_status),
        invalid_status,
        dict(catalog.widget_config_schemas["status-bar"]),
    )
    assert {item.code for item in diagnostics} == {
        "AVC-STRUCTURE-SCHEMA",
        "AVC-STRUCTURE-UNKNOWN",
    }

    invalid_notices = {
        "type": "notification-center",
        "id": "notices",
        "max_visible": 0,
        "position": "middle",
    }
    diagnostics = validate_schema_fragment(
        SourceDocument(invalid_notices),
        invalid_notices,
        dict(catalog.widget_config_schemas["notification-center"]),
    )
    assert {item.code for item in diagnostics} == {
        "AVC-STRUCTURE-ENUM",
        "AVC-STRUCTURE-RANGE",
    }


def test_canvas_requires_registered_renderer_name_and_dashboard_profile() -> None:
    core = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: canvas, id: chart, renderer: request-rate}]}}
"""
    )
    assert diagnostic_count(core, "AVC-REGISTRY-PROFILE-DENIED") == 1

    dashboard = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
views: {main: {children: [{type: canvas, id: chart, renderer: request-rate}]}}
"""
    )
    assert dashboard.ok

    schema = dict(core_declarative_catalog().widget_config_schemas["canvas"])
    missing = {"type": "canvas", "id": "chart"}
    assert {
        item.code
        for item in validate_schema_fragment(SourceDocument(missing), missing, schema)
    } == {"AVC-STRUCTURE-REQUIRED"}
    callable_value = {
        "type": "canvas",
        "id": "chart",
        "renderer": "lambda x: x",
    }
    assert {
        item.code
        for item in validate_schema_fragment(
            SourceDocument(callable_value), callable_value, schema
        )
    } == {"AVC-STRUCTURE-PATTERN"}


def test_registered_types_and_profile_denials_accumulate() -> None:
    result = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  code: {type: callable}
  net: {type: http, url: "https://example.invalid"}
  mystery: {type: invented}
models: {state: {type: invented}}
views:
  main:
    children: [{type: invented, id: mystery}]
"""
    )
    assert diagnostic_count(result, "AVC-REGISTRY-TYPE") >= 4
    assert diagnostic_count(result, "AVC-REGISTRY-PROFILE-DENIED") == 0


def test_trusted_profile_override_and_injected_plugin_metadata() -> None:
    trusted = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {net: {type: http, url: "https://example.invalid"}}
"""
    )
    assert diagnostic_count(trusted, "AVC-REGISTRY-TYPE") == 1

    catalog = declarative_catalog(
        core_widget_registrations(), [ProviderRegistration("http")]
    )
    registered = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {net: {type: http, url: "https://example.invalid"}}
""",
        RegistryValidationOptions(catalog=catalog),
    )
    assert registered.ok

    overridden = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, argv: [/bin/true]}}
""",
        RegistryValidationOptions(profile_override="restricted"),
    )
    assert diagnostic_count(overridden, "AVC-REGISTRY-PROFILE-DENIED") == 1

    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
plugins: [{name: charts, version: "1.0.0"}]
"""
    assert diagnostic_count(registry_validate(source), "AVC-REGISTRY-PLUGIN") == 1
    assert registry_validate(
        source,
        RegistryValidationOptions(allow_optional_plugin_declarations=True),
    ).ok
    catalog = replace(core_declarative_catalog(), plugin_names=frozenset({"charts"}))
    assert registry_validate(source, RegistryValidationOptions(catalog=catalog)).ok


# Covers AVUI-CFG-011: no serialized callables or load-time code —
# expressions must be registered names or the bounded restricted
# grammar, and dialog actions reference registered command names only.
def test_transform_names_or_bounded_restricted_expressions_only() -> None:
    result = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: 2}}
models: {target: {type: scalar}}
bindings:
  - id: valid
    source: provider:source
    target: model:target
    transform: [round, "value > 1"]
  - id: hostile
    source: provider:source
    target: model:target
    transform: ["__import__('os')"]
"""
    )
    assert diagnostic_count(result, "AVC-REGISTRY-TRANSFORM") == 1
    failure = diagnostic(result, "AVC-REGISTRY-TRANSFORM")
    assert failure is not None and "neither registered" in failure.message

    assert validate_transform_syntax(
        'not (value.items[0].count >= 2 and startswith(value.name, "x"))'
    ).ok
    for hostile in (
        "value.__class__",
        "[item for item in value]",
        "value < 2 < 3",
        "open('/tmp/x')",
        "value + 1",
    ):
        assert not validate_transform_syntax(hostile).ok


def test_restricted_transform_parser_matches_cpp_accept_reject_corpus() -> None:
    corpus = ROOT / "cpp/tests/data/transforms/transform_corpus.jsonl"
    cases = [
        json.loads(line)
        for line in corpus.read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert len(cases) >= 40
    for case in cases:
        result = validate_transform_syntax(case["expr"])
        assert result.ok is case["accept"], (
            f"{case['name']}: {case['expr']!r}: {result.message}"
        )


def test_all_closed_reference_namespaces_resolve_from_one_symbol_table() -> None:
    result = reference_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
providers: {source: {type: static, value: 1}}
models: {state: {type: scalar}}
transforms: {positive: "value > 0"}
bindings:
  - {id: feed, source: "provider:source.value", target: "model:state.value", transform: [positive]}
  - {id: paint, source: "model:state.value", target: "widget:grid.value"}
commands:
  sort: {command: "command:table.sort", args: {widget: grid}}
keymaps: [{key: s, command: "command:sort"}]
themes: [{name: night, styles: {}}]
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: table, id: grid, model: "model:state", theme: "theme:night"}
          - {type: label, id: status}
"""
    )
    assert result.ok


def test_dangling_references_accumulate_with_suggestions() -> None:
    result = reference_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: 1}}
models: {state: {type: scalar}}
bindings:
  - {id: broken, source: "provider:missing.value", target: "widget:nope.text"}
commands: {go: {command: "command:nope"}}
views: {main: {children: [{type: label, id: status}]}}
"""
    )
    assert diagnostic_count(result, "AVC-REFERENCE-DANGLING") == 3
    first = diagnostic(result, "AVC-REFERENCE-DANGLING")
    assert first is not None and first.suggestion is not None


def test_literal_payloads_and_extension_trees_are_not_references() -> None:
    result = reference_validate(
        """
schema: avui.app/v1
application:
  name: Demo
  id: com.example.demo
  profile: core
  metadata: {example: "provider:not-a-symbol"}
providers:
  source: {type: static, value: "model:not-a-symbol"}
commands:
  show: {command: "command:table.sort", args: {text: "widget:not-a-symbol"}}
views:
  main:
    children: [{type: label, id: status, text: "theme:not-a-symbol"}]
x-vendor: {source: "provider:not-a-symbol"}
"""
    )
    assert result.ok


# Covers AVUI-CFG-008: composition is children sequences or named slots
# only — children/slots on a slot-less label and undeclared slot names
# (next test) are validation errors.
def test_duplicate_widget_ids_and_invalid_composition_are_rejected() -> None:
    result = reference_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - {type: label, id: same, children: [{type: label, id: child}]}
      - {type: label, id: same, slots: {title: {type: label, id: slotted}}}
"""
    )
    assert diagnostic_count(result, "AVC-REFERENCE-DUPLICATE") == 1
    assert diagnostic_count(result, "AVC-REFERENCE-CHILDREN") == 1
    assert diagnostic_count(result, "AVC-REFERENCE-SLOT") == 1


def test_injected_slot_metadata_validates_exact_slot_names() -> None:
    catalog = core_declarative_catalog()
    slot_catalog = replace(
        catalog,
        widget_types=catalog.widget_types | {"panel"},
        widget_slots=MappingProxyType(
            {**catalog.widget_slots, "panel": frozenset({"header", "body"})}
        ),
    )
    result = reference_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
views:
  main:
    children:
      - type: panel
        id: panel
        slots:
          header: {type: label, id: header}
          footer: {type: label, id: footer}
""",
        RegistryValidationOptions(catalog=slot_catalog),
    )
    assert diagnostic_count(result, "AVC-REFERENCE-SLOT") == 1
    failure = diagnostic(result, "AVC-REFERENCE-SLOT")
    assert failure is not None
    assert failure.object_path == "/views/main/children/0/slots/footer"


def test_registry_and_reference_accumulation_is_bounded() -> None:
    result = registry_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  one: {type: no-one}
  two: {type: no-two}
  three: {type: no-three}
""",
        RegistryValidationOptions(max_diagnostics=2),
    )
    assert len(result.diagnostics) == 3
    assert diagnostic(result, "AVC-DIAGNOSTIC-LIMIT") is not None


def test_integrated_stages_one_through_seven_accumulate_in_order(
    tmp_path: Path,
) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {id: com.example.demo, profile: core}
providers: {source: {type: invented}}
bindings:
  - {id: broken, source: "provider:missing", target: "model:missing"}
""",
        encoding="utf-8",
    )
    result = load_resolved_app(config)
    codes = [item.code for item in result.diagnostics]
    assert "AVC-STRUCTURE-REQUIRED" in codes
    assert "AVC-REGISTRY-TYPE" in codes
    assert diagnostic_count(result, "AVC-REFERENCE-DANGLING") == 2
    assert codes.index("AVC-STRUCTURE-REQUIRED") < codes.index("AVC-REGISTRY-TYPE")
    assert all(item.location.file == str(config) for item in result.diagnostics)


def test_catalog_is_an_inert_value_snapshot() -> None:
    catalog = core_declarative_catalog()
    assert isinstance(catalog, DeclarativeCatalog)
    assert catalog is core_declarative_catalog()
    assert not catalog.plugin_names

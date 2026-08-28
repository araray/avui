"""Python semantic/lint parity tests (Table 8.8 stage 8)."""

from __future__ import annotations

from pathlib import Path

from avui.config import (
    Diagnostic,
    SemanticValidationOptions,
    Severity,
    SourceResult,
    load_semantically_validated_app,
    parse_app_source,
    validate_app_semantics,
)


def semantic_validate(
    source: str, options: SemanticValidationOptions | None = None
) -> SourceResult:
    parsed = parse_app_source(source, "semantic-test.yaml")
    assert parsed.document is not None
    return validate_app_semantics(parsed.document, options)


def diagnostic_count(result: SourceResult, code: str) -> int:
    return sum(item.code == code for item in result.diagnostics)


def diagnostic(result: SourceResult, code: str) -> Diagnostic | None:
    return next((item for item in result.diagnostics if item.code == code), None)


def test_suppressions_and_strict_promotion_come_from_catalog_ids() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {lint: {disable: [AVL-PROVIDER-UNUSED]}}
providers: {unused: {type: static, value: 1}}
views: {main: {children: [{type: label, id: status}]}}
"""
    ordinary = semantic_validate(source)
    assert diagnostic_count(ordinary, "AVL-PROVIDER-UNUSED") == 0
    focus = diagnostic(ordinary, "AVL-FOCUS-NONE")
    assert focus is not None and focus.severity is Severity.WARNING
    assert ordinary.ok

    strict = semantic_validate(source, SemanticValidationOptions(strict=True))
    promoted = diagnostic(strict, "AVL-FOCUS-NONE")
    assert promoted is not None and promoted.severity is Severity.ERROR
    assert not strict.ok


def test_provider_usage_and_stale_pairing_are_distinguished() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  used: {type: static, value: 1}
  unused: {type: static, value: 2}
models: {state: {type: scalar}}
bindings: [{id: feed, source: "provider:used", target: "model:state"}]
"""
    )
    unused = diagnostic(result, "AVL-PROVIDER-UNUSED")
    assert unused is not None and "unused" in unused.message
    stale = diagnostic(result, "AVL-PROVIDER-NO-STALE-POLICY")
    assert stale is not None and stale.severity is Severity.INFO


def test_duplicate_hotkeys_require_overlapping_scope() -> None:
    disjoint = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
keymaps:
  - {key: s, command: "command:table.sort", when: "state:enabled"}
  - {key: s, command: "command:text.copy", when: "state:disabled"}
"""
    )
    assert diagnostic_count(disjoint, "AVL-HOTKEY-DUPLICATE") == 0

    overlap = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
keymaps:
  - {key: s, command: "command:table.sort", when: "state:focused"}
  - {key: s, command: "command:text.cut", when: "state:focused"}
"""
    )
    assert diagnostic_count(overlap, "AVL-HOTKEY-DUPLICATE") == 1


def test_command_chains_must_reach_a_registered_handler() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
commands:
  good: {command: "command:table.sort"}
  alias: {command: "command:good"}
  cycle-a: {command: "command:cycle-b"}
  cycle-b: {command: "command:cycle-a"}
"""
    )
    assert diagnostic_count(result, "AVL-COMMAND-NO-HANDLER") == 2


def test_command_forms_and_bounded_parallelism_are_validated() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  missing: {type: command}
  ambiguous: {type: command, argv: [/bin/true], cmd: /bin/true}
  shell-mix: {type: command, shell: true, argv: [/bin/true], cmd: /bin/true}
  unbounded: {type: command, argv: [/bin/true], overlap: parallel}
  bad-tokenization: {type: command, cmd: "echo value > output"}
"""
    )
    assert diagnostic_count(result, "AVC-SEMANTIC-EXECUTION") == 5
    assert diagnostic_count(result, "AVL-COMMAND-SHELL") == 1


def test_binding_cross_field_rules_accumulate() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {source: {type: static, value: []}}
models: {rows: {type: table}}
bindings:
  - {id: duplicate, source: "provider:source", target: "model:rows", on_null: fallback}
  - id: duplicate
    source: "provider:source"
    target: "model:rows"
    merge: upsert
    update: {mode: sample-every-N}
"""
    )
    assert diagnostic_count(result, "AVC-SEMANTIC-DUPLICATE") == 1
    assert diagnostic_count(result, "AVC-SEMANTIC-BINDING") == 3


def test_table_without_stable_model_key_uses_catalog_warning() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
models: {rows: {type: table}}
views:
  main:
    children: [{type: table, id: grid, model: "model:rows"}]
"""
    )
    assert diagnostic_count(result, "AVL-TABLE-NO-KEY") == 1
    assert diagnostic_count(result, "AVL-FOCUS-NONE") == 0


def test_inline_secret_heuristic_skips_references_extensions_and_marks() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  source:
    type: static
    value: 1
    env:
      API_TOKEN: inline-value
      PASSWORD: "${secret:vault/password}"
x-vendor: {access_token: intentionally-opaque}
"""
    )
    inline = diagnostic(result, "AVL-SECRET-INLINE")
    assert inline is not None
    assert inline.object_path == "/providers/source/env/API_TOKEN"

    parsed = parse_app_source(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  source: {type: static, value: 1, env: {AUTH_TOKEN: "Bearer ${secret:vault/token}"}}
"""
    )
    assert parsed.document is not None
    parsed.document.secret_paths.add("/providers/source/env/AUTH_TOKEN")
    marked = validate_app_semantics(parsed.document)
    assert diagnostic_count(marked, "AVL-SECRET-INLINE") == 0


def test_unknown_lint_suppression_is_a_stable_error() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {lint: {disable: [AVL-NOT-REAL]}}
"""
    )
    assert diagnostic_count(result, "AVC-SEMANTIC-LINT") == 1


def test_view_composition_and_scroll_cardinality_are_enforced() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children: [{type: button, id: action}]
    slots:
      body:
        type: scroll-view
        id: scroller
        children:
          - {type: button, id: one}
          - {type: button, id: two}
"""
    )
    assert diagnostic_count(result, "AVC-SEMANTIC-TREE") == 2


def test_structurally_invalid_values_do_not_crash_later_stage() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  job: {type: command, shell: wrong, overlap: 42, argv: nope}
bindings: [{id: b, source: 42, target: false, on_null: 7}]
keymaps: [{key: 7, command: false}]
"""
    )
    assert result.document is not None


def test_semantic_diagnostics_are_bounded() -> None:
    result = semantic_validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  one: {type: static, value: 1}
  two: {type: static, value: 2}
  three: {type: static, value: 3}
""",
        SemanticValidationOptions(max_diagnostics=2),
    )
    assert len(result.diagnostics) == 3
    assert result.diagnostics[-1].code == "AVC-DIAGNOSTIC-LIMIT"


def test_file_entry_point_accumulates_stages_one_through_eight(
    tmp_path: Path,
) -> None:
    config = tmp_path / "app.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {id: com.example.demo, profile: core}
providers: {source: {type: invented}}
bindings: [{id: broken, source: "provider:missing", target: "model:missing", on_null: fallback}]
""",
        encoding="utf-8",
    )
    result = load_semantically_validated_app(config)
    codes = [item.code for item in result.diagnostics]
    assert "AVC-STRUCTURE-REQUIRED" in codes
    assert "AVC-REGISTRY-TYPE" in codes
    assert codes.count("AVC-REFERENCE-DANGLING") == 2
    assert "AVC-SEMANTIC-BINDING" in codes
    assert all(item.location.file == str(config) for item in result.diagnostics)

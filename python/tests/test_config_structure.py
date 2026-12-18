"""Python generated-schema validation tests for Table 8.8 stage 5."""

from __future__ import annotations

from pathlib import Path

from avui.config import (
    Severity,
    SourceResult,
    StructuralValidationOptions,
    load_structurally_validated_app,
    parse_app_source,
    validate_app_structure,
)


def validate(
    source: str, options: StructuralValidationOptions | None = None
) -> SourceResult:
    parsed = parse_app_source(source, "structure.yaml")
    assert parsed.document is not None
    return validate_app_structure(
        parsed.document, options or StructuralValidationOptions()
    )


def test_type_required_enum_pattern_range_and_unique_accumulate() -> None:
    result = validate(
        """
schema: avui.app/v1
application: {name: Demo, id: bad, profile: nowhere}
settings: {target_fps: 0, capabilities: [network.http, network.http]}
bindings: [{id: bind, source: 7, target: widget:missing.text}]
"""
    )
    codes = [item.code for item in result.diagnostics]
    assert "AVC-STRUCTURE-PATTERN" in codes
    assert "AVC-STRUCTURE-ENUM" in codes
    assert "AVC-STRUCTURE-RANGE" in codes
    assert "AVC-STRUCTURE-UNIQUE" in codes
    assert "AVC-STRUCTURE-TYPE" in codes


# Covers AVUI-CFG-014: unknown keys are errors with an edit-distance
# "did you mean" suggestion; the warn relaxation is the explicit
# settings.unknown_keys knob only (next test).
# Covers AVUI-CFG-015: keys under x- are the extension namespace,
# never rejected as unknown (normalize preserves them verbatim).
def test_unknown_keys_suggest_and_extensions_remain_open() -> None:
    result = validate(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core, profille: core}
x-acme: {arbitrary: [content]}
"""
    )
    unknown = [
        item for item in result.diagnostics if item.code == "AVC-STRUCTURE-UNKNOWN"
    ]
    assert len(unknown) == 1
    assert unknown[0].object_path == "/application/profille"
    assert unknown[0].suggestion == "did you mean 'profile'?"
    assert unknown[0].location.line == 3


def test_document_can_downgrade_unknown_keys_except_in_strict_mode() -> None:
    source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {unknown_keys: warn, typo: true}
"""
    relaxed = validate(source)
    diagnostic = next(
        item for item in relaxed.diagnostics if item.code == "AVC-STRUCTURE-UNKNOWN"
    )
    assert diagnostic.severity is Severity.WARNING
    assert relaxed.ok

    strict = validate(source, StructuralValidationOptions(strict_unknown_keys=True))
    strict_diagnostic = next(
        item for item in strict.diagnostics if item.code == "AVC-STRUCTURE-UNKNOWN"
    )
    assert strict_diagnostic.severity is Severity.ERROR
    assert not strict.ok


def test_structural_diagnostics_are_bounded() -> None:
    result = validate(
        """
schema: avui.app/v1
application: {name: Demo, id: bad, profile: nowhere, typo: true}
another: true
""",
        StructuralValidationOptions(max_diagnostics=1),
    )
    assert len(result.diagnostics) == 2
    assert result.diagnostics[-1].code == "AVC-DIAGNOSTIC-LIMIT"


def test_composed_structural_diagnostic_retains_import_context(
    tmp_path: Path,
) -> None:
    child = tmp_path / "child.yaml"
    child.write_text(
        """
schema: avui.app/v1
application: {name: Child, id: com.example.child, profile: core}
providers:
  source: {type: static, value: 1, valu: 2}
""",
        encoding="utf-8",
    )
    root = tmp_path / "app.yaml"
    root.write_text(
        """
schema: avui.app/v1
application: {name: Root, id: com.example.root, profile: core}
imports: [{from: child.yaml, as: metrics}]
""",
        encoding="utf-8",
    )

    result = load_structurally_validated_app(str(root))
    unknown = next(
        item for item in result.diagnostics if item.code == "AVC-STRUCTURE-UNKNOWN"
    )

    assert unknown.object_path == "/providers/metrics~1source/valu"
    assert unknown.location.file == str(child)
    assert unknown.import_chain[0].file == str(root)

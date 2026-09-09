"""Domain message migration tests (AVUI-I18N-001/002, batch I1A).

Covers the core/runtime/config/control/persistence call sites migrated onto
the I0 localization foundation: English rendering of every migrated catalog
entry, end-to-end error messages through the migrated call sites, one
synthetic reordered-placeholder catalog (same placeholder names and types in
a different word order must still format by name and must pass the
completeness lint, while retyped placeholders must fail it), and the
ASCII-safe fallback behavior under the C locale.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from avui.config.migration import ConfigMigrationError, _canonical_target
from avui.control.approval import (
    ApprovalError,
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRequest,
    ApprovalRisk,
)
from avui.control.reload_operation import ReloadOperationError, _text
from avui.core.persistence import exact_json_value
from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    Locale,
)
from avui.messages import english_catalog, translate
from avui.persistence.restore import RestoreError, RestoreErrorCode, plan_restore

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "i18n_lint.py"
_CATALOG = _REPO_ROOT / "resources" / "i18n" / "avui.catalog.en.v1.json"
_REORDERED = _REPO_ROOT / "python" / "tests" / "fixtures" / (
    "i18n_reordered_catalog.json"
)
_TYPE_MISMATCH = _REPO_ROOT / "python" / "tests" / "fixtures" / (
    "i18n_type_mismatch_catalog.json"
)

_MIGRATED_SIMPLE = [
    ("core.persistence.bounds", {"context": "persistence value"},
     "persistence value exceeds structural bounds."),
    ("core.persistence.finite", {"context": "persistence value"},
     "persistence value must be finite."),
    ("core.persistence.integer_range", {"context": "persistence value"},
     "persistence value integer is out of range."),
    ("core.persistence.json_type", {"context": "persistence value"},
     "persistence value must contain only exact JSON values."),
    ("core.persistence.keys_type", {"context": "persistence value"},
     "persistence value object keys must be strings."),
    ("core.persistence.keys_unicode", {"context": "persistence value"},
     "persistence value object keys must contain valid Unicode."),
    ("core.persistence.unicode", {"context": "persistence value"},
     "persistence value must contain valid Unicode."),
    ("config.migration.source_not_mapping", {},
     "Legacy configuration must be a mapping."),
    ("control.approval.arguments_bounds", {},
     "Approval arguments exceed the byte bound."),
    ("control.approval.arguments_type", {},
     "Approval arguments must be an object."),
    ("control.approval.id_reserved", {}, "Approval id is reserved."),
    ("control.approval.preview_ref_address", {},
     "Approval preview reference must be a canonical address."),
    ("control.approval.target_address", {},
     "Approval target must be a canonical address."),
    ("control.approval.timeout_bounds", {},
     "Approval timeout is outside the supported bounds."),
    ("control.reload.field_bound", {"field": "id", "maximum": 256},
     "id exceeds 256 characters."),
    ("control.reload.field_empty", {"field": "id"},
     "id must be non-empty text."),
    ("control.reload.field_unicode", {"field": "id"},
     "id must be valid Unicode."),
    ("persistence.restore.declaration_default", {},
     "Restore declaration has an invalid default value."),
    ("persistence.restore.section_name", {},
     "Restore section name must be non-empty bounded text."),
    ("persistence.restore.stable_id", {},
     "Restore object stable ID must be non-empty bounded text."),
    ("persistence.restore.unique_keys", {},
     "Restore fields require unique bounded keys."),
    ("persistence.restore.unique_stable_ids", {},
     "Restore objects require unique bounded stable IDs."),
    ("runtime.session.closed_start", {},
     "Cannot start a closed runtime session."),
    ("runtime.session.live_exists", {},
     "Application already has a live runtime session."),
    ("runtime.session.start_once", {}, "Start called more than once."),
    ("runtime.stdio.sink_locked", {},
     "Stdio diagnostic sink cannot change after terminal acquisition."),
]


@pytest.mark.parametrize(("message_id", "args", "expected"), _MIGRATED_SIMPLE)
def test_english_rendering(
    message_id: str, args: dict[str, str | int], expected: str
) -> None:
    assert translate(message_id, **args) == expected


def test_typed_placeholders_render_by_name() -> None:
    assert (
        translate("config.migration.target_unsupported", target=repr("v2"))
        == "Unsupported migration target 'v2'."
    )
    assert (
        translate("runtime.session.writer_context", operation="render")
        == "render called outside the UI-writer context."
    )
    assert translate(
        "config.migration.declared_schema", schema=repr("avui.app/v2")
    ) == (
        "Declared schema identifier 'avui.app/v2' is not a legacy document"
        " and is never heuristic-migrated."
    )


# --- end-to-end behavior through the migrated call sites -------------------


def test_core_persistence_uses_catalog_messages() -> None:
    with pytest.raises(ValueError) as finite:
        exact_json_value(float("inf"))
    assert str(finite.value) == "persistence value must be finite."
    with pytest.raises(ValueError) as bounds:
        exact_json_value([[]], _depth=99)
    assert str(bounds.value) == "persistence value exceeds structural bounds."


def test_config_migration_uses_catalog_messages() -> None:
    with pytest.raises(ConfigMigrationError) as target:
        _canonical_target("v2")
    assert str(target.value) == "Unsupported migration target 'v2'."
    assert target.value.code == "config.migration_target_unsupported"


def _approval_request(identifier: str) -> ApprovalRequest:
    return ApprovalRequest(
        identifier=identifier,
        capability="filesystem.write",
        operation="command.invoke",
        target="avui://app/demo/command/files.write",
        arguments={"path": "/tmp/output"},
        origin=ApprovalOrigin(
            ApprovalOriginKind.EXTERNAL, "orchestrator", "0.4", "stdio"
        ),
        risk=ApprovalRisk.HIGH,
        trace_id=f"trace-{identifier}",
        consequences="Writes the selected output file.",
    )


def test_control_approval_uses_catalog_messages() -> None:
    with pytest.raises(ApprovalError) as reserved:
        _approval_request(".")
    assert str(reserved.value) == "Approval id is reserved."
    assert _approval_request("allow-write").identifier == "allow-write"


def test_control_reload_uses_catalog_messages() -> None:
    with pytest.raises(ReloadOperationError) as bound:
        _text("x" * 5, "id", maximum=4)
    assert str(bound.value) == "id exceeds 4 characters."
    assert _text("ok", "id", maximum=4) == "ok"


def test_persistence_restore_uses_catalog_messages() -> None:
    with pytest.raises(RestoreError) as section:
        plan_restore("", None, [])  # type: ignore[arg-type]
    assert str(section.value) == (
        "Restore section name must be non-empty bounded text."
    )
    assert section.value.code == RestoreErrorCode.INVALID_DECLARATION


# --- synthetic reordered-placeholder catalog -------------------------------


def test_reordered_placeholder_catalog_formats_by_name() -> None:
    reordered = Catalog.from_path(_REORDERED)
    formatter = Formatter(
        CatalogChain([reordered, english_catalog()]), AsciiLocalization(), Locale()
    )
    result = formatter.format(
        "control.reload.field_bound",
        {"field": Argument.text("id"), "maximum": Argument.number(256)},
    )
    assert result.ok
    assert result.text == "256 characters is the bound that id exceeds."
    fallback = formatter.format("runtime.session.start_once", {})
    assert fallback.ok
    assert fallback.text == "Start called more than once."


def test_reordering_is_by_name_not_position() -> None:
    reordered = Catalog.from_path(_REORDERED)
    formatter = Formatter(
        CatalogChain([reordered, english_catalog()]), AsciiLocalization(), Locale()
    )
    forward = formatter.format(
        "control.reload.field_bound",
        {"field": Argument.text("id"), "maximum": Argument.number(8)},
    )
    backward = formatter.format(
        "control.reload.field_bound",
        {"maximum": Argument.number(8), "field": Argument.text("id")},
    )
    assert forward.text == backward.text


def test_lint_accepts_reordered_but_rejects_retyped_placeholders() -> None:
    spec = importlib.util.spec_from_file_location("i18n_lint", _SCRIPT)
    assert spec is not None and spec.loader is not None
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)

    assert lint.lint_catalog([_CATALOG, _REORDERED]) == []
    findings = lint.lint_catalog([_CATALOG, _TYPE_MISMATCH])
    assert any("placeholder signature" in finding for finding in findings)


# --- ASCII fallback --------------------------------------------------------


def test_ascii_locale_renders_ascii_safe_messages() -> None:
    formatter = Formatter(
        CatalogChain([english_catalog()]), AsciiLocalization(), Locale.c()
    )
    result = formatter.format(
        "control.reload.field_bound",
        {"field": Argument.text("id"), "maximum": Argument.number(256)},
    )
    assert result.ok
    assert result.text == "id exceeds 256 characters."
    assert result.text.isascii()


def test_missing_message_falls_back_to_english_ascii() -> None:
    reordered = Catalog.from_path(_REORDERED)
    formatter = Formatter(
        CatalogChain([reordered, english_catalog()]), AsciiLocalization(), Locale.c()
    )
    result = formatter.format(
        "core.persistence.bounds", {"context": Argument.text("persistence value")}
    )
    assert result.ok
    assert result.text == "persistence value exceeds structural bounds."
    assert result.text.isascii()


def test_missing_arguments_stay_ascii_and_visible() -> None:
    formatter = Formatter(
        CatalogChain([english_catalog()]), AsciiLocalization(), Locale.c()
    )
    result = formatter.format("config.migration.target_unsupported", {})
    assert result.text.isascii()
    assert not result.ok

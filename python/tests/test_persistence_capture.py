"""Declared persistence capture and sensitivity policy (SER-002…004)."""

from __future__ import annotations

from typing import cast

import pytest

from avui.core import PersistenceField, Sensitivity
from avui.core.persistence import JsonValue
from avui.persistence import (
    CaptureContext,
    CaptureError,
    CaptureErrorCode,
    PersistenceObject,
    RedactionResult,
    capture_declared_fields,
    capture_snapshot_section,
)


def _object(**values: object) -> PersistenceObject:
    return PersistenceObject(
        "editor",
        (
            PersistenceField("width", "integer", 80, Sensitivity.PUBLIC),
            PersistenceField("mode", "string", "normal", Sensitivity.INTERNAL),
            PersistenceField("draft", "string", "", Sensitivity.SENSITIVE),
            PersistenceField("token", "string", "", Sensitivity.SECRET),
        ),
        values,
    )


def test_capture_serializes_only_declared_public_internal_and_redacted_fields() -> None:
    calls: list[tuple[str, str, object]] = []

    def redact(context: CaptureContext, value: object) -> RedactionResult:
        calls.append((context.stable_id, context.field.key, value))
        return RedactionResult.keep("[safe]")

    captured = capture_declared_fields(
        _object(width=120, draft="password=hunter2", ignored="not declared"),
        redactor=redact,
    )
    assert captured == {"width": 120, "mode": "normal", "draft": "[safe]"}
    assert calls == [("editor", "draft", "password=hunter2")]


def test_sensitive_value_may_be_excluded_but_never_bypasses_redaction() -> None:
    assert capture_declared_fields(
        _object(draft="confidential"),
        redactor=lambda _context, _value: RedactionResult.exclude(),
    ) == {"width": 80, "mode": "normal"}

    with pytest.raises(CaptureError) as caught:
        capture_declared_fields(_object(draft="confidential"))
    assert caught.value.code is CaptureErrorCode.REDACTOR_REQUIRED


# Covers AVUI-AGT-019: a secret value reaching the capture boundary
# is a hard failure, and sensitive values never bypass redaction.
def test_secret_value_reaching_capture_is_a_hard_failure() -> None:
    with pytest.raises(CaptureError) as caught:
        capture_declared_fields(
            _object(token="resolved-secret"),
            redactor=lambda _context, value: RedactionResult.keep(value),
        )
    assert caught.value.code is CaptureErrorCode.SECRET_VALUE


def test_capture_rejects_duplicate_fields_and_type_mismatch() -> None:
    duplicate = PersistenceObject(
        "editor",
        (
            PersistenceField("width", "integer", 80),
            PersistenceField("width", "integer", 90),
        ),
        {},
    )
    with pytest.raises(CaptureError) as caught:
        capture_declared_fields(duplicate)
    assert caught.value.code is CaptureErrorCode.INVALID_DECLARATION

    with pytest.raises(CaptureError) as caught:
        capture_declared_fields(
            _object(width=True, draft="safe"),
            redactor=lambda *_: RedactionResult.exclude(),
        )
    assert caught.value.code is CaptureErrorCode.INVALID_VALUE


def test_capture_section_addresses_objects_only_by_stable_id() -> None:
    section = capture_snapshot_section(
        "avui.widgets/v1",
        1,
        (
            _object(width=100, draft="a"),
            PersistenceObject(
                "table",
                (PersistenceField("sort", "array", []),),
                {"sort": ["name", "asc"], "structural_path": "/0/2"},
            ),
        ),
        redactor=lambda _context, _value: RedactionResult.exclude(),
    )
    assert section.fields == {
        "editor": {"width": 100, "mode": "normal"},
        "table": {"sort": ["name", "asc"]},
    }

    with pytest.raises(CaptureError) as caught:
        capture_snapshot_section(
            "avui.widgets/v1",
            1,
            (_object(draft="a"), _object(draft="b")),
            redactor=lambda *_: RedactionResult.exclude(),
        )
    assert caught.value.code is CaptureErrorCode.DUPLICATE_STABLE_ID


def test_persistence_field_defaults_are_detached_exact_json() -> None:
    default: list[JsonValue] = [{"value": 1}]
    field = PersistenceField("state", "array", default)
    default.clear()
    assert field.default == [{"value": 1}]
    with pytest.raises(ValueError):
        PersistenceField("state", "array", cast(JsonValue, [object()]))


def test_recovered_nullable_and_domain_field_types_are_captureable() -> None:
    section = capture_snapshot_section(
        "avui.session/v1",
        1,
        (
            PersistenceObject(
                "session",
                (
                    PersistenceField(
                        "session.id", "session-id", None, Sensitivity.INTERNAL
                    ),
                    PersistenceField(
                        "composer.history", "string-ring", [], Sensitivity.SENSITIVE
                    ),
                    PersistenceField(
                        "layout.state", "layout-state", None, Sensitivity.INTERNAL
                    ),
                    PersistenceField(
                        "table.columns", "column-widths", "auto", Sensitivity.PUBLIC
                    ),
                ),
                {"composer.history": ["hello", "world"]},
            ),
        ),
        redactor=lambda _context, value: RedactionResult.keep(value),
    )
    assert section.fields == {
        "session": {
            "session.id": None,
            "composer.history": ["hello", "world"],
            "layout.state": None,
            "table.columns": "auto",
        }
    }


def test_capture_rejects_unregistered_domain_types_and_unbounded_json() -> None:
    with pytest.raises(CaptureError) as caught:
        capture_declared_fields(
            PersistenceObject(
                "custom", (PersistenceField("value", "acme-value", None),), {}
            )
        )
    assert caught.value.code is CaptureErrorCode.INVALID_DECLARATION

    with pytest.raises(ValueError):
        PersistenceField("value", "integer", 2**64)

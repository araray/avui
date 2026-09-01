"""Two-phase restore planning and stale-ID/default policy (SER-007/008)."""

from __future__ import annotations

from typing import cast

import pytest

from avui.core import PersistenceField, Sensitivity
from avui.persistence import (
    RestoreDiagnosticCode,
    RestoreError,
    RestoreErrorCode,
    RestoreField,
    RestoreObject,
    RestorePhase,
    SnapshotSection,
    plan_restore,
)


def _table() -> RestoreObject:
    return RestoreObject(
        "table",
        (
            RestoreField(
                PersistenceField("width", "integer", 80), RestorePhase.BUILDER
            ),
            RestoreField(
                PersistenceField("mode", "string", "normal", Sensitivity.INTERNAL),
                RestorePhase.BUILDER,
            ),
            RestoreField(
                PersistenceField("scroll", "object", {"row": 0}),
                RestorePhase.MOUNTED,
            ),
            RestoreField(
                PersistenceField("token", "string", "", Sensitivity.SECRET),
                RestorePhase.MOUNTED,
            ),
        ),
    )


def test_restore_partitions_phases_and_falls_back_to_declared_defaults() -> None:
    section = SnapshotSection(
        "avui.widgets/v1",
        1,
        {
            "table": {
                "width": 120,
                "scroll": "invalid",
                "ignored": "runtime-only",
                "token": "must-not-load",
            },
            "old-panel": {"width": 20},
        },
    )
    plan = plan_restore("widgets", section, (_table(),))
    assert plan.builder_values == {"table": {"width": 120, "mode": "normal"}}
    assert plan.mounted_values == {"table": {"scroll": {"row": 0}}}
    assert plan.stale_ids == ("old-panel",)
    assert [item.code for item in plan.diagnostics] == [
        RestoreDiagnosticCode.STALE_ID,
        RestoreDiagnosticCode.UNDECLARED_FIELD,
        RestoreDiagnosticCode.INVALID_FIELD,
        RestoreDiagnosticCode.SECRET_FIELD,
    ]
    assert plan.diagnostics[0].section == "widgets"
    assert plan.diagnostics[0].stable_id == "old-panel"
    assert plan.inspect()["stale_count"] == 1
    assert plan.inspect()["stale_ids"] == ["old-panel"]
    diagnostics = cast(list[dict[str, object]], plan.inspect()["diagnostics"])
    assert diagnostics[0]["code"] == "stale-id"


def test_restore_missing_or_malformed_objects_use_defaults_without_failure() -> None:
    plan = plan_restore(
        "widgets", SnapshotSection("avui.widgets/v1", 1, {}), (_table(),)
    )
    assert plan.builder_values == {"table": {"width": 80, "mode": "normal"}}
    assert plan.mounted_values == {"table": {"scroll": {"row": 0}}}
    assert plan.diagnostics == ()

    plan = plan_restore(
        "widgets",
        SnapshotSection("avui.widgets/v1", 1, {"table": "broken"}),
        (_table(),),
    )
    assert [item.code for item in plan.diagnostics] == [
        RestoreDiagnosticCode.INVALID_OBJECT
    ]


def test_restore_rejects_duplicate_objects_fields_and_invalid_defaults() -> None:
    with pytest.raises(RestoreError) as caught:
        plan_restore(
            "widgets",
            SnapshotSection("avui.widgets/v1", 1, {}),
            (_table(), _table()),
        )
    assert caught.value.code is RestoreErrorCode.INVALID_DECLARATION

    duplicate = RestoreObject(
        "table",
        (
            RestoreField(PersistenceField("width", "integer", 80)),
            RestoreField(PersistenceField("width", "integer", 90)),
        ),
    )
    with pytest.raises(RestoreError) as caught:
        plan_restore(
            "widgets",
            SnapshotSection("avui.widgets/v1", 1, {}),
            (duplicate,),
        )
    assert caught.value.code is RestoreErrorCode.INVALID_DECLARATION

    invalid = RestoreObject(
        "table",
        (RestoreField(PersistenceField("width", "integer", "wide")),),
    )
    with pytest.raises(RestoreError) as caught:
        plan_restore(
            "widgets",
            SnapshotSection("avui.widgets/v1", 1, {}),
            (invalid,),
        )
    assert caught.value.code is RestoreErrorCode.INVALID_DECLARATION

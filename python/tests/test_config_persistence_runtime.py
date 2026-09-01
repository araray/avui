from __future__ import annotations

import pytest

from avui.config import ConstructionPlan
from avui.config.persistence_runtime import (
    RuntimePersistenceError,
    prepare_agent_session_restore,
    prepare_runtime_restore,
    resolve_persistence_declarations,
)
from avui.core import Sensitivity
from avui.persistence import RestorePhase, SnapshotEnvelope, SnapshotSection


def _plan(fields: list[object]) -> ConstructionPlan:
    return ConstructionPlan(
        {
            "widgets": [{"id": "metrics-table"}, {"id": "pane.main"}],
            "persistence": {"fields": fields},
        }
    )


def test_resolves_normative_example_and_dotted_ids_by_longest_prefix() -> None:
    declarations = resolve_persistence_declarations(
        _plan(
            [
                {
                    "key": "metrics-table.columns",
                    "type": "column-widths",
                    "default": "auto",
                    "sensitivity": "public",
                },
                {
                    "key": "pane.main.scroll_anchor",
                    "type": "object",
                    "default": None,
                    "sensitivity": "internal",
                },
                {
                    "key": "layout.state",
                    "type": "layout-state",
                    "default": None,
                    "sensitivity": "internal",
                },
            ]
        )
    )

    assert len(declarations.fields) == 3
    columns = declarations.fields[0]
    assert columns.configured_key == "metrics-table.columns"
    assert columns.stable_id == "metrics-table"
    assert columns.declaration.key == "columns"
    assert columns.declaration.type == "column-widths"
    assert columns.declaration.default == "auto"
    assert columns.declaration.sensitivity is Sensitivity.PUBLIC
    assert columns.phase is RestorePhase.BUILDER
    assert declarations.fields[1].stable_id == "pane.main"
    assert declarations.fields[1].declaration.key == "scroll_anchor"
    assert declarations.fields[1].phase is RestorePhase.MOUNTED
    assert declarations.fields[2].stable_id == "layout"
    assert declarations.fields[2].declaration.key == "state"
    assert [item.stable_id for item in declarations.restore_objects()] == [
        "layout",
        "metrics-table",
        "pane.main",
    ]


def test_empty_or_absent_persistence_is_inert() -> None:
    assert resolve_persistence_declarations(ConstructionPlan({"widgets": []})).empty
    assert resolve_persistence_declarations(
        ConstructionPlan({"widgets": [], "persistence": {"fields": []}})
    ).empty


@pytest.mark.parametrize(
    "fields",
    [
        [
            {
                "key": "missing-separator",
                "type": "string",
                "default": "",
                "sensitivity": "public",
            }
        ],
        [
            {
                "key": "layout.state",
                "type": "layout-state",
                "default": None,
                "sensitivity": "internal",
            },
            {
                "key": "layout.state",
                "type": "layout-state",
                "default": None,
                "sensitivity": "internal",
            },
        ],
        [
            {
                "key": "metrics-table.columns",
                "type": "column-widths",
                "default": 42,
                "sensitivity": "public",
            }
        ],
    ],
)
def test_rejects_malformed_duplicate_and_invalid_defaults(fields: list[object]) -> None:
    with pytest.raises(RuntimePersistenceError):
        resolve_persistence_declarations(_plan(fields))


def test_prepare_restore_defaults_migrates_and_skips_newer_widget_sections() -> None:
    plan = _plan(
        [
            {
                "key": "metrics-table.columns",
                "type": "column-widths",
                "default": "auto",
                "sensitivity": "public",
            },
            {
                "key": "metrics-table.selection_keys",
                "type": "array",
                "default": [],
                "sensitivity": "internal",
            },
        ]
    )
    defaults = prepare_runtime_restore(plan, None)
    assert defaults.plan.builder_values["metrics-table"]["columns"] == "auto"
    assert defaults.plan.mounted_values["metrics-table"]["selection_keys"] == []

    snapshot = SnapshotEnvelope(
        "snapshot-1",
        "com.example.demo",
        1,
        "1.0.0",
        {
            "widgets": SnapshotSection(
                "avui.widgets/v1",
                1,
                {
                    "metrics-table": {
                        "columns": {"name": 17},
                        "selection_keys": ["row-2"],
                    }
                },
            )
        },
    )
    restored = prepare_runtime_restore(plan, snapshot)
    assert restored.migration_diagnostics == ()
    assert restored.plan.builder_values["metrics-table"]["columns"] == {
        "name": 17
    }
    assert restored.plan.mounted_values["metrics-table"]["selection_keys"] == [
        "row-2"
    ]

    newer = SnapshotEnvelope(
        "snapshot-2",
        "com.example.demo",
        2,
        "1.0.0",
        {
            "widgets": SnapshotSection(
                "avui.widgets/v1", 2, snapshot.sections["widgets"].fields
            )
        },
    )
    unsupported = prepare_runtime_restore(plan, newer)
    assert len(unsupported.migration_diagnostics) == 1
    assert unsupported.plan.builder_values["metrics-table"]["columns"] == "auto"


def test_agent_session_v2_migrates_viewport_and_rejects_invalid_current_fields() -> None:
    version_two = SnapshotEnvelope(
        "session-v2",
        "com.example.agent",
        1,
        "1.0.0",
        {
            "agent-session": SnapshotSection(
                "avui.session/v1",
                2,
                {
                    "session": {
                        "id": "sess_old",
                        "created_ms": 1,
                        "last_active_ms": 2,
                    },
                    "layout": {"active_view": "main", "splits": []},
                },
            )
        },
    )
    migrated = prepare_agent_session_restore(version_two)
    assert migrated.migration_diagnostics == ()
    assert migrated.section is not None
    assert migrated.section.version == 3
    assert migrated.section.fields["viewport"] == {
        "anchor_block": None,
        "following": True,
    }

    invalid = SnapshotEnvelope(
        "session-invalid",
        "com.example.agent",
        2,
        "1.0.0",
        {
            "agent-session": SnapshotSection(
                "avui.session/v1", 3, {"secrets": {"token": "forbidden"}}
            )
        },
    )
    rejected = prepare_agent_session_restore(invalid)
    assert rejected.section is None
    assert len(rejected.migration_diagnostics) == 1
    assert rejected.migration_diagnostics[0].code.value == "validation-failed"

    newer = SnapshotEnvelope(
        "session-v4",
        "com.example.agent",
        3,
        "1.0.0",
        {
            "agent-session": SnapshotSection(
                "avui.session/v1", 4, {"viewport": {}}
            )
        },
    )
    unsupported = prepare_agent_session_restore(newer)
    assert unsupported.section is None
    assert unsupported.migration_diagnostics[0].code.value == (
        "unsupported-newer-version"
    )

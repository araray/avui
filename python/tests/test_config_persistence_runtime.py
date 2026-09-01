from __future__ import annotations

import pytest

from avui.config import ConstructionPlan
from avui.config.persistence_runtime import (
    RuntimePersistenceError,
    resolve_persistence_declarations,
)
from avui.core import Sensitivity
from avui.persistence import RestorePhase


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

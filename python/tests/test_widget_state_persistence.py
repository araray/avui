"""AVUI-WID-033 custom-widget persisted-state migration (ADR-0004).

Consumes the shared cross-runtime fixtures at
``tests/persistence/widget_state_v{0,1,2}.json``; the same fixtures are read
byte-stable by the native suite.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from typing import Any

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.config import (
    ConstructionPlanOptions,
    ConstructionResult,
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    build_app_construction_plan,
    declarative_catalog,
    parse_app_source,
    resolve_persistence_declarations,
    prepare_runtime_restore,
)
from avui.config.persistence_runtime import (
    WidgetStateOutcomes,
    WidgetStateRestorePolicy,
)
from avui.core import PersistenceField, Sensitivity, Size, WidgetPersistedField
from avui.persistence import (
    SnapshotEnvelope,
    SnapshotSection,
    capture_widget_state_section,
    decode_snapshot,
    encode_snapshot,
    plan_restore,
    plan_widget_state_restore,
)
from avui.persistence.widget_state import (
    DEFAULT_MAX_WIDGET_STATE_BYTES,
    MAX_WIDGET_STATE_ENTRIES,
    WidgetStateCaptureObject,
    WidgetStateDiagnosticCode,
)
from avui.widget import (
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetRegistration,
    WidgetRegistry,
)

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests" / "persistence"

SPARK_CONFIG_SCHEMA = {
    "$id": "avui.widget/sparkline.config/v1",
    "type": "object",
    "required": ["type", "id"],
    "additionalProperties": False,
    "properties": {
        "type": {"const": "acme-sparkline"},
        "id": {"type": "string"},
    },
}

_SPARKLINE_FACTORIES = [0]

_LAST_VALUE = {
    "key": "last_value",
    "type": "float",
    "default": 0.0,
    "sensitivity": "public",
    "phase": "mounted",
}
_SHOW_LAST = {
    "key": "show_last",
    "type": "boolean",
    "default": True,
    "sensitivity": "public",
    "phase": "builder",
}


def _drop_window(state: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in state.items() if key != "window"}


def _add_show_last(state: dict[str, Any]) -> dict[str, Any]:
    migrated = dict(state)
    migrated.setdefault("show_last", True)
    return migrated


def _broken(_state: dict[str, Any]) -> dict[str, Any]:
    raise RuntimeError("boom: secret detail")


def _wrong(_state: dict[str, Any]) -> Any:
    return "not-a-mapping"


class Sparkline(Widget):
    """The §6.5.2 worked-example widget, reduced to persisted state."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config)
        self._last_value = Property(
            self.properties,
            "last_value",
            PropertyDeclaration(float, 0.0),
        )
        self._show_last = Property(
            self.properties,
            "show_last",
            PropertyDeclaration(bool, True),
        )
        self.declare_persistence_field(
            PersistenceField("last_value", "float", 0.0, Sensitivity.PUBLIC)
        )
        self.declare_persistence_field(
            PersistenceField("show_last", "boolean", True, Sensitivity.PUBLIC)
        )

    @property
    def last_value_property(self) -> Property[float]:
        return self._last_value

    @property
    def show_last_property(self) -> Property[bool]:
        return self._show_last


def _make_sparkline(config: WidgetConfig) -> Sparkline:
    _SPARKLINE_FACTORIES[0] += 1
    return Sparkline(config)


def _sparkline_registration(state_version: int = 2) -> WidgetRegistration:
    return WidgetRegistration(
        name="acme-sparkline",
        config_schema="avui.widget/sparkline.config/v1",
        config_schema_document=SPARK_CONFIG_SCHEMA,
        origin="app",
        state_version=state_version,
        minimum_state_version=0,
        persisted_fields=[_LAST_VALUE, _SHOW_LAST]
        if state_version >= 2
        else [_LAST_VALUE],
        state_migrations={0: _drop_window, 1: _add_show_last}
        if state_version >= 2
        else {0: _drop_window},
        configured_factory=_make_sparkline,
    )


def _sparkline_registry(state_version: int = 2) -> WidgetRegistry:
    registry = WidgetRegistry()
    result = registry.add(_sparkline_registration(state_version))
    assert result.ok, result.diagnostic
    return registry


def _full_registry(state_version: int = 2) -> WidgetRegistry:
    from avui.config import core_widget_registry

    registry = core_widget_registry()
    result = registry.add(_sparkline_registration(state_version))
    assert result.ok, result.diagnostic
    return registry


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def construct(
    source: str, options: ConstructionPlanOptions | None = None
) -> ConstructionResult:
    parsed = parse_app_source(source, "widget-state-test.yaml")
    assert parsed.document is not None
    return build_app_construction_plan(parsed.document, options)


def _plan():
    result = construct(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views: {main: {children: [{type: acme-sparkline, id: metrics-spark}]}}
""",
        ConstructionPlanOptions(catalog=declarative_catalog(_sparkline_registry())),
    )
    assert result.ok and result.plan is not None
    return result.plan


_APP = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core, version: 1.0.0}
views: {main: {children: [{type: acme-sparkline, id: metrics-spark}]}}
"""


def _host(
    tmp_path: Path,
    state_version: int,
    state_path: Path | None = None,
    *,
    enabled: bool = True,
):
    result = construct(
        _APP,
        ConstructionPlanOptions(
            catalog=declarative_catalog(_full_registry(state_version))
        ),
    )
    assert result.ok and result.plan is not None
    return DeclarativeRuntimeHost(
        result.plan,
        result.source.document,
        tmp_path / "app.yaml",
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            widget_registry=_full_registry(state_version),
            persistence_widget_state=enabled,
            state_path=state_path,
            persistence_instance_id="widget-state-test",
        ),
        HeadlessBackend(HeadlessConfig(Size(40, 8))),
    )


def _state_envelope(document: dict[str, Any]) -> SnapshotEnvelope:
    return SnapshotEnvelope(
        "snap-fixture",
        "com.example.demo",
        1,
        "1.0.0",
        {
            "widget-state": SnapshotSection(
                document["schema"], document["version"], document["fields"]
            )
        },
    )


# --- registration metadata validation (§6.5.1 item 7, ADR-0004 §4) ----------


def _accepted(registration: WidgetRegistration) -> bool:
    return WidgetRegistry().add(registration).ok


def test_registration_rejects_incomplete_migration_chain() -> None:
    base = _sparkline_registration()
    hole = replace(base, state_migrations={1: _add_show_last})
    assert not _accepted(hole)
    outside = replace(base, state_migrations={0: _drop_window})
    assert not _accepted(outside)
    # A complete adjacent chain 0→1→2 is accepted.
    assert _accepted(base)


def test_registration_rejects_state_version_zero_with_state_metadata() -> None:
    assert not _accepted(replace(_sparkline_registration(), state_version=0))


def test_registration_without_state_metadata_keeps_historical_meaning() -> None:
    # Persisted-state metadata is opt-in (ADR-0004 §3): a registration with
    # neither declared fields nor migrations is not held to the widget-state
    # chain contract, matching the native registry.
    inert = replace(
        _sparkline_registration(),
        state_version=1,
        persisted_fields=[],
        state_migrations={},
    )
    assert _accepted(inert)
    assert _accepted(replace(inert, minimum_state_version=5))
    assert _accepted(replace(inert, state_version=0, minimum_state_version=0))


def test_registration_rejects_duplicate_persisted_field_keys() -> None:
    base = _sparkline_registration()
    assert not _accepted(
        replace(base, persisted_fields=[*base.persisted_fields, _LAST_VALUE])
    )


def test_registration_normalizes_declared_field_entries() -> None:
    fields = _sparkline_registration().persisted_fields
    assert [item.key for item in fields] == ["last_value", "show_last"]
    assert [item.phase for item in fields] == ["mounted", "builder"]


def test_registration_rejects_invalid_field_default_domain() -> None:
    assert not _accepted(
        replace(
            _sparkline_registration(),
            persisted_fields=[{**_LAST_VALUE, "default": "not-a-number"}],
        )
    )


def test_registration_exposes_type_name_lookup() -> None:
    registry = _sparkline_registry()
    assert registry.lookup_by_type_name("Acme-sparkline") is not None
    assert registry.lookup_by_type_name("Missing") is None


# --- capture (ADR-0004 §2/§3, table cases #7/#10) ---------------------------


def _capture_object(
    stable_id: str = "metrics-spark",
    values: dict[str, Any] | None = None,
    state_version: int = 2,
) -> WidgetStateCaptureObject:
    return WidgetStateCaptureObject(
        stable_id,
        "acme-sparkline",
        state_version,
        _sparkline_registration().persisted_fields,
        values or {},
    )


def test_capture_writes_closed_entry_shape_in_stable_id_order() -> None:
    result = capture_widget_state_section(
        [
            _capture_object("b-widget", {"last_value": 2.0, "show_last": False}),
            _capture_object("a-widget", {"last_value": 1.0, "show_last": True}),
        ]
    )
    assert result.section is not None
    assert result.section.schema == "avui.widget-state/v1"
    assert result.section.version == 1
    assert list(result.section.fields) == ["a-widget", "b-widget"]
    entry = result.section.fields["a-widget"]
    assert entry == {
        "type": "acme-sparkline",
        "state_version": 2,
        "state": {"last_value": 1.0, "show_last": True},
    }
    assert result.diagnostics == ()


def test_capture_fills_declared_defaults_and_omits_empty_entries() -> None:
    # Absent live values receive their declared defaults (case #9 symmetry).
    result = capture_widget_state_section([_capture_object(values={})])
    assert result.section is not None
    assert result.section.fields["metrics-spark"]["state"] == {
        "last_value": 0.0,
        "show_last": True,
    }
    # A widget whose registration declares no persisted fields produces no
    # entry at all (ADR-0004 §3).
    empty = WidgetStateCaptureObject("bare", "acme-sparkline", 2, (), {})
    result = capture_widget_state_section([empty])
    assert result.section is None


def test_capture_refuses_secret_fields_and_reports_once() -> None:
    registration = replace(
        _sparkline_registration(),
        persisted_fields=(
            *_sparkline_registration().persisted_fields,
            WidgetPersistedField("token", "string", "", Sensitivity.SECRET),
        ),
    )
    widget = WidgetStateCaptureObject(
        "metrics-spark",
        registration.name,
        registration.state_version,
        registration.persisted_fields,
        {"last_value": 1.0, "show_last": True},
    )
    result = capture_widget_state_section([widget])
    assert result.section is not None
    # The secret field never appears in the payload in any form.
    assert "token" not in result.section.fields["metrics-spark"]["state"]
    codes = [item.code for item in result.diagnostics]
    assert codes.count(WidgetStateDiagnosticCode.SECRET_REFUSED) == 1


def test_capture_excludes_oversize_state_with_a_diagnostic() -> None:
    blob = WidgetPersistedField("blob", "object", {}, Sensitivity.PUBLIC)
    widget = WidgetStateCaptureObject(
        "metrics-spark",
        "acme-sparkline",
        2,
        (blob,),
        {"blob": {"data": "x" * 2000}},
    )
    result = capture_widget_state_section([widget], max_state_bytes=1024)
    assert result.section is None
    codes = [item.code for item in result.diagnostics]
    assert codes == [WidgetStateDiagnosticCode.OVERSIZE]


def test_capture_redacts_sensitive_fields_through_the_redactor() -> None:
    from avui.persistence import RedactionResult

    secret_value = WidgetPersistedField(
        "draft", "string", "", Sensitivity.SENSITIVE
    )
    widget = WidgetStateCaptureObject(
        "metrics-spark",
        "acme-sparkline",
        2,
        (secret_value,),
        {"draft": "user text"},
    )

    def redactor(_context: object, value: object) -> RedactionResult:
        return RedactionResult.exclude()

    result = capture_widget_state_section([widget], redactor=redactor)
    assert result.section is None


def test_capture_section_is_bounded() -> None:
    objects = [
        _capture_object(f"widget-{index:04d}", {"last_value": 1.0})
        for index in range(MAX_WIDGET_STATE_ENTRIES + 1)
    ]
    result = capture_widget_state_section(objects)
    assert result.section is not None
    assert len(result.section.fields) == MAX_WIDGET_STATE_ENTRIES
    codes = [item.code for item in result.diagnostics]
    assert WidgetStateDiagnosticCode.ENTRY_OVERFLOW in codes


def test_capture_byte_ceiling_minimum_is_enforced() -> None:
    try:
        capture_widget_state_section([], max_state_bytes=1023)
    except ValueError:
        pass
    else:
        raise AssertionError("expected the byte ceiling minimum to be enforced")


# --- restore planning (ADR-0004 §4–§6, exact failure table) -----------------


def _restore(fixture: str, state_version: int = 2):
    document = _fixture(fixture)
    section = SnapshotSection(
        document["schema"], document["version"], document["fields"]
    )
    return plan_widget_state_restore(
        section,
        _sparkline_registry(state_version),
        {"metrics-spark": "acme-sparkline"},
    )


def test_restore_matrix_migrates_v0_through_v2() -> None:
    for fixture in ("widget_state_v0.json", "widget_state_v1.json", "widget_state_v2.json"):
        filtered, restore = _restore(fixture)
        assert restore.outcomes == WidgetStateOutcomes(1, 0, 0)
        assert restore.objects[0].stable_id == "metrics-spark"
        # The filtered fields are the migrated per-field state map consumed
        # by the two-phase restore planner.
        assert filtered["metrics-spark"] == {"last_value": 1.5, "show_last": True}


def test_restore_rejects_higher_version_with_reset_to_defaults() -> None:
    document = _fixture("widget_state_v2.json")
    document["fields"]["metrics-spark"]["state_version"] = 3
    section = SnapshotSection(
        document["schema"], document["version"], document["fields"]
    )
    filtered, restore = plan_widget_state_restore(
        section, _sparkline_registry(), {"metrics-spark": "acme-sparkline"}
    )
    assert restore.outcomes == WidgetStateOutcomes(0, 1, 0)
    assert not filtered
    diagnostic = restore.diagnostics[0]
    assert diagnostic.code is WidgetStateDiagnosticCode.UNSUPPORTED_NEWER_VERSION
    assert "3" in diagnostic.message and "0..2" in diagnostic.message
    # The defaulted object still receives its declared defaults through the
    # ordinary restore planner (worst case: defaults plus diagnostics).
    plan = plan_restore(
        "widget-state", SnapshotSection("avui.widget-state/v1", 1, {}), restore.objects
    )
    assert plan.mounted_values["metrics-spark"]["last_value"] == 0.0


def test_restore_missing_migration_step_defaults_only_that_widget() -> None:
    document = _fixture("widget_state_v0.json")
    # A registration at 2 whose minimum is 1 has no step from 0: the entry
    # defaults; a sibling entry still applies.
    registry = WidgetRegistry()
    assert registry.add(
        replace(
            _sparkline_registration(),
            minimum_state_version=1,
            state_migrations={1: _add_show_last},
        )
    ).ok
    current = _fixture("widget_state_v2.json")["fields"]["metrics-spark"]
    document["fields"]["sibling"] = deepcopy(current)
    section = SnapshotSection(
        document["schema"], document["version"], document["fields"]
    )
    filtered, restore = plan_widget_state_restore(
        section,
        registry,
        {"metrics-spark": "acme-sparkline", "sibling": "acme-sparkline"},
    )
    assert restore.outcomes == WidgetStateOutcomes(1, 1, 0)
    assert restore.diagnostics[0].code is WidgetStateDiagnosticCode.MISSING_MIGRATION
    assert "sibling" in filtered


def test_restore_failing_migration_is_contained_with_sanitized_detail() -> None:
    registry = WidgetRegistry()
    assert registry.add(
        replace(
            _sparkline_registration(),
            state_migrations={0: _drop_window, 1: _broken},
        )
    ).ok
    document = _fixture("widget_state_v1.json")
    section = SnapshotSection(
        document["schema"], document["version"], document["fields"]
    )
    filtered, restore = plan_widget_state_restore(
        section, registry, {"metrics-spark": "acme-sparkline"}
    )
    assert restore.outcomes == WidgetStateOutcomes(0, 1, 0)
    diagnostic = restore.diagnostics[0]
    assert diagnostic.code is WidgetStateDiagnosticCode.MIGRATION_FAILED
    assert "boom" not in diagnostic.message
    assert not filtered


def test_restore_non_mapping_migration_result_defaults() -> None:
    registry = WidgetRegistry()
    assert registry.add(
        replace(
            _sparkline_registration(),
            state_migrations={0: _drop_window, 1: _wrong},
        )
    ).ok
    document = _fixture("widget_state_v1.json")
    section = SnapshotSection(
        document["schema"], document["version"], document["fields"]
    )
    filtered, restore = plan_widget_state_restore(
        section, registry, {"metrics-spark": "acme-sparkline"}
    )
    assert restore.outcomes == WidgetStateOutcomes(0, 1, 0)
    assert not filtered


def test_restore_ignores_malformed_and_unknown_entries() -> None:
    fields: dict[str, Any] = {
        "bad-shape": {"type": "acme-sparkline"},
        "bad-version": {
            "type": "acme-sparkline",
            "state_version": "2",
            "state": {},
        },
        "unknown-type": {
            "type": "com.gone.widget",
            "state_version": 1,
            "state": {"last_value": 1.0},
        },
        "type-mismatch": {
            "type": "acme-sparkline",
            "state_version": 2,
            "state": {"last_value": 1.0, "show_last": True},
        },
        "stale": {
            "type": "acme-sparkline",
            "state_version": 2,
            "state": {"last_value": 1.0, "show_last": True},
        },
    }
    section = SnapshotSection("avui.widget-state/v1", 1, fields)
    filtered, restore = plan_widget_state_restore(
        section,
        _sparkline_registry(),
        {
            "bad-shape": "acme-sparkline",
            "bad-version": "acme-sparkline",
            "unknown-type": "acme-sparkline",
            "type-mismatch": "sparkline",
        },
    )
    assert restore.outcomes == WidgetStateOutcomes(0, 0, 4)
    codes = [item.code for item in restore.diagnostics]
    assert codes.count(WidgetStateDiagnosticCode.INVALID_ENTRY) == 2
    assert codes.count(WidgetStateDiagnosticCode.UNKNOWN_TYPE) == 2
    # The absent widget ID stays with the section and is counted as stale by
    # the restore planner (case #2).
    assert "stale" in filtered
    plan = plan_restore(
        "widget-state",
        SnapshotSection("avui.widget-state/v1", 1, filtered),
        restore.objects,
    )
    assert plan.stale_ids == ("stale",)


def test_restore_missing_declared_field_receives_default_silently() -> None:
    document = _fixture("widget_state_v2.json")
    del document["fields"]["metrics-spark"]["state"]["show_last"]
    section = SnapshotSection(
        document["schema"], document["version"], document["fields"]
    )
    filtered, restore = plan_widget_state_restore(
        section, _sparkline_registry(), {"metrics-spark": "acme-sparkline"}
    )
    assert restore.outcomes == WidgetStateOutcomes(1, 0, 0)
    assert restore.diagnostics == ()
    plan = plan_restore(
        "widget-state",
        SnapshotSection("avui.widget-state/v1", 1, filtered),
        restore.objects,
    )
    # `show_last` is declared builder-phase: the default seeds construction.
    assert plan.builder_values["metrics-spark"]["show_last"] is True
    assert plan.mounted_values["metrics-spark"]["last_value"] == 1.5


# --- end-to-end host round trip through the public persistence surface ------


def test_host_restores_migrated_custom_widget_state(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    state_path.write_bytes(encode_snapshot(_state_envelope(_fixture("widget_state_v0.json"))))
    host = _host(tmp_path, 2, state_path)
    widget = host.forest.find("metrics-spark")
    assert isinstance(widget, Sparkline)
    host.start()
    # The stored v0 entry migrated in memory: `window` dropped, `show_last`
    # added by the 1→2 step, `last_value` applied to the mounted property.
    assert widget.capture_persistence_field("last_value") == 1.5
    assert widget.show_last_property.get() is True
    inspection = host.persistence_inspection()
    widget_state = inspection["widget_state"]
    assert widget_state["mode"] == "capture"
    assert widget_state["outcomes"] == {"applied": 1, "defaulted": 0, "ignored": 0}
    host.close()


def test_host_reset_to_defaults_on_higher_stored_version(tmp_path: Path) -> None:
    document = _fixture("widget_state_v2.json")
    document["fields"]["metrics-spark"]["state_version"] = 3
    state_path = tmp_path / "state.json"
    state_path.write_bytes(encode_snapshot(_state_envelope(document)))
    host = _host(tmp_path, 2, state_path)
    widget = host.forest.find("metrics-spark")
    assert isinstance(widget, Sparkline)
    host.start()
    assert widget.capture_persistence_field("last_value") == 0.0
    assert widget.show_last_property.get() is True
    inspection = host.persistence_inspection()
    assert inspection["widget_state"]["outcomes"] == {
        "applied": 0,
        "defaulted": 1,
        "ignored": 0,
    }
    messages = [
        item["message"]
        for item in inspection["migration_diagnostics"]
    ]
    assert not any("widget-state" in message for message in messages)
    host.close()


def test_host_capture_writes_widget_state_section_at_current_version(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "state.json"
    host = _host(tmp_path, 2, state_path)
    widget = host.forest.find("metrics-spark")
    assert isinstance(widget, Sparkline)
    host.start()
    assert widget.last_value_property.set(1.5)
    host.application.drain(4096)
    host.close()
    saved = decode_snapshot(state_path.read_bytes(), expected_app="com.example.demo")
    assert "widget-state" in saved.sections
    section = saved.sections["widget-state"]
    assert section.schema == "avui.widget-state/v1"
    assert list(section.fields) == ["metrics-spark"]
    assert section.fields["metrics-spark"] == {
        "type": "acme-sparkline",
        "state_version": 2,
        "state": {"last_value": 1.5, "show_last": True},
    }
    # Byte-identical with the shared v2 fixture (canonical JSON, ADR-0004 §9a).
    fixture_section = json.loads(
        (FIXTURES / "widget_state_v2.json").read_text(encoding="utf-8")
    )
    assert section.to_json() == fixture_section


def test_host_capture_mode_off_writes_no_section(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    source = (
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: core,"
        " version: 1.0.0}\n"
        "models:\n"
        "  rows:\n"
        "    type: table\n"
        "    key: id\n"
        "    values: [{id: a}]\n"
        "    columns: [{key: id, name: ID, type: string}]\n"
        "persistence:\n"
        "  fields:\n"
        "    - {key: rows-table.columns, type: column-widths, default: auto,"
        " sensitivity: public}\n"
        "views:\n"
        "  main:\n"
        "    children:\n"
        "      - type: stack\n"
        "        id: panel\n"
        "        children:\n"
        "          - {type: acme-sparkline, id: metrics-spark}\n"
        "          - {type: table, id: rows-table, model: model:rows, row_key: id}\n"
    )
    result = construct(
        source,
        ConstructionPlanOptions(catalog=declarative_catalog(_full_registry(2))),
    )
    assert result.ok and result.plan is not None
    host = DeclarativeRuntimeHost(
        result.plan,
        result.source.document,
        tmp_path / "app.yaml",
        RuntimeHostConfig(
            activate_providers=False,
            force_ascii=True,
            widget_registry=_full_registry(2),
            persistence_widget_state=False,
            state_path=state_path,
            persistence_instance_id="widget-state-test",
        ),
        HeadlessBackend(HeadlessConfig(Size(40, 8))),
    )
    host.start()
    host.close()
    saved = decode_snapshot(state_path.read_bytes(), expected_app="com.example.demo")
    assert "widgets" in saved.sections
    assert "widget-state" not in saved.sections


def test_no_factory_execution_during_validation_and_restore_planning() -> None:
    """ADR-0004 §8: a full capture/migrate/restore-planning pass never
    invokes a widget factory."""

    _SPARKLINE_FACTORIES[0] = 0
    plan = _plan()
    assert resolve_persistence_declarations(plan).empty
    envelope = _state_envelope(_fixture("widget_state_v0.json"))
    state = prepare_runtime_restore(
        plan,
        envelope,
        registry=_sparkline_registry(),
        widget_state=WidgetStateRestorePolicy(True),
    )
    assert state.widget_state_outcomes is not None
    assert state.widget_state_outcomes.applied == 1
    assert _SPARKLINE_FACTORIES[0] == 0
    # Capture-side planning is also metadata-only.
    capture_widget_state_section(
        [
            WidgetStateCaptureObject(
                "metrics-spark",
                "acme-sparkline",
                2,
                _sparkline_registration().persisted_fields,
                {"last_value": 1.5, "show_last": True},
            )
        ]
    )
    assert _SPARKLINE_FACTORIES[0] == 0


def test_default_policy_matches_the_specified_ceiling() -> None:
    policy = WidgetStateRestorePolicy()
    assert policy.enabled is False
    assert policy.max_state_bytes == DEFAULT_MAX_WIDGET_STATE_BYTES

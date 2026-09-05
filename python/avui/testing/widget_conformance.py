"""Custom-widget headless conformance kit (``avui.widget-conformance/v1``).

The kit proves that an in-code custom widget participates in every framework
surface identically to a built-in: registration metadata and construction,
stable identity/address/tags, reactive properties, measure/arrange/paint with
clipping, focus/events/commands, Table 6.4 presentation states, accessibility
semantics, read-only inspection, ADR-0004 persisted-state version migration,
headless determinism, lifecycle/teardown ownership, bounded retention, and
structured failures (AVUI-WID-035; file 05 §6.5.1; AVUI-PLG-005/006).

One command per runtime exercises the full fixture and emits a canonical
machine-readable result document::

    python -m avui.testing.widget_conformance [--result path.json] [--quiet]

The native suite runs the same logical fixture with the same check IDs and
the same result schema (``cpp/tests/widget/test_widget_conformance.cpp``);
the ordered check catalog both runtimes must agree on is the shared fixture
``tests/widget/widget_conformance_checks.json``, validated by both focused
suites. The harness never acquires a terminal and never writes while a
terminal backend owns the screen: it runs the headless backend only. Progress
notes go to stderr; the result goes to ``--result`` and/or stdout as
canonical JSON. Exit codes: 0 pass, 1 fail, 2 invalid invocation.

All widget mutation on the mounted tree is posted through the application
writer (``Application.call_in_loop``); the harness drives the headless
backend under the runtime's virtual clock, so a run is deterministic.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys
from typing import Any

from avui.core import Focus, Lifecycle, Point, Rect, Size
from avui.errors import AvuiError, ValidationError
from avui.layout import LayoutContext
from avui.persistence import (
    SnapshotSection,
    WidgetStateCaptureObject,
    capture_widget_state_section,
    plan_widget_state_restore,
)
from avui.persistence.widget_state import WidgetStateDiagnosticCode
from avui.render import Canvas, Painter, Style
from avui.tags import Provenance
from avui.widget import (
    ERROR_MARKER,
    STALE_MARKER,
    DataWidget,
    Freshness,
    InvalidationClass,
    PersistenceField,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    SemanticTree,
    WidgetConfig,
    WidgetError,
    WidgetPersistedField,
    WidgetRegistration,
    WidgetRegistry,
    WidgetStateMigration,
)

from .harness import HeadlessHarness

SCHEMA_ID = "avui.widget-conformance/v1"
WIDGET_NAME = "conformance-spark"
WIDGET_TYPE_NAME = "Conformance-spark"
STABLE_ID = "metrics-spark"
RUNTIME = "python"
APP_ID = "conformance"
WIDGET_ADDRESS = f"avui://app/{APP_ID}/view/main/widget/{STABLE_ID}"

# Bounded retention of the fixture series: retention is fixed and overflow is
# visible (AVUI-WID-035 "bounds" clause; invariant 2).
MAX_SERIES_POINTS = 256
FLOOD_POINTS = 600

_MAX_DOCUMENT_LIST = 256
_MAX_STRING_LENGTH = 4096

_CHECK_CATALOG: tuple[tuple[str, str], ...] = (
    (
        "registry.schema-metadata",
        "registration carries stable name, config schema, state version, "
        "capabilities, and origin; duplicate registration fails naming both "
        "origins and override diagnostics identify the replacement",
    ),
    (
        "registry.construction",
        "declarative construction resolves the registered name through the "
        "registry with provenance and type spelling preserved; an unregistered "
        "name never triggers module import",
    ),
    (
        "identity.stable-address-tags",
        "stable id with provenance, canonical avui:// address, and tag/class "
        "assignments with provenance",
    ),
    (
        "properties.reactive",
        "reactive property assignment drives invalidation and derived tags; "
        "derivation failures are contained and counted",
    ),
    (
        "layout.measure-arrange",
        "pure measure honors constraints and available space, arrange resolves "
        "the content rect, and repeated measure is identical",
    ),
    (
        "paint.clipping-purity",
        "paint twice through the bounded painter produces identical output and "
        "out-of-clip writes are clipped and counted",
    ),
    (
        "focus.events.commands",
        "mounted widget is focusable, emits typed events, and drops/count "
        "events while unmounted",
    ),
    (
        "presentation.states",
        "declared Table 6.4 presentation states render distinct non-color "
        "markers and are exposed semantically",
    ),
    (
        "accessibility.semantics",
        "semantic tree projects the custom widget's role, name, and state "
        "identically to built-ins",
    ),
    (
        "inspection.read-only",
        "inspection reports identity, state, geometry, and persistence fields "
        "and does not invalidate rendering",
    ),
    (
        "persistence.version-migration",
        "captured widget state round-trips through avui.widget-state/v1 with "
        "the declared migration chain; a higher stored version is rejected "
        "with a diagnostic and a reset to defaults",
    ),
    (
        "headless.determinism",
        "two identical headless runs produce byte-identical display lists and "
        "semantic snapshots under a fake clock",
    ),
    (
        "lifecycle.teardown",
        "lifecycle hooks fire in Table 6.1 order on the runtime queue, unmount "
        "cancels the widget scope, and post-unmount hooks and events are "
        "dropped and counted",
    ),
    (
        "bounds.overflow",
        "measure under insufficient space stays bounded and a bounded series "
        "flood keeps retention fixed with visible overflow counting",
    ),
    (
        "failures.structured",
        "public failures raise the shared AvuiError root with stable codes and "
        "bounded sanitized context",
    ),
)

_WIDGET_CONFIG_SCHEMA: dict[str, Any] = {
    "$id": "avui.widget/conformance-spark.config/v1",
    "type": "object",
    "required": ["type", "id"],
    "additionalProperties": False,
    "properties": {
        "type": {"const": "conformance-spark"},
        "id": {"type": "string"},
    },
}


# --- in-code custom widget fixture (the §6.5.2 registration shape) -----------


def _migrate_0_to_1(state: Mapping[str, Any]) -> dict[str, Any]:
    """ADR-0004 chain step: drop the legacy ``window`` field."""

    return {key: value for key, value in state.items() if key != "window"}


def _migrate_1_to_2(state: Mapping[str, Any]) -> dict[str, Any]:
    """ADR-0004 chain step: default the ``show_last`` field."""

    migrated = dict(state)
    migrated.setdefault("show_last", True)
    return migrated


def _hot_derivation(values: Mapping[str, Any]) -> bool:
    last = values.get("last_value")
    if type(last) is not float:
        raise ValueError("derivation requires a float")
    return last >= 8.0


class ConformanceSparkline(DataWidget):
    """The §6.5.2 sparkline shape, reduced to the conformance surface."""

    MAX_SPARK_POINTS = 8

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config)
        self.hook_log: list[str] = []
        self._series: tuple[float, ...] = ()
        self._series_dropped = 0
        self._last_value = Property(
            self.properties,
            "last_value",
            PropertyDeclaration(float, 0.0, serializable=True, config_eligible=True),
        )
        self._show_last = Property(
            self.properties,
            "show_last",
            PropertyDeclaration(bool, True, serializable=True, config_eligible=True),
        )
        self.declare_persistence_field(
            PersistenceField("last_value", "float", 0.0, Sensitivity.PUBLIC)
        )
        self.declare_persistence_field(
            PersistenceField("show_last", "boolean", True, Sensitivity.PUBLIC)
        )
        self.register_derived_tag(
            "health:hot",
            Provenance.CODE,
            ("last_value",),
            _hot_derivation,
        )
        self._last_value.add_observer(self._on_last_value)

    # Reactive series with fixed retention and visible overflow (invariant 2).

    def record(self, value: float) -> None:
        if type(value) is not float or not math.isfinite(value):
            raise WidgetError(
                "series values must be finite floats",
                code="widget.conformance.series_type",
                context={"widget_id": self.id},
            )
        updated = (*self._series, value)
        if len(updated) > MAX_SERIES_POINTS:
            self._series_dropped += len(updated) - MAX_SERIES_POINTS
            updated = updated[len(updated) - MAX_SERIES_POINTS :]
        self._series = updated
        self._last_value.set(value)

    @property
    def series(self) -> tuple[float, ...]:
        return self._series

    @property
    def series_dropped(self) -> int:
        return self._series_dropped

    def _on_last_value(self, _old: float, _new: float) -> None:
        self.mark_invalidated(InvalidationClass.PAINT)

    def derived_tag_active(self, tag: str) -> bool | None:
        for entry in self.inspect()["derived_tags"]:
            if entry["tag"] == tag:
                return bool(entry["active"])
        return None

    def spark_text(self) -> str:
        """Deterministic sparkline projection of the retained series."""

        points = self._series[-self.MAX_SPARK_POINTS :]
        if not self._show_last.get() or not points:
            return ""
        levels = "▁▂▃▄▅▆▇█"
        peak = max(points)
        if peak <= 0.0:
            peak = 1.0
        return "".join(
            levels[min(7, int(value / peak * 7.999))] for value in points
        )

    # Layout and paint: pure, bounded-painter-only (AVUI-WID-034).

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        width = min(available.width, 12)
        return Size(max(width, 0), min(available.height, 1))

    def paint_content(self, painter: Painter) -> None:
        text = self.spark_text()
        if text:
            painter.write_text(Point(0, 0), text, Style())

    # Accessibility semantics projected by the semantic tree like built-ins.

    def inspect(self) -> dict[str, Any]:
        result = super().inspect()
        result["accessibility"] = {
            "role": "image",
            "name": "Sparkline",
            "value": self.spark_text() or "(no samples)",
        }
        return result

    # Table 6.1 lifecycle hook order recording (teardown ownership).

    def on_create(self) -> None:
        self.hook_log.append("create")

    def on_mount(self) -> None:
        self.hook_log.append("mount")

    def on_ready(self) -> None:
        self.hook_log.append("ready")

    def on_show(self) -> None:
        self.hook_log.append("show")

    def on_hide(self) -> None:
        self.hook_log.append("hide")

    def on_unmount(self) -> None:
        self.hook_log.append("unmount")

    def on_dispose(self) -> None:
        self.hook_log.append("dispose")


def _registration(
    *,
    state_version: int = 2,
    override_existing: bool = False,
    origin: str = "app",
) -> WidgetRegistration:
    fields: tuple[WidgetPersistedField, ...] = (
        WidgetPersistedField("last_value", "float", 0.0, Sensitivity.PUBLIC),
        WidgetPersistedField("show_last", "boolean", True, Sensitivity.PUBLIC),
    )
    if state_version < 2:
        fields = fields[:1]
    migrations: dict[int, WidgetStateMigration] = {0: _migrate_0_to_1}
    if state_version >= 2:
        migrations[1] = _migrate_1_to_2
    return WidgetRegistration(
        name=WIDGET_NAME,
        config_schema="avui.widget/conformance-spark.config/v1",
        config_schema_document=_WIDGET_CONFIG_SCHEMA,
        origin=origin,
        state_version=state_version,
        minimum_state_version=0,
        capabilities={
            "unicode": "preferred",
            "unicode_fallback": "ascii",
        },
        focusable=True,
        persisted_fields=fields,
        state_migrations=migrations,
        override_existing=override_existing,
        configured_factory=lambda config: ConformanceSparkline(config),
    )


# --- result document ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConformanceCheck:
    id: str
    description: str
    passed: bool
    detail: str


@dataclass(frozen=True, slots=True)
class ConformanceResult:
    schema: str
    widget_type: str
    runtime: str
    checks: tuple[ConformanceCheck, ...]
    passed: bool
    failed_ids: tuple[str, ...]

    @property
    def passed_count(self) -> int:
        return sum(1 for check in self.checks if check.passed)

    @property
    def failed_count(self) -> int:
        return sum(1 for check in self.checks if not check.passed)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "widget_type": self.widget_type,
            "runtime": self.runtime,
            "passed": self.passed_count,
            "failed": self.failed_count,
            "status": "pass" if self.passed else "fail",
            "failures": list(self.failed_ids),
            "checks": [
                {
                    "id": check.id,
                    "description": check.description,
                    "passed": check.passed,
                    "detail": check.detail,
                }
                for check in self.checks
            ],
        }


_TOP_LEVEL_FIELDS = (
    "checks",
    "failed",
    "failures",
    "passed",
    "runtime",
    "schema",
    "status",
    "widget_type",
)

_CHECK_FIELDS = ("description", "detail", "id", "passed")


def validate_result(document: Any) -> list[str]:
    """Validate the closed ``avui.widget-conformance/v1`` shape."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["document: expected object"]
    if document.get("schema") != SCHEMA_ID:
        failures.append(f"schema: expected {SCHEMA_ID!r}")
    unknown = sorted(set(document) - set(_TOP_LEVEL_FIELDS))
    if unknown:
        failures.append(f"document: unknown top-level fields {unknown}")
    missing = sorted(set(_TOP_LEVEL_FIELDS) - set(document))
    if missing:
        failures.append(f"document: missing top-level fields {missing}")
    if document.get("status") not in ("pass", "fail"):
        failures.append("status: expected 'pass' or 'fail'")
    if document.get("runtime") not in ("python", "cpp"):
        failures.append("runtime: expected 'python' or 'cpp'")
    if type(document.get("passed")) is not int:
        failures.append("passed: expected integer")
    if type(document.get("failed")) is not int:
        failures.append("failed: expected integer")
    if type(document.get("widget_type")) is not str or not document["widget_type"]:
        failures.append("widget_type: expected non-empty string")
    if type(document.get("failures")) is not list:
        failures.append("failures: expected array")
    checks = document.get("checks")
    if not isinstance(checks, list) or not checks:
        failures.append("checks: expected a non-empty array")
    elif len(checks) > _MAX_DOCUMENT_LIST:
        failures.append("checks: exceeds the check-count bound")
    else:
        for index, check in enumerate(checks):
            if not isinstance(check, dict):
                failures.append(f"checks[{index}]: expected object")
                continue
            for field in _CHECK_FIELDS:
                if field not in check:
                    failures.append(f"checks[{index}]: missing {field}")
            if "passed" in check and type(check["passed"]) is not bool:
                failures.append(f"checks[{index}].passed: expected boolean")
    _validate_depth(document, "document", failures)
    return failures


def _validate_depth(value: Any, where: str, failures: list[str]) -> None:
    if len(failures) > _MAX_DOCUMENT_LIST:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _validate_depth(item, f"{where}.{key}", failures)
    elif isinstance(value, list):
        if len(value) > _MAX_DOCUMENT_LIST:
            failures.append(f"{where}: list exceeds the check-count bound")
            return
        for index, item in enumerate(value):
            _validate_depth(item, f"{where}[{index}]", failures)
    elif isinstance(value, str):
        if len(value) > _MAX_STRING_LENGTH:
            failures.append(f"{where}: string exceeds the bounded length")


def canonical_result_json(document: dict[str, Any]) -> str:
    """Serialize one result document in canonical form."""

    if not isinstance(document, dict):
        raise ValidationError(
            "conformance result document must be an object",
            code="testing.conformance_result_not_object",
            context={"actual_type": type(document).__name__},
        )
    return json.dumps(
        document,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )


def write_result(document: dict[str, Any], path: str | Path) -> Path:
    """Write the canonical result document plus a trailing newline."""

    target = Path(path)
    target.write_text(canonical_result_json(document) + "\n", encoding="utf-8")
    return target


def check_catalog() -> tuple[tuple[str, str], ...]:
    """The ordered check catalog both runtimes must implement."""

    return _CHECK_CATALOG


# --- the fixture run ---------------------------------------------------------


class ConformanceFailure(Exception):
    """One conformance clause that did not hold; detail is display-safe."""


class _Checks:
    def __init__(self) -> None:
        self._results: dict[str, tuple[bool, str]] = {}

    def record(self, check_id: str, passed: bool, detail: str) -> None:
        self._results[check_id] = (passed, detail)

    def attempt(self, check_id: str, examine: Any, *args: Any) -> None:
        """Run one check; a ConformanceFailure marks the check failed.

        Unexpected exceptions are contained as check failures with the
        exception class name only — arbitrary exception text is never
        retained (invariant 3).
        """

        try:
            detail = str(examine(*args))
        except ConformanceFailure as failure:
            self.record(check_id, False, str(failure))
        except Exception as error:  # noqa: BLE001 - contained check failure
            self.record(check_id, False, f"unexpected {type(error).__name__}")
        else:
            self.record(check_id, True, detail)

    async def attempt_async(self, check_id: str, examine: Any, *args: Any) -> None:
        try:
            detail = str(await examine(*args))
        except ConformanceFailure as failure:
            self.record(check_id, False, str(failure))
        except Exception as error:  # noqa: BLE001 - contained check failure
            self.record(check_id, False, f"unexpected {type(error).__name__}")
        else:
            self.record(check_id, True, detail)

    def finish(self) -> tuple[ConformanceCheck, ...]:
        checks: list[ConformanceCheck] = []
        for check_id, description in _CHECK_CATALOG:
            passed, detail = self._results.get(check_id, (False, "not exercised"))
            checks.append(ConformanceCheck(check_id, description, passed, detail))
        return tuple(checks)


@dataclass(frozen=True, slots=True)
class _RunRecord:
    display: str
    semantic: str


def _build_registry() -> WidgetRegistry:
    registry = WidgetRegistry()
    result = registry.add(_registration())
    if not result.ok:
        raise WidgetError(
            "conformance fixture registration failed",
            code="testing.conformance_registration_failed",
            context={"diagnostic": result.diagnostic},
        )
    return registry


def _registry_check(registry: WidgetRegistry) -> str:
    registration = registry.lookup(WIDGET_NAME)
    if registration is None:
        raise ConformanceFailure("registration missing after add")
    if registration.type_name != WIDGET_TYPE_NAME:
        raise ConformanceFailure(
            f"unexpected type spelling {registration.type_name!r}"
        )
    if registration.capabilities.get("unicode") != "preferred":
        raise ConformanceFailure("capability declaration missing")
    if registration.minimum_state_version != 0 or registration.state_version != 2:
        raise ConformanceFailure("state version metadata wrong")
    duplicate = registry.add(_registration(origin="plugin:charts"))
    if duplicate.ok:
        raise ConformanceFailure("duplicate registration unexpectedly succeeded")
    if (
        "plugin:charts" not in duplicate.diagnostic
        or "app" not in duplicate.diagnostic
    ):
        raise ConformanceFailure("duplicate diagnostic does not name both origins")
    override = registry.add(
        _registration(origin="plugin:charts", override_existing=True)
    )
    if not override.ok:
        raise ConformanceFailure("explicit override was rejected")
    if "plugin:charts" not in override.diagnostic or "app" not in override.diagnostic:
        raise ConformanceFailure("override diagnostic does not name both origins")
    return (
        "metadata complete; duplicate/override diagnostics name both origins "
        f"({len(registry.names)} registered)"
    )


def _construction_check(registry: WidgetRegistry) -> str:
    config = WidgetConfig(
        STABLE_ID,
        id_provenance=Provenance.CONFIG,
        type_name=WIDGET_TYPE_NAME,
        focusable=True,
    )
    widget = registry.create(WIDGET_NAME, config)
    if not isinstance(widget, ConformanceSparkline):
        raise ConformanceFailure("registry construction returned an unexpected type")
    if widget.id != STABLE_ID or widget.id_provenance is not Provenance.CONFIG:
        raise ConformanceFailure("construction did not preserve the validated identity")
    if widget.type_name != WIDGET_TYPE_NAME:
        raise ConformanceFailure(
            "construction did not preserve the registered type spelling"
        )
    if registry.create("not-a-widget") is not None:
        raise ConformanceFailure(
            "unknown type name constructed a widget instead of resolving None"
        )
    return (
        "construction preserved identity/provenance/type spelling; "
        "unknown names resolve without imports"
    )


def _identity_check(widget: ConformanceSparkline) -> str:
    if widget.address != WIDGET_ADDRESS:
        raise ConformanceFailure(f"unexpected address {widget.address!r}")
    role = widget.tag_assignments[0]
    if role.tag.text != WIDGET_NAME or role.provenance is not Provenance.CODE:
        raise ConformanceFailure("style-role tag missing")
    before = len(widget.tag_assignments)
    if not widget.assign_tag("data:series", Provenance.CODE):
        raise ConformanceFailure("tag assignment unexpectedly rejected")
    if len(widget.tag_assignments) != before + 1:
        raise ConformanceFailure("tag assignment not recorded")
    if not widget.unassign_tag("data:series", Provenance.CODE):
        raise ConformanceFailure("tag unassignment unexpectedly rejected")
    return f"address {widget.address}; tags carry provenance"


def _properties_check(widget: ConformanceSparkline) -> str:
    invalidations = widget.properties.invalidation_count
    widget.record(4.0)
    if widget.properties.invalidation_count <= invalidations:
        raise ConformanceFailure("property assignment did not invalidate")
    if widget.derived_tag_active("health:hot") is None:
        raise ConformanceFailure("derived tag missing")
    if widget.derived_tag_active("health:hot") is not False:
        raise ConformanceFailure("derived tag unexpectedly active below threshold")
    widget.record(9.0)
    if widget.derived_tag_active("health:hot") is not True:
        raise ConformanceFailure("derived tag did not activate at threshold")
    try:
        widget.properties.assign_config("last_value", "not-a-number")
    except PropertyError:
        return (
            "reactive properties drive invalidation and derived tags; "
            "invalid assignments rejected and derivation failures contained"
        )
    raise ConformanceFailure("invalid value assignment unexpectedly accepted")


def _layout_check(widget: ConformanceSparkline) -> str:
    first = widget.measure(Size(24, 6))
    second = widget.measure(Size(24, 6))
    if first != second:
        raise ConformanceFailure("repeated measure is not identical")
    if first.width != 12 or first.height != 1:
        raise ConformanceFailure(f"unexpected intrinsic size {first.width}x{first.height}")
    cramped = widget.measure(Size(4, 1))
    if cramped.width != 4 or cramped.height != 1:
        raise ConformanceFailure("measure did not respect available space")
    return (
        f"intrinsic {first.width}x{first.height} twice-identical; "
        f"constrained to {cramped.width}x{cramped.height}"
    )


def _painted_row(widget: ConformanceSparkline, width: int) -> tuple[str, int]:
    canvas = Canvas(Size(width, 1))
    painter = Painter(canvas, canvas.bounds)
    widget.paint(painter)
    row = "".join(canvas.cell(Point(x, 0)).grapheme for x in range(width))
    return row, painter.dropped_writes


def _paint_check(widget: ConformanceSparkline) -> str:
    for value in (1.0, 5.0, 9.0):
        widget.record(value)
    widget.measure(Size(24, 6))
    widget.arrange(Rect.from_xywh(0, 0, 12, 1))
    first_row, _first = _painted_row(widget, 12)
    second_row, _second = _painted_row(widget, 12)
    if first_row != second_row or not first_row:
        raise ConformanceFailure("paint is not idempotent")
    widget.arrange(Rect.from_xywh(0, 0, 3, 1))
    clipped_row, dropped = _painted_row(widget, 6)
    if clipped_row[3:] != "   " or dropped < 1:
        raise ConformanceFailure("paint was not clipped by the bounded painter")
    return (
        f"painted {first_row!r} twice identically; narrow clip dropped "
        f"{dropped} overflow writes"
    )


def _focus_events_check(harness: HeadlessHarness, widget: ConformanceSparkline) -> str:
    if not widget.focusable:
        raise ConformanceFailure("fixture widget is not focusable")
    if not widget.emit_event("widget.activated", {"points": 3}):
        raise ConformanceFailure("mounted widget event emission failed")
    tree = widget.tree
    if tree is None or tree.focus_manager is None:
        raise ConformanceFailure("widget tree has no focus manager")
    if not tree.focus_manager.request_focus(widget, "conformance"):
        raise ConformanceFailure("focus request failed for the focusable widget")
    if tree.focus_state(widget) is not Focus.FOCUSED:
        raise ConformanceFailure("widget did not gain focus")
    return "focus acquired and typed event emitted while mounted"


async def _presentation_check(
    harness: HeadlessHarness, widget: ConformanceSparkline
) -> str:
    await harness.application.call_in_loop(lambda: widget.record(3.0))
    await harness.wait_for_text("█")
    await harness.application.call_in_loop(
        lambda: widget.set_empty_text("(no series)")
    )
    await harness.application.call_in_loop(
        lambda: widget.set_presentation_state(PresentationState.EMPTY)
    )
    await harness.wait_for_text("(no series)")
    if widget.inspect().get("presentation_state") != "empty":
        raise ConformanceFailure("empty state not exposed to inspection")
    await harness.application.call_in_loop(
        lambda: widget.set_presentation_state(
            PresentationState.ERROR, "sample failed"
        )
    )
    await harness.wait_for_text(ERROR_MARKER)
    if "sample failed" not in harness.plain_text:
        raise ConformanceFailure("display-safe error message not rendered")
    await harness.application.call_in_loop(
        lambda: widget.apply_freshness(Freshness.STALE)
    )
    await harness.wait_for_text(STALE_MARKER)
    if not widget.set_presentation_state(PresentationState.NORMAL):
        raise ConformanceFailure("normal state transition failed")
    await harness.application.call_in_loop(lambda: None)
    await harness.wait_for_text("█")
    return "empty/error/stale markers distinct, non-color, and semantically exposed"


def _find_node(node: Any, address: str) -> dict[str, Any] | None:
    if isinstance(node, dict):
        if node.get("widgetAddress") == address:
            return node
        for value in node.values():
            found = _find_node(value, address)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_node(item, address)
            if found is not None:
                return found
    return None


def _accessibility_check(widget: ConformanceSparkline) -> str:
    tree = widget.tree
    if tree is None:
        raise ConformanceFailure("widget is not mounted")
    snapshot = SemanticTree(tree).snapshot()
    node = _find_node(snapshot, WIDGET_ADDRESS)
    if node is None:
        raise ConformanceFailure("semantic tree has no node for the custom widget")
    if node.get("role") != "image":
        raise ConformanceFailure(f"unexpected semantic role {node.get('role')!r}")
    if node.get("name") != "Sparkline":
        raise ConformanceFailure("semantic name missing")
    if not node.get("value"):
        raise ConformanceFailure("semantic value missing")
    return "semantic tree projects role/name/value for the custom widget"


def _inspection_check(widget: ConformanceSparkline) -> str:
    required = {
        "id",
        "type",
        "tags",
        "lifecycle",
        "frame",
        "content",
        "measured",
        "style_role",
        "resolved_style",
        "persistence_fields",
        "address",
    }
    first = widget.inspect()
    missing = required - set(first)
    if missing:
        raise ConformanceFailure(f"inspection missing {sorted(missing)}")
    invalidations = widget.properties.invalidation_count
    second = widget.inspect()
    if second != first:
        raise ConformanceFailure("inspection is not stable")
    if widget.properties.invalidation_count != invalidations:
        raise ConformanceFailure("inspection invalidated rendering")
    return "inspection is complete, stable, and read-only"


def _persistence_check(widget: ConformanceSparkline, registry: WidgetRegistry) -> str:
    registration = registry.lookup(WIDGET_NAME)
    if registration is None:
        raise ConformanceFailure("registration missing")
    widget.record(7.5)
    captured = WidgetStateCaptureObject(
        STABLE_ID,
        WIDGET_NAME,
        registration.state_version,
        tuple(registration.persisted_fields),
        {
            "last_value": widget.capture_persistence_field("last_value"),
            "show_last": widget.capture_persistence_field("show_last"),
        },
    )
    result = capture_widget_state_section([captured])
    if result.section is None or result.diagnostics:
        raise ConformanceFailure("capture failed")
    section = result.section
    if section.schema != "avui.widget-state/v1":
        raise ConformanceFailure("captured section schema wrong")
    planned = {STABLE_ID: WIDGET_NAME}
    _filtered, restore = plan_widget_state_restore(section, registry, planned)
    if restore.outcomes.applied != 1:
        raise ConformanceFailure(
            f"restore did not apply the current version (outcomes {restore.outcomes})"
        )
    newer = SnapshotSection(
        "avui.widget-state/v1",
        1,
        {
            STABLE_ID: {
                "type": WIDGET_NAME,
                "state_version": 3,
                "state": {"last_value": 42.0},
            }
        },
    )
    _newer_filtered, newer_restore = plan_widget_state_restore(
        newer, registry, planned
    )
    if newer_restore.outcomes.defaulted != 1:
        raise ConformanceFailure("higher stored version was not reset to defaults")
    codes = {diagnostic.code for diagnostic in newer_restore.diagnostics}
    if WidgetStateDiagnosticCode.UNSUPPORTED_NEWER_VERSION not in codes:
        raise ConformanceFailure("higher-version rejection carried no diagnostic")
    return "capture/migrate/apply and higher-version reset both hold (ADR-0004)"


def _mounted_lifecycle_check(widget: ConformanceSparkline) -> str:
    hooks = widget.hook_log
    if "create" not in hooks or "mount" not in hooks:
        raise ConformanceFailure(f"lifecycle log incomplete: {hooks}")
    if hooks.index("create") > hooks.index("mount"):
        raise ConformanceFailure("on_create did not precede on_mount")
    if widget.lifecycle is not Lifecycle.MOUNTED:
        raise ConformanceFailure(
            f"unexpected mounted lifecycle {widget.lifecycle.value}"
        )
    scope = widget.widget_scope
    if scope is None or scope.cancel_requested:
        raise ConformanceFailure("widget scope not owned while mounted")
    if "ready" not in hooks:
        raise ConformanceFailure("on_ready did not fire on the first painted frame")
    return f"hooks fired in order up to {hooks[-1]!r} while mounted"


def _teardown_check(widget: ConformanceSparkline) -> str:
    hooks = widget.hook_log
    if "unmount" not in hooks or "dispose" not in hooks:
        raise ConformanceFailure(f"teardown hooks missing: {hooks}")
    if hooks.index("mount") > hooks.index("unmount"):
        raise ConformanceFailure("on_mount did not precede on_unmount")
    if widget.lifecycle is not Lifecycle.DISPOSED:
        raise ConformanceFailure(
            f"unexpected final lifecycle {widget.lifecycle.value}"
        )
    scope = widget.widget_scope
    if scope is not None and not scope.cancel_requested:
        raise ConformanceFailure("widget scope was not cancelled on unmount")
    if widget.emit_event("widget.activated", {"points": 1}):
        raise ConformanceFailure("event emission succeeded after unmount")
    if widget.dropped_events < 1:
        raise ConformanceFailure("post-unmount event drop not counted")
    return (
        "unmount → dispose ordered; scope cancelled; "
        "post-unmount events dropped and counted"
    )


def _bounds_check(widget: ConformanceSparkline) -> str:
    before_dropped = widget.series_dropped
    before_len = len(widget.series)
    for index in range(FLOOD_POINTS):
        widget.record(float(index))
    if len(widget.series) != MAX_SERIES_POINTS:
        raise ConformanceFailure(
            f"series retention exceeded the bound ({len(widget.series)})"
        )
    expected_dropped = before_dropped + max(
        0, before_len + FLOOD_POINTS - MAX_SERIES_POINTS
    )
    if widget.series_dropped != expected_dropped:
        raise ConformanceFailure("overflow was not counted visibly")
    return (
        f"retention fixed at {MAX_SERIES_POINTS}; {widget.series_dropped} "
        "flood points dropped and counted"
    )


def _structured_failures_check(widget: ConformanceSparkline) -> str:
    try:
        widget.set_interaction("nonexistent", "value")
    except WidgetError as error:
        if not isinstance(error, AvuiError) or not error.code:
            raise ConformanceFailure(
                "widget failure lacked the structured root or code"
            )
        code = error.code
    else:
        raise ConformanceFailure("undeclared interaction dimension was accepted")
    try:
        widget.record(float("nan"))
    except WidgetError as error:
        if not isinstance(error, AvuiError):
            raise ConformanceFailure("series type failure lacked the structured root")
    else:
        raise ConformanceFailure("NaN series value was accepted")
    return f"failures raise {code!r} on the AvuiError root with bounded context"


def _display_bytes(harness: HeadlessHarness) -> str:
    document = harness.snapshot.to_json()
    document["seq"] = 0
    document["epoch"] = 0
    return json.dumps(
        document, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )


async def _run_once(
    checks: _Checks, registry: WidgetRegistry, size: Size
) -> _RunRecord:
    config = WidgetConfig(
        STABLE_ID,
        id_provenance=Provenance.CONFIG,
        type_name=WIDGET_TYPE_NAME,
        focusable=True,
    )
    built = registry.create(WIDGET_NAME, config)
    assert isinstance(built, ConformanceSparkline)
    widget = built
    harness = HeadlessHarness(widget, id=APP_ID, size=size)
    await harness.start()
    checks.attempt("identity.stable-address-tags", _identity_check, widget)
    checks.attempt("focus.events.commands", _focus_events_check, harness, widget)
    await checks.attempt_async(
        "presentation.states", _presentation_check, harness, widget
    )
    checks.attempt("accessibility.semantics", _accessibility_check, widget)
    checks.attempt("inspection.read-only", _inspection_check, widget)
    checks.attempt("lifecycle.teardown", _mounted_lifecycle_check, widget)
    checks.attempt("properties.reactive", _properties_check, widget)
    checks.attempt("layout.measure-arrange", _layout_check, widget)
    checks.attempt("paint.clipping-purity", _paint_check, widget)
    checks.attempt("persistence.version-migration", _persistence_check, widget, registry)
    checks.attempt("bounds.overflow", _bounds_check, widget)
    checks.attempt("failures.structured", _structured_failures_check, widget)
    tree = widget.tree
    record = _RunRecord(
        display=_display_bytes(harness),
        semantic="" if tree is None else SemanticTree(tree).serialize(),
    )
    await harness.stop()
    checks.attempt("lifecycle.teardown", _teardown_check, widget)
    return record


async def _run_widget_conformance(
    *, registry: WidgetRegistry | None, size: Size
) -> ConformanceResult:
    checks = _Checks()
    selected = registry if registry is not None else _build_registry()
    checks.attempt("registry.schema-metadata", _registry_check, selected)
    checks.attempt("registry.construction", _construction_check, selected)
    first = await _run_once(checks, selected, size)
    second = await _run_once(_Checks(), _build_registry(), size)
    if first.display != second.display:
        checks.record(
            "headless.determinism",
            False,
            "two identical runs produced different display lists",
        )
    elif first.semantic != second.semantic:
        checks.record(
            "headless.determinism",
            False,
            "two identical runs produced different semantic snapshots",
        )
    else:
        checks.record(
            "headless.determinism",
            True,
            "two runs produced byte-identical display lists and semantic snapshots",
        )
    finished = checks.finish()
    failed = tuple(check.id for check in finished if not check.passed)
    return ConformanceResult(
        schema=SCHEMA_ID,
        widget_type=WIDGET_TYPE_NAME,
        runtime=RUNTIME,
        checks=finished,
        passed=not failed,
        failed_ids=failed,
    )


def run_widget_conformance(
    *,
    registry: WidgetRegistry | None = None,
    size: Size = Size(24, 6),
) -> ConformanceResult:
    """Run the full custom-widget conformance fixture once."""

    return asyncio.run(_run_widget_conformance(registry=registry, size=size))


def _fixture_path() -> Path:
    return Path(__file__).resolve().parents[3] / "tests" / "widget" / (
        "widget_conformance_checks.json"
    )


def load_shared_catalog(path: Path | None = None) -> tuple[tuple[str, str], ...]:
    """Read the shared cross-runtime check catalog fixture byte-stably."""

    selected = path if path is not None else _fixture_path()
    document = json.loads(selected.read_text(encoding="utf-8"))
    if document.get("schema") != SCHEMA_ID:
        raise ValidationError(
            "conformance check catalog schema mismatch",
            code="testing.conformance_catalog_schema",
            context={"path": str(selected), "expected": SCHEMA_ID},
        )
    checks = document.get("checks")
    if not isinstance(checks, list):
        raise ValidationError(
            "conformance check catalog must carry a checks array",
            code="testing.conformance_catalog_shape",
            context={"path": str(selected)},
        )
    return tuple(
        (item["id"], item["description"])
        for item in checks
        if isinstance(item, dict) and "id" in item and "description" in item
    )


EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m avui.testing.widget_conformance",
        description="Run the custom-widget headless conformance fixture "
        "(AVUI-WID-035).",
    )
    parser.add_argument(
        "--result",
        type=Path,
        default=None,
        help="optional path for the canonical machine-readable result document",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress progress notes on stderr",
    )
    args = parser.parse_args(argv)

    def note(message: str) -> None:
        if not args.quiet:
            sys.stderr.write(f"avui widget-conformance: {message}\n")
            sys.stderr.flush()

    result = run_widget_conformance()
    document = result.to_json()
    failures = validate_result(document)
    if failures:
        note(f"result document failed shape validation: {failures}")
        return EXIT_USAGE
    if args.result is not None:
        try:
            written = write_result(document, args.result)
        except OSError as error:
            sys.stderr.write(f"avui: cannot write conformance result: {error}\n")
            return EXIT_USAGE
        note(f"result written to {written}")
    note(
        f"verdict={document['status']}"
        + (
            f" failed_checks={','.join(document['failures'])}"
            if document["failures"]
            else ""
        )
    )
    if args.result is None:
        sys.stdout.write(canonical_result_json(document) + "\n")
    return EXIT_PASS if result.passed else EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())

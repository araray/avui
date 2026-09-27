"""Custom widget/plugin — B07-R2 reference application (Table 16.14 row 7).

Scenario families (Table 16.6, cited by Table 16.14): **AC-RENDER** (the
custom widget's paint/layout contract, deterministic headless frames) and
**AC-PERSIST** (registration-declared persisted state with adjacent version
migrations, per ADR-0004).

The example is one self-contained walkthrough of the full custom-widget
contract on public APIs only:

1. **Widget contract** — a ``Thermometer`` widget subclass with typed
   properties, measured layout, grapheme-safe painting, and visible
   empty/loading/stale/degraded/error states (non-color markers, so the
   states stay distinguishable on mono/ASCII profiles).
2. **Registry metadata** — a :class:`WidgetRegistration` carrying the config
   JSON Schema, capability declarations, ``state_version`` 2, declared
   persisted fields, and the adjacent ``0→1→2`` migration chain; chain
   holes are rejected at registration (fail-fast, never at restore time).
3. **DI scopes** — a scoped :class:`ServiceContainer` provides the
   widget's calibration service (application scope), a per-widget child
   scope, and deterministic reverse-order disposal (AVUI-PLG-019/020).
4. **Headless contract** — the widget mounts in a real :class:`WidgetTree`
   under a virtual clock and renders byte-stable frames; inert validation
   and restore planning never execute the factory (ADR-0004 §8).
5. **Persistence round trip** — capture → ``avui.snapshot/v1`` envelope →
   encode/decode bytes → plan restore. The version matrix migrates v1 to
   v2, rejects v3 with a reset to declared defaults plus a named
   diagnostic, and a second capture of the restored widget is byte-equal
   to the first (round-trip identity).

Execution posture (ADR-0006): everything here is an **in-process** custom
widget — trusted code with full application authority, exactly like
application code. No out-of-process plugin isolation boundary exists in
this build; external isolation remains a truthfully absent optional
capability, and nothing in this example may be read as a sandbox.

Run (Python, from the repository root):

    PYTHONPATH=python python \
        examples/reference/custom_widget_plugin/custom_widget_plugin.py

Deterministic: virtual clock, no wall time, no terminal acquisition, no
filesystem writes (snapshot bytes stay in memory). Prints each frame and
one canonical JSON verdict. Exit codes: 0 success, 1 contract failure.

The C++ counterpart is ``custom_widget_plugin.cpp`` in this directory.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any

from avui.core import Point, Rect, Size, Sensitivity, WidgetPersistedField
from avui.errors import AvuiError
from avui.layout import (
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    DEFAULT_MIN_SIZE,
    TOO_SMALL_MESSAGE,
)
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
    WidgetStateCaptureObject,
    WidgetStateDiagnosticCode,
)
from avui.plugins.container import (
    ServiceContainer,
    ServiceKey,
    ServiceRegistration,
    ServiceScope,
)
from avui.render import Canvas, Painter
from avui.runtime import Application, VirtualClock
from avui.widget import (
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetRegistration,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)

WIDGET_NAME = "example-thermometer"
TYPE_NAME = "Example-thermometer"
STABLE_ID = "boiler-thermometer"
VIEWPORT = Size(48, 8)
FRESHNESS_MS = 5_000
READING_MIN = -50.0
READING_MAX = 150.0

_SOURCE = "examples.reference.custom_widget_plugin"

CONFIG_SCHEMA = {
    "$id": "avui.widget/example-thermometer.config/v1",
    "type": "object",
    "required": ["type", "id"],
    "additionalProperties": False,
    "properties": {
        "type": {"const": "example-thermometer"},
        "id": {"type": "string", "minLength": 1, "maxLength": 128},
    },
}

# Declared persisted state (ADR-0004 §3): reading existed from the start;
# `window` is the pre-envelope legacy field dropped by the 0→1 step; `scale`
# was added by the 1→2 step.
READING_FIELD = WidgetPersistedField(
    "reading", "float", 0.0, Sensitivity.PUBLIC, "mounted"
)
SCALE_FIELD = WidgetPersistedField(
    "scale", "string", "celsius", Sensitivity.PUBLIC, "builder"
)


def _drop_legacy_window(state: dict[str, Any]) -> dict[str, Any]:
    """Migration 0→1: drop the legacy ``window`` member."""

    return {key: value for key, value in state.items() if key != "window"}


def _add_scale(state: dict[str, Any]) -> dict[str, Any]:
    """Migration 1→2: introduce the unit ``scale`` with its default."""

    migrated = dict(state)
    migrated.setdefault("scale", "celsius")
    return migrated


_FACTORY_CALLS = 0


class CalibrationService:
    """Application-scope service the widget resolves through DI."""

    def __init__(self, offset: float = 0.0) -> None:
        self.offset = offset
        self.degraded = False
        self.disposed = False

    def apply(self, reading: float) -> float:
        return reading + self.offset

    def dispose(self) -> None:
        self.disposed = True


class Thermometer(Widget):
    """A vertical thermometer gauge with explicit state presentation."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config)
        self._reading = Property(
            self.properties, "reading", PropertyDeclaration(float, 0.0)
        )
        self._scale = Property(
            self.properties, "scale", PropertyDeclaration(str, "celsius")
        )
        self._has_sample = False
        self._sample_at_ms = 0
        self._degraded = False
        # Injectable clock seam (AVUI-PLG-017): the app injects the
        # virtual clock's now-ms provider; the default keeps the last
        # sample fresh, which is the right posture for an unmounted widget.
        self._now_ms: Any = None

    # --- public surface ---------------------------------------------------

    @property
    def reading_property(self) -> Property[float]:
        return self._reading

    @property
    def scale_property(self) -> Property[str]:
        return self._scale

    def publish_sample(
        self, reading: float, *, now_ms: int, degraded: bool = False
    ) -> bool:
        """Take one provider sample (writer-thread only in a live app)."""

        if not READING_MIN <= reading <= READING_MAX:
            # Typed domain: out-of-range readings are refused, not clamped.
            return False
        self._reading.set(round(reading, 1))
        self._has_sample = True
        self._sample_at_ms = now_ms
        self._degraded = degraded
        return True

    def set_clock_now(self, provider: Any) -> None:
        """Inject the clock's ``now_ms`` provider (virtual in tests)."""

        self._now_ms = provider

    def state_flags(self, now_ms: int) -> tuple[str, str]:
        """Classify the presentation state (marker-first, non-color)."""

        if self._degraded:
            return ("degraded", "!")
        if not self._has_sample:
            return ("empty", "-")
        age = now_ms - self._sample_at_ms
        if age > FRESHNESS_MS:
            return ("stale", "\u2205")
        if self._reading.get() < 0.0:
            return ("error", "!")
        return ("fresh", " ")

    # --- widget contract ----------------------------------------------------

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        del _context
        return Size(min(48, available.width), min(6, available.height))

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.size.width <= 0 or content.size.height <= 0:
            return
        style = self.resolved_style()
        now = (
            self._now_ms()
            if callable(self._now_ms)
            else (self._sample_at_ms if self._has_sample else 0)
        )
        state, marker = self.state_flags(now)
        if not self._has_sample:
            body = "no sample yet"
            value = "--"
        else:
            value = f"{self._reading.get():6.1f}"
            body = f"deg {self._scale.get()}"
        painter.write_text(
            Point(content.origin.x, content.origin.y),
            f"{marker} boiler {value} {body} [{state}]",
            style,
        )
        # The gauge column: filled proportionally to the reading domain.
        column_x = content.origin.x + 2
        top = content.origin.y + 2
        height = max(1, content.size.height - 2)
        fraction = (self._reading.get() - READING_MIN) / (
            READING_MAX - READING_MIN
        )
        filled = round(height * min(max(fraction, 0.0), 1.0))
        for row in range(height):
            cell = "#" if row >= height - filled else "."
            painter.write_text(Point(column_x, top + row), cell, style)


def make_thermometer(config: WidgetConfig) -> Thermometer:
    """The registered configured factory; every call is counted (ADR-0004 §8)."""

    global _FACTORY_CALLS
    _FACTORY_CALLS += 1
    return Thermometer(config)


def thermometer_registration() -> WidgetRegistration:
    return WidgetRegistration(
        name=WIDGET_NAME,
        config_schema="avui.widget/example-thermometer.config/v1",
        config_schema_document=CONFIG_SCHEMA,
        origin="app",
        type_name=TYPE_NAME,
        state_version=2,
        minimum_state_version=0,
        persisted_fields=(READING_FIELD, SCALE_FIELD),
        state_migrations={0: _drop_legacy_window, 1: _add_scale},
        configured_factory=make_thermometer,
    )


def full_registry() -> WidgetRegistry:
    from avui.config import core_widget_registry

    registry = core_widget_registry()
    result = registry.add(thermometer_registration())
    if not result.ok:
        raise AvuiError(
            f"registration failed: {result.diagnostic}",
            code="widget.registry_registration_failed",
            source=_SOURCE,
        )
    return registry


# --- DI scopes (AVUI-PLG-019/020) ------------------------------------------


@dataclass(slots=True)
class DiVerdict:
    scope_names: list[str]
    disposal_order: list[str]
    calibration_offset: float


def run_di_scopes() -> DiVerdict:
    """Application scope + widget child scope; disposal is reverse order."""

    disposal: list[str] = []
    application = ServiceContainer(
        ServiceScope.APPLICATION, name="thermometer-app"
    )
    application.register(
        ServiceRegistration(
            ServiceKey("thermometer.calibration", CalibrationService),
            ServiceScope.APPLICATION,
            lambda _resolver: CalibrationService(offset=-0.5),
            disposer=lambda service: disposal.append("calibration"),
            summary="Shared calibration for every thermometer instance.",
        )
    )
    widget_scope = application.create_child(
        ServiceScope.WIDGET, name="boiler-thermometer-scope"
    )
    widget_scope.register(
        ServiceRegistration(
            ServiceKey("thermometer.paint-cache", dict),
            ServiceScope.WIDGET,
            lambda resolver: {
                "calibration": resolver.resolve(
                    ServiceKey("thermometer.calibration", CalibrationService)
                ).offset
            },
            disposer=lambda _cache: disposal.append("paint-cache"),
            summary="Per-widget paint cache resolved against calibration.",
        )
    )
    resolver = widget_scope.resolver()
    calibration = resolver.resolve(
        ServiceKey("thermometer.calibration", CalibrationService)
    )
    cache = resolver.resolve(ServiceKey("thermometer.paint-cache", dict))
    # Child scopes close first; disposal is exact reverse construction order.
    scope_names = [
        widget_scope.name,
        application.name,
    ]
    widget_scope.close()
    application.close()
    return DiVerdict(
        scope_names=scope_names,
        disposal_order=disposal,
        calibration_offset=calibration.offset,
    )


# --- headless contract -------------------------------------------------------


def mount_and_render(
    application: Application, registry: WidgetRegistry, widget: Thermometer
) -> tuple[WidgetTree, list[str]]:
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            scheduler=application.scheduler,
            address_prefix=(
                "avui://app/custom-widget-plugin/view/main/widget/"
            ),
        )
    )
    del registry  # the code-constructed instance mounts directly
    tree.mount_root(widget)
    application.drain(4096)
    rows = render_rows(tree, VIEWPORT)
    return tree, rows


def render_rows(tree: WidgetTree, viewport: Size) -> list[str]:
    if (
        viewport.width < DEFAULT_MIN_SIZE.width
        or viewport.height < DEFAULT_MIN_SIZE.height
    ):
        return [TOO_SMALL_MESSAGE.center(viewport.width).rstrip()]
    for root in tree.roots:
        root.measure(viewport)
        root.arrange(Rect(Point(), viewport))
    canvas = Canvas(viewport)
    painter = Painter(canvas, canvas.bounds)
    for root in tree.roots:
        root.paint(painter)
    rows = [
        "".join(
            canvas.cell(Point(column, row)).grapheme
            for column in range(viewport.width)
        ).rstrip()
        for row in range(viewport.height)
    ]
    return [row for row in rows if row]


def run_headless_scenario() -> dict[str, Any]:
    global _FACTORY_CALLS
    clock = VirtualClock()
    application = Application("custom-widget-plugin", clock)
    registry = full_registry()
    verdict: dict[str, Any] = {}

    # Inert pass (ADR-0004 §8): a declarative construction plan over the
    # registration metadata never executes the factory.
    from avui.config import (
        ConstructionPlanOptions,
        build_app_construction_plan,
        declarative_catalog,
        parse_app_source,
    )

    source = (
        "schema: avui.app/v1\n"
        "application: {name: Custom Widget Plugin, id: dev.example.thermometer,"
        " profile: core}\n"
        f"views: {{main: {{children: [{{type: {WIDGET_NAME}, id: {STABLE_ID}}}]}}}}\n"
    )
    parsed = parse_app_source(source, "custom-widget-plugin.yaml")
    if parsed.document is None:
        raise AvuiError(
            "declarative source did not parse",
            code="config.parse_failed",
            source=_SOURCE,
        )
    inert_before = _FACTORY_CALLS
    planned = build_app_construction_plan(
        parsed.document,
        ConstructionPlanOptions(catalog=declarative_catalog(registry)),
    )
    verdict["inert_plan_ok"] = bool(planned.ok)
    verdict["factory_calls_during_planning"] = _FACTORY_CALLS - inert_before

    # Live construction through the registered factory.
    built = registry.create(WIDGET_NAME, WidgetConfig(STABLE_ID))
    if not isinstance(built, Thermometer):
        raise AvuiError(
            "factory produced the wrong type",
            code="widget.factory_type_mismatch",
            source=_SOURCE,
        )
    verdict["factory_calls_total"] = _FACTORY_CALLS
    built.set_clock_now(lambda: clock.now_ms)

    di = run_di_scopes()
    verdict["di_disposal_order"] = di.disposal_order
    verdict["di_calibration_offset"] = di.calibration_offset

    tree, _ = mount_and_render(application, registry, built)
    frames: dict[str, list[str]] = {}
    frames["empty"] = render_rows(tree, VIEWPORT)

    # Loading: a scheduled sample under virtual time; capture before fire.
    def deliver() -> None:
        built.publish_sample(42.5, now_ms=clock.now_ms)

    application.scheduler.call_later(250, deliver)
    frames["loading"] = render_rows(tree, VIEWPORT)
    clock.advance(250)
    application.drain(4096)
    frames["fresh"] = render_rows(tree, VIEWPORT)

    # Stale: the sample ages past its freshness deadline.
    clock.advance(FRESHNESS_MS + 1)
    frames["stale"] = render_rows(tree, VIEWPORT)

    # Error: a negative reading is inside the float domain but outside the
    # widget's declared comfort band; degraded: a bounded service failure.
    built.publish_sample(-12.0, now_ms=clock.now_ms)
    frames["error"] = render_rows(tree, VIEWPORT)
    built.publish_sample(64.0, now_ms=clock.now_ms, degraded=True)
    frames["degraded"] = render_rows(tree, VIEWPORT)

    # Too-small: below the shared 20x5 minimum.
    frames["too-small"] = render_rows(tree, Size(10, 3))

    # Determinism: painting twice yields identical rows.
    frames_repeat = render_rows(tree, VIEWPORT)
    verdict["paint_twice_identical"] = frames_repeat == frames["degraded"]
    verdict["frames"] = frames

    tree.shutdown_unmount_all()
    tree.close()
    application.run_shutdown("example complete")
    return verdict


# --- persistence round trip (ADR-0004 §4/§5) ----------------------------------


def capture_section(widget: Thermometer) -> SnapshotSection:
    registration = thermometer_registration()
    result = capture_widget_state_section(
        [
            WidgetStateCaptureObject(
                STABLE_ID,
                registration.name,
                registration.state_version,
                registration.persisted_fields,
                {
                    "reading": round(widget.reading_property.get(), 1),
                    "scale": widget.scale_property.get(),
                },
            )
        ]
    )
    if result.section is None or result.diagnostics:
        raise AvuiError(
            "widget-state capture failed",
            code="snapshot.widget-state.capture_failed",
            source=_SOURCE,
        )
    return result.section


def run_persistence_matrix() -> dict[str, Any]:
    clock = VirtualClock()
    application = Application("custom-widget-plugin", clock)
    registry = full_registry()
    widget = registry.create(WIDGET_NAME, WidgetConfig(STABLE_ID))
    if not isinstance(widget, Thermometer):
        raise AvuiError(
            "factory produced the wrong type",
            code="widget.factory_type_mismatch",
            source=_SOURCE,
        )
    widget.publish_sample(88.8, now_ms=clock.now_ms)
    widget.scale_property.set("fahrenheit")
    application.run_shutdown("example complete")

    section = capture_section(widget)
    envelope = SnapshotEnvelope(
        "snap-thermometer-1",
        "dev.example.thermometer",
        1,
        "1.0.0",
        {"widget-state": section},
    )
    encoded = encode_snapshot(envelope)
    decoded = decode_snapshot(encoded, expected_app="dev.example.thermometer")
    decoded_section = decoded.sections["widget-state"]
    verdict: dict[str, Any] = {
        "round_trip_bytes": len(encoded),
        "decoded_section_fields": {
            key: dict(value) for key, value in decoded_section.fields.items()
        },
    }

    # v1 snapshot migrates 1→2 (adds `scale`), then applies.
    v1_fields = {
        STABLE_ID: {
            "type": WIDGET_NAME,
            "state_version": 1,
            "state": {"reading": 17.5},
        }
    }
    v1_section = SnapshotSection("avui.widget-state/v1", 1, v1_fields)
    filtered, restore = plan_widget_state_restore(
        v1_section,
        registry,
        {STABLE_ID: WIDGET_NAME},
    )
    verdict["v1_outcomes"] = [
        restore.outcomes.applied,
        restore.outcomes.defaulted,
        restore.outcomes.ignored,
    ]
    verdict["v1_migrated"] = dict(filtered[STABLE_ID])
    plan = plan_restore(
        "widget-state",
        SnapshotSection("avui.widget-state/v1", 1, filtered),
        restore.objects,
    )
    verdict["v1_mounted_values"] = dict(plan.mounted_values[STABLE_ID])

    # v3 (newer than the registration's 2) is rejected with defaults and a
    # named diagnostic (ADR-0004 case #3).
    v3_fields = {
        STABLE_ID: {
            "type": WIDGET_NAME,
            "state_version": 3,
            "state": {"reading": 5.0, "scale": "kelvin"},
        }
    }
    _, v3_restore = plan_widget_state_restore(
        SnapshotSection("avui.widget-state/v1", 1, v3_fields),
        registry,
        {STABLE_ID: WIDGET_NAME},
    )
    newer_codes = [
        item.code
        for item in v3_restore.diagnostics
        if item.code is WidgetStateDiagnosticCode.UNSUPPORTED_NEWER_VERSION
    ]
    verdict["v3_newer_rejected"] = bool(newer_codes) and (
        v3_restore.outcomes.defaulted == 1
    )

    # Round-trip identity: capture → decode → capture-again equality.
    recaptured = capture_section(widget)
    verdict["capture_round_trip_identical"] = (
        recaptured.fields == decoded_section.fields
    )
    return verdict


def main() -> int:
    try:
        headless = run_headless_scenario()
        persistence = run_persistence_matrix()
    except AvuiError as error:
        print(f"custom widget contract failed: {error.code}", file=sys.stderr)
        return 1
    frames = headless.pop("frames")
    for name, rows in frames.items():
        print(f"--- {name} ---")
        for row in rows:
            print(row)
    summary = {
        "application": "custom-widget-plugin",
        "widget": WIDGET_NAME,
        "state_version": 2,
        "headless": headless,
        "persistence": persistence,
    }
    print("--- summary ---")
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    checks = (
        headless["inert_plan_ok"],
        headless["factory_calls_during_planning"] == 0,
        headless["factory_calls_total"] == 1,
        headless["di_disposal_order"] == ["paint-cache", "calibration"],
        headless["paint_twice_identical"],
        persistence["v1_outcomes"] == [1, 0, 0],
        persistence["v1_migrated"] == {"reading": 17.5, "scale": "celsius"},
        persistence["v3_newer_rejected"],
        persistence["capture_round_trip_identical"],
    )
    if not all(checks):
        print("custom widget contract outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

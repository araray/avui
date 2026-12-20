"""Canvas widget and registered-renderer conformance tests."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import replace
import gc
import weakref

import pytest

from avui.errors import ArgumentError
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Lifecycle, Point, Rect, Size
from avui.data import WidgetBindingRegistry, make_property_adapter
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, PaintError, Painter, PainterMode, Style
from avui.runtime import RuntimeQueue, VirtualClock
from avui.widget import (
    PresentationState,
    PropertyAssignStatus,
    PropertyError,
    WidgetConfig,
    WidgetError,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    CANVAS_WIDGET_NAMES,
    CanvasRenderContext,
    CanvasRendererMetadata,
    CanvasRendererRegistration,
    CanvasRendererRegistry,
    CanvasWidget,
    canvas_widget_registrations,
    register_baseline_widgets,
    register_canvas_widgets,
)
import avui.widgets.canvas_widget as canvas_widget_module


def _renderer(name: str, origin: str) -> CanvasRendererRegistration:
    def paint(painter: Painter, context: CanvasRenderContext) -> None:
        painter.fill(Rect(Point(), context.size), context.style)
        painter.put(Point(), "x", 1, context.style)

    def measure(available: Size) -> Size:
        return Size(min(3, available.width), min(2, available.height))

    return CanvasRendererRegistration(
        name,
        origin,
        paint,
        measure,
        CanvasRendererMetadata(
            ("plot", "axis"),
            "chart",
            "Request rate",
            "42 per second",
        ),
    )


def _mount(
    widget: CanvasWidget,
    renderers: CanvasRendererRegistry | None = None,
) -> tuple[WidgetTree, RuntimeQueue, list[str]]:
    queue = RuntimeQueue()
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            canvas_renderer_registry=renderers,
            diagnostic_sink=diagnostics.append,
        )
    )
    tree.mount_root(widget)
    queue.drain()
    return tree, queue, diagnostics


def test_canvas_renderer_registry_validates_metadata_and_conflict_origins() -> None:
    registry = CanvasRendererRegistry()
    assert registry.add(_renderer("request-rate", "app:first")).ok
    assert registry.names == ("request-rate",)
    assert registry.size == len(registry) == 1

    duplicate = registry.add(_renderer("request-rate", "plugin:charts"))
    assert not duplicate.ok
    assert "app:first" in duplicate.diagnostic
    assert "plugin:charts" in duplicate.diagnostic
    assert registry.lookup("request-rate").origin == "app:first"  # type: ignore[union-attr]

    replacement = replace(
        _renderer("request-rate", "plugin:charts"), override_existing=True
    )
    replaced = registry.add(replacement)
    assert replaced.ok
    assert "app:first" in replaced.diagnostic
    assert "plugin:charts" in replaced.diagnostic
    assert registry.lookup("request-rate") is replacement

    assert not registry.add(
        CanvasRendererRegistration("missing-paint", "test")
    ).ok
    assert not registry.add(
        replace(
            _renderer("bad-part", "test"),
            metadata=CanvasRendererMetadata(("not_valid",)),
        )
    ).ok
    assert not registry.add(
        replace(
            _renderer("duplicate-part", "test"),
            metadata=CanvasRendererMetadata(("plot", "plot")),
        )
    ).ok
    with pytest.raises(ArgumentError) as accessibility_failure:
        CanvasRendererMetadata(accessible_name="é" * 2049)
    assert accessibility_failure.value.context["parameter"] == "accessible_name"
    assert not registry.add(
        replace(
            _renderer("bad-role", "test"),
            metadata=CanvasRendererMetadata(semantic_role="Chart"),
        )
    ).ok


class _BrokenParts(list[str]):
    def __iter__(self) -> Iterator[str]:
        yield "plot"
        raise RuntimeError("hostile style-parts iteration")


class _BrokenPartStyles(Mapping[str, Style]):
    def __getitem__(self, key: str) -> Style:
        if key == "plot":
            return Style()
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        yield "plot"
        raise RuntimeError("hostile part-style iteration")

    def __len__(self) -> int:
        return 2


def test_canvas_public_records_bound_and_own_hostile_metadata() -> None:
    with pytest.raises(ArgumentError) as parts_failure:
        CanvasRendererMetadata(_BrokenParts())
    assert parts_failure.value.context["parameter"] == "style_parts"

    with pytest.raises(ArgumentError) as context_failure:
        CanvasRenderContext(Size(), Style(), _BrokenPartStyles())
    assert context_failure.value.context["parameter"] == "part_styles"

    metadata = CanvasRendererMetadata(
        accessible_name="safe\x1b]52;c;secret\x07 name"
    )
    assert metadata.accessible_name == "safe name"


def test_canvas_registry_and_callback_resources_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(canvas_widget_module, "_MAX_CANVAS_RENDERERS", 1)
    registry = CanvasRendererRegistry()
    assert registry.add(_renderer("first", "test")).ok
    capacity = registry.add(_renderer("second", "test"))
    assert not capacity.ok
    assert "capacity" in capacity.diagnostic
    assert registry.names == ("first",)

    widget = CanvasWidget(WidgetConfig("bounded-canvas"))
    with pytest.raises(ArgumentError) as measure_failure:
        widget.set_paint_callback(None, lambda available: available)
    assert measure_failure.value.context["parameter"] == "measure"
    assert measure_failure.value.context["address"] == widget.address
    assert widget.inspect()["renderer_source"] == "none"


def test_canvas_resolves_named_renderer_and_paints_in_local_coordinates() -> None:
    renderers = CanvasRendererRegistry()
    assert renderers.add(_renderer("request-rate", "app:dashboard")).ok
    widget = CanvasWidget(WidgetConfig("chart"))
    assert widget.set_renderer("request-rate")
    tree, _queue, diagnostics = _mount(widget, renderers)

    assert widget.measure(Size(8, 4)) == Size(3, 2)
    widget.arrange(Rect.from_xywh(2, 1, 3, 2))
    output = Canvas(Size(8, 4))
    painter = Painter(output, output.bounds, PainterMode.STRICT)
    widget.paint(painter)
    assert output.cell(Point(2, 1)).grapheme == "x"
    assert output.cell(Point(1, 1)).grapheme == " "
    assert painter.dropped_writes == 0
    assert widget.presentation_state is PresentationState.NORMAL
    assert not widget.focusable
    assert widget.style_parts == ("plot", "axis")
    assert diagnostics == []

    inspected = widget.inspect()
    assert inspected["renderer"] == "request-rate"
    assert inspected["renderer_source"] == "registered"
    assert inspected["renderer_origin"] == "app:dashboard"
    assert inspected["accessibility"] == {
        "role": "chart",
        "name": "Request rate",
        "value": "42 per second",
    }
    assert tree.canvas_renderer_registry is renderers

    contexts: list[CanvasRenderContext] = []

    def replacement_paint(painter: Painter, context: CanvasRenderContext) -> None:
        contexts.append(context)
        painter.put(Point(), "y", 1)

    replacement = replace(
        _renderer("request-rate", "plugin:charts"),
        paint=replacement_paint,
        override_existing=True,
    )
    assert renderers.add(replacement).ok
    replaced_output = Canvas(Size(8, 4))
    widget.paint(Painter(replaced_output, replaced_output.bounds, PainterMode.STRICT))
    assert replaced_output.cell(Point(2, 1)).grapheme == "y"
    assert tuple(contexts[0].part_styles) == ("plot", "axis")
    assert widget.inspect()["renderer_origin"] == "plugin:charts"


def test_builtin_charts_clip_normalize_and_respect_application_overrides() -> None:
    renderers = CanvasRendererRegistry()
    widget = CanvasWidget(WidgetConfig("chart"))
    widget.set_renderer("sparkline")
    tree, _, diagnostics = _mount(widget, renderers)
    assert widget.properties.assign_config("series", [99, -1e308, 0, 1e308])
    widget.arrange(Rect.from_xywh(1, 0, 3, 2))
    output = Canvas(Size(5, 2))
    painter = Painter(output, output.bounds, PainterMode.STRICT)
    widget.paint(painter)
    assert "".join(output.cell(Point(i, 0)).grapheme for i in range(5)) == " ▁▅█ "
    assert widget.inspect()["renderer_origin"] == "core"
    widget.set_renderer("bar-chart-ascii")
    widget.paint(painter)
    assert output.cell(Point(1, 1)).grapheme == "#"
    assert output.cell(Point(3, 0)).grapheme == "#"
    assert painter.dropped_writes == 0
    for invalid in ([True, 3], [float("inf")], [0] * 1025):
        with pytest.raises(PropertyError):
            widget.properties.assign_config("series", invalid)
    assert renderers.add(_renderer("sparkline", "app:custom")).ok
    widget.set_renderer("sparkline")
    assert widget.inspect()["renderer_origin"] == "app:custom"
    assert tree.canvas_renderer_registry is renderers
    assert diagnostics == []


def test_canvas_missing_renderer_is_visible_diagnosed_and_never_imported() -> None:
    renderers = CanvasRendererRegistry()
    widget = CanvasWidget(WidgetConfig("missing"))
    widget.set_renderer("not-registered")
    tree, queue, diagnostics = _mount(widget, renderers)
    assert widget.presentation_state is PresentationState.ERROR
    assert widget.inspect()["renderer_error"] == "unknown renderer 'not-registered'"
    assert widget.inspect()["renderer_source"] == "unresolved"
    assert diagnostics == ["canvas 'missing': unknown renderer 'not-registered'"]

    assert tree.unmount("missing") is widget
    queue.drain()
    assert widget.inspect()["renderer_source"] == "unresolved"
    assert tree.canvas_renderer_registry is renderers


def test_canvas_strict_painter_audits_renderer_and_production_counts() -> None:
    def bad_paint(painter: Painter, context: CanvasRenderContext) -> None:
        painter.put(Point(context.size.width, 0), "x", 1)

    renderers = CanvasRendererRegistry()
    assert renderers.add(
        CanvasRendererRegistration("bad-bounds", "test", bad_paint)
    ).ok
    widget = CanvasWidget(WidgetConfig("bad"))
    widget.set_renderer("bad-bounds")
    _mount(widget, renderers)
    widget.measure(Size(3, 2))
    widget.arrange(Rect.from_xywh(0, 0, 3, 2))

    strict_output = Canvas(Size(3, 2))
    with pytest.raises(PaintError, match="outside bounded clip"):
        widget.paint(Painter(strict_output, strict_output.bounds, PainterMode.STRICT))

    production_output = Canvas(Size(3, 2))
    production = Painter(production_output, production_output.bounds)
    widget.paint(production)
    assert production.dropped_writes == 1


def test_canvas_in_code_callback_is_runtime_only_immutable_and_idempotent() -> None:
    widget = CanvasWidget(WidgetConfig("code-canvas", focusable=True))
    contexts: list[CanvasRenderContext] = []

    def paint(painter: Painter, context: CanvasRenderContext) -> None:
        contexts.append(context)
        painter.write_text(Point(), "same")

    widget.set_paint_callback(
        paint,
        lambda available: Size(min(4, available.width), min(1, available.height)),
        CanvasRendererMetadata(
            semantic_role="diagram", accessible_name="Dependency graph"
        ),
    )
    assert widget.properties.property_names == (
        "animated_loading",
        "renderer",
        "series",
        "spinner",
    )
    renderer = widget.properties.find("renderer")
    assert renderer is not None and renderer.config_eligible
    assert not renderer.serializable
    assert widget.persistence_fields == ()
    assert widget.focusable
    assert widget.measure(Size(4, 1)) == Size(4, 1)
    widget.arrange(Rect.from_xywh(0, 0, 4, 1))
    before = widget.inspect()

    outputs: list[Canvas] = []
    for _ in range(2):
        output = Canvas(Size(4, 1))
        widget.paint(Painter(output, output.bounds, PainterMode.STRICT))
        outputs.append(output)
    assert outputs[0] == outputs[1]
    assert widget.inspect() == before
    assert widget.inspect()["renderer_source"] == "code"
    assert contexts[0].part_styles == {}
    with pytest.raises(TypeError):
        contexts[0].part_styles["late"] = Style()  # type: ignore[index]

    widget.clear_paint_callback()
    assert widget.presentation_state is PresentationState.UNAVAILABLE
    assert widget.inspect()["renderer_source"] == "none"


def test_canvas_in_code_callbacks_may_clear_themselves_during_delivery() -> None:
    widget = CanvasWidget(WidgetConfig("self-clearing"))
    calls: list[str] = []

    def measure(_available: Size) -> Size:
        widget.clear_paint_callback()
        calls.append("measure")
        return Size(2, 1)

    widget.set_paint_callback(lambda _painter, _context: None, measure)
    assert widget.measure(Size(4, 2)) == Size(2, 1)

    def paint(painter: Painter, _context: CanvasRenderContext) -> None:
        widget.clear_paint_callback()
        calls.append("paint")
        painter.put(Point(), "x", 1)

    widget.set_paint_callback(paint)
    widget.measure(Size(2, 1))
    widget.arrange(Rect.from_xywh(0, 0, 2, 1))
    output = Canvas(Size(2, 1))
    widget.paint(Painter(output, output.bounds, PainterMode.STRICT))
    assert output.cell(Point()).grapheme == "x"
    assert calls == ["measure", "paint"]


def test_canvas_terminal_teardown_releases_in_code_callback_owner() -> None:
    class Callbacks:
        def paint(
            self, _painter: Painter, _context: CanvasRenderContext
        ) -> None:
            return None

        def measure(self, available: Size) -> Size:
            return available

    callbacks = Callbacks()
    owner = weakref.ref(callbacks)
    widget = CanvasWidget(WidgetConfig("callback-owner"))
    widget.set_paint_callback(callbacks.paint, callbacks.measure)
    tree, _queue, _diagnostics = _mount(widget)
    del callbacks
    gc.collect()
    assert owner() is not None

    tree.shutdown_unmount_all()
    gc.collect()
    assert owner() is None
    assert widget._code_paint is None
    assert widget._code_measure is None
    assert widget._registry is None
    assert widget.lifecycle is Lifecycle.DISPOSED


def test_canvas_callback_validation_and_paint_exceptions_propagate() -> None:
    widget = CanvasWidget(WidgetConfig("invalid-code"))
    with pytest.raises(WidgetError, match="bad_part"):
        widget.set_paint_callback(
            lambda _painter, _context: None,
            metadata=CanvasRendererMetadata(("bad_part",)),
        )
    assert widget.inspect()["renderer_source"] == "none"
    with pytest.raises(PropertyError, match="lowercase-hyphenated"):
        widget.set_renderer("not_valid")

    def throwing(_painter: Painter, _context: CanvasRenderContext) -> None:
        raise RuntimeError("paint failed")

    widget.set_paint_callback(throwing)
    widget.measure(Size(3, 2))
    widget.arrange(Rect.from_xywh(0, 0, 3, 2))
    output = Canvas(Size(3, 2))
    with pytest.raises(RuntimeError, match="paint failed"):
        widget.paint(Painter(output, output.bounds))


def test_canvas_factories_schema_config_and_binding_are_staged() -> None:
    assert CANVAS_WIDGET_NAMES == ("canvas",)
    registrations = canvas_widget_registrations()
    assert [registration.name for registration in registrations] == ["canvas"]
    registration = registrations[0]
    assert not registration.focusable and not registration.child_container
    schema = registration.config_schema_document
    assert schema is not None
    assert schema["required"] == ["type", "id", "renderer"]

    registry = WidgetRegistry()
    assert register_canvas_widgets(registry).ok
    created = registry.create("canvas", WidgetConfig("factory-canvas"))
    assert isinstance(created, CanvasWidget)
    assert created.properties.assign_config("renderer", "request-rate")
    assert created.renderer == "request-rate"
    assert not register_canvas_widgets(registry).ok

    renderer = created.renderer_property
    adapter = make_property_adapter(renderer)
    endpoints = WidgetBindingRegistry()
    endpoints.register_widget(created.identifier, created)
    endpoints.expose(created.identifier, "renderer", adapter)
    resolved = endpoints.property(created.identifier, "renderer")
    assert resolved is not None and resolved.type == "string"
    assert resolved.assign("latency") is PropertyAssignStatus.CHANGED
    assert created.renderer == "latency"

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert "canvas" not in baseline.names


def test_canvas_registered_renderer_runs_through_real_pipeline_and_reports_drops() -> None:
    def paint(painter: Painter, context: CanvasRenderContext) -> None:
        painter.write_text(Point(), "ok")
        painter.put(Point(context.size.width, 0), "x", 1)

    renderers = CanvasRendererRegistry()
    assert renderers.add(
        CanvasRendererRegistration("pipeline", "test", paint)
    ).ok
    widget_registry = WidgetRegistry()
    assert register_canvas_widgets(widget_registry).ok
    created = widget_registry.create("canvas", WidgetConfig("pipeline-canvas"))
    assert isinstance(created, CanvasWidget)
    widget = created
    widget.set_renderer("pipeline")

    size = Size(8, 3)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            canvas_renderer_registry=renderers,
        )
    )
    tree.mount_root(widget)
    queue.drain()
    frame = pipeline.render_frame()
    assert frame is not None and frame.commit_succeeded
    assert frame.painter_dropped == 1
    assert backend.committed_canvas.cell(Point()).grapheme == "o"
    assert backend.committed_canvas.cell(Point(1, 0)).grapheme == "k"


def test_widget_tree_rejects_untyped_canvas_renderer_service() -> None:
    with pytest.raises(TypeError, match="canvas renderers"):
        WidgetTreeConfig(
            RuntimeQueue(),
            canvas_renderer_registry=object(),  # type: ignore[arg-type]
        )

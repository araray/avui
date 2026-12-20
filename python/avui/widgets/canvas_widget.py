"""Native Canvas widget and typed renderer registry (AVUI-WID-026/032/034/035)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from math import isfinite
from types import MappingProxyType

from avui.core import Point, Size
from avui.errors import ArgumentError
from avui.layout import LayoutContext
from avui.render import Painter, Style
from avui.text import sanitize
from avui.text._unicode import scalar_text
from avui.widget import (
    DataWidget,
    InvalidationClass,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    WidgetConfig,
    WidgetError,
    valid_widget_name,
)


MAX_CANVAS_RENDERER_NAME = 128
MAX_CANVAS_ACCESSIBILITY_BYTES = 4096
_MAX_CANVAS_STYLE_PARTS = 64
_MAX_CANVAS_RENDERERS = 1024
_MAX_CANVAS_ORIGIN_BYTES = 256
_MAX_CANVAS_DIAGNOSTIC_BYTES = 16 * 1024
_CANVAS_TEXT_CHUNK_CHARACTERS = 1024


def _canvas_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _bounded_scalar_text(
    value: str,
    maximum: int,
    *,
    label: str,
    parameter: str,
    source: str,
) -> str:
    if type(value) is not str:
        raise _canvas_argument(f"{label} must be a string", parameter, source)
    fragments: list[str] = []
    byte_length = 0
    for offset in range(0, len(value), _CANVAS_TEXT_CHUNK_CHARACTERS):
        fragment = scalar_text(value[offset : offset + _CANVAS_TEXT_CHUNK_CHARACTERS])
        byte_length += len(fragment.encode("utf-8"))
        if byte_length > maximum:
            raise _canvas_argument(
                f"{label} exceeds {maximum} UTF-8 bytes",
                parameter,
                source,
                context={"maximum_bytes": maximum},
            )
        fragments.append(fragment)
    return "".join(fragments)


def _bounded_safe_text(
    value: str,
    maximum: int,
    *,
    label: str,
    parameter: str,
    source: str,
) -> str:
    owned = _bounded_scalar_text(
        value,
        maximum,
        label=label,
        parameter=parameter,
        source=source,
    )
    safe = sanitize(owned)
    if len(safe.encode("utf-8")) > maximum:
        raise _canvas_argument(
            f"{label} expands beyond {maximum} UTF-8 bytes after sanitization",
            parameter,
            source,
            context={"maximum_bytes": maximum},
        )
    return safe


def _bounded_style_parts(value: Sequence[str]) -> tuple[str, ...]:
    source = "avui.widgets.CanvasRendererMetadata"
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise _canvas_argument(
            "canvas renderer style parts must be a sequence of strings",
            "style_parts",
            source,
        )
    try:
        iterator = iter(value)
    except Exception as error:
        raise _canvas_argument(
            "canvas renderer style parts could not be read safely",
            "style_parts",
            source,
        ) from error
    parts: list[str] = []
    for index in range(_MAX_CANVAS_STYLE_PARTS + 1):
        try:
            part = next(iterator)
        except StopIteration:
            break
        except Exception as error:
            raise _canvas_argument(
                "canvas renderer style parts could not be read safely",
                "style_parts",
                source,
            ) from error
        if index == _MAX_CANVAS_STYLE_PARTS:
            raise _canvas_argument(
                "canvas renderer style parts exceed their declared limit",
                "style_parts",
                source,
                context={"maximum": _MAX_CANVAS_STYLE_PARTS},
            )
        parts.append(
            _bounded_scalar_text(
                part,
                MAX_CANVAS_RENDERER_NAME,
                label="canvas renderer style part",
                parameter="style_parts",
                source=source,
            )
        )
    return tuple(parts)


def _bounded_part_styles(value: Mapping[str, Style]) -> Mapping[str, Style]:
    source = "avui.widgets.CanvasRenderContext"
    if not isinstance(value, Mapping):
        raise _canvas_argument(
            "canvas render context part styles must be a mapping",
            "part_styles",
            source,
        )
    try:
        iterator = iter(value.items())
    except Exception as error:
        raise _canvas_argument(
            "canvas render context part styles could not be read safely",
            "part_styles",
            source,
        ) from error
    owned: dict[str, Style] = {}
    for index in range(_MAX_CANVAS_STYLE_PARTS + 1):
        try:
            item = next(iterator)
        except StopIteration:
            break
        except Exception as error:
            raise _canvas_argument(
                "canvas render context part styles could not be read safely",
                "part_styles",
                source,
            ) from error
        if index == _MAX_CANVAS_STYLE_PARTS:
            raise _canvas_argument(
                "canvas render context part styles exceed their declared limit",
                "part_styles",
                source,
                context={"maximum": _MAX_CANVAS_STYLE_PARTS},
            )
        try:
            name, style = item
        except Exception as error:
            raise _canvas_argument(
                "canvas render context part styles must contain name/style pairs",
                "part_styles",
                source,
            ) from error
        owned_name = _bounded_scalar_text(
            name,
            MAX_CANVAS_RENDERER_NAME,
            label="canvas render context part name",
            parameter="part_styles",
            source=source,
        )
        if not valid_widget_name(owned_name):
            raise _canvas_argument(
                "canvas render context part names must be stable widget names",
                "part_styles",
                source,
            )
        if not isinstance(style, Style):
            raise _canvas_argument(
                "canvas render context part styles must map names to Style",
                "part_styles",
                source,
            )
        if owned_name in owned:
            raise _canvas_argument(
                "canvas render context part names must be unique",
                "part_styles",
                source,
            )
        owned[owned_name] = style
    return MappingProxyType(owned)


def _normalize_series(values: Sequence[object]) -> list[float]:
    error = "canvas.series: expected up to 1024 finite numbers"
    if not isinstance(values, (list, tuple)) or len(values) > 1024:
        raise PropertyError(error)
    result: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PropertyError(error)
        try:
            number = float(value)
        except OverflowError as exc:
            raise PropertyError(error) from exc
        if not isfinite(number):
            raise PropertyError(error)
        result.append(number)
    return result


@dataclass(frozen=True, slots=True)
class CanvasRenderContext:
    """Immutable style and geometry state exposed to a Canvas renderer."""

    size: Size
    style: Style
    part_styles: Mapping[str, Style] = field(default_factory=dict)
    series: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        source = "avui.widgets.CanvasRenderContext"
        if not isinstance(self.size, Size):
            raise _canvas_argument(
                "canvas render context size must be a Size",
                "size",
                source,
            )
        if not isinstance(self.style, Style):
            raise _canvas_argument(
                "canvas render context style must be a Style",
                "style",
                source,
            )
        object.__setattr__(self, "part_styles", _bounded_part_styles(self.part_styles))
        object.__setattr__(self, "series", tuple(_normalize_series(self.series)))


CanvasPaintCallback = Callable[[Painter, CanvasRenderContext], None]
CanvasMeasureCallback = Callable[[Size], Size]


@dataclass(frozen=True, slots=True)
class CanvasRendererMetadata:
    style_parts: Sequence[str] = field(default_factory=tuple)
    semantic_role: str = "img"
    accessible_name: str = ""
    accessible_value: str = ""

    def __post_init__(self) -> None:
        source = "avui.widgets.CanvasRendererMetadata"
        object.__setattr__(self, "style_parts", _bounded_style_parts(self.style_parts))
        object.__setattr__(
            self,
            "semantic_role",
            _bounded_scalar_text(
                self.semantic_role,
                MAX_CANVAS_RENDERER_NAME,
                label="canvas renderer semantic_role",
                parameter="semantic_role",
                source=source,
            ),
        )
        for name in ("accessible_name", "accessible_value"):
            object.__setattr__(
                self,
                name,
                _bounded_safe_text(
                    getattr(self, name),
                    MAX_CANVAS_ACCESSIBILITY_BYTES,
                    label=f"canvas renderer {name}",
                    parameter=name,
                    source=source,
                ),
            )


@dataclass(frozen=True, slots=True)
class CanvasRendererRegistration:
    name: str
    origin: str
    paint: CanvasPaintCallback | None = None
    measure: CanvasMeasureCallback | None = None
    metadata: CanvasRendererMetadata = field(default_factory=CanvasRendererMetadata)
    override_existing: bool = False

    def __post_init__(self) -> None:
        source = "avui.widgets.CanvasRendererRegistration"
        object.__setattr__(
            self,
            "name",
            _bounded_scalar_text(
                self.name,
                MAX_CANVAS_RENDERER_NAME,
                label="canvas renderer name",
                parameter="name",
                source=source,
            ),
        )
        object.__setattr__(
            self,
            "origin",
            _bounded_safe_text(
                self.origin,
                _MAX_CANVAS_ORIGIN_BYTES,
                label="canvas renderer origin",
                parameter="origin",
                source=source,
            ),
        )
        if self.paint is not None and not callable(self.paint):
            raise _canvas_argument(
                "canvas renderer paint callback must be callable or None",
                "paint",
                source,
            )
        if self.measure is not None and not callable(self.measure):
            raise _canvas_argument(
                "canvas renderer measure callback must be callable or None",
                "measure",
                source,
            )
        if not isinstance(self.metadata, CanvasRendererMetadata):
            raise _canvas_argument(
                "canvas renderer metadata must be CanvasRendererMetadata",
                "metadata",
                source,
            )
        if type(self.override_existing) is not bool:
            raise _canvas_argument(
                "canvas renderer override flag must be a boolean",
                "override_existing",
                source,
            )


@dataclass(frozen=True, slots=True)
class CanvasRendererRegistrationResult:
    ok: bool = False
    diagnostic: str = ""

    def __post_init__(self) -> None:
        source = "avui.widgets.CanvasRendererRegistrationResult"
        if type(self.ok) is not bool:
            raise _canvas_argument(
                "canvas renderer registration result ok must be a boolean",
                "ok",
                source,
            )
        object.__setattr__(
            self,
            "diagnostic",
            _bounded_safe_text(
                self.diagnostic,
                _MAX_CANVAS_DIAGNOSTIC_BYTES,
                label="canvas renderer registration diagnostic",
                parameter="diagnostic",
                source=source,
            ),
        )


def _valid_semantic_role(value: str) -> bool:
    return (
        bool(value)
        and len(value) <= MAX_CANVAS_RENDERER_NAME
        and all(
            "a" <= character <= "z"
            or character.isascii() and character.isdigit()
            or character == "-"
            for character in value
        )
    )


def _validate_registration(
    registration: CanvasRendererRegistration,
) -> CanvasRendererRegistrationResult:
    if (
        len(registration.name) > MAX_CANVAS_RENDERER_NAME
        or not valid_widget_name(registration.name)
    ):
        return CanvasRendererRegistrationResult(
            False,
            f"canvas.renderer.name: {registration.name!r} is not a stable "
            "lowercase-hyphenated name",
        )
    if registration.paint is None:
        return CanvasRendererRegistrationResult(
            False,
            f"canvas.renderer.paint: {registration.name!r} registers no paint "
            "callback",
        )
    if not registration.origin:
        return CanvasRendererRegistrationResult(
            False,
            f"canvas.renderer.origin: {registration.name!r} must declare an origin",
        )
    metadata = registration.metadata
    if not _valid_semantic_role(metadata.semantic_role):
        return CanvasRendererRegistrationResult(
            False,
            f"canvas.renderer.accessibility: {registration.name!r} must declare "
            "a stable semantic role",
        )
    if (
        len(metadata.accessible_name.encode("utf-8"))
        > MAX_CANVAS_ACCESSIBILITY_BYTES
        or len(metadata.accessible_value.encode("utf-8"))
        > MAX_CANVAS_ACCESSIBILITY_BYTES
    ):
        return CanvasRendererRegistrationResult(
            False,
            f"canvas.renderer.accessibility: {registration.name!r} name/value "
            "metadata exceeds 4096 bytes",
        )
    parts: set[str] = set()
    for part in metadata.style_parts:
        if not valid_widget_name(part):
            return CanvasRendererRegistrationResult(
                False,
                f"canvas.renderer.style-part: {registration.name!r} declares "
                f"invalid part {part!r}",
            )
        if part in parts:
            return CanvasRendererRegistrationResult(
                False,
                f"canvas.renderer.style-part: {registration.name!r} declares "
                f"duplicate part {part!r}",
            )
        parts.add(part)
    return CanvasRendererRegistrationResult(True)


class CanvasRendererRegistry:
    """Deterministic stable-name registry; unknown names never import code."""

    def __init__(self) -> None:
        self._renderers: dict[str, CanvasRendererRegistration] = {}

    def add(
        self, registration: CanvasRendererRegistration
    ) -> CanvasRendererRegistrationResult:
        if not isinstance(registration, CanvasRendererRegistration):
            raise _canvas_argument(
                "canvas renderer registry add requires CanvasRendererRegistration",
                "registration",
                "avui.widgets.CanvasRendererRegistry.add",
            )
        validation = _validate_registration(registration)
        if not validation.ok:
            return validation
        existing = self._renderers.get(registration.name)
        if existing is None and len(self._renderers) >= _MAX_CANVAS_RENDERERS:
            return CanvasRendererRegistrationResult(
                False,
                "canvas.renderer.capacity: registry is full at "
                f"{_MAX_CANVAS_RENDERERS} entries",
            )
        if existing is not None:
            both = (
                f"existing origin {existing.origin!r}, incoming origin "
                f"{registration.origin!r}"
            )
            if not registration.override_existing:
                return CanvasRendererRegistrationResult(
                    False,
                    f"canvas.renderer.duplicate: {registration.name!r} is already "
                    f"registered ({both})",
                )
            self._renderers[registration.name] = registration
            return CanvasRendererRegistrationResult(
                True,
                f"canvas.renderer.override: {registration.name!r} registration "
                f"replaced ({both})",
            )
        self._renderers[registration.name] = registration
        return CanvasRendererRegistrationResult(True)

    def lookup(self, name: str) -> CanvasRendererRegistration | None:
        owned_name = _bounded_scalar_text(
            name,
            MAX_CANVAS_RENDERER_NAME,
            label="canvas renderer lookup name",
            parameter="name",
            source="avui.widgets.CanvasRendererRegistry.lookup",
        )
        return self._renderers.get(owned_name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._renderers))

    @property
    def size(self) -> int:
        return len(self._renderers)

    def __len__(self) -> int:
        return len(self._renderers)


def _chart_renderer(*, bars: bool, ascii_only: bool) -> CanvasRendererRegistration:
    def draw(surface: Painter, context: CanvasRenderContext) -> None:
        width, height = context.size.width, context.size.height
        if width <= 0 or height <= 0:
            return
        visible = context.series[-width:]
        if not visible:
            surface.write_text(Point(), "(no data)"[:width], context.style)
            return
        # Normalize before subtraction to avoid overflow at opposite extremes.
        scale = max(map(abs, visible)) or 1.0
        low, high = min(visible) / scale, max(visible) / scale
        glyphs = ".:-=+*#%" if ascii_only else "▁▂▃▄▅▆▇█"
        plot = context.part_styles["plot"]
        for x, sample in enumerate(visible):
            level = 0.5 if high == low else (sample / scale - low) / (high - low)
            level = min(1.0, max(0.0, level))
            if bars:
                rows = 1 + int(level * (height - 1) + 0.5)
                for y in range(height - rows, height):
                    surface.put(Point(x, y), "#" if ascii_only else "█", 1, plot)
            else:
                surface.put(Point(x, 0), glyphs[int(level * 7 + 0.5)], 1, plot)

    name = "bar-chart" if bars else "sparkline"
    return CanvasRendererRegistration(
        name + ("-ascii" if ascii_only else ""),
        "core",
        draw,
        metadata=CanvasRendererMetadata(
            ("plot",), "chart", "Bar chart" if bars else "Sparkline"
        ),
    )


_CHARTS = CanvasRendererRegistry()
for _bars in (False, True):
    for _ascii_only in (False, True):
        _registration = _CHARTS.add(_chart_renderer(bars=_bars, ascii_only=_ascii_only))
        if not _registration.ok:
            raise _canvas_argument(
                _registration.diagnostic,
                "registration",
                "avui.widgets.CanvasRendererRegistry.add",
            )


def _canvas_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _canvas_argument(
            "CanvasWidget requires a WidgetConfig",
            "config",
            "avui.widgets.CanvasWidget",
        )
    return replace(
        config,
        type_name="Canvas" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "canvas",
    )


def _normalize_renderer(value: str) -> str:
    if value and (
        len(value) > MAX_CANVAS_RENDERER_NAME or not valid_widget_name(value)
    ):
        raise PropertyError(
            "canvas.renderer: expected a stable lowercase-hyphenated registered name"
        )
    return value


class CanvasWidget(DataWidget):
    """Bounded custom drawing surface backed by code or a named renderer."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_canvas_config(config))
        self._registry: CanvasRendererRegistry | None = None
        self._registered_name = ""
        self._resolution_error = ""
        self._code_paint: CanvasPaintCallback | None = None
        self._code_measure: CanvasMeasureCallback | None = None
        self._code_metadata = CanvasRendererMetadata()
        self._renderer = Property(
            self.properties,
            "renderer",
            PropertyDeclaration(
                str,
                "",
                normalize=_normalize_renderer,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._series = Property(
            self.properties,
            "series",
            PropertyDeclaration(
                list,
                [],
                normalize=_normalize_series,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._renderer.add_observer(self._renderer_changed)
        self.set_presentation_state(PresentationState.UNAVAILABLE)

    @property
    def renderer_property(self) -> Property[str]:
        return self._renderer

    @property
    def renderer(self) -> str:
        return self._renderer.get()

    def set_renderer(self, name: str) -> bool:
        return self._renderer.set(name)

    def _renderer_changed(self, _old: str, value: str) -> None:
        if value:
            self._code_paint = None
            self._code_measure = None
            self._code_metadata = CanvasRendererMetadata()
        self._resolve_renderer()

    def set_paint_callback(
        self,
        paint: CanvasPaintCallback | None,
        measure: CanvasMeasureCallback | None = None,
        metadata: CanvasRendererMetadata | None = None,
    ) -> None:
        if paint is not None and not callable(paint):
            raise self._public_argument_failure(
                "set_paint_callback",
                "paint",
                "canvas paint callback must be callable or None",
            )
        if measure is not None and not callable(measure):
            raise self._public_argument_failure(
                "set_paint_callback",
                "measure",
                "canvas measure callback must be callable or None",
            )
        selected_metadata = (
            CanvasRendererMetadata() if metadata is None else metadata
        )
        if not isinstance(selected_metadata, CanvasRendererMetadata):
            raise self._public_argument_failure(
                "set_paint_callback",
                "metadata",
                "canvas callback metadata must be CanvasRendererMetadata",
            )
        if paint is None and measure is not None:
            raise self._public_argument_failure(
                "set_paint_callback",
                "measure",
                "canvas measure callback requires a paint callback",
            )
        if (
            paint is None
            and metadata is not None
            and selected_metadata != CanvasRendererMetadata()
        ):
            raise self._public_argument_failure(
                "set_paint_callback",
                "metadata",
                "canvas callback metadata requires a paint callback",
            )
        if paint is not None:
            validation = _validate_registration(
                CanvasRendererRegistration(
                    "in-code",
                    "code",
                    paint,
                    measure,
                    selected_metadata,
                )
            )
            if not validation.ok:
                raise WidgetError(
                    validation.diagnostic,
                    code="runtime.canvas_renderer_invalid",
                    address=self.address,
                    source="avui.widgets.CanvasWidget.set_paint_callback",
                    context={"widget_id": self.identifier},
                    remediation="Correct the renderer metadata and retry registration.",
                )
        self._code_paint = paint
        self._code_measure = measure
        self._code_metadata = selected_metadata
        self._registered_name = ""
        self._resolution_error = ""
        self._renderer.set("")
        self.set_presentation_state(
            PresentationState.NORMAL
            if self._code_paint is not None
            else PresentationState.UNAVAILABLE
        )
        self.mark_invalidated(InvalidationClass.MEASURE)

    def clear_paint_callback(self) -> None:
        self._code_paint = None
        self._code_measure = None
        self._code_metadata = CanvasRendererMetadata()
        self._resolve_renderer()

    def _active_registration(self) -> CanvasRendererRegistration | None:
        return self._lookup(self._registered_name) if self._registered_name else None

    def _lookup(self, name: str) -> CanvasRendererRegistration | None:
        if self._registry is not None:
            registration = self._registry.lookup(name)
            if registration is not None:
                return registration
        return _CHARTS.lookup(name) if self.tree is not None else None

    def _active_metadata(self) -> CanvasRendererMetadata | None:
        registration = self._active_registration()
        if registration is not None:
            return registration.metadata
        return self._code_metadata if self._code_paint is not None else None

    def _active_paint(self) -> CanvasPaintCallback | None:
        registration = self._active_registration()
        if registration is not None:
            return registration.paint
        return self._code_paint

    def _active_measure(self) -> CanvasMeasureCallback | None:
        registration = self._active_registration()
        if registration is not None and registration.measure is not None:
            return registration.measure
        return self._code_measure

    def _resolve_renderer(self) -> None:
        self._registered_name = ""
        self._resolution_error = ""
        renderer = self.renderer
        if not renderer:
            self.set_presentation_state(
                PresentationState.NORMAL
                if self._code_paint is not None
                else PresentationState.UNAVAILABLE
            )
            return
        registration = self._lookup(renderer)
        if registration is None and self._registry is None:
            self._resolution_error = "renderer registry is unavailable"
            self.set_presentation_state(PresentationState.UNAVAILABLE)
            return
        if registration is None:
            self._resolution_error = f"unknown renderer {renderer!r}"
            self.set_presentation_state(
                PresentationState.ERROR, self._resolution_error
            )
            if self.tree is not None:
                self.tree.diagnose(
                    f"canvas {self.identifier!r}: {self._resolution_error}"
                )
            return
        self._registered_name = renderer
        self.set_presentation_state(PresentationState.NORMAL)

    @property
    def style_parts(self) -> Sequence[str]:
        metadata = self._active_metadata()
        return () if metadata is None else metadata.style_parts

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        measure = self._active_measure()
        return available if measure is None else measure(available)

    def paint_content(self, painter: Painter) -> None:
        paint = self._active_paint()
        content = self.content_rect
        if paint is None or content.empty:
            return
        surface = painter.local_painter(content)
        metadata = self._active_metadata()
        part_styles = (
            {}
            if metadata is None
            else {part: self.resolved_part_style(part) for part in metadata.style_parts}
        )
        paint(
            surface,
            CanvasRenderContext(
                content.size, self.resolved_style(), part_styles, tuple(self._series.get())
            ),
        )
        painter.absorb_dropped(surface.dropped_writes)

    def on_mount(self) -> None:
        self._registry = (
            None if self.tree is None else self.tree.canvas_renderer_registry
        )
        self._resolve_renderer()

    def _detach_runtime_callbacks(self) -> None:
        self._registered_name = ""
        self._resolution_error = ""
        self._registry = None
        self._code_paint = None
        self._code_measure = None
        self._code_metadata = CanvasRendererMetadata()

    def on_unmount(self) -> None:
        self._detach_runtime_callbacks()
        super().on_unmount()

    def on_dispose(self) -> None:
        self._detach_runtime_callbacks()
        super().on_dispose()

    def inspect(self) -> dict[str, object]:
        result = super().inspect()
        registration = self._active_registration()
        metadata = self._active_metadata()
        result["renderer"] = self.renderer
        result["renderer_source"] = (
            "registered"
            if registration is not None
            else "code"
            if self._code_paint is not None
            else "none"
            if not self.renderer
            else "unresolved"
        )
        result["has_measure_callback"] = self._active_measure() is not None
        if registration is not None:
            result["renderer_origin"] = registration.origin
        if self._resolution_error:
            result["renderer_error"] = self._resolution_error
        result["accessibility"] = {
            "role": "img" if metadata is None else metadata.semantic_role,
            "name": self.identifier
            if metadata is None or not metadata.accessible_name
            else metadata.accessible_name,
            "value": "" if metadata is None else metadata.accessible_value,
        }
        return result


__all__ = [
    "MAX_CANVAS_ACCESSIBILITY_BYTES",
    "MAX_CANVAS_RENDERER_NAME",
    "CanvasMeasureCallback",
    "CanvasPaintCallback",
    "CanvasRenderContext",
    "CanvasRendererMetadata",
    "CanvasRendererRegistration",
    "CanvasRendererRegistrationResult",
    "CanvasRendererRegistry",
    "CanvasWidget",
]

"""Native Canvas widget and typed renderer registry (AVUI-WID-026/032/034/035)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from avui.core import Size
from avui.layout import LayoutContext
from avui.render import Painter, Style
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


@dataclass(frozen=True, slots=True)
class CanvasRenderContext:
    """Immutable style and geometry state exposed to a Canvas renderer."""

    size: Size
    style: Style
    part_styles: Mapping[str, Style] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.size, Size) or not isinstance(self.style, Style):
            raise TypeError("canvas render context requires Size and Style values")
        if not isinstance(self.part_styles, Mapping) or any(
            not isinstance(name, str) or not isinstance(style, Style)
            for name, style in self.part_styles.items()
        ):
            raise TypeError("canvas render context part styles must map names to Style")
        object.__setattr__(
            self, "part_styles", MappingProxyType(dict(self.part_styles))
        )


CanvasPaintCallback = Callable[[Painter, CanvasRenderContext], None]
CanvasMeasureCallback = Callable[[Size], Size]


@dataclass(frozen=True, slots=True)
class CanvasRendererMetadata:
    style_parts: Sequence[str] = field(default_factory=tuple)
    semantic_role: str = "img"
    accessible_name: str = ""
    accessible_value: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.style_parts, (str, bytes)) or any(
            not isinstance(part, str) for part in self.style_parts
        ):
            raise TypeError("canvas renderer style parts must be a sequence of strings")
        for name in ("semantic_role", "accessible_name", "accessible_value"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"canvas renderer {name} must be a string")
        object.__setattr__(self, "style_parts", tuple(self.style_parts))


@dataclass(frozen=True, slots=True)
class CanvasRendererRegistration:
    name: str
    origin: str
    paint: CanvasPaintCallback | None = None
    measure: CanvasMeasureCallback | None = None
    metadata: CanvasRendererMetadata = field(default_factory=CanvasRendererMetadata)
    override_existing: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not isinstance(self.origin, str):
            raise TypeError("canvas renderer name and origin must be strings")
        if self.paint is not None and not callable(self.paint):
            raise TypeError("canvas renderer paint callback must be callable or None")
        if self.measure is not None and not callable(self.measure):
            raise TypeError("canvas renderer measure callback must be callable or None")
        if not isinstance(self.metadata, CanvasRendererMetadata):
            raise TypeError("canvas renderer metadata must be CanvasRendererMetadata")
        if type(self.override_existing) is not bool:
            raise TypeError("canvas renderer override flag must be a boolean")


@dataclass(frozen=True, slots=True)
class CanvasRendererRegistrationResult:
    ok: bool = False
    diagnostic: str = ""

    def __post_init__(self) -> None:
        if type(self.ok) is not bool or not isinstance(self.diagnostic, str):
            raise TypeError(
                "canvas renderer registration result requires bool and string values"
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
            raise TypeError(
                "canvas renderer registry add requires CanvasRendererRegistration"
            )
        validation = _validate_registration(registration)
        if not validation.ok:
            return validation
        existing = self._renderers.get(registration.name)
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
        if not isinstance(name, str):
            raise TypeError("canvas renderer lookup name must be a string")
        return self._renderers.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._renderers))

    @property
    def size(self) -> int:
        return len(self._renderers)

    def __len__(self) -> int:
        return len(self._renderers)


def _canvas_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise TypeError("CanvasWidget requires a WidgetConfig")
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
            raise TypeError("canvas paint callback must be callable or None")
        if measure is not None and not callable(measure):
            raise TypeError("canvas measure callback must be callable or None")
        selected_metadata = metadata or CanvasRendererMetadata()
        if not isinstance(selected_metadata, CanvasRendererMetadata):
            raise TypeError("canvas callback metadata must be CanvasRendererMetadata")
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
                raise WidgetError(validation.diagnostic)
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
        if not self._registered_name or self._registry is None:
            return None
        return self._registry.lookup(self._registered_name)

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
        if self._registry is None:
            self._resolution_error = "renderer registry is unavailable"
            self.set_presentation_state(PresentationState.UNAVAILABLE)
            return
        registration = self._registry.lookup(renderer)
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
            CanvasRenderContext(content.size, self.resolved_style(), part_styles),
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

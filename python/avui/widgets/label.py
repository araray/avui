"""Native Label/Text baseline widget (AVUI-WID-012)."""

from __future__ import annotations

from dataclasses import replace
from enum import Enum
import math
import weakref

from avui.core import Point, Size
from avui.errors import ArgumentError
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Painter
from avui.runtime import Scheduler
from avui.widget import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
    PropertyError,
    Widget,
    WidgetConfig,
    WidgetError,
)

from .text import (
    ELLIPSIS,
    cell_window,
    display_width,
    ellipsize,
    first_line,
    truncate_graphemes,
)


class LabelAlign(str, Enum):
    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"


class MarqueeMode(str, Enum):
    LOOP = "loop"
    BOUNCE = "bounce"


_SOURCE = "avui.widgets.label"


def _label_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
    )


def _one_of(value: str, choices: frozenset[str], property_name: str) -> str:
    if value not in choices:
        raise PropertyError(f"label.{property_name}: unknown value {value!r}")
    return value


def _nonnegative(value: int, property_name: str) -> int:
    if value < 0:
        raise PropertyError(f"label.{property_name}: negative bound")
    return value


def _positive_finite(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise PropertyError("label.marquee_speed: must be > 0 and finite")
    return value


def _label_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _label_argument(
            "Label requires a WidgetConfig", "config", f"{_SOURCE}._label_config"
        )
    if config.type_name == "Widget":
        return replace(config, type_name="Label")
    return config


class Label(Widget):
    """Non-editable, grapheme-safe text with an optional bounded marquee."""

    def __init__(
        self,
        config: WidgetConfig | str | None = None,
        *,
        id: str | None = None,
    ) -> None:
        initial_text = ""
        if isinstance(config, WidgetConfig):
            if id is not None:
                raise WidgetError(
                    "label.construction: config cannot be combined with id"
                )
            super().__init__(_label_config(config))
        else:
            if config is not None and not isinstance(config, str):
                raise _label_argument(
                    "Label requires text, a WidgetConfig, or None",
                    "config",
                    f"{_SOURCE}.Label.__init__",
                )
            initial_text = config or ""
            super().__init__(id=id, type_name="Label")
        host = self.properties
        self._text = Property(
            host,
            "text",
            PropertyDeclaration(
                str,
                "",
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._align = Property(
            host,
            "align",
            PropertyDeclaration(
                str,
                LabelAlign.LEFT.value,
                normalize=lambda value: _one_of(
                    value, frozenset(item.value for item in LabelAlign), "align"
                ),
                config_eligible=True,
            ),
        )
        self._ellipsis = Property(
            host,
            "ellipsis",
            PropertyDeclaration(
                str,
                EllipsisPlacement.END.value,
                normalize=lambda value: _one_of(
                    value,
                    frozenset(
                        item.value for item in EllipsisPlacement
                    ) | frozenset({"none"}),
                    "ellipsis",
                ),
                config_eligible=True,
            ),
        )
        self._max_length = Property(
            host,
            "max_length",
            PropertyDeclaration(
                int,
                0,
                normalize=lambda value: _nonnegative(value, "max_length"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._selectable = Property(
            host,
            "selectable",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._marquee = Property(
            host,
            "marquee",
            PropertyDeclaration(bool, False, config_eligible=True),
        )
        self._marquee_speed = Property(
            host,
            "marquee_speed",
            PropertyDeclaration(
                float,
                5.0,
                normalize=_positive_finite,
                config_eligible=True,
            ),
        )
        self._marquee_gap = Property(
            host,
            "marquee_gap",
            PropertyDeclaration(
                int,
                2,
                normalize=lambda value: _nonnegative(value, "marquee_gap"),
                config_eligible=True,
            ),
        )
        self._marquee_mode = Property(
            host,
            "marquee_mode",
            PropertyDeclaration(
                str,
                MarqueeMode.LOOP.value,
                normalize=lambda value: _one_of(
                    value,
                    frozenset(item.value for item in MarqueeMode),
                    "marquee_mode",
                ),
                config_eligible=True,
            ),
        )

        self._marquee_timer = 0
        self._marquee_scheduler: Scheduler | None = None
        self._marquee_offset = 0
        self._marquee_forward = True
        self._suspended = False
        if initial_text:
            self._text.set(initial_text)

        self._selectable.add_observer(self._sync_selectable)
        self._marquee.add_observer(self._reset_marquee)
        self._marquee_speed.add_observer(self._reset_marquee)
        self._marquee_mode.add_observer(self._reset_marquee)

    @property
    def text_property(self) -> Property[str]:
        return self._text

    @property
    def text(self) -> str:
        return self._text.get()

    def set_text(self, value: str) -> bool:
        return self._text.set(value)

    @property
    def align(self) -> LabelAlign:
        return LabelAlign(self._align.get())

    def set_align(self, value: LabelAlign) -> bool:
        if not isinstance(value, LabelAlign):
            raise _label_argument(
                "label alignment must be a LabelAlign",
                "value",
                f"{_SOURCE}.Label.set_align",
            )
        return self._align.set(value.value)

    @property
    def ellipsis(self) -> EllipsisPlacement:
        value = self._ellipsis.get()
        return EllipsisPlacement.END if value == "none" else EllipsisPlacement(value)

    @property
    def ellipsis_enabled(self) -> bool:
        return self._ellipsis.get() != "none"

    def set_ellipsis(self, value: EllipsisPlacement | None) -> bool:
        if value is not None and not isinstance(value, EllipsisPlacement):
            raise _label_argument(
                "label ellipsis must be an EllipsisPlacement or None",
                "value",
                f"{_SOURCE}.Label.set_ellipsis",
            )
        return self._ellipsis.set("none" if value is None else value.value)

    @property
    def max_length(self) -> int:
        return self._max_length.get()

    def set_max_length(self, value: int) -> bool:
        return self._max_length.set(value)

    @property
    def selectable(self) -> bool:
        return self._selectable.get()

    def set_selectable(self, value: bool) -> bool:
        return self._selectable.set(value)

    @property
    def marquee(self) -> bool:
        return self._marquee.get()

    def set_marquee(self, value: bool) -> bool:
        return self._marquee.set(value)

    @property
    def marquee_speed(self) -> float:
        return self._marquee_speed.get()

    def set_marquee_speed(self, value: int | float) -> bool:
        if type(value) not in {int, float}:
            raise _label_argument(
                "label marquee speed must be a number",
                "value",
                f"{_SOURCE}.Label.set_marquee_speed",
            )
        return self._marquee_speed.set(float(value))

    @property
    def marquee_gap(self) -> int:
        return self._marquee_gap.get()

    def set_marquee_gap(self, value: int) -> bool:
        return self._marquee_gap.set(value)

    @property
    def marquee_mode(self) -> MarqueeMode:
        return MarqueeMode(self._marquee_mode.get())

    def set_marquee_mode(self, value: MarqueeMode) -> bool:
        if not isinstance(value, MarqueeMode):
            raise _label_argument(
                "label marquee mode must be a MarqueeMode",
                "value",
                f"{_SOURCE}.Label.set_marquee_mode",
            )
        return self._marquee_mode.set(value.value)

    @property
    def marquee_armed(self) -> bool:
        return self._marquee_timer != 0

    @property
    def marquee_offset(self) -> int:
        return self._marquee_offset

    @property
    def marquee_interval_ms(self) -> int:
        ticks = math.ceil(self.marquee_speed)
        return max(1, 1000 // max(1, ticks))

    def display_text(self) -> str:
        line, truncated = first_line(self.text)
        line = truncate_graphemes(line, self.max_length)
        return line + (ELLIPSIS if truncated else "")

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        return Size(
            min(display_width(self.display_text()), available.width),
            1 if available.height > 0 else 0,
        )

    def _reset_marquee(self, _old: object, _new: object) -> None:
        self._marquee_offset = 0
        self._marquee_forward = True
        self._cancel_marquee_timer()
        self._update_marquee_timer()

    def _sync_selectable(self, _old: bool, value: bool) -> None:
        self.set_focusable(value)

    def _update_marquee_timer(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        wanted = (
            self.mounted
            and not self._suspended
            and self.marquee
            and scheduler is not None
            and not scheduler.reduced_motion
        )
        if wanted and not self.marquee_armed:
            assert scheduler is not None
            reference = weakref.ref(self)

            def tick() -> None:
                owner = reference()
                if owner is not None:
                    owner._marquee_tick()

            self._marquee_scheduler = scheduler
            self._marquee_timer = scheduler.call_every(
                self.marquee_interval_ms,
                tick,
                self.widget_scope,
            )
        elif not wanted:
            self._cancel_marquee_timer()

    def _cancel_marquee_timer(self) -> None:
        scheduler, self._marquee_scheduler = self._marquee_scheduler, None
        timer, self._marquee_timer = self._marquee_timer, 0
        if timer and scheduler is not None:
            scheduler.cancel(timer)

    def _marquee_tick(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        if not self.mounted or scheduler is None:
            return
        if scheduler.reduced_motion:
            self._update_marquee_timer()
            self.mark_content_paint_invalidated()
            return
        width = self.content_rect.size.width
        text_cells = display_width(self.display_text())
        if text_cells <= width:
            return
        if self.marquee_mode is MarqueeMode.LOOP:
            cycle = text_cells + self.marquee_gap
            self._marquee_offset = (self._marquee_offset + 1) % cycle
        else:
            maximum = text_cells - width
            if self._marquee_forward:
                self._marquee_offset += 1
                if self._marquee_offset >= maximum:
                    self._marquee_offset = maximum
                    self._marquee_forward = False
            elif self._marquee_offset == 0:
                self._marquee_forward = True
            else:
                self._marquee_offset -= 1
        self.mark_content_paint_invalidated()

    def on_mount(self) -> None:
        self._update_marquee_timer()

    def on_suspend(self) -> None:
        self._suspended = True
        self._update_marquee_timer()

    def on_resume(self) -> None:
        self._suspended = False
        self._update_marquee_timer()

    def on_reduced_motion_changed(self, enabled: bool) -> None:
        del enabled
        self._update_marquee_timer()

    def on_unmount(self) -> None:
        self._cancel_marquee_timer()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._cancel_marquee_timer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("label disposal failed", errors)

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        width = content.size.width
        if width <= 0 or content.size.height <= 0:
            return
        display = self.display_text()
        if not display:
            return
        text_cells = display_width(display)
        scheduler = self.tree.scheduler if self.tree is not None else None
        reduced_motion = scheduler is not None and scheduler.reduced_motion
        if self.marquee and not reduced_motion and text_cells > width:
            if self.marquee_mode is MarqueeMode.LOOP:
                cycle = text_cells + self.marquee_gap
                offset = self._marquee_offset % cycle
                head = min(width, cycle - offset)
                rendered = cell_window(display, offset, head)
                if head < width:
                    rendered += cell_window(display, 0, width - head)
            else:
                rendered = cell_window(
                    display,
                    min(self._marquee_offset, text_cells - width),
                    width,
                )
        else:
            placement: EllipsisPlacement | None
            if self.marquee and reduced_motion:
                placement = EllipsisPlacement.END
            else:
                placement = self.ellipsis if self.ellipsis_enabled else None
            rendered = ellipsize(display, width, placement)

        rendered_cells = display_width(rendered)
        x = content.origin.x
        if rendered_cells < width:
            if self.align is LabelAlign.CENTER:
                x += (width - rendered_cells) // 2
            elif self.align is LabelAlign.RIGHT:
                x += width - rendered_cells
        painter.write_text(
            Point(x, content.origin.y), rendered, self.resolved_style()
        )

    def inspect(self) -> dict[str, object]:
        output = super().inspect()
        output["accessible_name"] = self.text
        output["label"] = {
            "align": self.align.value,
            "ellipsis": self._ellipsis.get(),
            "max_length": self.max_length,
            "selectable": self.selectable,
            "marquee": self.marquee,
            "marquee_speed": self.marquee_speed,
            "marquee_gap": self.marquee_gap,
            "marquee_mode": self.marquee_mode.value,
            "marquee_armed": self.marquee_armed,
        }
        return output


__all__ = ["Label", "LabelAlign", "MarqueeMode"]

"""Native ProgressBar data widget (AVUI-WID-016)."""

from __future__ import annotations

from dataclasses import replace
from enum import Enum
import math
import weakref

from avui.core import Point, Size
from avui.data import json_display
from avui.errors import ArgumentError
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Painter
from avui.runtime import Scheduler
from avui.style import GlyphSet
from avui.widget import (
    DataWidget,
    InvalidationClass,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    PropertyTransaction,
    WidgetConfig,
)

from .text import display_width, ellipsize


class ProgressClampPolicy(str, Enum):
    CLAMP = "clamp"
    ERROR = "error"


class ProgressOrientation(str, Enum):
    HORIZONTAL = "horizontal"


_SOURCE = "avui.widgets.progress_bar"


def _progress_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
    )


def _finite(value: float, property_name: str) -> float:
    if not math.isfinite(value):
        raise PropertyError(
            f"progress-bar.{property_name}: expected a finite number"
        )
    return value


def _number(value: int | float, property_name: str) -> float:
    if type(value) not in {int, float}:
        raise _progress_argument(
            f"progress-bar.{property_name} must be a number",
            property_name,
            f"{_SOURCE}._number",
        )
    return float(value)


_SAMPLE_RING_SIZE = 64
_MAX_DETAIL_FIELDS = 4


def _speed_from_samples(samples: list[tuple[int, float]]) -> float:
    if len(samples) < 2:
        return 0.0
    first_stamp, first_value = samples[0]
    last_stamp, last_value = samples[-1]
    span_ms = float(last_stamp - first_stamp)
    if span_ms <= 0.0:
        return 0.0
    return (last_value - first_value) / span_ms


def _eta_ms_from(
    value: float, maximum: float, speed: float, indeterminate: bool
) -> float | None:
    if indeterminate or value >= maximum or speed <= 0.0:
        return None
    return (maximum - value) / speed


def _progress_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _progress_argument(
            "ProgressBar requires a WidgetConfig", "config", f"{_SOURCE}._progress_config"
        )
    return replace(
        config,
        type_name="ProgressBar" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "progressbar",
        focusable=False,
        activation_command="",
    )


class ProgressBar(DataWidget):
    """Determinate or scheduler-animated progress with textual semantics."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_progress_config(config))
        self._clamp_policy_value = ProgressClampPolicy.CLAMP
        host = self.properties
        self._minimum = Property(
            host,
            "min",
            PropertyDeclaration(
                float,
                0.0,
                normalize=self._normalize_minimum,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._maximum = Property(
            host,
            "max",
            PropertyDeclaration(
                float,
                100.0,
                normalize=self._normalize_maximum,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._clamp_policy = Property(
            host,
            "clamp_policy",
            PropertyDeclaration(
                str,
                ProgressClampPolicy.CLAMP.value,
                normalize=self._normalize_clamp_policy,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._value = Property(
            host,
            "value",
            PropertyDeclaration(
                float,
                0.0,
                normalize=self._normalize_value,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._indeterminate = Property(
            host,
            "indeterminate",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._label = Property(
            host,
            "label",
            PropertyDeclaration(
                str,
                "",
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._formatter = Property(
            host,
            "formatter",
            PropertyDeclaration(
                str,
                "",
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._detail_fields = Property(
            host,
            "detail_fields",
            PropertyDeclaration(
                list,
                [],
                normalize=self._normalize_detail_fields,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._orientation = Property(
            host,
            "orientation",
            PropertyDeclaration(
                str,
                ProgressOrientation.HORIZONTAL.value,
                normalize=self._normalize_orientation,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )

        self._suspended = False
        self._animation_phase = 0
        self._animation_scheduler: Scheduler | None = None
        self._animation_timer = 0
        self._sample_ring: list[tuple[int, float]] = []
        self._samples_evicted = 0
        self._progress_start_ms: int | None = None

        self.declare_interaction_dimension(
            "indeterminate", ("determinate", "indeterminate"), "determinate"
        )
        self._minimum.add_observer(self._reconcile_after_range_change)
        self._maximum.add_observer(self._reconcile_after_range_change)
        self._clamp_policy.add_observer(self._sync_clamp_policy)
        self._indeterminate.add_observer(self._sync_indeterminate)

    def _normalize_minimum(self, value: float) -> float:
        value = _finite(value, "min")
        if value > self._maximum.get():
            raise PropertyError("progress-bar.min: min must not exceed max")
        if (
            self._clamp_policy_value is ProgressClampPolicy.ERROR
            and self._value.get() < value
        ):
            raise PropertyError(
                "progress-bar.min: current value would be out of range"
            )
        return value

    def _normalize_maximum(self, value: float) -> float:
        value = _finite(value, "max")
        if value < self._minimum.get():
            raise PropertyError("progress-bar.max: max must not be below min")
        if (
            self._clamp_policy_value is ProgressClampPolicy.ERROR
            and self._value.get() > value
        ):
            raise PropertyError(
                "progress-bar.max: current value would be out of range"
            )
        return value

    @staticmethod
    def _normalize_clamp_policy(value: str) -> str:
        if value not in {item.value for item in ProgressClampPolicy}:
            raise PropertyError(
                "progress-bar.clamp_policy: expected clamp or error"
            )
        return value

    @staticmethod
    def _normalize_orientation(value: str) -> str:
        if value != ProgressOrientation.HORIZONTAL.value:
            raise PropertyError(
                "progress-bar.orientation: only horizontal is available in core-1.0"
            )
        return value

    @staticmethod
    def _normalize_detail_fields(value: list[str]) -> list[str]:
        if not isinstance(value, list):
            raise PropertyError(
                "progress-bar.detail_fields: expected a list of transform names"
            )
        if len(value) > _MAX_DETAIL_FIELDS:
            raise PropertyError(
                "progress-bar.detail_fields: at most "
                f"{_MAX_DETAIL_FIELDS} fields are allowed"
            )
        for item in value:
            if not isinstance(item, str) or not item:
                raise PropertyError(
                    "progress-bar.detail_fields: expected non-empty "
                    "transform names"
                )
        return list(value)

    def _normalize_value(self, value: float) -> float:
        value = _finite(value, "value")
        if self.minimum <= value <= self.maximum:
            return value
        if self._clamp_policy_value is ProgressClampPolicy.ERROR:
            raise PropertyError(
                f"progress-bar.value: value {self.compact_number(value)} is "
                f"outside [{self.compact_number(self.minimum)}, "
                f"{self.compact_number(self.maximum)}]"
            )
        return min(max(value, self.minimum), self.maximum)

    @property
    def min_property(self) -> Property[float]:
        return self._minimum

    @property
    def max_property(self) -> Property[float]:
        return self._maximum

    @property
    def value_property(self) -> Property[float]:
        return self._value

    @property
    def indeterminate_property(self) -> Property[bool]:
        return self._indeterminate

    @property
    def label_property(self) -> Property[str]:
        return self._label

    @property
    def formatter_property(self) -> Property[str]:
        return self._formatter

    @property
    def detail_fields_property(self) -> Property[list[str]]:
        return self._detail_fields

    @property
    def clamp_policy_property(self) -> Property[str]:
        return self._clamp_policy

    @property
    def orientation_property(self) -> Property[str]:
        return self._orientation

    @property
    def minimum(self) -> float:
        return self._minimum.get()

    @property
    def maximum(self) -> float:
        return self._maximum.get()

    @property
    def value(self) -> float:
        return self._value.get()

    def set_min(self, value: int | float) -> bool:
        return self._minimum.set(_number(value, "min"))

    def set_max(self, value: int | float) -> bool:
        return self._maximum.set(_number(value, "max"))

    def set_value(self, value: int | float) -> bool:
        committed = self._value.set(_number(value, "value"))
        if committed:
            self._record_sample()
        return committed

    def set_range(self, minimum: int | float, maximum: int | float) -> None:
        minimum = _number(minimum, "min")
        maximum = _number(maximum, "max")
        _finite(minimum, "min")
        _finite(maximum, "max")
        if minimum > maximum:
            raise PropertyError("progress-bar.range: min must not exceed max")
        if self.clamp_policy is ProgressClampPolicy.ERROR and not (
            minimum <= self.value <= maximum
        ):
            raise PropertyError(
                "progress-bar.range: current value would be out of range"
            )
        with PropertyTransaction(self.properties):
            if minimum > self.maximum:
                self._maximum.set(maximum)
                self._minimum.set(minimum)
            else:
                self._minimum.set(minimum)
                self._maximum.set(maximum)

    @property
    def indeterminate(self) -> bool:
        return self._indeterminate.get()

    def set_indeterminate(self, value: bool) -> bool:
        return self._indeterminate.set(value)

    @property
    def label(self) -> str:
        return self._label.get()

    def set_label(self, value: str) -> bool:
        return self._label.set(value)

    @property
    def formatter(self) -> str:
        return self._formatter.get()

    def set_formatter(self, value: str) -> bool:
        return self._formatter.set(value)

    @property
    def detail_fields(self) -> list[str]:
        return list(self._detail_fields.get())

    def set_detail_fields(self, value: list[str]) -> bool:
        return self._detail_fields.set(value)

    @property
    def clamp_policy(self) -> ProgressClampPolicy:
        return self._clamp_policy_value

    def set_clamp_policy(self, value: ProgressClampPolicy) -> bool:
        if not isinstance(value, ProgressClampPolicy):
            raise _progress_argument(
                "progress clamp policy must be a ProgressClampPolicy",
                "value",
                f"{_SOURCE}.ProgressBar.set_clamp_policy",
            )
        return self._clamp_policy.set(value.value)

    @property
    def orientation(self) -> ProgressOrientation:
        return ProgressOrientation.HORIZONTAL

    @property
    def animation_phase(self) -> int:
        return self._animation_phase

    @property
    def animation_armed(self) -> bool:
        return self._animation_timer != 0

    @property
    def style_parts(self) -> tuple[str, ...]:
        return ("fill", "track", "label")

    def _clock_now_ms(self) -> int | None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        return scheduler.now_ms if scheduler is not None else None

    def _record_sample(self) -> None:
        stamp = self._clock_now_ms()
        if stamp is None:
            return
        self._sample_ring.append((stamp, self.value))
        if len(self._sample_ring) > _SAMPLE_RING_SIZE:
            self._sample_ring.pop(0)
            self._samples_evicted += 1

    def _reset_progress_history(self) -> None:
        self._sample_ring = []
        self._progress_start_ms = self._clock_now_ms()

    def _reconcile_after_range_change(self, _old: float, _new: float) -> None:
        self._reset_progress_history()
        self._value.set(self._value.get())

    def _sync_clamp_policy(self, _old: str, value: str) -> None:
        self._clamp_policy_value = ProgressClampPolicy(value)
        self._value.set(self._value.get())

    def _sync_indeterminate(self, _old: bool, value: bool) -> None:
        self.set_interaction(
            "indeterminate", "indeterminate" if value else "determinate"
        )
        self._animation_phase = 0
        self._update_animation_timer()

    @staticmethod
    def compact_number(value: float) -> str:
        return format(value, ".12g")

    def _formatted_value(self) -> tuple[str, str | None]:
        if not self.formatter:
            return self.compact_number(self.value), None
        transforms = (
            self.tree.transform_registry if self.tree is not None else None
        )
        if transforms is None:
            return (
                "(format error)",
                f"formatter {self.formatter!r} has no transform registry",
            )
        result = transforms.apply(self.formatter, self.value)
        if not result.ok:
            return "(format error)", result.error
        try:
            return json_display(result.value), None
        except (TypeError, ValueError) as error:
            return "(format error)", f"transform.value: {error}"

    def formatted_value(self) -> str:
        return self._formatted_value()[0]

    def progress_record(self) -> dict[str, object]:
        speed = _speed_from_samples(self._sample_ring)
        value = self.value
        maximum = self.maximum
        indeterminate = self.indeterminate
        start = self._progress_start_ms
        now = self._clock_now_ms()
        if start is None or now is None:
            elapsed_ms = 0.0
        else:
            elapsed_ms = max(0.0, float(now - start))
        return {
            "value": value,
            "minimum": self.minimum,
            "maximum": maximum,
            "indeterminate": indeterminate,
            "elapsed_ms": elapsed_ms,
            "speed": speed,
            "eta_ms": _eta_ms_from(value, maximum, speed, indeterminate),
        }

    def _detail_status(self) -> tuple[str, list[str] | None]:
        fields = self._detail_fields.get()
        if not fields or self.indeterminate:
            return "", None
        transforms = (
            self.tree.transform_registry if self.tree is not None else None
        )
        record = self.progress_record()
        segments: list[str] = []
        errors: list[str] = []
        for name in fields:
            if transforms is None:
                segments.append("(format error)")
                errors.append(f"detail field {name!r} has no transform registry")
                continue
            result = transforms.apply(name, record)
            if not result.ok:
                segments.append("(format error)")
                errors.append(result.error)
                continue
            try:
                segments.append(json_display(result.value))
            except (TypeError, ValueError) as error:
                segments.append("(format error)")
                errors.append(f"transform.value: {error}")
        return " ".join(segments), errors or None

    def accessible_value_text(self) -> str:
        if self.indeterminate:
            return (f"{self.label}: " if self.label else "") + "working"
        prefix = f"{self.label}: " if self.label else ""
        return (
            f"{prefix}{self.formatted_value()} (range "
            f"{self.compact_number(self.minimum)} to "
            f"{self.compact_number(self.maximum)})"
        )

    def _visual_text(self, reduced_motion: bool) -> str:
        if self.indeterminate:
            if not reduced_motion:
                return self.label
            return (f"{self.label} " if self.label else "") + "working…"
        detail, _detail_errors = self._detail_status()
        value = detail if detail else self.formatted_value()
        return f"{self.label} {value}" if self.label else value

    def _reduced_motion(self) -> bool:
        scheduler = self.tree.scheduler if self.tree is not None else None
        return scheduler is not None and scheduler.reduced_motion

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        return Size(
            min(display_width(self._visual_text(self._reduced_motion())), available.width),
            1 if available.height > 0 else 0,
        )

    def paint_content(self, painter: Painter) -> None:
        content = self.content_rect
        width = content.size.width
        if width <= 0 or content.size.height <= 0:
            return
        glyphs = GlyphSet.ascii()
        if self.tree is not None and self.tree.style_engine is not None:
            glyphs = self.tree.style_engine.glyphs()
        track_style = self.resolved_part_style("track")
        fill_style = self.resolved_part_style("fill")
        for offset in range(width):
            painter.write_text(
                Point(content.origin.x + offset, content.origin.y),
                glyphs.progress_track,
                track_style,
            )

        reduced_motion = self._reduced_motion()
        if self.indeterminate:
            offset = 0 if reduced_motion else self._animation_phase % width
            painter.write_text(
                Point(content.origin.x + offset, content.origin.y),
                glyphs.busy_mark,
                fill_style,
            )
        elif self.maximum > self.minimum:
            ratio = (self.value - self.minimum) / (self.maximum - self.minimum)
            filled = math.floor(ratio * width)
            for offset in range(filled):
                painter.write_text(
                    Point(content.origin.x + offset, content.origin.y),
                    glyphs.progress_fill,
                    fill_style,
                )

        text = ellipsize(
            self._visual_text(reduced_motion), width, EllipsisPlacement.END
        )
        x = content.origin.x + max(0, (width - display_width(text)) // 2)
        painter.write_text(
            Point(x, content.origin.y), text, self.resolved_part_style("label")
        )

    def _update_animation_timer(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        wanted = (
            self.mounted
            and not self._suspended
            and self.indeterminate
            and self.presentation_state is PresentationState.NORMAL
            and scheduler is not None
            and not scheduler.reduced_motion
        )
        if wanted and not self.animation_armed:
            assert scheduler is not None
            reference = weakref.ref(self)

            def tick() -> None:
                owner = reference()
                if owner is not None:
                    owner._animation_tick()

            self._animation_scheduler = scheduler
            self._animation_timer = scheduler.call_every(
                100, tick, self.widget_scope
            )
        elif not wanted:
            self._cancel_animation_timer()

    def _cancel_animation_timer(self) -> None:
        scheduler, self._animation_scheduler = self._animation_scheduler, None
        timer, self._animation_timer = self._animation_timer, 0
        if timer and scheduler is not None:
            scheduler.cancel(timer)

    def _animation_tick(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        if not self.mounted or scheduler is None:
            return
        if scheduler.reduced_motion:
            self._update_animation_timer()
            self.mark_content_paint_invalidated()
            return
        width = max(1, self.content_rect.size.width)
        self._animation_phase = (self._animation_phase + 1) % width
        self.mark_content_paint_invalidated()

    def on_mount(self) -> None:
        self._progress_start_ms = self._clock_now_ms()
        self._update_animation_timer()

    def on_suspend(self) -> None:
        self._suspended = True
        self._update_animation_timer()

    def on_resume(self) -> None:
        self._suspended = False
        self._update_animation_timer()

    def on_reduced_motion_changed(self, enabled: bool) -> None:
        del enabled
        self._update_animation_timer()

    def on_unmount(self) -> None:
        self._cancel_animation_timer()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._cancel_animation_timer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("progress bar disposal failed", errors)

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        del state
        self._update_animation_timer()

    def inspect(self) -> dict[str, object]:
        output = super().inspect()
        formatted, error = self._formatted_value()
        output["accessibility"] = {
            "role": "progressbar",
            "value_text": self.accessible_value_text(),
        }
        output["progress_bar"] = {
            "min": self.minimum,
            "max": self.maximum,
            "value": self.value,
            "indeterminate": self.indeterminate,
            "label": self.label,
            "formatter": self.formatter,
            "formatted_value": formatted,
            "formatter_error": error,
            "detail_fields": self.detail_fields,
            "detail_errors": self._detail_status()[1],
            "sample_count": len(self._sample_ring),
            "samples_evicted": self._samples_evicted,
            "clamp_policy": self.clamp_policy.value,
            "orientation": self.orientation.value,
            "animation_phase": self.animation_phase,
        }
        return output


__all__ = ["ProgressBar", "ProgressClampPolicy", "ProgressOrientation"]

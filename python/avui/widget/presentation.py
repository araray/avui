"""Data-widget presentation states (AVUI-WID-007...010)."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import TYPE_CHECKING
import weakref

from avui.core import Availability, Rect
from avui.render import Painter, Style

if TYPE_CHECKING:
    from avui.runtime import Scheduler
    from avui.widgets.spinner_catalog import SpinnerRegistry

from .property import InvalidationClass, Property, PropertyDeclaration, PropertyError
from .widget import Widget, WidgetConfig

EMPTY_PLACEHOLDER = "(empty)"
LOADING_PLACEHOLDER = "loading…"
STALE_MARKER = "(stale)"
DEGRADED_MARKER = "(degraded)"
ERROR_MARKER = "(error)"
UNAVAILABLE_MARKER = "(unavailable)"
DENIED_MARKER = "(denied)"

# Spinner tick cadence for animated LOADING placeholders (file 16 §16.3:
# the shipped reference shape, matching ProgressBar's indeterminate tick).
# Frames advance only through scoped scheduler ticks at this cadence; the
# per-spinner stride multiplies it (catalog interval_frames).
SPINNER_TICK_MS = 100


class PresentationState(str, Enum):
    NORMAL = "normal"
    EMPTY = "empty"
    LOADING = "loading"
    STALE = "stale"
    DEGRADED = "degraded"
    ERROR = "error"
    UNAVAILABLE = "unavailable"
    PERMISSION_DENIED = "permission-denied"


class Freshness(str, Enum):
    GOOD = "good"
    STALE = "stale"
    DEGRADED = "degraded"
    ERROR = "error"


def presentation_for_freshness(freshness: Freshness) -> PresentationState:
    if not isinstance(freshness, Freshness):
        raise TypeError("presentation freshness must be a Freshness")
    return {
        Freshness.GOOD: PresentationState.NORMAL,
        Freshness.STALE: PresentationState.STALE,
        Freshness.DEGRADED: PresentationState.DEGRADED,
        Freshness.ERROR: PresentationState.ERROR,
    }[freshness]


PresentationTransition = Callable[[PresentationState, PresentationState], None]


class PresentationStateMachine:
    """Transition bookkeeping and golden-exact non-color placeholders."""

    def __init__(self) -> None:
        self._state = PresentationState.NORMAL
        self._message = ""
        self._empty_text = EMPTY_PLACEHOLDER
        self.on_transition: PresentationTransition | None = None

    @property
    def state(self) -> PresentationState:
        return self._state

    @property
    def message(self) -> str:
        return self._message

    @property
    def empty_text(self) -> str:
        return self._empty_text

    def set_empty_text(self, text: str) -> bool:
        if not isinstance(text, str):
            raise TypeError("presentation empty text must be a string")
        if text == self._empty_text:
            return False
        self._empty_text = text
        return True

    def set(self, state: PresentationState, message: str = "") -> bool:
        if not isinstance(state, PresentationState):
            raise TypeError("presentation state must be a PresentationState")
        if not isinstance(message, str):
            raise TypeError("presentation message must be a string")
        if state is self._state and message == self._message:
            return False
        previous = self._state
        self._state = state
        self._message = message
        if self.on_transition is not None:
            self.on_transition(previous, state)
        return True

    def placeholder_text(self, frame: str | None = None) -> str:
        """The golden-exact placeholder text; `frame` substitutes the
        LOADING slot when one is being animated (OBS-022)."""
        if self._state is PresentationState.NORMAL:
            return ""
        if self._state is PresentationState.EMPTY:
            return self._empty_text
        if self._state is PresentationState.LOADING:
            return frame if frame else LOADING_PLACEHOLDER
        if self._state is PresentationState.STALE:
            return STALE_MARKER
        if self._state is PresentationState.DEGRADED:
            return DEGRADED_MARKER
        if self._state is PresentationState.ERROR:
            return (
                ERROR_MARKER
                if not self._message
                else f"{ERROR_MARKER} {self._message}"
            )
        if self._state is PresentationState.UNAVAILABLE:
            return UNAVAILABLE_MARKER
        return DENIED_MARKER

    def render_placeholder(
        self,
        painter: Painter,
        content: Rect,
        style: Style,
        frame: str | None = None,
    ) -> None:
        if not isinstance(painter, Painter):
            raise TypeError("presentation rendering requires a Painter")
        if not isinstance(content, Rect) or not isinstance(style, Style):
            raise TypeError("presentation rendering requires Rect and Style values")
        if self._state is PresentationState.NORMAL or content.empty:
            return
        painter.write_text(
            content.origin, self.placeholder_text(frame), style
        )


def _spinner_registry() -> SpinnerRegistry:
    # Lazy import: avui.widget stays importable before avui.widgets
    # (the widget foundations never import the widget catalog at load time).
    from avui.widgets.spinner_catalog import default_spinner_registry

    return default_spinner_registry()


def _default_spinner_name() -> str:
    from avui.widgets.spinner_catalog import DEFAULT_SPINNER_NAME

    return DEFAULT_SPINNER_NAME


class DataWidget(Widget):
    """Widget whose normal content is overlaid by Table 6.4 state hooks."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config)
        self._presentation = PresentationStateMachine()
        host = self.properties
        self._animated_loading = Property(
            host,
            "animated_loading",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._spinner = Property(
            host,
            "spinner",
            PropertyDeclaration(
                str,
                _default_spinner_name(),
                normalize=self._normalize_spinner,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._suspended = False
        self._loading_phase = 0
        self._loading_scheduler: Scheduler | None = None
        self._loading_timer = 0
        self._animated_loading.add_observer(self._sync_loading_timer)

    @property
    def presentation(self) -> PresentationStateMachine:
        return self._presentation

    @property
    def presentation_state(self) -> PresentationState:
        return self._presentation.state

    @property
    def animated_loading(self) -> bool:
        return self._animated_loading.get()

    def set_animated_loading(self, value: bool) -> bool:
        return self._animated_loading.set(value)

    @property
    def spinner(self) -> str:
        return self._spinner.get()

    def set_spinner(self, value: str) -> bool:
        return self._spinner.set(value)

    @property
    def loading_phase(self) -> int:
        return self._loading_phase

    @property
    def loading_armed(self) -> bool:
        return self._loading_timer != 0

    @staticmethod
    def _normalize_spinner(value: str) -> str:
        if not isinstance(value, str) or not value:
            raise PropertyError(
                "presentation.spinner: expected a spinner name"
            )
        if _spinner_registry().lookup(value) is None:
            raise PropertyError(
                f"presentation.spinner: no registered spinner named "
                f"{value!r}"
            )
        return value

    def _loading_frame(self) -> str | None:
        """The animated LOADING frame, or None for the static placeholder.

        OBS-022: only an opted-in LOADING widget renders catalog frames;
        frame 0 renders statically under the reduced-motion preference.
        An unknown name degrades to the static placeholder, never an
        import or a hang.
        """
        if (
            not self._animated_loading.get()
            or self.presentation_state is not PresentationState.LOADING
        ):
            return None
        registry = _spinner_registry()
        spec = registry.lookup(self._spinner.get())
        if spec is None:
            return None
        scheduler = self.tree.scheduler if self.tree is not None else None
        if scheduler is not None and scheduler.reduced_motion:
            return spec.frames[0]
        return registry.frame_at(self._spinner.get(), self._loading_phase)

    def _sync_loading_timer(self, _old: bool, _new: bool) -> None:
        self._loading_phase = 0
        self._update_loading_timer()

    def _update_loading_timer(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        wanted = (
            self.mounted
            and not self._suspended
            and self._animated_loading.get()
            and self.presentation_state is PresentationState.LOADING
            and scheduler is not None
            and not scheduler.reduced_motion
            and _spinner_registry().lookup(self._spinner.get()) is not None
        )
        if wanted and self._loading_timer == 0:
            assert scheduler is not None
            reference = weakref.ref(self)

            def tick() -> None:
                owner = reference()
                if owner is not None:
                    owner._loading_tick()

            self._loading_scheduler = scheduler
            self._loading_timer = scheduler.call_every(
                SPINNER_TICK_MS, tick, self.widget_scope
            )
        elif not wanted:
            self._cancel_loading_timer()

    def _cancel_loading_timer(self) -> None:
        scheduler, self._loading_scheduler = self._loading_scheduler, None
        timer, self._loading_timer = self._loading_timer, 0
        if timer and scheduler is not None:
            scheduler.cancel(timer)

    def _loading_tick(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        if not self.mounted or scheduler is None:
            return
        registry = _spinner_registry()
        spec = registry.lookup(self._spinner.get())
        if scheduler.reduced_motion or spec is None:
            # Self-heal: stop ticking and repaint the static marker.
            self._update_loading_timer()
            self.mark_content_paint_invalidated()
            return
        cycle = len(spec.frames) * spec.interval_frames
        self._loading_phase = (self._loading_phase + 1) % cycle
        self.mark_content_paint_invalidated()

    def set_empty_text(self, text: str) -> bool:
        changed = self._presentation.set_empty_text(text)
        if changed and self.presentation_state is PresentationState.EMPTY:
            self.mark_invalidated(InvalidationClass.PAINT)
        return changed

    def set_presentation_state(
        self, state: PresentationState, message: str = ""
    ) -> bool:
        if not self._presentation.set(state, message):
            return False
        availability = {
            PresentationState.LOADING: Availability.LOADING,
            PresentationState.ERROR: Availability.ERROR,
            PresentationState.UNAVAILABLE: Availability.UNAVAILABLE,
        }.get(state, Availability.AVAILABLE)
        self.set_availability(availability)
        self._set_stale_projection(state is PresentationState.STALE)
        self.mark_invalidated(InvalidationClass.PAINT)
        self._update_loading_timer()
        self.on_enter_presentation_state(state)
        return True

    def apply_freshness(self, freshness: Freshness, message: str = "") -> bool:
        return self.set_presentation_state(
            presentation_for_freshness(freshness), message
        )

    def on_paint(self, painter: Painter) -> None:
        if self.presentation_state is not PresentationState.NORMAL:
            self._presentation.render_placeholder(
                painter,
                self.content_rect,
                self.resolved_style(),
                frame=self._loading_frame(),
            )
            return
        self.paint_content(painter)

    def paint_content(self, painter: Painter) -> None:
        return None

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        return None

    def _run_hook(self, kind: str) -> None:
        # Subclasses override on_mount/on_suspend/on_resume/on_unmount
        # without chaining to DataWidget, so the LOADING timer re-arms
        # from the shared dispatch point instead of the virtual hooks
        # (file 16 §16.3 six re-arm hooks).
        super()._run_hook(kind)
        if kind in ("mount", "resume"):
            self._suspended = False
            self._update_loading_timer()
        elif kind == "suspend":
            self._suspended = True
            self._update_loading_timer()
        elif kind == "unmount":
            self._cancel_loading_timer()

    def on_reduced_motion_changed(self, enabled: bool) -> None:
        del enabled
        self._update_loading_timer()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._cancel_loading_timer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("data widget disposal failed", errors)

    def inspect(self) -> dict[str, object]:
        result = super().inspect()
        result["presentation_state"] = self.presentation_state.value
        if self._presentation.message:
            result["presentation_message"] = self._presentation.message
        return result

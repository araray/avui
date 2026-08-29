"""Data-widget presentation states (AVUI-WID-007...010)."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum

from avui.core import Availability, Rect
from avui.render import Painter, Style

from .property import InvalidationClass
from .widget import Widget, WidgetConfig

EMPTY_PLACEHOLDER = "(empty)"
LOADING_PLACEHOLDER = "loading…"
STALE_MARKER = "(stale)"
DEGRADED_MARKER = "(degraded)"
ERROR_MARKER = "(error)"
UNAVAILABLE_MARKER = "(unavailable)"
DENIED_MARKER = "(denied)"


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

    def placeholder_text(self) -> str:
        if self._state is PresentationState.NORMAL:
            return ""
        if self._state is PresentationState.EMPTY:
            return self._empty_text
        if self._state is PresentationState.LOADING:
            return LOADING_PLACEHOLDER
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
        self, painter: Painter, content: Rect, style: Style
    ) -> None:
        if not isinstance(painter, Painter):
            raise TypeError("presentation rendering requires a Painter")
        if not isinstance(content, Rect) or not isinstance(style, Style):
            raise TypeError("presentation rendering requires Rect and Style values")
        if self._state is PresentationState.NORMAL or content.empty:
            return
        painter.write_text(content.origin, self.placeholder_text(), style)


class DataWidget(Widget):
    """Widget whose normal content is overlaid by Table 6.4 state hooks."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config)
        self._presentation = PresentationStateMachine()

    @property
    def presentation(self) -> PresentationStateMachine:
        return self._presentation

    @property
    def presentation_state(self) -> PresentationState:
        return self._presentation.state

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
        self.on_enter_presentation_state(state)
        return True

    def apply_freshness(self, freshness: Freshness, message: str = "") -> bool:
        return self.set_presentation_state(
            presentation_for_freshness(freshness), message
        )

    def on_paint(self, painter: Painter) -> None:
        if self.presentation_state is not PresentationState.NORMAL:
            self._presentation.render_placeholder(
                painter, self.content_rect, self.resolved_style()
            )
            return
        self.paint_content(painter)

    def paint_content(self, painter: Painter) -> None:
        return None

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        return None

    def inspect(self) -> dict[str, object]:
        result = super().inspect()
        result["presentation_state"] = self.presentation_state.value
        if self._presentation.message:
            result["presentation_message"] = self._presentation.message
        return result

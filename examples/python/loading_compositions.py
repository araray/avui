"""Compose the three busy-display use cases from existing surfaces.

AVUI-OBS-024: a single-field StatusBar, the container `loading`
overlay, and an indeterminate progress bar cover the standalone
busy-spinner needs — no spinner widget family exists or is required.
Each composition is built headlessly and painted once.
"""

from __future__ import annotations

from avui.core import Point, Rect, Size
from avui.render import Canvas, Painter
from avui.widget import PresentationState, WidgetConfig
from avui.widgets import Label, ProgressBar, Stack, StatusBar


def _row(widget, width: int, height: int = 1) -> str:
    widget.measure(Size(width, height))
    widget.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    widget.paint(Painter(canvas, canvas.bounds))
    return "".join(
        canvas.cell(Point(x, 0)).grapheme for x in range(width)
    ).rstrip()


def single_field_status_bar() -> str:
    status = StatusBar(WidgetConfig("busy-status"))
    status.set_fields(
        [{"id": "sync", "text": "Syncing", "state": "loading", "width": 16}]
    )
    status.set_animated_loading(True)
    return _row(status, 24)


def container_loading_overlay() -> str:
    panel = Stack(WidgetConfig("busy-panel"))
    panel.set_loading(True)
    content = Label(WidgetConfig("content"))
    content.set_text("Working")
    panel.add_child(content)
    panel.measure(Size(24, 3))
    panel.arrange(Rect.from_xywh(0, 0, 24, 3))
    canvas = Canvas(Size(24, 3))
    panel.paint(Painter(canvas, canvas.bounds))
    return "".join(
        canvas.cell(Point(x, 0)).grapheme for x in range(24)
    ).rstrip()


def indeterminate_progress_bar() -> str:
    bar = ProgressBar(WidgetConfig("busy-bar"))
    bar.set_indeterminate(True)
    bar.set_presentation_state(PresentationState.LOADING)
    bar.set_animated_loading(True)
    return _row(bar, 24)


def main() -> None:
    print("status-bar :", single_field_status_bar())
    print("overlay   :", container_loading_overlay())
    print("progress  :", indeterminate_progress_bar())
    print("compositions reuse registered surfaces; no spinner widget family")


if __name__ == "__main__":
    main()

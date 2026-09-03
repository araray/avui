"""Grapheme-safe text fitting shared by native Python widgets."""

from __future__ import annotations

from dataclasses import dataclass

from avui.errors import ArgumentError
from avui.layout import EllipsisPlacement
from avui.text import TextPolicy, grapheme_width, graphemes, text_width

ELLIPSIS = "…"
_SOURCE = "avui.widgets.text"


def _text_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
    )


@dataclass(frozen=True, slots=True)
class _ClusterSpan:
    text: str
    cell: int
    width: int


def first_line(text: str) -> tuple[str, bool]:
    """Return the first LF-delimited line and whether more text followed."""

    if not isinstance(text, str):
        raise _text_argument(
            "first_line text must be a string", "text", f"{_SOURCE}.first_line"
        )
    line, separator, _rest = text.partition("\n")
    return line, bool(separator)


def truncate_graphemes(text: str, maximum: int) -> str:
    """Bound text by extended grapheme clusters; zero means unbounded."""

    if not isinstance(text, str):
        raise _text_argument(
            "truncate_graphemes text must be a string",
            "text",
            f"{_SOURCE}.truncate_graphemes",
        )
    if type(maximum) is not int or maximum < 0:
        raise _text_argument(
            "grapheme limit must be a non-negative integer",
            "maximum",
            f"{_SOURCE}.truncate_graphemes",
        )
    if maximum == 0:
        return text
    return "".join(graphemes(text)[:maximum])


def _cluster_spans(text: str, policy: TextPolicy) -> tuple[_ClusterSpan, ...]:
    cell = 0
    output: list[_ClusterSpan] = []
    for cluster in graphemes(text):
        width = grapheme_width(cluster, policy)
        output.append(_ClusterSpan(cluster, cell, width))
        cell += width
    return tuple(output)


def _spans_width(spans: tuple[_ClusterSpan, ...]) -> int:
    if not spans:
        return 0
    last = spans[-1]
    return last.cell + last.width


def ellipsize(
    text: str,
    max_cells: int,
    placement: EllipsisPlacement | None,
    policy: TextPolicy | None = None,
) -> str:
    """Fit text to cells without splitting a grapheme or wide footprint."""

    if not isinstance(text, str):
        raise _text_argument(
            "ellipsize text must be a string", "text", f"{_SOURCE}.ellipsize"
        )
    if type(max_cells) is not int:
        raise _text_argument(
            "ellipsize cell limit must be an integer",
            "max_cells",
            f"{_SOURCE}.ellipsize",
        )
    if placement is not None and not isinstance(placement, EllipsisPlacement):
        raise _text_argument(
            "ellipsis placement must be an EllipsisPlacement or None",
            "placement",
            f"{_SOURCE}.ellipsize",
        )
    maximum = max(max_cells, 0)
    selected = policy or TextPolicy()
    spans = _cluster_spans(text, selected)
    if _spans_width(spans) <= maximum:
        return text

    def prefix_fitting(cells: int) -> str:
        return "".join(
            span.text for span in spans if span.cell + span.width <= cells
        )

    if placement is None or maximum == 0:
        return prefix_fitting(maximum)

    budget = maximum - 1

    def suffix_fitting(cells: int) -> str:
        used = 0
        output: list[str] = []
        for span in reversed(spans):
            if used + span.width > cells:
                break
            used += span.width
            output.append(span.text)
        return "".join(reversed(output))

    if placement is EllipsisPlacement.END:
        return prefix_fitting(budget) + ELLIPSIS
    if placement is EllipsisPlacement.START:
        return ELLIPSIS + suffix_fitting(budget)
    head = budget // 2 + budget % 2
    tail = budget // 2
    return prefix_fitting(head) + ELLIPSIS + suffix_fitting(tail)


def cell_window(
    text: str,
    start: int,
    cells: int,
    policy: TextPolicy | None = None,
) -> str:
    """Return a fixed cell window, blanking partial wide graphemes and gaps."""

    if not isinstance(text, str):
        raise _text_argument(
            "cell_window text must be a string", "text", f"{_SOURCE}.cell_window"
        )
    if type(start) is not int or start < 0:
        raise _text_argument(
            "cell window start must be a non-negative integer",
            "start",
            f"{_SOURCE}.cell_window",
        )
    if type(cells) is not int or cells < 0:
        raise _text_argument(
            "cell window width must be a non-negative integer",
            "cells",
            f"{_SOURCE}.cell_window",
        )
    spans = _cluster_spans(text, policy or TextPolicy())
    starts = {span.cell: span for span in spans if span.width > 0}
    output: list[str] = []
    position = 0
    while position < cells:
        span = starts.get(start + position)
        if span is None or span.width > cells - position:
            output.append(" ")
            position += 1
            continue
        output.append(span.text)
        position += span.width
    return "".join(output)


def display_width(text: str, policy: TextPolicy | None = None) -> int:
    """Named widget-local alias retained for readable paint code."""

    return text_width(text, policy or TextPolicy())


__all__ = [
    "ELLIPSIS",
    "cell_window",
    "display_width",
    "ellipsize",
    "first_line",
    "truncate_graphemes",
]

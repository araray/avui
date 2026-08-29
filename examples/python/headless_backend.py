"""Render and inspect one AVUI frame without owning a terminal."""

from __future__ import annotations

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Size
from avui.render import Attr, Cell, Color, Style


def cells(text: str) -> tuple[Cell, ...]:
    return tuple(Cell(grapheme=character) for character in text)


def main() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(48, 5)))
    backend.initialize()

    title = Style(fg=Color.rgb(90, 180, 255), attrs=Attr.BOLD)
    ok = Style(fg=Color.named(2))
    muted = Style(fg=Color.indexed(245))

    backend.begin_transaction()
    backend.write_run(Point(2, 1), title, cells("AVUI headless library example"))
    backend.write_run(Point(2, 2), ok, cells("✓ deterministic transaction committed"))
    backend.write_run(Point(2, 3), muted, cells("No terminal modes were acquired."))
    backend.set_title("AVUI API example")
    if not backend.commit():
        raise RuntimeError("unexpected recoverable headless commit failure")

    print(backend.plain_text())
    print(f"\ncommits={backend.commits_succeeded} runs={len(backend.styled_runs())}")
    backend.shutdown()


if __name__ == "__main__":
    main()

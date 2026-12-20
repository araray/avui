"""AVUI/Python rendering and C++ display-artifact parity tests.

Diff runs carry absolute positions, never relative cursor motion
(AVUI-TXT-003)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import random

import pytest

from avui.core import Point, Rect, Size
from avui.render import (
    Attr,
    Canvas,
    Cell,
    Color,
    Cursor,
    CursorShape,
    DamageSet,
    DisplayList,
    DisplayListError,
    Style,
    apply_transaction,
    diff_frames,
    display_list_from_canvas,
)


def test_geometry_is_non_negative_and_half_open() -> None:
    with pytest.raises(ValueError):
        Size(-1, 2)
    rect = Rect.from_xywh(2, 3, 4, 2)
    assert rect.contains_point(Point(2, 3))
    assert rect.contains_point(Point(5, 4))
    assert not rect.contains_point(Point(6, 4))
    assert not rect.contains_point(Point(5, 5))
    assert rect.intersection(Rect.from_xywh(4, 2, 4, 3)) == Rect.from_xywh(
        4, 3, 2, 2
    )


def test_canvas_copy_and_partial_diff_keep_row_and_touch_boundaries() -> None:
    original = Canvas(Size(6, 3))
    original.set_cell(Point(3, 1), Cell.wide_lead("波"))
    edited = original.copy()
    edited.set_cell(Point(4, 1), Cell("!"))
    edited.set_cell(Point(0, 2), Cell("x"))
    assert original.cell(Point(4, 1)).continuation
    assert original.cell(Point(0, 2)) == Cell.blank()
    assert not original.touched(Point(0, 2))
    assert edited.touched(Point(0, 2))

    damage = DamageSet(original.size)
    damage.add(Rect.from_xywh(4, 1, 1, 1))
    patch = diff_frames(original, edited, damage)
    apply_transaction(original, patch)
    assert original.cell(Point(3, 1)) == Cell.blank()
    assert original.cell(Point(4, 1)) == Cell("!")
    assert original.cell(Point(0, 2)) == Cell.blank()
    assert display_list_from_canvas(original).ops[0].at == Point(4, 1)


def test_canvas_wide_writes_clear_both_halves_atomically() -> None:
    canvas = Canvas(Size(10, 2))
    canvas.set_cell(Point(3, 0), Cell.wide_lead("你"))
    assert canvas.cell(Point(3, 0)).width == 2
    assert canvas.cell(Point(4, 0)).continuation
    assert canvas.touched_bounds == Rect.from_xywh(3, 0, 2, 1)

    canvas.set_cell(Point(4, 0), Cell(grapheme="x"))
    assert canvas.cell(Point(3, 0)) == Cell.blank()
    assert canvas.cell(Point(4, 0)).grapheme == "x"

    canvas.set_cell(Point(6, 0), Cell.wide_lead("界"))
    canvas.set_cell(Point(6, 0), Cell(grapheme="y"))
    assert canvas.cell(Point(6, 0)).grapheme == "y"
    assert canvas.cell(Point(7, 0)) == Cell.blank()


def test_canvas_drops_wide_write_at_right_edge() -> None:
    canvas = Canvas(Size(3, 1))
    canvas.set_cell(Point(2, 0), Cell.wide_lead("你"))
    assert canvas.cell(Point(2, 0)) == Cell.blank()


def test_damage_coalescing_matches_normative_walkthrough() -> None:
    damage = DamageSet(Size(80, 24))
    damage.add(Rect.from_xywh(70, 0, 8, 1))
    damage.add(Rect.from_xywh(2, 6, 40, 3))
    damage.add(Rect.from_xywh(2, 9, 20, 1))
    damage.add(Rect.from_xywh(60, 20, 6, 2))
    assert damage.rects == (
        Rect.from_xywh(70, 0, 8, 1),
        Rect.from_xywh(2, 6, 40, 4),
        Rect.from_xywh(60, 20, 6, 2),
    )
    assert damage.damaged_area == 180


def test_damage_promotes_on_rect_bound_and_area() -> None:
    bounded = DamageSet(Size(1000, 100))
    for index in range(17):
        bounded.add(Rect.from_xywh(index * 10, 0, 1, 1))
    assert bounded.full
    assert bounded.rects == (Rect.from_xywh(0, 0, 1000, 100),)

    area = DamageSet(Size(10, 10))
    area.add(Rect.from_xywh(0, 0, 7, 9))
    assert area.full


def test_diff_merges_small_gaps_and_preserves_wide_footprints() -> None:
    old = Canvas(Size(12, 1))
    new = Canvas(Size(12, 1))
    old.set_cell(Point(1, 0), Cell.wide_lead("你"))
    new.set_cell(Point(1, 0), Cell(grapheme="x"))
    new.set_cell(Point(2, 0), Cell(grapheme="b"))
    new.set_cell(Point(6, 0), Cell(grapheme="z"))

    transaction = diff_frames(old, new)
    assert transaction.move_count == 1
    assert transaction.runs[0].at == Point(1, 0)
    assert "".join(
        cell.grapheme for cell in transaction.runs[0].cells
    ) == "xb   z"
    applied = old.copy()
    apply_transaction(applied, transaction)
    assert applied == new


def test_diff_application_equivalence_over_seeded_frame_corpus() -> None:
    generator = random.Random(0xA7_01)
    styles = (
        Style(),
        Style(fg=Color.named(1)),
        Style(attrs=Attr.BOLD | Attr.UNDERLINE),
    )
    for _ in range(200):
        old = Canvas(Size(24, 5))
        new = Canvas(Size(24, 5))
        for canvas in (old, new):
            for _ in range(45):
                x = generator.randrange(24)
                y = generator.randrange(5)
                style = generator.choice(styles)
                if x < 23 and generator.randrange(5) == 0:
                    canvas.set_cell(Point(x, y), Cell.wide_lead("界", style))
                else:
                    canvas.set_cell(
                        Point(x, y),
                        Cell(grapheme=generator.choice(" abcxyz"), style=style),
                    )
        transaction = diff_frames(old, new)
        applied = old.copy()
        apply_transaction(applied, transaction)
        assert applied == new


def test_display_list_round_trip_validates_schema_and_wide_runs() -> None:
    canvas = Canvas(Size(8, 2))
    style = Style(fg=Color.rgb(10, 20, 30), attrs=Attr.BOLD)
    canvas.set_cell(Point(1, 0), Cell(grapheme="A", style=style))
    canvas.set_cell(Point(2, 0), Cell.wide_lead("你", style))
    display = replace(
        display_list_from_canvas(canvas),
        seq=9,
        epoch=2,
        cursor=Cursor(Point(3, 1), CursorShape.BAR, True, False),
        title="Demo",
    )
    assert DisplayList.deserialize(display.serialize()) == display
    assert DisplayList.deserialize(display.serialize()).serialize() == display.serialize()

    broken = display.to_json()
    broken["ops"][0]["cells"][2]["cont"] = False
    with pytest.raises(DisplayListError):
        DisplayList.from_json(broken)

    missing = display.to_json()
    del missing["title"]
    with pytest.raises(DisplayListError):
        DisplayList.from_json(missing)


def test_python_display_parser_is_byte_identical_for_all_cpp_goldens() -> None:
    repository = Path(__file__).resolve().parents[2]
    paths = sorted((repository / "tests/golden/display-lists").glob("*.jsonl"))
    assert paths
    checked = 0
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            assert DisplayList.deserialize(line).serialize() == line
            checked += 1
    assert checked >= 10

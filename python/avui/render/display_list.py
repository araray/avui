"""Canonical ``avui.display/v1`` frame artifacts (AVUI-REN-003)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
from typing import Any, Mapping

from avui.core import Point, Rect, Size
from avui.errors import RenderError

from .canvas import Canvas
from .cell import Cell
from .style import Attr, Color, ColorKind, Hyperlink, Style


class DisplayListError(RenderError, ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RunOp:
    at: Point
    style: Style
    cells: tuple[Cell, ...]


@dataclass(frozen=True, slots=True)
class ClearOp:
    rect: Rect
    style: Style


Op = RunOp | ClearOp


class CursorShape(str, Enum):
    BLOCK = "block"
    BAR = "bar"
    UNDERLINE = "underline"


@dataclass(frozen=True, slots=True)
class Cursor:
    at: Point
    shape: CursorShape = CursorShape.BLOCK
    visible: bool = True
    blink: bool = False


def color_to_json(color: Color) -> dict[str, int] | None:
    if color.kind is ColorKind.DEFAULT:
        return None
    if color.kind is ColorKind.NAMED:
        return {"n": color.index}
    if color.kind is ColorKind.INDEXED:
        return {"i": color.index}
    return {"r": color.red, "g": color.green, "b": color.blue}


def _integer(value: Any, field_name: str) -> int:
    if type(value) is not int:
        raise DisplayListError(f"field '{field_name}' must be an integer")
    return value


def _boolean(value: Any, field_name: str) -> bool:
    if type(value) is not bool:
        raise DisplayListError(f"field '{field_name}' must be a boolean")
    return value


def _mapping(value: Any, field_name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise DisplayListError(f"field '{field_name}' must be an object")
    return value


def _required(encoded: Mapping[str, Any], name: str) -> Any:
    if name not in encoded:
        raise DisplayListError(f"missing required field '{name}'")
    return encoded[name]


def color_from_json(value: Any) -> Color:
    if value is None:
        return Color.default()
    encoded = _mapping(value, "color")
    if "n" in encoded:
        return Color.named(_integer(encoded["n"], "n"))
    if "i" in encoded:
        return Color.indexed(_integer(encoded["i"], "i"))
    if all(channel in encoded for channel in ("r", "g", "b")):
        return Color.rgb(
            _integer(encoded["r"], "r"),
            _integer(encoded["g"], "g"),
            _integer(encoded["b"], "b"),
        )
    raise DisplayListError("unrecognized color encoding")


def style_to_json(style: Style) -> dict[str, Any]:
    attrs: dict[str, bool] = {
        "bold": bool(style.attrs & Attr.BOLD),
        "dim": bool(style.attrs & Attr.DIM),
        "italic": bool(style.attrs & Attr.ITALIC),
        "underline": bool(style.attrs & Attr.UNDERLINE),
        "reverse": bool(style.attrs & Attr.REVERSE),
        "blink": bool(style.attrs & Attr.BLINK),
        "strike": bool(style.attrs & Attr.STRIKE),
    }
    if style.attrs & Attr.UNDERLINE_DOUBLE:
        attrs["underline-double"] = True
    if style.attrs & Attr.CONCEAL:
        attrs["conceal"] = True
    encoded: dict[str, Any] = {
        "fg": color_to_json(style.fg) if style.fg is not None else None,
        "bg": color_to_json(style.bg) if style.bg is not None else None,
        "attrs": attrs,
    }
    if style.link is not None:
        encoded["link"] = {
            "uri": style.link.uri,
            "id": style.link.id,
        }
    return encoded


def style_from_json(value: Any) -> Style:
    encoded = _mapping(value, "style")
    attrs_json = _mapping(_required(encoded, "attrs"), "attrs")
    attrs = Attr.NONE
    for name, attr in (
        ("bold", Attr.BOLD),
        ("dim", Attr.DIM),
        ("italic", Attr.ITALIC),
        ("underline", Attr.UNDERLINE),
        ("reverse", Attr.REVERSE),
        ("blink", Attr.BLINK),
        ("strike", Attr.STRIKE),
    ):
        if _boolean(attrs_json.get(name), name):
            attrs |= attr
    if "underline-double" in attrs_json:
        if _boolean(attrs_json["underline-double"], "underline-double"):
            attrs |= Attr.UNDERLINE_DOUBLE
    if "conceal" in attrs_json:
        if _boolean(attrs_json["conceal"], "conceal"):
            attrs |= Attr.CONCEAL
    link = None
    if "link" in encoded and encoded["link"] is not None:
        link_json = _mapping(encoded["link"], "link")
        uri = _required(link_json, "uri")
        if not isinstance(uri, str) or not uri:
            raise DisplayListError("style link uri must be a non-empty string")
        link_id = _required(link_json, "id")
        if link_id is not None and not isinstance(link_id, str):
            raise DisplayListError("style link id must be a string or null")
        link = Hyperlink(uri, link_id)
    return Style(
        fg=(
            None
            if _required(encoded, "fg") is None
            else color_from_json(encoded["fg"])
        ),
        bg=(
            None
            if _required(encoded, "bg") is None
            else color_from_json(encoded["bg"])
        ),
        attrs=attrs,
        link=link,
    )


def cell_to_json(cell: Cell) -> dict[str, Any]:
    return {
        "g": cell.grapheme,
        "w": cell.width,
        "cont": cell.continuation,
        "link": cell.link,
        "meta": deepcopy(cell.meta),
    }


def _cell_from_json(value: Any, style: Style) -> Cell:
    encoded = _mapping(value, "cell")
    grapheme = _required(encoded, "g")
    if not isinstance(grapheme, str):
        raise DisplayListError("field 'g' must be a string")
    width = _integer(_required(encoded, "w"), "w")
    continuation = _boolean(_required(encoded, "cont"), "cont")
    link = _required(encoded, "link")
    if link is not None and not isinstance(link, str):
        raise DisplayListError("cell link must be a string or null")
    meta = _required(encoded, "meta")
    if meta is not None and not isinstance(meta, dict):
        raise DisplayListError("cell meta must be an object or null")
    cell = Cell(
        grapheme,
        width,
        continuation,
        style,
        link,
        deepcopy(meta),
    )
    if not cell.well_formed:
        raise DisplayListError("cell violates Schema 5.2")
    return cell


def _point_to_json(point: Point) -> dict[str, int]:
    return {"x": point.x, "y": point.y}


def _point_from_json(value: Any) -> Point:
    encoded = _mapping(value, "point")
    return Point(
        _integer(_required(encoded, "x"), "x"),
        _integer(_required(encoded, "y"), "y"),
    )


def _validate_run(run: RunOp, size: Size) -> None:
    if not run.cells:
        raise DisplayListError("run must contain at least one cell")
    if run.at.x < 0 or run.at.y < 0 or run.at.y >= size.height:
        raise DisplayListError("run origin lies outside display-list size")
    if run.at.x + len(run.cells) > size.width:
        raise DisplayListError("run extends beyond display-list size")
    for index, cell in enumerate(run.cells):
        if cell.style != run.style:
            raise DisplayListError("the run style must own every cell")
        if cell.continuation:
            if index == 0 or run.cells[index - 1].width != 2:
                raise DisplayListError("continuation cell has no lead in the same run")
        elif cell.width == 2:
            if index + 1 >= len(run.cells) or not run.cells[index + 1].continuation:
                raise DisplayListError("wide lead has no continuation in the same run")


@dataclass(frozen=True, slots=True)
class DisplayList:
    SCHEMA = "avui.display/v1"

    seq: int = 0
    epoch: int = 0
    size: Size = Size()
    ops: tuple[Op, ...] = ()
    cursor: Cursor | None = None
    title: str | None = None

    def __post_init__(self) -> None:
        maximum = 2**64 - 1
        if (
            type(self.seq) is not int
            or type(self.epoch) is not int
            or not 0 <= self.seq <= maximum
            or not 0 <= self.epoch <= maximum
        ):
            raise DisplayListError("seq and epoch must be unsigned integers")
        for operation in self.ops:
            if isinstance(operation, RunOp):
                _validate_run(operation, self.size)
            elif not self.size_rect.contains_rect(operation.rect):
                raise DisplayListError("clear operation extends beyond display-list size")
        if self.cursor is not None and not self.size_rect.contains_point(self.cursor.at):
            raise DisplayListError("cursor lies outside display-list size")

    @property
    def size_rect(self) -> Rect:
        return Rect.from_xywh(0, 0, self.size.width, self.size.height)

    def to_json(self) -> dict[str, Any]:
        operations: list[dict[str, Any]] = []
        for operation in self.ops:
            if isinstance(operation, RunOp):
                operations.append(
                    {
                        "op": "run",
                        "at": _point_to_json(operation.at),
                        "style": style_to_json(operation.style),
                        "cells": [cell_to_json(cell) for cell in operation.cells],
                    }
                )
            else:
                operations.append(
                    {
                        "op": "clear",
                        "rect": {
                            "x": operation.rect.left,
                            "y": operation.rect.top,
                            "width": operation.rect.size.width,
                            "height": operation.rect.size.height,
                        },
                        "style": style_to_json(operation.style),
                    }
                )
        cursor: dict[str, Any] | None = None
        if self.cursor is not None:
            cursor = {
                "at": _point_to_json(self.cursor.at),
                "shape": self.cursor.shape.value,
                "visible": self.cursor.visible,
                "blink": self.cursor.blink,
            }
        return {
            "schema": self.SCHEMA,
            "seq": self.seq,
            "epoch": self.epoch,
            "size": {"width": self.size.width, "height": self.size.height},
            "ops": operations,
            "cursor": cursor,
            "title": self.title,
        }

    def serialize(self) -> str:
        return json.dumps(
            self.to_json(), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )

    @classmethod
    def from_json(cls, value: Any) -> DisplayList:
        encoded = _mapping(value, "display list")
        if _required(encoded, "schema") != cls.SCHEMA:
            raise DisplayListError(f"schema must be '{cls.SCHEMA}'")
        seq = _integer(_required(encoded, "seq"), "seq")
        epoch = _integer(_required(encoded, "epoch"), "epoch")
        size_json = _mapping(_required(encoded, "size"), "size")
        size = Size(
            _integer(_required(size_json, "width"), "width"),
            _integer(_required(size_json, "height"), "height"),
        )
        ops_json = _required(encoded, "ops")
        if not isinstance(ops_json, list):
            raise DisplayListError("field 'ops' must be an array")
        operations: list[Op] = []
        for operation_value in ops_json:
            operation_json = _mapping(operation_value, "op")
            kind = _required(operation_json, "op")
            style = style_from_json(_required(operation_json, "style"))
            if kind == "run":
                cells_json = _required(operation_json, "cells")
                if not isinstance(cells_json, list):
                    raise DisplayListError("run cells must be an array")
                operations.append(
                    RunOp(
                        _point_from_json(_required(operation_json, "at")),
                        style,
                        tuple(_cell_from_json(cell, style) for cell in cells_json),
                    )
                )
            elif kind == "clear":
                rect_json = _mapping(_required(operation_json, "rect"), "rect")
                operations.append(
                    ClearOp(
                        Rect.from_xywh(
                            _integer(_required(rect_json, "x"), "x"),
                            _integer(_required(rect_json, "y"), "y"),
                            _integer(_required(rect_json, "width"), "width"),
                            _integer(_required(rect_json, "height"), "height"),
                        ),
                        style,
                    )
                )
            else:
                raise DisplayListError(f"unknown op kind {kind!r}")
        cursor_json = _required(encoded, "cursor")
        cursor = None
        if cursor_json is not None:
            cursor_object = _mapping(cursor_json, "cursor")
            shape = _required(cursor_object, "shape")
            if not isinstance(shape, str):
                raise DisplayListError("cursor shape must be a string")
            try:
                cursor_shape = CursorShape(shape)
            except ValueError as error:
                raise DisplayListError(f"unknown cursor shape {shape!r}") from error
            cursor = Cursor(
                _point_from_json(_required(cursor_object, "at")),
                cursor_shape,
                _boolean(_required(cursor_object, "visible"), "visible"),
                _boolean(_required(cursor_object, "blink"), "blink"),
            )
        title = _required(encoded, "title")
        if title is not None and not isinstance(title, str):
            raise DisplayListError("title must be a string or null")
        return cls(seq, epoch, size, tuple(operations), cursor, title)

    @classmethod
    def deserialize(cls, source: str) -> DisplayList:
        try:
            value = json.loads(source)
        except json.JSONDecodeError as error:
            raise DisplayListError(str(error)) from error
        return cls.from_json(value)


def display_list_from_canvas(canvas: Canvas) -> DisplayList:
    operations: list[Op] = []
    blank = Cell.blank()
    for y in range(canvas.size.height):
        row = canvas._row_slice(y, 0, canvas.size.width)
        x = 0
        while x < len(row):
            lead = row[x]
            if lead == blank and not lead.continuation:
                x += 1
                continue
            cells = [lead]
            start = x
            style = lead.style
            x += 1
            while x < len(row):
                cell = row[x]
                if cell.continuation:
                    cells.append(cell)
                    x += 1
                    continue
                if cell == blank or cell.style != style:
                    break
                cells.append(cell)
                x += 1
            operations.append(RunOp(Point(start, y), style, tuple(cells)))
    return DisplayList(size=canvas.size, ops=tuple(operations))

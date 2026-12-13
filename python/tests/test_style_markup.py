"""AVUI-STY-009 conformance: the bounded opt-in markup grammar.

Replays the shared markup corpus at
``cpp/tests/style/data/markup_corpus.jsonl`` (byte-parity twin:
``cpp/tests/style/test_style_markup.cpp``) and pins the parser contract
beyond it: named bounds, diagnostic retention cap, purity, type guards,
and the opt-in property that non-markup call sites leave literal
brackets untouched.
"""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path

import pytest

from avui.core import Point, Size
from avui.errors import ArgumentError
from avui.render import (
    Attr,
    Cell,
    Canvas,
    Color,
    Style,
    display_list_from_canvas,
)
from avui.style import (
    MAX_MARKUP_DEPTH,
    MAX_MARKUP_DIAGNOSTICS,
    TokenTable,
    parse_markup,
)
from avui.style.theme import _ATTR_NAMES
from avui.text import sanitize

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MARKUP_CORPUS = _REPO_ROOT / "cpp/tests/style/data/markup_corpus.jsonl"
_GOLDEN_DIR = _REPO_ROOT / "tests" / "golden" / "display-lists"


def _attrs_from_words(words: list[str]) -> Attr:
    table = dict(_ATTR_NAMES)
    attrs = Attr.NONE
    for word in words:
        attrs |= table[word]
    return attrs


def _table_from_spec(spec: dict) -> TokenTable:
    table = TokenTable()
    for name, style in spec.items():
        fg = None
        if style["fg"] is not None:
            fg = (
                Color.rgb(style["fg"]["r"], style["fg"]["g"], style["fg"]["b"])
                if "r" in style["fg"]
                else Color.named(style["fg"]["n"])
            )
        bg = None
        if style["bg"] is not None:
            bg = (
                Color.rgb(style["bg"]["r"], style["bg"]["g"], style["bg"]["b"])
                if "r" in style["bg"]
                else Color.named(style["bg"]["n"])
            )
        assert table.define(
            name, Style(fg, bg, _attrs_from_words(style["attrs"]))
        )
    return table


def test_named_bounds() -> None:
    assert MAX_MARKUP_DEPTH == 16
    assert MAX_MARKUP_DIAGNOSTICS == 64


def test_type_guards_raise_argument_errors() -> None:
    table = TokenTable()
    with pytest.raises(ArgumentError) as error:
        parse_markup(123, table)  # type: ignore[arg-type]
    assert error.value.context["parameter"] == "text"
    with pytest.raises(ArgumentError) as error:
        parse_markup("x", {})  # type: ignore[arg-type]
    assert error.value.context["parameter"] == "tokens"


def test_parse_is_pure() -> None:
    table = _table_from_spec(
        {"accent": {"fg": None, "bg": None, "attrs": ["bold"]}}
    )
    first = parse_markup("[accent]x[/]y", table)
    second = parse_markup("[accent]x[/]y", table)
    assert first == second


def test_diagnostics_retention_is_capped() -> None:
    table = TokenTable()
    raw = " ".join(f"[bad{n}]" for n in range(80))
    result = parse_markup(raw, table)
    assert len(result.diagnostics) == MAX_MARKUP_DIAGNOSTICS
    assert all(d.code == "markup.unknown_word" for d in result.diagnostics)


def test_never_crashes_on_hostile_input() -> None:
    table = _table_from_spec(
        {"accent": {"fg": None, "bg": None, "attrs": ["bold"]}}
    )
    hostile = [
        "",
        "[",
        "]",
        "[][/][/][/]",
        "[" * 200,
        "[bold" * 40,
        "\\" * 33,
        "[\x00\x07\x1b]",
        "[bold]\ud800",
        "[\U0001F600][/]",
    ]
    for raw in hostile:
        result = parse_markup(raw, table)
        assert isinstance(result.text, str)
        assert "\x1b" not in result.text


def test_non_markup_call_sites_leave_brackets_alone() -> None:
    assert sanitize("a[b[/]") == "a[b[/]"
    assert sanitize("[bold]x") == "[bold]x"


def test_markup_corpus_replays() -> None:
    lines = _MARKUP_CORPUS.read_text(encoding="utf-8").splitlines()
    assert lines, "markup corpus must exist"
    for line in lines:
        entry = json.loads(line)
        table = _table_from_spec(entry["tokens"])
        result = parse_markup(entry["input"], table)
        assert result.text == entry["text"], entry["comment"]
        assert len(result.spans) == len(entry["spans"]), entry["comment"]
        for span, expected in zip(result.spans, entry["spans"], strict=True):
            assert span.start == expected["start"], entry["comment"]
            assert span.end == expected["end"], entry["comment"]
            expected_style = Style(
                None
                if expected["style"]["fg"] is None
                else (
                    Color.rgb(
                        expected["style"]["fg"]["r"],
                        expected["style"]["fg"]["g"],
                        expected["style"]["fg"]["b"],
                    )
                    if "r" in expected["style"]["fg"]
                    else Color.named(expected["style"]["fg"]["n"])
                ),
                None
                if expected["style"]["bg"] is None
                else (
                    Color.rgb(
                        expected["style"]["bg"]["r"],
                        expected["style"]["bg"]["g"],
                        expected["style"]["bg"]["b"],
                    )
                    if "r" in expected["style"]["bg"]
                    else Color.named(expected["style"]["bg"]["n"])
                ),
                _attrs_from_words(expected["style"]["attrs"]),
            )
            assert span.style == expected_style, entry["comment"]
        assert len(result.diagnostics) == len(entry["diagnostics"]), (
            entry["comment"]
        )
        for diagnostic, expected in zip(
            result.diagnostics, entry["diagnostics"], strict=True
        ):
            assert diagnostic.code == expected["code"], entry["comment"]
            assert diagnostic.context == expected["context"], entry["comment"]
            assert diagnostic.message == expected["message"], entry["comment"]
            assert diagnostic.hint == expected["hint"], entry["comment"]


_MARKUP_TOKENS = {
    "text.primary": Style(fg=Color.rgb(94, 129, 172)),
    "status.error": Style(bg=Color.rgb(175, 40, 40)),
}
_MARKUP_INPUTS = (
    "plain [bold]b[/] [italic dim]id[/] [text.primary]tok[/] tail",
    "esc \\[ok\\] [status.error]err[/] [nosuchword]x[/] end",
)


def _markup_frames() -> list[str]:
    """Render each parsed markup line into a golden display-list frame.

    Position ``x`` folds every covering span through ``Style.merge`` (the
    spans in these inputs never overlap, so the fold order is moot), and
    the emitted cells pin the byte-domain span semantics across runtimes.
    """

    table = TokenTable()
    for name, style in _MARKUP_TOKENS.items():
        assert table.define(name, style)
    lines: list[str] = []
    for seq, raw in enumerate(_MARKUP_INPUTS, start=1):
        result = parse_markup(raw, table)
        canvas = Canvas(Size(len(result.text), 1))
        for x, grapheme in enumerate(result.text):
            style = Style()
            for span in result.spans:
                if span.start <= x < span.end:
                    style = style.merge(span.style)
            canvas.set_cell(Point(x, 0), Cell(grapheme=grapheme, style=style))
        frame = replace(display_list_from_canvas(canvas), seq=seq, epoch=0)
        lines.append(frame.serialize())
    return lines


def test_markup_golden_frames() -> None:
    expected = "".join(line + "\n" for line in _markup_frames())
    path = _GOLDEN_DIR / "sty_markup.jsonl"
    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected, encoding="utf-8")
        return
    assert path.exists(), (
        f"missing golden file {path} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
    assert path.read_text(encoding="utf-8") == expected, (
        f"markup frame stream diverged from {path} "
        f"(regenerate with AVUI_UPDATE_GOLDEN=1)"
    )

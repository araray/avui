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
    Hyperlink,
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


# AVUI-STY-009 link attribute: ``link="<uri>"`` opens a hyperlink span
# (last link in a tag wins, nested tags override, enclosed words inherit),
# and the extraction is pure. Byte-parity twin:
# ``cpp/tests/style/test_style_markup.cpp``.
def test_link_attribute_grammar_and_inheritance() -> None:
    table = TokenTable()
    assert table.define("title.em", Style(attrs=Attr.BOLD))

    result = parse_markup('[bold link="https://x.example/a"]hi[/]', table)
    assert result.text == "hi"
    assert result.diagnostics == ()
    assert len(result.spans) == 1
    assert result.spans[0].style == Style(
        attrs=Attr.BOLD, link=Hyperlink("https://x.example/a")
    )
    assert (result.spans[0].start, result.spans[0].end) == (0, 2)

    # A link-only tag is a valid tag: no unknown-word diagnostic.
    result = parse_markup('[link="https://x.example/b"]go[/]', table)
    assert result.text == "go"
    assert result.diagnostics == ()
    assert result.spans[0].style == Style(link=Hyperlink("https://x.example/b"))

    # Nested link tags override inside and resume outside; a nested
    # attr-only tag inherits the enclosing link.
    result = parse_markup('[link="https://outer"]a[link="https://inner"]b[/]c[/]', table)
    assert result.text == "abc"
    assert result.diagnostics == ()
    assert len(result.spans) == 2
    inner, outer = result.spans
    assert (inner.start, inner.end) == (1, 2)
    assert inner.style.link == Hyperlink("https://inner")
    assert (outer.start, outer.end) == (0, 3)
    assert outer.style.link == Hyperlink("https://outer")

    result = parse_markup('[link="https://outer"]a[bold]b[/]c[/]', table)
    assert result.diagnostics == ()
    assert [(span.start, span.end, span.style) for span in result.spans] == [
        (1, 2, Style(attrs=Attr.BOLD, link=Hyperlink("https://outer"))),
        (0, 3, Style(link=Hyperlink("https://outer"))),
    ]

    # The last link attribute in one tag wins.
    result = parse_markup('[link="https://one" link="https://two"]x[/]', table)
    assert result.spans[0].style.link == Hyperlink("https://two")

    # Purity: identical inputs parse to equal results.
    first = parse_markup('[bold link="https://p"]q[/]', table)
    second = parse_markup('[bold link="https://p"]q[/]', table)
    assert first == second

    # Baseline without links is untouched.
    result = parse_markup("[bold title.em]x[/]", table)
    assert result.diagnostics == ()
    assert result.spans[0].style == Style(attrs=Attr.BOLD)

    # The escape path is unaffected by the attribute scan.
    result = parse_markup('\\[link="x"]', table)
    assert result.text == '[link="x"]'
    assert result.diagnostics == ()


# AVUI-STY-009 link attribute rejects: a ``blink="..."`` value, an
# empty value, single quotes, and identifier-prefixed forms stay unknown
# words; an unknown word alongside a valid link aborts the whole tag.
def test_link_attribute_rejects_malformed_tags() -> None:
    table = TokenTable()

    def literal(raw: str, word: str) -> None:
        result = parse_markup(raw, table)
        assert result.text == raw, raw
        assert result.diagnostics[0].code == "markup.unknown_word", raw
        assert result.diagnostics[0].context == word, raw
        assert result.diagnostics[-1].code == "markup.unterminated_tag", raw

    literal('[blink="https://x"]hi[/]', 'blink="https://x"')
    literal('[link=""]x[/]', 'link=""')
    literal("[link='https://x']y[/]", "link='https://x'")
    literal('[mylink="x"]y[/]', 'mylink="x"')

    # An unknown word alongside a valid link aborts the whole tag.
    literal('[bold link="https://x" bogus]hi[/]', "bogus")

    # A URI containing ] is inexpressible: the segment cuts at the
    # first ], the word goes unknown, and the tag renders literally.
    literal('[link="https://a]b"]x[/]', 'link="https://a')

    # A non-ASCII identifier character before link= extracts the link but
    # leaves an unknown word, so the tag renders literally; both runtimes
    # must agree the diagnostic context is the leftover word alone.
    literal('[élink="https://x"]y[/]', "é")

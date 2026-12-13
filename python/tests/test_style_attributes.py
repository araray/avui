"""AVUI-STY-008 conformance: the nine-member attribute core.

Covers the widened attribute set (BOLD, DIM, ITALIC, UNDERLINE, REVERSE,
BLINK, STRIKE, UNDERLINE_DOUBLE, CONCEAL) on both the Python IntFlag and
its display-list JSON spellings, the SGR-21 degradation policy, and the
shared attribute corpus at ``cpp/tests/style/data/attr_corpus.jsonl``
(byte-parity twin: ``cpp/tests/style/test_style_attributes.cpp``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.errors import ArgumentError
from avui.render import Attr, Color, Style, degrade_attrs
from avui.render.display_list import style_from_json, style_to_json
from avui.style.theme import _ATTR_NAMES, _attrs_from_json, _attrs_to_json

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ATTR_CORPUS = _REPO_ROOT / "cpp/tests/style/data/attr_corpus.jsonl"

_LEGACY_WORDS = (
    "bold",
    "dim",
    "italic",
    "underline",
    "reverse",
    "blink",
    "strike",
)


def _attrs_from_words(words: list[str]) -> Attr:
    table = dict(_ATTR_NAMES)
    attrs = Attr.NONE
    for word in words:
        attrs |= table[word]
    return attrs


def test_attr_flag_gains_the_two_new_bits() -> None:
    assert Attr.UNDERLINE_DOUBLE == 1 << 7
    assert Attr.CONCEAL == 1 << 8
    assert len(_ATTR_NAMES) == 9
    assert {word for word, _ in _ATTR_NAMES} == set(_LEGACY_WORDS) | {
        "underline-double",
        "conceal",
    }


def test_merge_semantics_unchanged_for_new_bits() -> None:
    base = Style(fg=Color.named(3), attrs=Attr.BOLD)
    overlay = Style(attrs=Attr.CONCEAL | Attr.UNDERLINE_DOUBLE)
    merged = base.merge(overlay)
    assert merged.fg == Color.named(3)
    assert merged.attrs == Attr.BOLD | Attr.CONCEAL | Attr.UNDERLINE_DOUBLE


def test_display_list_json_emits_new_keys_only_when_set() -> None:
    legacy = style_to_json(Style(attrs=_attrs_from_words(list(_LEGACY_WORDS))))

    assert "underline-double" not in legacy["attrs"]
    assert "conceal" not in legacy["attrs"]
    full = style_to_json(
        Style(
            attrs=_attrs_from_words(
                list(_LEGACY_WORDS) + ["underline-double", "conceal"]
            )
        )
    )
    assert full["attrs"]["underline-double"] is True
    assert full["attrs"]["conceal"] is True


def test_display_list_json_round_trips_every_member() -> None:
    attrs = _attrs_from_words(
        list(_LEGACY_WORDS) + ["underline-double", "conceal"])
    assert style_from_json(style_to_json(Style(attrs=attrs))) == Style(
        attrs=attrs
    )
    # Absent new keys default to False on ingest (legacy keys stay strict).
    encoded = style_to_json(Style(attrs=Attr.BOLD))
    assert "underline-double" not in encoded["attrs"]
    assert "conceal" not in encoded["attrs"]
    assert style_from_json(encoded).attrs == Attr.BOLD
    # Present-but-wrong-typed new keys stay strict booleans.
    encoded["attrs"]["conceal"] = 1
    with pytest.raises(Exception):
        style_from_json(encoded)


def test_theme_attr_names_round_trip_new_spellings() -> None:
    attrs = _attrs_from_words(["underline-double", "conceal", "bold"])
    assert _attrs_to_json(attrs) == ["bold", "underline-double", "conceal"]
    assert _attrs_from_json(["bold", "underline-double", "conceal"]) == attrs


def test_degrade_attrs_swaps_double_underline_without_sgr21() -> None:
    attrs = Attr.UNDERLINE_DOUBLE | Attr.BOLD
    assert (
        degrade_attrs(attrs, double_underline_supported=False)
        == Attr.UNDERLINE | Attr.BOLD
    )
    assert (
        degrade_attrs(attrs, double_underline_supported=True) is attrs
        or degrade_attrs(attrs, double_underline_supported=True) == attrs
    )


def test_degrade_attrs_never_degrades_conceal() -> None:
    attrs = Attr.CONCEAL | Attr.UNDERLINE_DOUBLE | Attr.STRIKE
    degraded = degrade_attrs(attrs, double_underline_supported=False)
    assert degraded & Attr.CONCEAL
    assert degraded & Attr.STRIKE
    assert not degraded & Attr.UNDERLINE_DOUBLE
    assert degraded & Attr.UNDERLINE


def test_degrade_attrs_rejects_wrong_types() -> None:
    # TypeError matches the degrade_color/degrade_style boundary posture.
    with pytest.raises(TypeError):
        degrade_attrs("bold", double_underline_supported=False)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        degrade_attrs(Attr.BOLD, double_underline_supported="no")  # type: ignore[arg-type]


def test_attribute_corpus_replays() -> None:
    lines = _ATTR_CORPUS.read_text(encoding="utf-8").splitlines()
    assert lines, "attribute corpus must exist"
    for line in lines:
        entry = json.loads(line)
        attrs = _attrs_from_words(entry["words"])
        assert int(attrs) == entry["bits"], entry["comment"]
        encoded = style_to_json(Style(attrs=attrs))["attrs"]
        assert encoded == entry["json"], entry["comment"]
        assert style_from_json(
            {"fg": None, "bg": None, "attrs": entry["json"]}
        ).attrs == attrs
        for case in entry["degrade"]:
            degraded = degrade_attrs(
                attrs,
                double_underline_supported=case["double_underline_supported"],
            )
            assert _attrs_to_json(degraded) == case["words"], (
                entry["comment"],
                case["comment"],
            )

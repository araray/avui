"""AVUI-STY-011 conformance: programmatic theme derivation.

Replays the shared derivation corpus at
``cpp/tests/style/data/derivation_corpus.jsonl`` (byte-parity twin:
``cpp/tests/style/test_style_derivation.cpp``) and pins the derivation
contract beyond it: the named luminosity-spread constant, seed-kind
resolution, the DEFAULT-seed failure record, purity, the STY-007 install
walkthrough, and the cross-runtime golden frame replay.
"""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path

import pytest

from avui.backend import (
    CapabilityProfile,
    ColorCapabilities,
    ColorLevel,
    UnicodeCapabilities,
)
from avui.core import Point, Size
from avui.errors import ArgumentError
from avui.render import (
    Cell,
    Canvas,
    Color,
    DamageSet,
    degrade_style,
    display_list_from_canvas,
)
from avui.style import (
    LUMINOSITY_SPREAD,
    StyleEngine,
    compile_theme,
    derive_theme,
    select_glyph_set,
)
from avui.style.theme import Theme

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DERIVATION_CORPUS = _REPO_ROOT / "cpp/tests/style/data/derivation_corpus.jsonl"
_GOLDEN_DIR = _REPO_ROOT / "tests" / "golden" / "display-lists"


def _corpus_cases() -> list[dict]:
    lines = _DERIVATION_CORPUS.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line]


def _seed_from_spec(spec: dict) -> Color:
    if spec["kind"] == "rgb":
        return Color.rgb(spec["r"], spec["g"], spec["b"])
    if spec["kind"] == "named":
        return Color.named(spec["n"])
    return Color.indexed(spec["i"])


def _capabilities() -> CapabilityProfile:
    return CapabilityProfile(
        color=ColorCapabilities(level=ColorLevel.TRUECOLOR, no_color=False),
        unicode=UnicodeCapabilities(utf8=True),
    )


def test_luminosity_spread_is_a_named_constant() -> None:
    assert LUMINOSITY_SPREAD == 0.15


@pytest.mark.parametrize(
    "case",
    _corpus_cases(),
    ids=lambda case: f"{case['name']}-{case['seed']['kind']}-{case['dark']}",
)
def test_derivation_corpus_pins_the_ladder(case: dict) -> None:
    seed = _seed_from_spec(case["seed"])
    theme = derive_theme(case["name"], seed, dark=case["dark"])

    # The fixed token vocabulary, exactly, with the corpus-pinned ladder.
    assert sorted(theme.tokens.names) == sorted(case["tokens"])
    for token, channels in case["tokens"].items():
        style = theme.tokens.find(token)
        assert style is not None, token
        assert style.fg == Color.rgb(*channels), token

    # Byte-stable serialization + round trip + purity (§F5 invariants).
    serialized = theme.serialize()
    assert serialized == case["theme_json"]
    assert Theme.deserialize(serialized) == theme
    again = derive_theme(case["name"], seed, dark=case["dark"])
    assert again.serialize() == serialized


def test_default_seed_fails_structured() -> None:
    with pytest.raises(ArgumentError) as info:
        derive_theme("nope", Color.default())
    context = dict(info.value.context)
    assert context["code"] == "style.invalid_seed_color"
    assert context["kind"] == "default"
    assert context["parameter"] == "seed"
    assert context["source"] == "avui.style.derive_theme"


def test_derive_theme_type_guards() -> None:
    with pytest.raises(ArgumentError):
        derive_theme("x", object())  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        derive_theme("x", Color.rgb(1, 2, 3), dark="yes")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        derive_theme("", Color.rgb(1, 2, 3))


def test_derived_theme_compiles_and_installs_atomically() -> None:
    first = compile_theme(derive_theme("install-check", Color.rgb(124, 58, 237)))
    assert first.theme is not None
    engine = StyleEngine(first.theme, _capabilities())
    damage = DamageSet(Size(80, 24))

    second = compile_theme(
        derive_theme("install-check-2", Color.rgb(9, 137, 207))
    )
    assert second.theme is not None
    engine.apply_theme_change(second.theme, damage)

    assert engine.theme_epoch == 1
    assert engine.cached_nodes == 0
    assert damage.full
    assert engine.theme.name == "install-check-2"


def _derived_frames() -> list[str]:
    caps = _capabilities()
    frames: list[str] = []
    seq = 0
    for dark in (True, False):
        compiled = compile_theme(
            derive_theme("wairu-preview", Color.rgb(124, 58, 237), dark=dark)
        )
        assert compiled.theme is not None
        theme = compiled.theme
        seq += 1
        glyphs = select_glyph_set(theme.glyph_sets, theme.requested_glyph_set, caps)
        style = degrade_style(theme.defaults, ColorLevel.TRUECOLOR)
        canvas = Canvas(Size(10, 3))
        rows = (
            glyphs.top_left + glyphs.horizontal * 8 + glyphs.top_right,
            glyphs.vertical + "avui " + glyphs.selected_mark + "  "
            + glyphs.vertical,
            glyphs.bottom_left + glyphs.horizontal * 8 + glyphs.bottom_right,
        )
        for y, row in enumerate(rows):
            for x, grapheme in enumerate(row):
                canvas.set_cell(Point(x, y), Cell(grapheme=grapheme, style=style))
        frame = replace(display_list_from_canvas(canvas), seq=seq, epoch=0)
        frames.append(frame.serialize())
    return frames


def test_derived_theme_golden_frames() -> None:
    expected = "".join(line + "\n" for line in _derived_frames())
    path = _GOLDEN_DIR / "sty_derived.jsonl"
    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected, encoding="utf-8")
        return
    assert path.exists(), (
        f"missing golden file {path} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
    assert path.read_text(encoding="utf-8") == expected, (
        f"derived theme frame stream diverged from {path} "
        f"(regenerate with AVUI_UPDATE_GOLDEN=1)"
    )

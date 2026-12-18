"""Bundled theme catalog: manifest pinning, loaders, selection, goldens (STY-010).

Golden frames pin state glyphs per theme across MONO..TRUECOLOR
(AVUI-A11Y-002)."""

from __future__ import annotations

from dataclasses import replace
import hashlib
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
from avui.config.plain_render import compile_initial_theme
from avui.config.source import SourceDocument
from avui.core import Point, Size
from avui.errors import ArgumentError
from avui.render import (
    Attr,
    Cell,
    Canvas,
    Color,
    DamageSet,
    display_list_from_canvas,
    degrade_style,
)
from avui.runtime import PostResult, RuntimeQueue
from avui.style import (
    CompiledTheme,
    GlyphSetKind,
    StyleEngine,
    builtin_theme_names,
    load_builtin_theme,
    select_glyph_set,
)
from avui.tags import TagIndex

REPO = Path(__file__).resolve().parents[2]
SOURCE_THEMES = REPO / "resources" / "themes"
PACKAGE_THEMES = REPO / "python" / "avui" / "resources" / "themes"
MANIFEST_PATH = SOURCE_THEMES / "avui.themes.v1.json"
GOLDEN_DIR = REPO / "tests" / "golden" / "display-lists"

CATALOG_NAMES = (
    "avui-default",
    "avui-light",
    "avui-high-contrast",
    "solarized-dark",
    "solarized-light",
    "gruvbox-dark",
    "nord",
    "dracula",
    "monokai",
    "flexoki",
)

LEVELS = (
    ColorLevel.MONO,
    ColorLevel.COLORS_8,
    ColorLevel.COLORS_16,
    ColorLevel.COLORS_256,
    ColorLevel.TRUECOLOR,
)
KINDS = (
    GlyphSetKind.ASCII,
    GlyphSetKind.LIGHT,
    GlyphSetKind.HEAVY,
    GlyphSetKind.DOUBLE,
    GlyphSetKind.ROUNDED,
    GlyphSetKind.DASHED,
)


def capabilities(
    level: ColorLevel = ColorLevel.TRUECOLOR,
) -> CapabilityProfile:
    return CapabilityProfile(
        color=ColorCapabilities(level=level, no_color=False),
        unicode=UnicodeCapabilities(utf8=True),
    )


def test_manifest_pins_catalog_files_in_both_trees() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["schema"] == "avui.themes/v1"
    entries = manifest["themes"]
    assert [entry["name"] for entry in entries] == list(CATALOG_NAMES)
    assert builtin_theme_names() == CATALOG_NAMES
    for entry in entries:
        packaged = PACKAGE_THEMES / entry["file"]
        sourced = SOURCE_THEMES / entry["file"]
        payload = packaged.read_bytes()
        assert payload == sourced.read_bytes(), entry["file"]
        assert entry["bytes"] == len(payload)
        assert entry["sha256"] == hashlib.sha256(payload).hexdigest()


def test_load_builtin_theme_compiles_and_caches() -> None:
    for name in CATALOG_NAMES:
        theme = load_builtin_theme(name)
        assert isinstance(theme, CompiledTheme)
        assert theme.name == name
        assert any(glyph.kind is GlyphSetKind.ASCII for glyph in theme.glyph_sets)

    nord = load_builtin_theme("nord")
    assert nord.defaults.fg == Color.rgb(236, 239, 244)
    assert nord.defaults.bg == Color.rgb(46, 52, 64)
    assert load_builtin_theme("nord") is nord

    contrast = load_builtin_theme("avui-high-contrast")
    assert contrast.defaults.attrs == Attr.BOLD

    forced = load_builtin_theme("nord", force_ascii=True)
    assert forced is not nord
    assert forced.requested_glyph_set is GlyphSetKind.ASCII
    assert forced.glyph_sets == nord.glyph_sets


def test_unknown_builtin_theme_is_structured_error() -> None:
    with pytest.raises(ArgumentError) as failure:
        load_builtin_theme("no-such-theme")
    assert failure.value.context == {
        "code": "theme.unknown_builtin",
        "name": "no-such-theme",
        "parameter": "name",
        "source": "avui.style.load_builtin_theme",
    }


def test_declared_selection_resolves_catalog_without_authored_file(
    tmp_path: Path,
) -> None:
    document = SourceDocument({"app": {"viewport": {"width": 80, "height": 24}}})
    config = tmp_path / "never-written.yaml"
    theme = compile_initial_theme(document, config, "nord", False, TagIndex())
    assert isinstance(theme, CompiledTheme)
    assert theme.name == "nord"
    assert theme.defaults.fg == Color.rgb(236, 239, 244)
    assert not config.exists()


def test_inline_theme_outranks_catalog(tmp_path: Path) -> None:
    document = SourceDocument(
        {
            "themes": [
                {
                    "name": "nord",
                    "styles": {
                        "tokens": {"accent": {"fg": {"r": 9, "g": 8, "b": 7}}},
                        "defaults": {"fg": {"token": "accent"}},
                        "glyphs": {"requested": "light", "sets": ["ascii", "light"]},
                    },
                }
            ]
        }
    )
    theme = compile_initial_theme(
        document, tmp_path / "app.yaml", "nord", False, TagIndex()
    )
    assert theme.name == "nord"
    assert theme.defaults.fg == Color.rgb(9, 8, 7)


def test_catalog_theme_installs_atomically() -> None:
    engine = StyleEngine(load_builtin_theme("avui-default"), capabilities())
    queue = RuntimeQueue()
    damage = DamageSet(Size(80, 24))
    assert (
        engine.post_theme_change(queue, load_builtin_theme("nord"), damage)
        is PostResult.ACCEPTED
    )
    assert engine.theme.name == "avui-default" and not damage.full
    queue.drain()
    assert engine.theme.name == "nord"
    assert engine.theme_epoch == 1 and damage.full
    assert engine.cached_nodes == 0 and engine.full_damage_requested
    assert engine.take_full_damage_request()
    assert not engine.take_full_damage_request()


def _theme_frames(theme: CompiledTheme) -> list[str]:
    caps = capabilities()
    lines: list[str] = []
    seq = 0
    for kind in KINDS:
        for level in LEVELS:
            seq += 1
            glyphs = select_glyph_set(theme.glyph_sets, kind, caps)
            style = degrade_style(theme.defaults, level)
            canvas = Canvas(Size(10, 3))
            rows = (
                glyphs.top_left + glyphs.horizontal * 8 + glyphs.top_right,
                glyphs.vertical + "avui " + glyphs.selected_mark + "  " + glyphs.vertical,
                glyphs.bottom_left + glyphs.horizontal * 8 + glyphs.bottom_right,
            )
            for y, row in enumerate(rows):
                for x, grapheme in enumerate(row):
                    canvas.set_cell(Point(x, y), Cell(grapheme=grapheme, style=style))
            frame = replace(display_list_from_canvas(canvas), seq=seq, epoch=0)
            lines.append(frame.serialize())
    return lines


@pytest.mark.parametrize("name", CATALOG_NAMES)
def test_theme_golden_frames(name: str) -> None:
    expected = "".join(line + "\n" for line in _theme_frames(load_builtin_theme(name)))
    path = GOLDEN_DIR / f"sty_theme_{name}.jsonl"
    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected, encoding="utf-8")
        return
    assert path.exists(), (
        f"missing golden file {path} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
    assert path.read_text(encoding="utf-8") == expected, (
        f"theme frame stream diverged from {path} "
        f"(regenerate with AVUI_UPDATE_GOLDEN=1)"
    )

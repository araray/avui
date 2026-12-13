"""Theme scopes: registry, nearest-root resolution, overflow, seam (STY-012)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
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
    Style,
    display_list_from_canvas,
)
from avui.runtime import PostResult, RuntimeQueue
from avui.style import (
    MAX_THEME_SCOPES,
    CompiledTheme,
    DiagnosticSeverity,
    StyleEngine,
    load_builtin_theme,
)
from avui.tags import Provenance, Tag, TagAssignment
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import Label

REPO = Path(__file__).resolve().parents[2]
GOLDEN_DIR = REPO / "tests" / "golden" / "display-lists"


@dataclass(slots=True)
class StyledNode:
    identifier: str
    type_name: str
    tag_assignments: list[TagAssignment] = field(default_factory=list)
    parent: "StyledNode | None" = None
    children: list["StyledNode"] = field(default_factory=list)
    states: set[str] = field(default_factory=set)
    instance_style: object | None = None
    stale: bool = False

    def add(self, identifier: str, type_name: str) -> "StyledNode":
        child = StyledNode(identifier, type_name, parent=self)
        self.children.append(child)
        return child

    def assign(self, raw: str) -> None:
        self.tag_assignments.append(TagAssignment(Tag.parse(raw), Provenance.CODE))

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


def capabilities() -> CapabilityProfile:
    return CapabilityProfile(
        color=ColorCapabilities(level=ColorLevel.TRUECOLOR, no_color=False),
        unicode=UnicodeCapabilities(utf8=True),
    )


def node_tree() -> tuple[StyledNode, StyledNode, StyledNode, StyledNode]:
    root = StyledNode("root", "Root")
    pane = root.add("pane", "Pane")
    leaf = pane.add("leaf", "Leaf")
    chrome = root.add("chrome", "Chrome")
    return root, pane, leaf, chrome


def scoped_engine() -> tuple[StyleEngine, StyledNode, StyledNode, StyledNode, StyledNode]:
    engine = StyleEngine(load_builtin_theme("avui-default"), capabilities())
    root, pane, leaf, chrome = node_tree()
    return engine, root, pane, leaf, chrome


NORD_FG = Color.rgb(236, 239, 244)
NORD_BG = Color.rgb(46, 52, 64)


def test_scope_resolution_selects_nearest_scope_root() -> None:
    engine, root, pane, leaf, chrome = scoped_engine()
    nord = load_builtin_theme("nord")
    dracula = load_builtin_theme("dracula")

    # Unscoped: everything resolves from the global (default) theme.
    assert engine.resolve(pane) == Style()
    assert engine.resolve(leaf) == Style()

    engine.set_theme_scope(pane, nord)
    assert engine.resolve(pane).fg == NORD_FG
    assert engine.resolve(leaf).fg == NORD_FG
    assert engine.resolve(chrome) == Style()
    assert engine.theme_scope(pane) is nord
    assert engine.theme_scope(leaf) is None

    # A scope closer to the leaf wins on the ancestor walk.
    engine.set_theme_scope(root, dracula)
    assert engine.resolve(root).fg == dracula.defaults.fg
    assert engine.resolve(chrome).fg == dracula.defaults.fg
    assert engine.resolve(leaf).fg == NORD_FG
    assert engine.resolve(pane).fg == NORD_FG

    # Releasing the nearest scope falls back to the next one up the walk.
    engine.set_theme_scope(pane, None)
    assert engine.resolve(leaf).fg == dracula.defaults.fg

    # Releasing the outer scope falls back to the global theme.
    engine.set_theme_scope(root, None)
    assert engine.resolve(chrome) == Style()
    assert engine.theme_scope(root) is None


def test_scope_registry_overflow_is_visible() -> None:
    engine = StyleEngine(load_builtin_theme("avui-default"), capabilities())
    nord = load_builtin_theme("nord")
    holders = [StyledNode(f"n{i}", "N") for i in range(MAX_THEME_SCOPES)]
    for node in holders:
        engine.set_theme_scope(node, nord)
    assert engine.theme_scope(holders[0]) is nord
    baseline = engine.stats

    extra = StyledNode("extra", "Extra")
    engine.set_theme_scope(extra, nord)
    # Drop-newest: the refused scope never registers; overflow is visible.
    assert engine.theme_scope(extra) is None
    assert len(engine._theme_scopes) == MAX_THEME_SCOPES
    after = engine.stats
    assert after.scope_overflows == baseline.scope_overflows + 1
    assert after.subtree_invalidations == baseline.subtree_invalidations
    diagnostics = engine.scope_overflow_diagnostics
    assert len(diagnostics) == 1
    assert diagnostics[0].code == "style.scope_overflow"
    assert diagnostics[0].severity is DiagnosticSeverity.WARNING
    assert "extra" in diagnostics[0].context

    # Re-scoping an already-registered node is not growth: no overflow.
    engine.set_theme_scope(holders[0], load_builtin_theme("dracula"))
    assert engine.stats.scope_overflows == after.scope_overflows
    assert engine.resolve(holders[0]).fg == load_builtin_theme("dracula").defaults.fg

    # The retention cap keeps the most recent overflow diagnostics.
    for i in range(MAX_THEME_SCOPES + 10):
        engine.set_theme_scope(StyledNode(f"x{i}", "X"), nord)
    assert engine.stats.scope_overflows == after.scope_overflows + MAX_THEME_SCOPES + 10
    assert len(engine.scope_overflow_diagnostics) == 64


def test_global_theme_change_invalidates_scoped_entries_same_pass() -> None:
    engine, _, pane, leaf, _ = scoped_engine()
    nord = load_builtin_theme("nord")
    engine.set_theme_scope(pane, nord)
    assert engine.resolve(leaf).fg == NORD_FG
    assert engine.cached_nodes > 0

    engine.apply_theme_change(load_builtin_theme("gruvbox-dark"))
    assert engine.theme_epoch == 1
    assert engine.cached_nodes == 0
    assert engine.full_damage_requested
    # The scope itself survives; only its cached resolutions dropped.
    assert engine.theme_scope(pane) is nord
    assert engine.resolve(leaf).fg == NORD_FG


def test_scope_change_is_queue_bound() -> None:
    engine, _, pane, leaf, _ = scoped_engine()
    nord = load_builtin_theme("nord")
    queue = RuntimeQueue()
    damage = DamageSet(Size(80, 24))

    assert (
        engine.post_theme_scope_change(queue, pane, nord, damage)
        is PostResult.ACCEPTED
    )
    assert engine.theme_scope(pane) is None  # nothing applied before the drain
    queue.drain()
    assert engine.theme_scope(pane) is nord
    assert engine.resolve(leaf).fg == NORD_FG
    assert damage.full

    assert (
        engine.post_theme_scope_change(queue, pane, None, damage)
        is PostResult.ACCEPTED
    )
    queue.drain()
    assert engine.theme_scope(pane) is None
    assert engine.resolve(leaf) == Style()

    with pytest.raises(ArgumentError):
        engine.post_theme_scope_change(object(), pane, nord)  # type: ignore[arg-type]


def test_release_on_unscoped_node_is_inert() -> None:
    engine, _, pane, _, _ = scoped_engine()
    baseline = engine.stats
    engine.set_theme_scope(pane, None)
    assert engine.stats == baseline
    assert not engine.full_damage_requested
    assert engine.theme_scope(pane) is None
    engine.release_theme_scope(pane)
    assert engine.stats == baseline


def test_widget_seam_materializes_and_releases_scopes() -> None:
    queue = RuntimeQueue()
    engine = StyleEngine(load_builtin_theme("avui-default"), capabilities())
    tree = WidgetTree(WidgetTreeConfig(queue, style_engine=engine))
    nord = load_builtin_theme("nord")

    root = Label(WidgetConfig("root"))
    pane = Label(WidgetConfig("pane"))
    chrome = Label(WidgetConfig("chrome"))
    root.add_child(pane)
    root.add_child(chrome)
    tree.mount_root(root)

    pane.set_theme_scope(nord)
    assert engine.theme_scope(pane) is nord
    assert pane.resolved_style().fg == NORD_FG
    assert pane.resolved_style().bg == NORD_BG
    assert chrome.resolved_style().fg is None
    assert pane.set_theme_scope(nord) is False  # idempotent
    assert pane.set_theme_scope(None) is True
    assert engine.theme_scope(pane) is None
    assert pane.resolved_style().fg is None

    # A scope chosen before mounting materializes at mount time.
    late = Label(WidgetConfig("late"))
    assert late.set_theme_scope(nord) is True
    assert late.theme_scope() is nord
    tree.mount_root(late)
    assert engine.theme_scope(late) is nord
    assert late.resolved_style().fg == NORD_FG

    # Destruction clears the registration idempotently.
    tree.unmount("late")
    assert engine.theme_scope(late) is None
    tree.unmount("late")  # already gone: no error
    assert engine.theme_scope(late) is None


def _scope_frames() -> list[str]:
    engine, _, pane, leaf, chrome = scoped_engine()
    nord = load_builtin_theme("nord")
    engine.set_theme_scope(pane, nord)
    pane_style = engine.resolve(pane)
    leaf_style = engine.resolve(leaf)
    chrome_style = engine.resolve(chrome)

    frames: list[str] = []
    for seq in (1, 2):
        if seq == 2:
            engine.set_theme_scope(pane, None)
            pane_style = engine.resolve(pane)
            leaf_style = engine.resolve(leaf)
            chrome_style = engine.resolve(chrome)
        canvas = Canvas(Size(20, 3))
        rows = (
            ("n" * 10, pane_style, "g" * 10, chrome_style),
            ("d" * 10, leaf_style, "D" * 10, chrome_style),
            ("s" * 10, pane_style, "S" * 10, chrome_style),
        )
        for y, (left, left_style, right, right_style) in enumerate(rows):
            for x, grapheme in enumerate(left):
                canvas.set_cell(
                    Point(x, y), Cell(grapheme=grapheme, style=left_style)
                )
            for x, grapheme in enumerate(right):
                canvas.set_cell(
                    Point(x + 10, y), Cell(grapheme=grapheme, style=right_style)
                )
        frame = replace(display_list_from_canvas(canvas), seq=seq, epoch=0)
        frames.append(frame.serialize())
    return frames


def test_theme_scope_golden_frames() -> None:
    expected = "".join(line + "\n" for line in _scope_frames())
    path = GOLDEN_DIR / "sty_theme_scope.jsonl"
    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected, encoding="utf-8")
        return
    assert path.exists(), (
        f"missing golden file {path} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
    assert path.read_text(encoding="utf-8") == expected, (
        f"scope frame stream diverged from {path} "
        f"(regenerate with AVUI_UPDATE_GOLDEN=1)"
    )

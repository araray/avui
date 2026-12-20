"""Native Python semantic style/theme parity and pipeline wiring.

Non-color state indicators under mono degradation (AVUI-A11Y-002) and
reduced-motion blink suppression (AVUI-A11Y-006).

Semantic tokens and bounded selectors, no cascade (AVUI-ARCH-007).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path

import pytest

from avui.backend import (
    CapabilityProfile,
    ColorCapabilities,
    ColorLevel,
    HeadlessBackend,
    HeadlessConfig,
    UnicodeCapabilities,
)
from avui.core import Point, Rect, Size
from avui.errors import ArgumentError
from avui.render import (
    Attr,
    Color,
    ColorKind,
    DamageSet,
    FramePipeline,
    Paintable,
    Painter,
    Style,
    degrade_color,
    degrade_style,
    nearest_system_16,
    nearest_xterm_256,
    xterm_256_rgb,
)
from avui.runtime import PostResult, RuntimeQueue, Scheduler, VirtualClock
from avui.style import (
    BorderWeight,
    ClassRule,
    ColorRef,
    Diagnostic,
    DiagnosticSeverity,
    GlyphSet,
    GlyphSetKind,
    StateIndicator,
    StateOverlay,
    StyleEngine,
    StylePatch,
    TagRule,
    Theme,
    TokenTable,
    compile_selector,
    compile_theme,
    normalize_token_name,
    resolve_base,
    resolve_part,
    resolve_patch,
    select_glyph_set,
    valid_token_name,
)
from avui.style.tokens import MAX_STYLE_DIAGNOSTICS, MAX_STYLE_TOKENS
from avui.tags import Provenance, Tag, TagAssignment, TypeRegistry
from avui.widget import WidgetTree, WidgetTreeConfig

DATA = Path(__file__).parents[2] / "cpp" / "tests" / "tags" / "data"


@dataclass(slots=True)
class StyledNode:
    identifier: str
    type_name: str
    tag_assignments: list[TagAssignment] = field(default_factory=list)
    parent: StyledNode | None = None
    children: list[StyledNode] = field(default_factory=list)
    states: set[str] = field(default_factory=set)
    instance_style: Style | None = None
    stale: bool = False

    def add(self, identifier: str, type_name: str) -> StyledNode:
        child = StyledNode(identifier, type_name, parent=self)
        self.children.append(child)
        return child

    def assign(self, raw: str) -> None:
        self.tag_assignments.append(TagAssignment(Tag.parse(raw), Provenance.CODE))

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


def types(*names: str) -> TypeRegistry:
    registry = TypeRegistry()
    for name in names:
        assert registry.register_type(name)
    return registry


def capabilities(
    level: ColorLevel = ColorLevel.TRUECOLOR,
    utf8: bool = True,
    no_color: bool = False,
) -> CapabilityProfile:
    return CapabilityProfile(
        color=ColorCapabilities(level=level, no_color=no_color),
        unicode=UnicodeCapabilities(utf8=utf8),
    )


def fg(color: Color) -> StylePatch:
    return StylePatch(fg=ColorRef(color=color))


def compiled(theme: Theme, registry: TypeRegistry | None = None):
    result = compile_theme(theme, registry)
    assert result.theme is not None, result.diagnostics
    return result.theme


def test_palette_collision_preserves_text_and_solid_fills() -> None:
    for paper, ink, contrast in ((250, 240, 0), (1, 2, 7)):
        bg = Color.rgb(paper, paper, paper)
        style = Style(Color.rgb(ink, ink, ink), bg, Attr.BOLD)
        reduced = degrade_style(style, ColorLevel.COLORS_8)
        assert reduced.fg == Color.named(contrast)
        assert reduced.bg == degrade_color(bg, ColorLevel.COLORS_8)
        assert reduced.attrs == Attr.BOLD
        assert degrade_style(style, ColorLevel.TRUECOLOR) == style
        solid = degrade_style(Style(bg, bg), ColorLevel.COLORS_8)
        assert solid.fg == solid.bg


def test_color_degradation_matches_cie76_reference_table() -> None:
    cases = (
        (255, 0, 0, 196),
        (0, 255, 0, 46),
        (0, 0, 255, 21),
        (128, 128, 128, 244),
        (255, 255, 255, 231),
        (0, 0, 0, 16),
        (123, 200, 45, 70),
        (200, 60, 120, 125),
        (64, 64, 64, 238),
        (10, 10, 10, 232),
    )
    for red, green, blue, expected in cases:
        assert nearest_xterm_256(red, green, blue) == expected
        assert degrade_color(
            Color.rgb(red, green, blue), ColorLevel.COLORS_256
        ) == Color.indexed(expected)
    assert xterm_256_rgb(196) == (255, 0, 0)
    assert xterm_256_rgb(244) == (128, 128, 128)
    assert nearest_system_16(255, 0, 0) == 9


# Covers AVUI-STY-016: mono keeps every attribute while colors drop
# (no color SGRs downstream); NO_COLOR and reduced-motion BLINK hold the
# same table below.
def test_degradation_ladder_and_mono_attributes() -> None:
    rgb = Color.rgb(123, 200, 45)
    assert degrade_color(rgb, ColorLevel.TRUECOLOR) == rgb
    assert degrade_color(rgb, ColorLevel.COLORS_16) == Color.named(2)
    assert degrade_color(Color.rgb(200, 60, 120), ColorLevel.COLORS_16) == Color.named(
        5
    )
    assert degrade_color(Color.indexed(196), ColorLevel.COLORS_16) == Color.named(9)
    assert degrade_color(Color.named(9), ColorLevel.COLORS_8) == Color.named(1)
    assert degrade_color(Color.named(15), ColorLevel.COLORS_8) == Color.named(7)
    assert degrade_color(Color.indexed(196), ColorLevel.COLORS_8) == Color.named(1)
    source = Style(Color.rgb(1, 2, 3), Color.indexed(244), Attr.BOLD | Attr.UNDERLINE)
    assert degrade_style(source, ColorLevel.MONO) == Style(attrs=source.attrs)
    assert degrade_style(source, ColorLevel.COLORS_256).fg.kind is ColorKind.INDEXED
    with pytest.raises(ValueError):
        xterm_256_rgb(256)


def test_token_names_table_and_patch_resolution() -> None:
    for name in ("surface.default", "text.primary", "a", "a.b.c-d_e0"):
        assert valid_token_name(name)
    for name in ("", ".a", "a.", "a..b", "A.B", "a b", "a:b", "a" * 65):
        assert not valid_token_name(name)
    assert normalize_token_name("Status.Error") == "status.error"

    table = TokenTable()
    diagnostics = []
    base = Style(Color.named(3), Color.named(4), Attr.UNDERLINE)
    assert table.define("Status.Error", base)
    assert table.contains("status.error")
    assert not table.define("bad name", Style(), diagnostics)
    assert diagnostics[0].code == "style.token.name"
    assert table.names == ("status.error",)

    patch = StylePatch(
        token="status.error",
        fg=ColorRef(color=Color.named(9)),
        attrs=Attr.BOLD,
    )
    assert resolve_patch(patch, table) == Style(
        Color.named(9), Color.named(4), Attr.UNDERLINE | Attr.BOLD
    )
    field_ref = StylePatch(fg=ColorRef(token="status.error"))
    assert resolve_patch(field_ref, table).fg == Color.named(3)


def test_unknown_tokens_accumulate_without_crashing() -> None:
    diagnostics = []
    resolved = resolve_patch(
        StylePatch(
            token="no.such.token",
            fg=ColorRef(token="also.missing"),
            bg=ColorRef(color=Color.named(5)),
        ),
        TokenTable(),
        diagnostics,
        "rule '.x'",
    )
    assert [item.code for item in diagnostics] == [
        "style.token.unknown",
        "style.token.unknown",
    ]
    assert all(item.context == "rule '.x'" for item in diagnostics)
    assert resolved == Style(bg=Color.named(5))


def test_token_authoring_normalizes_and_rejects_invalid_public_values() -> None:
    assert ColorRef(token="Text.Primary").token == "text.primary"
    assert StylePatch(token="Status.Error").token == "status.error"

    with pytest.raises(ArgumentError) as normalize_failure:
        normalize_token_name(object())  # type: ignore[arg-type]
    assert normalize_failure.value.context == {
        "parameter": "name",
        "source": "avui.style.normalize_token_name",
    }

    with pytest.raises(ArgumentError) as reference_failure:
        ColorRef(token="bad token")
    assert reference_failure.value.context == {
        "maximum_bytes": 64,
        "maximum_segment_bytes": 32,
        "parameter": "token",
        "source": "avui.style.ColorRef",
    }
    with pytest.raises(ArgumentError, match="cannot contain both"):
        ColorRef(color=Color.named(1), token="text.primary")
    with pytest.raises(ArgumentError) as patch_failure:
        StylePatch(fg=object())  # type: ignore[arg-type]
    assert patch_failure.value.context == {
        "parameter": "fg",
        "source": "avui.style.StylePatch",
    }

    table = TokenTable()
    with pytest.raises(ArgumentError) as define_failure:
        table.define("text.primary", object())  # type: ignore[arg-type]
    assert define_failure.value.context == {
        "parameter": "value",
        "source": "avui.style.TokenTable.define",
    }
    with pytest.raises(ArgumentError, match="diagnostics must be a list"):
        table.define("text.primary", Style(), ())  # type: ignore[arg-type]
    with pytest.raises(ArgumentError) as find_failure:
        table.find(object())  # type: ignore[arg-type]
    assert find_failure.value.context == {
        "parameter": "name",
        "source": "avui.style.TokenTable.find",
    }
    with pytest.raises(ArgumentError) as resolve_failure:
        resolve_patch(StylePatch(), table, context=object())  # type: ignore[arg-type]
    assert resolve_failure.value.context == {
        "parameter": "context",
        "source": "avui.style.resolve_patch",
    }


def test_token_tables_and_diagnostics_have_visible_resource_ceilings() -> None:
    table = TokenTable()
    for index in range(MAX_STYLE_TOKENS):
        assert table.define(f"token.t{index}", Style())
    assert len(table) == MAX_STYLE_TOKENS
    assert table.define("token.t0", Style(attrs=Attr.BOLD))

    diagnostics: list[Diagnostic] = []
    assert not table.define("token.overflow", Style(), diagnostics)
    assert diagnostics[-1].code == "style.token.capacity"
    assert len(table) == MAX_STYLE_TOKENS

    oversized = "x" * 100_000
    assert not table.define(oversized, Style(), diagnostics)
    assert diagnostics[-1].code == "style.token.name"
    assert len(diagnostics[-1].context.encode("utf-8")) <= 4096
    assert len(diagnostics[-1].message.encode("utf-8")) <= 4096
    assert table.find(oversized) is None

    sentinel = Diagnostic(
        DiagnosticSeverity.ERROR,
        "style.test.failure",
        "test",
        "test failure",
        "fix the test",
    )
    saturated = [sentinel] * (MAX_STYLE_DIAGNOSTICS - 1)
    resolve_patch(
        StylePatch(token="missing.one", fg=ColorRef(token="missing.two")),
        TokenTable(),
        saturated,
    )
    assert len(saturated) == MAX_STYLE_DIAGNOSTICS
    assert saturated[-1].code == "style.diagnostics.truncated"


def test_style_diagnostics_are_bounded_and_display_safe() -> None:
    diagnostic = Diagnostic(
        DiagnosticSeverity.ERROR,
        "style.test.failure",
        "\x1b]0;hostile\x07rule\nnext",
        "bad\x1b[31m value\ncontinued",
        "fix\tthis",
    )
    for value in (diagnostic.context, diagnostic.message, diagnostic.hint):
        assert "\x1b" not in value
        assert "\n" not in value
        assert len(value.encode("utf-8")) <= 4096
    with pytest.raises(ArgumentError, match="stable dotted"):
        Diagnostic(
            DiagnosticSeverity.ERROR,
            "NOT STABLE",
            "test",
            "failure",
            "fix it",
        )
    with pytest.raises(ArgumentError, match="byte bound"):
        resolve_patch(StylePatch(), TokenTable(), context="x" * 4097)


def selector_fixture() -> tuple[StyledNode, StyledNode, StyledNode, TypeRegistry]:
    registry = types("View", "Dialog", "Button")
    root = StyledNode("root", "View")
    dialog = root.add("dlg", "Dialog")
    save = dialog.add("save", "Button")
    save.assign("metrics")
    save.states.add("disabled")
    cancel = dialog.add("cancel", "Button")
    return root, save, cancel, registry


def test_style_selector_bounded_surface_and_truth_table() -> None:
    root, save, cancel, registry = selector_fixture()
    for text in (
        "Button",
        ".metrics",
        "#save",
        ":disabled",
        "Button.metrics",
        "Button:disabled",
        "Button#save.metrics:disabled",
        ".a.b",
        "Dialog Button",
        "View Dialog Button.metrics:disabled",
    ):
        assert compile_selector(text, registry).ok, text
    assert compile_selector("Button", registry).selector.matches(save)
    assert compile_selector(".metrics", registry).selector.matches(save)
    assert not compile_selector(".metrics", registry).selector.matches(cancel)
    assert compile_selector("View Button", registry).selector.matches(save)
    assert compile_selector("#root .metrics", registry).selector.matches(save)
    assert not compile_selector("Button Dialog", registry).selector.matches(save)
    cancel.states.add("disabled")
    assert compile_selector(":disabled", registry).selector.matches(cancel)
    unknown = compile_selector("Widget", registry)
    assert unknown.ok and not unknown.selector.matches(save)
    assert any(item.code == "tag.query.unknown_type" for item in unknown.diagnostics)
    assert root.identifier == "root"


def test_style_selector_rejects_every_out_of_surface_construct() -> None:
    registry = types("View", "Dialog", "Button")
    rejected = (
        "Dialog > Button",
        "A + B",
        "A ~ B",
        "Button, Label",
        "Button | Label",
        "!Button",
        "*",
        "agent:*",
        "from(code)",
        "(Button)",
        "type:Button",
        "ev.* @ Button",
        "Button::label",
        "Button[data-x]",
        "Button:nth-child(2)",
        "",
        "   ",
        "Button:",
        ".a..b",
    )
    for text in rejected:
        result = compile_selector(text, registry)
        assert not result.ok and result.diagnostics, text
    assert any(
        item.code == "style.selector.depth"
        for item in compile_selector("A A A A A A A A A", registry).diagnostics
    )


def canonical_nodes() -> tuple[list[StyledNode], TypeRegistry]:
    registry = types("View", "Label", "Table", "Button", "Dialog")
    root = StyledNode("root", "View")
    header = root.add("header", "Label")
    header.assign("prod")
    main = root.add("main", "View")
    metrics = main.add("metrics", "Table")
    for tag in ("prod", "metrics", "agent:planner"):
        metrics.assign(tag)
    metrics.states.add("loading")
    alerts = main.add("alerts", "Table")
    for tag in ("prod", "alerts", "deprecated"):
        alerts.assign(tag)
    refresh = main.add("refresh", "Button")
    refresh.assign("prod")
    refresh.states.add("disabled")
    main.add("help", "Button")
    footer = root.add("footer", "Label")
    footer.assign("os:linux")
    overlay = StyledNode("overlay-root", "Dialog")
    confirm = overlay.add("confirm", "Button")
    confirm.assign("prod")
    confirm.states.add("pressed")
    output: list[StyledNode] = []

    def visit(node: StyledNode) -> None:
        output.append(node)
        for child in node.children:
            visit(child)

    visit(root)
    visit(overlay)
    return output, registry


def test_style_selector_uses_shared_consumer_parity_corpus() -> None:
    nodes, registry = canonical_nodes()
    cases = [
        json.loads(line)
        for line in (DATA / "consumer_parity.jsonl").read_text().splitlines()
        if line
    ]
    assert len(cases) == 12
    for case in cases:
        result = compile_selector(case["style"], registry)
        if "error" in case:
            assert not result.ok
            assert any(item.code == case["error"] for item in result.diagnostics)
            continue
        assert result.selector is not None, case["comment"]
        assert [
            node.identifier for node in nodes if result.selector.matches(node)
        ] == case["expect"]
        if "warn" in case:
            assert any(item.code == case["warn"] for item in result.diagnostics)


def test_theme_validation_non_color_guarantee_and_ascii_requirement() -> None:
    assert compile_theme(Theme(name="default", version="1.0.0")).ok
    missing = compile_theme(Theme())
    assert {item.code for item in missing.diagnostics} >= {
        "style.theme.name",
        "style.theme.version",
    }
    unknown_token = Theme(name="t", version="1")
    unknown_token.tag_rules.append(
        TagRule(".x", StylePatch(fg=ColorRef(token="no.such.token")))
    )
    assert any(
        item.code == "style.token.unknown"
        for item in compile_theme(unknown_token).diagnostics
    )
    bad_selector = Theme(name="t", version="1")
    bad_selector.tag_rules.append(TagRule("A > B"))
    assert any(
        item.code == "style.selector.surface"
        for item in compile_theme(bad_selector).diagnostics
    )

    color_only = Theme(name="t", version="1")
    color_only.overlays[StateOverlay.DISABLED] = fg(Color.named(1))
    color_only.indicators[StateOverlay.DISABLED] = StateIndicator()
    assert any(
        item.code == "style.theme.color_only_state"
        for item in compile_theme(color_only).diagnostics
    )
    with_indicator = Theme(name="t", version="1")
    with_indicator.overlays[StateOverlay.ERROR] = fg(Color.named(1))
    assert compile_theme(with_indicator).ok

    no_ascii = Theme(name="t", version="1", glyph_sets=[GlyphSet.light()])
    assert any(
        item.code == "style.theme.no_ascii_glyphs"
        for item in compile_theme(no_ascii).diagnostics
    )


def test_glyph_sets_select_by_unicode_capability_and_force_ascii() -> None:
    sets = (GlyphSet.ascii(), GlyphSet.light(), GlyphSet.of_kind(GlyphSetKind.HEAVY))
    assert (
        select_glyph_set(sets, GlyphSetKind.HEAVY, capabilities()).kind
        is GlyphSetKind.HEAVY
    )
    assert (
        select_glyph_set(sets, GlyphSetKind.HEAVY, capabilities(utf8=False)).kind
        is GlyphSetKind.ASCII
    )
    assert (
        select_glyph_set(sets, GlyphSetKind.HEAVY, capabilities(), True).kind
        is GlyphSetKind.ASCII
    )
    assert (
        select_glyph_set(sets, GlyphSetKind.DOUBLE, capabilities()).kind
        is GlyphSetKind.ASCII
    )
    assert GlyphSet.ascii().password_mask == "*"
    assert GlyphSet.of_kind(GlyphSetKind.HEAVY).password_mask == "•"
    assert GlyphSet.of_kind(GlyphSetKind.DOUBLE).horizontal == "═"
    assert GlyphSet.of_kind(GlyphSetKind.ROUNDED).top_left == "╭"
    assert GlyphSet.of_kind(GlyphSetKind.DASHED).horizontal == "╌"


def test_theme_canonical_json_round_trip_and_closed_names() -> None:
    theme = Theme(name="round-trip", version="2.1.0")
    theme.tokens.define("text.primary", Style(fg=Color.rgb(220, 220, 220)))
    theme.defaults = StylePatch(token="text.primary")
    theme.class_rules.append(
        ClassRule(
            "button",
            StylePatch(bg=ColorRef(color=Color.named(4)), attrs=Attr.BOLD),
            (("label", StylePatch(attrs=Attr.UNDERLINE)),),
        )
    )
    theme.tag_rules.append(TagRule("Dialog Button", fg(Color.named(2))))
    theme.overlays[StateOverlay.ERROR] = StylePatch(
        bg=ColorRef(color=Color.indexed(196))
    )
    theme.glyph_sets.append(GlyphSet.light())
    theme.requested_glyph_set = GlyphSetKind.LIGHT
    payload = theme.serialize()
    back = Theme.deserialize(payload)
    assert back == theme
    assert back.serialize() == payload
    with pytest.raises(ValueError, match="unknown overlay"):
        Theme.deserialize(
            '{"schema":"avui.theme/v1","name":"t","version":"1",'
            '"overlays":{"bogus":{}}}'
        )
    with pytest.raises(ValueError, match="unknown glyph set"):
        Theme.deserialize(
            '{"schema":"avui.theme/v1","name":"t","version":"1",'
            '"glyphs":{"sets":["gothic"]}}'
        )
    with pytest.raises(ValueError, match="schema"):
        Theme.deserialize('{"schema":"other/v9"}')


def test_theme_inputs_are_copied_and_mutation_is_revalidated() -> None:
    tokens = TokenTable()
    assert tokens.define("text.primary", Style(fg=Color.named(7)))
    class_rules = [ClassRule("primary", fg(Color.named(2)))]
    glyph_sets = [GlyphSet.ascii()]
    theme = Theme(
        name="owned",
        version="1",
        tokens=tokens,
        class_rules=class_rules,
        glyph_sets=glyph_sets,
    )

    assert tokens.define("late.token", Style(fg=Color.named(3)))
    class_rules.append(ClassRule("late"))
    glyph_sets.append(GlyphSet.light())

    assert theme.tokens.names == ("text.primary",)
    assert [rule.class_name for rule in theme.class_rules] == ["primary"]
    assert [glyph.kind for glyph in theme.glyph_sets] == [GlyphSetKind.ASCII]

    theme.overlays.clear()
    with pytest.raises(ArgumentError) as malformed:
        compile_theme(theme)
    assert malformed.value.context == {
        "actual_items": 0,
        "expected_items": len(StateOverlay),
        "parameter": "overlays",
        "source": "avui.style.compile_theme",
    }


def test_theme_json_rejects_ambiguous_or_excessive_input() -> None:
    with pytest.raises(ArgumentError) as duplicate:
        Theme.deserialize('{"schema":"avui.theme/v1","schema":"avui.theme/v1"}')
    assert duplicate.value.context == {
        "duplicate_key_bytes": len("schema"),
        "parameter": "payload",
        "source": "avui.style.Theme.deserialize",
    }

    with pytest.raises(ArgumentError) as non_finite:
        Theme.deserialize('{"schema":"avui.theme/v1","value":NaN}')
    assert non_finite.value.context == {
        "constant": "NaN",
        "parameter": "payload",
        "source": "avui.style.Theme.deserialize",
    }

    with pytest.raises(ArgumentError) as excessive:
        Theme.from_json(
            {
                "schema": Theme.SCHEMA,
                "classes": [{}] * 4097,
            }
        )
    assert excessive.value.context == {
        "maximum_items": 4096,
        "parameter": "classes",
        "source": "avui.style.Theme.from_json",
    }

    with pytest.raises(ArgumentError) as malformed_sets:
        select_glyph_set([object()], GlyphSetKind.ASCII, capabilities())  # type: ignore[list-item]
    assert malformed_sets.value.context == {
        "parameter": "sets[0]",
        "source": "avui.style.select_glyph_set",
    }


def chain_theme() -> tuple[Theme, TypeRegistry]:
    registry = types("View", "Button")
    theme = Theme(name="chain", version="1")
    theme.defaults = fg(Color.named(0))
    theme.class_rules.append(
        ClassRule("button", fg(Color.named(1)), (("label", fg(Color.named(11))),))
    )
    theme.tag_rules.extend(
        (
            TagRule("Button", fg(Color.named(2))),
            TagRule(".attention", fg(Color.named(3))),
        )
    )
    for index, state in enumerate(StateOverlay):
        theme.overlays[state] = fg(Color.named(10 + index))
    return theme, registry


def button(attention: bool = False) -> StyledNode:
    node = StyledNode("b", "Button")
    node.assign("button")
    if attention:
        node.assign("attention")
    return node


def test_fixed_resolution_chain_and_part_tier() -> None:
    theme, registry = chain_theme()
    resolved_theme = compiled(theme, registry)
    node = button(True)
    node.instance_style = Style(fg=Color.named(7))
    node.states.update(("disabled", "error", "selected", "focus"))
    node.stale = True
    assert resolve_base(resolved_theme, node).fg == Color.named(14)
    node.states.remove("focus")
    assert resolve_base(resolved_theme, node).fg == Color.named(13)
    node.states.remove("selected")
    assert resolve_base(resolved_theme, node).fg == Color.named(12)
    node.states.remove("error")
    assert resolve_base(resolved_theme, node).fg == Color.named(11)
    node.stale = False
    assert resolve_base(resolved_theme, node).fg == Color.named(10)
    node.states.remove("disabled")
    assert resolve_base(resolved_theme, node).fg == Color.named(7)
    node.instance_style = Style()
    assert resolve_base(resolved_theme, node).fg == Color.named(3)
    assert resolve_base(resolved_theme, button()).fg == Color.named(2)

    view_class = StyledNode("v", "View")
    view_class.assign("button")
    assert resolve_base(resolved_theme, view_class).fg == Color.named(1)
    bare = StyledNode("x", "View")
    assert resolve_base(resolved_theme, bare).fg == Color.named(0)
    assert resolve_part(resolved_theme, button(), "label").fg == Color.named(11)
    assert resolve_part(resolved_theme, button(), "track") == resolve_base(
        resolved_theme, button()
    )


def test_field_merge_and_declaration_order_are_deterministic() -> None:
    registry = types("View")
    theme = Theme(name="merge", version="1")
    theme.class_rules.append(ClassRule("x", StylePatch(attrs=Attr.BOLD)))
    theme.tag_rules.extend(
        (
            TagRule(
                ".x", StylePatch(fg=ColorRef(color=Color.named(1)), attrs=Attr.ITALIC)
            ),
            TagRule(".x", fg(Color.named(2))),
        )
    )
    node = StyledNode("n", "View")
    node.assign("x")
    result = resolve_base(compiled(theme, registry), node)
    assert result.fg == Color.named(2)
    assert result.attrs == Attr.BOLD | Attr.ITALIC


def engine_theme(color: Color = Color.rgb(255, 0, 0)) -> tuple[Theme, TypeRegistry]:
    registry = types("View", "Button")
    theme = Theme(name="engine-a", version="1")
    theme.defaults = fg(color)
    theme.class_rules.append(ClassRule("button", fg(Color.named(2))))
    return theme, registry


def test_style_engine_cache_invalidation_degradation_and_indicators() -> None:
    theme, registry = engine_theme()
    theme.glyph_sets.append(GlyphSet.light())
    theme.requested_glyph_set = GlyphSetKind.LIGHT
    engine = StyleEngine(compiled(theme, registry), capabilities())
    root = StyledNode("root", "View")
    child = root.add("child", "View")
    grand = child.add("grand", "View")
    sibling = root.add("sibling", "View")
    for node in (root, child, grand, sibling):
        engine.resolve(node)
    engine.resolve_part(child, "label")
    assert engine.stats.misses == 5 and engine.cached_nodes == 4
    engine.resolve(root)
    engine.resolve_part(child, "label")
    assert engine.stats.hits == 2
    engine.invalidate_state(child)
    assert engine.cached_nodes == 2
    engine.resolve(root)
    engine.resolve(sibling)
    engine.resolve(child)
    engine.resolve(grand)
    assert engine.stats.hits == 4 and engine.stats.misses == 7

    engine.set_capabilities(capabilities(ColorLevel.MONO))
    assert engine.resolve(root).fg is None
    engine.set_capabilities(capabilities(no_color=True))
    assert engine.resolve(root).fg is None
    assert engine.indicator(StateOverlay.ERROR).glyph == "✕"
    assert engine.indicator(StateOverlay.ERROR).attrs & Attr.REVERSE
    assert engine.indicator(StateOverlay.FOCUS).border is BorderWeight.HEAVY
    engine.set_capabilities(capabilities(ColorLevel.COLORS_16, utf8=False))
    assert engine.indicator(StateOverlay.ERROR).glyph == "x"


def test_reduced_motion_suppresses_blink_and_invalidates_style_cache() -> None:
    theme, registry = engine_theme()
    theme.defaults = StylePatch(attrs=Attr.BLINK)
    theme.indicators[StateOverlay.ERROR] = StateIndicator(attrs=Attr.BLINK)
    engine = StyleEngine(compiled(theme, registry), capabilities())
    node = StyledNode("root", "View")

    assert engine.resolve(node).attrs & Attr.BLINK
    assert engine.resolve_part(node, "label").attrs & Attr.BLINK
    assert engine.indicator(StateOverlay.ERROR).attrs & Attr.BLINK
    before = engine.stats.full_invalidations

    engine.set_reduced_motion(True)
    assert engine.reduced_motion
    assert engine.stats.full_invalidations == before + 1
    assert not engine.resolve(node).attrs & Attr.BLINK
    assert not engine.resolve_part(node, "label").attrs & Attr.BLINK
    assert not engine.indicator(StateOverlay.ERROR).attrs & Attr.BLINK
    assert engine.full_damage_requested
    assert engine.take_full_damage_request()

    engine.set_reduced_motion(True)
    assert engine.stats.full_invalidations == before + 1
    engine.set_reduced_motion(False)
    assert engine.resolve(node).attrs & Attr.BLINK


def test_widget_tree_propagates_reduced_motion_and_detaches_observer() -> None:
    theme, registry = engine_theme()
    engine = StyleEngine(compiled(theme, registry), capabilities())
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    backend = HeadlessBackend(HeadlessConfig(size=Size(10, 3)))
    backend.initialize()
    pipeline = FramePipeline(backend, clock)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            style_engine=engine,
            pipeline=pipeline,
            scheduler=scheduler,
        )
    )

    scheduler.set_reduced_motion(True)
    assert engine.reduced_motion
    assert pipeline.reduced_motion and pipeline.damage_pending

    tree.close()
    assert pipeline.style_engine is None
    scheduler.set_reduced_motion(False)
    assert engine.reduced_motion and pipeline.reduced_motion


def test_widget_tree_restores_pipeline_style_owner_and_setup_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    theme, registry = engine_theme()
    previous = StyleEngine(compiled(theme, registry), capabilities())
    installed = StyleEngine(
        compiled(replace(theme, name="installed"), registry),
        capabilities(),
    )
    replacement = StyleEngine(
        compiled(replace(theme, name="replacement"), registry),
        capabilities(),
    )
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    backend = HeadlessBackend(HeadlessConfig(size=Size(10, 3)))
    pipeline = FramePipeline(backend, clock)
    pipeline.set_style_engine(previous)

    tree = WidgetTree(
        WidgetTreeConfig(queue, style_engine=installed, pipeline=pipeline)
    )
    assert pipeline.style_engine is installed
    pipeline.set_style_engine(replacement)
    tree.close()
    assert pipeline.style_engine is replacement

    pipeline.set_style_engine(previous)
    restored = WidgetTree(
        WidgetTreeConfig(queue, style_engine=installed, pipeline=pipeline)
    )
    assert pipeline.style_engine is installed
    restored.close()
    assert pipeline.style_engine is previous

    replace_style = pipeline.replace_style_engine_if

    def reject_reduced_motion(_owner: object, _enabled: bool) -> None:
        raise RuntimeError("late tree setup failed")

    def hostile_restore(
        expected: StyleEngine | None,
        prior: StyleEngine | None,
    ) -> bool:
        replace_style(expected, prior)
        raise LookupError("style association cleanup failed")

    monkeypatch.setattr(WidgetTree, "_apply_reduced_motion", reject_reduced_motion)
    monkeypatch.setattr(pipeline, "replace_style_engine_if", hostile_restore)

    with pytest.raises(BaseExceptionGroup) as caught:
        WidgetTree(
            WidgetTreeConfig(
                queue,
                style_engine=installed,
                pipeline=pipeline,
                scheduler=scheduler,
            )
        )

    assert [str(error) for error in caught.value.exceptions] == [
        "late tree setup failed",
        "style association cleanup failed",
    ]
    assert pipeline.style_engine is previous


def test_atomic_theme_change_is_queue_bound_and_requests_full_damage() -> None:
    theme, registry = engine_theme()
    engine = StyleEngine(compiled(theme, registry), capabilities())
    node = button()
    assert engine.resolve(node).fg == Color.named(2)
    changed = replace(theme, name="engine-b")
    changed.class_rules[0] = ClassRule("button", fg(Color.named(5)))
    changed_compiled = compiled(changed, registry)
    queue = RuntimeQueue()
    damage = DamageSet(Size(80, 24))
    assert (
        engine.post_theme_change(queue, changed_compiled, damage) is PostResult.ACCEPTED
    )
    assert engine.theme.name == "engine-a" and not damage.full
    queue.drain()
    assert engine.theme.name == "engine-b"
    assert engine.theme_epoch == 1 and damage.full
    assert engine.cached_nodes == 0 and engine.full_damage_requested
    assert engine.resolve(node).fg == Color.named(5)
    assert engine.take_full_damage_request()
    assert not engine.take_full_damage_request()


class StyledPaintable(Paintable):
    def __init__(self, engine: StyleEngine) -> None:
        self.identifier = "styled"
        self.type_name = "View"
        self.tag_assignments: list[TagAssignment] = []
        self.parent = None
        self.children: list[StyledPaintable] = []
        self.instance_style: Style | None = None
        self.stale = False
        self.states: set[str] = set()
        self.engine = engine

    def pseudo_state(self, name: str) -> bool:
        return name in self.states

    def measure(self, available: Size) -> Size:
        return available

    def arrange(self, final_rect: Rect) -> None:
        del final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(Point(), "x", self.engine.resolve(self))


class ThemeEpochBackend(HeadlessBackend):
    def __init__(self, config: HeadlessConfig) -> None:
        super().__init__(config)
        self.theme_epochs: list[int] = []

    def set_theme_epoch(self, epoch: int) -> None:
        super().set_theme_epoch(epoch)
        self.theme_epochs.append(epoch)


def test_frame_pipeline_stage_two_and_theme_request_repaint_atomically() -> None:
    theme, registry = engine_theme(Color.named(1))
    engine = StyleEngine(compiled(theme, registry), capabilities())
    backend = ThemeEpochBackend(HeadlessConfig(size=Size(10, 3)))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    pipeline.set_style_engine(engine)
    node = StyledPaintable(engine)
    pipeline.mount("styled", node)
    first = pipeline.render_frame()
    assert first is not None and first.commit_succeeded
    assert backend.theme_epochs == [0]
    assert backend.committed_canvas.cell(Point()).style.fg == Color.named(1)
    assert engine.stats.misses == 1 and engine.stats.hits >= 1

    changed = replace(theme, name="changed", defaults=fg(Color.named(5)))
    queue = RuntimeQueue()
    engine.post_theme_change(queue, compiled(changed, registry))
    queue.drain()
    assert pipeline.work_pending
    clock.advance(34)
    second = pipeline.render_frame()
    assert second is not None and second.commit_succeeded
    assert second.damage_rects == 1
    assert backend.committed_canvas.cell(Point()).style.fg == Color.named(5)
    assert backend.theme_epochs == [0, 1]
    assert not engine.full_damage_requested

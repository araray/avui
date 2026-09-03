"""P5 focused structured-error boundary tests for the style packet.

Covers the AVUI-PY-007 conversion of ``avui/style/engine.py``,
``avui/style/resolve.py``, and ``avui/style/selector.py``: every former bare
``TypeError`` raise site now raises the structured, catch-compatible
:class:`avui.errors.ArgumentError` with bounded context, and rejection is
atomic (no cache, stats, theme, epoch, or queue side effects).
"""

from __future__ import annotations

import json

import pytest

from avui.backend import (
    CapabilityProfile,
    ColorCapabilities,
    ColorLevel,
    UnicodeCapabilities,
)
from avui.errors import ArgumentError
from avui.core import Size
from avui.render import DamageSet, Style
from avui.runtime import RuntimeQueue
from avui.style import (
    StateOverlay,
    StyleEngine,
    Theme,
    compile_selector,
    overlay_holds,
    resolve_base,
    resolve_part,
)
from avui.style.theme import CompiledTheme, compile_theme
from avui.tags import Provenance, Tag, TagAssignment, TypeRegistry


class StyledNode:
    """Minimal TaggableNode test double for style-boundary checks."""

    __slots__ = (
        "identifier",
        "type_name",
        "tag_assignments",
        "parent",
        "children",
        "states",
        "instance_style",
        "stale",
    )

    def __init__(self, identifier: str, type_name: str) -> None:
        self.identifier = identifier
        self.type_name = type_name
        self.tag_assignments: list[TagAssignment] = []
        self.parent: StyledNode | None = None
        self.children: list[StyledNode] = []
        self.states: set[str] = set()
        self.instance_style: Style | None = None
        self.stale: object = False

    def assign(self, raw: str) -> None:
        self.tag_assignments.append(TagAssignment(Tag.parse(raw), Provenance.CODE))

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


def capabilities() -> CapabilityProfile:
    return CapabilityProfile(
        color=ColorCapabilities(level=ColorLevel.TRUECOLOR),
        unicode=UnicodeCapabilities(utf8=True),
    )


def compiled_theme() -> CompiledTheme:
    result = compile_theme(Theme(name="boundary", version="1"))
    assert result.theme is not None
    return result.theme


def engine() -> StyleEngine:
    return StyleEngine(compiled_theme(), capabilities())


def node() -> StyledNode:
    root = StyledNode("root", "View")
    root.assign("metrics")
    return root


def assert_structured_argument(error: ArgumentError, parameter: str, source: str) -> None:
    assert error.code == "validation.failed"
    assert error.retry_safe is True
    assert isinstance(error, TypeError)
    assert isinstance(error, ValueError)
    assert error.context["parameter"] == parameter
    assert error.context["source"] == source
    assert len(error.summary) <= 512
    encoded = json.dumps(error.to_error_record(), sort_keys=True)
    assert json.loads(encoded)["schema"] == "avui.error/v1"


def test_engine_construction_rejects_wrong_types_structurally() -> None:
    with pytest.raises(ArgumentError) as theme_failure:
        StyleEngine(object(), capabilities())  # type: ignore[arg-type]
    assert_structured_argument(
        theme_failure.value, "theme", "avui.style.StyleEngine"
    )
    with pytest.raises(ArgumentError) as capability_failure:
        StyleEngine(compiled_theme(), object())  # type: ignore[arg-type]
    assert_structured_argument(
        capability_failure.value, "capabilities", "avui.style.StyleEngine"
    )


def test_resolve_part_rejects_non_string_part_without_cache_effects() -> None:
    engine_under_test = engine()
    widget = node()
    engine_under_test.resolve(widget)
    stats_before = engine_under_test.stats
    with pytest.raises(ArgumentError) as failure:
        engine_under_test.resolve_part(widget, 7)  # type: ignore[arg-type]
    assert_structured_argument(
        failure.value, "part", "avui.style.StyleEngine.resolve_part"
    )
    assert engine_under_test.stats == stats_before
    assert engine_under_test.cached_nodes == 1


def test_set_capabilities_rejects_invalid_profile_atomically() -> None:
    engine_under_test = engine()
    widget = node()
    engine_under_test.resolve(widget)
    stats_before = engine_under_test.stats
    with pytest.raises(ArgumentError) as failure:
        engine_under_test.set_capabilities(object())  # type: ignore[arg-type]
    assert_structured_argument(
        failure.value, "capabilities", "avui.style.StyleEngine.set_capabilities"
    )
    assert engine_under_test.capabilities == capabilities()
    assert engine_under_test.stats == stats_before
    assert engine_under_test.cached_nodes == 1


def test_set_reduced_motion_rejects_non_bool_without_invalidation() -> None:
    engine_under_test = engine()
    widget = node()
    engine_under_test.resolve(widget)
    stats_before = engine_under_test.stats
    with pytest.raises(ArgumentError) as failure:
        engine_under_test.set_reduced_motion("yes")  # type: ignore[arg-type]
    assert_structured_argument(
        failure.value, "enabled", "avui.style.StyleEngine.set_reduced_motion"
    )
    assert engine_under_test.reduced_motion is False
    assert engine_under_test.stats == stats_before
    assert not engine_under_test.full_damage_requested


def test_apply_theme_change_rejects_invalid_input_atomically() -> None:
    engine_under_test = engine()
    widget = node()
    engine_under_test.resolve(widget)
    damage = DamageSet(Size(8, 3))
    stats_before = engine_under_test.stats
    original_theme = engine_under_test.theme

    with pytest.raises(ArgumentError) as theme_failure:
        engine_under_test.apply_theme_change(object(), damage)  # type: ignore[arg-type]
    assert_structured_argument(
        theme_failure.value, "theme", "avui.style.StyleEngine.apply_theme_change"
    )
    with pytest.raises(ArgumentError) as damage_failure:
        engine_under_test.apply_theme_change(compiled_theme(), "damage")  # type: ignore[arg-type]
    assert_structured_argument(
        damage_failure.value, "damage", "avui.style.StyleEngine.apply_theme_change"
    )

    assert engine_under_test.theme is original_theme
    assert engine_under_test.theme_epoch == 0
    assert engine_under_test.cached_nodes == 1
    assert engine_under_test.stats == stats_before
    assert not engine_under_test.full_damage_requested
    assert not damage.full


def test_post_theme_change_rejects_non_queue_before_posting() -> None:
    engine_under_test = engine()
    with pytest.raises(ArgumentError) as failure:
        engine_under_test.post_theme_change(object(), compiled_theme())  # type: ignore[arg-type]
    assert_structured_argument(
        failure.value, "queue", "avui.style.StyleEngine.post_theme_change"
    )
    assert RuntimeQueue().drain() == 0


def test_indicator_rejects_non_state_overlay() -> None:
    engine_under_test = engine()
    with pytest.raises(ArgumentError) as failure:
        engine_under_test.indicator("error")  # type: ignore[arg-type]
    assert_structured_argument(
        failure.value, "state", "avui.style.StyleEngine.indicator"
    )


def test_resolve_base_rejects_invalid_theme_and_hostile_nodes() -> None:
    with pytest.raises(ArgumentError) as theme_failure:
        resolve_base(object(), node())  # type: ignore[arg-type]
    assert_structured_argument(
        theme_failure.value, "theme", "avui.style.resolve_base"
    )

    valid_engine = engine()
    theme = valid_engine.theme

    hostile_style = node()
    hostile_style.instance_style = "not-a-style"
    with pytest.raises(ArgumentError) as style_failure:
        resolve_base(theme, hostile_style)
    assert_structured_argument(
        style_failure.value, "instance_style", "avui.style.resolve_base"
    )

    hostile_stale = node()
    hostile_stale.stale = "yes"
    with pytest.raises(ArgumentError) as stale_failure:
        resolve_base(theme, hostile_stale)
    assert_structured_argument(stale_failure.value, "stale", "avui.style.resolve_base")

    callable_stale = node()
    callable_stale.stale = lambda: "nope"
    with pytest.raises(ArgumentError) as callable_failure:
        resolve_part(theme, callable_stale, "label")
    assert_structured_argument(callable_failure.value, "stale", "avui.style.resolve_base")


def test_resolve_part_and_overlay_holds_reject_invalid_input() -> None:
    theme = engine().theme
    with pytest.raises(ArgumentError) as part_failure:
        resolve_part(theme, node(), 3)  # type: ignore[arg-type]
    assert_structured_argument(
        part_failure.value, "part", "avui.style.resolve_part"
    )
    with pytest.raises(ArgumentError) as overlay_failure:
        overlay_holds("disabled", node())  # type: ignore[arg-type]
    assert_structured_argument(
        overlay_failure.value, "overlay", "avui.style.overlay_holds"
    )
    for overlay in StateOverlay:
        assert overlay_holds(overlay, node()) is False


def test_compile_selector_rejects_non_string_and_bad_registry() -> None:
    with pytest.raises(ArgumentError) as text_failure:
        compile_selector(b"Button")  # type: ignore[arg-type]
    assert_structured_argument(
        text_failure.value, "text", "avui.style.compile_selector"
    )
    with pytest.raises(ArgumentError) as types_failure:
        compile_selector("Button", object())  # type: ignore[arg-type]
    assert_structured_argument(
        types_failure.value, "types", "avui.style.compile_selector"
    )


def test_malformed_selectors_report_bounded_diagnostics_instead_of_raising() -> None:
    registry = TypeRegistry()
    assert registry.register_type("View")
    rejected = ("A > B", "*", "Button:", "", "Button, Label", "Button\x1b[31m")
    for text in rejected:
        result = compile_selector(text, registry)
        assert not result.ok and result.diagnostics, text
    for text in ("A > B", "Button\x1b[31m"):
        result = compile_selector(text, registry)
        for diagnostic in result.diagnostics:
            assert len(diagnostic.text.encode("utf-8")) <= 4096
            assert len(diagnostic.message.encode("utf-8")) <= 4096
            assert "\x1b" not in diagnostic.message


def test_boundary_error_record_is_stable_and_single_line() -> None:
    engine_under_test = engine()
    with pytest.raises(ArgumentError) as failure:
        engine_under_test.resolve_part(node(), 7)  # type: ignore[arg-type]
    error = failure.value
    record = error.to_error_record()
    assert record["code"] == "validation.failed"
    assert record["category"] == "property"
    assert record["sanitized"]["applied"] is True
    assert "\n" not in error.summary
    assert error.serialize() == json.dumps(
        record, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    assert error.serialize() == error.serialize()

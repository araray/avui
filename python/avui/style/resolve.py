"""Fixed style resolution chain (AVUI-STY-003)."""

from __future__ import annotations

from typing import Any

from avui.errors import ArgumentError
from avui.render import Style
from avui.tags import TaggableNode

from .theme import CompiledTheme, StateOverlay


def _instance_style(node: TaggableNode) -> Style | None:
    value: Any = getattr(node, "instance_style", None)
    if callable(value):
        value = value()
    if value is not None and not isinstance(value, Style):
        raise ArgumentError(
            "node instance_style must be a Style or None",
            parameter="instance_style",
            source="avui.style.resolve_base",
        )
    return value


def _stale(node: TaggableNode) -> bool:
    value: Any = getattr(node, "stale", False)
    if callable(value):
        value = value()
    if type(value) is not bool:
        raise ArgumentError(
            "node stale projection must be a boolean",
            parameter="stale",
            source="avui.style.resolve_base",
        )
    return value


def overlay_holds(overlay: StateOverlay, node: TaggableNode) -> bool:
    if not isinstance(overlay, StateOverlay):
        raise ArgumentError(
            "overlay must be a StateOverlay",
            parameter="overlay",
            source="avui.style.overlay_holds",
        )
    if overlay is StateOverlay.DISABLED:
        return node.pseudo_state("disabled")
    if overlay is StateOverlay.STALE:
        return _stale(node)
    if overlay is StateOverlay.ERROR:
        return node.pseudo_state("error")
    if overlay is StateOverlay.SELECTED:
        return node.pseudo_state("selected")
    return node.pseudo_state("focus")


def resolve_base(theme: CompiledTheme, node: TaggableNode) -> Style:
    if not isinstance(theme, CompiledTheme):
        raise ArgumentError(
            "resolve_base requires a CompiledTheme",
            parameter="theme",
            source="avui.style.resolve_base",
        )
    resolved = theme.defaults
    for selector, style in theme.class_rules:
        if selector.matches(node):
            resolved = resolved.merge(style)
    for selector, style in theme.tag_rules:
        if selector.matches(node):
            resolved = resolved.merge(style)
    instance = _instance_style(node)
    if instance is not None:
        resolved = resolved.merge(instance)
    for index, overlay in enumerate(StateOverlay):
        if overlay_holds(overlay, node):
            resolved = resolved.merge(theme.overlays[index])
    return resolved


def resolve_part(theme: CompiledTheme, node: TaggableNode, part: str) -> Style:
    if not isinstance(part, str):
        raise ArgumentError(
            "style part must be a string",
            parameter="part",
            source="avui.style.resolve_part",
        )
    resolved = resolve_base(theme, node)
    for rule in theme.class_part_rules:
        if rule.part == part and rule.selector.matches(node):
            resolved = resolved.merge(rule.style)
    return resolved

"""Cached style resolution and atomic invalidation service."""

from __future__ import annotations

from dataclasses import dataclass, replace

from avui.backend.capabilities import CapabilityProfile, ColorLevel
from avui.errors import ArgumentError
from avui.render import Attr, DamageSet, Style, degrade_style
from avui.runtime import Lane, Message, PostResult, RuntimeQueue
from avui.tags import TaggableNode

from .resolve import resolve_base, resolve_part
from .theme import (
    CompiledTheme,
    GlyphSet,
    StateIndicator,
    StateOverlay,
    select_glyph_set,
)
from .tokens import Diagnostic, DiagnosticSeverity, TokenTable


def _engine_argument(
    message: str,
    parameter: str,
    source: str,
) -> ArgumentError:
    return ArgumentError(message, parameter=parameter, source=source)


# --- Theme scopes (AVUI-STY-012; file 11 §F6) ---
# Closed bounds: the scope registry is capped with visible overflow
# (drop-newest, diagnostic + counter), and the ancestor walk is
# depth-bounded so a malformed parent chain cannot spin.
MAX_THEME_SCOPES = 1024
MAX_THEME_SCOPE_DEPTH = 64
MAX_SCOPE_OVERFLOW_DIAGNOSTICS = 64


@dataclass(frozen=True, slots=True)
class CacheStats:
    hits: int = 0
    misses: int = 0
    subtree_invalidations: int = 0
    full_invalidations: int = 0
    scope_overflows: int = 0


@dataclass(slots=True)
class _CacheEntry:
    base: Style | None = None
    parts: dict[str, Style] | None = None

    def part_cache(self) -> dict[str, Style]:
        if self.parts is None:
            self.parts = {}
        return self.parts


class StyleEngine:
    def __init__(
        self,
        theme: CompiledTheme,
        capabilities: CapabilityProfile,
    ) -> None:
        if not isinstance(theme, CompiledTheme):
            raise _engine_argument(
                "style engine theme must be a CompiledTheme",
                "theme",
                "avui.style.StyleEngine",
            )
        if not isinstance(capabilities, CapabilityProfile):
            raise _engine_argument(
                "style engine capabilities must be a CapabilityProfile",
                "capabilities",
                "avui.style.StyleEngine",
            )
        self._theme = theme
        self._capabilities = capabilities
        self._theme_epoch = 0
        self._reduced_motion = False
        self._cache: dict[int, tuple[TaggableNode, _CacheEntry]] = {}
        self._theme_scopes: dict[int, tuple[TaggableNode, CompiledTheme]] = {}
        self._scope_overflow_diagnostics: list[Diagnostic] = []
        self._stats = CacheStats()
        self._full_damage_requested = False

    @property
    def theme(self) -> CompiledTheme:
        return self._theme

    @property
    def capabilities(self) -> CapabilityProfile:
        return self._capabilities

    @property
    def theme_epoch(self) -> int:
        return self._theme_epoch

    @property
    def reduced_motion(self) -> bool:
        return self._reduced_motion

    @property
    def stats(self) -> CacheStats:
        return self._stats

    @property
    def tokens(self) -> TokenTable:
        """The global theme's token vocabulary (markup consumers, STY-012)."""
        return self._theme.tokens

    @property
    def cached_nodes(self) -> int:
        return len(self._cache)

    @property
    def full_damage_requested(self) -> bool:
        return self._full_damage_requested

    def take_full_damage_request(self) -> bool:
        requested = self._full_damage_requested
        self._full_damage_requested = False
        return requested

    def _entry(self, node: TaggableNode) -> _CacheEntry:
        key = id(node)
        current = self._cache.get(key)
        if current is not None and current[0] is node:
            return current[1]
        entry = _CacheEntry()
        self._cache[key] = (node, entry)
        return entry

    def _level(self) -> ColorLevel:
        return (
            ColorLevel.MONO
            if self._capabilities.color.no_color
            else self._capabilities.color.level
        )

    def _apply_motion_policy(self, style: Style) -> Style:
        if not self._reduced_motion:
            return style
        return replace(style, attrs=style.attrs & ~Attr.BLINK)

    def _scoped_theme_for(self, node: TaggableNode) -> CompiledTheme | None:
        """Nearest scoped ancestor (AVUI-STY-012 §F6), depth-bounded."""
        current: TaggableNode | None = node
        depth = 0
        while current is not None and depth < MAX_THEME_SCOPE_DEPTH:
            entry = self._theme_scopes.get(id(current))
            if entry is not None and entry[0] is current:
                return entry[1]
            current = current.parent
            depth += 1
        return None

    def _theme_for(self, node: TaggableNode) -> CompiledTheme:
        scoped = self._scoped_theme_for(node)
        return scoped if scoped is not None else self._theme

    def resolve(self, node: TaggableNode) -> Style:
        entry = self._entry(node)
        if entry.base is not None:
            self._stats = replace(self._stats, hits=self._stats.hits + 1)
            return entry.base
        self._stats = replace(self._stats, misses=self._stats.misses + 1)
        entry.base = self._apply_motion_policy(
            degrade_style(
                resolve_base(self._theme_for(node), node), self._level()
            )
        )
        return entry.base

    def resolve_part(self, node: TaggableNode, part: str) -> Style:
        if not isinstance(part, str):
            raise _engine_argument(
                "style part must be a string",
                "part",
                "avui.style.StyleEngine.resolve_part",
            )
        parts = self._entry(node).part_cache()
        cached = parts.get(part)
        if cached is not None:
            self._stats = replace(self._stats, hits=self._stats.hits + 1)
            return cached
        self._stats = replace(self._stats, misses=self._stats.misses + 1)
        resolved = self._apply_motion_policy(
            degrade_style(
                resolve_part(self._theme_for(node), node, part), self._level()
            )
        )
        parts[part] = resolved
        return resolved

    def _erase_subtree(self, node: TaggableNode) -> None:
        current = self._cache.get(id(node))
        if current is not None and current[0] is node:
            del self._cache[id(node)]
        for child in node.children:
            self._erase_subtree(child)

    def invalidate_state(self, node: TaggableNode) -> None:
        self._erase_subtree(node)
        self._stats = replace(
            self._stats,
            subtree_invalidations=self._stats.subtree_invalidations + 1,
        )

    def invalidate_tree(self) -> None:
        self._cache.clear()
        self._stats = replace(
            self._stats,
            full_invalidations=self._stats.full_invalidations + 1,
        )

    def set_capabilities(self, capabilities: CapabilityProfile) -> None:
        if not isinstance(capabilities, CapabilityProfile):
            raise _engine_argument(
                "capabilities must be a CapabilityProfile",
                "capabilities",
                "avui.style.StyleEngine.set_capabilities",
            )
        self._capabilities = capabilities
        self.invalidate_tree()

    def set_reduced_motion(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise _engine_argument(
                "reduced-motion flag must be a boolean",
                "enabled",
                "avui.style.StyleEngine.set_reduced_motion",
            )
        if enabled == self._reduced_motion:
            return
        self._reduced_motion = enabled
        self.invalidate_tree()
        self._full_damage_requested = True

    def apply_theme_change(
        self,
        theme: CompiledTheme,
        damage: DamageSet | None = None,
    ) -> None:
        if not isinstance(theme, CompiledTheme):
            raise _engine_argument(
                "theme change requires a CompiledTheme",
                "theme",
                "avui.style.StyleEngine.apply_theme_change",
            )
        if damage is not None and not isinstance(damage, DamageSet):
            raise _engine_argument(
                "theme damage target must be a DamageSet or None",
                "damage",
                "avui.style.StyleEngine.apply_theme_change",
            )
        self._theme = theme
        self._cache.clear()
        self._theme_epoch += 1
        self._stats = replace(
            self._stats,
            full_invalidations=self._stats.full_invalidations + 1,
        )
        self._full_damage_requested = True
        if damage is not None:
            damage.promote_full()

    def post_theme_change(
        self,
        queue: RuntimeQueue,
        theme: CompiledTheme,
        damage: DamageSet | None = None,
    ) -> PostResult:
        if not isinstance(queue, RuntimeQueue):
            raise _engine_argument(
                "theme change queue must be a RuntimeQueue",
                "queue",
                "avui.style.StyleEngine.post_theme_change",
            )
        return queue.post(
            Message(
                Lane.INTERNAL,
                lambda: self.apply_theme_change(theme, damage),
            )
        )

    # --- Theme scopes (AVUI-STY-012; file 11 §F6) ---

    def _record_scope_overflow(self, node: TaggableNode) -> None:
        self._scope_overflow_diagnostics.append(
            Diagnostic(
                DiagnosticSeverity.WARNING,
                "style.scope_overflow",
                f"widget {getattr(node, 'identifier', '<anonymous>')}",
                "theme scope registry is full; the newest scope was dropped",
                "release a scoped subtree before scoping another widget",
            )
        )
        del self._scope_overflow_diagnostics[:-MAX_SCOPE_OVERFLOW_DIAGNOSTICS]
        self._stats = replace(
            self._stats,
            scope_overflows=self._stats.scope_overflows + 1,
        )

    def set_theme_scope(
        self,
        node: TaggableNode,
        theme: CompiledTheme | None,
        damage: DamageSet | None = None,
    ) -> None:
        """Pin (or release) a subtree's theme (writer-side, STY-012)."""
        if theme is not None and not isinstance(theme, CompiledTheme):
            raise _engine_argument(
                "theme scope must be a CompiledTheme or None",
                "theme",
                "avui.style.StyleEngine.set_theme_scope",
            )
        if damage is not None and not isinstance(damage, DamageSet):
            raise _engine_argument(
                "theme scope damage target must be a DamageSet or None",
                "damage",
                "avui.style.StyleEngine.set_theme_scope",
            )
        key = id(node)
        current = self._theme_scopes.get(key)
        registered = current is not None and current[0] is node
        if theme is None:
            if not registered:
                return  # clearing an unscoped subtree is a no-op
            del self._theme_scopes[key]
        else:
            if registered and current is not None and current[1] is theme:
                return  # same scope: nothing changes
            if not registered and len(self._theme_scopes) >= MAX_THEME_SCOPES:
                # Registry full: drop-newest with visible overflow.
                self._record_scope_overflow(node)
                return
            self._theme_scopes[key] = (node, theme)
        self.invalidate_state(node)
        self._full_damage_requested = True
        if damage is not None:
            damage.promote_full()

    def release_theme_scope(self, node: TaggableNode) -> None:
        """Registry-only removal for destruction; idempotent, no side effects."""
        key = id(node)
        current = self._theme_scopes.get(key)
        if current is not None and current[0] is node:
            del self._theme_scopes[key]

    def theme_scope(self, node: TaggableNode) -> CompiledTheme | None:
        """The node's own scope registration, if any (STY-012)."""
        entry = self._theme_scopes.get(id(node))
        if entry is not None and entry[0] is node:
            return entry[1]
        return None

    @property
    def scope_overflow_diagnostics(self) -> tuple[Diagnostic, ...]:
        return tuple(self._scope_overflow_diagnostics)

    def post_theme_scope_change(
        self,
        queue: RuntimeQueue,
        node: TaggableNode,
        theme: CompiledTheme | None,
        damage: DamageSet | None = None,
    ) -> PostResult:
        if not isinstance(queue, RuntimeQueue):
            raise _engine_argument(
                "theme scope change queue must be a RuntimeQueue",
                "queue",
                "avui.style.StyleEngine.post_theme_scope_change",
            )
        return queue.post(
            Message(
                Lane.INTERNAL,
                lambda: self.set_theme_scope(node, theme, damage),
            )
        )

    def glyphs(self, force_ascii: bool = False) -> GlyphSet:
        return select_glyph_set(
            self._theme.glyph_sets,
            self._theme.requested_glyph_set,
            self._capabilities,
            force_ascii,
        )

    def indicator(
        self,
        state: StateOverlay,
        force_ascii: bool = False,
    ) -> StateIndicator:
        if not isinstance(state, StateOverlay):
            raise _engine_argument(
                "indicator state must be a StateOverlay",
                "state",
                "avui.style.StyleEngine.indicator",
            )
        indicator = self._theme.indicators[list(StateOverlay).index(state)]
        glyph = indicator.glyph
        if glyph is None:
            glyphs = self.glyphs(force_ascii)
            if state is StateOverlay.ERROR:
                glyph = glyphs.error_mark
            elif state is StateOverlay.STALE:
                glyph = glyphs.stale_mark
            elif state is StateOverlay.SELECTED:
                glyph = glyphs.selected_mark
        attrs = (
            indicator.attrs & ~Attr.BLINK
            if self._reduced_motion
            else indicator.attrs
        )
        return replace(indicator, glyph=glyph, attrs=attrs)

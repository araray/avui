"""Native stable-key, virtualized TreeView (AVUI-WID-022/028..031)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
import json
import math
from typing import Any, cast
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Point, Rect, Size
from avui.core.persistence import JsonValue
from avui.data import ModelError, StableKey, TreeModel
from avui.errors import ArgumentError
from avui.events import EventContext, EventRouter
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Attr, Painter
from avui.style import GlyphSetKind, select_glyph_set
from avui.text import graphemes, sanitize, text_width
from avui.widget import (
    DataWidget,
    ERROR_MARKER,
    LOADING_PLACEHOLDER,
    InvalidationClass,
    PersistenceField,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    WidgetConfig,
    WidgetError,
)

from .text import ellipsize
from .virtualization import (
    KeyedCursor,
    KeyedScrollAnchor,
    SelectionSet,
    VisibleRange,
    compute_visible_range,
)


MAX_TREE_LABEL_BYTES = 64 * 1024
MAX_BRANCH_MESSAGE_BYTES = 512
_WHEEL_ROWS = 3
_INT32_MAX = (1 << 31) - 1

KeyToken = tuple[str, bool | int | float | str]


class TreeBranchState(str, Enum):
    READY = "ready"
    LOADING = "loading"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class VisibleTreeNode:
    key: StableKey
    depth: int = 0
    position_in_set: int = 1
    set_size: int = 1
    last_sibling: bool = True


@dataclass(frozen=True, slots=True)
class _BranchStatus:
    key: StableKey
    state: TreeBranchState
    message: str = ""


@dataclass(frozen=True, slots=True)
class _TreeGlyphs:
    branch: str
    last_branch: str
    horizontal: str
    collapsed: str
    expanded: str


def _bounded_text_bytes(value: str, maximum: int) -> str:
    used = 0
    output: list[str] = []
    for cluster in graphemes(value):
        encoded = len(cluster.encode("utf-8"))
        if used + encoded > maximum:
            break
        output.append(cluster)
        used += encoded
    return "".join(output)


def _safe_line(value: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise ArgumentError(
            "tree-view text must be a string",
            parameter="value",
            source="avui.widgets.tree_view._safe_line",
        )
    return _bounded_text_bytes(sanitize(value).replace("\n", " "), maximum)


def _stable_key(value: object) -> StableKey:
    if type(value) not in {bool, int, float, str}:
        raise ModelError("tree-view key must be a non-null JSON scalar")
    if type(value) is float and not math.isfinite(value):
        raise ModelError("tree-view key must be a finite JSON number")
    return cast(StableKey, deepcopy(value))


def _key_token(key: StableKey) -> KeyToken:
    if type(key) is bool:
        return ("boolean", key)
    if type(key) in {int, float}:
        return ("number", key)
    return ("string", key)


def _key_token_or_none(value: object) -> KeyToken | None:
    try:
        return _key_token(_stable_key(value))
    except ModelError:
        return None


def _key_sort(key: StableKey) -> tuple[int, bool | int | float | str]:
    if type(key) is bool:
        return (0, key)
    if type(key) in {int, float}:
        return (1, key)
    return (2, key)


def _json_text(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _normalize_connectors(value: str) -> str:
    if value != "auto":
        try:
            GlyphSetKind(value)
        except ValueError as error:
            raise PropertyError(
                "tree-view.connectors: expected auto, ascii, light, heavy, "
                "double, rounded, or dashed"
            ) from error
    return value


def _normalize_indent(value: int) -> int:
    if not 1 <= value <= 16:
        raise PropertyError("tree-view.indent: expected an integer in [1, 16]")
    return value


def _tree_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise ArgumentError(
            "TreeView requires a WidgetConfig",
            parameter="config",
            source="avui.widgets.TreeView.__init__",
        )
    return replace(
        config,
        type_name="TreeView" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "tree",
        focusable=True,
    )


def _tree_glyphs(kind: GlyphSetKind) -> _TreeGlyphs:
    if kind is GlyphSetKind.ASCII:
        return _TreeGlyphs("|", "+", "-", "+", "-")
    if kind is GlyphSetKind.HEAVY:
        return _TreeGlyphs("┣", "┗", "━", "▸", "▾")
    if kind is GlyphSetKind.DOUBLE:
        return _TreeGlyphs("╠", "╚", "═", "▸", "▾")
    if kind is GlyphSetKind.DASHED:
        return _TreeGlyphs("├", "└", "╌", "▸", "▾")
    return _TreeGlyphs("├", "└", "─", "▸", "▾")


def _payload(context: EventContext, name: str) -> object:
    payload = context.event.payload
    return payload.get(name) if isinstance(payload, Mapping) else None


def _payload_string(context: EventContext, name: str) -> str:
    value = _payload(context, name)
    return value if isinstance(value, str) else ""


def _payload_int(context: EventContext, name: str) -> int:
    value = _payload(context, name)
    return value if type(value) is int else 0


class TreeView(DataWidget):
    """Virtualized hierarchy over a bounded indexed :class:`TreeModel`."""

    def __init__(
        self,
        config: WidgetConfig,
        model: TreeModel | str | None = None,
        *,
        node_key: str = "id",
    ) -> None:
        if isinstance(model, str):
            if node_key != "id":
                raise ArgumentError(
                    "tree-view node key cannot be supplied twice",
                    parameter="node_key",
                    source="avui.widgets.TreeView.__init__",
                )
            node_key = model
            model = None
        if model is not None and not isinstance(model, TreeModel):
            raise ArgumentError(
                "tree-view.model must be a TreeModel",
                parameter="model",
                source="avui.widgets.TreeView.__init__",
            )
        super().__init__(_tree_config(config))
        self._owned_model = model is None
        self._model = (
            model if model is not None else TreeModel(f"{config.id}.model", node_key)
        )
        self._projection: list[VisibleTreeNode] = []
        self._positions: dict[KeyToken, int] = {}
        self._expanded: dict[KeyToken, StableKey] = {}
        self._loaded: dict[KeyToken, StableKey] = {}
        self._branch_status: dict[KeyToken, _BranchStatus] = {}
        self._cursor = KeyedCursor()
        self._scroll = KeyedScrollAnchor()
        self._selection = SelectionSet()
        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []

        host = self.properties
        self._lazy = Property(
            host,
            "lazy",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._indent = Property(
            host,
            "indent",
            PropertyDeclaration(
                int,
                2,
                normalize=_normalize_indent,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._connectors = Property(
            host,
            "connectors",
            PropertyDeclaration(
                str,
                "auto",
                normalize=_normalize_connectors,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )

        self.declare_interaction_dimension("cursor", ("none", "present"), "none")
        self.declare_interaction_dimension("selected", ("none", "some"), "none")
        self.declare_interaction_dimension("expanded", ("none", "some"), "none")
        self.declare_persistence_field(
            PersistenceField("expanded_keys", "array", [], Sensitivity.PUBLIC)
        )
        self.declare_persistence_field(
            PersistenceField("selection_keys", "array", [], Sensitivity.PUBLIC)
        )
        self._lazy.add_observer(self._lazy_changed)

        owner = weakref.ref(self)

        def model_changed(_model: object) -> None:
            selected = owner()
            if selected is not None:
                selected._note_model_change()

        self._model_subscription = self._model.subscribe(model_changed)
        self._model_finalizer = weakref.finalize(
            self, self._model.unsubscribe, self._model_subscription
        )
        self._rebuild_projection()

    @property
    def lazy_property(self) -> Property[bool]:
        return self._lazy

    @property
    def indent_property(self) -> Property[int]:
        return self._indent

    @property
    def connectors_property(self) -> Property[str]:
        return self._connectors

    @property
    def model(self) -> TreeModel:
        return self._model

    @property
    def owns_model(self) -> bool:
        return self._owned_model

    @property
    def lazy(self) -> bool:
        return self._lazy.get()

    def set_lazy(self, value: bool) -> bool:
        return self._lazy.set(value)

    @property
    def indent(self) -> int:
        return self._indent.get()

    def set_indent(self, value: int) -> bool:
        return self._indent.set(value)

    @property
    def connectors(self) -> str:
        return self._connectors.get()

    def set_connectors(self, value: str) -> bool:
        return self._connectors.set(value)

    @property
    def visible_node_count(self) -> int:
        return len(self._projection)

    @property
    def visible_keys(self) -> tuple[StableKey, ...]:
        return tuple(deepcopy(node.key) for node in self._projection)

    @property
    def cursor_key(self) -> StableKey | None:
        return self._cursor.key

    @property
    def cursor_row(self) -> int:
        return self._cursor.row

    @property
    def scroll_row(self) -> int:
        return self._scroll.row

    @property
    def scroll_anchor(self) -> StableKey | None:
        return self._scroll.key

    @property
    def selection(self) -> SelectionSet:
        return self._selection

    @property
    def expanded_keys(self) -> tuple[StableKey, ...]:
        return tuple(
            deepcopy(key) for key in sorted(self._expanded.values(), key=_key_sort)
        )

    def capture_persistence_field(self, key: str) -> JsonValue:
        if key == "expanded_keys":
            return list(self.expanded_keys)
        if key == "selection_keys":
            return list(self._selection.keys)
        return super().capture_persistence_field(key)

    def restore_persistence_field(self, key: str, value: JsonValue) -> None:
        if key not in {"expanded_keys", "selection_keys"}:
            super().restore_persistence_field(key, value)
            return
        if not isinstance(value, list):
            raise WidgetError("tree-view.persistence: keys must be an array")
        restored_keys = [
            cast(StableKey, item)
            for item in value
            if type(item) in {bool, int, float, str}
        ]
        if key == "expanded_keys":
            self._expanded.clear()
            for restored in restored_keys:
                if self._model.contains(restored) and self._expandable(restored):
                    self._expanded[_key_token(restored)] = deepcopy(restored)
            self._rebuild_projection()
            return
        self._selection.clear()
        for restored in restored_keys:
            if self._model.contains(restored):
                self._selection.select(restored)
        self.set_interaction("selected", "none" if self._selection.empty else "some")
        self.mark_invalidated(InvalidationClass.PAINT)

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "connector",
            "disclosure",
            "cursor",
            "selected",
            "branch-loading",
            "branch-error",
        )

    def _lazy_changed(self, _old: bool, value: bool) -> None:
        if not value:
            self._branch_status.clear()
            self._loaded.clear()
            for token, key in tuple(self._expanded.items()):
                if not self._model.children_of(key):
                    del self._expanded[token]
        self._rebuild_projection()

    def _key_at(self, row: int) -> StableKey:
        return deepcopy(self._projection[row].key)

    def _find_visible_key(self, key: StableKey) -> int | None:
        return self._positions.get(_key_token(key))

    def _label_for(self, key: StableKey) -> str:
        value = self._model.get(key)
        if value is None:
            return ""
        for field in ("label", "name"):
            if field in value:
                return _safe_line(_json_text(value[field]), MAX_TREE_LABEL_BYTES)
        return _safe_line(_json_text(key), MAX_TREE_LABEL_BYTES)

    def _lazy_candidate(self, key: StableKey) -> bool:
        token = _key_token(key)
        if not self.lazy or token in self._loaded or bool(self._model.children_of(key)):
            return False
        value = self._model.get(key)
        if value is None:
            return False
        hint = value.get("has_children")
        return type(hint) is bool and hint

    def _expandable(self, key: StableKey) -> bool:
        token = _key_token(key)
        return (
            bool(self._model.children_of(key))
            or self._lazy_candidate(key)
            or token in self._branch_status
        )

    def _disclosure_x(self, node: VisibleTreeNode) -> int:
        return min(node.depth * self.indent, _INT32_MAX)

    def _rebuild_projection(self) -> None:
        pending: list[tuple[StableKey, int, int, int, bool]] = []
        roots = self._model.roots
        for index in range(len(roots), 0, -1):
            pending.append(
                (roots[index - 1], 0, index, len(roots), index == len(roots))
            )
        self._projection.clear()
        self._positions.clear()
        while pending:
            key, depth, position, set_size, last = pending.pop()
            row = len(self._projection)
            self._positions[_key_token(key)] = row
            self._projection.append(
                VisibleTreeNode(key, depth, position, set_size, last)
            )
            if _key_token(key) not in self._expanded:
                continue
            children = self._model.children_of(key)
            for index in range(len(children), 0, -1):
                pending.append(
                    (
                        children[index - 1],
                        depth + 1,
                        index,
                        len(children),
                        index == len(children),
                    )
                )
        self._reconcile_identity()
        if self.presentation_state in {
            PresentationState.NORMAL,
            PresentationState.EMPTY,
        }:
            self.set_presentation_state(
                PresentationState.EMPTY
                if self._model.size == 0
                else PresentationState.NORMAL
            )
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _reconcile_identity(self) -> None:
        self._selection.prune(self._model.contains_key)
        self._cursor.reanchor(
            len(self._projection), self._key_at, self._find_visible_key
        )
        self._scroll.reanchor(
            len(self._projection), self._key_at, self._find_visible_key
        )
        self.set_interaction(
            "cursor", "present" if self._cursor.key is not None else "none"
        )
        self.set_interaction("selected", "none" if self._selection.empty else "some")
        self.set_interaction("expanded", "none" if not self._expanded else "some")
        self._keep_cursor_visible()

    def is_expanded(self, key: object) -> bool:
        token = _key_token_or_none(key)
        return token is not None and token in self._expanded

    def branch_state(self, key: object) -> TreeBranchState:
        token = _key_token_or_none(key)
        status = None if token is None else self._branch_status.get(token)
        return TreeBranchState.READY if status is None else status.state

    def branch_error(self, key: object) -> str:
        token = _key_token_or_none(key)
        status = None if token is None else self._branch_status.get(token)
        return "" if status is None else status.message

    @property
    def visible_range(self) -> VisibleRange:
        return compute_visible_range(
            len(self._projection),
            self._scroll.row,
            self.content_rect.size.height,
        )

    def expand(self, key: object) -> bool:
        stable = _stable_key(key)
        if not self._model.contains(stable) or not self._expandable(stable):
            return False
        token = _key_token(stable)
        status = self._branch_status.get(token)
        retry = (
            token in self._expanded
            and status is not None
            and status.state is TreeBranchState.ERROR
        )
        if token in self._expanded and not retry:
            return False
        self._expanded[token] = stable
        loading = False
        if self._lazy_candidate(stable):
            self._branch_status[token] = _BranchStatus(stable, TreeBranchState.LOADING)
            loading = True
        self._rebuild_projection()
        if self.mounted:
            row = self._find_visible_key(stable)
            level = 1 if row is None else self._projection[row].depth + 1
            self.emit_event(
                "tree.node_expanded",
                {"key": stable, "level": level, "loading": loading},
            )
        return True

    def collapse(self, key: object) -> bool:
        stable = _stable_key(key)
        token = _key_token(stable)
        if token not in self._expanded:
            return False
        row = self._find_visible_key(stable)
        level = 1 if row is None else self._projection[row].depth + 1
        del self._expanded[token]
        self._rebuild_projection()
        if self.mounted:
            self.emit_event("tree.node_collapsed", {"key": stable, "level": level})
        return True

    def toggle(self, key: object) -> bool:
        return self.collapse(key) if self.is_expanded(key) else self.expand(key)

    def expand_cursor(self) -> bool:
        key = self._cursor.key
        if key is None:
            return False
        if self.expand(key):
            return True
        return self.is_expanded(key) and self.move_cursor_child()

    def collapse_cursor(self) -> bool:
        key = self._cursor.key
        return False if key is None else self.collapse(key) or self.move_cursor_parent()

    def toggle_cursor(self) -> bool:
        key = self._cursor.key
        return key is not None and self.toggle(key)

    def _keep_cursor_visible(self) -> None:
        if not self.content_rect.size.height:
            return
        if not self._projection or self._cursor.key is None:
            return
        viewport = max(1, self.content_rect.size.height)
        if self._cursor.row < self._scroll.row:
            self._scroll.scroll_to(
                self._cursor.row, len(self._projection), self._key_at
            )
        elif self._cursor.row >= self._scroll.row + viewport:
            self._scroll.scroll_to(
                self._cursor.row - viewport + 1,
                len(self._projection),
                self._key_at,
            )

    def move_cursor(self, delta: int) -> bool:
        if type(delta) is not int:
            raise self._public_argument_failure(
                "move_cursor", "delta", "tree cursor delta must be an integer"
            )
        if not self._projection or delta == 0:
            return False
        before = self._cursor.row
        self._cursor.scroll_by(delta, len(self._projection), self._key_at)
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.PAINT)
        return before != self._cursor.row

    def move_cursor_page(self, pages: int) -> bool:
        if type(pages) is not int:
            raise self._public_argument_failure(
                "move_cursor_page", "pages", "tree cursor page delta must be an integer"
            )
        page = max(1, self.content_rect.size.height - 1)
        return self.move_cursor(pages * page)

    def move_cursor_edge(self, end: bool) -> bool:
        if type(end) is not bool:
            raise self._public_argument_failure(
                "move_cursor_edge", "end", "tree cursor edge flag must be a boolean"
            )
        if not self._projection:
            return False
        before = self._cursor.row
        self._cursor.scroll_to(
            len(self._projection) - 1 if end else 0,
            len(self._projection),
            self._key_at,
        )
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.PAINT)
        return before != self._cursor.row

    def move_cursor_parent(self) -> bool:
        key = self._cursor.key
        if key is None:
            return False
        parent = self._model.parent_of(key)
        if parent is None:
            return False
        row = self._find_visible_key(parent)
        if row is None:
            return False
        self._cursor.scroll_to(row, len(self._projection), self._key_at)
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def move_cursor_child(self) -> bool:
        key = self._cursor.key
        if key is None or not self.is_expanded(key):
            return False
        children = self._model.children_of(key)
        if not children:
            return False
        row = self._find_visible_key(children[0])
        if row is None:
            return False
        self._cursor.scroll_to(row, len(self._projection), self._key_at)
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _announce_selection(self) -> None:
        self.set_interaction("selected", "none" if self._selection.empty else "some")
        if self.mounted:
            self.emit_event(
                "tree.selection_changed",
                {
                    "keys": list(self._selection.keys),
                    "count": self._selection.size,
                },
            )
        self.mark_invalidated(InvalidationClass.SEMANTICS)

    def toggle_selection(self) -> bool:
        key = self._cursor.key
        if key is None:
            return False
        was_selected = self._selection.contains(key)
        selected = self._selection.toggle(key)
        if not was_selected and not selected:
            self._diagnose("tree-view.select: selection bound reached")
            return False
        self._announce_selection()
        return True

    def clear_selection(self) -> bool:
        if self._selection.empty:
            return False
        self._selection.clear()
        self._announce_selection()
        return True

    def replace_selection(self, keys: Sequence[object]) -> bool:
        if isinstance(keys, (str, bytes)) or not isinstance(keys, Sequence):
            raise self._public_argument_failure(
                "replace_selection",
                "keys",
                "tree selection replacement must be a sequence",
            )
        if len(keys) > SelectionSet.MAX_SELECTIONS:
            raise WidgetError("tree-view.selection: selection bound exceeded")
        selected = SelectionSet()
        for key in keys:
            if not self._model.contains_key(key):
                raise WidgetError("tree-view.selection: key is unavailable")
            if not selected.select(key):
                raise WidgetError("tree-view.selection: duplicate key")
        if self._selection.keys == selected.keys:
            return False
        self._selection.clear()
        for key in selected.keys:
            self._selection.select(key)
        self._announce_selection()
        return True

    def scroll_to(self, row: int) -> None:
        if type(row) is not int or row < 0:
            raise self._public_argument_failure(
                "scroll_to", "row", "tree scroll row must be a non-negative integer"
            )
        self._scroll.scroll_to(row, len(self._projection), self._key_at)
        self.mark_invalidated(InvalidationClass.PAINT)

    def scroll_to_anchor(self, anchor: StableKey) -> bool:
        row = self._find_visible_key(anchor)
        if row is None:
            return False
        self.scroll_to(row)
        return True

    def scroll_rows(self, delta: int) -> bool:
        if type(delta) is not int:
            raise self._public_argument_failure(
                "scroll_rows", "delta", "tree scroll delta must be an integer"
            )
        if not self._projection or delta == 0:
            return False
        before = self._scroll.row
        self._scroll.scroll_by(delta, len(self._projection), self._key_at)
        self.mark_invalidated(InvalidationClass.PAINT)
        return before != self._scroll.row

    def click_row(self, row: int, content_x: int) -> bool:
        if type(row) is not int:
            raise self._public_argument_failure(
                "click_row", "row", "tree click coordinates must be integers"
            )
        if type(content_x) is not int:
            raise self._public_argument_failure(
                "click_row", "content_x", "tree click coordinates must be integers"
            )
        if not 0 <= row < len(self._projection):
            return False
        node = self._projection[row]
        if content_x == self._disclosure_x(node) and self._expandable(node.key):
            return self.toggle(node.key)
        self._cursor.scroll_to(row, len(self._projection), self._key_at)
        self._keep_cursor_visible()
        unchanged = self._selection.size == 1 and self._selection.contains(node.key)
        self._selection.clear()
        self._selection.select(node.key)
        if not unchanged:
            self._announce_selection()
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def complete_branch_load(self, parent: object, children: Sequence[object]) -> bool:
        stable = _stable_key(parent)
        token = _key_token(stable)
        pending = self._branch_status.get(token)
        if (
            not self._model.contains(stable)
            or pending is None
            or pending.state is not TreeBranchState.LOADING
        ):
            return False
        self._loaded[token] = stable
        del self._branch_status[token]
        try:
            self._model.add_children(stable, children)
        except Exception:
            self._loaded.pop(token, None)
            self._branch_status[token] = _BranchStatus(stable, TreeBranchState.LOADING)
            raise
        if not self._model.children_of(stable):
            self._expanded.pop(token, None)
        self._rebuild_projection()
        return True

    def fail_branch_load(self, parent: object, message: str) -> bool:
        stable = _stable_key(parent)
        token = _key_token(stable)
        pending = self._branch_status.get(token)
        if (
            not self._model.contains(stable)
            or pending is None
            or pending.state is not TreeBranchState.LOADING
        ):
            return False
        bounded = _safe_line(message, MAX_BRANCH_MESSAGE_BYTES)
        self._expanded[token] = stable
        self._branch_status[token] = _BranchStatus(
            stable, TreeBranchState.ERROR, bounded
        )
        self._rebuild_projection()
        if self.mounted:
            self.emit_event(
                "tree.branch_error",
                {
                    "key": stable,
                    "message": bounded or "branch load failed",
                    "retryable": True,
                },
            )
        return True

    def _note_model_change(self) -> None:
        for collection in (self._expanded, self._loaded):
            for token, key in tuple(collection.items()):
                if not self._model.contains(key):
                    del collection[token]
        for token, status in tuple(self._branch_status.items()):
            if not self._model.contains(status.key):
                del self._branch_status[token]
            elif status.state is TreeBranchState.LOADING and self._model.children_of(
                status.key
            ):
                self._loaded[token] = status.key
                del self._branch_status[token]
        self._rebuild_projection()

    def _effective_glyph_kind(self) -> GlyphSetKind:
        engine = None if self.tree is None else self.tree.style_engine
        if self.connectors == "auto":
            return GlyphSetKind.ASCII if engine is None else engine.glyphs().kind
        requested = GlyphSetKind(self.connectors)
        if engine is None:
            return GlyphSetKind.ASCII
        return select_glyph_set(
            engine.theme.glyph_sets,
            requested,
            engine.capabilities,
        ).kind

    def paint_content(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        painter.fill(content, self.resolved_style())
        glyphs = _tree_glyphs(self._effective_glyph_kind())
        visible = self.visible_range
        for row in range(visible.first, visible.end):
            node = self._projection[row]
            y = content.origin.y + row - visible.first
            row_style = self.resolved_style()
            if self._selection.contains(node.key):
                selected = self.resolved_part_style("selected")
                selected = replace(selected, attrs=selected.attrs | Attr.REVERSE)
                row_style = row_style.merge(selected)
            if self._cursor.key is not None and self._cursor.row == row:
                cursor = self.resolved_part_style("cursor")
                cursor = replace(cursor, attrs=cursor.attrs | Attr.UNDERLINE)
                row_style = row_style.merge(cursor)
            painter.fill(
                Rect.from_xywh(content.origin.x, y, content.size.width, 1),
                row_style,
            )

            disclosure = self._disclosure_x(node)
            if disclosure >= content.size.width:
                continue
            if node.depth > 0:
                connector_x = disclosure - self.indent
                connector = (
                    glyphs.last_branch if node.last_sibling else glyphs.branch
                ) + glyphs.horizontal * (self.indent - 1)
                painter.write_text(
                    Point(content.origin.x + connector_x, y),
                    connector,
                    row_style.merge(self.resolved_part_style("connector")),
                )
            expandable = self._expandable(node.key)
            disclosure_text = (
                " "
                if not expandable
                else glyphs.expanded
                if self.is_expanded(node.key)
                else glyphs.collapsed
            )
            painter.write_text(
                Point(content.origin.x + disclosure, y),
                disclosure_text,
                row_style.merge(self.resolved_part_style("disclosure")),
            )

            body = " " + self._label_for(node.key)
            status = self._branch_status.get(_key_token(node.key))
            status_text = ""
            status_offset: int | None = None
            if status is not None:
                status_offset = text_width(body)
                if status.state is TreeBranchState.LOADING:
                    status_text = " " + LOADING_PLACEHOLDER
                elif status.state is TreeBranchState.ERROR:
                    status_text = " " + ERROR_MARKER
                    if status.message:
                        status_text += " " + status.message
                    status_text += " [retry]"
                body += status_text
            body_x = disclosure + 1
            painter.write_text(
                Point(content.origin.x + body_x, y),
                ellipsize(
                    body,
                    content.size.width - body_x,
                    EllipsisPlacement.END,
                ),
                row_style,
            )
            if (
                status is not None
                and status_offset is not None
                and body_x + status_offset < content.size.width
            ):
                status_style = self.resolved_part_style(
                    "branch-error"
                    if status.state is TreeBranchState.ERROR
                    else "branch-loading"
                )
                painter.write_text(
                    Point(content.origin.x + body_x + status_offset, y),
                    ellipsize(
                        status_text,
                        content.size.width - body_x - status_offset,
                        EllipsisPlacement.END,
                    ),
                    row_style.merge(status_style),
                )

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        if state is not PresentationState.EMPTY:
            return
        self._cursor.scroll_to(0, 0, None)
        self._scroll.scroll_to(0, 0, None)
        self.set_interaction("cursor", "none")
        if self._model.size == 0:
            self._selection.clear()
            self._expanded.clear()
            self._loaded.clear()
            self._branch_status.clear()
            self.set_interaction("selected", "none")
            self.set_interaction("expanded", "none")

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, _context: LayoutContext, _content: Rect) -> None:
        self._keep_cursor_visible()

    def _diagnose(self, message: str) -> None:
        if self.tree is not None:
            self.tree.diagnose(message)

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        commands = self._commands
        definitions = (
            ("tree.expand", "Expand tree node", ()),
            ("tree.collapse", "Collapse tree node", ()),
            ("tree.toggle", "Toggle tree node", ()),
            (
                "tree.cursor_move",
                "Move tree cursor",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "tree.cursor_page",
                "Move tree cursor by pages",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "tree.cursor_edge",
                "Move tree cursor to edge",
                (ArgField("edge", ArgKind.STRING, required=True),),
            ),
            ("tree.cursor_parent", "Move tree cursor to parent", ()),
            ("tree.cursor_child", "Move tree cursor to child", ()),
            ("tree.select_toggle", "Toggle tree selection", ()),
            ("tree.select_clear", "Clear tree selection", ()),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)

        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[TreeView, CommandContext], CommandResult],
        ) -> None:
            def guarded(context: CommandContext) -> CommandResult:
                selected = owner()
                if selected is None:
                    return CommandResult.failed("tree view was destroyed")
                return handler(selected, context)

            self._command_handlers.append(
                commands.add_handler(
                    command_id,
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    None,
                    guarded,
                )
            )

        add(
            "tree.expand",
            lambda selected, _context: selected._completed(selected.expand_cursor()),
        )
        add(
            "tree.collapse",
            lambda selected, _context: selected._completed(selected.collapse_cursor()),
        )
        add(
            "tree.toggle",
            lambda selected, _context: selected._completed(selected.toggle_cursor()),
        )
        add(
            "tree.cursor_move",
            lambda selected, context: selected._completed(
                selected.move_cursor(int(context.args.get("delta", 0)))
            ),
        )
        add(
            "tree.cursor_page",
            lambda selected, context: selected._completed(
                selected.move_cursor_page(int(context.args.get("delta", 0)))
            ),
        )

        def edge_handler(selected: TreeView, context: CommandContext) -> CommandResult:
            edge = context.args.get("edge")
            if edge not in {"start", "end"}:
                return CommandResult.failed(
                    "tree-view.cursor_edge: edge must be start or end"
                )
            selected.move_cursor_edge(edge == "end")
            return CommandResult.completed()

        add("tree.cursor_edge", edge_handler)
        add(
            "tree.cursor_parent",
            lambda selected, _context: selected._completed(
                selected.move_cursor_parent()
            ),
        )
        add(
            "tree.cursor_child",
            lambda selected, _context: selected._completed(
                selected.move_cursor_child()
            ),
        )
        add(
            "tree.select_toggle",
            lambda selected, _context: selected._completed(selected.toggle_selection()),
        )
        add(
            "tree.select_clear",
            lambda selected, _context: selected._completed(selected.clear_selection()),
        )

    @staticmethod
    def _completed(_changed: bool) -> CommandResult:
        return CommandResult.completed()

    def _register_input_handlers(self) -> None:
        if self._router is None:
            return
        router = self._router
        owner = weakref.ref(self)

        def key_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            key = _payload_string(context, "key")
            command: tuple[str, dict[str, Any] | None] | None = None
            if key == "Up":
                command = ("tree.cursor_move", {"delta": -1})
            elif key == "Down":
                command = ("tree.cursor_move", {"delta": 1})
            elif key == "PageUp":
                command = ("tree.cursor_page", {"delta": -1})
            elif key == "PageDown":
                command = ("tree.cursor_page", {"delta": 1})
            elif key == "Home":
                command = ("tree.cursor_edge", {"edge": "start"})
            elif key == "End":
                command = ("tree.cursor_edge", {"edge": "end"})
            elif key == "Left":
                command = ("tree.collapse", None)
            elif key == "Right":
                command = ("tree.expand", None)
            elif key == "Enter":
                command = ("tree.toggle", None)
            elif key == "Space":
                command = ("tree.select_toggle", None)
            if command is not None:
                context.dispatch_command(command[0], command[1])
                context.mark_handled()

        def wheel_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            delta = _payload_int(context, "delta_y")
            if delta:
                selected.scroll_rows(-delta * _WHEEL_ROWS)
                context.mark_handled()

        def pointer_pressed(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            x = _payload_int(context, "x") - selected.content_rect.origin.x
            y = _payload_int(context, "y") - selected.content_rect.origin.y
            row = selected._scroll.row + y
            if (
                x >= 0
                and 0 <= y < selected.content_rect.size.height
                and row < len(selected._projection)
            ):
                selected.click_row(row, x)
                context.mark_handled()

        for event_type, handler in (
            ("input.key.pressed", key_input),
            ("input.mouse.wheel", wheel_input),
            ("input.mouse.pressed", pointer_pressed),
        ):
            self._router_handlers.append(router.add_handler(self, event_type, handler))

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._commands = owner.command_registry
        self._router = owner.router
        self._register_commands()
        self._register_input_handlers()
        self._rebuild_projection()

    def _detach_runtime_services(self) -> None:
        commands, self._commands = self._commands, None
        router, self._router = self._router, None
        command_handlers = tuple(self._command_handlers)
        router_handlers = tuple(self._router_handlers)
        self._command_handlers.clear()
        self._router_handlers.clear()
        errors: list[BaseException] = []
        if commands is not None:
            for handler in command_handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if router is not None:
            for handler in router_handlers:
                try:
                    router.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("tree view runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            if self._model_finalizer.alive:
                self._model_finalizer()
        except BaseException as error:
            errors.append(error)
        self._model_subscription = 0
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("tree view disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        visible = self.visible_range
        items: list[dict[str, object]] = []
        for row in range(visible.first, visible.end):
            node = self._projection[row]
            item: dict[str, object] = {
                "role": "treeitem",
                "key": deepcopy(node.key),
                "label": self._label_for(node.key),
                "level": node.depth + 1,
                "position_in_set": node.position_in_set,
                "set_size": node.set_size,
                "selected": self._selection.contains(node.key),
                "cursor": self._cursor.key is not None and self._cursor.row == row,
            }
            if self._expandable(node.key):
                item["expanded"] = self.is_expanded(node.key)
            status = self._branch_status.get(_key_token(node.key))
            if status is not None:
                item["branch_state"] = status.state.value
                if status.message:
                    item["description"] = status.message
            items.append(item)
        output["accessibility"] = {
            "role": "tree",
            "set_size": len(self._projection),
            "items": items,
        }
        branch_states = [
            {
                "key": deepcopy(status.key),
                "state": status.state.value,
                "message": status.message or None,
            }
            for status in sorted(
                self._branch_status.values(), key=lambda item: _key_sort(item.key)
            )
        ]
        output["tree_view"] = {
            "model": self._model.id,
            "node_key": self._model.node_key_field,
            "model_size": self._model.size,
            "visible_size": len(self._projection),
            "lazy": self.lazy,
            "indent": self.indent,
            "connectors": self.connectors,
            "effective_connectors": self._effective_glyph_kind().value,
            "cursor_key": self._cursor.key,
            "cursor_row": self._cursor.row,
            "selection_keys": list(self._selection.keys),
            "expanded_keys": list(self.expanded_keys),
            "branch_states": branch_states,
            "scroll_key": self._scroll.key,
            "scroll_row": self._scroll.row,
            "visible_range": {
                "first": visible.first,
                "count": visible.count,
                "overscan_first": visible.overscan_first,
                "overscan_count": visible.overscan_count,
            },
        }
        return output


__all__ = [
    "MAX_BRANCH_MESSAGE_BYTES",
    "MAX_TREE_LABEL_BYTES",
    "TreeBranchState",
    "TreeView",
    "VisibleTreeNode",
]

"""Stable-key virtualization primitives (AVUI-WID-028..031)."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import math
from typing import NoReturn, TypeAlias, cast

from avui.data import ModelError, StableKey
from avui.errors import ArgumentError


MAX_ROW_COUNT = (1 << 32) - 1
MAX_SELECTIONS = 4096
_SOURCE = "avui.widgets.virtualization"
EVICTION_MARKER_TEXT = "↑ older data evicted"
_COUNTER_SATURATION = (1 << 64) - 1

KeyAt: TypeAlias = Callable[[int], StableKey]
FindKey: TypeAlias = Callable[[StableKey], int | None]
ContainsKey: TypeAlias = Callable[[StableKey], bool]
KeyToken: TypeAlias = tuple[str, bool | int | float | str]


def _argument_failure(
    message: str,
    *,
    parameter: str,
    context: dict[str, object] | None = None,
) -> NoReturn:
    raise ArgumentError(message, parameter=parameter, source=_SOURCE, context=context)


def _integer(value: object, *, name: str, minimum: int | None = None) -> int:
    if type(value) is not int:
        _argument_failure(f"{name} must be an integer", parameter=name)
    result = value
    if minimum is not None and result < minimum:
        _argument_failure(
            f"{name} must be at least {minimum}",
            parameter=name,
            context={"minimum": minimum},
        )
    return result


def _row_count(value: object) -> int:
    count = _integer(value, name="row count", minimum=0)
    if count > MAX_ROW_COUNT:
        _argument_failure(
            "row count exceeds the 32-bit virtualization domain",
            parameter="row count",
            context={"maximum": MAX_ROW_COUNT},
        )
    return count


def _key(value: object) -> StableKey:
    if type(value) not in {bool, int, float, str}:
        raise ModelError("virtualization key must be a non-null JSON scalar")
    if type(value) is float and not math.isfinite(value):
        raise ModelError("virtualization key must be a finite JSON number")
    return cast(StableKey, deepcopy(value))


def _token(key: StableKey) -> KeyToken:
    if type(key) is bool:
        return ("boolean", key)
    if type(key) in {int, float}:
        return ("number", key)
    return ("string", key)


def _sort_key(key: StableKey) -> tuple[int, bool | int | float | str]:
    if type(key) is bool:
        return (0, key)
    if type(key) in {int, float}:
        return (1, key)
    return (2, key)


@dataclass(frozen=True, slots=True)
class VisibleRange:
    """Viewport rows and its bounded overscan render window."""

    first: int = 0
    count: int = 0
    overscan_first: int = 0
    overscan_count: int = 0

    def __post_init__(self) -> None:
        for name in ("first", "count", "overscan_first", "overscan_count"):
            value = _integer(getattr(self, name), name=name, minimum=0)
            if value > MAX_ROW_COUNT:
                _argument_failure(
                    f"{name} exceeds the 32-bit row domain",
                    parameter=name,
                    context={"maximum": MAX_ROW_COUNT},
                )
        if self.end > 1 << 32 or self.overscan_end > 1 << 32:
            _argument_failure(
                "visible range end exceeds the 32-bit row domain",
                parameter="visible range",
            )

    @property
    def end(self) -> int:
        return self.first + self.count

    @property
    def overscan_end(self) -> int:
        return self.overscan_first + self.overscan_count


def compute_visible_range(
    row_count: int,
    scroll_row: int,
    viewport_rows: int,
    overscan: int = 2,
) -> VisibleRange:
    """Compute a deterministic uniform-row render window."""

    count = _row_count(row_count)
    scroll = _integer(scroll_row, name="scroll row")
    viewport = _integer(viewport_rows, name="viewport rows")
    margin = _integer(overscan, name="overscan", minimum=0)
    if margin > MAX_ROW_COUNT:
        _argument_failure(
            "overscan exceeds the 32-bit row domain",
            parameter="overscan",
            context={"maximum": MAX_ROW_COUNT},
        )
    if count == 0 or viewport <= 0:
        return VisibleRange()
    first = min(max(scroll, 0), count - 1)
    last = min(count, first + viewport)
    overscan_first = max(0, first - margin)
    overscan_last = min(count, last + margin)
    return VisibleRange(
        first,
        last - first,
        overscan_first,
        overscan_last - overscan_first,
    )


def visible_rows(visible: VisibleRange, row_count: int) -> range:
    """Return exactly the bounded overscan row domain, without materializing it."""

    if not isinstance(visible, VisibleRange):
        _argument_failure("visible rows requires a VisibleRange", parameter="visible")
    count = _row_count(row_count)
    first = min(visible.overscan_first, count)
    last = min(visible.overscan_end, count)
    return range(first, max(first, last))


class KeyedScrollAnchor:
    """A logical row position that follows its stable key across reordering."""

    def __init__(self) -> None:
        self._row = 0
        self._key: StableKey | None = None

    @property
    def row(self) -> int:
        return self._row

    @property
    def key(self) -> StableKey | None:
        return deepcopy(self._key)

    def scroll_to(self, row: int, row_count: int, key_at: KeyAt | None) -> None:
        target = _integer(row, name="scroll row")
        count = _row_count(row_count)
        if key_at is not None and not callable(key_at):
            _argument_failure("key_at must be callable or None", parameter="key_at")
        if count == 0:
            self._row = 0
            self._key = None
            return
        self._row = min(max(target, 0), count - 1)
        self._key = None if key_at is None else _key(key_at(self._row))

    def scroll_by(
        self, delta: int, row_count: int, key_at: KeyAt | None
    ) -> int:
        amount = _integer(delta, name="scroll delta")
        self.scroll_to(self._row + amount, row_count, key_at)
        return self._row

    def reanchor(
        self,
        row_count: int,
        key_at: KeyAt | None,
        find_key: FindKey | None = None,
    ) -> None:
        count = _row_count(row_count)
        if key_at is not None and not callable(key_at):
            _argument_failure("key_at must be callable or None", parameter="key_at")
        if find_key is not None and not callable(find_key):
            _argument_failure("find_key must be callable or None", parameter="find_key")
        if count == 0:
            self._row = 0
            self._key = None
            return
        if self._key is not None and find_key is not None:
            found = find_key(deepcopy(self._key))
            if found is not None:
                position = _integer(found, name="resolved key row", minimum=0)
                if position >= count:
                    _argument_failure(
                        "resolved key row lies outside the model",
                        parameter="resolved key row",
                        context={"row_count": count},
                    )
                self._row = position
                return
        self._row = min(self._row, count - 1)
        self._key = None if key_at is None else _key(key_at(self._row))


KeyedCursor = KeyedScrollAnchor


def _saturating(value: int) -> int:
    return min(_COUNTER_SATURATION, value)


AnchorToken: TypeAlias = StableKey | dict[str, StableKey]


def _anchor_token(value: object) -> AnchorToken:
    """Validate an anchor identity: a JSON scalar or flat scalar object."""

    if type(value) is dict:
        if not value:
            raise ModelError("anchor identity object must not be empty")
        for name, item in value.items():
            if type(name) is not str:
                raise ModelError("anchor identity object keys must be strings")
            _key(item)
        return cast(AnchorToken, deepcopy(value))
    return _key(value)


class EvictionMarker:
    """Eviction-under-scroll marker state (AVUI-DAT-026, DS:CMP-022).

    When the viewport is scrolled away from the tail (the newest record is
    not visible) and the anchored record is evicted by a bounded-buffer
    policy, the widget clamps the view and pins a single marker row reading
    :data:`EVICTION_MARKER_TEXT` above the data rows. This class owns the
    deterministic marker state; the widget owns rendering.

    Lifetime: raised when a model update both increases the buffer's
    cumulative ``dropped`` counter and removes the scroll-anchor record
    while the view is not at the tail; cleared when the view returns to the
    tail, when the model empties, or when the evicted anchor record is
    restored (for example by a replacement batch). A viewport pinned at the
    tail never raises the marker — tail evictions stay visible through the
    buffer's ``dropped`` footer counters. Index-vector rebuilds without
    buffer loss (filtering, sorting, replacement) never raise or clear the
    marker. Counter values saturate; nothing is unbounded.
    """

    __slots__ = ("_active", "_anchor_key", "_events", "_under_scroll")

    def __init__(self) -> None:
        self._active = False
        self._anchor_key: AnchorToken | None = None
        self._events = 0
        self._under_scroll = 0

    @property
    def active(self) -> bool:
        return self._active

    @property
    def anchor_key(self) -> AnchorToken | None:
        return deepcopy(self._anchor_key)

    @property
    def events(self) -> int:
        """Saturating count of anchor-eviction events observed off-tail."""

        return self._events

    @property
    def under_scroll(self) -> int:
        """Saturating count of records lost while the view was off-tail."""

        return self._under_scroll

    def observe_update(
        self,
        *,
        evicted_anchor: object = None,
        dropped_delta: int,
        at_tail: bool,
        model_empty: bool,
    ) -> None:
        """Fold one model update into the marker state.

        ``evicted_anchor`` accepts the calling widget's anchor identity
        domain: a JSON scalar, a flat JSON object of scalars (the
        ``{"$seq": n}`` buffer-identity surrogate), or ``None``. It is
        validated and isolated on assignment.
        """

        if type(at_tail) is not bool or type(model_empty) is not bool:
            _argument_failure(
                "eviction marker update flags must be boolean",
                parameter="at_tail/model_empty",
            )
        if type(dropped_delta) is not int or dropped_delta < 0:
            _argument_failure(
                "eviction marker dropped delta must be a non-negative integer",
                parameter="dropped_delta",
            )
        if model_empty:
            self.clear()
            return
        if dropped_delta == 0:
            return
        if at_tail:
            self.clear()
            return
        self._under_scroll = _saturating(self._under_scroll + dropped_delta)
        if evicted_anchor is not None:
            self._events = _saturating(self._events + 1)
            self._active = True
            self._anchor_key = _anchor_token(evicted_anchor)

    def observe_scroll(self, *, at_tail: bool) -> None:
        """Fold a scroll movement into the marker state."""

        if type(at_tail) is not bool:
            _argument_failure(
                "eviction marker tail flag must be boolean",
                parameter="at_tail",
            )
        if at_tail:
            self._active = False
            self._anchor_key = None

    def clear(self) -> None:
        """Clear the marker; saturation counters are retained."""

        self._active = False
        self._anchor_key = None


class SelectionSet:
    """A bounded, deterministic set of logical stable keys."""

    MAX_SELECTIONS = MAX_SELECTIONS

    def __init__(self) -> None:
        self._keys: dict[KeyToken, StableKey] = {}

    def select(self, key: object) -> bool:
        stable = _key(key)
        token = _token(stable)
        if token in self._keys or len(self._keys) >= self.MAX_SELECTIONS:
            return False
        self._keys[token] = stable
        return True

    def deselect(self, key: object) -> bool:
        stable = _key(key)
        return self._keys.pop(_token(stable), None) is not None

    def toggle(self, key: object) -> bool:
        """Toggle a key and return whether it is selected afterward."""

        stable = _key(key)
        token = _token(stable)
        if token in self._keys:
            del self._keys[token]
            return False
        if len(self._keys) >= self.MAX_SELECTIONS:
            return False
        self._keys[token] = stable
        return True

    def clear(self) -> None:
        self._keys.clear()

    def contains(self, key: object) -> bool:
        stable = _key(key)
        return _token(stable) in self._keys

    @property
    def size(self) -> int:
        return len(self._keys)

    @property
    def empty(self) -> bool:
        return not self._keys

    @property
    def keys(self) -> tuple[StableKey, ...]:
        return tuple(
            deepcopy(key)
            for key in sorted(self._keys.values(), key=_sort_key)
        )

    def prune(self, contains_key: ContainsKey) -> int:
        if not callable(contains_key):
            _argument_failure(
                "selection prune predicate must be callable",
                parameter="contains_key",
            )
        discarded = [
            token
            for token, key in self._keys.items()
            if not contains_key(deepcopy(key))
        ]
        for token in discarded:
            del self._keys[token]
        return len(discarded)

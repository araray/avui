"""Stable-key virtualization primitives (AVUI-WID-028..031)."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import math
from typing import TypeAlias, cast

from avui.data import ModelError, StableKey


MAX_ROW_COUNT = (1 << 32) - 1
MAX_SELECTIONS = 4096

KeyAt: TypeAlias = Callable[[int], StableKey]
FindKey: TypeAlias = Callable[[StableKey], int | None]
ContainsKey: TypeAlias = Callable[[StableKey], bool]
KeyToken: TypeAlias = tuple[str, bool | int | float | str]


def _integer(value: object, *, name: str, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")
    result = value
    if minimum is not None and result < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return result


def _row_count(value: object) -> int:
    count = _integer(value, name="row count", minimum=0)
    if count > MAX_ROW_COUNT:
        raise ValueError("row count exceeds the 32-bit virtualization domain")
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
                raise ValueError(f"{name} exceeds the 32-bit row domain")
        if self.end > 1 << 32 or self.overscan_end > 1 << 32:
            raise ValueError("visible range end exceeds the 32-bit row domain")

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
        raise ValueError("overscan exceeds the 32-bit row domain")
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
        raise TypeError("visible rows requires a VisibleRange")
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
            raise TypeError("key_at must be callable or None")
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
            raise TypeError("key_at must be callable or None")
        if find_key is not None and not callable(find_key):
            raise TypeError("find_key must be callable or None")
        if count == 0:
            self._row = 0
            self._key = None
            return
        if self._key is not None and find_key is not None:
            found = find_key(deepcopy(self._key))
            if found is not None:
                position = _integer(found, name="resolved key row", minimum=0)
                if position >= count:
                    raise ValueError("resolved key row lies outside the model")
                self._row = position
                return
        self._row = min(self._row, count - 1)
        self._key = None if key_at is None else _key(key_at(self._row))


KeyedCursor = KeyedScrollAnchor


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
            raise TypeError("selection prune predicate must be callable")
        discarded = [
            token
            for token, key in self._keys.items()
            if not contains_key(deepcopy(key))
        ]
        for token in discarded:
            del self._keys[token]
        return len(discarded)

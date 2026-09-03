"""Bounded record buffers with monotonic identity and loss accounting.

This is the native Python realization of file 06, Table 7.15
(AVUI-DAT-025/026).  Every accepted record receives a per-buffer sequence;
retention is explicit, bounded, and observable through cumulative counters.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import math
from typing import TypeAlias, cast

from avui.errors import ArgumentError


DEFAULT_RECORD_CAPACITY = 10_000
MAX_RECORD_CAPACITY = 1_000_000

_JsonScalar: TypeAlias = None | bool | int | float | str
_JsonValue: TypeAlias = (
    _JsonScalar | list["_JsonValue"] | dict[str, "_JsonValue"]
)


_JSON_SOURCE = "avui.data.buffers._json"
_INTEGER_SOURCE = "avui.data.buffers._integer"


def _json(value: object) -> _JsonValue:
    if value is None or type(value) in {bool, int, str}:
        return cast(_JsonValue, deepcopy(value))
    if type(value) is float:
        if math.isfinite(value):
            return value
        raise ArgumentError(
            "record buffer values must be exact finite JSON",
            parameter="record",
            source=_JSON_SOURCE,
            context={"reason": "non-finite-float"},
        )
    if type(value) is list:
        return [_json(item) for item in cast(list[object], value)]
    if type(value) is dict:
        mapping = cast(dict[object, object], value)
        if not all(isinstance(key, str) for key in mapping):
            raise ArgumentError(
                "record buffer values must have string object keys",
                parameter="record",
                source=_JSON_SOURCE,
                context={"reason": "non-string-object-key"},
            )
        return {
            cast(str, key): _json(item) for key, item in mapping.items()
        }
    raise ArgumentError(
        "record buffer values must be exact finite JSON",
        parameter="record",
        source=_JSON_SOURCE,
        context={"actual_type": type(value).__name__},
    )


def _integer(value: object, *, name: str, minimum: int = 0) -> int:
    if type(value) is not int:
        raise ArgumentError(
            f"{name} must be an integer",
            parameter=name,
            source=_INTEGER_SOURCE,
            context={"actual_type": type(value).__name__},
        )
    if value < minimum:
        raise ArgumentError(
            f"{name} must be at least {minimum}",
            parameter=name,
            source=_INTEGER_SOURCE,
            context={"minimum": minimum},
        )
    return value


class EvictionPolicy(str, Enum):
    DROP_OLDEST = "drop-oldest"
    DROP_NEWEST = "drop-newest"
    BLOCK = "block"
    SUMMARIZE = "summarize"


class IngestResult(str, Enum):
    APPENDED = "appended"
    APPENDED_WITH_EVICTION = "appended-with-eviction"
    REFUSED_FULL = "refused-full"
    WOULD_BLOCK = "would-block"

    @property
    def accepted(self) -> bool:
        return self in {
            IngestResult.APPENDED,
            IngestResult.APPENDED_WITH_EVICTION,
        }


@dataclass(frozen=True, slots=True)
class BufferedRecord:
    seq: int
    record: _JsonValue
    synthetic_summary: bool = False

    def __post_init__(self) -> None:
        _integer(self.seq, name="buffer record sequence")
        object.__setattr__(self, "record", _json(self.record))
        if type(self.synthetic_summary) is not bool:
            raise ArgumentError(
                "buffer record synthetic-summary flag must be boolean",
                parameter="synthetic_summary",
                source="avui.data.BufferedRecord",
                context={"actual_type": type(self.synthetic_summary).__name__},
            )


def make_summary_marker(evicted_count: int) -> dict[str, _JsonValue]:
    count = _integer(
        evicted_count, name="summarized record count", minimum=1
    )
    return {
        "_summary": True,
        "count": count,
        "text": f"… {count} older rows",
    }


def is_summary_marker(record: object) -> bool:
    return (
        isinstance(record, dict)
        and type(record.get("_summary")) is bool
        and record["_summary"] is True
    )


class RecordBuffer:
    """A bounded record deque with explicit overflow behavior."""

    def __init__(
        self,
        capacity: int = DEFAULT_RECORD_CAPACITY,
        policy: EvictionPolicy = EvictionPolicy.DROP_OLDEST,
    ) -> None:
        count = _integer(capacity, name="record buffer capacity", minimum=1)
        if count > MAX_RECORD_CAPACITY:
            raise ArgumentError(
                f"record buffer capacity exceeds {MAX_RECORD_CAPACITY}",
                parameter="capacity",
                source="avui.data.RecordBuffer",
                context={"maximum": MAX_RECORD_CAPACITY},
            )
        if not isinstance(policy, EvictionPolicy):
            raise ArgumentError(
                "record buffer policy must be an EvictionPolicy",
                parameter="policy",
                source="avui.data.RecordBuffer",
                context={"actual_type": type(policy).__name__},
            )
        self._capacity = count
        self._policy = policy
        self._records: deque[BufferedRecord] = deque()
        self._next_seq = 0
        self._dropped = 0
        self._ingested = 0
        self._summarized = 0
        self._sequence_ordered = True

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def policy(self) -> EvictionPolicy:
        return self._policy

    @property
    def size(self) -> int:
        return len(self._records)

    def __len__(self) -> int:
        return len(self._records)

    @property
    def empty(self) -> bool:
        return not self._records

    @property
    def dropped(self) -> int:
        return self._dropped

    @property
    def ingested(self) -> int:
        return self._ingested

    @property
    def summarized(self) -> int:
        return self._summarized

    @property
    def next_seq(self) -> int:
        return self._next_seq

    @staticmethod
    def _copy(value: BufferedRecord) -> BufferedRecord:
        return BufferedRecord(value.seq, value.record, value.synthetic_summary)

    def _at_ref(self, index: int) -> BufferedRecord:
        offset = _integer(index, name="record buffer index")
        return self._records[offset]

    def at(self, index: int) -> BufferedRecord:
        return self._copy(self._at_ref(index))

    @property
    def front(self) -> BufferedRecord:
        if not self._records:
            raise IndexError("record buffer is empty")
        return self._copy(self._records[0])

    @property
    def back(self) -> BufferedRecord:
        if not self._records:
            raise IndexError("record buffer is empty")
        return self._copy(self._records[-1])

    @property
    def records(self) -> tuple[BufferedRecord, ...]:
        return tuple(self._copy(record) for record in self._records)

    def ingest(self, record: object) -> IngestResult:
        candidate = _json(record)
        self._ingested += 1
        if len(self._records) < self._capacity:
            self._append(candidate)
            return IngestResult.APPENDED
        if self._policy is EvictionPolicy.DROP_NEWEST:
            self._dropped += 1
            return IngestResult.REFUSED_FULL
        if self._policy is EvictionPolicy.BLOCK:
            return IngestResult.WOULD_BLOCK
        self._evict_oldest()
        self._append(candidate)
        return IngestResult.APPENDED_WITH_EVICTION

    def _append(self, record: _JsonValue) -> None:
        self._records.append(BufferedRecord(self._next_seq, record))
        self._next_seq += 1

    def _evict_oldest(self) -> None:
        if not self._records:
            return
        if (
            self._policy is EvictionPolicy.SUMMARIZE
            and self._capacity >= 2
        ):
            self._summarized += 1
            self._dropped += 1
            if self._records[0].synthetic_summary:
                del self._records[1]
                marker = self._records[0]
                self._records[0] = BufferedRecord(
                    marker.seq, make_summary_marker(self._summarized), True
                )
                return
            marker_seq = self._records[0].seq
            self._records.popleft()
            self._records.popleft()
            self._dropped += 1
            self._summarized += 1
            self._records.appendleft(
                BufferedRecord(
                    marker_seq, make_summary_marker(self._summarized), True
                )
            )
            return
        self._dropped += 1
        self._records.popleft()

    def consume_oldest(self, count: int) -> int:
        requested = _integer(count, name="record consume count")
        removed = min(requested, len(self._records))
        for _ in range(removed):
            self._records.popleft()
        return removed

    def _erase_at(self, index: int) -> bool:
        offset = _integer(index, name="record buffer index")
        if offset >= len(self._records):
            return False
        del self._records[offset]
        return True

    def _stable_sort(
        self, less: Callable[[_JsonValue, _JsonValue], bool]
    ) -> None:
        def compare(first: BufferedRecord, second: BufferedRecord) -> int:
            if less(first.record, second.record):
                return -1
            if less(second.record, first.record):
                return 1
            return 0

        from functools import cmp_to_key

        self._records = deque(sorted(self._records, key=cmp_to_key(compare)))
        if len(self._records) > 1:
            self._sequence_ordered = False

    def clear(self) -> bool:
        if not self._records:
            return False
        self._records.clear()
        self._sequence_ordered = True
        return True

    def replace_at(self, index: int, record: object) -> None:
        offset = _integer(index, name="record buffer index")
        previous = self._records[offset]
        self._records[offset] = BufferedRecord(
            previous.seq, _json(record), previous.synthetic_summary
        )

    def find_by_seq(self, sequence: int) -> int | None:
        wanted = _integer(sequence, name="record sequence")
        if not self._sequence_ordered:
            return next(
                (
                    index
                    for index, record in enumerate(self._records)
                    if record.seq == wanted
                ),
                None,
            )
        low = 0
        high = len(self._records)
        while low < high:
            middle = (low + high) // 2
            if self._records[middle].seq < wanted:
                low = middle + 1
            else:
                high = middle
        if low < len(self._records) and self._records[low].seq == wanted:
            return low
        return None

    def contains_seq(self, sequence: int) -> bool:
        return self.find_by_seq(sequence) is not None


class RecordBufferView:
    """Read-only live projection used by record-bearing models."""

    def __init__(self, buffer: RecordBuffer) -> None:
        if not isinstance(buffer, RecordBuffer):
            raise ArgumentError(
                "record buffer view requires a RecordBuffer",
                parameter="buffer",
                source="avui.data.RecordBufferView",
                context={"actual_type": type(buffer).__name__},
            )
        self._buffer = buffer

    @property
    def capacity(self) -> int:
        return self._buffer.capacity

    @property
    def policy(self) -> EvictionPolicy:
        return self._buffer.policy

    @property
    def size(self) -> int:
        return self._buffer.size

    def __len__(self) -> int:
        return self._buffer.size

    @property
    def empty(self) -> bool:
        return self._buffer.empty

    @property
    def dropped(self) -> int:
        return self._buffer.dropped

    @property
    def ingested(self) -> int:
        return self._buffer.ingested

    @property
    def summarized(self) -> int:
        return self._buffer.summarized

    @property
    def next_seq(self) -> int:
        return self._buffer.next_seq

    def at(self, index: int) -> BufferedRecord:
        return self._buffer.at(index)

    @property
    def front(self) -> BufferedRecord:
        return self._buffer.front

    @property
    def back(self) -> BufferedRecord:
        return self._buffer.back

    @property
    def records(self) -> tuple[BufferedRecord, ...]:
        return self._buffer.records

    def find_by_seq(self, sequence: int) -> int | None:
        return self._buffer.find_by_seq(sequence)

    def contains_seq(self, sequence: int) -> bool:
        return self._buffer.contains_seq(sequence)


__all__ = [
    "BufferedRecord",
    "DEFAULT_RECORD_CAPACITY",
    "EvictionPolicy",
    "IngestResult",
    "MAX_RECORD_CAPACITY",
    "RecordBuffer",
    "RecordBufferView",
    "is_summary_marker",
    "make_summary_marker",
]

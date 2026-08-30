"""Bounded line, token, and event streaming adapters (AVUI-DAT-029)."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from enum import Enum
from typing import Any, cast

from .buffers import EvictionPolicy, RecordBuffer
from .parsers import IncrementalParserSanitizer


class LatePolicy(str, Enum):
    ACCEPT_IF_NEWER = "accept-if-newer"
    REORDER_WINDOW = "reorder-window"
    DROP_LATE = "drop-late"


def make_gap_marker(from_sequence: int, to_sequence: int) -> dict[str, Any]:
    if type(from_sequence) is not int or type(to_sequence) is not int:
        raise TypeError("stream gap bounds must be integers")
    if from_sequence < 0 or to_sequence < from_sequence:
        raise ValueError("stream gap bounds must be an ordered non-negative range")
    return {
        "_gap": True,
        "from": from_sequence,
        "to": to_sequence,
        "missing": to_sequence - from_sequence + 1,
    }


def is_gap_marker(record: object) -> bool:
    return isinstance(record, dict) and record.get("_gap") is True


@dataclass(frozen=True, slots=True)
class StreamSequencerConfig:
    policy: LatePolicy = LatePolicy.ACCEPT_IF_NEWER
    reorder_window: int = 64
    gap_markers: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.policy, LatePolicy):
            raise TypeError("stream late policy must be a LatePolicy")
        if type(self.reorder_window) is not int or not 1 <= self.reorder_window <= 4096:
            raise ValueError("stream reorder window must be in [1, 4096]")
        if type(self.gap_markers) is not bool:
            raise TypeError("stream gap_markers must be a boolean")


class StreamSequencer:
    """Detect sequence gaps and apply one bounded late-record policy."""

    def __init__(self, config: StreamSequencerConfig | None = None) -> None:
        self._config = config or StreamSequencerConfig()
        if not isinstance(self._config, StreamSequencerConfig):
            raise TypeError("stream sequencer config must be typed")
        self._expected: int | None = None
        self._window: dict[int, dict[str, Any]] = {}
        self._gaps = 0
        self._late = 0
        self._late_dropped = 0
        self._reordered = 0
        self._missing = 0

    @property
    def gaps(self) -> int:
        return self._gaps

    @property
    def late(self) -> int:
        return self._late

    @property
    def late_dropped(self) -> int:
        return self._late_dropped

    @property
    def reordered(self) -> int:
        return self._reordered

    @property
    def missing(self) -> int:
        return self._missing

    def _gap_records(self, start: int, end: int) -> list[dict[str, Any]]:
        if end < start:
            return []
        self._gaps += 1
        self._missing += end - start + 1
        return [make_gap_marker(start, end)] if self._config.gap_markers else []

    def observe(self, sequence: int, record: dict[str, Any]) -> list[dict[str, Any]]:
        if type(sequence) is not int or sequence < 0:
            raise ValueError("stream sequence must be a non-negative integer")
        if not isinstance(record, dict):
            raise TypeError("stream sequencer record must be an object")
        candidate = cast(dict[str, Any], _exact_json(record))
        if self._expected is None:
            self._expected = sequence
        expected = self._expected
        output: list[dict[str, Any]] = []
        if sequence >= expected:
            if sequence > expected:
                if self._config.policy is LatePolicy.REORDER_WINDOW:
                    self._window.setdefault(sequence, candidate)
                    if len(self._window) >= self._config.reorder_window:
                        output.extend(self._drain_window())
                    return output
                output.extend(self._gap_records(expected, sequence - 1))
            self._expected = sequence + 1
            output.append(candidate)
            if self._config.policy is LatePolicy.REORDER_WINDOW:
                while self._expected in self._window:
                    selected = self._expected
                    self._expected += 1
                    self._reordered += 1
                    output.append(self._window.pop(selected))
            return output
        self._late += 1
        if self._config.policy is LatePolicy.ACCEPT_IF_NEWER:
            output.append(candidate)
        else:
            self._late_dropped += 1
        return output

    def _drain_window(self) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for sequence in sorted(self._window):
            if self._expected is not None and sequence > self._expected:
                output.extend(self._gap_records(self._expected, sequence - 1))
            self._expected = sequence + 1
            self._reordered += 1
            output.append(self._window[sequence])
        self._window.clear()
        return output

    def finish(self) -> list[dict[str, Any]]:
        return self._drain_window()


def _exact_json(value: object) -> object:
    if value is None or type(value) in {bool, int, str}:
        return value
    if type(value) is float:
        selected = value
        if selected != selected or selected in {float("inf"), float("-inf")}:
            raise ValueError("stream values must be finite JSON")
        return selected
    if isinstance(value, list):
        return [_exact_json(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("stream object keys must be strings")
        return {cast(str, key): _exact_json(item) for key, item in value.items()}
    raise ValueError("stream values must be exact JSON")


class LineStreamAdapter:
    """Incrementally decode and sanitize newline-delimited records."""

    def __init__(self, buffer: RecordBuffer) -> None:
        if not isinstance(buffer, RecordBuffer):
            raise TypeError("line stream adapter requires a RecordBuffer")
        self._buffer = buffer
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._sanitizer = IncrementalParserSanitizer()
        self._pending = ""

    @property
    def buffer(self) -> RecordBuffer:
        return self._buffer

    def feed(self, value: str | bytes) -> int:
        if not isinstance(value, (str, bytes)):
            raise TypeError("line stream bytes must be text or bytes")
        decoded = value if isinstance(value, str) else self._decoder.decode(value)
        self._pending += self._sanitizer.feed(decoded)
        records = 0
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            self._buffer.ingest({"line": line.removesuffix("\r")})
            records += 1
        return records

    def finish(self) -> None:
        self._pending += self._sanitizer.feed(self._decoder.decode(b"", final=True))
        self._pending += self._sanitizer.finish()
        tail = self._pending.removesuffix("\r")
        self._pending = ""
        if tail:
            self._buffer.ingest({"line": tail})


class TokenStreamAdapter:
    """Coalesce token chunks into bounded frame-cadence batches."""

    DEFAULT_FRAME_MS = 33
    BATCH_BYTES = 4096

    def __init__(
        self,
        buffer: RecordBuffer,
        frame_ms: int = DEFAULT_FRAME_MS,
    ) -> None:
        if not isinstance(buffer, RecordBuffer):
            raise TypeError("token stream adapter requires a RecordBuffer")
        if type(frame_ms) is not int or not 1 <= frame_ms <= 60_000:
            raise ValueError("token stream frame cadence must be in [1, 60000] ms")
        self._buffer = buffer
        self._frame_ms = frame_ms
        self._pending = ""
        self._pending_bytes = 0
        self._window_start_ms = 0
        self._batches = 0

    @property
    def buffer(self) -> RecordBuffer:
        return self._buffer

    @property
    def batches(self) -> int:
        return self._batches

    def feed(self, chunk: str, now_ms: int) -> None:
        if not isinstance(chunk, str):
            raise TypeError("token stream chunk must be a string")
        if type(now_ms) is not int:
            raise TypeError("token stream monotonic time must be an integer")
        if not self._pending:
            self._window_start_ms = now_ms
        self._pending += chunk
        self._pending_bytes += len(chunk.encode("utf-8"))
        if (
            self._pending_bytes >= self.BATCH_BYTES
            or now_ms - self._window_start_ms >= self._frame_ms
        ):
            self._emit_batch()

    def flush_due(self, now_ms: int) -> bool:
        if type(now_ms) is not int:
            raise TypeError("token stream monotonic time must be an integer")
        if (
            not self._pending
            or now_ms < self._window_start_ms
            or now_ms - self._window_start_ms < self._frame_ms
        ):
            return False
        self._emit_batch()
        return True

    def finish(self, now_ms: int) -> None:
        if type(now_ms) is not int:
            raise TypeError("token stream monotonic time must be an integer")
        self._emit_batch()

    def _emit_batch(self) -> None:
        if not self._pending:
            return
        self._buffer.ingest({"text": self._pending})
        self._pending = ""
        self._pending_bytes = 0
        self._batches += 1


class EventStreamAdapter:
    """Buffer structured events with optional sequence normalization."""

    def __init__(
        self,
        buffer: RecordBuffer,
        sequence_field: str = "",
        sequencer_config: StreamSequencerConfig | None = None,
    ) -> None:
        if not isinstance(buffer, RecordBuffer):
            raise TypeError("event stream adapter requires a RecordBuffer")
        if not isinstance(sequence_field, str):
            raise TypeError("event stream sequence field must be a string")
        self._buffer = buffer
        self._sequence_field = sequence_field
        self._sequencer = StreamSequencer(sequencer_config)
        self._malformed = 0

    @property
    def buffer(self) -> RecordBuffer:
        return self._buffer

    @property
    def sequencer(self) -> StreamSequencer:
        return self._sequencer

    @property
    def malformed(self) -> int:
        return self._malformed

    def feed_event(self, event: object) -> None:
        if not isinstance(event, dict):
            self._malformed += 1
            return
        try:
            candidate = cast(dict[str, Any], _exact_json(event))
        except ValueError:
            self._malformed += 1
            return
        if not self._sequence_field:
            self._buffer.ingest(candidate)
            return
        sequence = candidate.get(self._sequence_field)
        if type(sequence) is not int or sequence < 0:
            self._malformed += 1
            return
        for record in self._sequencer.observe(sequence, candidate):
            self._buffer.ingest(record)

    def finish(self) -> None:
        for record in self._sequencer.finish():
            self._buffer.ingest(record)


def streaming_buffer(capacity: int = 256) -> RecordBuffer:
    """Return the ordinary drop-oldest buffer used by streaming adapters."""

    return RecordBuffer(capacity, EvictionPolicy.DROP_OLDEST)


__all__ = [
    "EventStreamAdapter",
    "LatePolicy",
    "LineStreamAdapter",
    "StreamSequencer",
    "StreamSequencerConfig",
    "TokenStreamAdapter",
    "is_gap_marker",
    "make_gap_marker",
    "streaming_buffer",
]

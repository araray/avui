"""Bounded line, token, and event streaming adapters (AVUI-DAT-029)."""

from __future__ import annotations

import codecs
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
import math
from typing import Any, cast

from avui.errors import ArgumentError, LifecycleError

from .buffers import MAX_RECORD_CAPACITY, EvictionPolicy, RecordBuffer
from .parsers import IncrementalParserSanitizer


_MAX_UINT64 = 2**64 - 1
_MAX_MONOTONIC_MS = 2**63 - 1
_MAX_SEQUENCE_FIELD_BYTES = 256
_MAX_JSON_DEPTH = 64
_MAX_JSON_NODES = 100_000
_DEFAULT_MAX_EVENT_BYTES = 1024 * 1024
_MAX_EVENT_BYTES = 16 * 1024 * 1024
_MAX_REORDER_BYTES = 16 * 1024 * 1024
_STREAM_INPUT_CHUNK = 64 * 1024


def _streaming_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _closed_stream(source: str, operation: str) -> LifecycleError:
    return LifecycleError(
        "cannot use a finished streaming adapter",
        code="runtime.streaming_adapter_closed",
        context={"operation": operation, "source": source},
        remediation="Create a new streaming adapter for another stream.",
    )


def _validate_buffer(buffer: object, source: str) -> RecordBuffer:
    if not isinstance(buffer, RecordBuffer):
        raise _streaming_argument(
            "streaming adapter requires a RecordBuffer",
            "buffer",
            source,
        )
    if buffer.policy is EvictionPolicy.BLOCK:
        raise _streaming_argument(
            "streaming adapters require a non-blocking buffer policy",
            "buffer",
            source,
            context={"policy": buffer.policy.value},
        )
    return buffer


def _validate_monotonic_ms(
    value: object,
    source: str,
    previous: int | None,
) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_MONOTONIC_MS:
        raise _streaming_argument(
            "stream monotonic time must be a non-negative signed-64 integer",
            "now_ms",
            source,
            context={"minimum": 0, "maximum": _MAX_MONOTONIC_MS},
        )
    if previous is not None and value < previous:
        raise _streaming_argument(
            "stream monotonic time must not move backwards",
            "now_ms",
            source,
            context={"minimum": previous},
        )
    return value


def _json_string_bytes(value: str) -> int:
    total = 2
    for character in value:
        codepoint = ord(character)
        if character in {'"', "\\"} or character in {"\b", "\f", "\n", "\r", "\t"}:
            total += 2
        elif codepoint < 0x20:
            total += 6
        elif 0xD800 <= codepoint <= 0xDFFF:
            raise UnicodeEncodeError(
                "utf-8",
                value,
                0,
                len(value),
                "surrogates are not valid Unicode scalar values",
            )
        elif codepoint <= 0x7F:
            total += 1
        elif codepoint <= 0x7FF:
            total += 2
        elif codepoint <= 0xFFFF:
            total += 3
        else:
            total += 4
    return total


def _copy_bounded_json(
    value: object,
    *,
    parameter: str,
    source: str,
    maximum_bytes: int,
) -> tuple[Any, int]:
    nodes = [0]
    active: set[int] = set()

    def copy(selected: object, depth: int, path: str) -> tuple[Any, int]:
        nodes[0] += 1
        if depth > _MAX_JSON_DEPTH or nodes[0] > _MAX_JSON_NODES:
            raise _streaming_argument(
                "stream record exceeds its structural bounds",
                parameter,
                source,
                context={
                    "maximum_depth": _MAX_JSON_DEPTH,
                    "maximum_nodes": _MAX_JSON_NODES,
                    "path": path,
                },
            )
        if selected is None:
            return None, 4
        if type(selected) is bool:
            return selected, 4 if selected else 5
        if type(selected) is int:
            if not -(2**63) <= selected <= _MAX_UINT64:
                raise _streaming_argument(
                    "stream record integer is outside the JSON integer domain",
                    parameter,
                    source,
                    context={"path": path},
                )
            return selected, len(str(selected))
        if type(selected) is float:
            if not math.isfinite(selected):
                raise _streaming_argument(
                    "stream record numbers must be finite",
                    parameter,
                    source,
                    context={"path": path},
                )
            return selected, len(repr(selected))
        if type(selected) is str:
            try:
                size = _json_string_bytes(selected)
            except UnicodeEncodeError as error:
                raise _streaming_argument(
                    "stream record strings must contain valid Unicode",
                    parameter,
                    source,
                    context={"path": path},
                ) from error
            return selected, size
        if type(selected) is list:
            identity = id(selected)
            if identity in active:
                raise _streaming_argument(
                    "stream records must not contain cycles",
                    parameter,
                    source,
                    context={"path": path},
                )
            active.add(identity)
            list_result: list[Any] = []
            size = 2
            try:
                for index, item in enumerate(cast(list[object], selected)):
                    copied, item_bytes = copy(item, depth + 1, f"{path}[{index}]")
                    size += item_bytes + int(index > 0)
                    if size > maximum_bytes:
                        raise _streaming_argument(
                            "stream record exceeds its byte limit",
                            parameter,
                            source,
                            context={"maximum_bytes": maximum_bytes, "path": path},
                        )
                    list_result.append(copied)
            finally:
                active.remove(identity)
            return list_result, size
        if type(selected) is dict:
            identity = id(selected)
            if identity in active:
                raise _streaming_argument(
                    "stream records must not contain cycles",
                    parameter,
                    source,
                    context={"path": path},
                )
            active.add(identity)
            dict_result: dict[str, Any] = {}
            size = 2
            try:
                for index, (key, item) in enumerate(
                    cast(dict[object, object], selected).items()
                ):
                    if type(key) is not str:
                        raise _streaming_argument(
                            "stream record object keys must be strings",
                            parameter,
                            source,
                            context={"path": path},
                        )
                    try:
                        key_bytes = _json_string_bytes(key)
                    except UnicodeEncodeError as error:
                        raise _streaming_argument(
                            "stream record keys must contain valid Unicode",
                            parameter,
                            source,
                            context={"path": path},
                        ) from error
                    copied, item_bytes = copy(item, depth + 1, f"{path}.{key}")
                    size += key_bytes + 1 + item_bytes + int(index > 0)
                    if size > maximum_bytes:
                        raise _streaming_argument(
                            "stream record exceeds its byte limit",
                            parameter,
                            source,
                            context={"maximum_bytes": maximum_bytes, "path": path},
                        )
                    dict_result[key] = copied
            finally:
                active.remove(identity)
            return dict_result, size
        raise _streaming_argument(
            "stream values must be exact JSON",
            parameter,
            source,
            context={"path": path, "type": type(selected).__name__},
        )

    try:
        copied, size = copy(value, 0, "$")
    except ArgumentError:
        raise
    except Exception as error:
        raise _streaming_argument(
            "stream record could not be read safely",
            parameter,
            source,
        ) from error
    if size > maximum_bytes:
        raise _streaming_argument(
            "stream record exceeds its byte limit",
            parameter,
            source,
            context={"maximum_bytes": maximum_bytes, "path": "$"},
        )
    return copied, size


class LatePolicy(str, Enum):
    ACCEPT_IF_NEWER = "accept-if-newer"
    REORDER_WINDOW = "reorder-window"
    DROP_LATE = "drop-late"


def make_gap_marker(from_sequence: int, to_sequence: int) -> dict[str, Any]:
    source = "avui.data.make_gap_marker"
    if type(from_sequence) is not int or not 0 <= from_sequence <= _MAX_UINT64:
        raise _streaming_argument(
            "stream gap start must be a uint64 integer",
            "from_sequence",
            source,
            context={"minimum": 0, "maximum": _MAX_UINT64},
        )
    if type(to_sequence) is not int or not from_sequence <= to_sequence <= _MAX_UINT64:
        raise _streaming_argument(
            "stream gap end must be an ordered uint64 integer",
            "to_sequence",
            source,
            context={"minimum": from_sequence, "maximum": _MAX_UINT64},
        )
    if to_sequence - from_sequence == _MAX_UINT64:
        raise _streaming_argument(
            "stream gap size exceeds the uint64 counter domain",
            "to_sequence",
            source,
            context={"maximum_missing": _MAX_UINT64},
        )
    return {
        "_gap": True,
        "from": from_sequence,
        "to": to_sequence,
        "missing": to_sequence - from_sequence + 1,
    }


def is_gap_marker(record: object) -> bool:
    return type(record) is dict and record.get("_gap") is True


@dataclass(frozen=True, slots=True)
class StreamSequencerConfig:
    policy: LatePolicy = LatePolicy.ACCEPT_IF_NEWER
    reorder_window: int = 64
    gap_markers: bool = True
    max_record_bytes: int = _DEFAULT_MAX_EVENT_BYTES

    def __post_init__(self) -> None:
        source = "avui.data.StreamSequencerConfig"
        if not isinstance(self.policy, LatePolicy):
            raise _streaming_argument(
                "stream late policy must be a LatePolicy",
                "policy",
                source,
            )
        if type(self.reorder_window) is not int or not 1 <= self.reorder_window <= 4096:
            raise _streaming_argument(
                "stream reorder window must be in [1, 4096]",
                "reorder_window",
                source,
                context={"minimum": 1, "maximum": 4096},
            )
        if type(self.gap_markers) is not bool:
            raise _streaming_argument(
                "stream gap_markers must be a boolean",
                "gap_markers",
                source,
            )
        if (
            type(self.max_record_bytes) is not int
            or not 1 <= self.max_record_bytes <= _MAX_EVENT_BYTES
        ):
            raise _streaming_argument(
                "stream record byte limit is outside its supported range",
                "max_record_bytes",
                source,
                context={"minimum": 1, "maximum": _MAX_EVENT_BYTES},
            )


class StreamSequencer:
    """Detect sequence gaps and apply one bounded late-record policy."""

    def __init__(self, config: StreamSequencerConfig | None = None) -> None:
        self._config = StreamSequencerConfig() if config is None else config
        if not isinstance(self._config, StreamSequencerConfig):
            raise _streaming_argument(
                "stream sequencer config must be typed",
                "config",
                "avui.data.StreamSequencer",
            )
        self._expected: int | None = None
        self._sequence_exhausted = False
        self._window: dict[int, tuple[dict[str, Any], int]] = {}
        self._window_bytes = 0
        self._gaps = 0
        self._late = 0
        self._late_dropped = 0
        self._reordered = 0
        self._missing = 0
        self._finished = False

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

    def _advance_after(self, sequence: int) -> None:
        if sequence == _MAX_UINT64:
            self._expected = _MAX_UINT64
            self._sequence_exhausted = True
        else:
            self._expected = sequence + 1

    def observe(self, sequence: int, record: dict[str, Any]) -> list[dict[str, Any]]:
        source = "avui.data.StreamSequencer.observe"
        if self._finished:
            raise _closed_stream(source, "observe")
        if type(sequence) is not int or not 0 <= sequence <= _MAX_UINT64:
            raise _streaming_argument(
                "stream sequence must be a uint64 integer",
                "sequence",
                source,
                context={"minimum": 0, "maximum": _MAX_UINT64},
            )
        if type(record) is not dict:
            raise _streaming_argument(
                "stream sequencer record must be an object",
                "record",
                source,
            )
        copied, candidate_bytes = _copy_bounded_json(
            record,
            parameter="record",
            source=source,
            maximum_bytes=self._config.max_record_bytes,
        )
        candidate = cast(dict[str, Any], copied)
        if self._expected is None:
            self._expected = sequence
        expected = self._expected
        output: list[dict[str, Any]] = []
        if not self._sequence_exhausted and sequence >= expected:
            if sequence > expected:
                if self._config.policy is LatePolicy.REORDER_WINDOW:
                    if sequence in self._window:
                        self._late += 1
                        self._late_dropped += 1
                        return output
                    self._window[sequence] = (candidate, candidate_bytes)
                    self._window_bytes += candidate_bytes
                    if (
                        len(self._window) >= self._config.reorder_window
                        or self._window_bytes >= _MAX_REORDER_BYTES
                    ):
                        output.extend(self._drain_window())
                    return output
                output.extend(self._gap_records(expected, sequence - 1))
            self._advance_after(sequence)
            output.append(candidate)
            if self._config.policy is LatePolicy.REORDER_WINDOW:
                while not self._sequence_exhausted and self._expected in self._window:
                    selected = self._expected
                    buffered, buffered_bytes = self._window.pop(selected)
                    self._window_bytes -= buffered_bytes
                    self._advance_after(selected)
                    self._reordered += 1
                    output.append(buffered)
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
            if (
                not self._sequence_exhausted
                and self._expected is not None
                and sequence > self._expected
            ):
                output.extend(self._gap_records(self._expected, sequence - 1))
            self._advance_after(sequence)
            self._reordered += 1
            output.append(self._window[sequence][0])
        self._window.clear()
        self._window_bytes = 0
        return output

    def finish(self) -> list[dict[str, Any]]:
        if self._finished:
            return []
        output = self._drain_window()
        self._finished = True
        return output


class LineStreamAdapter:
    """Incrementally decode and sanitize newline-delimited records."""

    MAX_RECORD_BYTES = 1024 * 1024

    def __init__(self, buffer: RecordBuffer) -> None:
        self._buffer = _validate_buffer(buffer, "avui.data.LineStreamAdapter")
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._sanitizer = IncrementalParserSanitizer()
        self._pending = ""
        self._pending_bytes = 0
        self._discarding_oversize = False
        self._malformed = 0
        self._truncated = 0
        self._finished = False

    @property
    def buffer(self) -> RecordBuffer:
        return self._buffer

    @property
    def malformed(self) -> int:
        return self._malformed

    @property
    def truncated(self) -> int:
        return self._truncated

    def feed(self, value: str | bytes) -> int:
        source = "avui.data.LineStreamAdapter.feed"
        if self._finished:
            raise _closed_stream(source, "feed")
        if type(value) not in {str, bytes}:
            raise _streaming_argument(
                "line stream input must be text or bytes",
                "value",
                source,
            )
        records = 0
        for offset in range(0, len(value), _STREAM_INPUT_CHUNK):
            part = value[offset : offset + _STREAM_INPUT_CHUNK]
            decoded = part if isinstance(part, str) else self._decoder.decode(part)
            records += self._consume_sanitized(self._sanitizer.feed(decoded))
        return records

    def finish(self) -> None:
        if self._finished:
            return
        self._consume_sanitized(
            self._sanitizer.feed(self._decoder.decode(b"", final=True))
        )
        self._consume_sanitized(self._sanitizer.finish())
        tail = self._pending.removesuffix("\r")
        self._pending = ""
        self._pending_bytes = 0
        if tail and not self._discarding_oversize:
            self._buffer.ingest({"line": tail})
        self._discarding_oversize = False
        self._finished = True

    def _append_segment(self, segment: str) -> int:
        if not segment or self._discarding_oversize:
            return 0
        encoded = segment.encode("utf-8")
        remaining = self.MAX_RECORD_BYTES - self._pending_bytes
        if len(encoded) <= remaining:
            self._pending += segment
            self._pending_bytes += len(encoded)
            return 0
        cut = remaining
        while cut > 0 and cut < len(encoded) and encoded[cut] & 0xC0 == 0x80:
            cut -= 1
        prefix = encoded[:cut]
        if prefix:
            self._pending += prefix.decode("utf-8")
        self._buffer.ingest(
            {
                "line": self._pending.removesuffix("\r"),
                "_error": "line exceeds streaming record byte limit",
                "_truncated": True,
            }
        )
        self._pending = ""
        self._pending_bytes = 0
        self._discarding_oversize = True
        self._malformed += 1
        self._truncated += 1
        return 1

    def _consume_sanitized(self, text: str) -> int:
        records = 0
        start = 0
        while True:
            newline = text.find("\n", start)
            end = len(text) if newline < 0 else newline
            records += self._append_segment(text[start:end])
            if newline < 0:
                return records
            if self._discarding_oversize:
                self._discarding_oversize = False
            else:
                self._buffer.ingest({"line": self._pending.removesuffix("\r")})
                records += 1
            self._pending = ""
            self._pending_bytes = 0
            start = newline + 1


class TokenStreamAdapter:
    """Coalesce token chunks into bounded frame-cadence batches."""

    DEFAULT_FRAME_MS = 33
    BATCH_BYTES = 4096

    def __init__(
        self,
        buffer: RecordBuffer,
        frame_ms: int = DEFAULT_FRAME_MS,
    ) -> None:
        source = "avui.data.TokenStreamAdapter"
        self._buffer = _validate_buffer(buffer, source)
        if type(frame_ms) is not int or not 1 <= frame_ms <= 60_000:
            raise _streaming_argument(
                "token stream frame cadence must be in [1, 60000] ms",
                "frame_ms",
                source,
                context={"minimum": 1, "maximum": 60_000},
            )
        self._frame_ms = frame_ms
        self._sanitizer = IncrementalParserSanitizer()
        self._pending = ""
        self._pending_bytes = 0
        self._window_start_ms = 0
        self._last_now_ms: int | None = None
        self._batches = 0

    @property
    def buffer(self) -> RecordBuffer:
        return self._buffer

    @property
    def batches(self) -> int:
        return self._batches

    def feed(self, chunk: str, now_ms: int) -> None:
        source = "avui.data.TokenStreamAdapter.feed"
        if type(chunk) is not str:
            raise _streaming_argument(
                "token stream chunk must be a string",
                "chunk",
                source,
            )
        selected_now = _validate_monotonic_ms(now_ms, source, self._last_now_ms)
        self._last_now_ms = selected_now
        for offset in range(0, len(chunk), _STREAM_INPUT_CHUNK):
            sanitized = self._sanitizer.feed(
                chunk[offset : offset + _STREAM_INPUT_CHUNK]
            )
            self._append_sanitized(sanitized, selected_now)

    def flush_due(self, now_ms: int) -> bool:
        source = "avui.data.TokenStreamAdapter.flush_due"
        selected_now = _validate_monotonic_ms(now_ms, source, self._last_now_ms)
        self._last_now_ms = selected_now
        if not self._pending or selected_now - self._window_start_ms < self._frame_ms:
            return False
        self._emit_batch()
        return True

    def finish(self, now_ms: int) -> None:
        source = "avui.data.TokenStreamAdapter.finish"
        selected_now = _validate_monotonic_ms(now_ms, source, self._last_now_ms)
        self._last_now_ms = selected_now
        self._append_sanitized(self._sanitizer.finish(), selected_now)
        self._emit_batch()
        self._sanitizer = IncrementalParserSanitizer()

    def _append_sanitized(self, text: str, now_ms: int) -> None:
        payload = text.encode("utf-8")
        offset = 0
        while offset < len(payload):
            if not self._pending:
                self._window_start_ms = now_ms
            room = self.BATCH_BYTES - self._pending_bytes
            take = min(room, len(payload) - offset)
            while (
                take > 0
                and offset + take < len(payload)
                and payload[offset + take] & 0xC0 == 0x80
            ):
                take -= 1
            if take == 0:
                self._emit_batch()
                continue
            piece = payload[offset : offset + take]
            self._pending += piece.decode("utf-8")
            self._pending_bytes += take
            offset += take
            if (
                self._pending_bytes >= self.BATCH_BYTES
                or now_ms - self._window_start_ms >= self._frame_ms
            ):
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
        source = "avui.data.EventStreamAdapter"
        self._buffer = _validate_buffer(buffer, source)
        if type(sequence_field) is not str:
            raise _streaming_argument(
                "event stream sequence field must be a string",
                "sequence_field",
                source,
            )
        if "\x00" in sequence_field:
            raise _streaming_argument(
                "event stream sequence field must be NUL-free text",
                "sequence_field",
                source,
            )
        try:
            sequence_field_bytes = len(sequence_field.encode("utf-8"))
        except UnicodeEncodeError as error:
            raise _streaming_argument(
                "event stream sequence field must contain valid Unicode",
                "sequence_field",
                source,
            ) from error
        if sequence_field_bytes > _MAX_SEQUENCE_FIELD_BYTES:
            raise _streaming_argument(
                "event stream sequence field exceeds its byte limit",
                "sequence_field",
                source,
                context={"maximum_bytes": _MAX_SEQUENCE_FIELD_BYTES},
            )
        self._sequence_field = sequence_field
        self._sequencer = StreamSequencer(sequencer_config)
        self._malformed = 0
        self._finished = False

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
        source = "avui.data.EventStreamAdapter.feed_event"
        if self._finished:
            raise _closed_stream(source, "feed_event")
        if type(event) is not dict:
            self._malformed += 1
            return
        try:
            copied, _ = _copy_bounded_json(
                event,
                parameter="event",
                source=source,
                maximum_bytes=self._sequencer._config.max_record_bytes,
            )
            candidate = cast(dict[str, Any], copied)
        except ArgumentError:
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
        if self._finished:
            return
        for record in self._sequencer.finish():
            self._buffer.ingest(record)
        self._finished = True


def streaming_buffer(capacity: int = 256) -> RecordBuffer:
    """Return the ordinary drop-oldest buffer used by streaming adapters."""

    if type(capacity) is not int or not 1 <= capacity <= MAX_RECORD_CAPACITY:
        raise _streaming_argument(
            "streaming buffer capacity is outside its supported range",
            "capacity",
            "avui.data.streaming_buffer",
            context={"minimum": 1, "maximum": MAX_RECORD_CAPACITY},
        )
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

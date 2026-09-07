"""The bounded time-travel debug buffer (file 13 §14.4.3; AVUI-OBS-015/016).

One bounded ring per runtime captures recent normalized input events,
provider deltas, scheduler ticks, and the resulting display-list frames
(defaults: 1,024 events and 120 frames, each configurable downward), so a
transient UI fault can be scrubbed after the fact instead of reproduced
live. The buffer is maintained only where a host enables it — it is inert
capture over injected state: no clock, no terminal, no provider, and no
application mutation exists behind this module.

Scrubbing moves a cursor through the retained frame history. The cursor is
deterministic and sequence-addressed, so it survives eviction: it rides the
application display sequence and is clamped forward to the oldest retained
frame when eviction drops it, never backward. In headless mode the same
cursor is scriptable (the failing-acceptance-scenario driver), and the
closed :data:`SCRUB_STATE_SCHEMA` document is the overlay-consumable state
projection; the visual overlay itself is registered elsewhere (B03 I03).

The buffer shares the §14.2.1 redaction pipeline: every captured value is
redacted and re-validated before retention, so enabling time travel never
creates a shadow credential store (AVUI-OBS-016). Retention is bounded per
stream with visible eviction accounting, plus an optional tick-based age
bound for frames (events and deltas carry no tick, so the age bound cannot
apply to them without inventing a timestamp). Saving finalizes the retained
history plus nothing else into a valid ``avui.record/v1`` envelope through
the ordinary recording codec of :mod:`avui.persistence.recording`, at any
retained horizon (including an empty buffer).

Parity contract with cpp/include/avui/observability/time_travel.hpp:
identical bounds, capture rules, sequence discipline, cursor semantics,
scrub-state document, evidence shape, and save order.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Deque

from avui.core.persistence import JsonValue, exact_json_value
from avui.data.redaction import RedactionPolicy, Redactor
from avui.data.sample import Sample
from avui.errors import ArgumentError, LifecycleError
from avui.persistence.recording import ApplicationRecorder, RecordingMetadata
from avui.render import DisplayList
from avui.runtime import Event

SCRUB_STATE_SCHEMA = "avui.scrub-state/v1"
DEFAULT_EVENT_CAPACITY = 1024
DEFAULT_PROVIDER_DELTA_CAPACITY = 1024
DEFAULT_FRAME_CAPACITY = 120
MINIMUM_CAPACITY = 1


class TimeTravelError(LifecycleError):
    """A time-travel buffer lifecycle, sequence, or scrub-range failure."""

    default_code = "observability.time_travel_error"
    default_remediation = (
        "Inspect the scrub state and perform the operation from a retained,"
        " open horizon."
    )


@dataclass(frozen=True, slots=True)
class _FrameEntry:
    seq: int
    epoch: int
    tick_ms: int
    first_event_seq: int | None
    last_event_seq: int | None
    frame: DisplayList


@dataclass(frozen=True, slots=True)
class FrameEvidence:
    """One retained frame with its causative retained events (§14.4.3)."""

    seq: int
    epoch: int
    tick_ms: int
    first_event_seq: int | None
    last_event_seq: int | None
    frame: DisplayList
    causative_events: tuple[Event, ...]

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "seq": self.seq,
            "epoch": self.epoch,
            "tickMs": self.tick_ms,
            "eventWindow": {
                "firstSeq": self.first_event_seq,
                "lastSeq": self.last_event_seq,
            },
            "frame": self.frame.to_json(),
            "causativeEvents": [event.to_json() for event in self.causative_events],
        }


def _capacity(value: object, name: str, default: int) -> int:
    if type(value) is not int or not MINIMUM_CAPACITY <= value <= default:
        raise ArgumentError(
            f"time-travel {name} must be between 1 and {default}",
            parameter=name,
            source="avui.observability.time_travel",
            context={"maximum": default},
        )
    return value


class TimeTravelBuffer:
    """Bounded capture of events, provider deltas, ticks, and frames.

    Single-writer: capture calls must come from the owning application
    writer; scrub and inspection are read-only projections. Every retained
    value passed the shared redaction pipeline first, and every capture is
    atomic: a rejected capture mutates nothing.
    """

    __slots__ = (
        "_cursor_seq",
        "_event_capacity",
        "_events",
        "_evicted_events",
        "_evicted_frames",
        "_evicted_provider_deltas",
        "_first_open_event_seq",
        "_frame_capacity",
        "_frames",
        "_last_event_seq",
        "_last_open_event_seq",
        "_max_age_ms",
        "_open",
        "_provider_delta_capacity",
        "_provider_deltas",
        "_redaction_applied",
        "_redactor",
    )

    def __init__(
        self,
        *,
        event_capacity: int = DEFAULT_EVENT_CAPACITY,
        provider_delta_capacity: int = DEFAULT_PROVIDER_DELTA_CAPACITY,
        frame_capacity: int = DEFAULT_FRAME_CAPACITY,
        max_age_ms: int | None = None,
        redaction_policy: RedactionPolicy | None = None,
    ) -> None:
        self._event_capacity = _capacity(
            event_capacity, "event_capacity", DEFAULT_EVENT_CAPACITY
        )
        self._provider_delta_capacity = _capacity(
            provider_delta_capacity,
            "provider_delta_capacity",
            DEFAULT_PROVIDER_DELTA_CAPACITY,
        )
        self._frame_capacity = _capacity(
            frame_capacity, "frame_capacity", DEFAULT_FRAME_CAPACITY
        )
        if max_age_ms is not None and (
            type(max_age_ms) is not int or not 1 <= max_age_ms <= 2**64 - 1
        ):
            raise ArgumentError(
                "time-travel max_age_ms must be a positive integer",
                parameter="max_age_ms",
                source="avui.observability.time_travel",
            )
        self._max_age_ms = max_age_ms
        self._redactor = Redactor(redaction_policy)
        self._events: Deque[Event] = deque()
        self._provider_deltas: Deque[Sample] = deque()
        self._frames: Deque[_FrameEntry] = deque()
        self._evicted_events = 0
        self._evicted_provider_deltas = 0
        self._evicted_frames = 0
        self._first_open_event_seq: int | None = None
        self._last_open_event_seq: int | None = None
        self._last_event_seq: int | None = None
        self._cursor_seq: int | None = None
        self._redaction_applied = False
        self._open = True

    # --- capture (writer-owned) ---

    def capture_event(self, event: Event) -> bool:
        """Retain one normalized input event; always succeeds while open.

        The entry is redacted and re-validated before retention. A sequence
        position not strictly greater than the previous event's is a stable
        structured failure: the buffer records the one shared application
        sequence domain, not a private one.
        """

        selected = self._redact_event(event)
        _strictly_increasing(selected.seq, self._last_event_seq, "event")
        self._events.append(selected)
        self._last_event_seq = selected.seq
        if self._first_open_event_seq is None:
            self._first_open_event_seq = selected.seq
        self._last_open_event_seq = selected.seq
        while len(self._events) > self._event_capacity:
            self._events.popleft()
            self._evicted_events += 1
        return True

    def capture_provider_delta(self, sample: Sample) -> bool:
        """Retain one provider output envelope as delivered to bindings."""

        selected = self._redact_sample(sample)
        previous = (
            self._provider_deltas[-1].sequence if self._provider_deltas else None
        )
        _strictly_increasing(selected.sequence, previous, "provider delta")
        self._provider_deltas.append(selected)
        while len(self._provider_deltas) > self._provider_delta_capacity:
            self._provider_deltas.popleft()
            self._evicted_provider_deltas += 1
        return True

    def capture_frame(self, tick_ms: int, frame: DisplayList) -> bool:
        """Retain one display-list frame delivered at a scheduler tick.

        The tick travels with its frame (the recording clock stream is
        aligned to frame sequences), and the frame's causative event window
        — the events captured since the previous frame — is frozen at
        capture time, so later eviction cannot rewrite history.
        """

        selected_tick = _tick(tick_ms)
        if not isinstance(frame, DisplayList):
            raise ArgumentError(
                "time-travel frame must be a DisplayList",
                parameter="frame",
                source="avui.observability.time_travel",
            )
        selected_frame = self._redact_frame(frame)
        previous = self._frames[-1].seq if self._frames else None
        _strictly_increasing(selected_frame.seq, previous, "frame")
        first = self._first_open_event_seq
        last = self._last_open_event_seq
        self._frames.append(
            _FrameEntry(
                selected_frame.seq,
                selected_frame.epoch,
                selected_tick,
                first,
                last,
                selected_frame,
            )
        )
        self._first_open_event_seq = None
        self._last_open_event_seq = None
        self._evict_frames(selected_tick)
        return True

    # --- lifecycle ---

    @property
    def open(self) -> bool:
        return self._open

    def close(self) -> None:
        """Stop retention permanently. Idempotent; reads stay available."""

        self._open = False

    def reset(self) -> None:
        """Drop every retained entry and counter, and reopen the cursor.

        Terminal closure is not undoable: :meth:`reset` on a closed buffer
        is a structured failure.
        """

        if not self._open:
            raise TimeTravelError(
                "cannot reset a closed time-travel buffer",
                code="observability.time_travel_state",
                context={"open": self._open},
            )
        self._events.clear()
        self._provider_deltas.clear()
        self._frames.clear()
        self._evicted_events = 0
        self._evicted_provider_deltas = 0
        self._evicted_frames = 0
        self._first_open_event_seq = None
        self._last_open_event_seq = None
        self._last_event_seq = None
        self._cursor_seq = None
        self._redaction_applied = False

    # --- scrub cursor (read-only) ---

    @property
    def frame_count(self) -> int:
        return len(self._frames)

    def scrub_to_index(self, index: int) -> None:
        """Pin the cursor to the retained frame at 0-based ``index``."""

        selected = self._frame_index(index, "index")
        self._cursor_seq = self._frames[selected].seq

    def scrub_to_seq(self, seq: int) -> None:
        """Pin the cursor to the retained frame with application seq ``seq``."""

        _tick(seq, "seq")
        for entry in self._frames:
            if entry.seq == seq:
                self._cursor_seq = seq
                return
        raise TimeTravelError(
            "scrub sequence is outside the retained range",
            code="observability.time_travel_scrub_range",
            context=self._scrub_range_context(),
        )

    def scrub_backward(self, count: int = 1) -> None:
        """Move the cursor ``count`` frames toward the oldest retained."""

        target = self._stepped_index(-_count(count, "count"))
        self._cursor_seq = self._frames[target].seq

    def scrub_forward(self, count: int = 1) -> None:
        """Move the cursor ``count`` frames toward the newest retained."""

        target = self._stepped_index(_count(count, "count"))
        self._cursor_seq = self._frames[target].seq

    def scrub_oldest(self) -> None:
        """Pin the cursor to the oldest retained frame."""

        if not self._frames:
            raise TimeTravelError(
                "scrub requires a retained frame",
                code="observability.time_travel_scrub_range",
                context=self._scrub_range_context(),
            )
        self._cursor_seq = self._frames[0].seq

    def scrub_newest(self) -> None:
        """Release the cursor to the live edge; it follows new frames."""

        self._cursor_seq = None

    @property
    def cursor_live(self) -> bool:
        return self._cursor_seq is None

    def cursor_index(self) -> int | None:
        """The 0-based retained index of the cursor, or None at the live edge."""

        if self._cursor_seq is None:
            return None
        for index, entry in enumerate(self._frames):
            if entry.seq == self._cursor_seq:
                return index
        return None

    def cursor_seq(self) -> int | None:
        return self._cursor_seq

    # --- projections ---

    def scrub_state(self) -> dict[str, JsonValue]:
        """The closed overlay-consumable scrub state document.

        This is the bounded state projection the visual overlay renders;
        it tells the truth about bounds, retention, eviction, redaction,
        and cursor position, and it is canonical-JSON stable.
        """

        oldest = self._frames[0] if self._frames else None
        newest = self._frames[-1] if self._frames else None
        return {
            "$schema": SCRUB_STATE_SCHEMA,
            "bounds": {
                "eventCapacity": self._event_capacity,
                "providerDeltaCapacity": self._provider_delta_capacity,
                "frameCapacity": self._frame_capacity,
                "maxAgeMs": self._max_age_ms,
            },
            "counts": {
                "events": len(self._events),
                "providerDeltas": len(self._provider_deltas),
                "frames": len(self._frames),
            },
            "cursor": {
                "live": self._cursor_seq is None,
                "index": self.cursor_index(),
                "seq": self._cursor_seq,
            },
            "eviction": {
                "events": self._evicted_events,
                "providerDeltas": self._evicted_provider_deltas,
                "frames": self._evicted_frames,
            },
            "open": self._open,
            "range": {
                "oldestSeq": None if oldest is None else oldest.seq,
                "newestSeq": None if newest is None else newest.seq,
                "oldestTickMs": None if oldest is None else oldest.tick_ms,
                "newestTickMs": None if newest is None else newest.tick_ms,
            },
            "redactionApplied": self._redaction_applied,
        }

    def evidence_window(self, count: int) -> tuple[FrameEvidence, ...]:
        """The up-to-``count`` retained frames ending at the cursor.

        The headless evidence dump behind "the 20 frames before the
        divergence": at the live edge the window ends at the newest frame.
        Each entry carries the frame and the causative events still
        retained inside its frozen event window.
        """

        selected = _count(count, "count")
        if selected > self._frame_capacity:
            raise ArgumentError(
                "time-travel evidence window cannot exceed the frame capacity",
                parameter="count",
                source="avui.observability.time_travel",
                context={"maximum": self._frame_capacity},
            )
        end = len(self._frames)
        cursor = self.cursor_index()
        if cursor is not None:
            end = cursor + 1
        start = max(0, end - selected)
        frames = tuple(self._frames)
        events = tuple(self._events)
        return tuple(
            self._evidence(entry, events) for entry in frames[start:end]
        )

    def save(
        self, path: str | os.PathLike[str], recorder: ApplicationRecorder
    ) -> RecordingMetadata:
        """Finalize the retained history into a valid ``avui.record/v1`` file.

        The retained entries are fed, in application order, through the
        ordinary recording codec injected by the host — the buffer owns no
        header/identity of its own — and the codec's finalization publishes
        the artifact atomically. Saving is read-only for the buffer: no
        entry, counter, or cursor changes, so saving at any retained
        horizon (including empty) neither mutates the live application nor
        disturbs an active scrub.
        """

        if not isinstance(path, (str, os.PathLike)):
            raise ArgumentError(
                "time-travel save path must be a filesystem path",
                parameter="path",
                source="avui.observability.time_travel",
            )
        if not isinstance(recorder, ApplicationRecorder):
            raise ArgumentError(
                "time-travel save requires an ApplicationRecorder",
                parameter="recorder",
                source="avui.observability.time_travel",
            )
        selected_path = Path(path)
        for event in self._events:
            recorder.capture_input(event)
        for sample in self._provider_deltas:
            recorder.capture_provider(sample)
        for entry in self._frames:
            recorder.capture_frame(entry.tick_ms, entry.frame)
        return recorder.finalize(selected_path)

    # --- internals ---

    def _require_open(self) -> None:
        if not self._open:
            raise TimeTravelError(
                "capture is closed for this time-travel buffer",
                code="observability.time_travel_state",
                context={"open": False},
            )

    def _redact_event(self, event: Event) -> Event:
        self._require_open()
        if not isinstance(event, Event):
            raise ArgumentError(
                "time-travel event must be an Event",
                parameter="event",
                source="avui.observability.time_travel",
            )
        return Event.from_json(self._redact(event.to_json()))

    def _redact_sample(self, sample: Sample) -> Sample:
        self._require_open()
        if not isinstance(sample, Sample):
            raise ArgumentError(
                "time-travel provider delta must be a Sample",
                parameter="sample",
                source="avui.observability.time_travel",
            )
        return Sample.from_json(self._redact(sample.to_json()))

    def _redact_frame(self, frame: DisplayList) -> DisplayList:
        self._require_open()
        return DisplayList.from_json(self._redact(frame.to_json()))

    def _redact(self, raw: object) -> JsonValue:
        value = exact_json_value(raw, context="time-travel capture")
        selected = self._redactor.redact(value)
        if selected != value:
            self._redaction_applied = True
        return selected

    def _evict_frames(self, newest_tick: int) -> None:
        while len(self._frames) > self._frame_capacity:
            self._frames.popleft()
            self._evicted_frames += 1
        if self._max_age_ms is not None:
            horizon = newest_tick - self._max_age_ms
            while self._frames and self._frames[0].tick_ms < horizon:
                self._frames.popleft()
                self._evicted_frames += 1
        if self._frames:
            oldest = self._frames[0].seq
            if self._cursor_seq is not None and self._cursor_seq < oldest:
                self._cursor_seq = oldest

    def _frame_index(self, index: int, name: str) -> int:
        selected = _count(index, name)
        if not self._frames or selected >= len(self._frames):
            raise TimeTravelError(
                "scrub index is outside the retained range",
                code="observability.time_travel_scrub_range",
                context=self._scrub_range_context(),
            )
        return selected

    def _stepped_index(self, delta: int) -> int:
        current = self.cursor_index()
        if current is None:
            current = len(self._frames) - 1
        target = current + delta
        if not self._frames or not 0 <= target < len(self._frames):
            raise TimeTravelError(
                "scrub step is outside the retained range",
                code="observability.time_travel_scrub_range",
                context=self._scrub_range_context(),
            )
        return target

    def _scrub_range_context(self) -> dict[str, JsonValue]:
        return {
            "frames": len(self._frames),
            "oldestSeq": None if not self._frames else self._frames[0].seq,
            "newestSeq": None if not self._frames else self._frames[-1].seq,
        }

    def _evidence(self, entry: _FrameEntry, events: tuple[Event, ...]) -> FrameEvidence:
        causative = tuple(
            event
            for event in events
            if entry.first_event_seq is not None
            and entry.last_event_seq is not None
            and entry.first_event_seq <= event.seq <= entry.last_event_seq
        )
        return FrameEvidence(
            entry.seq,
            entry.epoch,
            entry.tick_ms,
            entry.first_event_seq,
            entry.last_event_seq,
            entry.frame,
            causative,
        )


def _tick(value: object, name: str = "tick_ms") -> int:
    if type(value) is not int or not 0 <= value <= 2**64 - 1:
        raise ArgumentError(
            f"time-travel {name} must be an unsigned integer",
            parameter=name,
            source="avui.observability.time_travel",
        )
    return value


def _count(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ArgumentError(
            f"time-travel {name} must be a non-negative integer",
            parameter=name,
            source="avui.observability.time_travel",
        )
    return value


def _strictly_increasing(seq: int, previous: int | None, stream: str) -> None:
    if previous is not None and seq <= previous:
        raise TimeTravelError(
            f"time-travel {stream} sequence is not strictly increasing",
            code="observability.time_travel_sequence",
            context={"previous": previous, "seq": seq},
        )


def canonical_scrub_state(state: dict[str, JsonValue]) -> bytes:
    """Canonical JSON bytes of a scrub-state document (cross-runtime parity)."""

    return json.dumps(
        state,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


__all__ = [
    "DEFAULT_EVENT_CAPACITY",
    "DEFAULT_FRAME_CAPACITY",
    "DEFAULT_PROVIDER_DELTA_CAPACITY",
    "MINIMUM_CAPACITY",
    "SCRUB_STATE_SCHEMA",
    "FrameEvidence",
    "TimeTravelBuffer",
    "TimeTravelError",
    "canonical_scrub_state",
]

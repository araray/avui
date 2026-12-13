"""Normalized, bounded event records for every AVUI event boundary."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import math
from typing import Any, Callable, ClassVar, Final, cast

from avui.core import validate_address
from avui.errors import ValidationError

from .clock import Clock


_MAX_EVENT_JSON_DEPTH: Final = 64
_MAX_EVENT_JSON_NODES: Final = 100_000
_INT64_MIN: Final = -(1 << 63)
_INT64_MAX: Final = (1 << 63) - 1
_UINT64_MAX: Final = (1 << 64) - 1
_MODIFIERS: Final = frozenset({"shift", "ctrl", "alt", "meta"})
_EVENT_KEYS: Final = frozenset(
    {
        "$schema",
        "type",
        "seq",
        "ts_ms",
        "source",
        "target",
        "payload",
        "modifiers",
        "phase",
        "handled",
        "default_prevented",
        "trace_id",
    }
)
_TAXONOMY: Final = frozenset(
    {
        "app.lifecycle.changed",
        "view.state.changed",
        "view.activated",
        "view.deactivated",
        "view.available",
        "view.unavailable",
        "view.revived",
        "view.wip.timeout",
        "view.worker.died",
        "view.terminated",
        "view.resized",
        "input.key.pressed",
        "input.key.unhandled",
        "input.text",
        "input.paste",
        "input.mouse.pressed",
        "input.mouse.moved",
        "input.mouse.released",
        "input.mouse.wheel",
        "focus.request",
        "focus.in",
        "focus.out",
        "focus.within",
        "focus.trap.empty",
        "focus.trap.violation",
        "command.invoked",
        "command.completed",
        "command.failed",
        "command.cancelled",
        "provider.state.changed",
        "provider.sample",
        "timer.fired",
        "widget.activated",
        "text.changed",
        "text.submitted",
        "text.validation_failed",
        "view.searched",
        "view.follow_paused",
        "view.follow_resumed",
        "markdown.link_activated",
        "list.selection_changed",
        "list.item_activated",
        "list.filter_changed",
        "table.selection_changed",
        "table.sort_changed",
        "table.filter_changed",
        "table.cell_activated",
        "form.value_changed",
        "tree.node_expanded",
        "tree.node_collapsed",
        "tree.selection_changed",
        "tree.branch_error",
        "select.chosen",
        "menu.invoked",
        "palette.invoked",
        "completion.accepted",
        "dialog.opened",
        "dialog.closed",
        "notification.posted",
        "notification.expired",
        "notification.acknowledged",
        "approval.requested",
        "approval.presented",
        "approval.decided",
        "approval.timed_out",
        "approval.withdrawn",
        "session.connecting",
        "session.authenticated",
        "session.rejected",
        "session.active",
        "session.paused",
        "session.resumed",
        "session.quarantined",
        "session.disconnected",
        "layout.oscillation",
        "widget.collapsed",
        "widget.error",
        "runtime.queue.overflow",
    }
)


class EventErrorKind(str, Enum):
    INVALID_SHAPE = "invalid_shape"
    INVALID_TYPE = "invalid_type"
    INVALID_PAYLOAD = "invalid_payload"
    INVALID_ADDRESS = "invalid_address"
    INVALID_MODIFIER = "invalid_modifier"
    RESERVED_NAMESPACE = "reserved_namespace"


class EventError(ValidationError):
    """Typed Schema 5.3 validation failure."""

    def __init__(self, kind: EventErrorKind, detail: str) -> None:
        self.kind = kind
        super().__init__(f"avui.Event: {detail}")


class EventPhase(str, Enum):
    CAPTURE = "capture"
    TARGET = "target"
    BUBBLE = "bubble"
    DIRECT = "direct"


class EventEmitterOrigin(str, Enum):
    FRAMEWORK = "framework"
    APPLICATION = "application"


def _valid_utf8(value: str) -> bool:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return True


def _well_formed_dotted(value: object) -> bool:
    if (
        type(value) is not str
        or not value
        or value.startswith(".")
        or value.endswith(".")
    ):
        return False
    return ".." not in value and all(
        character == "."
        or character == "_"
        or "a" <= character <= "z"
        or "0" <= character <= "9"
        for character in value
    )


def is_user_event_type(event_type: object) -> bool:
    return (
        type(event_type) is str
        and event_type.startswith("user.")
        and len(event_type) > 5
        and _well_formed_dotted(event_type)
    )


def valid_event_type(event_type: object) -> bool:
    if not _well_formed_dotted(event_type):
        return False
    assert isinstance(event_type, str)
    return (
        event_type in _TAXONOMY
        or (event_type.startswith("focus.scope.") and len(event_type) > 12)
        or is_user_event_type(event_type)
    )


def normalize_modifiers(modifiers: tuple[str, ...]) -> tuple[str, ...]:
    if type(modifiers) is not tuple:
        raise EventError(
            EventErrorKind.INVALID_MODIFIER,
            "field 'modifiers' must be a tuple of strings",
        )
    if any(
        type(modifier) is not str or modifier not in _MODIFIERS
        for modifier in modifiers
    ):
        raise EventError(
            EventErrorKind.INVALID_MODIFIER,
            "modifier must be one of {shift, ctrl, alt, meta}",
        )
    return tuple(sorted(set(modifiers)))


def _json_copy(value: object) -> Any:
    nodes = [0]
    active: set[int] = set()

    def copy(current: object, depth: int) -> Any:
        nodes[0] += 1
        if depth > _MAX_EVENT_JSON_DEPTH or nodes[0] > _MAX_EVENT_JSON_NODES:
            raise EventError(
                EventErrorKind.INVALID_PAYLOAD,
                "payload exceeds JSON structural bounds",
            )
        if current is None or type(current) is bool:
            return current
        if type(current) is int:
            integer = current
            if integer < _INT64_MIN or integer > _UINT64_MAX:
                raise EventError(
                    EventErrorKind.INVALID_PAYLOAD,
                    "payload integer is outside the signed/unsigned 64-bit JSON domain",
                )
            return integer
        if type(current) is float:
            number = current
            if not math.isfinite(number):
                raise EventError(
                    EventErrorKind.INVALID_PAYLOAD,
                    "payload contains a non-finite JSON number",
                )
            return number
        if type(current) is str:
            string = current
            if not _valid_utf8(string):
                raise EventError(
                    EventErrorKind.INVALID_PAYLOAD,
                    "payload contains an invalid Unicode string",
                )
            return string
        if type(current) not in {list, dict}:
            raise EventError(
                EventErrorKind.INVALID_PAYLOAD,
                "payload must contain only exact JSON value types",
            )

        identity = id(current)
        if identity in active:
            raise EventError(
                EventErrorKind.INVALID_PAYLOAD,
                "payload contains a reference cycle",
            )
        active.add(identity)
        try:
            if type(current) is list:
                return [
                    copy(item, depth + 1)
                    for item in cast(list[object], current)
                ]
            result: dict[str, Any] = {}
            for key, item in cast(dict[object, object], current).items():
                if type(key) is not str or not _valid_utf8(key):
                    raise EventError(
                        EventErrorKind.INVALID_PAYLOAD,
                        "payload object keys must be valid Unicode strings",
                    )
                result[key] = copy(item, depth + 1)
            return result
        finally:
            active.remove(identity)

    return copy(value, 0)


def _require_text(value: object, field: str) -> str:
    if type(value) is not str or not _valid_utf8(value):
        raise EventError(
            EventErrorKind.INVALID_SHAPE,
            f"field {field!r} must be a valid Unicode string",
        )
    return value


@dataclass(frozen=True, slots=True)
class Event:
    """Schema 5.3's backend-neutral event envelope (AVUI-EVT-001/002)."""

    SCHEMA: ClassVar[str] = "avui.event/v1"

    type: str
    seq: int = 0
    ts_ms: int = 0
    source: str = ""
    target: str | None = None
    payload: Any = None
    modifiers: tuple[str, ...] = ()
    phase: EventPhase = EventPhase.TARGET
    handled: bool = False
    default_prevented: bool = False
    trace_id: str = ""

    def __post_init__(self) -> None:
        copied_payload = self._validated_payload()
        object.__setattr__(self, "payload", copied_payload)

    def _validated_payload(self) -> Any:
        if not valid_event_type(self.type):
            raise EventError(
                EventErrorKind.INVALID_TYPE,
                f"type {self.type!r} is not in the Table 5.9 taxonomy",
            )
        if type(self.seq) is not int or not 0 <= self.seq <= _UINT64_MAX:
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "field 'seq' must be an unsigned 64-bit integer",
            )
        if type(self.ts_ms) is not int or not 0 <= self.ts_ms <= _INT64_MAX:
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "field 'ts_ms' must be a non-negative signed 64-bit integer",
            )
        _require_text(self.source, "source")
        if self.target is not None and not validate_address(self.target):
            raise EventError(
                EventErrorKind.INVALID_ADDRESS,
                f"target {self.target!r} is not a valid avui:// address",
            )
        normalized = normalize_modifiers(self.modifiers)
        if normalized != self.modifiers:
            object.__setattr__(self, "modifiers", normalized)
        if not isinstance(self.phase, EventPhase):
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "field 'phase' must be an EventPhase",
            )
        if (
            type(self.handled) is not bool
            or type(self.default_prevented) is not bool
        ):
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "handled fields must be booleans",
            )
        _require_text(self.trace_id, "trace_id")
        return _json_copy(self.payload)

    def validate(self) -> None:
        """Revalidate a record after any nested payload mutation."""

        self._validated_payload()

    def to_json(self) -> dict[str, Any]:
        payload = self._validated_payload()
        return {
            "$schema": self.SCHEMA,
            "type": self.type,
            "seq": self.seq,
            "ts_ms": self.ts_ms,
            "source": self.source,
            "target": self.target,
            "payload": payload,
            "modifiers": list(self.modifiers),
            "phase": self.phase.value,
            "handled": self.handled,
            "default_prevented": self.default_prevented,
            "trace_id": self.trace_id,
        }

    def serialize(self) -> str:
        return json.dumps(
            self.to_json(),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, value: object) -> Event:
        if type(value) is not dict:
            raise EventError(
                EventErrorKind.INVALID_SHAPE, "event must be an object"
            )
        record = cast(dict[object, object], value)
        if set(record) != _EVENT_KEYS or any(
            type(key) is not str for key in record
        ):
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "event must contain exactly the 12 Schema 5.3 fields",
            )
        if record["$schema"] != cls.SCHEMA:
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "schema must be 'avui.event/v1'",
            )
        phase_value = record["phase"]
        if type(phase_value) is not str:
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "field 'phase' must be a string",
            )
        try:
            phase = EventPhase(phase_value)
        except ValueError as error:
            raise EventError(
                EventErrorKind.INVALID_SHAPE, "unknown phase"
            ) from error
        modifiers_value = record["modifiers"]
        if type(modifiers_value) is not list or any(
            type(item) is not str
            for item in cast(list[object], modifiers_value)
        ):
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "field 'modifiers' must be an array of strings",
            )
        modifiers = tuple(cast(list[str], modifiers_value))
        if normalize_modifiers(modifiers) != modifiers:
            raise EventError(
                EventErrorKind.INVALID_MODIFIER,
                "field 'modifiers' must be sorted and unique",
            )
        return cls(
            type=_require_text(record["type"], "type"),
            seq=cast(int, record["seq"]),
            ts_ms=cast(int, record["ts_ms"]),
            source=_require_text(record["source"], "source"),
            target=cast(str | None, record["target"]),
            payload=record["payload"],
            modifiers=modifiers,
            phase=phase,
            handled=cast(bool, record["handled"]),
            default_prevented=cast(bool, record["default_prevented"]),
            trace_id=_require_text(record["trace_id"], "trace_id"),
        )

    @classmethod
    def deserialize(cls, text: str) -> Event:
        if type(text) is not str:
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "serialized event must be a string",
            )
        try:
            value = json.loads(text)
        except (json.JSONDecodeError, RecursionError) as error:
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "malformed event JSON",
            ) from error
        return cls.from_json(value)


class EventEmitter:
    """Stamp events in one application sequence and monotonic time domain."""

    def __init__(
        self,
        seq_source: Callable[[], int],
        clock: Clock,
        source: str,
        origin: EventEmitterOrigin = EventEmitterOrigin.FRAMEWORK,
    ) -> None:
        if not callable(seq_source):
            raise TypeError("event sequence source must be callable")
        if (
            type(source) is not str
            or not source
            or not _valid_utf8(source)
        ):
            raise ValueError(
                "event emitter source must be non-empty valid Unicode"
            )
        if not isinstance(origin, EventEmitterOrigin):
            raise TypeError(
                "event emitter origin must be an EventEmitterOrigin"
            )
        self._seq_source = seq_source
        self._clock = clock
        self._source = source
        self._origin = origin

    @property
    def source(self) -> str:
        return self._source

    @property
    def origin(self) -> EventEmitterOrigin:
        return self._origin

    @property
    def clock(self) -> Clock:
        """The monotonic clock this emitter stamps ``ts_ms`` from."""

        return self._clock

    def emit(
        self,
        event_type: str,
        payload: Any = None,
        target: str | None = None,
        phase: EventPhase = EventPhase.TARGET,
        modifiers: tuple[str, ...] = (),
        *,
        trace_id: str = "",
    ) -> Event:
        if (
            is_user_event_type(event_type)
            and self._origin is not EventEmitterOrigin.APPLICATION
        ):
            raise EventError(
                EventErrorKind.RESERVED_NAMESPACE,
                "framework emitters may not emit reserved user.* events",
            )
        now_ms = self._clock.now_ms
        if (
            type(now_ms) is not int
            or not 0 <= now_ms <= _INT64_MAX
        ):
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "event clock must return non-negative signed 64-bit milliseconds",
            )
        event = Event(
            type=event_type,
            seq=0,
            ts_ms=now_ms,
            source=self._source,
            target=target,
            payload=payload,
            modifiers=modifiers,
            phase=phase,
            trace_id=trace_id,
        )
        seq = self._seq_source()
        if type(seq) is not int or not 0 <= seq <= _UINT64_MAX:
            raise EventError(
                EventErrorKind.INVALID_SHAPE,
                "event sequence source must return an unsigned 64-bit integer",
            )
        object.__setattr__(event, "seq", seq)
        return event


__all__ = [
    "Event",
    "EventEmitter",
    "EventEmitterOrigin",
    "EventError",
    "EventErrorKind",
    "EventPhase",
    "is_user_event_type",
    "normalize_modifiers",
    "valid_event_type",
]

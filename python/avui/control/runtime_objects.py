"""Live runtime object resolution for control-plane inspection."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any, Callable, Final, Protocol, cast, runtime_checkable

from avui.commands import (
    CommandContext,
    CommandExposureKind,
    CommandRegistry,
    CommandResult,
    CommandStatus,
)
from avui.core import (
    Enablement,
    Point,
    canonicalize_address,
    encode_segment,
    parse_address,
)
from avui.core.persistence import JsonValue
from avui.data import (
    Binding,
    BindingEngine,
    BindingReevaluationOutcome,
    ModelRegistry,
    ProviderManager,
)
from avui.events import effectively_visible, hit_test
from avui.errors import ProtocolError
from avui.focus import FocusNode
from avui.input import parse_key_chord
from avui.runtime import AppState, Application, EventEmitter, ViewState
from avui.persistence.export import (
    ExportDataset,
    ExportOperationResult,
    ExportRequest,
    ExportScope,
    ExportService,
    ExportStart,
)
from avui.tags import SelectionManager, TagIndex
from avui.text import grapheme_count
from avui.widget import PropertyAssignStatus, SemanticTree, Widget, WidgetTree

from .approval import ApprovalRegistry
from .session import SessionRegistry
from .snapshot_service import (
    SnapshotControlService,
    SnapshotOperationResult,
    SnapshotStart,
)

_OBJECT_CLASSES: Final = frozenset(
    {
        "app",
        "session",
        "view",
        "overlay",
        "widget",
        "provider",
        "model",
        "binding",
        "command",
        "selection",
        "tag",
        "snapshot",
        "approval",
        "diagnostic",
        "semantree",
    }
)
_GET_OBJECT_CLASSES: Final = frozenset(
    {
        "widget",
        "provider",
        "model",
        "binding",
        "command",
        "selection",
        "approval",
        "diagnostic",
        "semantree",
    }
)
_WATCH_OBJECT_CLASSES: Final = frozenset(
    {"view", "widget", "provider", "model", "selection", "tag", "semantree"}
)


class ControlObjectResolverError(ProtocolError):
    """A live resolver or inspection report violates its bounded contract."""


@dataclass(frozen=True, slots=True)
class InspectionReport:
    object_class: str
    identifier: str
    summary: str
    child_addresses: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.object_class not in _OBJECT_CLASSES:
            raise ControlObjectResolverError("inspection class is unknown")
        if (
            not isinstance(self.identifier, str)
            or not self.identifier
            or self.identifier in {".", ".."}
            or "\x00" in self.identifier
            or len(self.identifier) > 256
        ):
            raise ControlObjectResolverError("inspection id must be bounded text")
        if (
            not isinstance(self.summary, str)
            or not self.summary
            or "\x00" in self.summary
            or len(self.summary) > 1024
        ):
            raise ControlObjectResolverError("inspection summary must be bounded text")
        if not isinstance(self.child_addresses, tuple):
            raise TypeError("inspection child addresses must be a tuple")
        if len(self.child_addresses) > 10_000 or len(set(self.child_addresses)) != len(
            self.child_addresses
        ):
            raise ControlObjectResolverError(
                "inspection child addresses must be bounded and unique"
            )
        for address in self.child_addresses:
            if (
                not isinstance(address, str)
                or len(address) > 4096
                or canonicalize_address(address) != address
            ):
                raise ControlObjectResolverError(
                    "inspection child address must be canonical"
                )

    def to_json(self) -> dict[str, object]:
        return {
            "class": self.object_class,
            "id": self.identifier,
            "summary": self.summary,
            "childAddresses": list(self.child_addresses),
        }


@dataclass(frozen=True, slots=True)
class ObjectState:
    """One isolated exact-JSON state projection for a live control object."""

    object_class: str
    identifier: str
    address: str
    state: dict[str, object]

    def __post_init__(self) -> None:
        if self.object_class not in _GET_OBJECT_CLASSES:
            raise ControlObjectResolverError("object-state class is not readable")
        if (
            not isinstance(self.identifier, str)
            or not self.identifier
            or self.identifier in {".", ".."}
            or "\x00" in self.identifier
            or len(self.identifier) > 256
        ):
            raise ControlObjectResolverError("object-state id must be bounded text")
        if not isinstance(self.address, str) or len(self.address) > 4096:
            raise ControlObjectResolverError("object-state address must be bounded")
        try:
            parsed = parse_address(self.address)
            if (
                canonicalize_address(self.address) != self.address
                or parsed.object_class != self.object_class
                or not parsed.chain
                or parsed.chain[-1][1] != self.identifier
            ):
                raise ControlObjectResolverError(
                    "object-state address does not identify its object"
                )
        except (TypeError, ValueError) as error:
            if isinstance(error, ControlObjectResolverError):
                raise
            raise ControlObjectResolverError(
                "object-state address must be canonical"
            ) from error
        if not isinstance(self.state, dict):
            raise TypeError("object-state payload must be an object")
        try:
            isolated = json.loads(
                json.dumps(
                    self.state,
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError, UnicodeError) as error:
            raise ControlObjectResolverError(
                "object-state payload must be exact JSON"
            ) from error
        object.__setattr__(self, "state", isolated)

    def to_json(self) -> dict[str, object]:
        return {
            "class": self.object_class,
            "id": self.identifier,
            "address": self.address,
            "state": deepcopy(self.state),
        }


@dataclass(frozen=True, slots=True)
class WatchSnapshot:
    """One isolated exact-JSON snapshot for a watchable live object."""

    object_class: str
    identifier: str
    address: str
    state: dict[str, object]

    def __post_init__(self) -> None:
        if self.object_class not in _WATCH_OBJECT_CLASSES:
            raise ControlObjectResolverError("watch snapshot class is not watchable")
        if (
            not isinstance(self.identifier, str)
            or not self.identifier
            or self.identifier in {".", ".."}
            or "\x00" in self.identifier
            or len(self.identifier) > 256
        ):
            raise ControlObjectResolverError("watch snapshot id must be bounded text")
        if not isinstance(self.address, str) or len(self.address) > 4096:
            raise ControlObjectResolverError("watch snapshot address must be bounded")
        try:
            parsed = parse_address(self.address)
            if (
                canonicalize_address(self.address) != self.address
                or parsed.object_class != self.object_class
                or not parsed.chain
                or parsed.chain[-1][1] != self.identifier
            ):
                raise ControlObjectResolverError(
                    "watch snapshot address does not identify its object"
                )
        except (TypeError, ValueError) as error:
            if isinstance(error, ControlObjectResolverError):
                raise
            raise ControlObjectResolverError(
                "watch snapshot address must be canonical"
            ) from error
        if not isinstance(self.state, dict):
            raise TypeError("watch snapshot payload must be an object")
        try:
            isolated = json.loads(
                json.dumps(
                    self.state,
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError, UnicodeError) as error:
            raise ControlObjectResolverError(
                "watch snapshot payload must be exact JSON"
            ) from error
        object.__setattr__(self, "state", isolated)

    def to_json(self) -> dict[str, object]:
        return {
            "class": self.object_class,
            "id": self.identifier,
            "address": self.address,
            "state": deepcopy(self.state),
        }


@dataclass(frozen=True, slots=True)
class PropertySetResult:
    """The normalized value applied by one validated widget mutation."""

    applied_value: JsonValue
    validation_diagnostics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        try:
            isolated = json.loads(
                json.dumps(
                    self.applied_value,
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError, UnicodeError) as error:
            raise ControlObjectResolverError(
                "property-set applied value must be exact JSON"
            ) from error
        if (
            not isinstance(self.validation_diagnostics, tuple)
            or len(self.validation_diagnostics) > 64
            or any(
                not isinstance(item, str)
                or not item
                or "\x00" in item
                or len(item) > 1024
                for item in self.validation_diagnostics
            )
        ):
            raise ControlObjectResolverError(
                "property-set validation diagnostics must be bounded text"
            )
        object.__setattr__(self, "applied_value", isolated)

    def to_json(self) -> dict[str, object]:
        return {
            "appliedValue": deepcopy(self.applied_value),
            "validationDiagnostics": list(self.validation_diagnostics),
        }


@dataclass(frozen=True, slots=True)
class FocusSetResult:
    """The focused widget address and the focus held before the request."""

    focused_address: str
    prior_focus: str | None

    def __post_init__(self) -> None:
        for value in (self.focused_address, self.prior_focus):
            if value is None:
                continue
            try:
                parsed = parse_address(value)
                if (
                    canonicalize_address(value) != value
                    or parsed.object_class != "widget"
                ):
                    raise ControlObjectResolverError(
                        "focus-set result address must identify a canonical widget"
                    )
            except (TypeError, ValueError) as error:
                if isinstance(error, ControlObjectResolverError):
                    raise
                raise ControlObjectResolverError(
                    "focus-set result address must identify a canonical widget"
                ) from error

    def to_json(self) -> dict[str, object]:
        return {
            "focusedAddress": self.focused_address,
            "priorFocus": self.prior_focus,
        }


@dataclass(frozen=True, slots=True)
class ProviderResult:
    """Immediate outcome of one provider refresh request."""

    run_id: str
    status: str
    diagnostics: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.run_id, str)
            or not self.run_id
            or "\x00" in self.run_id
            or len(self.run_id) > 256
        ):
            raise ControlObjectResolverError("provider run id must be bounded text")
        if self.status not in {"accepted", "skipped", "failed"}:
            raise ControlObjectResolverError("provider result status is invalid")
        if (
            not isinstance(self.diagnostics, tuple)
            or len(self.diagnostics) > 64
            or any(
                not isinstance(item, str)
                or not item
                or "\x00" in item
                or len(item) > 1024
                for item in self.diagnostics
            )
        ):
            raise ControlObjectResolverError(
                "provider result diagnostics must be bounded text"
            )

    def to_json(self) -> dict[str, object]:
        return {
            "runId": self.run_id,
            "status": self.status,
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True, slots=True)
class BindingResult:
    """Revisioned result of forcing one binding re-evaluation."""

    revision: int
    outcome: str

    def __post_init__(self) -> None:
        if type(self.revision) is not int or not 1 <= self.revision < 2**64:
            raise ControlObjectResolverError("binding result revision is invalid")
        if self.outcome not in {
            "queued",
            "applied",
            "no-source-value",
            "backpressured",
            "disabled",
            "failed",
        }:
            raise ControlObjectResolverError("binding result outcome is invalid")

    def to_json(self) -> dict[str, object]:
        return {"revision": self.revision, "outcome": self.outcome}


@dataclass(frozen=True, slots=True)
class ScrollResult:
    """Applied logical scroll offset and stable anchor."""

    row: int
    column: int
    anchor: JsonValue

    def __post_init__(self) -> None:
        if type(self.row) is not int or not 0 <= self.row < 2**63:
            raise ControlObjectResolverError("scroll result row is outside int64")
        if type(self.column) is not int or not 0 <= self.column <= 1_000_000:
            raise ControlObjectResolverError("scroll result column is invalid")

    def to_json(self) -> dict[str, object]:
        return {
            "offset": {"row": self.row, "column": self.column},
            "anchor": deepcopy(self.anchor),
        }


@dataclass(frozen=True, slots=True)
class SelectionResult:
    """Applied normalized selection ranges and successful member count."""

    ranges: tuple[JsonValue, ...]
    member_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.ranges, tuple) or len(self.ranges) > 4096:
            raise ControlObjectResolverError("selection result ranges are invalid")
        if type(self.member_count) is not int or not 0 <= self.member_count < 2**32:
            raise ControlObjectResolverError("selection result member count is invalid")
        try:
            isolated = json.loads(
                json.dumps(
                    list(self.ranges),
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError, UnicodeError) as error:
            raise ControlObjectResolverError(
                "selection result ranges must be exact JSON"
            ) from error
        object.__setattr__(self, "ranges", tuple(isolated))

    def to_json(self) -> dict[str, object]:
        return {
            "ranges": deepcopy(list(self.ranges)),
            "memberCount": self.member_count,
        }


_INJECTED_INPUT_TYPES: Final = frozenset(
    {
        "input.key.pressed",
        "input.text",
        "input.paste",
        "input.mouse.pressed",
        "input.mouse.moved",
        "input.mouse.released",
        "input.mouse.wheel",
    }
)
_INPUT_MODIFIERS: Final = frozenset({"alt", "ctrl", "meta", "shift"})
_MOUSE_BUTTONS: Final = frozenset({"none", "left", "middle", "right"})


def validate_input_events(events: object) -> tuple[dict[str, JsonValue], ...]:
    """Validate and isolate the closed file-10 InputProjection array."""

    if not isinstance(events, list) or not 1 <= len(events) <= 256:
        raise ControlObjectResolverError(
            "input events must be an array containing 1 to 256 projections"
        )
    try:
        isolated = json.loads(
            json.dumps(
                events,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError, UnicodeError) as error:
        raise ControlObjectResolverError(
            "input events must contain exact JSON"
        ) from error
    validated: list[dict[str, JsonValue]] = []
    for projection_value in isolated:
        if not isinstance(projection_value, dict) or set(projection_value) != {
            "type",
            "payload",
            "modifiers",
        }:
            raise ControlObjectResolverError(
                "input projection must contain exactly type, payload, and modifiers"
            )
        projection = cast(dict[str, JsonValue], projection_value)
        event_type = projection["type"]
        payload = projection["payload"]
        modifiers_value = projection["modifiers"]
        if event_type not in _INJECTED_INPUT_TYPES:
            raise ControlObjectResolverError("input projection type is not injectable")
        if not isinstance(modifiers_value, list) or any(
            not isinstance(item, str) for item in modifiers_value
        ):
            raise ControlObjectResolverError(
                "input projection modifiers must be sorted, unique, and known"
            )
        modifiers = cast(list[str], modifiers_value)
        if modifiers != sorted(set(modifiers)) or any(
            item not in _INPUT_MODIFIERS for item in modifiers
        ):
            raise ControlObjectResolverError(
                "input projection modifiers must be sorted, unique, and known"
            )
        if not isinstance(payload, dict):
            raise ControlObjectResolverError(
                "input projection payload must be an object"
            )
        if event_type == "input.key.pressed":
            if set(payload) != {"key", "text", "repeat"}:
                raise ControlObjectResolverError("key payload shape is invalid")
            key = payload["key"]
            if (
                not isinstance(key, str)
                or not key
                or payload["text"] is not None
                or type(payload["repeat"]) is not bool
            ):
                raise ControlObjectResolverError("key payload values are invalid")
            try:
                chord = parse_key_chord(key)
            except (TypeError, ValueError) as error:
                raise ControlObjectResolverError("key chord is invalid") from error
            if chord.canonical != key or list(chord.modifiers) != modifiers:
                raise ControlObjectResolverError(
                    "key chord and modifiers must use the same canonical spelling"
                )
        elif event_type == "input.text":
            text = payload.get("text")
            if (
                set(payload) != {"text"}
                or not isinstance(text, str)
                or not text
                or len(text) > 4096
                or grapheme_count(text) != 1
            ):
                raise ControlObjectResolverError(
                    "text payload must contain exactly one bounded grapheme"
                )
        elif event_type == "input.paste":
            text = payload.get("text")
            size = payload.get("size")
            truncated = payload.get("truncated")
            if (
                set(payload) != {"text", "size", "truncated"}
                or not isinstance(text, str)
                or type(size) is not int
                or not 0 <= size < 2**32
                or type(truncated) is not bool
            ):
                raise ControlObjectResolverError("paste payload values are invalid")
            encoded_size = len(text.encode("utf-8"))
            if size < encoded_size or (not truncated and size != encoded_size):
                raise ControlObjectResolverError("paste size metadata is inconsistent")
        else:
            if set(payload) != {
                "x",
                "y",
                "button",
                "delta_x",
                "delta_y",
                "capture",
            }:
                raise ControlObjectResolverError("mouse payload shape is invalid")
            x = payload["x"]
            y = payload["y"]
            button = payload["button"]
            delta_x = payload["delta_x"]
            delta_y = payload["delta_y"]
            if (
                type(x) is not int
                or type(y) is not int
                or not 0 <= x <= 1_000_000
                or not 0 <= y <= 1_000_000
                or button not in _MOUSE_BUTTONS
                or type(delta_x) is not int
                or type(delta_y) is not int
                or not -(2**31) <= delta_x < 2**31
                or not -(2**31) <= delta_y < 2**31
                or payload["capture"] is not False
            ):
                raise ControlObjectResolverError("mouse payload values are invalid")
            if event_type == "input.mouse.wheel":
                if button != "none" or (delta_x == 0 and delta_y == 0):
                    raise ControlObjectResolverError("mouse wheel payload is invalid")
            elif delta_x != 0 or delta_y != 0:
                raise ControlObjectResolverError("non-wheel mouse deltas must be zero")
        validated.append(projection)
    return tuple(validated)


@dataclass(frozen=True, slots=True)
class InputResult:
    events_delivered: int
    target: str

    def __post_init__(self) -> None:
        if (
            type(self.events_delivered) is not int
            or not 0 <= self.events_delivered < 2**32
        ):
            raise ControlObjectResolverError("input result count is invalid")
        try:
            parsed = parse_address(self.target)
            if canonicalize_address(
                self.target
            ) != self.target or parsed.object_class not in {"view", "widget"}:
                raise ControlObjectResolverError("input result target is invalid")
        except (TypeError, ValueError) as error:
            if isinstance(error, ControlObjectResolverError):
                raise
            raise ControlObjectResolverError(
                "input result target is invalid"
            ) from error

    def to_json(self) -> dict[str, object]:
        return {"eventsDelivered": self.events_delivered, "target": self.target}


@dataclass(frozen=True, slots=True)
class LifecycleResult:
    """One completed transition through an existing lifecycle owner."""

    action: str
    from_state: str
    to_state: str

    def __post_init__(self) -> None:
        actions = {"pause", "resume", "quarantine", "stop"}
        states = {
            "CREATED",
            "VALIDATING",
            "STARTING",
            "RUNNING",
            "SUSPENDED",
            "STOPPING",
            "FAILED",
            "TERMINATED",
            "ACTIVE",
            "AVAILABLE",
            "UNAVAILABLE",
            "INACTIVE",
            "WIP",
            "CONNECTING",
            "NEGOTIATING",
            "PAUSED",
            "QUARANTINED",
            "DISCONNECTED",
        }
        if (
            self.action not in actions
            or self.from_state not in states
            or self.to_state not in states
            or self.from_state == self.to_state
        ):
            raise ControlObjectResolverError("lifecycle result is invalid")

    def to_json(self) -> dict[str, object]:
        return {
            "action": self.action,
            "from": self.from_state,
            "to": self.to_state,
        }


@dataclass(frozen=True, slots=True)
class CommandInvocationAdmission:
    """Policy grant and schema-redacted arguments resolved before queueing."""

    capability: str
    resource: str
    redacted_arguments: dict[str, JsonValue]

    def __post_init__(self) -> None:
        if self.capability not in {"command.invoke", "provider.exec"}:
            raise ControlObjectResolverError("command admission capability is invalid")
        if (
            not isinstance(self.resource, str)
            or not self.resource
            or "\x00" in self.resource
            or len(self.resource) > 4096
        ):
            raise ControlObjectResolverError(
                "command admission resource must be bounded text"
            )
        if not isinstance(self.redacted_arguments, dict):
            raise TypeError("command admission arguments must be an object")
        try:
            isolated = json.loads(
                json.dumps(
                    self.redacted_arguments,
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError, UnicodeError) as error:
            raise ControlObjectResolverError(
                "command admission arguments must be exact JSON"
            ) from error
        object.__setattr__(self, "redacted_arguments", isolated)


@dataclass(frozen=True, slots=True)
class CommandInvocationResult:
    """Terminal public result for one semantic command invocation."""

    status: str
    correlation_id: str
    value: JsonValue = None
    diagnostic: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"completed", "failed", "cancelled", "disabled"}:
            raise ControlObjectResolverError("command result status is invalid")
        if (
            not isinstance(self.correlation_id, str)
            or not self.correlation_id
            or "\x00" in self.correlation_id
            or len(self.correlation_id) > 256
        ):
            raise ControlObjectResolverError(
                "command result correlation id must be bounded text"
            )
        try:
            encoded = json.dumps(
                self.value,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            isolated = json.loads(encoded)
        except (TypeError, ValueError, UnicodeError) as error:
            raise ControlObjectResolverError(
                "command result value must be exact JSON"
            ) from error
        if len(encoded.encode("utf-8")) > 262_144:
            raise ControlObjectResolverError("command result value exceeds its bound")
        if self.status == "completed":
            if self.diagnostic is not None:
                raise ControlObjectResolverError(
                    "completed command result cannot carry a diagnostic"
                )
        elif (
            isolated is not None
            or not isinstance(self.diagnostic, str)
            or not self.diagnostic
            or "\x00" in self.diagnostic
            or len(self.diagnostic) > 1024
        ):
            raise ControlObjectResolverError(
                "non-completed command result requires only a bounded diagnostic"
            )
        object.__setattr__(self, "value", isolated)

    def to_json(self) -> dict[str, object]:
        return {
            "status": self.status,
            "correlationId": self.correlation_id,
            "value": deepcopy(self.value),
            "diagnostic": self.diagnostic,
        }


@dataclass(frozen=True, slots=True)
class CommandInvocationStart:
    """Immediate invocation state; terminal is absent only while pending."""

    correlation_id: str
    terminal: CommandInvocationResult | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.correlation_id, str)
            or not self.correlation_id
            or "\x00" in self.correlation_id
            or len(self.correlation_id) > 256
        ):
            raise ControlObjectResolverError(
                "command invocation correlation id must be bounded text"
            )
        if self.terminal is not None and (
            not isinstance(self.terminal, CommandInvocationResult)
            or self.terminal.correlation_id != self.correlation_id
        ):
            raise ControlObjectResolverError(
                "command invocation terminal result does not match"
            )


@dataclass(frozen=True, slots=True)
class RuntimeSnapshotRecord:
    """Value-free metadata for one retained immutable snapshot object."""

    identifier: str
    created_ms: int
    section_count: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.identifier, str)
            or not self.identifier
            or "\x00" in self.identifier
            or len(self.identifier) > 256
        ):
            raise ControlObjectResolverError("snapshot id must be bounded text")
        if type(self.created_ms) is not int or not 0 <= self.created_ms < 2**63:
            raise ControlObjectResolverError("snapshot timestamp is outside int64")
        if type(self.section_count) is not int or not 0 <= self.section_count <= 1024:
            raise ControlObjectResolverError("snapshot section count is invalid")


@runtime_checkable
class ControlObjectResolver(Protocol):
    """Resolve one writer-owned runtime snapshot; methods run on the UI queue."""

    def inspect(self, canonical_target: str) -> InspectionReport | None: ...

    def list(self, canonical_scope: str) -> tuple[str, ...] | None: ...

    def get(self, canonical_target: str) -> ObjectState | None: ...

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot | None: ...

    def property_set(
        self, canonical_target: str, property_name: str, value: JsonValue
    ) -> PropertySetResult | None: ...

    def focus_set(self, canonical_target: str) -> FocusSetResult | None: ...

    def provider_refresh(
        self, canonical_target: str, run_id: str
    ) -> ProviderResult | None: ...

    def binding_update(self, canonical_target: str) -> BindingResult | None: ...

    def scroll_to(
        self,
        canonical_target: str,
        row: int | None,
        column: int,
        anchor: JsonValue | None,
    ) -> ScrollResult | None: ...

    def selection_apply(
        self, canonical_target: str, ranges: tuple[JsonValue, ...]
    ) -> SelectionResult | None: ...

    def input_inject(
        self,
        canonical_target: str,
        events: tuple[dict[str, JsonValue], ...],
        trace_id: str,
    ) -> InputResult | None: ...

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, JsonValue]
    ) -> CommandInvocationAdmission | None: ...

    def command_invoke(
        self,
        canonical_target: str,
        arguments: dict[str, JsonValue],
        trace_id: str,
        admission: CommandInvocationAdmission,
        completion: Callable[[CommandInvocationResult], None],
    ) -> CommandInvocationStart | None: ...

    def command_cancel(self, correlation_id: str, reason: str) -> bool: ...

    def model_export(
        self,
        canonical_target: str,
        request: ExportRequest,
        correlation_id: str,
        completion: Callable[[ExportOperationResult], None],
    ) -> ExportStart | None: ...

    def model_export_cancel(self, correlation_id: str, reason: str) -> bool: ...

    def snapshot_capture(
        self,
        canonical_target: str,
        correlation_id: str,
        completion: Callable[[SnapshotOperationResult], None],
    ) -> SnapshotStart | None: ...

    def snapshot_restore(
        self,
        canonical_target: str,
        snapshot_address: str,
        correlation_id: str,
        completion: Callable[[SnapshotOperationResult], None],
    ) -> SnapshotStart | None: ...

    def snapshot_cancel(self, correlation_id: str, reason: str) -> bool: ...

    def lifecycle_control(
        self,
        canonical_target: str,
        action: str,
        reason: str,
        trace_id: str,
    ) -> LifecycleResult | None: ...


class RuntimeControlObjectResolver:
    """Resolve the runtime's application-owned registries on the UI writer."""

    def __init__(
        self,
        application: Application,
        tree: WidgetTree,
        selected_view_id: str,
        *,
        providers: ProviderManager | None = None,
        models: ModelRegistry | None = None,
        bindings: BindingEngine | None = None,
        commands: CommandRegistry | None = None,
        tags: TagIndex | None = None,
        selections: SelectionManager | None = None,
        approvals: ApprovalRegistry | None = None,
        sessions: SessionRegistry | None = None,
        diagnostics: list[str] | None = None,
        snapshots: list[RuntimeSnapshotRecord] | None = None,
        exports: ExportService | None = None,
        snapshot_control: SnapshotControlService | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("runtime control resolver requires an Application")
        if not isinstance(tree, WidgetTree):
            raise TypeError("runtime control resolver requires a WidgetTree")
        if "\x00" in application.app_id or len(application.app_id) > 256:
            raise ControlObjectResolverError("application id must be bounded text")
        if not isinstance(selected_view_id, str) or not selected_view_id:
            raise ValueError("selected view id must be non-empty text")
        if "\x00" in selected_view_id or len(selected_view_id) > 256:
            raise ControlObjectResolverError("selected view id must be bounded text")
        if not application.views.contains(selected_view_id):
            raise ControlObjectResolverError("selected view is not registered")
        for value, expected, label in (
            (providers, ProviderManager, "provider manager"),
            (models, ModelRegistry, "model registry"),
            (bindings, BindingEngine, "binding engine"),
            (commands, CommandRegistry, "command registry"),
            (tags, TagIndex, "tag index"),
            (selections, SelectionManager, "selection manager"),
            (approvals, ApprovalRegistry, "approval registry"),
            (sessions, SessionRegistry, "session registry"),
        ):
            if value is not None and not isinstance(value, expected):
                raise TypeError(f"runtime control resolver {label} has the wrong type")
        if diagnostics is not None and not isinstance(diagnostics, list):
            raise TypeError("runtime control resolver diagnostics must be a list")
        if snapshots is not None and (
            not isinstance(snapshots, list)
            or any(not isinstance(item, RuntimeSnapshotRecord) for item in snapshots)
        ):
            raise TypeError(
                "runtime control resolver snapshots must be a snapshot-record list"
            )
        if exports is not None and not isinstance(exports, ExportService):
            raise TypeError("runtime control resolver exports must be an ExportService")
        if snapshot_control is not None and not isinstance(
            snapshot_control, SnapshotControlService
        ):
            raise TypeError(
                "runtime control resolver snapshot control has the wrong type"
            )
        app_address = f"avui://app/{encode_segment(application.app_id)}"
        view_address = f"{app_address}/view/{encode_segment(selected_view_id)}"
        if tree.address_prefix != f"{view_address}/widget/":
            raise ControlObjectResolverError(
                "widget tree address scope does not match the selected view"
            )
        self._application = application
        self._tree = tree
        self._selected_view_id = selected_view_id
        self._app_address = app_address
        self._view_address = view_address
        self._semantic_tree = SemanticTree(tree)
        self._providers = providers
        self._models = models
        self._bindings = bindings
        self._commands = commands
        self._tags = tags
        self._selections = selections
        self._approvals = approvals
        self._sessions = sessions
        self._diagnostics = diagnostics
        self._snapshots = snapshots
        self._exports = exports
        self._snapshot_control = snapshot_control

    def select_view(self, selected_view_id: str) -> None:
        if not isinstance(selected_view_id, str) or not selected_view_id:
            raise ValueError("selected view id must be non-empty text")
        if "\x00" in selected_view_id or len(selected_view_id) > 256:
            raise ControlObjectResolverError("selected view id must be bounded text")
        if not self._application.views.contains(selected_view_id):
            raise ControlObjectResolverError("selected view is not registered")
        view_address = (
            f"{self._app_address}/view/{encode_segment(selected_view_id)}"
        )
        if self._tree.address_prefix != f"{view_address}/widget/":
            raise ControlObjectResolverError(
                "widget tree address scope does not match the selected view"
            )
        self._selected_view_id = selected_view_id
        self._view_address = view_address
        self._semantic_tree = SemanticTree(self._tree)

    @staticmethod
    def _generic_export_dataset(value: JsonValue) -> ExportDataset:
        if isinstance(value, dict):
            return ExportDataset((value,), tuple(sorted(value)))
        return ExportDataset(({"value": value},), ("value",))

    @classmethod
    def _model_export_all(cls, model: object) -> ExportDataset:
        from avui.data import KeyedListModel, StreamModel, TableModel, TreeModel

        if isinstance(model, KeyedListModel):
            return ExportDataset(
                tuple(model.at(index) for index in range(model.size)),
            )
        if isinstance(model, TableModel):
            return ExportDataset(
                tuple(item.record for item in model.rows),
                tuple(column.name for column in model.columns),
            )
        if isinstance(model, StreamModel):
            projection = model.to_json()
            assert isinstance(projection, dict)
            stream_rows = projection["records"]
            assert isinstance(stream_rows, list)
            return ExportDataset(
                tuple(
                    item["record"]
                    for item in stream_rows
                    if isinstance(item, dict) and "record" in item
                )
            )
        if isinstance(model, TreeModel):
            projection = model.to_json()
            assert isinstance(projection, dict)
            nodes = projection["nodes"]
            assert isinstance(nodes, list)
            tree_records: list[JsonValue] = []
            for item in nodes:
                if not isinstance(item, dict):
                    continue
                value = item.get("value")
                record: dict[str, JsonValue] = (
                    deepcopy(value) if isinstance(value, dict) else {"value": value}
                )
                record["_parent"] = deepcopy(item.get("parent"))
                record["_children"] = deepcopy(item.get("children"))
                tree_records.append(record)
            return ExportDataset(tuple(tree_records))
        if not hasattr(model, "to_json"):
            raise ControlObjectResolverError("model is not exportable")
        return cls._generic_export_dataset(cast(JsonValue, model.to_json()))

    def _model_export_visible(self, model: object, presentation: str) -> ExportDataset:
        from avui.widgets import ListView, Table, TreeView

        try:
            address = parse_address(presentation)
        except ValueError as error:
            raise ControlObjectResolverError(
                "export presentation is not a canonical widget address"
            ) from error
        if (
            canonicalize_address(presentation) != presentation
            or address.app != self._application.app_id
            or address.object_class != "widget"
            or not address.chain
        ):
            raise ControlObjectResolverError(
                "export presentation is not a canonical widget address"
            )
        widget = self._tree.find(address.chain[-1][1])
        if widget is None or widget.address != presentation:
            raise ControlObjectResolverError("export presentation is not live")
        if isinstance(widget, Table):
            lazy_model = widget.lazy_model
            if lazy_model is model or (
                lazy_model is None and widget.model is model
            ):
                return ExportDataset(
                    tuple(
                        deepcopy(
                            lazy_model.record_at(index)
                            if lazy_model is not None
                            else widget.model._record_ref(index)
                        )
                        for index in widget.index_vector
                    ),
                    tuple(
                        column.key
                        for column in widget.columns
                        if not column.hidden
                    ),
                )
        if isinstance(widget, ListView) and widget.model is model:
            return ExportDataset(
                tuple(widget.model.at(index) for index in widget.index_vector)
            )
        if isinstance(widget, TreeView) and widget.model is model:
            records: list[JsonValue] = []
            for key in widget.visible_keys:
                value = widget.model.get(key)
                record: dict[str, JsonValue] = (
                    deepcopy(value) if isinstance(value, dict) else {"value": value}
                )
                record["_parent"] = cast(
                    JsonValue, deepcopy(widget.model.parent_of(key))
                )
                records.append(record)
            return ExportDataset(tuple(records))
        raise ControlObjectResolverError(
            "export presentation does not present the target model"
        )

    @staticmethod
    def _semantic_export_dataset(snapshot: dict[str, JsonValue]) -> ExportDataset:
        roots = snapshot.get("roots")
        pending = list(roots) if isinstance(roots, list) else []
        records: list[JsonValue] = []
        while pending:
            node = pending.pop(0)
            if not isinstance(node, dict):
                continue
            record = {
                key: deepcopy(value) for key, value in node.items() if key != "children"
            }
            records.append(record)
            children = node.get("children")
            if isinstance(children, list):
                pending[0:0] = children
        return ExportDataset(tuple(records))

    def model_export(
        self,
        canonical_target: str,
        request: ExportRequest,
        correlation_id: str,
        completion: Callable[[ExportOperationResult], None],
    ) -> ExportStart | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class not in {
            "model",
            "semantree",
            "selection",
        }:
            return None
        if report.object_class == "model":
            if self._models is None:
                return None
            model = self._models.lookup(report.identifier)
            if model is None or model.address != canonical_target:
                return None
            dataset = (
                self._model_export_all(model)
                if request.scope is ExportScope.ALL
                else self._model_export_visible(model, request.presentation or "")
            )
        elif report.object_class == "semantree":
            if canonical_target != self._semantic_tree.address:
                return None
            dataset = self._semantic_export_dataset(self._semantic_tree.snapshot())
        else:
            if self._selections is None:
                return None
            selection = self._selections.find_by_id(report.identifier)
            if selection is None or selection.address != canonical_target:
                return None
            projection = selection.to_json()
            members = projection.get("members")
            dataset = ExportDataset(
                tuple(cast(list[JsonValue], members))
                if isinstance(members, list)
                else ()
            )
        if self._exports is None:
            self._exports = ExportService()
        return self._exports.start(request, dataset, correlation_id, completion)

    def model_export_cancel(self, correlation_id: str, reason: str) -> bool:
        return self._exports is not None and self._exports.cancel(
            correlation_id, reason
        )

    def snapshot_capture(
        self,
        canonical_target: str,
        correlation_id: str,
        completion: Callable[[SnapshotOperationResult], None],
    ) -> SnapshotStart | None:
        report = self.inspect(canonical_target)
        if (
            report is None
            or report.object_class not in {"app", "view"}
            or self._snapshot_control is None
        ):
            return None
        return self._snapshot_control.capture(
            canonical_target, correlation_id, completion
        )

    def snapshot_restore(
        self,
        canonical_target: str,
        snapshot_address: str,
        correlation_id: str,
        completion: Callable[[SnapshotOperationResult], None],
    ) -> SnapshotStart | None:
        report = self.inspect(canonical_target)
        if (
            report is None
            or report.object_class not in {"app", "view"}
            or self._snapshot_control is None
        ):
            return None
        return self._snapshot_control.restore(
            canonical_target, snapshot_address, correlation_id, completion
        )

    def snapshot_cancel(self, correlation_id: str, reason: str) -> bool:
        return self._snapshot_control is not None and self._snapshot_control.cancel(
            correlation_id, reason
        )

    def lifecycle_control(
        self,
        canonical_target: str,
        action: str,
        reason: str,
        trace_id: str,
    ) -> LifecycleResult | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class not in {"app", "view", "session"}:
            return None
        for value, label, maximum in (
            (action, "action", 32),
            (reason, "reason", 1024),
            (trace_id, "trace id", 256),
        ):
            if (
                not isinstance(value, str)
                or not value
                or "\x00" in value
                or len(value) > maximum
            ):
                raise ControlObjectResolverError(
                    f"lifecycle {label} must be bounded non-empty text"
                )

        if report.object_class == "app":
            if action != "stop":
                raise ControlObjectResolverError(
                    "application lifecycle supports only stop"
                )
            if self._application.state in {AppState.STOPPING, AppState.TERMINATED}:
                raise ControlObjectResolverError(
                    "application lifecycle stop requires a non-terminal state"
                )
            from_state = self._application.state.value
            self._application.run_shutdown(reason)
            to_state = self._application.state.value
        elif report.object_class == "view":
            if action != "stop":
                raise ControlObjectResolverError("view lifecycle supports only stop")
            from_state = self._application.views.state(report.identifier).value
            if report.identifier == self._selected_view_id:
                self._application.run_shutdown(reason)
                to_state = ViewState.TERMINATED.value
            else:
                self._application.views.terminate(report.identifier, reason)
                to_state = self._application.views.state(report.identifier).value
        else:
            if self._sessions is None:
                return None
            current = self._sessions.find(report.identifier)
            if current is None or current.address != canonical_target:
                return None
            from_state = current.state.value
            if action == "pause":
                transitioned = self._sessions.pause(
                    report.identifier, trace_id, reason
                )
            elif action == "resume":
                transitioned = self._sessions.resume(
                    report.identifier, trace_id, reason
                )
            elif action == "quarantine":
                transitioned = self._sessions.quarantine(
                    report.identifier, trace_id, reason
                )
            elif action == "stop":
                transitioned = self._sessions.disconnect(
                    report.identifier, trace_id, reason
                )
            else:
                raise ControlObjectResolverError(
                    "session lifecycle action is unknown"
                )
            to_state = transitioned.state.value
        return LifecycleResult(action, from_state, to_state)

    def property_set(
        self, canonical_target: str, property_name: str, value: JsonValue
    ) -> PropertySetResult | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class != "widget":
            return None
        widget = self._tree.find(report.identifier)
        if widget is None or widget.address != canonical_target:
            return None
        property = widget.properties.find(property_name)
        if property is None:
            raise ControlObjectResolverError(
                f"widget does not declare property {property_name!r}"
            )
        status = property.assign_json(value)
        if status is PropertyAssignStatus.REJECTED:
            raise ControlObjectResolverError(
                f"property {property_name!r} rejected the assignment"
            )
        return PropertySetResult(property.value_json())

    def focus_set(self, canonical_target: str) -> FocusSetResult | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class not in {"view", "widget"}:
            return None
        manager = self._tree.focus_manager
        if manager is None or manager.active_scope is None:
            raise ControlObjectResolverError("focus manager has no active scope")
        prior = manager.focused
        if report.object_class == "widget":
            widget = self._tree.find(report.identifier)
            if widget is None or widget.address != canonical_target:
                return None
            target: FocusNode = widget
        else:
            if report.identifier != self._selected_view_id:
                raise ControlObjectResolverError("focus target view is not selected")
            order = manager.traversal_order
            if not order:
                raise ControlObjectResolverError(
                    "focus target view has no eligible widget"
                )
            target = order[0]
        if manager.focused is not target and not manager.request_focus(
            target, "control-focus-set"
        ):
            raise ControlObjectResolverError("focus request was rejected")
        focused = manager.focused
        if focused is not target:
            raise ControlObjectResolverError("focus request did not select its target")
        return FocusSetResult(
            focused.address,
            None if prior is None else prior.address,
        )

    def provider_refresh(
        self, canonical_target: str, run_id: str
    ) -> ProviderResult | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class != "provider":
            return None
        if self._providers is None or self._providers.lookup(report.identifier) is None:
            return None
        result = self._providers.request_refresh(report.identifier)
        return ProviderResult(run_id, result.status.value, (result.message,))

    def binding_update(self, canonical_target: str) -> BindingResult | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class != "binding":
            return None
        if self._bindings is None:
            return None
        binding = self._bindings.lookup(report.identifier)
        if binding is None or binding.address != canonical_target:
            return None
        result = binding.reevaluate()
        if not isinstance(result.outcome, BindingReevaluationOutcome):
            raise ControlObjectResolverError(
                "binding returned an invalid re-evaluation outcome"
            )
        return BindingResult(result.revision, result.outcome.value)

    def scroll_to(
        self,
        canonical_target: str,
        row: int | None,
        column: int,
        anchor: JsonValue | None,
    ) -> ScrollResult | None:
        from avui.widgets import ListView, ScrollView, Table, TextView, TreeView

        if (row is None) == (anchor is None) or not 0 <= column <= 1_000_000:
            raise ControlObjectResolverError(
                "scroll request requires exactly one bounded offset or anchor"
            )
        report = self.inspect(canonical_target)
        if report is None or report.object_class not in {"view", "widget"}:
            return None
        scrollable_types = (ScrollView, ListView, Table, TreeView, TextView)

        def first_scrollable(widget: Widget) -> Widget | None:
            if isinstance(widget, scrollable_types):
                return widget
            for child in widget.children:
                selected = first_scrollable(child)
                if selected is not None:
                    return selected
            return None

        target: Widget | None
        if report.object_class == "widget":
            target = self._tree.find(report.identifier)
            if target is None or target.address != canonical_target:
                return None
        else:
            if report.identifier != self._selected_view_id:
                raise ControlObjectResolverError("scroll target view is not selected")
            target = None
            for root in self._tree.base_roots:
                target = first_scrollable(root)
                if target is not None:
                    break
            if target is None:
                raise ControlObjectResolverError(
                    "scroll target view has no scrollable widget"
                )

        if isinstance(target, ScrollView):
            if anchor is not None:
                raise ControlObjectResolverError(
                    "scroll-view does not expose a stable record anchor"
                )
            assert row is not None
            target.scroll_to(min(column, 2**31 - 1), min(row, 2**31 - 1))
            return ScrollResult(target.offset_y, target.offset_x, None)
        if isinstance(target, ListView):
            if anchor is not None:
                if not target.scroll_to_anchor(cast(Any, anchor)):
                    raise ControlObjectResolverError(
                        "list-view scroll anchor is not visible"
                    )
            else:
                assert row is not None
                target.scroll_to(row)
            return ScrollResult(target.scroll_row, 0, target.scroll_anchor)
        if isinstance(target, Table):
            if anchor is not None:
                if not target.scroll_to_anchor(anchor, column):
                    raise ControlObjectResolverError(
                        "table scroll anchor is not visible"
                    )
            else:
                assert row is not None
                target.scroll_to(row, column)
            return ScrollResult(
                target.scroll_row,
                target.horizontal_scroll,
                target.scroll_anchor,
            )
        if isinstance(target, TreeView):
            if anchor is not None:
                if not target.scroll_to_anchor(cast(Any, anchor)):
                    raise ControlObjectResolverError(
                        "tree-view scroll anchor is not visible"
                    )
            else:
                assert row is not None
                target.scroll_to(row)
            return ScrollResult(target.scroll_row, 0, target.scroll_anchor)
        if isinstance(target, TextView):
            if anchor is not None:
                if not target.scroll_to_anchor(anchor, column):
                    raise ControlObjectResolverError(
                        "text-view scroll anchor is invalid or unavailable"
                    )
            else:
                assert row is not None
                target.scroll_to_line(row, column)
            return ScrollResult(
                target.scroll_line,
                target.horizontal_scroll,
                cast(JsonValue, target.scroll_anchor),
            )
        raise ControlObjectResolverError("target widget is not scrollable")

    def selection_apply(
        self, canonical_target: str, ranges: tuple[JsonValue, ...]
    ) -> SelectionResult | None:
        from avui.text import GraphemeIndex, grapheme_count
        from avui.widgets import (
            ListSelectionMode,
            ListView,
            Table,
            TableCellKey,
            TableSelectionMode,
            TextArea,
            TextInput,
            TextLocation,
            TextView,
            TreeView,
        )

        if not isinstance(ranges, tuple) or len(ranges) > 4096:
            raise ControlObjectResolverError(
                "selection request ranges must be a bounded tuple"
            )
        try:
            isolated = json.loads(
                json.dumps(
                    list(ranges),
                    allow_nan=False,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        except (TypeError, ValueError, UnicodeError) as error:
            raise ControlObjectResolverError(
                "selection request ranges must be exact JSON"
            ) from error
        selected_ranges = tuple(cast(JsonValue, item) for item in isolated)

        report = self.inspect(canonical_target)
        if report is None or report.object_class not in {
            "selection",
            "view",
            "widget",
        }:
            return None

        selectable_types = (ListView, Table, TreeView, TextInput, TextArea, TextView)

        def is_selectable(widget: Widget) -> bool:
            if isinstance(widget, ListView):
                return widget.selection_mode is not ListSelectionMode.NONE
            if isinstance(widget, Table):
                return widget.selection_mode is not TableSelectionMode.NONE
            if isinstance(widget, (TextArea, TextView)):
                return widget.selectable
            return isinstance(widget, (TreeView, TextInput))

        def first_selectable(widget: Widget) -> Widget | None:
            if isinstance(widget, selectable_types) and is_selectable(widget):
                return widget
            for child in widget.children:
                selected = first_selectable(child)
                if selected is not None:
                    return selected
            return None

        def exact_object(
            value: JsonValue, keys: set[str], label: str
        ) -> dict[str, JsonValue]:
            if not isinstance(value, dict) or set(value) != keys:
                raise ControlObjectResolverError(
                    f"{label} must contain exactly {', '.join(sorted(keys))}"
                )
            return value

        def unsigned(value: JsonValue, maximum: int, label: str) -> int:
            if type(value) is not int or not 0 <= value <= maximum:
                raise ControlObjectResolverError(
                    f"{label} must be a bounded unsigned integer"
                )
            return value

        def text_location(value: JsonValue, label: str) -> TextLocation:
            location = exact_object(value, {"lineId", "grapheme"}, label)
            return TextLocation(
                unsigned(location["lineId"], 2**64 - 1, f"{label}.lineId"),
                unsigned(location["grapheme"], 2**32 - 1, f"{label}.grapheme"),
            )

        def location_json(location: TextLocation) -> dict[str, int]:
            return {"lineId": location.line_id, "grapheme": location.grapheme}

        def current_multiline_range(
            widget: TextArea | TextView,
        ) -> tuple[JsonValue, ...]:
            if not widget.has_selection:
                return ()
            start, end = widget.selection
            return cast(
                tuple[JsonValue, ...],
                (
                    {
                        "start": location_json(start),
                        "end": location_json(end),
                    },
                ),
            )

        def apply_widget(widget: Widget) -> tuple[JsonValue, ...]:
            if isinstance(widget, ListView):
                keys = [
                    exact_object(value, {"key"}, "list selection range")["key"]
                    for value in selected_ranges
                ]
                widget.replace_selection(keys)
                return cast(
                    tuple[JsonValue, ...],
                    tuple({"key": key} for key in widget.selection.keys),
                )
            if isinstance(widget, TreeView):
                keys = [
                    exact_object(value, {"key"}, "tree selection range")["key"]
                    for value in selected_ranges
                ]
                widget.replace_selection(keys)
                return cast(
                    tuple[JsonValue, ...],
                    tuple({"key": key} for key in widget.selection.keys),
                )
            if isinstance(widget, Table):
                if widget.selection_mode in {
                    TableSelectionMode.ROW,
                    TableSelectionMode.MULTI_ROW,
                }:
                    rows = [
                        exact_object(value, {"row"}, "table row selection range")["row"]
                        for value in selected_ranges
                    ]
                    widget.replace_row_selection(rows)
                    return cast(
                        tuple[JsonValue, ...],
                        tuple({"row": row} for row in widget.row_selection),
                    )
                if widget.selection_mode is TableSelectionMode.CELL:
                    cells: list[TableCellKey] = []
                    for value in selected_ranges:
                        cell = exact_object(
                            value,
                            {"row", "column"},
                            "table cell selection range",
                        )
                        column = cell["column"]
                        if (
                            not isinstance(column, str)
                            or not column
                            or "\x00" in column
                            or len(column) > 256
                        ):
                            raise ControlObjectResolverError(
                                "table selection column must be bounded text"
                            )
                        cells.append(TableCellKey(cell["row"], column))
                    widget.replace_cell_selection(cells)
                    return cast(
                        tuple[JsonValue, ...],
                        tuple(
                            {"row": cell.row, "column": cell.column}
                            for cell in widget.cell_selection
                        ),
                    )
                raise ControlObjectResolverError("table selection is disabled")
            if isinstance(widget, TextInput):
                if not selected_ranges:
                    widget.clear_selection()
                    return ()
                if len(selected_ranges) != 1:
                    raise ControlObjectResolverError(
                        "text-input selection requires exactly one range"
                    )
                value = exact_object(
                    selected_ranges[0], {"start", "end"}, "text-input range"
                )
                start = unsigned(value["start"], 2**32 - 1, "selection start")
                end = unsigned(value["end"], 2**32 - 1, "selection end")
                if start > end or end > grapheme_count(widget.value):
                    raise ControlObjectResolverError(
                        "text-input selection range is invalid or unavailable"
                    )
                widget.set_cursor(GraphemeIndex(start))
                widget.set_cursor(GraphemeIndex(end), True)
                if not widget.has_selection:
                    return ()
                applied_start, applied_end = widget.selection
                return cast(
                    tuple[JsonValue, ...],
                    (
                        {
                            "start": applied_start.value,
                            "end": applied_end.value,
                        },
                    ),
                )
            if isinstance(widget, (TextArea, TextView)):
                if not selected_ranges:
                    widget.clear_selection()
                    return ()
                if len(selected_ranges) != 1:
                    raise ControlObjectResolverError(
                        "multiline text selection requires exactly one range"
                    )
                value = exact_object(
                    selected_ranges[0], {"start", "end"}, "text selection range"
                )
                text_start = text_location(value["start"], "selection start")
                text_end = text_location(value["end"], "selection end")
                start_line = widget.buffer.find_line(text_start.line_id)
                end_line = widget.buffer.find_line(text_end.line_id)
                if (
                    start_line is None
                    or end_line is None
                    or text_start.grapheme
                    > grapheme_count(widget.buffer.plain_line(start_line))
                    or text_end.grapheme
                    > grapheme_count(widget.buffer.plain_line(end_line))
                    or start_line > end_line
                    or (
                        start_line == end_line
                        and text_start.grapheme > text_end.grapheme
                    )
                ):
                    raise ControlObjectResolverError(
                        "text selection range is invalid or unavailable"
                    )
                if isinstance(widget, TextArea):
                    widget.set_cursor(text_start)
                    widget.set_cursor(text_end, True)
                else:
                    widget.set_selection(text_start, text_end)
                return current_multiline_range(widget)
            raise ControlObjectResolverError("target widget is not selectable")

        if report.object_class == "widget":
            widget = self._tree.find(report.identifier)
            if widget is None or widget.address != canonical_target:
                return None
            if not is_selectable(widget):
                raise ControlObjectResolverError("target widget is not selectable")
            return SelectionResult(apply_widget(widget), 1)

        if report.object_class == "view":
            if report.identifier != self._selected_view_id:
                raise ControlObjectResolverError(
                    "selection target view is not selected"
                )
            target = None
            for root in self._tree.base_roots:
                target = first_selectable(root)
                if target is not None:
                    break
            if target is None:
                raise ControlObjectResolverError(
                    "selection target view has no selectable widget"
                )
            return SelectionResult(apply_widget(target), 1)

        if self._selections is None:
            return None
        selection = self._selections.find_by_id(report.identifier)
        if selection is None or selection.address != canonical_target:
            return None
        applied: tuple[JsonValue, ...] = ()
        member_count = 0
        for member in selection.members:
            widget = self._tree.find(member.widget)
            if (
                widget is None
                or widget.address != member.address
                or not is_selectable(widget)
            ):
                continue
            try:
                member_ranges = apply_widget(widget)
            except Exception:
                continue
            if member_count == 0:
                applied = member_ranges
            member_count += 1
        if selected_ranges and member_count == 0:
            raise ControlObjectResolverError(
                "no live selection member accepts the requested ranges"
            )
        return SelectionResult(applied, member_count)

    def input_inject(
        self,
        canonical_target: str,
        events: tuple[dict[str, JsonValue], ...],
        trace_id: str,
    ) -> InputResult | None:
        projections = validate_input_events(list(events))
        report = self.inspect(canonical_target)
        if report is None or report.object_class not in {"view", "widget"}:
            return None
        router = self._tree.router
        if router is None:
            raise ControlObjectResolverError("input router is unavailable")

        exact_widget: Widget | None = None
        if report.object_class == "view":
            if (
                report.identifier != self._selected_view_id
                or canonical_target != self._view_address
            ):
                raise ControlObjectResolverError("input target view is not selected")
        else:
            exact_widget = self._tree.find(report.identifier)
            if exact_widget is None or exact_widget.address != canonical_target:
                return None
            if (
                not exact_widget.mounted
                or not effectively_visible(exact_widget)
                or exact_widget.enablement is not Enablement.ENABLED
            ):
                raise ControlObjectResolverError(
                    "widget-scoped input target is not eligible for routing"
                )
            predicted_capture = router.pointer_capture
            for projection in projections:
                event_type = cast(str, projection["type"])
                if event_type in {
                    "input.key.pressed",
                    "input.text",
                    "input.paste",
                }:
                    manager = self._tree.focus_manager
                    if manager is None or manager.focused is not exact_widget:
                        raise ControlObjectResolverError(
                            "widget-scoped keyboard input requires exact current focus"
                        )
                    continue
                payload = cast(dict[str, JsonValue], projection["payload"])
                physical = hit_test(
                    router.roots,
                    Point(cast(int, payload["x"]), cast(int, payload["y"])),
                )
                target = predicted_capture or physical.target
                if target is not exact_widget:
                    raise ControlObjectResolverError(
                        "widget-scoped mouse input does not resolve to the exact target"
                    )
                if event_type == "input.mouse.pressed":
                    predicted_capture = target
                elif event_type == "input.mouse.released":
                    predicted_capture = None

        emitter = EventEmitter(
            self._application.next_sequence,
            self._application.clock,
            "control:input",
        )
        for projection in projections:
            router.dispatch_input(
                emitter.emit(
                    cast(str, projection["type"]),
                    deepcopy(projection["payload"]),
                    modifiers=tuple(cast(list[str], projection["modifiers"])),
                    trace_id=trace_id,
                )
            )
        return InputResult(len(projections), canonical_target)

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, JsonValue]
    ) -> CommandInvocationAdmission | None:
        if self._commands is None:
            return None
        try:
            address = parse_address(canonical_target)
            if canonicalize_address(canonical_target) != canonical_target:
                return None
        except (TypeError, ValueError):
            return None
        if (
            address.app != self._application.app_id
            or address.object_class != "command"
            or not address.chain
        ):
            return None
        identifier = address.chain[-1][1]
        plan = self._commands.prepare_agent_invocation(identifier, arguments)
        if plan.exposure.kind is CommandExposureKind.LOCAL:
            raise ControlObjectResolverError(
                "command is not exposed to external agents"
            )
        if plan.exposure.kind is CommandExposureKind.SAFE:
            capability = "command.invoke"
            resource = identifier
        else:
            capability = "provider.exec"
            resource = self._address_for("provider", plan.exposure.provider_id)
        return CommandInvocationAdmission(
            capability,
            resource,
            cast(dict[str, JsonValue], plan.redacted_args),
        )

    @staticmethod
    def _terminal_command_result(result: CommandResult) -> CommandInvocationResult:
        diagnostic = result.error or {
            CommandStatus.FAILED: "command failed",
            CommandStatus.CANCELLED: "command cancelled",
            CommandStatus.DISABLED: "command is disabled",
        }.get(result.status, "")
        if result.status is CommandStatus.COMPLETED:
            return CommandInvocationResult(
                "completed",
                result.correlation_id,
                cast(JsonValue, result.value),
            )
        if result.status in {
            CommandStatus.FAILED,
            CommandStatus.CANCELLED,
            CommandStatus.DISABLED,
        }:
            return CommandInvocationResult(
                result.status.value,
                result.correlation_id,
                diagnostic=diagnostic,
            )
        raise ControlObjectResolverError("command result is not terminal")

    def command_invoke(
        self,
        canonical_target: str,
        arguments: dict[str, JsonValue],
        trace_id: str,
        admission: CommandInvocationAdmission,
        completion: Callable[[CommandInvocationResult], None],
    ) -> CommandInvocationStart | None:
        if not callable(completion):
            raise TypeError("command completion callback must be callable")
        current = self.command_invocation_admission(canonical_target, arguments)
        if current is None:
            return None
        if current != admission:
            raise ControlObjectResolverError(
                "command exposure or typed arguments changed after admission"
            )
        report = self.inspect(canonical_target)
        if report is None or report.object_class != "command":
            return None
        if admission.capability == "provider.exec":
            if self._providers is None:
                raise ControlObjectResolverError(
                    "provider-backed command has no provider registry"
                )
            try:
                provider_address = parse_address(admission.resource)
            except (TypeError, ValueError) as error:
                raise ControlObjectResolverError(
                    "provider-backed command has an invalid provider resource"
                ) from error
            if (
                provider_address.app != self._application.app_id
                or provider_address.object_class != "provider"
                or not provider_address.chain
                or self._providers.lookup(provider_address.chain[-1][1]) is None
            ):
                raise ControlObjectResolverError(
                    "provider-backed command references an unavailable provider"
                )

        manager = self._tree.focus_manager
        context = CommandContext(
            target=None if manager is None else manager.focused,
            view_id=self._selected_view_id,
            scope_id=(
                ""
                if manager is None or manager.active_scope is None
                else manager.active_scope.id
            ),
            trace_id=trace_id,
        )
        assert self._commands is not None
        result = self._commands.invoke(report.identifier, arguments, context)
        if result.status is not CommandStatus.PENDING:
            terminal = self._terminal_command_result(result)
            return CommandInvocationStart(result.correlation_id, terminal)

        def observed(terminal: CommandResult) -> None:
            try:
                converted = self._terminal_command_result(terminal)
            except Exception:
                converted = CommandInvocationResult(
                    "failed",
                    terminal.correlation_id,
                    diagnostic="invalid terminal command result",
                )
            completion(converted)

        if not self._commands.observe_pending(result.correlation_id, observed):
            self._commands.cancel(
                result.correlation_id, "command completion observer unavailable"
            )
            raise ControlObjectResolverError("pending command could not be observed")
        return CommandInvocationStart(result.correlation_id)

    def command_cancel(self, correlation_id: str, reason: str) -> bool:
        return self._commands is not None and self._commands.cancel(
            correlation_id, reason
        )

    def _view_address_for(self, identifier: str) -> str:
        return f"{self._app_address}/view/{encode_segment(identifier)}"

    def _address_for(self, object_class: str, identifier: str) -> str:
        return f"{self._app_address}/{object_class}/{encode_segment(identifier)}"

    def _overlay_address_for(self, identifier: str) -> str:
        return self._address_for("overlay", identifier)

    @staticmethod
    def _bounded_summary(value: str) -> str:
        return value[:1024]

    def _command_ids(self) -> tuple[str, ...]:
        if self._commands is None:
            return ()
        return tuple(
            sorted(
                {metadata.id for metadata in self._commands.metadata}
                | {metadata.id for metadata in self._commands.aliases}
            )
        )

    def _application_children(self, *, bounded: bool) -> tuple[str, ...]:
        addresses = [
            self._view_address_for(identifier)
            for identifier in self._application.views.identifiers
        ]
        addresses.append(self._semantic_tree.address)
        addresses.extend(
            self._overlay_address_for(root.identifier)
            for root in self._tree.overlay_roots
        )
        if self._providers is not None:
            addresses.extend(
                self._address_for("provider", identifier)
                for identifier in self._providers.provider_ids
            )
        if self._models is not None:
            addresses.extend(
                self._address_for("model", identifier)
                for identifier in self._models.model_ids
            )
        if self._bindings is not None:
            addresses.extend(
                self._address_for("binding", identifier)
                for identifier in self._bindings.binding_ids
            )
        addresses.extend(
            self._address_for("command", identifier)
            for identifier in self._command_ids()
        )
        if self._tags is not None:
            addresses.extend(
                self._address_for("tag", identifier)
                for identifier in self._tags.tag_names
            )
        if self._selections is not None:
            addresses.extend(
                self._address_for("selection", identifier)
                for identifier in self._selections.identifiers
            )
        if self._approvals is not None:
            addresses.extend(
                self._address_for("approval", identifier)
                for identifier in self._approvals.identifiers
            )
        if self._sessions is not None:
            addresses.extend(
                self._address_for("session", identifier)
                for identifier in self._sessions.identifiers
            )
        if self._diagnostics is not None:
            addresses.extend(
                self._address_for("diagnostic", f"d{index + 1}")
                for index in range(len(self._diagnostics))
            )
        if self._snapshots is not None:
            addresses.extend(
                self._address_for("snapshot", record.identifier)
                for record in self._snapshots
            )
        normalized = tuple(sorted(set(addresses)))
        return normalized[:10_000] if bounded else normalized

    def _tag_children(self, identifier: str, *, bounded: bool) -> tuple[str, ...]:
        assert self._tags is not None
        addresses = tuple(
            widget.address
            for node in self._tags.tag_members(identifier)
            if (widget := self._tree.find(node.identifier)) is not None
        )
        normalized = tuple(dict.fromkeys(addresses))
        return normalized[:10_000] if bounded else normalized

    def _selection_children(self, identifier: str, *, bounded: bool) -> tuple[str, ...]:
        assert self._selections is not None
        selection = self._selections.find_by_id(identifier)
        if selection is None:
            return ()
        normalized = tuple(
            dict.fromkeys(member.address for member in selection.members)
        )
        return normalized[:10_000] if bounded else normalized

    @staticmethod
    def _widget_children(widget: Widget) -> tuple[str, ...]:
        return tuple(child.address for child in widget.children)

    @staticmethod
    def _widget_subtree(root: Widget) -> tuple[str, ...]:
        output: list[str] = []
        stack = [root]
        while stack:
            widget = stack.pop()
            output.append(widget.address)
            stack.extend(reversed(widget.children))
        return tuple(output)

    @classmethod
    def _widget_forest(cls, roots: tuple[Widget, ...]) -> tuple[str, ...]:
        return tuple(address for root in roots for address in cls._widget_subtree(root))

    def inspect(self, canonical_target: str) -> InspectionReport | None:
        if canonicalize_address(canonical_target) != canonical_target:
            raise ControlObjectResolverError("resolver target must be canonical")
        address = parse_address(canonical_target)
        if address.app != self._application.app_id:
            return None
        if not address.chain:
            children = self._application_children(bounded=True)
            return InspectionReport(
                "app",
                self._application.app_id,
                f"application {self._application.app_id} "
                f"[{self._application.state.value}]",
                children,
            )
        if len(address.chain) == 1 and address.chain[0][0] == "view":
            identifier = address.chain[0][1]
            if not self._application.views.contains(identifier):
                return None
            children = (
                tuple(root.address for root in self._tree.base_roots)
                if identifier == self._selected_view_id
                else ()
            )
            state = self._application.views.state(identifier)
            availability = self._application.views.availability(identifier)
            return InspectionReport(
                "view",
                identifier,
                f"view {identifier} [{state.value}; {availability.value}]",
                children,
            )
        if len(address.chain) == 2 and address.chain[1][0] == "widget":
            scope_class, scope_identifier = address.chain[0]
            valid_scope = (
                scope_class == "view" and scope_identifier == self._selected_view_id
            ) or (
                scope_class == "overlay"
                and any(
                    root.identifier == scope_identifier
                    for root in self._tree.overlay_roots
                )
            )
            if not valid_scope:
                return None
            identifier = address.chain[1][1]
            widget = self._tree.find(identifier)
            if widget is None or widget.address != canonical_target:
                return None
            return InspectionReport(
                "widget",
                identifier,
                f"{widget.type_name} widget {identifier} [{widget.lifecycle.value}]",
                self._widget_children(widget),
            )
        if len(address.chain) != 1:
            return None
        object_class, identifier = address.chain[0]
        if object_class == "overlay":
            root = next(
                (
                    candidate
                    for candidate in self._tree.overlay_roots
                    if candidate.identifier == identifier
                ),
                None,
            )
            if root is None:
                return None
            return InspectionReport(
                "overlay",
                identifier,
                self._bounded_summary(f"overlay {identifier} [mounted]"),
                (root.address,),
            )
        if object_class == "semantree":
            if (
                identifier != self._selected_view_id
                or canonical_target != self._semantic_tree.address
            ):
                return None
            snapshot = self._semantic_tree.snapshot()
            return InspectionReport(
                "semantree",
                identifier,
                self._bounded_summary(
                    f"semantic tree {identifier} [{snapshot['nodeCount']} nodes]"
                ),
                tuple(
                    root.address
                    for root in (*self._tree.base_roots, *self._tree.overlay_roots)
                ),
            )
        if object_class == "provider" and self._providers is not None:
            provider = self._providers.lookup(identifier)
            if provider is None or provider.address != canonical_target:
                return None
            return InspectionReport(
                "provider",
                identifier,
                self._bounded_summary(
                    f"provider {identifier} [{provider.state.value}]"
                ),
            )
        if object_class == "model" and self._models is not None:
            model = self._models.lookup(identifier)
            if model is None or model.address != canonical_target:
                return None
            return InspectionReport(
                "model",
                identifier,
                self._bounded_summary(
                    f"{model.kind.value} model {identifier} [revision {model.version}]"
                ),
            )
        if object_class == "binding" and self._bindings is not None:
            binding = self._bindings.lookup(identifier)
            if binding is None or binding.address != canonical_target:
                return None
            binding_state = "enabled" if binding.enabled else "disabled"
            return InspectionReport(
                "binding",
                identifier,
                self._bounded_summary(f"binding {identifier} [{binding_state}]"),
            )
        if object_class == "command" and self._commands is not None:
            alias = self._commands.alias_metadata(identifier)
            metadata = self._commands.lookup(identifier)
            if alias is None and metadata is None:
                return None
            if alias is not None:
                title = alias.title or alias.description or f"alias of {alias.target}"
            else:
                assert metadata is not None
                title = metadata.title
            return InspectionReport(
                "command",
                identifier,
                self._bounded_summary(f"command {identifier} [{title}]"),
            )
        if object_class == "tag" and self._tags is not None:
            if identifier not in self._tags.tag_names:
                return None
            children = self._tag_children(identifier, bounded=True)
            return InspectionReport(
                "tag",
                identifier,
                self._bounded_summary(
                    f"tag {identifier} [{self._tags.tag_cardinality(identifier)} members]"
                ),
                children,
            )
        if object_class == "selection" and self._selections is not None:
            selection = self._selections.find_by_id(identifier)
            if selection is None or selection.address != canonical_target:
                return None
            members = selection.members
            return InspectionReport(
                "selection",
                identifier,
                self._bounded_summary(
                    f"{selection.mode.value} selection {identifier} "
                    f"[revision {selection.revision}; {len(members)} members]"
                ),
                self._selection_children(identifier, bounded=True),
            )
        if object_class == "approval" and self._approvals is not None:
            approval = self._approvals.find(identifier)
            if approval is None or approval.address != canonical_target:
                return None
            return InspectionReport(
                "approval",
                identifier,
                self._bounded_summary(
                    f"approval {identifier} [{approval.state.value}; "
                    f"risk {approval.request.risk.value}]"
                ),
            )
        if object_class == "session" and self._sessions is not None:
            session = self._sessions.find(identifier)
            if session is None or session.address != canonical_target:
                return None
            return InspectionReport(
                "session",
                identifier,
                self._bounded_summary(
                    f"{session.adapter.value} session {identifier} "
                    f"[{session.state.value}; {len(session.grants)} grants; "
                    f"client {session.identity.name}]"
                ),
            )
        if object_class == "diagnostic" and self._diagnostics is not None:
            if (
                not identifier.startswith("d")
                or not identifier[1:].isdigit()
                or identifier[1:].startswith("0")
            ):
                return None
            index = int(identifier[1:]) - 1
            if index < 0 or index >= len(self._diagnostics):
                return None
            return InspectionReport(
                "diagnostic",
                identifier,
                f"diagnostic {identifier} [recorded]",
            )
        if object_class == "snapshot" and self._snapshots is not None:
            record = next(
                (item for item in self._snapshots if item.identifier == identifier),
                None,
            )
            if record is None:
                return None
            return InspectionReport(
                "snapshot",
                identifier,
                self._bounded_summary(
                    f"snapshot {identifier} [created {record.created_ms}; "
                    f"{record.section_count} sections]"
                ),
            )
        return None

    @staticmethod
    def _binding_counters(binding: Binding) -> dict[str, int]:
        counters = binding.counters
        return {
            "updates": counters.updates,
            "errors": counters.errors,
            "null_skips": counters.null_skips,
            "error_samples": counters.error_samples,
            "consecutive_failures": counters.consecutive_failures,
            "worker_submitted": counters.worker_submitted,
            "worker_rejected": counters.worker_rejected,
            "worker_completed": counters.worker_completed,
            "pump_queue_rejected": counters.pump_queue_rejected,
            "pump_recovered": counters.pump_recovered,
            "worker_queue_rejected": counters.worker_queue_rejected,
            "worker_timed_out": counters.worker_timed_out,
            "worker_late_discarded": counters.worker_late_discarded,
        }

    @staticmethod
    def _binding_queue_counters(binding: Binding) -> dict[str, int]:
        counters = binding.queue_counters
        return {
            "pushed": counters.pushed,
            "coalesced": counters.coalesced,
            "dropped_oldest": counters.dropped_oldest,
            "pause_requests": counters.pause_requests,
            "skipped_samples": counters.skipped_samples,
            "delivered": counters.delivered,
        }

    def get(self, canonical_target: str) -> ObjectState | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class not in _GET_OBJECT_CLASSES:
            return None
        object_class = report.object_class
        identifier = report.identifier
        state: dict[str, object]
        if object_class == "widget":
            widget = self._tree.find(identifier)
            if widget is None or widget.address != canonical_target:
                return None
            state = widget.inspect()
        elif object_class == "provider":
            assert self._providers is not None
            provider = self._providers.lookup(identifier)
            if provider is None or provider.address != canonical_target:
                return None
            last_good: dict[str, object] = {"present": provider.has_good_sample}
            if provider.has_good_sample:
                last_good.update(
                    {
                        "timestampMs": provider.last_good_timestamp_ms,
                        "value": provider.last_good_value,
                    }
                )
            state = {
                "status": provider.state.value,
                "mode": provider.mode.value,
                "flowPaused": provider.flow_paused,
                "counters": provider.counters.to_json(),
                "lastGood": last_good,
            }
        elif object_class == "model":
            assert self._models is not None
            model = self._models.lookup(identifier)
            if model is None or model.address != canonical_target:
                return None
            state = {
                "kind": model.kind.value,
                "revision": model.version,
                "notificationCounters": model.notification_counters.to_json(),
                "value": model.to_json(),
            }
        elif object_class == "binding":
            assert self._bindings is not None
            binding = self._bindings.lookup(identifier)
            if binding is None or binding.address != canonical_target:
                return None
            state = {
                "enabled": binding.enabled,
                "revision": binding.reevaluation_revision,
                "lastReevaluationOutcome": (
                    None
                    if binding.last_reevaluation_outcome is None
                    else binding.last_reevaluation_outcome.value
                ),
                "declaration": binding.declaration.to_json(),
                "counters": self._binding_counters(binding),
                "queueCounters": self._binding_queue_counters(binding),
                "errors": [error.to_json() for error in binding.errors],
            }
        elif object_class == "command":
            assert self._commands is not None
            alias = self._commands.alias_metadata(identifier)
            metadata = self._commands.lookup(identifier)
            if alias is not None:
                state = {
                    "kind": "alias",
                    "target": alias.target,
                    "title": alias.title,
                    "description": alias.description,
                }
            elif metadata is not None:
                state = {
                    "kind": "command",
                    "title": metadata.title,
                    "arguments": [
                        {
                            "name": field.name,
                            "kind": field.kind.value,
                            "required": field.required,
                            "sensitive": field.sensitive,
                        }
                        for field in metadata.arg_schema
                    ],
                }
            else:
                return None
        elif object_class == "selection":
            assert self._selections is not None
            selection = self._selections.find_by_id(identifier)
            if selection is None or selection.address != canonical_target:
                return None
            state = selection.to_json()
        elif object_class == "approval":
            assert self._approvals is not None
            approval = self._approvals.find(identifier)
            if approval is None or approval.address != canonical_target:
                return None
            request = approval.request
            state = {
                "status": approval.state.value,
                "createdMs": approval.created_ms,
                "updatedMs": approval.updated_ms,
                "verdict": None if approval.verdict is None else approval.verdict.value,
                "scope": None if approval.scope is None else approval.scope.value,
                "via": None if approval.via is None else approval.via.value,
                "rememberedPolicyId": approval.remembered_policy_id,
                "request": {
                    "capability": request.capability,
                    "operation": request.operation,
                    "target": request.target,
                    "arguments": request.arguments,
                    "origin": request.origin.to_json(),
                    "risk": request.risk.value,
                    "traceId": request.trace_id,
                    "consequences": request.consequences,
                    "previewRef": request.preview_ref,
                    "dataLeaving": request.data_leaving,
                    "timeoutMs": request.timeout_ms,
                    "timeoutDefault": request.timeout_default.value,
                    "sessionId": request.session_id,
                },
            }
        elif object_class == "diagnostic":
            assert self._diagnostics is not None
            index = int(identifier[1:]) - 1
            if index < 0 or index >= len(self._diagnostics):
                return None
            state = {"message": self._diagnostics[index]}
        else:
            assert object_class == "semantree"
            state = cast(dict[str, object], self._semantic_tree.snapshot())
        return ObjectState(object_class, identifier, canonical_target, state)

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot | None:
        report = self.inspect(canonical_target)
        if report is None or report.object_class not in _WATCH_OBJECT_CLASSES:
            return None
        object_class = report.object_class
        identifier = report.identifier
        state: dict[str, object]
        if object_class == "view":
            state = {
                "state": self._application.views.state(identifier).value,
                "availability": self._application.views.availability(identifier).value,
                "selected": identifier == self._selected_view_id,
                "rootAddresses": (
                    [root.address for root in self._tree.base_roots]
                    if identifier == self._selected_view_id
                    else []
                ),
            }
        elif object_class == "tag":
            assert self._tags is not None
            state = {
                "indexGeneration": self._tags.generation,
                "memberAddresses": list(self._tag_children(identifier, bounded=False)),
            }
        else:
            readable = self.get(canonical_target)
            if readable is None:
                return None
            state = readable.state
        return WatchSnapshot(object_class, identifier, canonical_target, state)

    def list(self, canonical_scope: str) -> tuple[str, ...] | None:
        report = self.inspect(canonical_scope)
        if report is None:
            return None
        if report.object_class == "app":
            return self._application_children(bounded=False)
        if (
            report.object_class == "view"
            and report.identifier == self._selected_view_id
        ):
            return self._widget_forest(self._tree.base_roots)
        if report.object_class == "overlay":
            root = next(
                (
                    candidate
                    for candidate in self._tree.overlay_roots
                    if candidate.identifier == report.identifier
                ),
                None,
            )
            return () if root is None else self._widget_subtree(root)
        if report.object_class == "tag":
            return self._tag_children(report.identifier, bounded=False)
        if report.object_class == "selection":
            return self._selection_children(report.identifier, bounded=False)
        if report.object_class in {
            "view",
            "overlay",
            "provider",
            "model",
            "command",
            "tag",
            "selection",
            "snapshot",
        }:
            return ()
        return None

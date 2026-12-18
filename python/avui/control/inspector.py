"""Nine-view live developer inspector projections (AVUI-OBS-011..014).

One schema-versioned projection model over the live application for the
dev-inspector views of [file 13, §14.4.2]: tree, tags (with live-index query
plans), styles (with precedence-chain why-explanations), layout (with
constraint why-explanations), focus (path, scopes, tab order), providers
(health per AVUI-OBS-009), bindings (graph, quality, errors — value metadata
without secrets), events (the bounded trace/correlation buffer), and
invalidations (the bounded AVUI-OBS-010 history) — plus the session
oversight projection of [file 10, §11.8.1] (AVUI-CTL-024).

The projections are served through the ordinary control plane only: the
in-app :class:`avui.widgets.dev_inspector.DevInspectorWidget` renders exactly
what ``RuntimeControlObjectResolver.get`` returns for its widget address, so
there is no privileged introspection channel (AVUI-OBS-014, AVUI-CTL-011).

Every view is bounded with a visible truncation marker, every read is
writer-side and pure (nothing here mutates runtime or widget state), and
sensitive material is classified before projection: sensitive-classified
binding payloads project as ``"[REDACTED]"``. Absent optional sources
project as truthfully-absent empty sections (ADR-0006 posture), never as
hidden failures.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Final

from avui.core import Point, canonicalize_address
from avui.core.persistence import JsonValue
from avui.data import BindingEngine, ModelRegistry, ProviderManager
from avui.errors import ProtocolError
from avui.events import hit_test
from avui.observability.telemetry_projection import (
    MAX_OVERLAY_LABEL_BYTES,
    MAX_OVERLAY_LABELS,
    projection_summary,
)
from avui.render import style_to_json
from avui.runtime import Application
from avui.tags import TagIndex, compile_query
from avui.text.sanitize import sanitize
from avui.widget import Widget, WidgetTree

from .approval import ApprovalRegistry
from .audit import AuditLog
from .dispatcher import ControlDispatcherCounters
from .session import SessionRegistry

INSPECTOR_SCHEMA: Final = "avui.inspector/v1"

INSPECTOR_VIEWS: Final = (
    "tree",
    "tags",
    "styles",
    "layout",
    "focus",
    "providers",
    "bindings",
    "events",
    "invalidations",
)

MAX_INSPECTOR_TREE_NODES: Final = 2048
MAX_INSPECTOR_TAG_ENTRIES: Final = 512
MAX_INSPECTOR_LAYOUT_RECORDS: Final = 256
MAX_INSPECTOR_FOCUS_NODES: Final = 512
MAX_INSPECTOR_PROVIDER_ENTRIES: Final = 256
MAX_INSPECTOR_BINDING_ENTRIES: Final = 256
MAX_INSPECTOR_EVENT_ENTRIES: Final = 240
MAX_INSPECTOR_INVALIDATION_ENTRIES: Final = 1024
MAX_INSPECTOR_OVERSIGHT_RECORDS: Final = 100
MAX_INSPECTOR_SESSIONS: Final = 64
MAX_INSPECTOR_QUERY_LENGTH: Final = 256
MAX_INSPECTOR_TEXT: Final = 256
MAX_INSPECTOR_SUMMARY: Final = 1024
MAX_INSPECTOR_HIT_CHAIN: Final = 64
MAX_INSPECTOR_PRECEDENCE_STEPS: Final = 32

HIT_ORIGIN_MISS: Final = "miss"
HIT_ORIGIN_BASE: Final = "base"
HIT_ORIGIN_OVERLAY: Final = "overlay"

_REDACTED: Final = "[REDACTED]"
_TRUNCATED: Final = "[TRUNCATED]"


class InspectorError(ProtocolError):
    """An inspector projection input or output violates its bounded contract."""


def _bounded_text(value: object, parameter: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise InspectorError(f"{parameter} must be non-empty text without NUL")
    if len(value) > MAX_INSPECTOR_TEXT:
        raise InspectorError(f"{parameter} exceeds the inspector text bound")
    return value


def _bounded_wide(value: object, parameter: str, maximum: int) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise InspectorError(f"{parameter} must be text without NUL")
    if len(value) > maximum:
        raise InspectorError(f"{parameter} exceeds its {maximum}-character bound")
    return value


def _nonnegative(value: object, parameter: str) -> int:
    if type(value) is not int or value < 0:
        raise InspectorError(f"{parameter} must be a non-negative integer")
    return value


def _state_int(state: Mapping[str, Any], key: str) -> int:
    value = state.get(key, 0)
    return value if type(value) is int and value >= 0 else 0


@dataclass(frozen=True, slots=True)
class StyleWhyStep:
    """One step of a resolved style value's precedence chain."""

    origin: str
    selector: str
    applied: bool
    note: str = ""

    def __post_init__(self) -> None:
        _bounded_text(self.origin, "style-why origin")
        _bounded_wide(self.selector, "style-why selector", MAX_INSPECTOR_SUMMARY)
        if type(self.applied) is not bool:
            raise InspectorError("style-why applied must be a boolean")
        _bounded_wide(self.note, "style-why note", MAX_INSPECTOR_SUMMARY)

    def to_json(self) -> dict[str, object]:
        return {
            "origin": self.origin,
            "selector": self.selector,
            "applied": self.applied,
            "note": self.note,
        }


@dataclass(frozen=True, slots=True)
class StyleWhy:
    """Why-explanation for one widget's resolved style (AVUI-OBS-013)."""

    widget_id: str
    theme: str
    winner: str
    precedence: tuple[StyleWhyStep, ...]

    def __post_init__(self) -> None:
        _bounded_text(self.widget_id, "style-why widget id")
        _bounded_wide(self.theme, "style-why theme", MAX_INSPECTOR_TEXT)
        _bounded_wide(self.winner, "style-why winner", MAX_INSPECTOR_SUMMARY)
        if not isinstance(self.precedence, tuple) or (
            len(self.precedence) > MAX_INSPECTOR_PRECEDENCE_STEPS
        ):
            raise InspectorError(
                "style-why precedence must be a bounded tuple of at most "
                f"{MAX_INSPECTOR_PRECEDENCE_STEPS} steps"
            )

    def to_json(self) -> dict[str, object]:
        return {
            "widgetId": self.widget_id,
            "theme": self.theme,
            "winner": self.winner,
            "precedence": [step.to_json() for step in self.precedence],
        }


@dataclass(frozen=True, slots=True)
class LayoutWhy:
    """Why-explanation for one widget's geometry (AVUI-OBS-013)."""

    widget_id: str
    constraint_width: int
    constraint_height: int
    measured_width: int
    measured_height: int
    arranged_by: str
    overflow: str
    source_location: str
    pass_number: int
    explanation: str

    def __post_init__(self) -> None:
        _bounded_text(self.widget_id, "layout-why widget id")
        for name in (
            "constraint_width",
            "constraint_height",
            "measured_width",
            "measured_height",
            "pass_number",
        ):
            _nonnegative(getattr(self, name), f"layout-why {name}")
        _bounded_text(self.arranged_by, "layout-why arranger")
        _bounded_wide(self.overflow, "layout-why overflow", MAX_INSPECTOR_TEXT)
        _bounded_wide(
            self.source_location, "layout-why source", MAX_INSPECTOR_SUMMARY
        )
        _bounded_wide(self.explanation, "layout-why explanation", MAX_INSPECTOR_SUMMARY)

    def to_json(self) -> dict[str, object]:
        return {
            "widgetId": self.widget_id,
            "constraint": {
                "width": self.constraint_width,
                "height": self.constraint_height,
            },
            "measured": {
                "width": self.measured_width,
                "height": self.measured_height,
            },
            "arrangedBy": self.arranged_by,
            "overflow": self.overflow,
            "sourceLocation": self.source_location or None,
            "pass": self.pass_number,
            "explanation": self.explanation,
        }


@dataclass(frozen=True, slots=True)
class TreeNodeEntry:
    """One widget-tree row of the tree view."""

    identifier: str
    widget_type: str
    depth: int
    address: str
    lifecycle: str
    visibility: str
    tags: tuple[str, ...]
    focused: bool

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "tree node id")
        _bounded_text(self.widget_type, "tree node type")
        _nonnegative(self.depth, "tree node depth")
        if not isinstance(self.address, str) or canonicalize_address(
            self.address
        ) != self.address:
            raise InspectorError("tree node address must be canonical")
        _bounded_text(self.lifecycle, "tree lifecycle")
        _bounded_text(self.visibility, "tree visibility")
        if not isinstance(self.tags, tuple) or len(self.tags) > 32:
            raise InspectorError("tree node tags must be a bounded tuple")
        for tag in self.tags:
            _bounded_text(tag, "tree tag")
        if type(self.focused) is not bool:
            raise InspectorError("tree node focused flag must be a boolean")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "type": self.widget_type,
            "depth": self.depth,
            "address": self.address,
            "lifecycle": self.lifecycle,
            "visibility": self.visibility,
            "tags": list(self.tags),
            "focused": self.focused,
        }


@dataclass(frozen=True, slots=True)
class TagViewEntry:
    """One per-node tags row with provenance and match state."""

    identifier: str
    address: str
    tags: tuple[dict[str, str], ...]
    matched: bool

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "tags entry id")
        if not isinstance(self.address, str) or canonicalize_address(
            self.address
        ) != self.address:
            raise InspectorError("tags entry address must be canonical")
        if not isinstance(self.tags, tuple) or len(self.tags) > 32:
            raise InspectorError("tags entry rows must be a bounded tuple")
        for item in self.tags:
            if not isinstance(item, Mapping) or set(item) - {"tag", "provenance"}:
                raise InspectorError(
                    "tags rows must carry exactly tag and provenance"
                )
            _bounded_text(item["tag"], "tags entry tag")
        if type(self.matched) is not bool:
            raise InspectorError("tags entry matched flag must be a boolean")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "address": self.address,
            "tags": [dict(item) for item in self.tags],
            "matched": self.matched,
        }


@dataclass(frozen=True, slots=True)
class StyleViewEntry:
    """One styles view row: resolved values with source and precedence."""

    identifier: str
    address: str
    resolved_style: dict[str, object]
    why: StyleWhy

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "styles entry id")
        if not isinstance(self.address, str) or canonicalize_address(
            self.address
        ) != self.address:
            raise InspectorError("styles entry address must be canonical")
        if not isinstance(self.resolved_style, dict):
            raise InspectorError("styles entry resolved style must be a mapping")
        if not isinstance(self.why, StyleWhy):
            raise InspectorError("styles entry requires a why-explanation")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "address": self.address,
            "resolvedStyle": self.resolved_style,
            "why": self.why.to_json(),
        }


@dataclass(frozen=True, slots=True)
class LayoutViewEntry:
    """One layout view row with the constraint/measure why-explanation."""

    identifier: str
    record: dict[str, object]
    why: LayoutWhy | None

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "layout entry id")
        if not isinstance(self.record, dict):
            raise InspectorError("layout entry record must be a mapping")

    def to_json(self) -> dict[str, object]:
        document: dict[str, object] = {"id": self.identifier, "record": self.record}
        if self.why is not None:
            document["why"] = self.why.to_json()
        return document


@dataclass(frozen=True, slots=True)
class FocusViewEntry:
    """One focus view row: focus path, scopes, tab order."""

    identifier: str
    address: str
    focusable: bool
    tab_index: int
    focused: bool
    scope_depth: int

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "focus entry id")
        if not isinstance(self.address, str) or canonicalize_address(
            self.address
        ) != self.address:
            raise InspectorError("focus entry address must be canonical")
        if type(self.focusable) is not bool or type(self.focused) is not bool:
            raise InspectorError("focus entry flags must be booleans")
        _nonnegative(self.tab_index, "focus tab index")
        _nonnegative(self.scope_depth, "focus scope depth")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "address": self.address,
            "focusable": self.focusable,
            "tabIndex": self.tab_index,
            "focused": self.focused,
            "scopeDepth": self.scope_depth,
        }


@dataclass(frozen=True, slots=True)
class ProviderViewEntry:
    """One providers view row: health per AVUI-OBS-009."""

    identifier: str
    address: str
    status: str
    mode: str
    samples: int
    failures: int
    consecutive_failures: int
    restarts: int
    stale: bool

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "provider entry id")
        if not isinstance(self.address, str) or canonicalize_address(
            self.address
        ) != self.address:
            raise InspectorError("provider entry address must be canonical")
        _bounded_text(self.status, "provider status")
        _bounded_text(self.mode, "provider mode")
        for name in ("samples", "failures", "consecutive_failures", "restarts"):
            _nonnegative(getattr(self, name), f"provider {name}")
        if type(self.stale) is not bool:
            raise InspectorError("provider entry stale flag must be a boolean")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "address": self.address,
            "status": self.status,
            "mode": self.mode,
            "samples": self.samples,
            "failures": self.failures,
            "consecutiveFailures": self.consecutive_failures,
            "restarts": self.restarts,
            "stale": self.stale,
        }


@dataclass(frozen=True, slots=True)
class BindingViewEntry:
    """One bindings view row: graph, quality, errors — no secret values."""

    identifier: str
    address: str
    enabled: bool
    revision: int
    outcome: str | None
    source: str
    target: str
    sensitive: bool
    updates: int
    errors: int
    recent_errors: tuple[dict[str, JsonValue], ...]

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "binding entry id")
        if not isinstance(self.address, str) or canonicalize_address(
            self.address
        ) != self.address:
            raise InspectorError("binding entry address must be canonical")
        if type(self.enabled) is not bool or type(self.sensitive) is not bool:
            raise InspectorError("binding entry flags must be booleans")
        _nonnegative(self.revision, "binding revision")
        if self.outcome is not None:
            _bounded_text(self.outcome, "binding outcome")
        _bounded_text(self.source, "binding source")
        _bounded_text(self.target, "binding target")
        for name in ("updates", "errors"):
            _nonnegative(getattr(self, name), f"binding {name}")
        if not isinstance(self.recent_errors, tuple) or len(self.recent_errors) > 8:
            raise InspectorError("binding recent errors must be a bounded tuple")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "address": self.address,
            "enabled": self.enabled,
            "revision": self.revision,
            "lastReevaluationOutcome": self.outcome,
            "source": self.source,
            "target": self.target,
            "sensitive": self.sensitive,
            "latestValue": _REDACTED if self.sensitive else None,
            "updates": self.updates,
            "errorCount": self.errors,
            "recentErrors": [dict(item) for item in self.recent_errors],
        }


@dataclass(frozen=True, slots=True)
class EventViewEntry:
    """One events view row from the bounded trace/correlation buffer."""

    sequence: int
    timestamp_ms: int
    trace_id: str
    stage: str
    fields: dict[str, object]

    def __post_init__(self) -> None:
        _nonnegative(self.sequence, "event sequence")
        _nonnegative(self.timestamp_ms, "event timestamp")
        if not isinstance(self.trace_id, str) or "\x00" in self.trace_id:
            raise InspectorError("event trace id must be text without NUL")
        _bounded_text(self.stage, "event stage")
        if not isinstance(self.fields, dict):
            raise InspectorError("event fields must be a mapping")

    def to_json(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "timestampMs": self.timestamp_ms,
            "traceId": self.trace_id,
            "stage": self.stage,
            "fields": dict(self.fields),
        }


@dataclass(frozen=True, slots=True)
class InvalidationViewEntry:
    """One invalidations view row (AVUI-OBS-010)."""

    sequence: int
    invalidation_class: str
    widget_id: str | None
    call_site: str | None

    def __post_init__(self) -> None:
        _nonnegative(self.sequence, "invalidation sequence")
        _bounded_text(self.invalidation_class, "invalidation class")
        if self.widget_id is not None:
            _bounded_text(self.widget_id, "invalidation widget id")
        if self.call_site is not None:
            _bounded_wide(self.call_site, "invalidation call site", 128)

    def to_json(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "class": self.invalidation_class,
            "widgetId": self.widget_id,
            "callSite": self.call_site,
        }


@dataclass(frozen=True, slots=True)
class HitTestSelection:
    """Cell hit-test selection resolution (AVUI-OBS-012)."""

    hit: bool
    origin: str
    widget_id: str | None = None
    address: str | None = None
    chain: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.origin not in {
            HIT_ORIGIN_MISS,
            HIT_ORIGIN_BASE,
            HIT_ORIGIN_OVERLAY,
        }:
            raise InspectorError("hit-test origin is unknown")
        if self.widget_id is not None:
            _bounded_text(self.widget_id, "hit-test widget id")
            if (
                not isinstance(self.address, str)
                or self.address is None
                or canonicalize_address(self.address) != self.address
            ):
                raise InspectorError("hit-test selection must carry a canonical address")
        if not isinstance(self.chain, tuple) or len(self.chain) > MAX_INSPECTOR_HIT_CHAIN:
            raise InspectorError("hit-test chain must be a bounded tuple")
        for item in self.chain:
            if not isinstance(item, str) or "\x00" in item:
                raise InspectorError("hit-test chain entries must be text")

    def to_json(self) -> dict[str, object]:
        document: dict[str, object] = {"hit": self.hit, "origin": self.origin}
        if self.widget_id is not None:
            assert self.address is not None
            document["id"] = self.widget_id
            document["address"] = self.address
            document["eventChain"] = list(self.chain)
        return document


@dataclass(frozen=True, slots=True)
class OversightRecord:
    """One recent audited action of the oversight view (redacted as stored)."""

    record_id: str
    timestamp: str
    session_id: str
    event: str
    operation: str | None
    target: str | None
    status: str
    error_code: str | None

    def __post_init__(self) -> None:
        _bounded_text(self.record_id, "oversight record id")
        _bounded_text(self.timestamp, "oversight timestamp")
        if not isinstance(self.session_id, str) or "\x00" in self.session_id:
            raise InspectorError("oversight session id must be text without NUL")
        _bounded_text(self.event, "oversight event")
        if self.operation is not None:
            _bounded_text(self.operation, "oversight operation")
        if self.target is not None:
            _bounded_text(self.target, "oversight target")
        _bounded_text(self.status, "oversight status")
        if self.error_code is not None:
            _bounded_text(self.error_code, "oversight error code")

    def to_json(self) -> dict[str, object]:
        return {
            "recordId": self.record_id,
            "timestamp": self.timestamp,
            "sessionId": self.session_id,
            "event": self.event,
            "operation": self.operation,
            "target": self.target,
            "status": self.status,
            "errorCode": self.error_code,
        }


@dataclass(frozen=True, slots=True)
class SessionOversightEntry:
    """Per-session oversight row (AVUI-CTL-024)."""

    identifier: str
    address: str
    adapter: str
    state: str
    identity_name: str
    negotiated_versions: tuple[str, ...]
    grants: tuple[dict[str, str], ...]
    pending_approvals: int
    recent_requests: int
    recent_failures: int

    def __post_init__(self) -> None:
        _bounded_text(self.identifier, "oversight session id")
        if not isinstance(self.address, str) or canonicalize_address(
            self.address
        ) != self.address:
            raise InspectorError("oversight session address must be canonical")
        _bounded_text(self.adapter, "oversight adapter")
        _bounded_text(self.state, "oversight state")
        _bounded_text(self.identity_name, "oversight identity name")
        if (
            not isinstance(self.negotiated_versions, tuple)
            or len(self.negotiated_versions) > 16
        ):
            raise InspectorError(
                "oversight negotiated versions must be a bounded tuple"
            )
        for version in self.negotiated_versions:
            _bounded_text(version, "oversight negotiated version")
        if not isinstance(self.grants, tuple) or len(self.grants) > 256:
            raise InspectorError("oversight grants must be a bounded tuple")
        for grant in self.grants:
            if not isinstance(grant, Mapping) or set(grant) - {"grant", "resource"}:
                raise InspectorError(
                    "oversight grants must carry exactly grant and resource"
                )
        for name in ("pending_approvals", "recent_requests", "recent_failures"):
            _nonnegative(getattr(self, name), f"oversight {name}")

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "address": self.address,
            "adapter": self.adapter,
            "state": self.state,
            "identity": self.identity_name,
            "negotiatedVersions": list(self.negotiated_versions),
            "grants": [dict(grant) for grant in self.grants],
            "pendingApprovals": self.pending_approvals,
            "recentRequests": self.recent_requests,
            "recentFailures": self.recent_failures,
        }


@dataclass(frozen=True, slots=True)
class InspectorSnapshot:
    """The bounded, schema-versioned document the inspector serves."""

    schema: str
    selected_id: str | None
    query: str
    truncated: bool
    tree: tuple[TreeNodeEntry, ...] = ()
    tags: tuple[TagViewEntry, ...] = ()
    query_plan: dict[str, object] | None = None
    styles: tuple[StyleViewEntry, ...] = ()
    layout: tuple[LayoutViewEntry, ...] = ()
    focus: tuple[FocusViewEntry, ...] = ()
    providers: tuple[ProviderViewEntry, ...] = ()
    bindings: tuple[BindingViewEntry, ...] = ()
    events: tuple[EventViewEntry, ...] = ()
    invalidations: tuple[InvalidationViewEntry, ...] = ()
    invalidations_evicted: int = 0
    telemetry_labels: tuple[str, ...] = ()
    telemetry_labels_omitted: int = 0
    oversight_sessions: tuple[SessionOversightEntry, ...] = ()
    oversight_records: tuple[OversightRecord, ...] = ()
    oversight_totals: dict[str, int] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.schema != INSPECTOR_SCHEMA:
            raise InspectorError("inspector snapshot schema is fixed")
        if self.selected_id is not None:
            _bounded_text(self.selected_id, "snapshot selected id")
        _bounded_wide(self.query, "snapshot query", MAX_INSPECTOR_QUERY_LENGTH)
        if type(self.truncated) is not bool:
            raise InspectorError("snapshot truncated flag must be a boolean")
        view_bounds: tuple[tuple[tuple[Any, ...], int], ...] = (
            (self.tree, MAX_INSPECTOR_TREE_NODES),
            (self.tags, MAX_INSPECTOR_TAG_ENTRIES),
            (self.styles, MAX_INSPECTOR_TREE_NODES),
            (self.layout, MAX_INSPECTOR_LAYOUT_RECORDS),
            (self.focus, MAX_INSPECTOR_FOCUS_NODES),
            (self.providers, MAX_INSPECTOR_PROVIDER_ENTRIES),
            (self.bindings, MAX_INSPECTOR_BINDING_ENTRIES),
            (self.events, MAX_INSPECTOR_EVENT_ENTRIES),
            (self.invalidations, MAX_INSPECTOR_INVALIDATION_ENTRIES),
            (self.oversight_sessions, MAX_INSPECTOR_SESSIONS),
            (self.oversight_records, MAX_INSPECTOR_OVERSIGHT_RECORDS),
        )
        for entries, maximum in view_bounds:
            if not isinstance(entries, tuple) or len(entries) > maximum:
                raise InspectorError("inspector snapshot exceeds a view bound")
        _nonnegative(self.invalidations_evicted, "snapshot eviction count")
        if (
            not isinstance(self.telemetry_labels, tuple)
            or len(self.telemetry_labels) > MAX_OVERLAY_LABELS
        ):
            raise InspectorError(
                "inspector telemetry lane exceeds the label bound"
            )
        for label in self.telemetry_labels:
            if not isinstance(label, str) or len(label) > MAX_OVERLAY_LABEL_BYTES:
                raise InspectorError(
                    "inspector telemetry label exceeds the text bound"
                )
        _nonnegative(
            self.telemetry_labels_omitted, "snapshot telemetry omission count"
        )
        if not isinstance(self.oversight_totals, dict) or not isinstance(
            self.counters, dict
        ):
            raise InspectorError("snapshot counters must be mappings")
        for value in self.oversight_totals.values():
            _nonnegative(value, "oversight total")
        for value in self.counters.values():
            _nonnegative(value, "inspector counter")

    def to_json(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "selectedId": self.selected_id,
            "query": self.query,
            "truncated": self.truncated,
            "tree": [entry.to_json() for entry in self.tree],
            "tags": [entry.to_json() for entry in self.tags],
            "queryPlan": self.query_plan,
            "styles": [entry.to_json() for entry in self.styles],
            "layout": [entry.to_json() for entry in self.layout],
            "focus": [entry.to_json() for entry in self.focus],
            "providers": [entry.to_json() for entry in self.providers],
            "bindings": [entry.to_json() for entry in self.bindings],
            "events": [entry.to_json() for entry in self.events],
            "invalidations": [entry.to_json() for entry in self.invalidations],
            "invalidationsEvicted": self.invalidations_evicted,
            "telemetryLabels": list(self.telemetry_labels),
            "telemetryLabelsOmitted": self.telemetry_labels_omitted,
            "oversight": {
                "sessions": [entry.to_json() for entry in self.oversight_sessions],
                "recentAudit": [record.to_json() for record in self.oversight_records],
                "totals": dict(self.oversight_totals),
            },
            "counters": dict(self.counters),
        }

    def serialize(self) -> str:
        return json.dumps(
            self.to_json(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )


@dataclass(frozen=True, slots=True)
class _TreeRow:
    widget: Widget
    depth: int


class DevInspectorModel:
    """Pure nine-view + oversight projection over the live application.

    All inputs are non-owning. ``node_views``/``session_oversight``/``hit_test``
    run on the application writer (or with the runtime quiescent) exactly like
    the existing inspect surfaces; they read every object through its public
    registry/inspect API and never mutate runtime or widget state.
    """

    __slots__ = (
        "_application",
        "_approvals",
        "_audit",
        "_bindings",
        "_counters_provider",
        "_diagnostics",
        "_models",
        "_observability",
        "_providers",
        "_sessions",
        "_tags",
        "_telemetry",
        "_trace_buffer",
        "_tree",
    )

    def __init__(
        self,
        application: Application,
        tree: WidgetTree,
        *,
        providers: ProviderManager | None = None,
        models: ModelRegistry | None = None,
        bindings: BindingEngine | None = None,
        tags: TagIndex | None = None,
        diagnostics: Any = None,
        observability: Any = None,
        telemetry: Any = None,
        audit: AuditLog | None = None,
        sessions: SessionRegistry | None = None,
        approvals: ApprovalRegistry | None = None,
        counters_provider: Callable[[], ControlDispatcherCounters] | None = None,
        trace_buffer: Any = None,
    ) -> None:
        if not isinstance(application, Application):
            raise InspectorError("inspector model requires an Application")
        if not isinstance(tree, WidgetTree):
            raise InspectorError("inspector model requires a WidgetTree")
        for value, expected, label in (
            (providers, ProviderManager, "provider manager"),
            (models, ModelRegistry, "model registry"),
            (bindings, BindingEngine, "binding engine"),
            (tags, TagIndex, "tag index"),
            (audit, AuditLog, "audit log"),
            (sessions, SessionRegistry, "session registry"),
            (approvals, ApprovalRegistry, "approval registry"),
        ):
            if value is not None and not isinstance(value, expected):
                raise InspectorError(f"inspector model {label} has the wrong type")
        if diagnostics is not None and not hasattr(diagnostics, "snapshot"):
            raise InspectorError(
                "inspector model diagnostics must expose a snapshot() read"
            )
        if observability is not None and not hasattr(observability, "trace_snapshot"):
            raise InspectorError(
                "inspector model observability must expose a trace_snapshot() read"
            )
        if telemetry is not None and not hasattr(telemetry, "snapshot"):
            raise InspectorError(
                "inspector model telemetry must expose a snapshot() read"
            )
        if counters_provider is not None and not callable(counters_provider):
            raise InspectorError("inspector model counters provider must be callable")
        if trace_buffer is not None and not hasattr(trace_buffer, "entries"):
            raise InspectorError(
                "inspector model trace buffer must expose an entries() read"
            )
        self._application = application
        self._tree = tree
        self._providers = providers
        self._models = models
        self._bindings = bindings
        self._tags = tags
        self._diagnostics = diagnostics
        self._observability = observability
        self._telemetry = telemetry
        self._audit = audit
        self._sessions = sessions
        self._approvals = approvals
        self._counters_provider = counters_provider
        self._trace_buffer = trace_buffer

    # --- shared helpers ---------------------------------------------------

    @staticmethod
    def _roots(tree: WidgetTree) -> tuple[Widget, ...]:
        return (*tree.base_roots, *tree.overlay_roots)

    @classmethod
    def _walk(cls, tree: WidgetTree, maximum: int) -> tuple[tuple[_TreeRow, ...], bool]:
        rows: list[_TreeRow] = []
        stack: list[_TreeRow] = [
            _TreeRow(root, 0) for root in reversed(cls._roots(tree))
        ]
        while stack:
            if len(rows) >= maximum:
                return tuple(rows), True
            row = stack.pop()
            rows.append(row)
            for child in reversed(row.widget.children):
                stack.append(_TreeRow(child, row.depth + 1))
        return tuple(rows), False

    def _matcher_for(self, query: str) -> Any:
        if not query:
            return None
        if len(query) > MAX_INSPECTOR_QUERY_LENGTH:
            raise InspectorError("inspector query exceeds the query bound")
        types = self._tags.types if self._tags is not None else None
        compiled = compile_query(query, types)
        if (not compiled.ok or compiled.matcher is None) and query.startswith("@"):
            # The file 13 §14.4.2 example writes tag queries with the "@"
            # selector-surface prefix; the tags predicate grammar itself uses
            # the bare tag text, so strip one leading "@" and retry.
            compiled = compile_query(query[1:], types)
        if not compiled.ok or compiled.matcher is None:
            detail = (
                compiled.diagnostics[0].message
                if compiled.diagnostics
                else "invalid query"
            )
            raise InspectorError(sanitize(f"inspector tag query is invalid: {detail}"))
        return compiled.matcher

    @staticmethod
    def _matches(matcher: Any, widget: Widget) -> bool:
        if matcher is None:
            return True
        try:
            return bool(matcher.matches(widget))
        except Exception:
            return False

    # --- the nine views ----------------------------------------------------

    def _telemetry_labels(self) -> tuple[tuple[str, ...], int]:
        """The tags view's telemetry lane: bounded overlay labels (TAG-026).

        An absent engine, a failing read, or a non-conforming snapshot
        projects as the truthfully-empty lane — the same degraded-source
        posture as the other optional sections.
        """

        if self._telemetry is None:
            return (), 0
        try:
            document = self._telemetry.snapshot()
        except Exception:
            return (), 0
        if not isinstance(document, Mapping):
            return (), 0
        try:
            summary = projection_summary(document)
        except Exception:
            return (), 0
        labels = summary.get("overlay_labels")
        omitted = summary.get("overlay_labels_omitted", 0)
        if not isinstance(labels, list) or not isinstance(omitted, int):
            return (), 0
        return (
            tuple(str(label) for label in labels[:MAX_OVERLAY_LABELS]),
            max(0, omitted),
        )

    def node_views(self, selected_id: str, query: str = "") -> InspectorSnapshot:
        selected_id = _bounded_text(selected_id, "inspector selected id")
        if len(query) > MAX_INSPECTOR_QUERY_LENGTH:
            raise InspectorError("inspector query exceeds the query bound")
        matcher = self._matcher_for(query)
        rows, truncated = self._walk(self._tree, MAX_INSPECTOR_TREE_NODES)
        tree_entries: list[TreeNodeEntry] = []
        tags_entries: list[TagViewEntry] = []
        styles_entries: list[StyleViewEntry] = []
        focus_entries: list[FocusViewEntry] = []
        focus = self._tree.focus_manager
        focused_id = (
            focus.focused.identifier if focus is not None and focus.focused else None
        )
        scope_depth = focus.scope_depth if focus is not None else 0
        matched_count = 0
        plan: dict[str, object] | None = None
        if matcher is not None and self._tags is not None:
            try:
                plan = self._tags.query(matcher).plan.to_json()
            except Exception:
                plan = None
        for row in rows:
            widget = row.widget
            matched = self._matches(matcher, widget)
            if matched:
                matched_count += 1
            try:
                state = widget.inspect()
            except Exception:
                state = {}
            tag_rows = self._tag_rows(state)
            tree_entries.append(
                TreeNodeEntry(
                    widget.identifier,
                    widget.type_name,
                    row.depth,
                    widget.address,
                    str(state.get("lifecycle", "unknown")),
                    str(state.get("visibility", "unknown")),
                    tuple(item["tag"] for item in tag_rows),
                    widget.identifier == focused_id,
                )
            )
            tags_entries.append(TagViewEntry(widget.identifier, widget.address, tag_rows, matched))
            if widget.identifier == selected_id:
                styles_entries.append(self._style_entry(widget, state))
                focus_entries.append(
                    FocusViewEntry(
                        widget.identifier,
                        widget.address,
                        bool(state.get("focusable", False)),
                        _state_int(state, "tab_index"),
                        widget.identifier == focused_id,
                        scope_depth,
                    )
                )
        providers, providers_truncated = self._provider_entries()
        bindings, bindings_truncated = self._binding_entries(matcher)
        events, events_truncated = self._event_entries()
        invalidations, invalidations_truncated = self._invalidation_entries()
        telemetry_labels, telemetry_labels_omitted = self._telemetry_labels()
        truncated = (
            truncated
            or providers_truncated
            or bindings_truncated
            or events_truncated
            or invalidations_truncated
        )
        return InspectorSnapshot(
            INSPECTOR_SCHEMA,
            selected_id,
            query,
            truncated,
            tree=tuple(tree_entries),
            tags=tuple(tags_entries),
            query_plan=plan,
            styles=tuple(styles_entries),
            layout=self._layout_entries(selected_id),
            focus=tuple(focus_entries),
            providers=providers,
            bindings=bindings,
            events=events,
            invalidations=invalidations,
            invalidations_evicted=self._invalidation_evicted(),
            telemetry_labels=telemetry_labels,
            telemetry_labels_omitted=telemetry_labels_omitted,
            counters={
                "mountedWidgets": len(rows),
                "matchedNodes": matched_count,
                "overlays": len(self._tree.overlay_roots),
            },
        )

    @staticmethod
    def _tag_rows(state: dict[str, Any]) -> tuple[dict[str, str], ...]:
        tags_state = state.get("tags")
        if not isinstance(tags_state, list):
            return ()
        rows: list[dict[str, str]] = []
        for item in tags_state[:32]:
            if isinstance(item, dict) and isinstance(item.get("tag"), str):
                rows.append(
                    {
                        "tag": item["tag"],
                        "provenance": str(item.get("provenance", "")),
                    }
                )
        return tuple(rows)

    def _style_entry(self, widget: Widget, state: dict[str, Any]) -> StyleViewEntry:
        engine = getattr(self._tree, "style_engine", None)
        theme = engine.theme if engine is not None else None
        theme_name = str(getattr(theme, "name", "") or "")
        theme_version = str(getattr(theme, "version", "") or "")
        theme_label = f"{theme_name} {theme_version}".strip() or "none"
        steps: list[StyleWhyStep] = [
            StyleWhyStep("defaults", "*", True, "theme defaults apply first")
        ]
        winner = "defaults"
        if theme is not None:
            for selector, _style in getattr(theme, "class_rules", ()):
                text = str(getattr(selector, "normalized_text", "") or "")
                applied = self._selector_matches(selector, widget)
                steps.append(StyleWhyStep("theme.class", text, applied))
                if applied:
                    winner = f"class {text}"
            for selector, _style in getattr(theme, "tag_rules", ()):
                text = str(getattr(selector, "normalized_text", "") or "")
                applied = self._selector_matches(selector, widget)
                steps.append(StyleWhyStep("theme.tag", text, applied))
                if applied:
                    winner = f"tag {text}"
        instance = getattr(widget, "instance_style", None)
        if callable(instance):
            try:
                instance = instance()
            except Exception:
                instance = None
        if instance is not None:
            steps.append(StyleWhyStep("inline", "", True, "widget instance style"))
            winner = "inline"
        if engine is None:
            steps.append(
                StyleWhyStep(
                    "note",
                    "",
                    False,
                    "no style engine wired; resolved values are defaults",
                )
            )
        why = StyleWhy(widget.identifier, theme_label, winner, tuple(steps[-32:]))
        return StyleViewEntry(
            widget.identifier,
            widget.address,
            style_to_json(widget.resolved_style()),
            why,
        )

    @staticmethod
    def _selector_matches(selector: Any, widget: Widget) -> bool:
        try:
            return bool(selector.matches(widget))
        except Exception:
            return False

    def _layout_entries(self, selected_id: str) -> tuple[LayoutViewEntry, ...]:
        recorder = getattr(self._tree, "layout_recorder", None)
        if recorder is not None:
            entries: list[LayoutViewEntry] = []
            for record in recorder.records[-MAX_INSPECTOR_LAYOUT_RECORDS:]:
                if record.node_id != selected_id:
                    continue
                raw = record.to_json()
                overflow = raw.get("overflow")
                overflowed = isinstance(overflow, dict) and bool(
                    overflow.get("overflow_x") or overflow.get("overflow_y")
                )
                constraint = raw.get("constraint", {})
                measured = raw.get("measured", {})
                constraint_width = _state_int(constraint, "width")
                constraint_height = _state_int(constraint, "height")
                explanation = (
                    f"arranged by {record.arranged_by} within "
                    f"{constraint_width}x{constraint_height} after measuring "
                    f"{_state_int(measured, 'width')}x"
                    f"{_state_int(measured, 'height')}"
                )
                if overflowed:
                    explanation += "; overflow handled by the container policy"
                why = LayoutWhy(
                    record.node_id,
                    constraint_width,
                    constraint_height,
                    _state_int(measured, "width"),
                    _state_int(measured, "height"),
                    str(raw.get("arranged_by", "")),
                    "overflow" if overflowed else "fit",
                    str(raw.get("source_location") or ""),
                    _nonnegative(raw.get("pass", 0), "layout pass"),
                    explanation[:MAX_INSPECTOR_SUMMARY],
                )
                entries.append(LayoutViewEntry(record.node_id, raw, why))
            if entries:
                return tuple(entries)
        widget = self._tree.find(selected_id)
        if widget is None:
            return ()
        state = widget.inspect()
        frame = state.get("frame")
        measured = state.get("measured")
        frame_width = _state_int(frame, "width") if isinstance(frame, dict) else 0
        frame_height = _state_int(frame, "height") if isinstance(frame, dict) else 0
        measured_width = _state_int(measured, "width") if isinstance(measured, dict) else 0
        measured_height = (
            _state_int(measured, "height") if isinstance(measured, dict) else 0
        )
        too_small = bool(state.get("too_small", False))
        return (
            LayoutViewEntry(
                selected_id,
                {
                    "node": selected_id,
                    "frame": deepcopy(frame),
                    "content": deepcopy(state.get("content")),
                    "measured": deepcopy(measured),
                    "tooSmall": too_small,
                    "source": "widget-inspect",
                },
                LayoutWhy(
                    selected_id,
                    frame_width,
                    frame_height,
                    measured_width,
                    measured_height,
                    "widget-inspect",
                    "too-small" if too_small else "fit",
                    "",
                    0,
                    (
                        "no settle-pass layout record is retained; the geometry "
                        f"below comes from the widget inspection state "
                        f"(frame {frame_width}x{frame_height}, measured "
                        f"{measured_width}x{measured_height})"
                    ),
                ),
            ),
        )

    def _provider_entries(
        self,
    ) -> tuple[tuple[ProviderViewEntry, ...], bool]:
        if self._providers is None:
            return (), False
        identifiers = self._providers.provider_ids
        truncated = len(identifiers) > MAX_INSPECTOR_PROVIDER_ENTRIES
        entries: list[ProviderViewEntry] = []
        now = self._application.clock.now_ms
        for identifier in identifiers[:MAX_INSPECTOR_PROVIDER_ENTRIES]:
            provider = self._providers.lookup(identifier)
            if provider is None:
                continue
            counters = provider.counters
            stale = provider.has_good_sample and (
                now - provider.last_good_timestamp_ms > 30_000
            )
            entries.append(
                ProviderViewEntry(
                    identifier,
                    provider.address,
                    provider.state.value,
                    provider.mode.value,
                    counters.samples,
                    counters.failures,
                    counters.consecutive_failures,
                    counters.restarts,
                    stale,
                )
            )
        return tuple(entries), truncated

    def _binding_entries(
        self, matcher: Any
    ) -> tuple[tuple[BindingViewEntry, ...], bool]:
        if self._bindings is None:
            return (), False
        identifiers = self._bindings.binding_ids
        truncated = len(identifiers) > MAX_INSPECTOR_BINDING_ENTRIES
        entries: list[BindingViewEntry] = []
        for identifier in identifiers[:MAX_INSPECTOR_BINDING_ENTRIES]:
            binding = self._bindings.lookup(identifier)
            if binding is None:
                continue
            declaration = binding.declaration.to_json()
            widget = self._tree.find(str(declaration.get("widget", "")))
            if matcher is not None and (
                widget is None or not self._matches(matcher, widget)
            ):
                continue
            recent = tuple(
                error.to_json() for error in binding.errors[-8:]
            )
            counters = binding.counters
            entries.append(
                BindingViewEntry(
                    identifier,
                    self._bindings.address_of(identifier),
                    binding.enabled,
                    binding.reevaluation_revision,
                    (
                        None
                        if binding.last_reevaluation_outcome is None
                        else binding.last_reevaluation_outcome.value
                    ),
                    str(declaration.get("source", "")),
                    str(declaration.get("target", "")),
                    bool(declaration.get("sensitive", False)),
                    counters.updates,
                    counters.errors,
                    recent,
                )
            )
        return tuple(entries), truncated

    def _event_entries(self) -> tuple[tuple[EventViewEntry, ...], bool]:
        raw_entries: list[Mapping[str, Any]] = []
        if self._observability is not None:
            try:
                snapshot = self._observability.trace_snapshot()
            except Exception:
                snapshot = {}
            raw = snapshot.get("entries")
            if isinstance(raw, list):
                raw_entries = [
                    item for item in raw if isinstance(item, Mapping)
                ]
        elif self._trace_buffer is not None:
            raw_entries = [
                {
                    "traceId": entry.trace_id,
                    "stage": entry.stage.value,
                    "timestampMs": entry.timestamp_ms,
                    "sequence": entry.sequence,
                    "fields": dict(entry.fields),
                }
                for entry in self._trace_buffer.entries()
            ]
        truncated = len(raw_entries) > MAX_INSPECTOR_EVENT_ENTRIES
        selected = raw_entries[-MAX_INSPECTOR_EVENT_ENTRIES:]
        entries: list[EventViewEntry] = []
        for raw in reversed(selected):
            fields = raw.get("fields")
            entries.append(
                EventViewEntry(
                    _nonnegative(raw.get("sequence", 0), "trace sequence"),
                    _nonnegative(raw.get("timestampMs", 0), "trace timestamp"),
                    str(raw.get("traceId", "")),
                    str(raw.get("stage", "")),
                    dict(fields) if isinstance(fields, dict) else {},
                )
            )
        return tuple(entries), truncated

    @staticmethod
    def _invalidation_section(snapshot: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """Accept either the RuntimeDiagnostics wrapper or the direct section."""

        nested = snapshot.get("invalidations")
        if isinstance(nested, Mapping):
            return nested
        if "history" in snapshot and "countsByClass" in snapshot:
            return snapshot
        return None

    def _invalidation_entries(
        self,
    ) -> tuple[tuple[InvalidationViewEntry, ...], bool]:
        if self._diagnostics is None:
            return (), False
        try:
            snapshot = self._diagnostics.snapshot()
        except Exception:
            return (), False
        if not isinstance(snapshot, Mapping):
            return (), False
        section = self._invalidation_section(snapshot)
        if section is None:
            return (), False
        history = section.get("history")
        if not isinstance(history, list):
            return (), False
        truncated = len(history) > MAX_INSPECTOR_INVALIDATION_ENTRIES
        entries: list[InvalidationViewEntry] = []
        for raw in reversed(history[-MAX_INSPECTOR_INVALIDATION_ENTRIES:]):
            if not isinstance(raw, Mapping):
                continue
            widget_id = raw.get("widgetId")
            call_site = raw.get("callSite")
            entries.append(
                InvalidationViewEntry(
                    _nonnegative(raw.get("sequence", 0), "invalidation sequence"),
                    str(raw.get("class", "")),
                    str(widget_id) if widget_id else None,
                    str(call_site) if call_site else None,
                )
            )
        return tuple(entries), truncated

    def _invalidation_evicted(self) -> int:
        if self._diagnostics is None:
            return 0
        try:
            snapshot = self._diagnostics.snapshot()
        except Exception:
            return 0
        if not isinstance(snapshot, Mapping):
            return 0
        section = self._invalidation_section(snapshot)
        if section is None:
            return 0
        return _nonnegative(section.get("evicted", 0), "invalidation evicted")

    # --- interactions ------------------------------------------------------

    def hit_test(self, point: Point) -> HitTestSelection:
        if not isinstance(point, Point):
            raise InspectorError("hit-test requires a Point")
        roots = self._roots(self._tree)
        result = hit_test(roots, point)
        target = result.target
        if target is None:
            return HitTestSelection(False, HIT_ORIGIN_MISS)
        overlay_ids = {root.identifier for root in self._tree.overlay_roots}
        origin = (
            HIT_ORIGIN_OVERLAY
            if getattr(target, "identifier", None) in overlay_ids
            else HIT_ORIGIN_BASE
        )
        widget_id = getattr(target, "identifier", "")
        address = getattr(target, "address", "")
        return HitTestSelection(
            True,
            origin,
            widget_id,
            address,
            tuple(
                node.identifier
                for node in result.chain[:MAX_INSPECTOR_HIT_CHAIN]
            ),
        )

    # --- session oversight (AVUI-CTL-024) ----------------------------------

    def session_oversight(self) -> InspectorSnapshot:
        records = self._oversight_records()
        sessions = self._oversight_sessions(records)
        counters = self._dispatcher_counters()
        totals: dict[str, int] = {
            "sessions": len(self._sessions.identifiers) if self._sessions else 0,
            "pendingApprovals": self._pending_approvals(),
            "activeSubscriptions": counters.active_subscriptions,
            "watchEvents": counters.watch_events,
            "consentRequired": counters.consent_required,
        }
        return InspectorSnapshot(
            INSPECTOR_SCHEMA,
            None,
            "",
            False,
            oversight_sessions=sessions,
            oversight_records=records,
            oversight_totals=totals,
            counters=self._counter_document(counters),
        )

    def _oversight_sessions(
        self, records: tuple[OversightRecord, ...]
    ) -> tuple[SessionOversightEntry, ...]:
        if self._sessions is None:
            return ()
        entries: list[SessionOversightEntry] = []
        for identifier in self._sessions.identifiers[:MAX_INSPECTOR_SESSIONS]:
            record = self._sessions.find(identifier)
            if record is None:
                continue
            pending = 0
            if self._approvals is not None:
                pending = sum(
                    1
                    for approval_id in self._approvals.identifiers
                    if (approval := self._approvals.find(approval_id)) is not None
                    and approval.request.session_id == identifier
                    and approval.verdict is None
                )
            session_records = [item for item in records if item.session_id == identifier]
            entries.append(
                SessionOversightEntry(
                    identifier,
                    record.address,
                    record.adapter.value,
                    record.state.value,
                    record.identity.name,
                    record.negotiated_versions,
                    tuple(
                        {
                            "grant": grant.identifier.value,
                            "resource": grant.qualifier,
                        }
                        for grant in record.grants
                    ),
                    pending,
                    len(session_records),
                    sum(1 for item in session_records if item.error_code is not None),
                )
            )
        return tuple(entries)

    def _pending_approvals(self) -> int:
        if self._approvals is None:
            return 0
        return sum(
            1
            for approval_id in self._approvals.identifiers
            if (approval := self._approvals.find(approval_id)) is not None
            and approval.verdict is None
        )

    def _oversight_records(self) -> tuple[OversightRecord, ...]:
        if self._audit is None:
            return ()
        entries: list[OversightRecord] = []
        for record in self._audit.tail(MAX_INSPECTOR_OVERSIGHT_RECORDS):
            entries.append(
                OversightRecord(
                    record.record_id,
                    record.timestamp,
                    record.session_id,
                    record.event,
                    record.operation,
                    record.target,
                    record.status,
                    record.error_code,
                )
            )
        return tuple(entries)

    def _dispatcher_counters(self) -> ControlDispatcherCounters:
        if self._counters_provider is None:
            return ControlDispatcherCounters()
        try:
            counters = self._counters_provider()
        except Exception:
            return ControlDispatcherCounters()
        if isinstance(counters, ControlDispatcherCounters):
            return counters
        return ControlDispatcherCounters()

    @staticmethod
    def _counter_document(counters: ControlDispatcherCounters) -> dict[str, int]:
        return {
            "accepted": counters.accepted,
            "rejected": counters.rejected,
            "completed": counters.completed,
            "failed": counters.failed,
            "activeSubscriptions": counters.active_subscriptions,
            "watchEvents": counters.watch_events,
            "watchEventsCoalesced": counters.watch_events_coalesced,
            "consentRequired": counters.consent_required,
            "consentDenied": counters.consent_denied,
            "activeCommandInvocations": counters.active_command_invocations,
            "activeParked": counters.active_parked,
        }


def inspector_summary(snapshot: InspectorSnapshot) -> str:
    """Bounded one-line summary for the inspector's inspection report."""

    return (
        f"dev-inspector {snapshot.selected_id or '-'} "
        f"[{len(snapshot.tree)} tree; {len(snapshot.bindings)} bindings; "
        f"{len(snapshot.oversight_sessions)} sessions]"
    )[:MAX_INSPECTOR_SUMMARY]


__all__ = [
    "HIT_ORIGIN_BASE",
    "HIT_ORIGIN_MISS",
    "HIT_ORIGIN_OVERLAY",
    "INSPECTOR_SCHEMA",
    "INSPECTOR_VIEWS",
    "BindingViewEntry",
    "DevInspectorModel",
    "EventViewEntry",
    "FocusViewEntry",
    "HitTestSelection",
    "InspectorError",
    "InspectorSnapshot",
    "InvalidationViewEntry",
    "LayoutViewEntry",
    "LayoutWhy",
    "OversightRecord",
    "ProviderViewEntry",
    "SessionOversightEntry",
    "StyleViewEntry",
    "StyleWhy",
    "StyleWhyStep",
    "TagViewEntry",
    "TreeNodeEntry",
    "inspector_summary",
]

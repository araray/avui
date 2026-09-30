"""Frozen capability-truth contract for ``avui.capability/v2`` (swarm B04-C0).

This module is the single machine-readable statement of what an AVUI
implementation capability profile must contain and what it may claim. It
freezes, as an additive evolution of Schema 11.3 ``avui.capability/v1``
([file 10, §11.8.3]; republished as [file 16, Schema 17.3]):

- exact protocol ``present``/``enabled``/version/compat/transport fields for
  MCP and AHP, plus the compiled/installed vs enabled vs listening/connected
  vs degraded distinctions (AVUI-CTL-008, [file 10, §11.1.1]);
- served neutral operations and grants (catalog closure, AVUI-CTL-017);
- limits (test harnesses negotiate instead of probing);
- deviations, extended with the parity fields of AVUI-TEST-036 (affected
  requirement IDs, cause class, remediation horizon);
- connection origins per protocol (AVUI-CTL-010 posture);
- the machine-readable list of optional requirement IDs the build does not
  implement, so absence is distinguishable from failure (AVUI-TEST-027,
  [file 15, §16.1.2]);
- the conformance-gating rule: a v2 profile cannot claim a protocol unless
  its conformance evidence is present (AVUI-MCP-010, AVUI-MCP-015,
  AVUI-AHP-015);
- the compatibility horizon (which profile/envelope/protocol versions the
  producer reads and speaks).

Validation contract: v2 is an additive open world — unknown members are
accepted; unknown major versions, malformed shapes, closed-vocabulary
violations, gate violations, and oversized data are rejected with a
structured ``ContractViolation`` carrying a stable dotted ``code``.

This module is deliberately stdlib-only and language-neutral: both the
Python and C++ producers converge on it, and the shared parity corpus under
``tests/capability/`` is diffed with :func:`parity_diff`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Final

PROFILE_V1: Final = "avui.capability/v1"
PROFILE_V2: Final = "avui.capability/v2"
SUPPORTED_PROFILES: Final = (PROFILE_V1, PROFILE_V2)
_PROFILE_PATTERN: Final = re.compile(r"^avui\.capability/v(\d+)$")

CONTROL_ENVELOPE: Final = "avui.control/v1"

MCP_BASELINE: Final = "2026-07-28"
MCP_COMPAT_CATALOG: Final = ("2025-11-25",)
AHP_VERSION_CATALOG: Final = ("0.8.0",)
MCP_TRANSPORT_CATALOG: Final = ("stdio", "streamable-http", "websocket")
AHP_TRANSPORT_CATALOG: Final = ("websocket", "message-port", "ipc")

# [file 10, Table 11.5] closed operation catalog, in frozen catalog order.
OPERATION_CATALOG: Final = (
    "inspect",
    "list",
    "get",
    "watch",
    "command.invoke",
    "property.set",
    "focus.set",
    "selection.apply",
    "scroll.to",
    "input.inject",
    "provider.refresh",
    "binding.update",
    "model.export",
    "snapshot.capture",
    "snapshot.restore",
    "approval.decide",
    "lifecycle.control",
    "config.reload",
)

# [file 10, Table 11.11] the fourteen scoped grants, in frozen catalog order.
GRANT_CATALOG: Final = (
    "tree.read",
    "state.read",
    "command.invoke",
    "property.write",
    "input.inject",
    "provider.exec",
    "fs.read",
    "fs.write",
    "net.access",
    "secret.reveal",
    "data.export",
    "lifecycle.control",
    "approval.manage",
    "config.reload",
)

# v1 deviation cause vocabulary (as emitted by the current producers).
DEVIATION_REASON_CATALOG: Final = (
    "platform",
    "runtime",
    "build",
    "packaging",
    "recommended",
)
# AVUI-TEST-036 cause classes ([file 15, §16.2.2]).
CAUSE_CLASS_CATALOG: Final = ("platform", "backend", "capability", "deferred-feature")
# Evidence status: a requirement either passes the shared suite or is itself
# declared as a deviation (never silently skipped).
EVIDENCE_STATUS_CATALOG: Final = ("pass", "deviation")
# Origin exposure classes (operator-visible posture, [file 10, §11.6.1]).
EXPOSURE_CATALOG: Final = ("embedded", "local", "remote")

MCP_FAMILY: Final = tuple(f"AVUI-MCP-{index:03d}" for index in range(1, 16))
AHP_FAMILY: Final = tuple(f"AVUI-AHP-{index:03d}" for index in range(1, 16))
# Optional-capability control-plane rows ([file 15, Table 16.4]): AVUI-CTL-009,
# 011, 012, 015, 016 and 017 are core-1.0 and therefore outside this universe.
CTL_OPTIONAL: Final = (
    "AVUI-CTL-001",
    "AVUI-CTL-002",
    "AVUI-CTL-008",
    "AVUI-CTL-010",
    "AVUI-CTL-013",
    "AVUI-CTL-014",
    "AVUI-CTL-018",
    "AVUI-CTL-019",
    "AVUI-CTL-020",
    "AVUI-CTL-021",
    "AVUI-CTL-022",
    "AVUI-CTL-023",
    "AVUI-CTL-024",
    "AVUI-CTL-025",
)
OPTIONAL_REQUIREMENT_UNIVERSE: Final = tuple(
    sorted(CTL_OPTIONAL + MCP_FAMILY + AHP_FAMILY)
)

_REQUIREMENT_ID: Final = re.compile(r"^AVUI-[A-Z0-9]+-[0-9]{3}$")
_REQUIREMENT_REFERENCE: Final = re.compile(r"AVUI-[A-Z0-9]+-[0-9]{3}")
_DEVIATION_ID: Final = re.compile(r"^[A-Z0-9][A-Z0-9._-]*$")

MAX_TEXT: Final = 256
MAX_DEVIATION_ID: Final = 64
MAX_DEVIATION_REASON: Final = 32
MAX_REMEDIATION_HORIZON: Final = 64
MAX_ORIGIN: Final = 128
MAX_SUITE: Final = 128
MAX_SUITE_VERSION: Final = 64
MAX_EXTENSIONS: Final = 64
MAX_DEGRADED_REASONS: Final = 16
MAX_ORIGINS: Final = 16
MAX_DEVIATIONS: Final = 128
MAX_SESSIONS: Final = 1024
MAX_SUBSCRIPTIONS_PER_SESSION: Final = 4096
MAX_TIMEOUT_MS: Final = 300_000
MIN_ENVELOPE_BYTES: Final = 1024
MAX_ENVELOPE_BYTES: Final = 16 * 1024 * 1024

_V1_ROOT_MEMBERS: Final = frozenset(
    {
        "profile",
        "implementation",
        "controlPlane",
        "protocols",
        "grants",
        "limits",
        "deviations",
    }
)
_V2_ROOT_MEMBERS: Final = _V1_ROOT_MEMBERS | {
    "unimplementedRequirements",
    "compatibilityHorizon",
}
_V1_SUBSHAPES: Final = {
    "implementation": ("name", "version", "runtime"),
    "controlPlane": ("envelopeVersions", "operations", "maxEnvelopeBytes"),
    "protocols": ("mcp", "ahp"),
    "limits": ("maxSessions", "maxSubscriptionsPerSession", "timeoutBoundsMs"),
    "limits.timeoutBoundsMs": ("min", "max"),
}
_MCP_SHAPE: Final = ("present", "baseline", "compat", "transports", "extensions")
_AHP_SHAPE: Final = ("present", "versions", "transports")
# v1 closed shape: required members plus the additive parity members the
# producers emit (the parity *gate* itself is v2-only, but v1 documents
# carrying the fields must not be shape-rejected — the frozen contract
# corpus records both spellings).
_DEVIATION_SHAPE: Final = (
    "id",
    "statement",
    "reason",
    "requirementIds",
    "causeClass",
    "remediationHorizon",
)


class ContractViolation(Exception):
    """A structured rejection of a capability-profile document."""

    def __init__(self, code: str, field: str, message: str) -> None:
        super().__init__(f"[{code}] {field}: {message}")
        self.code = code
        self.field = field
        self.message = message


@dataclass(frozen=True, slots=True)
class ParityDifference:
    """One unexplained difference between two implementation profiles."""

    field: str
    python: object
    cpp: object

    def describe(self) -> str:
        return f"{self.field}: python={self.python!r} cpp={self.cpp!r}"


def _fail(code: str, field: str, message: str) -> None:
    raise ContractViolation(code, field, message)


def _require_object(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, dict):
        _fail("shape.object", field, "must be a JSON object")
    return value


def _require_member(value: dict[str, object], field: str, key: str) -> object:
    if key not in value:
        _fail("shape.required", field, f"missing required member {key!r}")
    return value[key]


def _text(value: object, field: str, *, maximum: int = MAX_TEXT) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        _fail("type.text", field, "must be non-empty text")
    if len(value) > maximum:
        _fail("text.bounded", field, f"exceeds {maximum} characters")
    return value


def _boolean(value: object, field: str) -> bool:
    if type(value) is not bool:
        _fail("type.boolean", field, "must be a boolean")
    return value


def _integer(value: object, field: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        _fail("bounds.integer", field, f"must be an integer in [{minimum}, {maximum}]")
    return value


def _string_array(
    value: object,
    field: str,
    *,
    maximum: int,
    catalog: tuple[str, ...] | None = None,
    sorted_lexicographically: bool = False,
) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        _fail("type.string-array", field, "must be an array of strings")
    if len(value) > maximum:
        _fail("array.bounded", field, f"must contain at most {maximum} entries")
    if len(set(value)) != len(value):
        _fail("array.unique", field, "entries must be unique")
    if catalog is not None:
        unknown = [item for item in value if item not in catalog]
        if unknown:
            _fail("vocabulary.unknown", field, f"contains unknown value {unknown[0]!r}")
        positions = [catalog.index(item) for item in value]
        if positions != sorted(positions):
            _fail("array.order", field, "must follow the frozen catalog order")
    if sorted_lexicographically and value != sorted(value):
        _fail("array.order", field, "must be sorted lexicographically")
    return value


def _requirement_ids(
    value: object, field: str, *, universe: tuple[str, ...] | None, maximum: int
) -> list[str]:
    if not isinstance(value, list):
        _fail("type.string-array", field, "must be an array of requirement IDs")
    for item in value:
        if not isinstance(item, str) or _REQUIREMENT_ID.fullmatch(item) is None:
            _fail(
                "vocabulary.requirement-id",
                field,
                f"malformed requirement ID {item!r}",
            )
    if len(value) > maximum:
        _fail("array.bounded", field, f"must contain at most {maximum} entries")
    if len(set(value)) != len(value):
        _fail("array.unique", field, "requirement IDs must be unique")
    if value != sorted(value):
        _fail("array.order", field, "requirement IDs must be sorted")
    if universe is not None:
        unknown = [item for item in value if item not in universe]
        if unknown:
            _fail(
                "vocabulary.requirement-id",
                field,
                f"requirement ID outside the optional universe: {unknown[0]!r}",
            )
    return value


def _validate_identity(value: object) -> None:
    identity = _require_object(value, "implementation")
    for key in ("name", "version", "runtime"):
        _text(_require_member(identity, "implementation", key), f"implementation.{key}")


def _validate_control_plane(value: object) -> dict[str, object]:
    control = _require_object(value, "controlPlane")
    envelope_versions = _string_array(
        _require_member(control, "controlPlane", "envelopeVersions"),
        "controlPlane.envelopeVersions",
        maximum=1,
        catalog=(CONTROL_ENVELOPE,),
    )
    operations = _string_array(
        _require_member(control, "controlPlane", "operations"),
        "controlPlane.operations",
        maximum=len(OPERATION_CATALOG),
        catalog=OPERATION_CATALOG,
    )
    _integer(
        _require_member(control, "controlPlane", "maxEnvelopeBytes"),
        "controlPlane.maxEnvelopeBytes",
        minimum=MIN_ENVELOPE_BYTES,
        maximum=MAX_ENVELOPE_BYTES,
    )
    if bool(envelope_versions) != bool(operations):
        _fail(
            "gate.control-plane-pairing",
            "controlPlane",
            "envelopeVersions and operations must both be empty or both populated",
        )
    return control


def _validate_state(value: object, field: str) -> None:
    state = _require_object(value, field)
    listening = _boolean(
        _require_member(state, field, "listening"), f"{field}.listening"
    )
    connected = _integer(
        _require_member(state, field, "connectedSessions"),
        f"{field}.connectedSessions",
        minimum=0,
        maximum=MAX_SESSIONS,
    )
    degraded = _boolean(
        _require_member(state, field, "degraded"), f"{field}.degraded"
    )
    reasons = _string_array(
        _require_member(state, field, "degradedReasons"),
        f"{field}.degradedReasons",
        maximum=MAX_DEGRADED_REASONS,
        sorted_lexicographically=True,
    )
    for reason in reasons:
        _text(reason, f"{field}.degradedReasons entry")
    if not listening and connected > 0:
        _fail(
            "gate.connections-without-listening",
            f"{field}.connectedSessions",
            "connected sessions require a listening transport",
        )
    if degraded and not reasons:
        _fail(
            "gate.degraded-without-reason",
            f"{field}.degradedReasons",
            "a degraded state must name at least one reason",
        )


def _validate_conformance(value: object, field: str, family: tuple[str, ...]) -> None:
    conformance = _require_object(value, field)
    _text(
        _require_member(conformance, field, "suite"),
        f"{field}.suite",
        maximum=MAX_SUITE,
    )
    _text(
        _require_member(conformance, field, "suiteVersion"),
        f"{field}.suiteVersion",
        maximum=MAX_SUITE_VERSION,
    )
    evidence = _require_member(conformance, field, "evidence")
    if not isinstance(evidence, list):
        _fail("shape.object", f"{field}.evidence", "must be an array of objects")
    if len(evidence) > len(family):
        _fail(
            "array.bounded",
            f"{field}.evidence",
            f"must contain at most {len(family)} entries",
        )
    seen: list[str] = []
    for entry in evidence:
        item = _require_object(entry, f"{field}.evidence entry")
        requirement_id = _text(
            _require_member(item, f"{field}.evidence entry", "requirementId"),
            f"{field}.evidence.requirementId",
        )
        if _REQUIREMENT_ID.fullmatch(requirement_id) is None:
            _fail(
                "vocabulary.requirement-id",
                f"{field}.evidence.requirementId",
                f"malformed requirement ID {requirement_id!r}",
            )
        if requirement_id not in family:
            _fail(
                "vocabulary.requirement-id",
                f"{field}.evidence.requirementId",
                f"evidence outside the protocol family: {requirement_id!r}",
            )
        if requirement_id in seen:
            _fail(
                "array.unique",
                f"{field}.evidence.requirementId",
                "requirement IDs must be unique",
            )
        seen.append(requirement_id)
        status = _text(
            _require_member(item, f"{field}.evidence entry", "status"),
            f"{field}.evidence.status",
            maximum=32,
        )
        if status not in EVIDENCE_STATUS_CATALOG:
            _fail(
                "vocabulary.unknown",
                f"{field}.evidence.status",
                f"contains unknown value {status!r}",
            )
    if seen != sorted(seen):
        _fail("array.order", f"{field}.evidence", "must be sorted by requirement ID")
    missing = [requirement for requirement in family if requirement not in seen]
    if missing:
        _fail(
            "gate.conformance-coverage",
            f"{field}.evidence",
            f"conformance evidence must cover the full protocol family; "
            f"missing {missing[0]!r}",
        )


def _validate_origins(value: object, field: str, transports: list[str]) -> None:
    origins = _require_object(value, field)
    entries = _require_member(origins, field, "accepted")
    if not isinstance(entries, list):
        _fail("shape.object", f"{field}.accepted", "must be an array of objects")
    if len(entries) > MAX_ORIGINS:
        _fail(
            "array.bounded",
            f"{field}.accepted",
            f"must contain at most {MAX_ORIGINS} entries",
        )
    keys: list[tuple[str, str]] = []
    for entry in entries:
        item = _require_object(entry, f"{field}.accepted entry")
        transport = _text(
            _require_member(item, f"{field}.accepted entry", "transport"),
            f"{field}.accepted.transport",
            maximum=32,
        )
        origin = _text(
            _require_member(item, f"{field}.accepted entry", "origin"),
            f"{field}.accepted.origin",
            maximum=MAX_ORIGIN,
        )
        exposure = _text(
            _require_member(item, f"{field}.accepted entry", "exposure"),
            f"{field}.accepted.exposure",
            maximum=16,
        )
        if exposure not in EXPOSURE_CATALOG:
            _fail(
                "vocabulary.unknown",
                f"{field}.accepted.exposure",
                f"contains unknown value {exposure!r}",
            )
        if transport not in transports:
            _fail(
                "gate.origins-transport",
                f"{field}.accepted.transport",
                f"origin transport {transport!r} is not an advertised transport",
            )
        keys.append((transport, origin))
    if keys != sorted(keys):
        _fail(
            "array.order",
            f"{field}.accepted",
            "must be sorted by (transport, origin)",
        )
    if len(set(keys)) != len(keys):
        _fail(
            "array.unique",
            f"{field}.accepted",
            "(transport, origin) pairs must be unique",
        )


def _validate_mcp_facilities(protocol: dict[str, object], field: str) -> None:
    baseline = _require_member(protocol, field, "baseline")
    if baseline is not None:
        _text(baseline, f"{field}.baseline", maximum=32)
    _string_array(
        _require_member(protocol, field, "compat"),
        f"{field}.compat",
        maximum=1,
        catalog=MCP_COMPAT_CATALOG,
    )
    _string_array(
        _require_member(protocol, field, "extensions"),
        f"{field}.extensions",
        maximum=MAX_EXTENSIONS,
        sorted_lexicographically=True,
    )


def _validate_ahp_facilities(protocol: dict[str, object], field: str) -> None:
    _string_array(
        _require_member(protocol, field, "versions"),
        f"{field}.versions",
        maximum=1,
        catalog=AHP_VERSION_CATALOG,
    )


def _validate_protocol(
    value: object,
    field: str,
    *,
    family: tuple[str, ...],
    transports_catalog: tuple[str, ...],
    is_mcp: bool,
) -> bool:
    protocol = _require_object(value, field)
    present = _boolean(_require_member(protocol, field, "present"), f"{field}.present")
    if is_mcp:
        _validate_mcp_facilities(protocol, field)
    else:
        _validate_ahp_facilities(protocol, field)
    transports = _string_array(
        _require_member(protocol, field, "transports"),
        f"{field}.transports",
        maximum=len(transports_catalog),
        catalog=transports_catalog,
    )

    enabled: bool = False
    if "enabled" in protocol:
        enabled = _boolean(protocol["enabled"], f"{field}.enabled")
    if "state" in protocol:
        state_value = protocol["state"]
        _validate_state(state_value, f"{field}.state")
        listening = (
            state_value.get("listening") if isinstance(state_value, dict) else None
        )
        if enabled is False and listening is True:
            _fail(
                "gate.listening-without-enabled",
                f"{field}.state.listening",
                "a listening adapter must be enabled (AVUI-CTL-008)",
            )
    if "origins" in protocol:
        _validate_origins(protocol["origins"], f"{field}.origins", transports)
    conformance_present = "conformance" in protocol
    if conformance_present:
        _validate_conformance(protocol["conformance"], f"{field}.conformance", family)

    if enabled and not present:
        _fail(
            "gate.enabled-without-present",
            f"{field}.enabled",
            "an uncompiled adapter cannot be enabled (AVUI-CTL-008)",
        )
    if present:
        if is_mcp:
            baseline = protocol["baseline"]
            if baseline != MCP_BASELINE or not transports:
                _fail(
                    "gate.present-adapter-facilities",
                    field,
                    "a present MCP adapter requires baseline 2026-07-28 and a "
                    "transport",
                )
        else:
            versions = protocol["versions"]
            if (
                not isinstance(versions, list)
                or AHP_VERSION_CATALOG[0] not in versions
                or not transports
            ):
                _fail(
                    "gate.present-adapter-facilities",
                    field,
                    "a present AHP adapter requires version 0.8.0 and a transport",
                )
    else:
        advertised = (
            protocol.get("baseline") is not None
            or bool(protocol.get("compat"))
            or bool(transports)
            or bool(protocol.get("extensions"))
            or enabled
            or "state" in protocol
            or "origins" in protocol
            or conformance_present
        )
        if advertised:
            _fail(
                "gate.absent-adapter-advertises",
                field,
                "an absent adapter cannot advertise protocol facilities",
            )
    return present


def _validate_unimplemented(
    value: object, mcp_present: bool, ahp_present: bool
) -> None:
    listed = _requirement_ids(
        value,
        "unimplementedRequirements",
        universe=OPTIONAL_REQUIREMENT_UNIVERSE,
        maximum=len(OPTIONAL_REQUIREMENT_UNIVERSE),
    )
    listed_set = set(listed)
    for present, family in (
        (mcp_present, MCP_FAMILY),
        (ahp_present, AHP_FAMILY),
    ):
        overlap = sorted(listed_set & set(family))
        if present and overlap:
            _fail(
                "gate.unimplemented-overlap",
                "unimplementedRequirements",
                f"a present adapter contradicts declaring {overlap[0]} unimplemented",
            )
        if not present:
            missing = [
                requirement
                for requirement in family
                if requirement not in listed_set
            ]
            if missing:
                _fail(
                    "gate.unimplemented-family",
                    "unimplementedRequirements",
                    f"an absent adapter must declare its family unimplemented; "
                    f"missing {missing[0]}",
                )


def _validate_deviation(value: object, *, parity_fields: bool) -> None:
    deviation = _require_object(value, "deviations entry")
    identifier = _text(
        _require_member(deviation, "deviations entry", "id"),
        "deviation.id",
        maximum=MAX_DEVIATION_ID,
    )
    if _DEVIATION_ID.fullmatch(identifier) is None:
        _fail("vocabulary.deviation-id", "deviation.id", "has an invalid spelling")
    statement = _text(
        _require_member(deviation, "deviations entry", "statement"),
        "deviation.statement",
    )
    reason = _text(
        _require_member(deviation, "deviations entry", "reason"),
        "deviation.reason",
        maximum=MAX_DEVIATION_REASON,
    )
    if reason not in DEVIATION_REASON_CATALOG:
        _fail(
            "vocabulary.unknown",
            "deviation.reason",
            f"contains unknown value {reason!r}",
        )

    requirement_ids: list[str] = []
    if "requirementIds" in deviation:
        requirement_ids = _requirement_ids(
            deviation["requirementIds"],
            "deviation.requirementIds",
            universe=None,
            maximum=64,
        )
    cause_class = deviation.get("causeClass")
    if cause_class is not None and (
        not isinstance(cause_class, str) or cause_class not in CAUSE_CLASS_CATALOG
    ):
        _fail(
            "vocabulary.unknown",
            "deviation.causeClass",
            f"contains unknown value {cause_class!r}",
        )
    horizon = deviation.get("remediationHorizon")
    if horizon is not None:
        _text(horizon, "deviation.remediationHorizon", maximum=MAX_REMEDIATION_HORIZON)

    referenced = sorted(set(_REQUIREMENT_REFERENCE.findall(statement)))
    if referenced and parity_fields:
        if cause_class is None or horizon is None or not requirement_ids:
            _fail(
                "gate.deviation-parity-fields",
                "deviations entry",
                "a deviation naming a requirement (AVUI-TEST-036) must declare "
                "requirementIds, causeClass, and remediationHorizon",
            )
        unlisted = [item for item in referenced if item not in requirement_ids]
        if unlisted:
            _fail(
                "gate.deviation-parity-fields",
                "deviation.requirementIds",
                f"referenced requirement {unlisted[0]!r} is missing from "
                "requirementIds",
            )


def _validate_deviations(value: object, *, parity_fields: bool) -> None:
    if not isinstance(value, list):
        _fail("shape.object", "deviations", "must be an array of objects")
    if len(value) > MAX_DEVIATIONS:
        _fail(
            "array.bounded",
            "deviations",
            f"must contain at most {MAX_DEVIATIONS} entries",
        )
    identifiers: list[str] = []
    for entry in value:
        _validate_deviation(entry, parity_fields=parity_fields)
        assert isinstance(entry, dict)
        identifiers.append(str(entry["id"]))
    if identifiers != sorted(identifiers):
        _fail("array.order", "deviations", "must be sorted by deviation id")
    if len(set(identifiers)) != len(identifiers):
        _fail("array.unique", "deviations", "deviation identifiers must be unique")


def _validate_grants_and_gates(
    grants: list[str], operations: list[str], mcp_present: bool, ahp_present: bool
) -> None:
    if not operations and grants:
        _fail(
            "gate.grants-without-operations",
            "grants",
            "a build serving no control operations cannot enforce control grants",
        )
    if (mcp_present or ahp_present) and not operations:
        _fail(
            "gate.protocol-without-control-plane",
            "protocols",
            "a present protocol adapter requires a served control plane",
        )


def _validate_compatibility_horizon(value: object, profile: str) -> None:
    horizon = _require_object(value, "compatibilityHorizon")
    profile_versions = _string_array(
        _require_member(horizon, "compatibilityHorizon", "profileVersions"),
        "compatibilityHorizon.profileVersions",
        maximum=len(SUPPORTED_PROFILES),
        sorted_lexicographically=True,
    )
    for entry in profile_versions:
        if _PROFILE_PATTERN.fullmatch(entry) is None:
            _fail(
                "vocabulary.unknown",
                "compatibilityHorizon.profileVersions",
                f"not a capability-profile version: {entry!r}",
            )
    if profile not in profile_versions:
        _fail(
            "gate.compatibility-horizon",
            "compatibilityHorizon.profileVersions",
            "the document's own profile must be inside its declared horizon",
        )
    _string_array(
        _require_member(horizon, "compatibilityHorizon", "controlEnvelopes"),
        "compatibilityHorizon.controlEnvelopes",
        maximum=1,
        catalog=(CONTROL_ENVELOPE,),
    )
    if "mcp" in horizon:
        mcp_horizon = _require_object(horizon["mcp"], "compatibilityHorizon.mcp")
        _text(
            _require_member(mcp_horizon, "compatibilityHorizon.mcp", "baseline"),
            "compatibilityHorizon.mcp.baseline",
            maximum=32,
        )
        _string_array(
            _require_member(mcp_horizon, "compatibilityHorizon.mcp", "compat"),
            "compatibilityHorizon.mcp.compat",
            maximum=1,
            catalog=MCP_COMPAT_CATALOG,
        )
    if "ahp" in horizon:
        ahp_horizon = _require_object(horizon["ahp"], "compatibilityHorizon.ahp")
        _string_array(
            _require_member(ahp_horizon, "compatibilityHorizon.ahp", "versions"),
            "compatibilityHorizon.ahp.versions",
            maximum=1,
            catalog=AHP_VERSION_CATALOG,
        )


def _validate_closed_shape(
    value: dict[str, object], field: str, keys: tuple[str, ...]
) -> None:
    unknown = sorted(set(value) - set(keys))
    if unknown:
        _fail(
            "shape.unknown",
            field,
            f"v1 documents are closed-world; unknown member {unknown[0]!r}",
        )


def validate_document(document: object) -> dict[str, object]:
    """Validate a capability-profile document against the frozen contract.

    Accepts both supported dialects. ``avui.capability/v1`` documents are
    validated under the closed producer rules (exact members, no extras).
    ``avui.capability/v2`` documents additionally require the AVUI-TEST-027
    unimplemented-requirement list, accept the additive members (``enabled``,
    ``state``, ``origins``, ``conformance``, ``compatibilityHorizon``, extra
    deviation fields, and any future unknown member), and are subject to the
    conformance-gating and compatibility rules.
    """

    root = _require_object(document, "profile")
    profile_value = _require_member(root, "profile", "profile")
    if not isinstance(profile_value, str):
        _fail("type.text", "profile", "must be text")
    match = _PROFILE_PATTERN.fullmatch(profile_value)
    if profile_value not in SUPPORTED_PROFILES:
        _fail(
            "profile.major-unknown"
            if match is not None
            else "profile.identifier",
            "profile",
            f"unsupported profile identifier {profile_value!r}",
        )
    is_v2 = profile_value == PROFILE_V2

    required = sorted(_V2_ROOT_MEMBERS if is_v2 else _V1_ROOT_MEMBERS)
    for key in required:
        if key not in root:
            _fail("shape.required", "profile", f"missing required member {key!r}")
    if not is_v2:
        unknown = sorted(set(root) - _V1_ROOT_MEMBERS)
        if unknown:
            _fail(
                "shape.unknown",
                "profile",
                f"v1 documents are closed-world; unknown member {unknown[0]!r}",
            )

    identity = _require_object(
        _require_member(root, "profile", "implementation"), "implementation"
    )
    if not is_v2:
        _validate_closed_shape(
            identity, "implementation", _V1_SUBSHAPES["implementation"]
        )
    _validate_identity(identity)

    control = _require_object(
        _require_member(root, "profile", "controlPlane"), "controlPlane"
    )
    if not is_v2:
        _validate_closed_shape(
            control, "controlPlane", _V1_SUBSHAPES["controlPlane"]
        )
    _validate_control_plane(control)

    protocols = _require_object(
        _require_member(root, "profile", "protocols"), "protocols"
    )
    if not is_v2:
        _validate_closed_shape(protocols, "protocols", _V1_SUBSHAPES["protocols"])
    mcp_value = _require_member(protocols, "protocols", "mcp")
    ahp_value = _require_member(protocols, "protocols", "ahp")
    mcp = _require_object(mcp_value, "protocols.mcp")
    ahp = _require_object(ahp_value, "protocols.ahp")
    if not is_v2:
        _validate_closed_shape(mcp, "protocols.mcp", _MCP_SHAPE)
        _validate_closed_shape(ahp, "protocols.ahp", _AHP_SHAPE)
    mcp_present = _validate_protocol(
        mcp_value,
        "protocols.mcp",
        family=MCP_FAMILY,
        transports_catalog=MCP_TRANSPORT_CATALOG,
        is_mcp=True,
    )
    ahp_present = _validate_protocol(
        ahp_value,
        "protocols.ahp",
        family=AHP_FAMILY,
        transports_catalog=AHP_TRANSPORT_CATALOG,
        is_mcp=False,
    )
    if is_v2:
        # Conformance gating (AVUI-MCP-010, AVUI-MCP-015, AVUI-AHP-015): a v2
        # profile cannot claim a protocol without its full evidence set.
        for name, protocol_value, _family in (
            ("mcp", mcp_value, MCP_FAMILY),
            ("ahp", ahp_value, AHP_FAMILY),
        ):
            protocol = _require_object(protocol_value, f"protocols.{name}")
            if protocol.get("present") is True and "conformance" not in protocol:
                _fail(
                    "gate.conformance-evidence",
                    f"protocols.{name}.conformance",
                    "a present protocol requires full conformance evidence "
                    "(AVUI-MCP-010, AVUI-MCP-015, AVUI-AHP-015)",
                )

    grants = _string_array(
        _require_member(root, "profile", "grants"),
        "grants",
        maximum=len(GRANT_CATALOG),
        catalog=GRANT_CATALOG,
    )
    operations = control["operations"]
    assert isinstance(operations, list)
    _validate_grants_and_gates(grants, operations, mcp_present, ahp_present)

    limits = _require_object(_require_member(root, "profile", "limits"), "limits")
    if not is_v2:
        _validate_closed_shape(limits, "limits", _V1_SUBSHAPES["limits"])
    _integer(
        _require_member(limits, "limits", "maxSessions"),
        "limits.maxSessions",
        minimum=0,
        maximum=MAX_SESSIONS,
    )
    _integer(
        _require_member(limits, "limits", "maxSubscriptionsPerSession"),
        "limits.maxSubscriptionsPerSession",
        minimum=0,
        maximum=MAX_SUBSCRIPTIONS_PER_SESSION,
    )
    timeout = _require_object(
        _require_member(limits, "limits", "timeoutBoundsMs"), "limits.timeoutBoundsMs"
    )
    if not is_v2:
        _validate_closed_shape(
            timeout, "limits.timeoutBoundsMs", _V1_SUBSHAPES["limits.timeoutBoundsMs"]
        )
    minimum = _integer(
        _require_member(timeout, "limits.timeoutBoundsMs", "min"),
        "limits.timeoutBoundsMs.min",
        minimum=1,
        maximum=MAX_TIMEOUT_MS,
    )
    maximum = _integer(
        _require_member(timeout, "limits.timeoutBoundsMs", "max"),
        "limits.timeoutBoundsMs.max",
        minimum=1,
        maximum=MAX_TIMEOUT_MS,
    )
    if minimum > maximum:
        _fail("bounds.integer", "limits.timeoutBoundsMs", "min cannot exceed max")

    deviations = _require_member(root, "profile", "deviations")
    if not is_v2 and isinstance(deviations, list):
        for entry in deviations:
            if isinstance(entry, dict):
                _validate_closed_shape(entry, "deviation", _DEVIATION_SHAPE)
    _validate_deviations(deviations, parity_fields=is_v2)

    if is_v2:
        _validate_unimplemented(
            _require_member(root, "profile", "unimplementedRequirements"),
            mcp_present,
            ahp_present,
        )
        if "compatibilityHorizon" in root:
            _validate_compatibility_horizon(root["compatibilityHorizon"], profile_value)
    return root


def validate_json(payload: str) -> dict[str, object]:
    """Parse and validate a serialized profile, with structured JSON errors."""

    try:
        document = json.loads(payload)
    except (TypeError, ValueError) as error:
        raise ContractViolation(
            "json.invalid", "profile", f"profile is not valid JSON: {error}"
        ) from error
    return validate_document(document)


def canonical_serialization(document: object) -> str:
    """Canonical JSON: validated document, sorted keys, compact separators.

    Array order is part of the contract (frozen catalog order for
    closed-vocabulary arrays, lexicographic order for open arrays), so the
    canonical serialization of a valid document is deterministic.
    """

    validate_document(document)
    return json.dumps(
        document, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )


def unimplemented_for_profile(
    *, mcp_present: bool, ahp_present: bool
) -> list[str]:
    """The AVUI-TEST-027 list implied by an adapter compilation posture."""

    unimplemented: list[str] = []
    if not mcp_present:
        unimplemented.extend(MCP_FAMILY)
    if not ahp_present:
        unimplemented.extend(AHP_FAMILY)
    return sorted(unimplemented)


def upgrade_v1_to_v2(document: object) -> dict[str, object]:
    """Lift a v1 profile to the additive v2 contract.

    The lift is truth-preserving: it enables nothing that was not compiled
    (``enabled: false`` for every adapter a v1 document carries, since v1
    cannot express enablement), derives the AVUI-TEST-027 unimplemented list
    from the absent protocol families, and states the compatibility horizon.
    A v1 document that claims a present protocol cannot be lifted, because v1
    cannot carry the conformance evidence v2 requires (conformance gating).
    """

    v1 = validate_document(document)
    assert v1["profile"] == PROFILE_V1
    protocols = v1["protocols"]
    assert isinstance(protocols, dict)
    mcp = protocols["mcp"]
    ahp = protocols["ahp"]
    assert isinstance(mcp, dict) and isinstance(ahp, dict)
    for name, protocol in (("mcp", mcp), ("ahp", ahp)):
        if protocol.get("present") is True:
            _fail(
                "gate.conformance-evidence",
                f"protocols.{name}.conformance",
                "a v1 profile claiming a present protocol cannot be lifted: v1 "
                "cannot carry the conformance evidence v2 requires "
                "(AVUI-MCP-010, AVUI-MCP-015, AVUI-AHP-015)",
            )
    upgraded = dict(v1)
    upgraded["profile"] = PROFILE_V2
    upgraded["protocols"] = {
        "mcp": {**mcp, "enabled": False},
        "ahp": {**ahp, "enabled": False},
    }
    upgraded["unimplementedRequirements"] = unimplemented_for_profile(
        mcp_present=False, ahp_present=False
    )
    upgraded["compatibilityHorizon"] = {
        "profileVersions": [PROFILE_V1, PROFILE_V2],
        "controlEnvelopes": [CONTROL_ENVELOPE],
    }
    validate_document(upgraded)
    return upgraded


def _normalize_for_parity(document: dict[str, object]) -> dict[str, object]:
    """Drop identity and deviations, which may differ by design."""

    return {
        key: value
        for key, value in document.items()
        if key not in {"implementation", "deviations"}
    }


def _deviation_covers(document: dict[str, object], family: tuple[str, ...]) -> bool:
    deviations = document.get("deviations", [])
    if not isinstance(deviations, list):
        return False
    for deviation in deviations:
        if not isinstance(deviation, dict):
            continue
        listed = deviation.get("requirementIds")
        if isinstance(listed, list) and any(item in family for item in listed):
            return True
    return False


def _diff_nested(prefix: str, left: object, right: object) -> list[ParityDifference]:
    if isinstance(left, dict) and isinstance(right, dict):
        differences: list[ParityDifference] = []
        for key in sorted(set(left) | set(right)):
            if left.get(key) != right.get(key):
                differences.extend(
                    _diff_nested(f"{prefix}.{key}", left.get(key), right.get(key))
                )
        return differences
    return [ParityDifference(prefix, left, right)]


def parity_diff(
    python_document: dict[str, object], cpp_document: dict[str, object]
) -> list[ParityDifference]:
    """Diff two validated profiles for the AVUI-TEST-035/036 parity gate.

    Identity (``implementation``) always differs between realizations and is
    excluded. ``deviations`` are the declared-difference channel and are
    excluded. Any remaining difference touching a protocol family or the
    unimplemented-requirement list is admissible only when the diverging
    document declares a deviation naming a requirement of the affected
    family; everything else is an unexplained (reportable) divide.
    """

    validate_document(python_document)
    validate_document(cpp_document)
    left = _normalize_for_parity(python_document)
    right = _normalize_for_parity(cpp_document)
    differences: list[ParityDifference] = []
    for field in sorted(set(left) | set(right)):
        left_value = left.get(field)
        right_value = right.get(field)
        if left_value == right_value:
            continue
        if field == "protocols":
            if isinstance(left_value, dict) and isinstance(right_value, dict):
                for protocol_name, protocol_family in (
                    ("mcp", MCP_FAMILY),
                    ("ahp", AHP_FAMILY),
                ):
                    left_protocol = left_value.get(protocol_name)
                    right_protocol = right_value.get(protocol_name)
                    if left_protocol == right_protocol:
                        continue
                    covered = _deviation_covers(
                        cpp_document, protocol_family
                    ) or _deviation_covers(python_document, protocol_family)
                    if not covered:
                        differences.extend(
                            _diff_nested(
                                f"protocols.{protocol_name}",
                                left_protocol,
                                right_protocol,
                            )
                        )
                continue
            differences.append(ParityDifference(field, left_value, right_value))
            continue
        family: tuple[str, ...] | None = None
        if field == "unimplementedRequirements":
            family = MCP_FAMILY + AHP_FAMILY
        if family is not None and (
            _deviation_covers(cpp_document, family)
            or _deviation_covers(python_document, family)
        ):
            continue
        differences.append(ParityDifference(field, left_value, right_value))
    return differences

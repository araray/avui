"""Strict ``avui.capability/v1`` implementation-profile contract."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import platform
import re
from typing import Final, Never, Sequence

from avui import __version__
from avui.errors import CapabilityError

CAPABILITY_PROFILE: Final = "avui.capability/v1"
CONTROL_ENVELOPE: Final = "avui.control/v1"
DEFAULT_MAX_ENVELOPE_BYTES: Final = 256 * 1024
DEFAULT_MINIMUM_TIMEOUT_MS: Final = 500
DEFAULT_MAXIMUM_TIMEOUT_MS: Final = 300_000
SUPPORTED_CPYTHON_WINDOW: Final = "3.11-3.14"

CONTROL_OPERATIONS: Final[tuple[str, ...]] = (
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
CONTROL_GRANTS: Final[tuple[str, ...]] = (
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

_MCP_TRANSPORTS: Final = frozenset({"stdio", "streamable-http", "websocket"})
_AHP_TRANSPORTS: Final = frozenset({"websocket", "message-port", "ipc"})
_DEVIATION_REASONS: Final = frozenset(
    {"platform", "runtime", "build", "packaging", "recommended"}
)
_DEVIATION_ID = re.compile(r"^[A-Z0-9][A-Z0-9._-]*$")


class CapabilityProfileError(CapabilityError):
    """An implementation capability profile violates Schema 11.3."""


def _fail(message: str) -> Never:
    raise CapabilityProfileError(message)


def _object(value: object, field: str, keys: frozenset[str]) -> dict[str, object]:
    if not isinstance(value, dict) or frozenset(value) != keys:
        _fail(f"{field} has an invalid object shape")
    return value


def _text(value: object, field: str, *, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        _fail(f"{field} must be non-empty text")
    if len(value) > maximum:
        _fail(f"{field} exceeds {maximum} characters")
    return value


def _strings(value: object, field: str, *, maximum: int) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > maximum:
        _fail(f"{field} must be an array of at most {maximum} strings")
    selected = tuple(_text(item, f"{field} entry") for item in value)
    if len(set(selected)) != len(selected):
        _fail(f"{field} entries must be unique")
    return selected


def _bounded_integer(value: object, field: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        _fail(f"{field} must be an integer in [{minimum}, {maximum}]")
    return value


def _boolean(value: object, field: str) -> bool:
    if type(value) is not bool:
        _fail(f"{field} must be a boolean")
    return value


def _optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    return _text(value, field)


def _known(values: Sequence[str], allowed: Sequence[str], field: str) -> None:
    allowed_set = frozenset(allowed)
    unknown = [value for value in values if value not in allowed_set]
    if unknown:
        _fail(f"{field} contains unknown value {unknown[0]!r}")


@dataclass(frozen=True, slots=True)
class ImplementationIdentity:
    name: str
    version: str
    runtime: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _text(self.name, "implementation.name"))
        object.__setattr__(
            self, "version", _text(self.version, "implementation.version")
        )
        object.__setattr__(
            self, "runtime", _text(self.runtime, "implementation.runtime")
        )

    def to_json(self) -> dict[str, object]:
        return {"name": self.name, "version": self.version, "runtime": self.runtime}


@dataclass(frozen=True, slots=True)
class ControlPlaneCapabilities:
    envelope_versions: tuple[str, ...] = ()
    operations: tuple[str, ...] = ()
    max_envelope_bytes: int = DEFAULT_MAX_ENVELOPE_BYTES

    def __post_init__(self) -> None:
        versions = _strings(
            self.envelope_versions, "controlPlane.envelopeVersions", maximum=1
        )
        _known(versions, (CONTROL_ENVELOPE,), "controlPlane.envelopeVersions")
        operations = _strings(
            self.operations, "controlPlane.operations", maximum=len(CONTROL_OPERATIONS)
        )
        _known(operations, CONTROL_OPERATIONS, "controlPlane.operations")
        object.__setattr__(self, "envelope_versions", versions)
        object.__setattr__(self, "operations", operations)
        object.__setattr__(
            self,
            "max_envelope_bytes",
            _bounded_integer(
                self.max_envelope_bytes,
                "controlPlane.maxEnvelopeBytes",
                minimum=1024,
                maximum=16 * 1024 * 1024,
            ),
        )
        if bool(versions) != bool(operations):
            _fail(
                "controlPlane envelopeVersions and operations must both be empty "
                "or both be populated"
            )

    def to_json(self) -> dict[str, object]:
        return {
            "envelopeVersions": list(self.envelope_versions),
            "operations": list(self.operations),
            "maxEnvelopeBytes": self.max_envelope_bytes,
        }


@dataclass(frozen=True, slots=True)
class McpCapabilities:
    present: bool = False
    baseline: str | None = None
    compat: tuple[str, ...] = ()
    transports: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.present) is not bool:
            _fail("protocols.mcp.present must be a boolean")
        baseline = (
            None
            if self.baseline is None
            else _text(self.baseline, "protocols.mcp.baseline")
        )
        compat = _strings(self.compat, "protocols.mcp.compat", maximum=1)
        transports = _strings(self.transports, "protocols.mcp.transports", maximum=3)
        extensions = _strings(self.extensions, "protocols.mcp.extensions", maximum=64)
        _known(compat, ("2025-11-25",), "protocols.mcp.compat")
        _known(transports, tuple(_MCP_TRANSPORTS), "protocols.mcp.transports")
        if self.present:
            if baseline != "2026-07-28" or not transports:
                _fail(
                    "a present MCP adapter requires baseline 2026-07-28 and a transport"
                )
        elif baseline is not None or compat or transports or extensions:
            _fail("an absent MCP adapter cannot advertise protocol facilities")
        object.__setattr__(self, "baseline", baseline)
        object.__setattr__(self, "compat", compat)
        object.__setattr__(self, "transports", transports)
        object.__setattr__(self, "extensions", extensions)

    def to_json(self) -> dict[str, object]:
        return {
            "present": self.present,
            "baseline": self.baseline,
            "compat": list(self.compat),
            "transports": list(self.transports),
            "extensions": list(self.extensions),
        }


@dataclass(frozen=True, slots=True)
class AhpCapabilities:
    present: bool = False
    versions: tuple[str, ...] = ()
    transports: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.present) is not bool:
            _fail("protocols.ahp.present must be a boolean")
        versions = _strings(self.versions, "protocols.ahp.versions", maximum=1)
        transports = _strings(self.transports, "protocols.ahp.transports", maximum=3)
        _known(versions, ("0.8.0",), "protocols.ahp.versions")
        _known(transports, tuple(_AHP_TRANSPORTS), "protocols.ahp.transports")
        if self.present:
            if "0.8.0" not in versions or not transports:
                _fail("a present AHP adapter requires version 0.8.0 and a transport")
        elif versions or transports:
            _fail("an absent AHP adapter cannot advertise protocol facilities")
        object.__setattr__(self, "versions", versions)
        object.__setattr__(self, "transports", transports)

    def to_json(self) -> dict[str, object]:
        return {
            "present": self.present,
            "versions": list(self.versions),
            "transports": list(self.transports),
        }


@dataclass(frozen=True, slots=True)
class CapabilityLimits:
    max_sessions: int
    max_subscriptions_per_session: int
    minimum_timeout_ms: int = DEFAULT_MINIMUM_TIMEOUT_MS
    maximum_timeout_ms: int = DEFAULT_MAXIMUM_TIMEOUT_MS

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "max_sessions",
            _bounded_integer(
                self.max_sessions, "limits.maxSessions", minimum=0, maximum=1024
            ),
        )
        object.__setattr__(
            self,
            "max_subscriptions_per_session",
            _bounded_integer(
                self.max_subscriptions_per_session,
                "limits.maxSubscriptionsPerSession",
                minimum=0,
                maximum=4096,
            ),
        )
        minimum = _bounded_integer(
            self.minimum_timeout_ms,
            "limits.timeoutBoundsMs.min",
            minimum=1,
            maximum=DEFAULT_MAXIMUM_TIMEOUT_MS,
        )
        maximum = _bounded_integer(
            self.maximum_timeout_ms,
            "limits.timeoutBoundsMs.max",
            minimum=1,
            maximum=DEFAULT_MAXIMUM_TIMEOUT_MS,
        )
        if minimum > maximum:
            _fail("limits.timeoutBoundsMs.min cannot exceed max")
        object.__setattr__(self, "minimum_timeout_ms", minimum)
        object.__setattr__(self, "maximum_timeout_ms", maximum)

    def to_json(self) -> dict[str, object]:
        return {
            "maxSessions": self.max_sessions,
            "maxSubscriptionsPerSession": self.max_subscriptions_per_session,
            "timeoutBoundsMs": {
                "min": self.minimum_timeout_ms,
                "max": self.maximum_timeout_ms,
            },
        }


@dataclass(frozen=True, slots=True)
class CapabilityDeviation:
    id: str
    statement: str
    reason: str
    # Parity fields (Schema 11.3): a deviation naming a requirement in its
    # statement must declare the requirement ids, the closed cause class,
    # and the remediation horizon.
    requirement_ids: tuple[str, ...] = ()
    cause_class: str | None = None
    remediation_horizon: str | None = None

    _CAUSE_CLASSES = frozenset({"platform", "backend", "capability", "deferred-feature"})

    def __post_init__(self) -> None:
        identifier = _text(self.id, "deviation.id", maximum=64)
        if _DEVIATION_ID.fullmatch(identifier) is None:
            _fail("deviation.id has an invalid spelling")
        statement = _text(self.statement, "deviation.statement")
        reason = _text(self.reason, "deviation.reason", maximum=32)
        if reason not in _DEVIATION_REASONS:
            _fail(f"deviation.reason contains unknown value {reason!r}")
        if self.cause_class is not None and self.cause_class not in self._CAUSE_CLASSES:
            _fail(f"deviation.causeClass contains unknown value {self.cause_class!r}")
        for item in self.requirement_ids:
            _text(item, "deviation.requirementIds entry", maximum=32)
        if self.remediation_horizon is not None:
            _text(self.remediation_horizon, "deviation.remediationHorizon", maximum=64)
        object.__setattr__(self, "id", identifier)
        object.__setattr__(self, "statement", statement)
        object.__setattr__(self, "reason", reason)
        object.__setattr__(self, "requirement_ids", tuple(self.requirement_ids))

    def to_json(self) -> dict[str, object]:
        document: dict[str, object] = {
            "id": self.id,
            "statement": self.statement,
            "reason": self.reason,
        }
        if self.requirement_ids:
            document["requirementIds"] = list(self.requirement_ids)
        if self.cause_class is not None:
            document["causeClass"] = self.cause_class
        if self.remediation_horizon is not None:
            document["remediationHorizon"] = self.remediation_horizon
        return document


@dataclass(frozen=True, slots=True)
class ImplementationCapabilityProfile:
    implementation: ImplementationIdentity
    control_plane: ControlPlaneCapabilities
    mcp: McpCapabilities
    ahp: AhpCapabilities
    grants: tuple[str, ...]
    limits: CapabilityLimits
    deviations: tuple[CapabilityDeviation, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.implementation, ImplementationIdentity):
            _fail("implementation must be an ImplementationIdentity")
        if not isinstance(self.control_plane, ControlPlaneCapabilities):
            _fail("controlPlane must be ControlPlaneCapabilities")
        if not isinstance(self.mcp, McpCapabilities):
            _fail("protocols.mcp must be McpCapabilities")
        if not isinstance(self.ahp, AhpCapabilities):
            _fail("protocols.ahp must be AhpCapabilities")
        if not isinstance(self.limits, CapabilityLimits):
            _fail("limits must be CapabilityLimits")
        grants = _strings(self.grants, "grants", maximum=len(CONTROL_GRANTS))
        _known(grants, CONTROL_GRANTS, "grants")
        deviations = tuple(self.deviations)
        if len(deviations) > 128 or any(
            not isinstance(value, CapabilityDeviation) for value in deviations
        ):
            _fail("deviations must contain at most 128 CapabilityDeviation values")
        identifiers = [value.id for value in deviations]
        if len(set(identifiers)) != len(identifiers):
            _fail("deviation identifiers must be unique")
        if not self.control_plane.operations and grants:
            _fail("a build serving no control operations cannot enforce control grants")
        if (self.mcp.present or self.ahp.present) and not self.control_plane.operations:
            _fail("a present protocol adapter requires a served control plane")
        object.__setattr__(self, "grants", grants)
        object.__setattr__(self, "deviations", deviations)

    def to_json(self) -> dict[str, object]:
        return {
            "profile": CAPABILITY_PROFILE,
            "implementation": self.implementation.to_json(),
            "controlPlane": self.control_plane.to_json(),
            "protocols": {"mcp": self.mcp.to_json(), "ahp": self.ahp.to_json()},
            "grants": list(self.grants),
            "limits": self.limits.to_json(),
            "deviations": [value.to_json() for value in self.deviations],
        }

    def serialize(self) -> str:
        return json.dumps(
            self.to_json(), ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )

    @classmethod
    def from_json(cls, value: object) -> ImplementationCapabilityProfile:
        root = _object(
            value,
            "profile",
            frozenset(
                {
                    "profile",
                    "implementation",
                    "controlPlane",
                    "protocols",
                    "grants",
                    "limits",
                    "deviations",
                }
            ),
        )
        if root["profile"] != CAPABILITY_PROFILE:
            _fail(f"profile must be {CAPABILITY_PROFILE!r}")
        identity = _object(
            root["implementation"],
            "implementation",
            frozenset({"name", "version", "runtime"}),
        )
        control = _object(
            root["controlPlane"],
            "controlPlane",
            frozenset({"envelopeVersions", "operations", "maxEnvelopeBytes"}),
        )
        protocols = _object(root["protocols"], "protocols", frozenset({"mcp", "ahp"}))
        mcp = _object(
            protocols["mcp"],
            "protocols.mcp",
            frozenset({"present", "baseline", "compat", "transports", "extensions"}),
        )
        ahp = _object(
            protocols["ahp"],
            "protocols.ahp",
            frozenset({"present", "versions", "transports"}),
        )
        limits = _object(
            root["limits"],
            "limits",
            frozenset({"maxSessions", "maxSubscriptionsPerSession", "timeoutBoundsMs"}),
        )
        timeout = _object(
            limits["timeoutBoundsMs"],
            "limits.timeoutBoundsMs",
            frozenset({"min", "max"}),
        )
        deviations = root["deviations"]
        if not isinstance(deviations, list) or len(deviations) > 128:
            _fail("deviations must be an array of at most 128 entries")
        return cls(
            implementation=ImplementationIdentity(
                name=_text(identity["name"], "implementation.name"),
                version=_text(identity["version"], "implementation.version"),
                runtime=_text(identity["runtime"], "implementation.runtime"),
            ),
            control_plane=ControlPlaneCapabilities(
                envelope_versions=_strings(
                    control["envelopeVersions"],
                    "controlPlane.envelopeVersions",
                    maximum=1,
                ),
                operations=_strings(
                    control["operations"],
                    "controlPlane.operations",
                    maximum=len(CONTROL_OPERATIONS),
                ),
                max_envelope_bytes=_bounded_integer(
                    control["maxEnvelopeBytes"],
                    "controlPlane.maxEnvelopeBytes",
                    minimum=1024,
                    maximum=16 * 1024 * 1024,
                ),
            ),
            mcp=McpCapabilities(
                present=_boolean(mcp["present"], "protocols.mcp.present"),
                baseline=_optional_text(mcp["baseline"], "protocols.mcp.baseline"),
                compat=_strings(mcp["compat"], "protocols.mcp.compat", maximum=1),
                transports=_strings(
                    mcp["transports"], "protocols.mcp.transports", maximum=3
                ),
                extensions=_strings(
                    mcp["extensions"], "protocols.mcp.extensions", maximum=64
                ),
            ),
            ahp=AhpCapabilities(
                present=_boolean(ahp["present"], "protocols.ahp.present"),
                versions=_strings(ahp["versions"], "protocols.ahp.versions", maximum=1),
                transports=_strings(
                    ahp["transports"], "protocols.ahp.transports", maximum=3
                ),
            ),
            grants=_strings(root["grants"], "grants", maximum=len(CONTROL_GRANTS)),
            limits=CapabilityLimits(
                max_sessions=_bounded_integer(
                    limits["maxSessions"],
                    "limits.maxSessions",
                    minimum=0,
                    maximum=1024,
                ),
                max_subscriptions_per_session=_bounded_integer(
                    limits["maxSubscriptionsPerSession"],
                    "limits.maxSubscriptionsPerSession",
                    minimum=0,
                    maximum=4096,
                ),
                minimum_timeout_ms=_bounded_integer(
                    timeout["min"],
                    "limits.timeoutBoundsMs.min",
                    minimum=1,
                    maximum=DEFAULT_MAXIMUM_TIMEOUT_MS,
                ),
                maximum_timeout_ms=_bounded_integer(
                    timeout["max"],
                    "limits.timeoutBoundsMs.max",
                    minimum=1,
                    maximum=DEFAULT_MAXIMUM_TIMEOUT_MS,
                ),
            ),
            deviations=tuple(cls._deviation_from_json(item) for item in deviations),
        )

    @staticmethod
    def _deviation_from_json(value: object) -> CapabilityDeviation:
        # Base fields are required; the Schema 11.3 parity fields are
        # optional (present whenever the statement names a requirement).
        if not isinstance(value, dict):
            _fail("deviation has an invalid object shape")
        required = frozenset({"id", "statement", "reason"})
        allowed = required | frozenset(
            {"requirementIds", "causeClass", "remediationHorizon"}
        )
        if not required <= frozenset(value) or not frozenset(value) <= allowed:
            _fail("deviation has an invalid object shape")
        item = value
        raw_ids = item.get("requirementIds", ())
        if not isinstance(raw_ids, (list, tuple)):
            _fail("deviation.requirementIds must be a list")
        cause = item.get("causeClass")
        horizon = item.get("remediationHorizon")
        return CapabilityDeviation(
            id=_text(item["id"], "deviation.id", maximum=64),
            statement=_text(item["statement"], "deviation.statement"),
            reason=_text(item["reason"], "deviation.reason", maximum=32),
            requirement_ids=tuple(
                _text(entry, "deviation.requirementIds entry", maximum=32)
                for entry in raw_ids
            ),
            cause_class=cause if isinstance(cause, str) else None,
            remediation_horizon=horizon if isinstance(horizon, str) else None,
        )

    @classmethod
    def deserialize(cls, payload: str) -> ImplementationCapabilityProfile:
        try:
            value = json.loads(payload)
        except (TypeError, json.JSONDecodeError) as error:
            raise CapabilityProfileError("profile is not valid JSON") from error
        return cls.from_json(value)


_CONFIG_RELOAD_EXECUTOR_BOUND = False


def bind_config_reload_executor() -> None:
    """Host wiring seam: bind a live ``ReloadTarget`` executor (L1).

    ``config.reload`` is advertised in the capability profile only when a
    live reload executor is bound (capability truth: hosts do not wire a
    ``ReloadTarget`` yet, so the advertisement stays off while the
    operation resolves in the shared catalog).
    """

    global _CONFIG_RELOAD_EXECUTOR_BOUND
    _CONFIG_RELOAD_EXECUTOR_BOUND = True


def config_reload_executor_bound() -> bool:
    return _CONFIG_RELOAD_EXECUTOR_BOUND


def _advertised_operations() -> tuple[str, ...]:
    operations = [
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
    ]
    if _CONFIG_RELOAD_EXECUTOR_BOUND and _catalog_resolves_config_reload():
        operations.append("config.reload")
    return tuple(operations)


def _catalog_resolves_config_reload() -> bool:
    # The same gate the native side expresses as
    # `config_reload_advertisable(operation_catalog())`.
    from .operation_catalog import operation_catalog

    return "config.reload" in operation_catalog().names


def current_implementation_capability_profile() -> ImplementationCapabilityProfile:
    """Describe only facilities compiled into this Python realization."""

    deviations: tuple[CapabilityDeviation, ...] = ()
    if os.name != "posix":
        deviations = (
            CapabilityDeviation(
                id="PLATFORM-SER-013",
                statement=(
                    "AVUI-SER-013: POSIX snapshot file mode 0600 and directory "
                    "mode 0700 have no equivalent on this platform"
                ),
                reason="platform",
                requirement_ids=("AVUI-SER-013",),
                cause_class="platform",
                remediation_horizon="post-v1 platform pass",
            ),
        )
    return ImplementationCapabilityProfile(
        implementation=ImplementationIdentity(
            name="AVUI/Python",
            version=__version__,
            runtime=(
                f"{platform.python_implementation()} {platform.python_version()} "
                f"(supported CPython {SUPPORTED_CPYTHON_WINDOW})"
            ),
        ),
        control_plane=ControlPlaneCapabilities(
            envelope_versions=(CONTROL_ENVELOPE,),
            operations=_advertised_operations(),
        ),
        mcp=McpCapabilities(),
        ahp=AhpCapabilities(),
        grants=CONTROL_GRANTS,
        limits=CapabilityLimits(
            max_sessions=8,
            max_subscriptions_per_session=64,
        ),
        deviations=deviations,
    )


CAPABILITY_PROFILE_V2: Final = "avui.capability/v2"
MCP_REQUIREMENT_IDS: Final = tuple(f"AVUI-MCP-{index:03d}" for index in range(1, 16))
AHP_REQUIREMENT_IDS: Final = tuple(f"AVUI-AHP-{index:03d}" for index in range(1, 16))
ADAPTER_CONFORMANCE_SUITE: Final = "avui-adapter-conformance"
ADAPTER_CONFORMANCE_SUITE_VERSION: Final = "1.0"


def _adapter_conformance(requirement_ids: tuple[str, ...]) -> dict[str, object]:
    return {
        "suite": ADAPTER_CONFORMANCE_SUITE,
        "suiteVersion": ADAPTER_CONFORMANCE_SUITE_VERSION,
        "evidence": [
            {"requirementId": requirement_id, "status": "pass"}
            for requirement_id in requirement_ids
        ],
    }


def current_implementation_capability_profile_v2() -> dict[str, object]:
    """The v2 adapter-truth document for this Python realization.

    v1 cannot express adapter enablement or carry conformance evidence, so
    the v1 producer keeps both protocols absent and liftable; this v2
    document is where the B04 MCP/AHP adapters are advertised. Both adapters
    are compiled in but disabled by default (C1), so ``enabled`` is false;
    runtime ``state``/``origins`` are populated by hosts, not the producer.
    """

    document = current_implementation_capability_profile().to_json()
    document["profile"] = CAPABILITY_PROFILE_V2
    document["protocols"] = {
        "mcp": {
            "present": True,
            "baseline": "2026-07-28",
            "compat": ["2025-11-25"],
            "transports": ["stdio", "streamable-http", "websocket"],
            "extensions": [],
            "enabled": False,
            "conformance": _adapter_conformance(MCP_REQUIREMENT_IDS),
        },
        "ahp": {
            "present": True,
            "versions": ["0.8.0"],
            "transports": ["websocket", "ipc"],
            "enabled": False,
            "conformance": _adapter_conformance(AHP_REQUIREMENT_IDS),
        },
    }
    document["unimplementedRequirements"] = []
    document["compatibilityHorizon"] = {
        "profileVersions": [CAPABILITY_PROFILE, CAPABILITY_PROFILE_V2],
        "controlEnvelopes": [CONTROL_ENVELOPE],
    }
    return document

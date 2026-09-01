"""Unified three-verdict capability policy for control-plane requests."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
import json

from avui.core import canonicalize_address
from avui.core.persistence import JsonValue, exact_json_value
from avui.data.redaction import RedactionPolicy, Redactor

from .approval import (
    DEFAULT_APPROVAL_TIMEOUT_MS,
    MAX_APPROVAL_TIMEOUT_MS,
    MIN_APPROVAL_TIMEOUT_MS,
    ApprovalRisk,
    ApprovalVerdict,
)
from .operation_catalog import SideEffectLevel
from .session import (
    AuthorizationResult,
    ClientIdentity,
    GrantId,
    SessionAdapter,
)


class CapabilityPolicyVerdict(str, Enum):
    GRANTED = "granted"
    DENIED = "denied"
    CONSENT_REQUIRED = "consent-required"


@dataclass(frozen=True, slots=True)
class CapabilityPolicyRequest:
    grant: GrantId
    authorization: AuthorizationResult
    resource: str
    operation: str
    side_effect: SideEffectLevel
    target: str
    arguments: Mapping[str, JsonValue]
    session_id: str
    adapter: SessionAdapter
    identity: ClientIdentity

    def __post_init__(self) -> None:
        if not isinstance(self.grant, GrantId):
            raise TypeError("capability policy grant must be a GrantId")
        if not isinstance(self.authorization, AuthorizationResult):
            raise TypeError(
                "capability policy authorization must be an AuthorizationResult"
            )
        if not isinstance(self.side_effect, SideEffectLevel):
            raise TypeError("capability policy side effect is invalid")
        if not isinstance(self.adapter, SessionAdapter):
            raise TypeError("capability policy adapter must be a SessionAdapter")
        if not isinstance(self.identity, ClientIdentity):
            raise TypeError("capability policy identity must be a ClientIdentity")
        for value, field, maximum in (
            (self.resource, "resource", 4_096),
            (self.operation, "operation", 128),
            (self.target, "target", 4_096),
            (self.session_id, "session id", 256),
        ):
            if (
                not isinstance(value, str)
                or not value
                or "\x00" in value
                or len(value) > maximum
            ):
                raise ValueError(f"capability policy {field} must be bounded text")
        selected = exact_json_value(
            dict(self.arguments), context="capability policy arguments"
        )
        if not isinstance(selected, dict):
            raise ValueError("capability policy arguments must be an object")
        if (
            len(
                json.dumps(
                    selected,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            > 65_536
        ):
            raise ValueError("capability policy arguments must be a bounded object")
        object.__setattr__(self, "arguments", selected)


@dataclass(frozen=True, slots=True)
class CapabilityPolicyDecision:
    verdict: CapabilityPolicyVerdict
    reason: str
    risk: ApprovalRisk = ApprovalRisk.LOW
    consequences: str = ""
    preview_ref: str = ""
    data_leaving: bool = False
    timeout_ms: int = DEFAULT_APPROVAL_TIMEOUT_MS
    timeout_default: ApprovalVerdict = ApprovalVerdict.DENY

    def __post_init__(self) -> None:
        if not isinstance(self.verdict, CapabilityPolicyVerdict):
            raise TypeError("capability policy verdict is invalid")
        if (
            not isinstance(self.reason, str)
            or not self.reason
            or "\x00" in self.reason
            or len(self.reason) > 1_024
        ):
            raise ValueError("capability policy reason must be bounded text")
        if not isinstance(self.risk, ApprovalRisk):
            raise TypeError("capability policy risk is invalid")
        if (
            not isinstance(self.consequences, str)
            or "\x00" in self.consequences
            or len(self.consequences) > 4_096
            or (
                self.verdict is CapabilityPolicyVerdict.CONSENT_REQUIRED
                and not self.consequences
            )
        ):
            raise ValueError("capability policy consequences must be bounded text")
        if (
            not isinstance(self.preview_ref, str)
            or "\x00" in self.preview_ref
            or len(self.preview_ref) > 4_096
        ):
            raise ValueError("capability policy preview reference must be bounded text")
        if self.preview_ref:
            try:
                canonical = canonicalize_address(self.preview_ref)
            except ValueError as error:
                raise ValueError(
                    "capability policy preview reference must be canonical"
                ) from error
            if canonical != self.preview_ref:
                raise ValueError(
                    "capability policy preview reference must be canonical"
                )
        if type(self.data_leaving) is not bool:
            raise TypeError("capability policy data-leaving flag must be a boolean")
        if (
            type(self.timeout_ms) is not int
            or not MIN_APPROVAL_TIMEOUT_MS <= self.timeout_ms <= MAX_APPROVAL_TIMEOUT_MS
        ):
            raise ValueError("capability policy timeout is invalid")
        if not isinstance(self.timeout_default, ApprovalVerdict):
            raise TypeError("capability policy timeout default is invalid")

    @classmethod
    def granted(
        cls, reason: str = "matching grant is active"
    ) -> CapabilityPolicyDecision:
        return cls(CapabilityPolicyVerdict.GRANTED, reason)

    @classmethod
    def denied(
        cls, reason: str = "capability is not granted"
    ) -> CapabilityPolicyDecision:
        return cls(CapabilityPolicyVerdict.DENIED, reason)

    @classmethod
    def consent(
        cls,
        risk: ApprovalRisk,
        consequences: str,
        *,
        reason: str = "operator consent is required",
        preview_ref: str = "",
        data_leaving: bool = False,
        timeout_ms: int = DEFAULT_APPROVAL_TIMEOUT_MS,
        timeout_default: ApprovalVerdict = ApprovalVerdict.DENY,
    ) -> CapabilityPolicyDecision:
        return cls(
            CapabilityPolicyVerdict.CONSENT_REQUIRED,
            reason,
            risk,
            consequences,
            preview_ref,
            data_leaving,
            timeout_ms,
            timeout_default,
        )


CapabilityPolicyResolver = Callable[[CapabilityPolicyRequest], CapabilityPolicyDecision]


class CapabilityPolicyEngine:
    """Fail-closed policy point; resolvers must permit concurrent calls."""

    __slots__ = ("_redactor", "_resolver")

    def __init__(
        self,
        resolver: CapabilityPolicyResolver | None = None,
        redaction: RedactionPolicy | None = None,
    ) -> None:
        if resolver is not None and not callable(resolver):
            raise TypeError("capability policy resolver must be callable")
        if redaction is not None and not isinstance(redaction, RedactionPolicy):
            raise TypeError("capability policy redaction must be a RedactionPolicy")
        self._resolver = resolver
        self._redactor = Redactor(redaction)

    def evaluate(self, request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if not isinstance(request, CapabilityPolicyRequest):
            raise TypeError("capability policy requires a CapabilityPolicyRequest")
        if request.authorization in {
            AuthorizationResult.SESSION_NOT_ACTIVE,
            AuthorizationResult.TOKEN_INVALID,
            AuthorizationResult.TOKEN_EXPIRED,
        }:
            return CapabilityPolicyDecision.denied(request.authorization.value)
        if (
            request.grant is GrantId.APPROVAL_MANAGE
            and request.authorization is not AuthorizationResult.GRANTED
        ):
            return CapabilityPolicyDecision.denied(
                "approval authority cannot be obtained through self-approval"
            )
        if self._resolver is None:
            if request.side_effect is SideEffectLevel.CRITICAL:
                if request.grant is GrantId.DATA_EXPORT:
                    return CapabilityPolicyDecision.consent(
                        ApprovalRisk.HIGH,
                        "Application data will be written to the requested external destination.",
                        reason="data export requires operator consent",
                        preview_ref=request.target,
                        data_leaving=True,
                    )
                return CapabilityPolicyDecision.consent(
                    ApprovalRisk.HIGH,
                    "The requested operation may execute code, alter lifecycle, "
                    "or move application data.",
                    reason="critical operations require operator consent",
                )
            if request.authorization is not AuthorizationResult.GRANTED:
                return CapabilityPolicyDecision.denied(request.authorization.value)
            return CapabilityPolicyDecision.granted()
        decision = self._resolver(request)
        if not isinstance(decision, CapabilityPolicyDecision):
            raise TypeError(
                "capability policy resolver must return a CapabilityPolicyDecision"
            )
        if (
            decision.verdict is CapabilityPolicyVerdict.GRANTED
            and request.authorization is not AuthorizationResult.GRANTED
        ):
            return CapabilityPolicyDecision.denied(
                "policy cannot grant without live scoped authority"
            )
        return decision

    def redact_arguments(
        self, arguments: Mapping[str, JsonValue]
    ) -> dict[str, JsonValue]:
        selected = self._redactor.redact(dict(arguments))
        if not isinstance(selected, dict):
            raise ValueError("capability policy arguments must be an object")
        return selected


__all__ = [
    "CapabilityPolicyDecision",
    "CapabilityPolicyEngine",
    "CapabilityPolicyRequest",
    "CapabilityPolicyResolver",
    "CapabilityPolicyVerdict",
]

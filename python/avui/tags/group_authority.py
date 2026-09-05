"""Group-command authority: initiator identity, grant derivation, and
per-target rechecks for externally initiated group operations.

AVUI-TAG-022 routes externally initiated group operations through the
scoped capabilities of [file 10, §11.7]: the required grant is derived from
the command's registered control-plane exposure, each target is authorized
against a plan before any mutation, and every target rechecks its authority
at its own mutation point so revocation between plan and mutation cannot
execute. Local initiators keep application authority (Table 9.8) and never
consult this layer. The authority types are self-contained so the tags
package stays below the control plane in the import order.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from threading import RLock
from typing import TYPE_CHECKING, Final

from .group_operations import GroupOperationError

if TYPE_CHECKING:
    from avui.commands import CommandRegistry

MAX_GROUP_COMMAND_TARGETS: Final = 256
MAX_GROUP_AUTHORITY_QUALIFIER_CHARACTERS: Final = 4_096
MAX_GROUP_AUTHORITY_SESSION_CHARACTERS: Final = 256
MAX_GROUP_AUTHORITY_GRANTS: Final = 64
MAX_GROUP_AUTHORITY_REASON_CHARACTERS: Final = 1_024

GRANT_COMMAND_INVOKE: Final = "command.invoke"
GRANT_PROVIDER_EXEC: Final = "provider.exec"
RESERVED_INTERNAL_SESSION: Final = "internal"


class GroupAuthorityVerdict(str, Enum):
    """The three control-plane verdicts, carried per target."""

    GRANTED = "granted"
    DENIED = "denied"
    CONSENT_REQUIRED = "consent-required"


@dataclass(frozen=True, slots=True)
class GroupAuthorizationDecision:
    verdict: GroupAuthorityVerdict
    reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.verdict, GroupAuthorityVerdict):
            raise GroupOperationError(
                "tag.group.authority: verdict must be a GroupAuthorityVerdict"
            )
        if (
            not isinstance(self.reason, str)
            or "\x00" in self.reason
            or len(self.reason) > MAX_GROUP_AUTHORITY_REASON_CHARACTERS
        ):
            raise GroupOperationError(
                "tag.group.authority: reason must be bounded text"
            )

    @classmethod
    def granted(cls) -> GroupAuthorizationDecision:
        return cls(GroupAuthorityVerdict.GRANTED, "matching scoped grant is active")

    @classmethod
    def denied(cls, reason: str) -> GroupAuthorizationDecision:
        return cls(GroupAuthorityVerdict.DENIED, reason or "grant is not active")

    @classmethod
    def consent(
        cls, reason: str = "operator consent is required"
    ) -> GroupAuthorizationDecision:
        return cls(GroupAuthorityVerdict.CONSENT_REQUIRED, reason)


GroupAuthorityCheck = Callable[[str, str], GroupAuthorizationDecision]


class GroupCommandAuthority:
    """Structural authority seam implemented by every group initiator type."""

    __slots__ = ()

    def authorize(self, grant: str, target_address: str) -> GroupAuthorizationDecision:
        raise NotImplementedError("group authority must implement authorize()")


class LocalGroupAuthority(GroupCommandAuthority):
    """Application authority for local imperative and declarative initiators."""

    __slots__ = ()

    def authorize(self, grant: str, target_address: str) -> GroupAuthorizationDecision:
        if not isinstance(grant, str) or not isinstance(target_address, str):
            raise GroupOperationError(
                "tag.group.authority: grant and address must be text"
            )
        return GroupAuthorizationDecision.granted()

    def __repr__(self) -> str:
        return "LocalGroupAuthority()"


@dataclass(frozen=True, slots=True)
class CallableGroupAuthority(GroupCommandAuthority):
    """Adapter for existing authorization sources (session registries, policy
    engines); the callable receives the derived grant and the target address."""

    check: GroupAuthorityCheck

    def __post_init__(self) -> None:
        if not callable(self.check):
            raise GroupOperationError(
                "tag.group.authority: check must be callable"
            )

    def authorize(self, grant: str, target_address: str) -> GroupAuthorizationDecision:
        decision = self.check(grant, target_address)
        if not isinstance(decision, GroupAuthorizationDecision):
            raise GroupOperationError(
                "tag.group.authority: authority must return a "
                "GroupAuthorizationDecision"
            )
        return decision


@dataclass(frozen=True, slots=True)
class _ScopedGrantState:
    qualifiers: tuple[tuple[str, str], ...]
    consent_grants: frozenset[str]
    revoked_all: bool


def _valid_qualifier(qualifier: str) -> bool:
    if not isinstance(qualifier, str) or not qualifier:
        return False
    if "\x00" in qualifier:
        return False
    return len(qualifier) <= MAX_GROUP_AUTHORITY_QUALIFIER_CHARACTERS


def _qualifier_matches(qualifier: str, address: str) -> bool:
    if qualifier == "*":
        return True
    if qualifier.endswith("*"):
        return address.startswith(qualifier[:-1])
    return qualifier == address


class ScopedGroupAuthority(GroupCommandAuthority):
    """A revocable, address-pattern-scoped grant set for one external session.

    Mirrors the file-10 grant posture: deny-by-default, scoped by address
    pattern (exact, trailing-``*`` prefix, or ``*``), independently revocable,
    and never widened by the commands it authorizes. Plan decisions and
    mutation-time rechecks consult the same live state, so revocation between
    plan and mutation is observed per target; authority that widens after the
    plan never resurrects a target the plan denied.
    """

    __slots__ = ("_lock", "_state", "session_id")

    def __init__(
        self,
        session_id: str,
        grants: dict[str, str] | None = None,
        consent_grants: frozenset[str] | set[str] | tuple[str, ...] = frozenset(),
    ) -> None:
        if (
            not isinstance(session_id, str)
            or not session_id
            or "\x00" in session_id
            or len(session_id) > MAX_GROUP_AUTHORITY_SESSION_CHARACTERS
            or session_id == RESERVED_INTERNAL_SESSION
        ):
            raise GroupOperationError(
                "tag.group.authority: session identity must be bounded text and "
                "not the reserved internal session"
            )
        if not isinstance(consent_grants, (frozenset, set, tuple)):
            raise GroupOperationError(
                "tag.group.authority: consent grants must be a collection"
            )
        selected_consent = tuple(consent_grants)
        if len(selected_consent) > MAX_GROUP_AUTHORITY_GRANTS or any(
            not isinstance(value, str) or not value for value in selected_consent
        ):
            raise GroupOperationError(
                "tag.group.authority: consent grants must be bounded text"
            )
        self.session_id = session_id
        self._lock = RLock()
        self._state = _ScopedGrantState(
            self._normalized_grants(grants or {}),
            frozenset(selected_consent),
            False,
        )

    @staticmethod
    def _normalized_grants(grants: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
        if grants is None:
            return ()
        if not isinstance(grants, dict) or len(grants) > MAX_GROUP_AUTHORITY_GRANTS:
            raise GroupOperationError(
                "tag.group.authority: grants must be a bounded mapping"
            )
        selected: list[tuple[str, str]] = []
        for grant, qualifier in grants.items():
            if not isinstance(grant, str) or not grant or not _valid_qualifier(
                qualifier
            ):
                raise GroupOperationError(
                    "tag.group.authority: grants must map grant IDs to bounded "
                    "address patterns"
                )
            selected.append((grant, qualifier))
        return tuple(selected)

    def authorize(self, grant: str, target_address: str) -> GroupAuthorizationDecision:
        if not isinstance(grant, str) or not isinstance(target_address, str):
            raise GroupOperationError(
                "tag.group.authority: grant and address must be text"
            )
        with self._lock:
            state = self._state
        if state.revoked_all:
            return GroupAuthorizationDecision.denied(
                "session grants were revoked"
            )
        qualifier = next(
            (q for g, q in state.qualifiers if g == grant), None
        )
        if qualifier is None or not _qualifier_matches(qualifier, target_address):
            return GroupAuthorizationDecision.denied(
                f"grant {grant!r} is not active for this target"
            )
        if grant in state.consent_grants:
            return GroupAuthorizationDecision.consent(
                f"grant {grant!r} requires operator consent for this target"
            )
        return GroupAuthorizationDecision.granted()

    def grant(self, grant_id: str, qualifier: str) -> bool:
        if not isinstance(grant_id, str) or not grant_id or not _valid_qualifier(
            qualifier
        ):
            return False
        with self._lock:
            if self._state.revoked_all:
                return False
            qualifiers = [
                (g, q) for g, q in self._state.qualifiers if g != grant_id
            ]
            if len(qualifiers) >= MAX_GROUP_AUTHORITY_GRANTS:
                return False
            qualifiers.append((grant_id, qualifier))
            self._state = _ScopedGrantState(
                tuple(qualifiers), self._state.consent_grants, False
            )
        return True

    def revoke(self, grant_id: str) -> bool:
        if not isinstance(grant_id, str) or not grant_id:
            return False
        with self._lock:
            qualifiers = tuple(
                (g, q) for g, q in self._state.qualifiers if g != grant_id
            )
            changed = len(qualifiers) != len(self._state.qualifiers)
            self._state = _ScopedGrantState(
                qualifiers, self._state.consent_grants, self._state.revoked_all
            )
        return changed

    def revoke_all(self) -> None:
        with self._lock:
            self._state = _ScopedGrantState((), self._state.consent_grants, True)


def required_group_grant(registry: CommandRegistry, command_id: str) -> str:
    """Derive the control-plane grant an external group invocation requires.

    The requested entry's exposure decides the mapping: safe commands need
    ``command.invoke`` and provider-backed commands need ``provider.exec``
    ([file 10, §11.7.2]); locally exposed commands are never agent-exposable.
    """

    from avui.commands import CommandError, CommandExposureKind

    if not isinstance(command_id, str) or not command_id:
        raise GroupOperationError(
            "tag.group.command_name: command name must be non-empty"
        )
    try:
        registry.effective_capabilities(command_id)
    except CommandError as error:
        raise GroupOperationError(f"tag.group.command: {error}") from error
    alias = registry.alias_metadata(command_id)
    metadata = alias if alias is not None else registry.lookup(command_id)
    if metadata is None:
        raise GroupOperationError(
            f"tag.group.command: unregistered command {command_id!r}"
        )
    exposure = metadata.exposure
    if exposure.kind is CommandExposureKind.PROVIDER:
        return GRANT_PROVIDER_EXEC
    if exposure.kind is CommandExposureKind.SAFE:
        return GRANT_COMMAND_INVOKE
    raise GroupOperationError(
        f"tag.group.exposure: command {command_id!r} is not agent-exposable"
    )


__all__ = [
    "GRANT_COMMAND_INVOKE",
    "GRANT_PROVIDER_EXEC",
    "MAX_GROUP_AUTHORITY_GRANTS",
    "MAX_GROUP_AUTHORITY_QUALIFIER_CHARACTERS",
    "MAX_GROUP_AUTHORITY_REASON_CHARACTERS",
    "MAX_GROUP_AUTHORITY_SESSION_CHARACTERS",
    "MAX_GROUP_COMMAND_TARGETS",
    "CallableGroupAuthority",
    "GroupAuthorityCheck",
    "GroupAuthorityVerdict",
    "GroupAuthorizationDecision",
    "LocalGroupAuthority",
    "ScopedGroupAuthority",
    "required_group_grant",
]
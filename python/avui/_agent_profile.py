"""Terminal-free agent-UI profile lookup (AGT-034) and release
identity verdicts (AGT-033 tooling core).

The public contract is :class:`AgentUiProfile` plus the one-call lookup
:func:`agent_ui_profile`, exported from the curated ``avui`` module.
The lookup answers the six profile questions of NEXT
``wairu-python-profile.md`` — distribution version and build identity,
profile revision, supported widgets, public operations, available terminal
backends, bounded-queue and cancellation behavior — and it is inert by
invariant 5: it acquires no terminal, starts no network service, and
imports no optional native engine (the aggregation imports only core
modules: the widget/command registry, the shipped control-operation
catalog, and stdlib metadata/resource readers).

Aggregation-only (DP-07, "no second catalog"): every field is read
from an existing manifest or registry at call time —

* widgets: ``avui.registry.core_widget_registrations`` (the widget
  catalog registration list);
* operations: ``avui.registry.builtin_command_registrations`` (the
  semantic command registry) plus ``avui.control.operation_catalog``
  (the closed, shipped file-10 control-operation catalog), with the
  classified public-symbol manifest (``avui/api_surface.json``) as the
  classification reference recorded in the shipped artifact;
* backends: :data:`BACKEND_AVAILABILITY`, the declarative
  platform-keyed availability truth mirroring the platform gating of
  ``avui.backend`` — no backend module is imported to answer it;
* bounded queues / cancellation: behavior claims (:data:`BOUNDED_QUEUES`,
  :data:`CANCELLATION_SUPPORTED`) proven by the release-gate tests
  through the public runtime API.

The shipped ``avui.agent-profile/v1`` JSON (package data, the
api_surface.json/i18n-catalog precedent; written at build time by
``scripts/build_fixture_wheel.py``) records only identity and
*references* into those catalogs — profile name/revision, distribution
version, reproducible build identity, and the source map — never a
duplicated capability list. A build artifact that disagrees with the
code's profile identity fails the lookup loudly as a structured
error; an absent artifact (the source checkout) resolves identity from
package metadata truthfully.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from importlib.resources import files
import os
from typing import Any

from avui.errors import AvuiError, ErrorCategory
from avui._release_identity import (
    has_local_segment,
    is_placeholder_version,
    placeholder_rejection_reason,
)

AGENT_PROFILE_NAME = "avui.agent-ui/v1"
AGENT_PROFILE_REVISION = 1
BUILD_IDENTITY_RESOURCE = "avui.agent-profile.v1.json"

#: Declarative terminal-backend availability truth: backend name per
#: host platform, mirroring the platform-gated imports of
#: ``avui/backend/__init__.py``. The lookup never imports a backend
#: module to answer "available terminal backend"; the release-gate
#: matrix test cross-checks the mirroring against the real modules.
BACKEND_AVAILABILITY: dict[str, tuple[str, ...]] = {
    "posix": ("headless", "ansi-vt", "curses"),
    "nt": (
        "headless",
        "windows-vt",
        "windows-legacy",
        "windows-tiered",
        "conpty-hosted",
    ),
}

#: Behavior claims reported by the profile (AGT-034 questions six):
#: per-lane bounded queues with explicit overflow accounting, and scoped
#: worker cancellation with grace-bound joins. Both are proven through
#: the public runtime API by the release-gate consumer scenario.
BOUNDED_QUEUES = True
CANCELLATION_SUPPORTED = True

_PLACEHOLDER_STATUS = "placeholder"
_LOCAL_STATUS = "local"
_UNBUILT_STATUS = "unbuilt"
_PROMOTABLE_STATUS = "promotable"


class ReleaseIdentityError(AvuiError):
    """A build identity violates the AGT-033 promotion contract."""

    default_code = "release.identity"
    default_category = ErrorCategory.CONFIG
    default_remediation = (
        "Build through the release tooling so the distribution carries a "
        "non-placeholder version and reproducible build metadata, then retry."
    )


@dataclass(frozen=True, slots=True)
class ReleaseIdentityVerdict:
    """Structured promotion verdict for one (version, build identity)."""

    version: str
    build_identity: str | None
    status: str
    reasons: tuple[str, ...]

    @property
    def promotable(self) -> bool:
        return self.status == _PROMOTABLE_STATUS


def release_identity_verdict(
    version: str, build_identity: str | None
) -> ReleaseIdentityVerdict:
    """Judge one distribution identity against the AGT-033 contract.

    Reasons are ordered worst-first: a placeholder version (``0.0.0``)
    can never promote; a PEP 440 local segment is a legitimate
    installed identity that is not publishable; a missing build
    identity means release tooling attached no reproducible build
    metadata. A reason-free identity is promotable.
    """

    reasons: list[str] = []
    rejection = placeholder_rejection_reason(version)
    if rejection is not None:
        reasons.append(rejection)
    if has_local_segment(version):
        reasons.append(
            f"version {version!r} carries a PEP 440 local segment; "
            "local builds are installable but never promote"
        )
    if not build_identity:
        reasons.append(
            "no reproducible build identity is attached; release "
            "tooling must attach build metadata to promoted builds"
        )
    if reasons:
        status = (
            _PLACEHOLDER_STATUS
            if is_placeholder_version(version)
            else (_LOCAL_STATUS if has_local_segment(version)
                  else _UNBUILT_STATUS)
        )
    else:
        status = _PROMOTABLE_STATUS
    return ReleaseIdentityVerdict(
        version=version,
        build_identity=build_identity,
        status=status,
        reasons=tuple(reasons),
    )


def assert_promotable_release(
    version: str, build_identity: str | None
) -> None:
    """Reject an unpromotable build identity (AGT-033 tooling gate)."""

    verdict = release_identity_verdict(version, build_identity)
    if not verdict.promotable:
        raise ReleaseIdentityError(
            f"distribution identity {version!r} is not promotable: "
            + "; ".join(verdict.reasons),
            context={
                "version": version,
                "buildIdentity": build_identity,
                "reasons": list(verdict.reasons),
            },
        )


def consumer_constraints_verdict(version: str) -> tuple[bool, str]:
    """Whether supported-consumer constraints may be published yet.

    AGT-033: constraints are published only after a versioned release
    exists, so a placeholder identity holds publication with the recorded
    reason; a PEP 440 local build is installable but is never a
    release, so it holds publication too.
    """

    rejection = placeholder_rejection_reason(version)
    if rejection is not None:
        return False, (
            "supported consumer constraints are not published: no "
            "versioned release exists (placeholder distribution identity)"
        )
    if has_local_segment(version):
        return False, (
            "supported consumer constraints are not published: "
            "PEP 440 local builds are never releases"
        )
    return True, ""


def _load_build_identity_document() -> dict[str, Any] | None:
    """Read the shipped build-time identity artifact, or None.

    The artifact exists only in built wheels (release tooling writes it
    at build time); the source checkout resolves identity from package
    metadata instead, which is the truthful answer there.
    """

    try:
        text = (
            files("avui").joinpath(BUILD_IDENTITY_RESOURCE)
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, OSError):
        return None
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ReleaseIdentityError(
            "the shipped agent-profile artifact is not valid JSON",
            context={"resource": BUILD_IDENTITY_RESOURCE},
        ) from error
    if not isinstance(document, dict):
        raise ReleaseIdentityError(
            "the shipped agent-profile artifact must be a JSON object",
            context={"resource": BUILD_IDENTITY_RESOURCE},
        )
    return document


def _resolve_identity() -> tuple[str, str | None]:
    """Resolve (distribution version, build identity) for this install.

    Precedence: the fixture environment override, the shipped build
    artifact (the build-time truth), installed package metadata, then the
    committed source placeholder. The artifact's profile identity must
    agree with this code's, or the lookup fails loudly.
    """

    from avui._release_identity import distribution_version

    document = _load_build_identity_document()
    if document is None:
        return distribution_version(), None
    profile_name = document.get("profile")
    revision = document.get("profileRevision")
    if profile_name != AGENT_PROFILE_NAME or revision != (
        AGENT_PROFILE_REVISION
    ):
        raise ReleaseIdentityError(
            "the shipped agent-profile artifact disagrees with this "
            "build's profile identity",
            context={
                "resource": BUILD_IDENTITY_RESOURCE,
                "shippedProfile": profile_name,
                "shippedRevision": revision,
                "expectedProfile": AGENT_PROFILE_NAME,
                "expectedRevision": AGENT_PROFILE_REVISION,
            },
        )
    version_value = document.get("distributionVersion")
    identity_value = document.get("buildIdentity")
    if not isinstance(version_value, str) or not isinstance(
        identity_value, str
    ) or not version_value or not identity_value:
        raise ReleaseIdentityError(
            "the shipped agent-profile artifact lacks its build-time "
            "identity fields",
            context={"resource": BUILD_IDENTITY_RESOURCE},
        )
    return version_value, identity_value


@dataclass(frozen=True, slots=True)
class AgentUiProfile:
    """The answers to the six agent-UI profile questions (AGT-034)."""

    profile_name: str
    profile_revision: int
    distribution_version: str
    build_identity: str | None
    widgets: tuple[str, ...]
    operations: tuple[str, ...]
    backends: tuple[str, ...]
    bounded_queues: bool
    cancellation: bool

    def to_json(self) -> dict[str, object]:
        return {
            "profile": self.profile_name,
            "profileRevision": self.profile_revision,
            "distributionVersion": self.distribution_version,
            "buildIdentity": self.build_identity,
            "widgets": list(self.widgets),
            "operations": list(self.operations),
            "backends": list(self.backends),
            "boundedQueues": self.bounded_queues,
            "cancellation": self.cancellation,
        }


def _shipped_control_operations() -> tuple[str, ...]:
    """Read the shipped control-operation manifest directly.

    The closed file-10 catalog ships as package data
    (``avui.schemas/avui.control.operations.v1.json``) and is the
    same truth :func:`avui.control.operation_catalog.operation_catalog`
    validates; reading the shipped artifact here keeps the lookup free
    of the ``avui.control`` import chain (which drags the backend
    modules and ``termios`` along). The release-gate tests cross-check
    the names against the strict catalog loader so the direct read can
    never drift.
    """

    try:
        text = (
            files("avui.schemas")
            .joinpath("avui.control.operations.v1.json")
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, OSError) as error:
        raise ReleaseIdentityError(
            "the shipped control-operation catalog is missing",
            context={"resource": "avui.control.operations.v1.json"},
        ) from error
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ReleaseIdentityError(
            "the shipped control-operation catalog is not valid JSON",
            context={"resource": "avui.control.operations.v1.json"},
        ) from error
    if (
        not isinstance(document, dict)
        or document.get("schema") != "avui.control.operations/v1"
        or not isinstance(document.get("operations"), list)
    ):
        raise ReleaseIdentityError(
            "the shipped control-operation catalog has an invalid shape",
            context={"resource": "avui.control.operations.v1.json"},
        )
    names: list[str] = []
    for descriptor in document["operations"]:
        if not isinstance(descriptor, dict) or not isinstance(
            descriptor.get("name"), str
        ) or not descriptor["name"]:
            raise ReleaseIdentityError(
                "the shipped control-operation catalog has an invalid "
                "operation entry",
                context={"resource": "avui.control.operations.v1.json"},
            )
        names.append(descriptor["name"])
    if len(set(names)) != len(names):
        raise ReleaseIdentityError(
            "the shipped control-operation catalog has duplicate names",
            context={"resource": "avui.control.operations.v1.json"},
        )
    return tuple(names)


def agent_ui_profile() -> AgentUiProfile:
    """One terminal-free, network-free, optional-engine-free lookup.

    Aggregates the shipped manifests and registries; holds no second
    catalog. Every tuple is read from its owning source at call time,
    so the answer can never drift from the manifests.
    """

    from avui.registry import (
        builtin_command_registrations,
        core_widget_registrations,
    )

    version, build_identity = _resolve_identity()
    widgets = tuple(
        registration.name for registration in core_widget_registrations()
    )
    commands = tuple(
        registration.name for registration in builtin_command_registrations()
    )
    # One vocabulary can share a name with the other ("model.export" is
    # both a builtin command and a control operation); the answer is
    # the ordered union, so a consumer never sees a duplicate.
    operations = commands + tuple(
        name
        for name in _shipped_control_operations()
        if name not in frozenset(commands)
    )
    backends = BACKEND_AVAILABILITY.get(os.name, ())
    return AgentUiProfile(
        profile_name=AGENT_PROFILE_NAME,
        profile_revision=AGENT_PROFILE_REVISION,
        distribution_version=version,
        build_identity=build_identity,
        widgets=widgets,
        operations=operations,
        backends=backends,
        bounded_queues=BOUNDED_QUEUES,
        cancellation=CANCELLATION_SUPPORTED,
    )

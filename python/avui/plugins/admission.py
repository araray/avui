"""Trust, capability, compatibility, and supply-chain admission (14.3.4).

Admission is the front-loaded control plane of the plugin model: framework
version range (AVUI-PLG-012), declared capability grants checked against the
active trust stance (AVUI-PLG-004), schema resolvability, explicit trust
decision (AVUI-PLG-013), and supply-chain metadata policy (AVUI-PLG-015).
Out-of-process isolation claims are structured registration refusals per
ADR-0006 D1: the boundary is a truthfully advertised optional absence, and a
conformant 1.0 build refuses to load such entries naming the entry, origin,
and reason.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from avui.errors import ArgumentError, PluginError

from .entries import EMPTY_SCHEMA_ID, EntryStatus, RegistryEntry, TrustIsolation
from .semver import framework_version_satisfies

DEFAULT_FRAMEWORK_VERSION = "0.0.0"

_SOURCE = "avui.plugins.admission"
_SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def _refusal(
    message: str,
    *,
    rule: str,
    entry: RegistryEntry,
    remediation: str,
    extra: dict[str, object] | None = None,
) -> PluginError:
    context: dict[str, object] = {
        "rule": rule,
        "kind": entry.kind,
        "name": entry.name,
        "origin": entry.origin.to_document(),
    }
    if extra:
        context.update(extra)
    return PluginError(
        message,
        code="capability.plugin_registration_failed",
        context=context,
        remediation=remediation,
    )


@dataclass(frozen=True, slots=True)
class RegistryAdmissionOptions:
    """Frozen admission policy applied before any registration mutates state."""

    framework_version: str = DEFAULT_FRAMEWORK_VERSION
    granted_capabilities: frozenset[str] = frozenset()
    known_config_schemas: frozenset[str] | None = None
    trusted_registrars: frozenset[str] = frozenset()
    require_explicit_trust: bool = False
    require_content_hash: bool = False
    allow_out_of_process_isolated: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.framework_version, str)
            or _SEMVER.fullmatch(self.framework_version) is None
        ):
            raise ArgumentError(
                "admission framework version must be a semantic version",
                parameter="framework_version",
                source=_SOURCE,
            )
        for name in ("granted_capabilities", "trusted_registrars"):
            value = getattr(self, name)
            if not isinstance(value, frozenset) or any(
                not isinstance(item, str) for item in value
            ):
                raise ArgumentError(
                    f"admission {name} must be a frozenset of strings",
                    parameter=name,
                    source=_SOURCE,
                )
        if self.known_config_schemas is not None and not isinstance(
            self.known_config_schemas, frozenset
        ):
            raise ArgumentError(
                "admission known_config_schemas must be a frozenset or None",
                parameter="known_config_schemas",
                source=_SOURCE,
            )
        for name in (
            "require_explicit_trust",
            "require_content_hash",
            "allow_out_of_process_isolated",
        ):
            if type(getattr(self, name)) is not bool:
                raise ArgumentError(
                    f"admission {name} must be boolean",
                    parameter=name,
                    source=_SOURCE,
                )


def admit(entry: RegistryEntry, options: RegistryAdmissionOptions) -> RegistryEntry:
    """Admit one entry against the active policy, raising structured refusals.

    The entry is returned unchanged on success; every rejection happens
    before any registration mutation (AVUI-PLG-005 atomicity).
    """

    if not isinstance(entry, RegistryEntry):
        raise ArgumentError(
            "admission requires a RegistryEntry",
            parameter="entry",
            source=_SOURCE,
        )
    if not isinstance(options, RegistryAdmissionOptions):
        raise ArgumentError(
            "admission requires RegistryAdmissionOptions",
            parameter="options",
            source=_SOURCE,
        )
    if (
        entry.trust_isolation is TrustIsolation.OUT_OF_PROCESS_ISOLATED
        and not options.allow_out_of_process_isolated
    ):
        raise _refusal(
            f"entry {entry.name!r} claims out-of-process isolation; the external "
            "plugin boundary is an unimplemented optional absence (ADR-0006 D1) "
            "and this build refuses to load it",
            rule="trust-isolation",
            entry=entry,
            remediation=(
                "Remove the out-of-process-isolated classification, or provide "
                "an in-process-trusted entry; doctor and inspection still list "
                "the entry metadata."
            ),
        )
    if entry.factory_status.value == "in-process" and entry.factory is None:
        raise _refusal(
            f"entry {entry.name!r} declares an in-process factory but registers "
            "no callable factory",
            rule="factory-binding",
            entry=entry,
            remediation="Register the in-code factory or declare the entry inert.",
        )
    if entry.factory_status.value == "inert" and entry.factory is not None:
        raise _refusal(
            f"entry {entry.name!r} is declared inert but carries a factory",
            rule="factory-binding",
            entry=entry,
            remediation="Declare the entry in-process or drop the factory.",
        )
    if not framework_version_satisfies(options.framework_version, entry.framework):
        raise _refusal(
            f"entry {entry.name!r} framework range {entry.framework!r} excludes "
            f"the running framework version {options.framework_version!r}",
            rule="framework-range",
            entry=entry,
            extra={
                "framework_range": entry.framework,
                "framework_version": options.framework_version,
            },
            remediation="Load a compatible entry version or upgrade the framework.",
        )
    missing = sorted(set(entry.capabilities) - options.granted_capabilities)
    if missing:
        raise _refusal(
            f"entry {entry.name!r} requires capabilities that are not granted "
            f"by the active trust stance: {missing!r}",
            rule="capability-grant",
            entry=entry,
            extra={"missing_capabilities": missing},
            remediation=(
                "Grant the declared capabilities through the trust stance or "
                "load an entry with narrower requirements."
            ),
        )
    if (
        options.known_config_schemas is not None
        and entry.config_schema != EMPTY_SCHEMA_ID
        and entry.config_schema not in options.known_config_schemas
    ):
        raise _refusal(
            f"entry {entry.name!r} references unknown config schema "
            f"{entry.config_schema!r}",
            rule="config-schema-known",
            entry=entry,
            remediation="Register the schema document or use 'avui:empty'.",
        )
    if options.require_content_hash and not entry.origin.hash:
        raise _refusal(
            f"entry {entry.name!r} lacks the required supply-chain content hash",
            rule="supply-chain",
            entry=entry,
            remediation="Provide a sha256 content hash in the entry origin metadata.",
        )
    if options.require_explicit_trust and not _trusted(entry, options):
        raise _refusal(
            f"entry {entry.name!r} is in-process trusted code and lacks an "
            "explicit trust decision",
            rule="trust-decision",
            entry=entry,
            remediation=(
                "Add the plugin package or publisher to the trusted registrar "
                "set after an explicit trust review."
            ),
        )
    if entry.status is EntryStatus.WITHDRAWN:
        record = entry.deprecation
        raise _refusal(
            f"entry {entry.name!r} is withdrawn and cannot be registered",
            rule="status-withdrawn",
            entry=entry,
            extra={
                "deprecation_code": record.code if record else "",
                "removal_version": record.removal_version if record else "",
            },
            remediation=(
                record.migration_note
                if record
                else "Load the replacement entry named by the deprecation record."
            ),
        )
    return entry


def _trusted(entry: RegistryEntry, options: RegistryAdmissionOptions) -> bool:
    identities = {
        entry.origin.package,
        entry.origin.publisher,
        f"{entry.origin.publisher}/{entry.origin.package}",
    }
    return not identities.isdisjoint(options.trusted_registrars)


__all__ = ["DEFAULT_FRAMEWORK_VERSION", "RegistryAdmissionOptions", "admit"]

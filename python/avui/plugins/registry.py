"""The unified plugin registry: one entry core, nine typed views.

Bounded, atomic, and deterministic (AVUI-PLG-001…006). Duplicate registration
fails with an error naming both origins; an explicit override emits a
structured diagnostic naming the replaced and replacing entries, retains the
replaced entry in a bounded visible history, and routes an audit-intent
record to the injected audit sink when one is attached (AVUI-PLG-005/006).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
import threading
from types import MappingProxyType
from typing import Any

from avui.errors import ArgumentError, PluginError

from .entries import (
    KINDS,
    RegistryEntry,
    canonical_entry_bytes,
    entry_to_document,
)

MAX_ENTRIES_PER_KIND = 512
MAX_TOTAL_ENTRIES = 2048
MAX_OVERRIDE_HISTORY = 128

_SOURCE = "avui.plugins.registry"


class RegistrationOutcome(str, Enum):
    REGISTERED = "registered"
    OVERRIDDEN = "overridden"


class PluginStatus(str, Enum):
    """Operator lifecycle status of a registered entry (AVUI-PLG-009/013)."""

    ENABLED = "enabled"
    DISABLED = "disabled"
    QUARANTINED = "quarantined"


@dataclass(frozen=True, slots=True)
class OverrideDiagnostic:
    """Structured override diagnostic naming replaced and replacing entries."""

    name: str
    kind: str
    replaced_version: str
    replaced_origin: Mapping[str, Any]
    replacing_version: str
    replacing_origin: Mapping[str, Any]

    def describe(self) -> str:
        return (
            f"override of {self.name!r}: replaced version "
            f"{self.replaced_version!r} from {dict(self.replaced_origin)!r} "
            f"by version {self.replacing_version!r} from "
            f"{dict(self.replacing_origin)!r}"
        )


@dataclass(frozen=True, slots=True)
class RegistrationResult:
    """Success result of one registration."""

    outcome: RegistrationOutcome
    entry: RegistryEntry
    override: OverrideDiagnostic | None = None


@dataclass(frozen=True, slots=True)
class RegistrationAuditRecord:
    """Audit intent for an override or operator status change (PLG-006)."""

    event: str
    kind: str
    name: str
    replaced: Mapping[str, Any] | None = None
    replacing: Mapping[str, Any] | None = None
    status: str = ""

    def to_document(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "event": self.event,
            "kind": self.kind,
            "name": self.name,
        }
        if self.replaced is not None:
            document["replaced"] = dict(self.replaced)
        if self.replacing is not None:
            document["replacing"] = dict(self.replacing)
        if self.status:
            document["status"] = self.status
        return document


AuditSink = Callable[[RegistrationAuditRecord], None]


@dataclass(frozen=True, slots=True)
class ReplacedEntryRecord:
    """One retained replaced entry; visible bounded self-replacement history."""

    entry: RegistryEntry
    override: OverrideDiagnostic


class UnifiedPluginRegistry:
    """Application-scoped unified registry over one Table 14.9 entry core."""

    def __init__(
        self,
        *,
        max_entries_per_kind: int = MAX_ENTRIES_PER_KIND,
        max_total_entries: int = MAX_TOTAL_ENTRIES,
        max_override_history: int = MAX_OVERRIDE_HISTORY,
        audit_sink: AuditSink | None = None,
    ) -> None:
        if type(max_entries_per_kind) is not int or not 1 <= max_entries_per_kind:
            raise ArgumentError(
                "registry per-kind limit must be a positive integer",
                parameter="max_entries_per_kind",
                source=_SOURCE,
            )
        if type(max_total_entries) is not int or not 1 <= max_total_entries:
            raise ArgumentError(
                "registry total limit must be a positive integer",
                parameter="max_total_entries",
                source=_SOURCE,
            )
        if type(max_override_history) is not int or not 1 <= max_override_history:
            raise ArgumentError(
                "registry override-history limit must be a positive integer",
                parameter="max_override_history",
                source=_SOURCE,
            )
        if audit_sink is not None and not callable(audit_sink):
            raise ArgumentError(
                "registry audit sink must be callable or None",
                parameter="audit_sink",
                source=_SOURCE,
            )
        self._max_per_kind = max_entries_per_kind
        self._max_total = max_total_entries
        self._max_history = max_override_history
        self._audit_sink = audit_sink
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, RegistryEntry]] = {kind: {} for kind in KINDS}
        self._history: dict[str, tuple[ReplacedEntryRecord, ...]] = {}
        self._history_dropped = 0
        self._status: dict[str, PluginStatus] = {}
        self._closed = False
        self._batch: list[tuple[str, str, RegistryEntry | None, int]] | None = None

    # -- batch transactions ----------------------------------------------

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Group registrations into one all-or-nothing transaction.

        A failure inside the block rolls back every registration made inside
        it, restoring replaced occupants and truncating retained override
        history, so partial bootstrap can never leave a half-applied plugin.
        """

        with self._lock:
            if self._closed:
                raise PluginError(
                    "registry is closed; no batch can be opened",
                    code="capability.plugin_state",
                    remediation="Construct a new application-scoped registry.",
                )
            previous = self._batch
            self._batch = []
            try:
                yield
            except BaseException:
                for kind, name, previous_entry, history_length in reversed(
                    self._batch
                ):
                    if previous_entry is None:
                        self._entries[kind].pop(name, None)
                        self._status.pop(name, None)
                    else:
                        self._entries[kind][name] = previous_entry
                        records = self._history.get(name, ())
                        if len(records) > history_length:
                            self._history_dropped -= (
                                len(records) - history_length
                            )
                            self._history[name] = records[:history_length]
                    if previous_entry is None:
                        self._history.pop(name, None)
                raise
            finally:
                self._batch = previous

    # -- registration ----------------------------------------------------

    def register(
        self, entry: RegistryEntry, *, context: str = ""
    ) -> RegistrationResult:
        """Register one admitted entry atomically; rejections mutate nothing.

        A duplicate name fails with a structured error naming both origins
        unless ``entry.override_acknowledged`` is set, in which case the
        override is applied, diagnosed, retained, and audited.
        """

        if not isinstance(entry, RegistryEntry):
            raise ArgumentError(
                "registry requires a RegistryEntry",
                parameter="entry",
                source=_SOURCE,
            )
        with self._lock:
            if self._closed:
                raise PluginError(
                    "registry is closed and accepts no further registrations",
                    code="capability.plugin_state",
                    remediation="Construct a new application-scoped registry.",
                )
            bucket = self._entries[entry.kind]
            existing = bucket.get(entry.name)
            if existing is not None and not entry.override_acknowledged:
                raise PluginError(
                    f"duplicate registration of {entry.name!r}: existing origin "
                    f"{existing.origin.to_document()} and incoming origin "
                    f"{entry.origin.to_document()}",
                    code="capability.plugin_registration_failed",
                    context={
                        "rule": "duplicate",
                        "kind": entry.kind,
                        "name": entry.name,
                        "existing_origin": existing.origin.to_document(),
                        "incoming_origin": entry.origin.to_document(),
                    },
                    remediation=(
                        "Register a distinct name, or set "
                        "overrideAcknowledged=true to replace the existing "
                        "entry deliberately."
                    ),
                )
            if existing is None:
                total = sum(len(items) for items in self._entries.values())
                if len(bucket) >= self._max_per_kind:
                    raise PluginError(
                        f"registry kind {entry.kind!r} exceeds its entry limit",
                        code="capability.plugin_registration_failed",
                        context={
                            "rule": "bounds",
                            "kind": entry.kind,
                            "maximum_entries": self._max_per_kind,
                        },
                        remediation="Remove or quarantine entries before adding more.",
                    )
                if total >= self._max_total:
                    raise PluginError(
                        "registry exceeds its total entry limit",
                        code="capability.plugin_registration_failed",
                        context={
                            "rule": "bounds",
                            "maximum_total_entries": self._max_total,
                        },
                        remediation="Remove or quarantine entries before adding more.",
                    )
            replaced_origin = (
                existing.origin.to_document() if existing is not None else None
            )
            override = (
                OverrideDiagnostic(
                    name=entry.name,
                    kind=entry.kind,
                    replaced_version=existing.version,
                    replaced_origin=replaced_origin or {},
                    replacing_version=entry.version,
                    replacing_origin=entry.origin.to_document(),
                )
                if existing is not None
                else None
            )
            previous_history = self._history.get(entry.name, ())
            previous_status = self._status.get(entry.name)
            # Mutate only after every rejection path above has passed.
            bucket[entry.name] = entry
            if override is not None and existing is not None:
                records = (*previous_history, ReplacedEntryRecord(existing, override))
                if len(records) > self._max_history:
                    self._history_dropped += len(records) - self._max_history
                    records = records[-self._max_history :]
                self._history[entry.name] = records
            if self._batch is not None:
                self._batch.append(
                    (entry.kind, entry.name, existing, len(previous_history))
                )
            if self._audit_sink is not None and override is not None:
                try:
                    self._audit_sink(
                        RegistrationAuditRecord(
                            "registry.override",
                            entry.kind,
                            entry.name,
                            replaced=replaced_origin,
                            replacing=entry.origin.to_document(),
                        )
                    )
                except Exception as error:
                    # Fail closed: an unaudited override is not an override.
                    assert existing is not None
                    bucket[entry.name] = existing
                    self._history[entry.name] = previous_history
                    if previous_status is not None:
                        self._status[entry.name] = previous_status
                    raise PluginError(
                        f"override audit intent for {entry.name!r} could not be "
                        "recorded; registration rolled back",
                        code="capability.plugin_registration_failed",
                        context={"kind": entry.kind, "name": entry.name},
                        remediation=(
                            "Correct the injected audit sink and retry the "
                            "registration."
                        ),
                    ) from error
            return RegistrationResult(
                RegistrationOutcome.OVERRIDDEN if override else RegistrationOutcome.REGISTERED,
                entry,
                override,
            )

    # -- status ----------------------------------------------------------

    def set_status(self, name: str, status: PluginStatus) -> None:
        """Enable, disable, or quarantine one registered entry."""

        if not isinstance(status, PluginStatus):
            raise ArgumentError(
                "entry status must be a PluginStatus",
                parameter="status",
                source=_SOURCE,
            )
        with self._lock:
            if self._closed:
                raise PluginError(
                    "registry is closed; entry status is immutable",
                    code="capability.plugin_state",
                    remediation="Construct a new application-scoped registry.",
                )
            entry = self._find(name)
            if entry is None:
                raise PluginError(
                    f"unknown registered entry {name!r}",
                    code="capability.plugin_state",
                    context={"name": name},
                    remediation="List the registry entries and retry.",
                )
            self._status[name] = status
            if self._audit_sink is not None:
                try:
                    self._audit_sink(
                        RegistrationAuditRecord(
                            "registry.status", entry.kind, name, status=status.value
                        )
                    )
                except Exception as error:
                    self._status.pop(name, None)
                    raise PluginError(
                        f"status audit intent for {name!r} could not be recorded; "
                        "status change rolled back",
                        code="capability.plugin_state",
                        context={"name": name},
                        remediation="Correct the injected audit sink and retry.",
                    ) from error

    def status(self, name: str) -> PluginStatus:
        with self._lock:
            if self._find(name) is None:
                raise PluginError(
                    f"unknown registered entry {name!r}",
                    code="capability.plugin_state",
                    context={"name": name},
                    remediation="List the registry entries and retry.",
                )
            return self._status.get(name, PluginStatus.ENABLED)

    def statuses(self) -> Mapping[str, str]:
        """Deterministic operator-status mapping over all registered names."""

        with self._lock:
            return MappingProxyType(
                {name: status.value for name, status in sorted(self._status.items())}
            )

    # -- views -----------------------------------------------------------

    def view(self, kind: str) -> "RegistryView":
        """Return the typed view for one of the nine kinds."""

        if kind not in self._entries:
            raise ArgumentError(
                f"unknown registry kind {kind!r}",
                parameter="kind",
                source=_SOURCE,
                context={"allowed": list(KINDS)},
            )
        return RegistryView(self, kind)

    def __len__(self) -> int:
        with self._lock:
            return sum(len(items) for items in self._entries.values())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and self._find(name) is not None

    def entry(self, name: str) -> RegistryEntry:
        with self._lock:
            found = self._find(name)
            if found is None:
                raise PluginError(
                    f"unknown registered entry {name!r}",
                    code="capability.plugin_state",
                    context={"name": name},
                    remediation="List the registry entries and retry.",
                )
            return found

    def _find(self, name: str) -> RegistryEntry | None:
        if not isinstance(name, str):
            return None
        for items in self._entries.values():
            found = items.get(name)
            if found is not None:
                return found
        return None

    def listing(self) -> tuple[RegistryEntry, ...]:
        """Deterministic listing: (priority, name) order per Table 14.9."""

        with self._lock:
            ordered = sorted(
                (item for items in self._entries.values() for item in items.values()),
                key=lambda item: (item.priority, item.name),
            )
        return tuple(ordered)

    def override_history(self, name: str) -> tuple[ReplacedEntryRecord, ...]:
        with self._lock:
            return tuple(self._history.get(name, ()))

    @property
    def override_history_dropped(self) -> int:
        """Count of visible-evicted replaced-entry records (bounded retention)."""

        return self._history_dropped

    def documents(self) -> Mapping[str, Mapping[str, Mapping[str, Any]]]:
        """Inert canonical catalog of every entry document, by kind and name."""

        with self._lock:
            return MappingProxyType(
                {
                    kind: MappingProxyType(
                        {name: entry_to_document(entry) for name, entry in sorted(items.items())}
                    )
                    for kind, items in self._entries.items()
                }
            )

    def canonical_bytes(self) -> str:
        """Deterministic canonical byte projection of the full catalog."""

        with self._lock:
            parts = [
                canonical_entry_bytes(entry)
                for entry in self.listing()
            ]
        return "".join(parts)

    # -- teardown --------------------------------------------------------

    def close(self) -> None:
        """Release every factory owner; idempotent; the registry is inert after."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            for items in self._entries.values():
                for name, entry in items.items():
                    if entry.factory is not None:
                        items[name] = _released(entry)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"UnifiedPluginRegistry(entries={len(self)}, "
            f"closed={self._closed})"
        )


def _released(entry: RegistryEntry) -> RegistryEntry:
    return RegistryEntry(
        kind=entry.kind,
        name=entry.name,
        version=entry.version,
        framework=entry.framework,
        capabilities=entry.capabilities,
        origin=entry.origin,
        config_schema=entry.config_schema,
        factory_status=entry.factory_status,
        api_stability=entry.api_stability,
        trust_isolation=entry.trust_isolation,
        priority=entry.priority,
        summary=entry.summary,
        status=entry.status,
        override_acknowledged=entry.override_acknowledged,
        deprecation=entry.deprecation,
        factory=None,
        source=entry.source,
    )


class RegistryView:
    """Typed view over one of the nine registry kinds."""

    def __init__(self, registry: UnifiedPluginRegistry, kind: str) -> None:
        self._registry = registry
        self.kind = kind

    def __len__(self) -> int:
        with self._registry._lock:
            return len(self._registry._entries[self.kind])

    def __iter__(self) -> Iterator[RegistryEntry]:
        return iter(self.entries())

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        with self._registry._lock:
            return name in self._registry._entries[self.kind]

    def get(self, name: str) -> RegistryEntry | None:
        with self._registry._lock:
            return self._registry._entries[self.kind].get(name)

    def require(self, name: str) -> RegistryEntry:
        found = self.get(name)
        if found is None:
            raise PluginError(
                f"unknown registered {self.kind} entry {name!r}",
                code="capability.plugin_state",
                context={"kind": self.kind, "name": name},
                remediation="List the registry entries and retry.",
            )
        return found

    def names(self) -> tuple[str, ...]:
        with self._registry._lock:
            return tuple(sorted(self._registry._entries[self.kind]))

    def entries(self) -> tuple[RegistryEntry, ...]:
        """Deterministic (priority, name) ordered view listing."""

        with self._registry._lock:
            ordered = sorted(
                self._registry._entries[self.kind].values(),
                key=lambda item: (item.priority, item.name),
            )
        return tuple(ordered)


__all__ = [
    "MAX_ENTRIES_PER_KIND",
    "MAX_OVERRIDE_HISTORY",
    "MAX_TOTAL_ENTRIES",
    "AuditSink",
    "OverrideDiagnostic",
    "PluginStatus",
    "ReplacedEntryRecord",
    "RegistrationAuditRecord",
    "RegistrationOutcome",
    "RegistrationResult",
    "RegistryView",
    "UnifiedPluginRegistry",
]

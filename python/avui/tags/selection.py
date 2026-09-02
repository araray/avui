"""Application-scoped named live/frozen selection sets.

Selection sets turn shared tag queries into stable, addressable control
objects. Frozen sets retain captured widget IDs and report later unmounts as
dangling; live sets lazily refresh from the tag-index generation and revise
only when identity membership changes (AVUI-TAG-016/017/018).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any
import weakref

from avui.core import (
    Address,
    AddressError,
    address_to_string,
    parse_address,
)
from avui.errors import WidgetError
from avui.runtime.application import Application

from .index import QueryPlan, QueryResult, TagIndex
from .model import Provenance
from .predicate import (
    DiagnosticSeverity,
    Matcher,
    TaggableNode,
    compile_widget_targeting,
)

_UINT32_MAX = 2**32 - 1
_UINT64_MAX = 2**64 - 1
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


class SelectionMode(str, Enum):
    LIVE = "live"
    FROZEN = "frozen"


class SelectionError(WidgetError):
    """A named-selection identity, query, resolution, or schema failure."""


@dataclass(frozen=True, slots=True)
class SelectionMember:
    widget: str
    address: str
    reasons: tuple[str, ...]
    rank: int

    def to_json(self) -> dict[str, Any]:
        return {
            "address": self.address,
            "rank": self.rank,
            "reasons": list(self.reasons),
            "widget": self.widget,
        }


@dataclass(frozen=True, slots=True)
class SelectionStats:
    matched: int = 0
    dangling: int = 0


SelectionAddressResolver = Callable[[TaggableNode], str]


def _checked_uint32(value: int, field: str) -> int:
    if type(value) is not int or not 0 <= value <= _UINT32_MAX:
        raise SelectionError(
            f"selection.schema: {field!r} exceeds uint32 range "
            "(avui.selection/v1)"
        )
    return value


def _checked_uint64(value: int, field: str) -> int:
    if type(value) is not int or not 0 <= value <= _UINT64_MAX:
        raise SelectionError(
            f"selection.schema: {field!r} exceeds uint64 range "
            "(avui.selection/v1)"
        )
    return value


def _checked_int64(value: int, field: str) -> int:
    if type(value) is not int or not _INT64_MIN <= value <= _INT64_MAX:
        raise SelectionError(
            f"selection.schema: {field!r} exceeds int64 range "
            "(avui.selection/v1)"
        )
    return value


def _compile_failure(query: str, index: TagIndex) -> Matcher:
    compiled = compile_widget_targeting(query, index.types)
    if compiled.matcher is not None:
        return compiled.matcher
    for diagnostic in compiled.diagnostics:
        if diagnostic.severity is not DiagnosticSeverity.ERROR:
            continue
        position = "" if diagnostic.position is None else f" at {diagnostic.position}"
        raise SelectionError(
            f"selection.query: {diagnostic.code}{position}: {diagnostic.message}"
        )
    raise SelectionError("selection.query: query compilation failed")


def _well_formed_text(value: str) -> bool:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return True


class SelectionSet:
    """One immutable-identity named selection with observable membership."""

    SCHEMA = "avui.selection/v1"

    def __init__(
        self,
        identifier: str,
        name: str,
        address: str,
        mode: SelectionMode,
        matcher: Matcher,
        provenance: Provenance,
        created_sequence: int,
        created_timestamp_ms: int,
        index: TagIndex,
        address_resolver: SelectionAddressResolver,
    ) -> None:
        self._identifier = identifier
        self._name = name
        self._address = address
        self._mode = mode
        self._matcher = matcher
        self._provenance = provenance
        self._created_sequence = _checked_uint64(created_sequence, "created.seq")
        self._created_timestamp_ms = _checked_int64(
            created_timestamp_ms, "created.ts_ms"
        )
        self._index = index
        self._address_resolver = address_resolver
        self._revision = 0
        self._generation = 0
        self._members: tuple[SelectionMember, ...] = ()
        self._query_plan = QueryPlan()

    @property
    def id(self) -> str:
        return self._identifier

    @property
    def name(self) -> str:
        return self._name

    @property
    def address(self) -> str:
        return self._address

    @property
    def mode(self) -> SelectionMode:
        return self._mode

    @property
    def query(self) -> str:
        return self._matcher.normalized_text

    @property
    def provenance(self) -> Provenance:
        return self._provenance

    @property
    def created_sequence(self) -> int:
        return self._created_sequence

    @property
    def created_timestamp_ms(self) -> int:
        return self._created_timestamp_ms

    def _resolve_members(self, result: QueryResult) -> tuple[SelectionMember, ...]:
        selection_address = parse_address(self._address)
        resolved: list[SelectionMember] = []
        for node in result.nodes:
            rank = self._index.document_rank(node)
            if rank is None:
                raise SelectionError(
                    "selection.resolve: query returned an unmounted widget "
                    f"{node.identifier!r}"
                )
            member_address = "<resolver failed>"
            try:
                member_address = self._address_resolver(node)
                parsed_member = parse_address(member_address)
            except (AddressError, TypeError) as error:
                raise SelectionError(
                    f"selection.resolve: widget {node.identifier!r} produced "
                    f"invalid address {member_address!r}"
                ) from error
            if (
                parsed_member.app != selection_address.app
                or parsed_member.object_class != "widget"
                or parsed_member.chain[-1][1] != node.identifier
            ):
                raise SelectionError(
                    f"selection.resolve: widget {node.identifier!r} address "
                    "does not identify that widget in Application "
                    f"{selection_address.app!r}"
                )
            resolved.append(
                SelectionMember(
                    node.identifier,
                    address_to_string(parsed_member),
                    self._matcher.match_reasons(node),
                    _checked_uint32(rank, "members.rank"),
                )
            )
        _checked_uint32(len(resolved), "stats.matched")
        return tuple(resolved)

    def _resolve_initial(self) -> None:
        result = self._index.query(self._matcher)
        self._generation = _checked_uint64(result.plan.generation, "generation")
        self._query_plan = result.plan
        self._members = self._resolve_members(result)

    def _refresh_live(self) -> None:
        if self._mode is not SelectionMode.LIVE or (
            self._generation == self._index.generation
            and not self._matcher.observes_runtime_state
        ):
            return
        result = self._index.query(self._matcher)
        members = self._resolve_members(result)
        old_ids = tuple(sorted(member.widget for member in self._members))
        new_ids = tuple(sorted(member.widget for member in members))
        if old_ids != new_ids:
            self._revision = _checked_uint64(self._revision + 1, "revision")
        self._members = members
        self._generation = _checked_uint64(result.plan.generation, "generation")
        self._query_plan = result.plan

    def _current_stats(self) -> SelectionStats:
        dangling = 0
        if self._mode is SelectionMode.FROZEN:
            dangling = sum(
                self._index.find(member.widget) is None for member in self._members
            )
        return SelectionStats(
            _checked_uint32(len(self._members) - dangling, "stats.matched"),
            _checked_uint32(dangling, "stats.dangling"),
        )

    @property
    def revision(self) -> int:
        self._refresh_live()
        return self._revision

    @property
    def generation(self) -> int:
        self._refresh_live()
        return self._generation

    @property
    def members(self) -> tuple[SelectionMember, ...]:
        self._refresh_live()
        return self._members

    @property
    def stats(self) -> SelectionStats:
        self._refresh_live()
        return self._current_stats()

    @property
    def query_plan(self) -> QueryPlan:
        self._refresh_live()
        return self._query_plan

    def contains(self, widget_id: str) -> bool:
        if not isinstance(widget_id, str):
            raise TypeError("selection widget id must be a string")
        self._refresh_live()
        return any(member.widget == widget_id for member in self._members)

    def to_json(self) -> dict[str, Any]:
        self._refresh_live()
        stats = self._current_stats()
        return {
            "$schema": self.SCHEMA,
            "address": self._address,
            "created": {
                "seq": self._created_sequence,
                "ts_ms": self._created_timestamp_ms,
            },
            "generation": self._generation,
            "id": self._identifier,
            "members": [member.to_json() for member in self._members],
            "mode": self._mode.value,
            "name": self._name,
            "provenance": self._provenance.value,
            "query": self._matcher.normalized_text,
            "revision": self._revision,
            "stats": {"dangling": stats.dangling, "matched": stats.matched},
        }


class SelectionManager:
    """The sole named-selection registry admitted by one Application."""

    def __init__(
        self,
        application: Application,
        index: TagIndex,
        address_resolver: SelectionAddressResolver,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("selection registry requires an Application")
        if not isinstance(index, TagIndex):
            raise TypeError("selection registry requires a TagIndex")
        if not callable(address_resolver):
            raise SelectionError("selection.registry: address resolver is required")
        if not application._claim_selection_manager():
            raise SelectionError(
                "selection.registry: Application already has a selection manager"
            )
        self._application: Application | None = application
        self._index: TagIndex | None = index
        self._address_resolver: SelectionAddressResolver | None = address_resolver
        self._by_id: dict[str, SelectionSet] = {}
        self._id_by_name: dict[str, str] = {}
        self._closed = False
        self._claim_finalizer: weakref.finalize[[], SelectionManager] | None = (
            weakref.finalize(self, application._release_selection_manager)
        )

    def _ensure_open(self) -> None:
        if self._closed:
            raise SelectionError("selection.registry: registry is closed")

    def create(
        self,
        identifier: str,
        name: str,
        mode: SelectionMode,
        query: str,
        provenance: Provenance = Provenance.CODE,
    ) -> SelectionSet:
        self._ensure_open()
        application = self._application
        index = self._index
        address_resolver = self._address_resolver
        if application is None or index is None or address_resolver is None:
            raise SelectionError("selection.registry: registry is closed")
        if not isinstance(identifier, str) or not isinstance(name, str):
            raise TypeError("selection id and name must be strings")
        if not isinstance(mode, SelectionMode):
            raise TypeError("selection mode must be a SelectionMode")
        if not isinstance(query, str):
            raise TypeError("selection query must be a string")
        if not isinstance(provenance, Provenance):
            raise TypeError("selection provenance must be a Provenance")
        if not identifier or not name:
            raise SelectionError(
                "selection.identity: id and name must both be non-empty"
            )
        if not _well_formed_text(name):
            raise SelectionError(
                "selection.identity: name must be well-formed UTF-8"
            )
        existing = self._by_id.get(identifier)
        if existing is not None:
            raise SelectionError(
                "selection.duplicate-id: existing claimant "
                f"{{id={existing.id!r}, name={existing.name!r}}}, incoming "
                f"claimant {{id={identifier!r}, name={name!r}}}"
            )
        existing_id = self._id_by_name.get(name)
        if existing_id is not None:
            existing = self._by_id[existing_id]
            raise SelectionError(
                "selection.duplicate-name: existing claimant "
                f"{{id={existing.id!r}, name={existing.name!r}}}, incoming "
                f"claimant {{id={identifier!r}, name={name!r}}}"
            )

        matcher = _compile_failure(query, index)
        try:
            address = address_to_string(
                Address(
                    application.app_id,
                    (("selection", identifier),),
                )
            )
        except AddressError as error:
            raise SelectionError(
                f"selection.identity: id {identifier!r} cannot form an avui address"
            ) from error

        selection = SelectionSet(
            identifier,
            name,
            address,
            mode,
            matcher,
            provenance,
            application.next_sequence(),
            application.clock.now_ms,
            index,
            address_resolver,
        )
        selection._resolve_initial()
        self._id_by_name[name] = identifier
        self._by_id[identifier] = selection
        return selection

    def live(
        self,
        name: str,
        query: str,
        provenance: Provenance = Provenance.CODE,
    ) -> SelectionSet:
        return self.create(name, name, SelectionMode.LIVE, query, provenance)

    def freeze(
        self,
        name: str,
        query: str,
        provenance: Provenance = Provenance.CODE,
    ) -> SelectionSet:
        return self.create(name, name, SelectionMode.FROZEN, query, provenance)

    def find_by_id(self, identifier: str) -> SelectionSet | None:
        if not isinstance(identifier, str):
            raise TypeError("selection id must be a string")
        self._ensure_open()
        return self._by_id.get(identifier)

    @property
    def identifiers(self) -> tuple[str, ...]:
        """Return every named selection ID in deterministic order."""

        self._ensure_open()
        return tuple(sorted(self._by_id))

    def find_by_name(self, name: str) -> SelectionSet | None:
        if not isinstance(name, str):
            raise TypeError("selection name must be a string")
        self._ensure_open()
        identifier = self._id_by_name.get(name)
        return None if identifier is None else self._by_id[identifier]

    def at_id(self, identifier: str) -> SelectionSet:
        selection = self.find_by_id(identifier)
        if selection is None:
            raise SelectionError(f"selection.lookup: unknown id {identifier!r}")
        return selection

    def at_name(self, name: str) -> SelectionSet:
        selection = self.find_by_name(name)
        if selection is None:
            raise SelectionError(f"selection.lookup: unknown name {name!r}")
        return selection

    def remove_by_id(self, identifier: str) -> bool:
        if not isinstance(identifier, str):
            raise TypeError("selection id must be a string")
        self._ensure_open()
        selection = self._by_id.pop(identifier, None)
        if selection is None:
            return False
        del self._id_by_name[selection.name]
        return True

    @property
    def size(self) -> int:
        self._ensure_open()
        return len(self._by_id)

    def __len__(self) -> int:
        return self.size

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._by_id.clear()
        self._id_by_name.clear()
        self._application = None
        self._index = None
        self._address_resolver = None
        finalizer, self._claim_finalizer = self._claim_finalizer, None
        if finalizer is not None:
            finalizer()

    def __enter__(self) -> SelectionManager:
        self._ensure_open()
        return self

    def __exit__(
        self,
        exc_type: object,
        exc_value: object,
        traceback: object,
    ) -> None:
        self.close()


__all__ = [
    "SelectionAddressResolver",
    "SelectionError",
    "SelectionManager",
    "SelectionMember",
    "SelectionMode",
    "SelectionSet",
    "SelectionStats",
]

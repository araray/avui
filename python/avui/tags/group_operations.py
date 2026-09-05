"""Uniform group operations over queries and selections.

Each invocation snapshots stable widget IDs and addresses in document order,
then validates, mutates, and accounts for every target independently. The
state, heterogeneous property-assignment, focus-first, style-class, and
command/provider-refresh rows of Table 9.8 share the same resolution and
result engine (AVUI-TAG-019…023). Local initiators keep application
authority; externally initiated command requests consult the
group-authority seam of :mod:`avui.tags.group_authority` (AVUI-TAG-022).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from itertools import count
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from avui.core import (
    Enablement,
    Lifecycle,
    Visibility,
    encode_segment,
    parse_address,
)
from avui.errors import WidgetError

from .index import TagIndex
from .model import Provenance, Tag, validate_assignment
from .predicate import DiagnosticSeverity, Matcher, compile_widget_targeting
from .selection import SelectionSet

if TYPE_CHECKING:
    from avui.persistence import Redactor, SnapshotSection
    from avui.persistence.export import ExportRequest
    from avui.widget.property import JsonValue
    from avui.widget.tree import WidgetTree
    from avui.widget.widget import Widget

    from .group_authority import GroupAuthorizationDecision, GroupCommandAuthority

_UINT32_MAX = 2**32 - 1

# The group export row of Table 9.8 routes through each member's registered
# `model.export` command, so worker-side streaming, overwrite policy, and
# per-export audit records stay owned by the canonical export machinery.
GROUP_EXPORT_COMMAND = "model.export"

# Group snapshot fragments serialize through the same section schema the
# runtime persistence host uses for declared widget fields (AVUI-SER-002/003).
GROUP_SNAPSHOT_SECTION_SCHEMA = "avui.widgets/v1"
GROUP_SNAPSHOT_SECTION_VERSION = 1

_EXPORT_TRACE_LOCK = Lock()
_EXPORT_TRACE_SEQUENCE = count(1)


class GroupTargetStatus(str, Enum):
    APPLIED = "applied"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class GroupTargetRecord:
    address: str
    status: GroupTargetStatus
    code: str
    message: str

    def to_json(self) -> dict[str, str]:
        return {
            "address": self.address,
            "code": self.code,
            "message": self.message,
            "status": self.status.value,
        }


@dataclass(frozen=True, slots=True)
class GroupResult:
    requested: int
    applied: int
    skipped: int
    failed: int
    records: tuple[GroupTargetRecord, ...]

    @property
    def fully_accounted(self) -> bool:
        return (
            self.requested == self.applied + self.skipped + self.failed
            and self.requested == len(self.records)
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "failed": self.failed,
            "records": [record.to_json() for record in self.records],
            "requested": self.requested,
            "skipped": self.skipped,
        }


@dataclass(frozen=True, slots=True)
class GroupSnapshotResult:
    """Per-target accounting plus the captured declared-field section."""

    accounting: GroupResult
    section: SnapshotSection

    def to_json(self) -> dict[str, Any]:
        return {
            "accounting": self.accounting.to_json(),
            "section": self.section.to_json(),
        }


class GroupOperationError(WidgetError):
    """A request-wide group-operation preflight or resolution failure."""


@dataclass(frozen=True, slots=True)
class _Target:
    identifier: str
    address: str
    rank: int
    selection_address: str | None = None


@dataclass(frozen=True, slots=True)
class _TargetOutcome:
    status: GroupTargetStatus
    code: str
    message: str


GroupTarget = SelectionSet | str
_CheckedOperation = Callable[["Widget", _Target], _TargetOutcome]


def _query_failure(query: str, index: TagIndex) -> Matcher:
    compiled = compile_widget_targeting(query, index.types)
    if compiled.matcher is not None:
        return compiled.matcher
    for diagnostic in compiled.diagnostics:
        if diagnostic.severity is not DiagnosticSeverity.ERROR:
            continue
        position = "" if diagnostic.position is None else f" at {diagnostic.position}"
        raise GroupOperationError(
            f"tag.group.query: {diagnostic.code}{position}: {diagnostic.message}"
        )
    raise GroupOperationError("tag.group.query: query compilation failed")


def _next_export_trace() -> str:
    with _EXPORT_TRACE_LOCK:
        return f"tag-group-export-{next(_EXPORT_TRACE_SEQUENCE)}"


def _checked_export_trace(trace_id: str | None) -> str:
    if trace_id is None:
        return _next_export_trace()
    if (
        not isinstance(trace_id, str)
        or not trace_id
        or "\x00" in trace_id
        or len(trace_id.encode("utf-8")) > 256
    ):
        raise GroupOperationError(
            "tag.group.export_trace: trace id must be non-empty bounded text"
        )
    return trace_id


def _view_id_from_address(raw: str) -> str:
    address = parse_address(raw)
    return next(
        (
            identifier
            for object_class, identifier in address.chain
            if object_class == "view"
        ),
        "",
    )


class GroupOperations:
    """Apply local-authority operations through one isolated batch engine."""

    def __init__(self, tree: WidgetTree) -> None:
        # Imported lazily because WidgetTree itself consumes ``avui.tags``.
        from avui.widget.tree import WidgetTree

        if not isinstance(tree, WidgetTree):
            raise TypeError("group operations require a WidgetTree")
        self._tree = tree

    def _resolve_selection(self, selection: SelectionSet) -> tuple[_Target, ...]:
        return tuple(
            _Target(
                member.widget,
                member.address,
                member.rank,
                selection.address,
            )
            for member in selection.members
        )

    def _resolve_query(self, query: str) -> tuple[_Target, ...]:
        index = self._tree.tag_index
        if index is None:
            raise GroupOperationError("tag.group.index: WidgetTree has no tag index")
        matcher = _query_failure(query, index)
        result = index.query(matcher)
        targets: list[_Target] = []
        for node in result.nodes:
            rank = index.document_rank(node)
            if rank is None or not 0 <= rank <= _UINT32_MAX:
                raise GroupOperationError(
                    "tag.group.rank: target has no uint32 document rank"
                )
            widget = self._tree.find(node.identifier)
            address = (
                widget.address
                if widget is not None
                else self._tree.address_prefix + encode_segment(node.identifier)
            )
            targets.append(_Target(node.identifier, address, rank))
        return tuple(targets)

    def _resolve(self, target: GroupTarget) -> tuple[_Target, ...]:
        if isinstance(target, SelectionSet):
            return self._resolve_selection(target)
        if isinstance(target, str):
            return self._resolve_query(target)
        raise TypeError("group target must be a query string or SelectionSet")

    def _apply_checked(
        self,
        targets: tuple[_Target, ...],
        operation: _CheckedOperation,
    ) -> GroupResult:
        records: list[GroupTargetRecord] = []
        applied = skipped = failed = 0
        for target in targets:
            widget = self._tree.find(target.identifier)
            if widget is None or widget.lifecycle is not Lifecycle.MOUNTED:
                skipped += 1
                records.append(
                    GroupTargetRecord(
                        target.address,
                        GroupTargetStatus.SKIPPED,
                        "tag.group.target_unmounted",
                        "target is not MOUNTED; skipped",
                    )
                )
                continue
            if widget.address != target.address:
                failed += 1
                records.append(
                    GroupTargetRecord(
                        target.address,
                        GroupTargetStatus.FAILED,
                        "tag.group.address_mismatch",
                        "stable ID resolves to a different widget address",
                    )
                )
                continue
            try:
                outcome = operation(widget, target)
            except BaseException as error:
                failed += 1
                detail = (
                    f": {error}" if isinstance(error, Exception) and str(error) else ""
                )
                records.append(
                    GroupTargetRecord(
                        target.address,
                        GroupTargetStatus.FAILED,
                        "tag.group.target_error",
                        f"target operation failed{detail}",
                    )
                )
                continue
            if outcome.status is GroupTargetStatus.APPLIED:
                applied += 1
            elif outcome.status is GroupTargetStatus.SKIPPED:
                skipped += 1
            else:
                failed += 1
            records.append(
                GroupTargetRecord(
                    target.address,
                    outcome.status,
                    outcome.code,
                    outcome.message,
                )
            )
        return GroupResult(len(targets), applied, skipped, failed, tuple(records))

    def _apply(
        self,
        targets: tuple[_Target, ...],
        success_message: str,
        operation: Callable[[Widget], object],
    ) -> GroupResult:
        def checked(widget: Widget, _target: _Target) -> _TargetOutcome:
            operation(widget)
            return _TargetOutcome(
                GroupTargetStatus.APPLIED,
                "tag.group.applied",
                success_message,
            )

        return self._apply_checked(targets, checked)

    def set_visibility(
        self,
        target: GroupTarget,
        value: Visibility,
    ) -> GroupResult:
        if not isinstance(value, Visibility):
            raise GroupOperationError(
                "tag.group.invalid_visibility: value is outside the visibility "
                "dimension"
            )
        targets = self._resolve(target)
        return self._apply(
            targets,
            f"visibility set to {value.value}",
            lambda widget: widget.set_visibility(value),
        )

    def show(self, target: GroupTarget) -> GroupResult:
        return self.set_visibility(target, Visibility.VISIBLE)

    def hide(self, target: GroupTarget) -> GroupResult:
        return self.set_visibility(target, Visibility.HIDDEN)

    def collapse(self, target: GroupTarget) -> GroupResult:
        return self.set_visibility(target, Visibility.COLLAPSED)

    def set_enablement(
        self,
        target: GroupTarget,
        value: Enablement,
    ) -> GroupResult:
        if not isinstance(value, Enablement):
            raise GroupOperationError(
                "tag.group.invalid_enablement: value is outside the enablement "
                "dimension"
            )
        targets = self._resolve(target)
        return self._apply(
            targets,
            f"enablement set to {value.value}",
            lambda widget: widget.set_enablement(value),
        )

    def enable(self, target: GroupTarget) -> GroupResult:
        return self.set_enablement(target, Enablement.ENABLED)

    def disable(self, target: GroupTarget) -> GroupResult:
        return self.set_enablement(target, Enablement.DISABLED)

    def set_property(
        self,
        target: GroupTarget,
        property_name: str,
        value: JsonValue,
    ) -> GroupResult:
        if not isinstance(property_name, str) or not property_name:
            raise GroupOperationError(
                "tag.group.property_name: property name must be non-empty"
            )

        # Imported lazily to preserve the tags/widget package boundary during
        # module initialization. Each target receives its own copy, matching
        # the C++ const-json contract even for custom Python decoders.
        from avui.widget.property import PropertyAssignStatus, PropertyError

        requested_value = deepcopy(value)
        targets = self._resolve(target)

        def assign(widget: Widget, _target: _Target) -> _TargetOutcome:
            declared = widget.properties.find(property_name)
            if declared is None:
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.property_missing",
                    f"target does not declare property {property_name!r}",
                )
            try:
                assigned = declared.assign_json(deepcopy(requested_value))
            except PropertyError as error:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.property_invalid",
                    str(error),
                )
            if assigned is PropertyAssignStatus.REJECTED:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.property_rejected",
                    f"property {property_name!r} rejected observer notification",
                )
            message = (
                f"property {property_name!r} assigned"
                if assigned is PropertyAssignStatus.CHANGED
                else f"property {property_name!r} already held the requested value"
            )
            return _TargetOutcome(
                GroupTargetStatus.APPLIED,
                "tag.group.applied",
                message,
            )

        return self._apply_checked(targets, assign)

    def focus_first_eligible(self, target: GroupTarget) -> GroupResult:
        targets = self._resolve(target)
        manager = self._tree.focus_manager
        active_scope = None if manager is None else manager.active_scope
        if manager is None or active_scope is None or active_scope.root is None:
            raise GroupOperationError(
                "tag.group.focus_scope: an active focus scope is required"
            )

        attempted = False
        eligible_found = False

        def focus(widget: Widget, _target: _Target) -> _TargetOutcome:
            nonlocal attempted, eligible_found
            if attempted:
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.focus_not_selected",
                    "an earlier eligible target was selected",
                )
            if not manager.eligible(widget):
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.focus_ineligible",
                    "target is not focus eligible",
                )

            eligible_found = True
            attempted = True
            if not manager.request_focus(widget, "tag-group-focus-first-eligible"):
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.focus_rejected",
                    "the first eligible target rejected focus",
                )
            return _TargetOutcome(
                GroupTargetStatus.APPLIED,
                "tag.group.applied",
                "focused the first eligible target",
            )

        result = self._apply_checked(targets, focus)
        if not eligible_found:
            self._tree.diagnose("tag.group.no_eligible_focus")
        return result

    def apply_style_class(
        self,
        target: GroupTarget,
        tag: str,
    ) -> GroupResult:
        parsed = Tag.parse(tag, "group style class")
        validate_assignment(parsed, Provenance.CODE)
        return self._set_style_class(self._resolve(target), parsed, True)

    def remove_style_class(
        self,
        target: GroupTarget,
        tag: str,
    ) -> GroupResult:
        parsed = Tag.parse(tag, "group style class")
        validate_assignment(parsed, Provenance.CODE)
        return self._set_style_class(self._resolve(target), parsed, False)

    def _set_style_class(
        self,
        targets: tuple[_Target, ...],
        tag: Tag,
        present: bool,
    ) -> GroupResult:
        action = "applied" if present else "removed"

        def update(widget: Widget) -> bool:
            if present:
                return widget.assign_tag(tag, Provenance.CODE)
            return widget.unassign_tag(tag, Provenance.CODE)

        return self._apply(
            targets,
            f"style class {tag.text!r} {action}",
            update,
        )

    def invoke_command(
        self,
        target: GroupTarget,
        command: str,
        args: JsonValue = None,
        authority: GroupCommandAuthority | None = None,
    ) -> GroupResult:
        targets = self._resolve(target)
        registry = self._tree.command_registry
        if registry is None:
            raise GroupOperationError(
                "tag.group.command_registry: WidgetTree has no command registry"
            )
        if not isinstance(command, str) or not command:
            raise GroupOperationError(
                "tag.group.command_name: command name must be non-empty"
            )
        valid, validation_error = registry.validate_invocation(command, args)
        if not valid:
            raise GroupOperationError(f"tag.group.command: {validation_error}")
        # Imported lazily to keep the tags package import order acyclic
        # (group_authority consumes this module's GroupOperationError).
        from .group_authority import (
            MAX_GROUP_COMMAND_TARGETS,
            GroupCommandAuthority,
            LocalGroupAuthority,
        )
        if len(targets) > MAX_GROUP_COMMAND_TARGETS:
            raise GroupOperationError(
                f"tag.group.size: group command requests are bounded to "
                f"{MAX_GROUP_COMMAND_TARGETS} targets; "
                f"{len(targets)} resolved"
            )
        if authority is None:
            authority = LocalGroupAuthority()
        elif not isinstance(authority, GroupCommandAuthority):
            raise GroupOperationError(
                "tag.group.authority: authority must provide authorize()"
            )
        # AVUI-TAG-022: externally initiated requests authorize the derived
        # grant per target. The plan is computed before any mutation and every
        # target rechecks at its own mutation point, so revocation between
        # plan and mutation executes nothing and authority that widens after
        # the plan never resurrects a target the plan denied. Local
        # initiators keep application authority and never consult this layer.
        from avui.commands import CommandContext, CommandStatus, GroupMember

        grant = ""
        effective_authority: GroupCommandAuthority = authority
        plan_decisions: dict[str, GroupAuthorizationDecision] | None = None
        if not isinstance(authority, LocalGroupAuthority):
            from .group_authority import (
                GroupAuthorityVerdict,
                required_group_grant,
            )

            grant = required_group_grant(registry, command)
            plan_decisions = {
                member.address: effective_authority.authorize(
                    grant, member.address
                )
                for member in targets
            }

        focus_manager = self._tree.focus_manager
        active_scope = None if focus_manager is None else focus_manager.active_scope
        scope_id = "" if active_scope is None else active_scope.id

        def invoke(widget: Widget, member: _Target) -> _TargetOutcome:
            if plan_decisions is not None:
                recheck = effective_authority.authorize(grant, member.address)
                plan = plan_decisions[member.address]
                if plan.verdict is GroupAuthorityVerdict.DENIED:
                    return _TargetOutcome(
                        GroupTargetStatus.FAILED,
                        "tag.group.capability_denied",
                        plan.reason or "grant is not active for this target",
                    )
                if plan.verdict is GroupAuthorityVerdict.CONSENT_REQUIRED:
                    return _TargetOutcome(
                        GroupTargetStatus.FAILED,
                        "tag.group.consent_required",
                        plan.reason,
                    )
                if recheck.verdict is GroupAuthorityVerdict.DENIED:
                    return _TargetOutcome(
                        GroupTargetStatus.FAILED,
                        "tag.group.capability_denied",
                        recheck.reason,
                    )
                if recheck.verdict is GroupAuthorityVerdict.CONSENT_REQUIRED:
                    return _TargetOutcome(
                        GroupTargetStatus.FAILED,
                        "tag.group.consent_required",
                        recheck.reason,
                    )
            context = CommandContext(
                target=widget,
                view_id=_view_id_from_address(widget.address),
                scope_id=scope_id,
                group_member=GroupMember(
                    member.address,
                    member.rank,
                    member.selection_address,
                ),
            )
            result = registry.invoke(command, args, context)
            if result.status is CommandStatus.COMPLETED:
                return _TargetOutcome(
                    GroupTargetStatus.APPLIED,
                    "tag.group.applied",
                    f"command {command!r} completed",
                )
            if result.status is CommandStatus.PENDING:
                return _TargetOutcome(
                    GroupTargetStatus.APPLIED,
                    "tag.group.applied",
                    f"command {command!r} is pending",
                )
            if result.status is CommandStatus.DISABLED:
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.command_disabled",
                    result.error,
                )
            if result.status is CommandStatus.CANCELLED:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.command_cancelled",
                    result.error,
                )
            if result.status is CommandStatus.FAILED:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.command_failed",
                    result.error,
                )
            if result.status is CommandStatus.UNKNOWN:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.command_unavailable",
                    result.error,
                )
            return _TargetOutcome(
                GroupTargetStatus.FAILED,
                "tag.group.command_failed",
                "command returned an invalid status",
            )

        return self._apply_checked(targets, invoke)

    def refresh_providers(self, target: GroupTarget) -> GroupResult:
        targets = self._resolve(target)
        bindings = self._tree.binding_engine
        providers = self._tree.provider_manager
        if bindings is None or providers is None:
            raise GroupOperationError(
                "tag.group.provider_services: WidgetTree has no binding/provider "
                "services"
            )

        from avui.data import ProviderRefreshResult, ProviderRefreshStatus

        refreshed: dict[str, ProviderRefreshResult] = {}

        def refresh(widget: Widget, _member: _Target) -> _TargetOutcome:
            provider_ids = bindings.provider_ids_bound_to_widget(widget.identifier)
            if not provider_ids:
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.provider_missing",
                    "target has no bound provider",
                )

            accepted = False
            failed = False
            messages: list[str] = []
            for provider_id in provider_ids:
                result = refreshed.get(provider_id)
                if result is None:
                    try:
                        result = providers.request_refresh(provider_id)
                    except Exception as error:
                        result = ProviderRefreshResult.failed(str(error))
                    except BaseException:
                        result = ProviderRefreshResult.failed(
                            "unknown provider refresh exception"
                        )
                    refreshed[provider_id] = result

                messages.append(f"{provider_id}: {result.message}")
                if result.status is ProviderRefreshStatus.ACCEPTED:
                    accepted = True
                elif result.status is ProviderRefreshStatus.FAILED:
                    failed = True

            message = "; ".join(messages)
            if failed:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.provider_refresh_failed",
                    message,
                )
            if accepted:
                return _TargetOutcome(
                    GroupTargetStatus.APPLIED,
                    "tag.group.applied",
                    message,
                )
            return _TargetOutcome(
                GroupTargetStatus.SKIPPED,
                "tag.group.provider_refresh_skipped",
                message,
            )

        return self._apply_checked(targets, refresh)

    def export_models(
        self,
        target: GroupTarget,
        request: ExportRequest,
        destinations: Mapping[str, Path | str] | None = None,
        trace_id: str | None = None,
    ) -> GroupResult:
        """Export every member's bound model through its registered command.

        Each member's ``model.export`` command runs the canonical worker-side
        export service path, so atomic writes, overwrite policy, formula
        sanitization, and per-export ``data.export`` audit records remain
        owned by the export machinery (AVUI-SER-014…018/028, Table 9.8).
        All member audit records share ``trace_id``. A single-member group
        uses the request destination verbatim; a multi-member group requires
        explicit per-member destinations keyed by stable widget ID, and every
        destination must be distinct. Members that do not register the export
        command are skipped, matching the "model is exportable" eligibility.
        """

        from avui.commands import CommandContext, GroupMember
        from avui.persistence.export import ExportRequest as ExportRequestType

        if not isinstance(request, ExportRequestType):
            raise GroupOperationError(
                "tag.group.export_request: request must be an ExportRequest"
            )
        if request.presentation is not None:
            raise GroupOperationError(
                "tag.group.export_presentation: widget-local group export "
                "derives the visible projection from each member and does "
                "not accept a presentation override"
            )
        correlation = _checked_export_trace(trace_id)
        registry = self._tree.command_registry
        if registry is None:
            raise GroupOperationError(
                "tag.group.command_registry: WidgetTree has no command registry"
            )
        valid, validation_error = registry.validate_invocation(
            GROUP_EXPORT_COMMAND,
            {
                "format": request.format.value,
                "destination": str(request.destination),
                "scope": request.scope.value,
                "force": request.force,
            },
        )
        if not valid:
            raise GroupOperationError(f"tag.group.export: {validation_error}")

        targets = self._resolve(target)
        requests = self._export_member_requests(request, targets, destinations)
        for member in targets:
            member_request = requests[member.identifier]
            arguments = {
                "format": request.format.value,
                "destination": str(member_request.destination),
                "scope": request.scope.value,
                "force": request.force,
            }
            valid, validation_error = registry.validate_invocation(
                GROUP_EXPORT_COMMAND, arguments
            )
            if not valid:
                raise GroupOperationError(f"tag.group.export: {validation_error}")

        from avui.commands import CommandStatus

        def export(widget: Widget, member: _Target) -> _TargetOutcome:
            member_request = requests[member.identifier]
            context = CommandContext(
                target=widget,
                view_id=_view_id_from_address(widget.address),
                scope_id="",
                trace_id=correlation,
                group_member=GroupMember(
                    member.address,
                    member.rank,
                    member.selection_address,
                ),
            )
            result = registry.invoke(
                GROUP_EXPORT_COMMAND,
                {
                    "format": member_request.format.value,
                    "destination": str(member_request.destination),
                    "scope": member_request.scope.value,
                    "force": member_request.force,
                },
                context,
            )
            if result.status is CommandStatus.PENDING:
                return _TargetOutcome(
                    GroupTargetStatus.APPLIED,
                    "tag.group.export_started",
                    "model export admitted for target",
                )
            if result.status is CommandStatus.COMPLETED:
                return _TargetOutcome(
                    GroupTargetStatus.APPLIED,
                    "tag.group.applied",
                    "model export completed",
                )
            if result.status is CommandStatus.DISABLED:
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.export_unavailable",
                    result.error,
                )
            if result.status is CommandStatus.UNKNOWN:
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.export_missing",
                    "target does not register a model export",
                )
            if result.status is CommandStatus.CANCELLED:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.export_cancelled",
                    result.error,
                )
            return _TargetOutcome(
                GroupTargetStatus.FAILED,
                "tag.group.export_failed",
                result.error,
            )

        return self._apply_checked(targets, export)

    def _export_member_requests(
        self,
        request: ExportRequest,
        targets: tuple[_Target, ...],
        destinations: Mapping[str, Path | str] | None,
    ) -> dict[str, ExportRequest]:
        """Validate per-member destinations before any member is invoked."""

        from avui.persistence.export import ExportRequest as ExportRequestType

        if destinations is None:
            if len(targets) > 1:
                raise GroupOperationError(
                    "tag.group.export_destinations: a multi-member group "
                    "requires explicit per-member destinations keyed by "
                    "stable widget ID"
                )
            return {target.identifier: request for target in targets}
        if not isinstance(destinations, Mapping):
            raise GroupOperationError(
                "tag.group.export_destinations: destinations must be a "
                "stable-ID mapping of bounded file paths"
            )
        member_ids = {target.identifier for target in targets}
        for key, value in destinations.items():
            if not isinstance(key, str) or not key:
                raise GroupOperationError(
                    "tag.group.export_destinations: destination keys must be "
                    "non-empty stable widget IDs"
                )
            if key not in member_ids:
                raise GroupOperationError(
                    f"tag.group.export_destinations: destination names "
                    f"non-member stable ID {key!r}"
                )
            if not isinstance(value, (str, Path)):
                raise GroupOperationError(
                    f"tag.group.export_destinations: destination for "
                    f"{key!r} must be a bounded file path"
                )
        missing = sorted(member_ids - set(destinations))
        if missing:
            raise GroupOperationError(
                "tag.group.export_destinations: member "
                f"{missing[0]!r} has no destination"
            )
        resolved: dict[str, ExportRequest] = {}
        claimed: dict[str, str] = {}
        for target in targets:
            raw = destinations[target.identifier]
            try:
                member_request = ExportRequestType(
                    request.format,
                    Path(raw),
                    request.scope,
                    request.force,
                )
            except (TypeError, ValueError) as error:
                raise GroupOperationError(
                    f"tag.group.export_destination: {error}"
                ) from error
            spelling = str(member_request.destination)
            previous = claimed.get(spelling)
            if previous is not None:
                raise GroupOperationError(
                    "tag.group.export_destinations: members "
                    f"{previous!r} and {target.identifier!r} claim the same "
                    "destination"
                )
            claimed[spelling] = target.identifier
            resolved[target.identifier] = member_request
        return resolved

    def snapshot_selected_state(
        self,
        target: GroupTarget,
        redactor: Redactor | None = None,
    ) -> GroupSnapshotResult:
        """Capture only declared opt-in persistence fields of the members.

        The fragment is keyed by resolved stable widget IDs — the query or
        selection identity itself is never persisted (AVUI-SER-003) — and
        contains exactly the declared fields of [file 05, §6.1.1]; undeclared
        state is absent by construction. Secret-classified values that reach
        capture fail their target without being retained, and sensitive
        values require a redactor (AVUI-TAG-023, AVUI-SER-002…004).
        """

        from avui.persistence import (
            CaptureError,
            PersistenceObject,
            SnapshotSection,
            capture_declared_fields,
        )
        from avui.persistence.capture import CaptureErrorCode

        _SNAPSHOT_ERROR_CODES: dict[str, str] = {
            CaptureErrorCode.INVALID_DECLARATION.value: (
                "tag.group.snapshot_declaration"
            ),
            CaptureErrorCode.INVALID_VALUE.value: "tag.group.snapshot_value",
            CaptureErrorCode.REDACTOR_REQUIRED.value: "tag.group.snapshot_redactor",
            CaptureErrorCode.SECRET_VALUE.value: "tag.group.snapshot_secret",
            CaptureErrorCode.DUPLICATE_STABLE_ID.value: (
                "tag.group.snapshot_duplicate"
            ),
        }

        targets = self._resolve(target)
        identifiers = [target.identifier for target in targets]
        if len(set(identifiers)) != len(identifiers):
            raise GroupOperationError(
                "tag.group.snapshot_duplicate: target membership repeats a "
                "stable widget ID"
            )
        fields: dict[str, Any] = {}

        def capture(widget: Widget, member: _Target) -> _TargetOutcome:
            declarations = widget.persistence_fields
            if not declarations:
                return _TargetOutcome(
                    GroupTargetStatus.SKIPPED,
                    "tag.group.snapshot_undeclared",
                    "target declares no persistence fields",
                )
            try:
                values = {
                    field.key: widget.capture_persistence_field(field.key)
                    for field in declarations
                }
            except WidgetError as error:
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    "tag.group.snapshot_adapter",
                    str(error),
                )
            try:
                captured = capture_declared_fields(
                    PersistenceObject(
                        member.identifier,
                        tuple(declarations),
                        values,
                    ),
                    redactor=redactor,
                )
            except CaptureError as error:
                mapped = _SNAPSHOT_ERROR_CODES.get(error.code)
                return _TargetOutcome(
                    GroupTargetStatus.FAILED,
                    mapped if mapped is not None else "tag.group.snapshot_value",
                    str(error),
                )
            fields[member.identifier] = captured
            return _TargetOutcome(
                GroupTargetStatus.APPLIED,
                "tag.group.applied",
                f"captured {len(captured)} declared field(s)",
            )

        accounting = self._apply_checked(targets, capture)
        section = SnapshotSection(
            GROUP_SNAPSHOT_SECTION_SCHEMA,
            GROUP_SNAPSHOT_SECTION_VERSION,
            fields,
        )
        return GroupSnapshotResult(accounting, section)


__all__ = [
    "GROUP_EXPORT_COMMAND",
    "GROUP_SNAPSHOT_SECTION_SCHEMA",
    "GROUP_SNAPSHOT_SECTION_VERSION",
    "GroupOperationError",
    "GroupOperations",
    "GroupResult",
    "GroupSnapshotResult",
    "GroupTarget",
    "GroupTargetRecord",
    "GroupTargetStatus",
]

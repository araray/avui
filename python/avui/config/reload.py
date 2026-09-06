"""Validated configuration reload classification and transaction engine.

Server-side half of the ``config.reload`` operation (AVUI-CFG-023;
ADR-0002 D1-D5). The engine owns, in both runtimes:

- candidate preparation through the ordinary ten-stage inert pipeline
  (``load_fully_validated_app``) — a candidate that fails any stage is a
  content failure and nothing is sent to a live target;
- deterministic leaf diffing of the candidate canonical document against
  the running document, in canonical dot-path order;
- classification of every change into the four closed ADR-0002 D4
  classes (``live-safe``, ``provider-restart``, ``view-rebuild``,
  ``restart-required``);
- a bounded deterministic plan (change entries, diagnostics, and detail
  strings are bounded; overflow truncates deterministically and is
  counted);
- execution of one writer-serialized atomic transaction against a
  :class:`ReloadTarget`, with the reload authority rechecked at
  admission and again at the final action point on the writer,
  cooperative cancellation, exhaustive rollback on any application
  failure, and a result report that never carries a raw secret value.

The engine never touches the CLI dispatcher or the central runtime host:
the host integrates by implementing :class:`ReloadTarget` (the narrow
integration interface is recorded for the batch integrator).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from .composition import CompositionOptions
from .construction import (
    ConstructionPlanOptions,
    ConstructionResult,
    load_fully_validated_app,
)
from .normalize import normalize_app_document
from .security import SecurityValidationOptions
from .source import SourceDocument
from .structure import StructuralValidationOptions
from .validation import (
    RegistryValidationOptions,
    SemanticValidationOptions,
)
from ..data.redaction import Redactor
from ..errors import (
    CapabilityError,
    ConfigurationError,
    is_process_fatal,
    LifecycleError,
    ValidationError,
)

T = TypeVar("T")

#: Closed delta classification set (ADR-0002 D4).
LIVE_SAFE = "live-safe"
PROVIDER_RESTART = "provider-restart"
VIEW_REBUILD = "view-rebuild"
RESTART_REQUIRED = "restart-required"
CLASSIFICATIONS = (LIVE_SAFE, PROVIDER_RESTART, VIEW_REBUILD, RESTART_REQUIRED)

#: Result outcomes (ADR-0002 D4): a rejected delta is a completed
#: operation, not a failed one.
OUTCOME_APPLIED = "applied"
OUTCOME_REJECTED = "rejected"

# Bounds (ADR-0002 D4/D11).
MAX_CHANGE_ENTRIES = 4096
MAX_DIAGNOSTICS = 256
MAX_DETAIL_SCALARS = 256
MAX_PATH_BYTES = 1024

#: Provider scheduling scalars of an *unchanged* provider identity stay
#: live-safe (ADR-0002 D4); every other declaration under an existing
#: provider identity is provider-restart.
PROVIDER_SCHEDULING_SCALARS = frozenset({"interval", "stale_after", "max_parallel"})

#: Top-level sections whose change is always restart-required.
_RESTART_REQUIRED_SECTIONS = frozenset(
    {
        "application",  # application identity, profile, trust stance
        "control",  # control-plane enablement
        "persistence",  # persistence declarations
        "secrets",  # secret-reference set
        "packages",  # package lock graph
        "plugins",  # plugin graph
        "models",  # model/binding topology is never reload-mutated
        "bindings",  # binding topology
    }
)

#: Top-level sections that are live-safe as a whole.
_LIVE_SAFE_SECTIONS = frozenset({"settings", "keymaps", "commands", "themes"})

_TRUNCATED_ACTION = "truncated"
_TRUNCATION_DIAGNOSTIC_CODE = "AVL-RELOAD-CHANGE-BOUNDS"


class ReloadError(ConfigurationError):
    """Base for reload engine failures that cross the public API."""


class ReloadValidationError(ReloadError, ValidationError):
    """The candidate document failed the inert validation pipeline."""

    default_code = "config.reload.validation_failed"


class ReloadTransactionError(ReloadError):
    """The validated delta failed during application and was rolled back."""

    default_code = "config.reload.failed"


class ReloadDeniedError(CapabilityError):
    """The reload authority was revoked before the final action point."""

    default_code = "capability.denied"


class ReloadCancelledError(LifecycleError):
    """The reload was cooperatively cancelled before any mutation."""

    default_code = "operation.cancelled"


@dataclass(frozen=True, slots=True)
class ReloadChange:
    """One classified changed document path (ADR-0002 D4 entry shape)."""

    path: str
    action: str
    classification: str
    detail: str

    def to_json(self) -> dict[str, str]:
        return {
            "path": self.path,
            "action": self.action,
            "classification": self.classification,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class ReloadDiagnostic:
    """One lint-shaped reload diagnostic (Schema 8.3 record shape)."""

    code: str
    severity: str
    message: str
    location: str

    def to_json(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "location": self.location,
        }


@dataclass(frozen=True, slots=True)
class ReloadCandidate:
    """A fully validated candidate, ready for diffing against a target."""

    document: dict[str, Any]
    plan: dict[str, Any]
    source: SourceDocument
    secret_paths: frozenset[str]

    @property
    def configuration_digest_basis(self) -> dict[str, Any]:
        """The canonical document the header digest commits to."""

        return self.document


@dataclass(frozen=True, slots=True)
class ReloadPlan:
    """Bounded deterministic evaluation of one candidate delta."""

    generation_before: int
    outcome: str
    changes: tuple[ReloadChange, ...]
    truncated_change_count: int
    diagnostics: tuple[ReloadDiagnostic, ...]
    restart_provider_ids: tuple[str, ...]
    rebuild_view_ids: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        applied = (
            [change.to_json() for change in self.changes]
            if self.outcome == OUTCOME_APPLIED
            else []
        )
        rejected = (
            [change.to_json() for change in self.changes]
            if self.outcome == OUTCOME_REJECTED
            else []
        )
        return {
            "generation": self.generation_before,
            "outcome": self.outcome,
            "applied": applied,
            "rejected": rejected,
            "diagnostics": [
                diagnostic.to_json() for diagnostic in self.diagnostics
            ],
        }


class ReloadTarget(Protocol):
    """Narrow integration interface between the engine and a live host.

    The runtime host implements this protocol (integration wiring is
    recorded for the batch integrator; the engine never reaches into the
    host privately). The target owns the preservation rules of ADR-0002
    D5: prior values are captured before application, focus is held by
    stable ID, model and persistence state is untouched by live-safe
    application, and teardown of restarted providers follows the ordinary
    exhaustive teardown path.
    """

    def running_document(self) -> Mapping[str, Any]:
        """The canonical running document (the authoritative holder)."""
        ...

    def configuration_generation(self) -> int:
        """The application-local configuration generation."""
        ...

    def run_on_writer(self, operation: Callable[[], T]) -> T:
        """Serialize one operation onto the application writer."""
        ...

    def apply_reload_changes(
        self, changes: Sequence[ReloadChange], candidate: Mapping[str, Any]
    ) -> None:
        """Apply the live-safe delta atomically, capturing prior values.

        Must raise before any partial state survives if application of
        any change fails; the engine then drives
        :meth:`restore_reload_changes`.
        """
        ...

    def restart_provider(self, provider_id: str) -> None:
        """Traverse the explicit STOPPED -> STARTING re-start edge."""
        ...

    def rebuild_view(self, view_id: str) -> None:
        """Unmount and rebuild one View from the candidate document."""
        ...

    def restore_reload_changes(self, changes: Sequence[ReloadChange]) -> None:
        """Restore every prior value captured by the last apply."""
        ...

    def advance_configuration_generation(self) -> int:
        """Advance and return the configuration generation."""
        ...


def load_reload_candidate(
    root_path: str,
    *,
    composition_options: CompositionOptions | None = None,
    structural_options: StructuralValidationOptions | None = None,
    registry_options: RegistryValidationOptions | None = None,
    semantic_options: SemanticValidationOptions | None = None,
    security_options: SecurityValidationOptions | None = None,
    construction_options: ConstructionPlanOptions | None = None,
) -> ReloadCandidate:
    """Validate one candidate document through the ten-stage pipeline.

    The candidate is parsed, composed, and validated inertly: nothing is
    executed, no provider starts, and no terminal is acquired. A
    candidate that fails any stage raises :class:`ReloadValidationError`
    carrying the bounded first diagnostics.
    """

    result = load_fully_validated_app(
        root_path,
        composition_options=composition_options or CompositionOptions(),
        structural_options=structural_options or StructuralValidationOptions(),
        registry_options=registry_options or RegistryValidationOptions(),
        semantic_options=semantic_options or SemanticValidationOptions(),
        security_options=security_options or SecurityValidationOptions(),
        construction_options=construction_options or ConstructionPlanOptions(),
    )
    return reload_candidate_from_result(result, source_name=str(root_path))


def reload_candidate_from_result(
    result: ConstructionResult, *, source_name: str = "<candidate>"
) -> ReloadCandidate:
    """Wrap an already-validated pipeline result as a reload candidate."""

    if not result.ok or result.source.document is None:
        diagnostics = [
            ReloadDiagnostic(
                code=diagnostic.code,
                severity=diagnostic.severity.value,
                message=diagnostic.message,
                location=(
                    f"{diagnostic.location.file}:{diagnostic.location.line}:"
                    f"{diagnostic.location.column}"
                    if diagnostic.location.file
                    else source_name
                ),
            )
            for diagnostic in result.source.diagnostics[:MAX_DIAGNOSTICS]
        ]
        raise ReloadValidationError(
            "reload candidate failed validation",
            code="config.reload.validation_failed",
            context={
                "source": source_name,
                "first_code": diagnostics[0].code if diagnostics else "unknown",
                "diagnostic_count": len(result.source.diagnostics),
            },
            remediation="Correct the candidate document and retry the reload.",
        )
    document = normalize_app_document(result)
    plan = result.plan.value if result.plan is not None else {}
    return ReloadCandidate(
        document=document,
        plan=plan,
        source=result.source.document,
        secret_paths=frozenset(result.source.document.secret_paths),
    )


def _compact(value: Any) -> str:
    """Bounded single-line rendering of one diff endpoint value."""

    if isinstance(value, Mapping):
        return "{...}"
    if isinstance(value, (list, tuple)):
        return f"[{len(value)} items]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, str):
        rendered = value
    else:
        rendered = repr(value)
    if len(rendered) > 64:
        rendered = rendered[:61] + "..."
    return rendered


class _RawChange:
    __slots__ = ("path", "action", "before", "after")

    def __init__(self, path: str, action: str, before: Any, after: Any) -> None:
        self.path = path
        self.action = action
        self.before = before
        self.after = after


def _diff_tree(
    before: Any, after: Any, path: str, out: list[_RawChange]
) -> None:
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        for key in sorted(set(before) | set(after), key=lambda item: str(item)):
            child = f"{path}.{key}" if path else str(key)
            if key not in before:
                out.append(_RawChange(child, "added", None, after[key]))
            elif key not in after:
                out.append(_RawChange(child, "removed", before[key], None))
            else:
                _diff_tree(before[key], after[key], child, out)
        return
    if isinstance(before, list) and isinstance(after, list):
        common = min(len(before), len(after))
        for index in range(common):
            _diff_tree(before[index], after[index], f"{path}.{index}", out)
        for index in range(common, len(before)):
            out.append(
                _RawChange(f"{path}.{index}", "removed", before[index], None)
            )
        for index in range(common, len(after)):
            out.append(
                _RawChange(f"{path}.{index}", "added", None, after[index])
            )
        return
    if before != after:
        out.append(_RawChange(path, "updated", before, after))


def diff_canonical_documents(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[_RawChange]:
    """Diff two canonical documents in canonical dot-path order."""

    changes: list[_RawChange] = []
    _diff_tree(before, after, "", changes)
    changes.sort(key=lambda change: change.path)
    return changes


def _view_membership(document: Mapping[str, Any]) -> dict[str, str]:
    """Map every widget stable ID to its owning View ID."""

    membership: dict[str, str] = {}
    views = document.get("views")
    if not isinstance(views, Mapping):
        return membership
    for view_id, view in views.items():
        if isinstance(view, Mapping):
            _collect_widget_ids(view, str(view_id), membership)
    return membership


def _collect_widget_ids(
    node: Any, view_id: str, membership: dict[str, str]
) -> None:
    if isinstance(node, Mapping):
        identifier = node.get("id")
        if isinstance(identifier, str) and identifier:
            membership.setdefault(identifier, view_id)
        for value in node.values():
            _collect_widget_ids(value, view_id, membership)
    elif isinstance(node, list):
        for item in node:
            _collect_widget_ids(item, view_id, membership)


def _subtree_widget_ids(node: Any) -> frozenset[str]:
    found: dict[str, str] = {}
    _collect_widget_ids(node, "", found)
    return frozenset(found)


def _segment_path(path: str) -> list[str]:
    return path.split(".") if path else []


def _classify_views_change(
    change: _RawChange,
    membership_before: Mapping[str, str],
    membership_after: Mapping[str, str],
) -> str:
    segments = _segment_path(change.path)
    view_id = segments[1] if len(segments) > 1 else ""
    if len(segments) == 2:
        # A whole View was added or removed: whole-View granularity is
        # exactly the view-rebuild class (ADR-0002 D4).
        return VIEW_REBUILD
    # A widget (or subtree) that moved across Views changes the
    # graph-reconstruction surface reserved for restart.
    moved = False
    if change.action in {"added", "updated"} and change.after is not None:
        for widget_id in _subtree_widget_ids(change.after):
            previous = membership_before.get(widget_id)
            if previous is not None and previous != view_id:
                moved = True
    if change.action in {"removed", "updated"} and change.before is not None:
        for widget_id in _subtree_widget_ids(change.before):
            following = membership_after.get(widget_id)
            if following is not None and following != view_id:
                moved = True
    if moved:
        return RESTART_REQUIRED
    # Structural change inside one View (a widget added, removed, or
    # replaced) is a rebuild of that View; scalar property leaves (and
    # the View's declared focus) are live-safe.
    parent = segments[-2] if len(segments) >= 2 else ""
    leaf = segments[-1]
    if change.action in {"added", "removed"} and parent == "children":
        return VIEW_REBUILD
    if leaf in {"type", "id", "children"}:
        return VIEW_REBUILD
    return LIVE_SAFE


def classify_change(
    change: _RawChange,
    *,
    membership_before: Mapping[str, str],
    membership_after: Mapping[str, str],
) -> str:
    """Classify one raw change into exactly one closed class."""

    segments = _segment_path(change.path)
    if not segments:
        return RESTART_REQUIRED
    section = segments[0]
    if section == "views":
        return _classify_views_change(change, membership_before, membership_after)
    if section == "providers":
        if len(segments) < 2:
            return RESTART_REQUIRED
        if change.action in {"added", "removed"} and len(segments) == 2:
            # Provider identity add/remove always requires restart.
            return RESTART_REQUIRED
        if segments[-1] in PROVIDER_SCHEDULING_SCALARS:
            return LIVE_SAFE
        return PROVIDER_RESTART
    if section in {"parsers", "transforms"}:
        # Parser/transform declarations feed live providers; changing
        # them re-enters the provider pipeline.
        return PROVIDER_RESTART
    if section in _LIVE_SAFE_SECTIONS:
        return LIVE_SAFE
    if section in _RESTART_REQUIRED_SECTIONS:
        return RESTART_REQUIRED
    # Unknown or unlisted sections are conservative: never applied live.
    return RESTART_REQUIRED


def _redacted_detail(
    change: _RawChange,
    *,
    secret_paths: frozenset[str],
    redactor: Redactor,
) -> str:
    """Build the bounded single-line sanitized detail string."""

    path_is_sensitive = any(
        change.path == secret_path or change.path.startswith(f"{secret_path}.")
        or secret_path.startswith(f"{change.path}.")
        for secret_path in secret_paths
    )
    if path_is_sensitive:
        rendered = "(redacted)"
    elif change.action == "updated":
        rendered = f"{_compact(change.before)} -> {_compact(change.after)}"
    elif change.action == "added":
        rendered = f"added {_compact(change.after)}"
    else:
        rendered = f"removed {_compact(change.before)}"
    rendered = rendered.replace("\n", " ").replace("\r", " ")
    rendered = redactor.redact_text(rendered)
    if len(rendered) > MAX_DETAIL_SCALARS:
        rendered = rendered[: MAX_DETAIL_SCALARS - 1] + "…"
    return rendered


def evaluate_reload_plan(
    candidate: ReloadCandidate,
    target: ReloadTarget,
    *,
    allow_provider_restart: bool = False,
    allow_view_rebuild: bool = False,
) -> ReloadPlan:
    """Diff, classify, and bound the candidate delta against the target.

    Pure evaluation: no mutation, no writer activity, no side effects.
    The plan is the deterministic input to :func:`execute_reload_plan`.
    """

    before = target.running_document()
    after = candidate.document
    redactor = Redactor()
    membership_before = _view_membership(before)
    membership_after = _view_membership(after)
    raw_changes = diff_canonical_documents(before, after)
    diagnostics: list[ReloadDiagnostic] = []
    changes: list[ReloadChange] = []
    truncated_change_count = 0
    truncated = len(raw_changes) > MAX_CHANGE_ENTRIES
    kept = MAX_CHANGE_ENTRIES - 1 if truncated else MAX_CHANGE_ENTRIES
    for raw in raw_changes:
        classification = classify_change(
            raw,
            membership_before=membership_before,
            membership_after=membership_after,
        )
        if len(changes) < kept:
            detail = _redacted_detail(
                raw,
                secret_paths=candidate.secret_paths,
                redactor=redactor,
            )
            path = raw.path
            if len(path.encode("utf-8", "replace")) > MAX_PATH_BYTES:
                path = path.encode("utf-8", "replace")[:MAX_PATH_BYTES].decode(
                    "utf-8", "ignore"
                )
            changes.append(
                ReloadChange(
                    path=path, action=raw.action,
                    classification=classification, detail=detail,
                )
            )
            continue
        # Bounded overflow: one deterministic truncation marker entry.
        omitted = len(raw_changes) - kept
        changes.append(
            ReloadChange(
                path=raw.path,
                action=_TRUNCATED_ACTION,
                classification=classification,
                detail=f"{omitted} further change entries omitted",
            )
        )
        truncated_change_count = omitted
        break
    if truncated_change_count:
        diagnostics.append(
            ReloadDiagnostic(
                code=_TRUNCATION_DIAGNOSTIC_CODE,
                severity="warning",
                message=(
                    f"reload delta truncated at {kept} change "
                    f"entries; {omitted} further entries omitted"
                ),
                location="reload",
            )
        )
    outcome = OUTCOME_APPLIED
    for change in changes:
        if change.classification == RESTART_REQUIRED or (
            change.classification == PROVIDER_RESTART and not allow_provider_restart
        ) or (change.classification == VIEW_REBUILD and not allow_view_rebuild):
            outcome = OUTCOME_REJECTED
            break
    restart_ids = _affected_ids(changes, "providers")
    rebuild_ids = _affected_ids(changes, "views")
    return ReloadPlan(
        generation_before=target.configuration_generation(),
        outcome=outcome,
        changes=tuple(changes),
        truncated_change_count=truncated_change_count,
        diagnostics=tuple(diagnostics[:MAX_DIAGNOSTICS]),
        restart_provider_ids=restart_ids if allow_provider_restart else (),
        rebuild_view_ids=rebuild_ids if allow_view_rebuild else (),
    )


def _affected_ids(changes: Sequence[ReloadChange], section: str) -> tuple[str, ...]:
    """Deterministically collect affected provider/view identities."""

    found: list[str] = []
    for change in changes:
        segments = _segment_path(change.path)
        if len(segments) >= 2 and segments[0] == section:
            identity = segments[1]
            if identity not in found:
                found.append(identity)
    return tuple(found)


def execute_reload_plan(
    plan: ReloadPlan,
    target: ReloadTarget,
    candidate_document: Mapping[str, Any],
    *,
    authorize: Callable[[], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Execute one writer-serialized atomic reload transaction.

    ``candidate_document`` is the validated candidate the delta was
    computed from; it is delivered to the target's apply hook so the
    transaction never re-reads ambient state. The authority callback
    (when given) is rechecked at admission and again on the writer
    immediately before application (ADR-0002 D7). A rejected plan is a
    completed evaluation: the result is returned with
    ``outcome: rejected`` and nothing is submitted to the writer. Any
    application failure rolls the attempted fields back exhaustively;
    if the rollback itself fails, the escalation is reported honestly
    and the instance is *not* silently half-applied.
    """

    if plan.outcome == OUTCOME_REJECTED:
        return plan.to_json()
    if authorize is not None:
        authorize()
    if cancelled is not None and cancelled():
        raise ReloadCancelledError(
            "reload cancelled before application",
            code="operation.cancelled",
            context={"generation": plan.generation_before},
            remediation="Re-issue the reload with a fresh request.",
        )

    def transaction_step() -> int:
        if authorize is not None:
            authorize()
        if cancelled is not None and cancelled():
            raise ReloadCancelledError(
                "reload cancelled at the final action point",
                code="operation.cancelled",
                context={"generation": plan.generation_before},
                remediation="Re-issue the reload with a fresh request.",
            )
        target.apply_reload_changes(plan.changes, candidate_document)
        for provider_id in plan.restart_provider_ids:
            target.restart_provider(provider_id)
        for view_id in plan.rebuild_view_ids:
            target.rebuild_view(view_id)
        return target.advance_configuration_generation()

    def rollback_step() -> None:
        target.restore_reload_changes(plan.changes)

    try:
        generation = target.run_on_writer(transaction_step)
    except BaseException as failure:  # noqa: BLE001 - rolled into one record
        # Process-fatal conditions propagate untouched (AVUI-REL-006);
        # they are never wrapped into a reload record.
        if is_process_fatal(failure):
            raise
        if isinstance(failure, (ReloadCancelledError, ReloadDeniedError)):
            # No mutation was attempted yet: cancellation and revocation
            # abort before application, leaving the instance untouched.
            raise
        rollback_error: BaseException | None = None
        try:
            target.run_on_writer(rollback_step)
        except BaseException as rollback_failure:  # noqa: BLE001
            if is_process_fatal(rollback_failure):
                raise
            rollback_error = rollback_failure
        context = {
            "generation": plan.generation_before,
            "first_failing_path": _first_path(plan),
            "rolled_back": rollback_error is None,
        }
        if rollback_error is not None:
            context["rollback_error"] = type(rollback_error).__name__
        raise ReloadTransactionError(
            "reload delta failed during application; instance state restored"
            if rollback_error is None
            else "reload delta failed during application and rollback "
            "could not restore prior state",
            code="config.reload.failed",
            context=context,
            remediation=(
                "Inspect the failing path and re-issue the reload."
                if rollback_error is None
                else "The instance may be partially applied; restart before "
                "reloading again."
            ),
        ) from failure
    return {
        "generation": generation,
        "outcome": OUTCOME_APPLIED,
        "applied": [change.to_json() for change in plan.changes],
        "rejected": [],
        "diagnostics": [
            diagnostic.to_json() for diagnostic in plan.diagnostics
        ],
    }


def _first_path(plan: ReloadPlan) -> str:
    for change in plan.changes:
        if change.action != _TRUNCATED_ACTION:
            return change.path
    return ""


def reload_from_candidate(
    candidate: ReloadCandidate,
    target: ReloadTarget,
    *,
    allow_provider_restart: bool = False,
    allow_view_rebuild: bool = False,
    authorize: Callable[[], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Evaluate and execute one reload end to end (engine entry point)."""

    plan = evaluate_reload_plan(
        candidate,
        target,
        allow_provider_restart=allow_provider_restart,
        allow_view_rebuild=allow_view_rebuild,
    )
    if plan.outcome == OUTCOME_REJECTED:
        return plan.to_json()
    return execute_reload_plan(
        plan,
        target,
        candidate.document,
        authorize=authorize,
        cancelled=cancelled,
    )

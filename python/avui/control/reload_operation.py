"""``config.reload`` control-plane operation adapter (AVUI-CFG-023).

Server-side half of the reload control operation (ADR-0002 D1-D11),
between the closed ``avui.control/v1`` envelope machinery and the
classification/transaction engine of :mod:`avui.config.reload`. The
adapter owns, in order:

- exact envelope and argument admission against
  ``avui.control.config.reload/v1`` (closed object, digest binding,
  closed ``allow`` vocabulary, per-operation 16 MiB envelope ceiling,
  depth 64) — rejected atomically before any capability check result is
  acted on;
- the dispatch-time authority check, queue admission, and the S3
  consent routing hook for external sessions (a redacted delta summary
  of changed paths and classifications, never values);
- server-authoritative revalidation of the received canonical document
  through the ordinary inert pipeline stages under the instance's
  options (ADR-0002 D3): the instance never trusts the client verdict;
- execution through :func:`avui.config.reload.reload_from_candidate`,
  which rechecks authority on the writer immediately before the
  application transaction and rolls back exhaustively;
- audit records with the envelope trace id and the received document
  digest, and the stable ``ConfigReloadResult`` response shape.

The central dispatcher registration, the ``config.reload`` grant entry,
and the closed ``config.reload`` audit event are integration deltas
owned by the batch integrator; this module uses the host-provided
authority hook and the closest lawful audit events until then.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re
import time
from typing import Any, Final, Protocol, cast

from ..config.construction import (
    ConstructionPlanOptions,
    ConstructionResult,
    build_app_construction_plan,
)
from ..config.reload import (
    MAX_CHANGE_ENTRIES,
    MAX_DIAGNOSTICS,
    OUTCOME_APPLIED,
    OUTCOME_REJECTED,
    ReloadCancelledError,
    ReloadCandidate,
    ReloadDeniedError,
    ReloadPlan,
    ReloadTransactionError,
    ReloadValidationError,
    ReloadTarget,
    evaluate_reload_plan,
    execute_reload_plan,
    reload_candidate_from_result,
)
from ..config.security import SecurityValidationOptions, validate_app_security
from ..config.source import SourceDocument
from ..config.structure import StructuralValidationOptions, validate_app_structure
from ..config.validation import (
    RegistryValidationOptions,
    SemanticValidationOptions,
    validate_app_registry,
    validate_app_references,
    validate_app_semantics,
)
from ..core import AddressError, canonicalize_address, parse_address
from ..core.persistence import JsonValue, exact_json_value
from ..errors import ProtocolError, is_process_fatal

from avui.messages import translate
from .audit import (
    INTERNAL_AUDIT_IDENTITY,
    AuditCapabilityCheck,
    AuditClientIdentity,
    AuditEntry,
    AuditLog,
)
from .capabilities import CONTROL_ENVELOPE
from .session import SessionRegistry, SessionState

RELOAD_METHOD: Final = "config.reload"
RELOAD_ARGUMENTS_SCHEMA: Final = "avui.control.config.reload/v1"
RELOAD_RESULT_SCHEMA: Final = "avui.control.config.reload/v1#ConfigReloadResult"
RELOAD_GRANT: Final = "config.reload"
RELOAD_TARGET_CLASS: Final = "app"
RELOAD_SIDE_EFFECT: Final = "S3"
RELOAD_IDEMPOTENT: Final = False
#: Per-operation envelope ceiling override (ADR-0002 D11).
RELOAD_MAX_ENVELOPE_BYTES: Final = 16 * 1024 * 1024
RELOAD_MAX_DOCUMENT_DEPTH: Final = 64
RELOAD_DEFAULT_TIMEOUT_MS: Final = 60_000
RELOAD_MIN_TIMEOUT_MS: Final = 5_000
RELOAD_MAX_TIMEOUT_MS: Final = 300_000

_DIGEST: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
_DETAIL_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")
_CLASSIFICATIONS: Final = frozenset(
    {"live-safe", "provider-restart", "view-rebuild", "restart-required"}
)
_OUTCOMES: Final = frozenset({OUTCOME_APPLIED, OUTCOME_REJECTED})

#: Closed D9 error-code vocabulary for the reload operation (ADR-0002
#: D9): the new ``config.reload.failed`` code plus the existing closed
#: codes that rejection, denial, timeout, and cancellation reuse.
RELOAD_ERROR_CODES: Final = frozenset(
    {
        "validation.failed",
        "capability.denied",
        "consent.required",
        "consent.denied",
        "session.not-active",
        "operation.timeout",
        "operation.cancelled",
        "envelope.unsupported-version",
        "address.unresolvable",
        "config.reload.failed",
    }
)
#: Structured-error categories for the reload operation. ``config`` is
#: the D9 category of ``config.reload.failed``; the central dispatcher
#: category set gains it at integration.
RELOAD_ERROR_CATEGORIES: Final = frozenset({"config", "capability", "protocol"})


class ReloadOperationError(ProtocolError):
    """A reload control request was refused with a stable record."""

    default_code = "validation.failed"


class ReloadEnvelopeVersionError(ReloadOperationError):
    """The received envelope is not a supported ``avui.control/v1``."""

    default_code = "envelope.unsupported-version"


class ConsentRequiredError(ReloadOperationError):
    """The S3 consent overlay requires a decision before execution."""

    default_code = "consent.required"


class ConsentDeniedError(ReloadOperationError):
    """The S3 consent decision refused this reload."""

    default_code = "consent.denied"


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def document_digest(document: Mapping[str, Any]) -> str:
    """Return the ``sha256:`` digest of the canonical serialization."""

    return f"sha256:{hashlib.sha256(_canonical_bytes(document)).hexdigest()}"


@dataclass(frozen=True, slots=True)
class ReloadOperationErrorRecord:
    """One stable structured reload-operation failure (ADR-0002 D9)."""

    code: str
    category: str
    retryable: bool
    message: str
    context: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if self.code not in RELOAD_ERROR_CODES:
            raise ValueError(f"reload error code {self.code!r} is not closed")
        if self.category not in RELOAD_ERROR_CATEGORIES:
            raise ValueError(f"reload error category {self.category!r} is not closed")
        if type(self.retryable) is not bool:
            raise TypeError("reload error retryable must be a boolean")
        if (
            not isinstance(self.message, str)
            or not self.message
            or "\n" in self.message
            or "\r" in self.message
            or "\x00" in self.message
            or len(self.message) > 1024
        ):
            raise ValueError("reload error message must be bounded single-line text")
        if self.context is not None and not isinstance(self.context, Mapping):
            raise TypeError("reload error context must be a mapping or None")

    def to_json(self) -> dict[str, object]:
        output: dict[str, object] = {
            "code": self.code,
            "category": self.category,
            "retryable": self.retryable,
            "message": self.message,
        }
        if self.context is not None:
            output["context"] = dict(self.context)
        return output


@dataclass(frozen=True, slots=True)
class ReloadOperationOutcome:
    """The stable response of one reload operation attempt.

    Exactly one of ``result`` (a validated ``ConfigReloadResult``) or
    ``error`` is present. A rejected delta is a completed operation
    (ADR-0002 D4): it produces ``result`` with ``outcome: rejected``.
    """

    id: str
    trace_id: str
    result: Mapping[str, object] | None = None
    error: ReloadOperationErrorRecord | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("reload outcome id must be non-empty text")
        if not isinstance(self.trace_id, str) or not self.trace_id:
            raise ValueError("reload outcome trace id must be non-empty text")
        if (self.result is None) == (self.error is None):
            raise ValueError("reload outcome requires exactly one result or error")

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_json(self) -> dict[str, object]:
        output: dict[str, object] = {"id": self.id, "traceId": self.trace_id}
        if self.result is not None:
            output["result"] = deepcopy(dict(self.result))
        else:
            assert self.error is not None
            output["error"] = self.error.to_json()
        return output


@dataclass(frozen=True, slots=True)
class ReloadRequestEnvelope:
    """The admitted ``config.reload`` request (``avui.control/v1``)."""

    id: str
    target: str
    document: Mapping[str, Any]
    document_digest: str
    allow_provider_restart: bool
    allow_view_rebuild: bool
    trace_id: str
    capability_token: str | None = None
    session_id: str | None = None
    timeout_ms: int = RELOAD_DEFAULT_TIMEOUT_MS
    cancellation_token: str | None = None
    idempotency_key: str | None = None


def _text(value: object, field_name: str, *, maximum: int) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ReloadOperationError(
            translate("control.reload.field_empty", field=field_name)
        )
    if len(value) > maximum:
        raise ReloadOperationError(
            translate(
                "control.reload.field_bound", field=field_name, maximum=maximum
            )
        )
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError as error:
        raise ReloadOperationError(
            translate("control.reload.field_unicode", field=field_name)
        ) from error
    return value


def _optional_text(value: object, field_name: str, *, maximum: int) -> str | None:
    return None if value is None else _text(value, field_name, maximum=maximum)


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ReloadOperationError(
                f"envelope JSON contains duplicate key {key!r}"
            )
        result[key] = value
    return result


def _reject_nonfinite(spelling: str) -> Any:
    raise ReloadOperationError(f"envelope JSON contains non-finite number {spelling}")


def decode_reload_request(
    payload: str | bytes,
    *,
    max_bytes: int = RELOAD_MAX_ENVELOPE_BYTES,
) -> ReloadRequestEnvelope:
    """Decode and admit one ``config.reload`` request envelope.

    Size is rejected before parsing (ADR-0002 D11); the arguments object
    is closed and the digest binding is verified before any validation
    pipeline activity.
    """

    if type(max_bytes) is not int or max_bytes < 1024:
        raise ValueError("max_bytes must be an integer of at least 1024")
    try:
        octets = (
            payload.encode("utf-8", errors="strict")
            if isinstance(payload, str)
            else bytes(payload)
        )
    except (TypeError, UnicodeError) as error:
        raise ReloadOperationError("envelope is not valid UTF-8 JSON") from error
    if len(octets) > max_bytes:
        raise ReloadOperationError(
            f"envelope size {len(octets)} exceeds ceiling {max_bytes}"
        )
    try:
        text = octets.decode("utf-8", errors="strict")
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except ReloadOperationError:
        raise
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ReloadOperationError("envelope is not valid UTF-8 JSON") from error
    return reload_request_from_json(value, max_bytes=max_bytes)


def reload_request_from_json(
    value: object,
    *,
    max_bytes: int = RELOAD_MAX_ENVELOPE_BYTES,
) -> ReloadRequestEnvelope:
    """Validate one decoded JSON value as a ``config.reload`` request."""

    if not isinstance(value, dict):
        raise ReloadOperationError("envelope must be an object")
    try:
        exact_json_value(value, context="config.reload envelope")
    except ValueError as error:
        raise ReloadOperationError(
            f"envelope exceeds structural bounds: {error}"
        ) from error
    if value.get("envelope") != CONTROL_ENVELOPE:
        raise ReloadEnvelopeVersionError(
            f"unsupported envelope; supported versions: {CONTROL_ENVELOPE}"
        )
    if value.get("method") != RELOAD_METHOD:
        raise ReloadOperationError(
            f"unknown control operation {value.get('method')!r}"
        )
    required = {"id", "method", "target", "arguments", "traceId"}
    if not required.issubset(value):
        missing = sorted(required.difference(value))
        raise ReloadOperationError(
            f"envelope is missing required field {missing[0]!r}"
        )
    arguments = value["arguments"]
    if not isinstance(arguments, dict):
        raise ReloadOperationError("arguments must be an object")
    target_text = _text(value["target"], "target", maximum=4096)
    try:
        parsed_target = parse_address(target_text)
        target = canonicalize_address(target_text)
    except (AddressError, TypeError) as error:
        raise ReloadOperationError(
            f"control target is not a valid avui address: {target_text}"
        ) from error
    if parsed_target.object_class != RELOAD_TARGET_CLASS:
        raise ReloadOperationError(
            f"operation {RELOAD_METHOD!r} does not admit target class "
            f"{parsed_target.object_class!r}"
        )
    document, digest, allow_provider_restart, allow_view_rebuild = _parse_arguments(
        arguments, max_bytes=max_bytes
    )
    timeout_ms = value.get("timeoutMs")
    if timeout_ms is None:
        timeout_ms = RELOAD_DEFAULT_TIMEOUT_MS
    if type(timeout_ms) is not int or not 500 <= timeout_ms <= 300_000:
        raise ReloadOperationError("timeoutMs must be an integer in [500, 300000]")
    timeout_ms = min(max(timeout_ms, RELOAD_MIN_TIMEOUT_MS), RELOAD_MAX_TIMEOUT_MS)
    return ReloadRequestEnvelope(
        id=_text(value["id"], "id", maximum=256),
        target=target,
        document=document,
        document_digest=digest,
        allow_provider_restart=allow_provider_restart,
        allow_view_rebuild=allow_view_rebuild,
        trace_id=_text(value["traceId"], "traceId", maximum=256),
        capability_token=_optional_text(
            value.get("capabilityToken"), "capabilityToken", maximum=256
        ),
        session_id=_optional_text(value.get("sessionId"), "sessionId", maximum=256),
        timeout_ms=timeout_ms,
        cancellation_token=_optional_text(
            value.get("cancellationToken"), "cancellationToken", maximum=256
        ),
        idempotency_key=_optional_text(
            value.get("idempotencyKey"), "idempotencyKey", maximum=256
        ),
    )


def _parse_arguments(
    arguments: Mapping[str, object], *, max_bytes: int
) -> tuple[dict[str, Any], str, bool, bool]:
    """Admit the closed ``avui.control.config.reload/v1`` arguments."""

    required = {"document", "documentDigest"}
    keys = frozenset(arguments)
    if not required.issubset(keys) or keys - required - {"allow"}:
        raise ReloadOperationError(
            "config.reload arguments must contain document, documentDigest, "
            "and the closed optional allow object"
        )
    document_value = arguments["document"]
    if not isinstance(document_value, Mapping):
        raise ReloadOperationError("config.reload document must be an object")
    try:
        document = exact_json_value(
            document_value, context="config.reload document"
        )
    except ValueError as error:
        raise ReloadOperationError(
            f"config.reload document is not exact finite JSON: {error}"
        ) from error
    assert isinstance(document, dict)
    serialized = _canonical_bytes(document)
    if len(serialized) > max_bytes:
        raise ReloadOperationError(
            f"config.reload document size {len(serialized)} exceeds ceiling {max_bytes}"
        )
    digest = arguments["documentDigest"]
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ReloadOperationError("documentDigest must match ^sha256:[0-9a-f]{64}$")
    actual = document_digest(document)
    if digest != actual:
        raise ReloadOperationError(
            "documentDigest does not bind the received document"
        )
    allow_value = arguments.get("allow")
    allow_provider_restart = False
    allow_view_rebuild = False
    if allow_value is not None:
        if not isinstance(allow_value, Mapping):
            raise ReloadOperationError("allow must be an object")
        unknown = frozenset(allow_value) - {"providerRestart", "viewRebuild"}
        if unknown:
            raise ReloadOperationError(
                f"allow member {sorted(unknown)[0]!r} is outside the closed vocabulary"
            )
        for key in ("providerRestart", "viewRebuild"):
            member = allow_value.get(key)
            if member is None:
                continue
            if type(member) is not bool:
                raise ReloadOperationError(f"allow.{key} must be a boolean")
            if key == "providerRestart":
                allow_provider_restart = member
            else:
                allow_view_rebuild = member
    return document, digest, allow_provider_restart, allow_view_rebuild


def reload_candidate_from_document(
    document: Mapping[str, Any],
    *,
    source_name: str = "<config.reload>",
    structural_options: StructuralValidationOptions | None = None,
    registry_options: RegistryValidationOptions | None = None,
    semantic_options: SemanticValidationOptions | None = None,
    security_options: SecurityValidationOptions | None = None,
    construction_options: ConstructionPlanOptions | None = None,
) -> ReloadCandidate:
    """Revalidate one received canonical document through the pipeline.

    Server-authoritative preparation (ADR-0002 D3): the received
    document is run through the ordinary inert validation stages 3-10
    under the instance's own options. The composition stages (local
    imports, includes, interpolation) are skipped deliberately: the
    received document is the canonical serialization that
    ``avui config normalize`` emits and carries none of them. A
    document that fails any stage raises
    :class:`avui.config.reload.ReloadValidationError` before any target
    activity.
    """

    source = SourceDocument(value=deepcopy(dict(document)))
    result = _run_pipeline_stages(
        source,
        structural_options=structural_options,
        registry_options=registry_options,
        semantic_options=semantic_options,
        security_options=security_options,
        construction_options=construction_options,
    )
    return reload_candidate_from_result(result, source_name=source_name)


def _run_pipeline_stages(
    source: SourceDocument,
    *,
    structural_options: StructuralValidationOptions | None,
    registry_options: RegistryValidationOptions | None,
    semantic_options: SemanticValidationOptions | None,
    security_options: SecurityValidationOptions | None,
    construction_options: ConstructionPlanOptions | None,
) -> ConstructionResult:
    structural = validate_app_structure(
        source, structural_options or StructuralValidationOptions()
    )
    if structural.document is None:
        return ConstructionResult(structural)
    document = structural.document
    diagnostics = list(structural.diagnostics)
    registry = validate_app_registry(document, registry_options)
    document = registry.document or document
    diagnostics.extend(registry.diagnostics)
    references = validate_app_references(document, registry_options)
    document = references.document or document
    diagnostics.extend(references.diagnostics)
    semantic = validate_app_semantics(
        document, semantic_options or SemanticValidationOptions()
    )
    document = semantic.document or document
    diagnostics.extend(semantic.diagnostics)
    security = validate_app_security(
        document, security_options or SecurityValidationOptions()
    )
    document = security.document or document
    diagnostics.extend(security.diagnostics)
    plan = build_app_construction_plan(
        document, construction_options or ConstructionPlanOptions()
    )
    plan.source.diagnostics[:0] = diagnostics
    return plan


def validate_reload_result(value: object) -> dict[str, object]:
    """Validate one ``ConfigReloadResult`` against the v1 schema shape."""

    if not isinstance(value, Mapping):
        raise ReloadOperationError("ConfigReloadResult must be an object")
    if frozenset(value) != {"generation", "outcome", "applied", "rejected", "diagnostics"}:
        raise ReloadOperationError("ConfigReloadResult has an invalid object shape")
    generation = value["generation"]
    if type(generation) is not int or not 0 <= generation <= 2**64 - 1:
        raise ReloadOperationError("generation must be an integer in [0, 2**64-1]")
    outcome = value["outcome"]
    if outcome not in _OUTCOMES:
        raise ReloadOperationError(f"outcome {outcome!r} is outside the closed set")
    applied = _validate_change_list(value["applied"], "applied")
    rejected = _validate_change_list(value["rejected"], "rejected")
    if outcome == OUTCOME_APPLIED and rejected:
        raise ReloadOperationError("an applied result reports no rejected changes")
    if outcome == OUTCOME_REJECTED and applied:
        raise ReloadOperationError("a rejected result reports no applied changes")
    diagnostics = value["diagnostics"]
    if not isinstance(diagnostics, list) or len(diagnostics) > MAX_DIAGNOSTICS:
        raise ReloadOperationError(
            f"diagnostics must be an array of at most {MAX_DIAGNOSTICS} entries"
        )
    for diagnostic in diagnostics:
        if not isinstance(diagnostic, Mapping):
            raise ReloadOperationError("each diagnostic must be an object")
    return {
        "generation": generation,
        "outcome": outcome,
        "applied": applied,
        "rejected": rejected,
        "diagnostics": deepcopy(list(diagnostics)),
    }


def _validate_change_list(value: object, field_name: str) -> list[dict[str, object]]:
    if not isinstance(value, list) or len(value) > MAX_CHANGE_ENTRIES:
        raise ReloadOperationError(
            f"{field_name} must be an array of at most {MAX_CHANGE_ENTRIES} entries"
        )
    validated: list[dict[str, object]] = []
    for entry in value:
        if not isinstance(entry, Mapping):
            raise ReloadOperationError(f"each {field_name} entry must be an object")
        entry_keys = frozenset(entry)
        required = {"path", "action", "classification"}
        if not required.issubset(entry_keys) or entry_keys - required - {"detail"}:
            raise ReloadOperationError(f"{field_name} entry has an invalid object shape")
        path = entry["path"]
        if (
            not isinstance(path, str)
            or not path
            or len(path.encode("utf-8", "replace")) > 1024
        ):
            raise ReloadOperationError(
                f"{field_name} entry path must be at most 1024 bytes of text"
            )
        action = entry["action"]
        if not isinstance(action, str) or not 1 <= len(action) <= 64:
            raise ReloadOperationError(
                f"{field_name} entry action must be 1..64 characters"
            )
        classification = entry["classification"]
        if classification not in _CLASSIFICATIONS:
            raise ReloadOperationError(
                f"{field_name} entry classification {classification!r} is not closed"
            )
        detail = entry.get("detail")
        if detail is not None and (
            not isinstance(detail, str)
            or len(detail) > 256
            or _DETAIL_CONTROL.search(detail)
        ):
            raise ReloadOperationError(
                f"{field_name} entry detail must be bounded sanitized single-line text"
            )
        item: dict[str, object] = {
            "path": path,
            "action": action,
            "classification": classification,
        }
        if detail is not None:
            item["detail"] = detail
        validated.append(item)
    return validated


class ReloadConsentPolicy(Protocol):
    """S3 consent routing for external sessions (ADR-0002 D7).

    Implementations present the redacted delta summary (changed paths
    and classifications, never values derived from secrets) and return
    normally on consent. Refusal raises :class:`ConsentRequiredError`
    (a decision is still pending) or :class:`ConsentDeniedError`.
    """

    def consent(self, summary: Mapping[str, object]) -> None:
        ...


def consent_summary(plan: ReloadPlan) -> dict[str, object]:
    """Build the redacted delta summary from one evaluated plan.

    Carries changed paths and classification counts only — never detail
    values ([file 14, 15.1.2] redaction applies).
    """

    counts: dict[str, int] = {}
    paths: list[str] = []
    for change in plan.changes:
        counts[change.classification] = counts.get(change.classification, 0) + 1
        paths.append(change.path)
    return {
        "changedPathCount": len(paths),
        "changedPaths": paths,
        "classificationCounts": counts,
        "truncatedChangeCount": plan.truncated_change_count,
    }


class ReloadOperationAdapter:
    """Resolver/dispatcher adapter for the ``config.reload`` operation.

    The host wires the adapter with its live :class:`ReloadTarget`, the
    ``config.reload`` authority hook (the fourteenth scoped grant,
    rechecked at the final action point through the engine), the
    optional S3 consent policy for external sessions, the audit log,
    and a monotonic millisecond clock. The central dispatcher delegates
    to :meth:`handle` after envelope reception (integration wiring is
    recorded for the batch integrator).
    """

    def __init__(
        self,
        target: ReloadTarget,
        *,
        authorize: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        consent: ReloadConsentPolicy | None = None,
        sessions: SessionRegistry | None = None,
        audit: AuditLog | None = None,
        clock: Callable[[], int] | None = None,
        admission_gate: Callable[[ReloadRequestEnvelope], None] | None = None,
        max_active_traces: int = 16,
    ) -> None:
        if not callable(getattr(target, "running_document", None)):
            raise TypeError("reload adapter target must implement ReloadTarget")
        if clock is not None and not callable(clock):
            raise TypeError("reload adapter clock must be callable")
        self._target = target
        self._authorize = authorize
        self._cancelled = cancelled
        self._consent = consent
        self._sessions = sessions
        self._audit = audit
        self._clock = clock or (lambda: time.monotonic_ns() // 1_000_000)
        self._admission_gate = admission_gate
        self._max_active_traces = max_active_traces
        self._active_traces: set[str] = set()

    # -- audit helpers ---------------------------------------------------

    def _audit_origin(
        self, request: ReloadRequestEnvelope
    ) -> tuple[str, str, AuditClientIdentity]:
        session_id = request.session_id
        if session_id is None or session_id == "internal":
            return "internal", "host", INTERNAL_AUDIT_IDENTITY
        record = (
            None
            if self._sessions is None
            else self._sessions.find_for_admission(session_id)
        )
        if record is None:
            return (
                session_id,
                "host",
                AuditClientIdentity("unknown", "", "unknown", "unknown"),
            )
        return (
            session_id,
            record.adapter.value,
            AuditClientIdentity(
                record.identity.name,
                record.identity.version,
                record.identity.transport,
                record.identity.origin,
            ),
        )

    def _audit_append(
        self,
        request: ReloadRequestEnvelope,
        event: str,
        status: str,
        *,
        payload: Mapping[str, object] | None,
        capability_check: AuditCapabilityCheck | None = None,
        error_code: str | None = None,
    ) -> None:
        if self._audit is None:
            return
        session_id, adapter, identity = self._audit_origin(request)
        payload_value = (
            cast("JsonValue", dict(payload)) if payload is not None else None
        )
        self._audit.append(
            AuditEntry(
                session_id,
                adapter,
                identity,
                request.trace_id,
                event,
                status,
                payload_value,
                operation=RELOAD_METHOD,
                target=request.target,
                capability_check=capability_check,
                error_code=error_code,
            )
        )

    # -- error conversion ------------------------------------------------

    def _engine_error(self, error: Exception) -> ReloadOperationErrorRecord:
        if isinstance(error, ReloadValidationError):
            return ReloadOperationErrorRecord(
                "validation.failed",
                "config",
                False,
                "the reload candidate failed validation under the instance profile",
                {"engine_code": error.code},
            )
        if isinstance(error, ReloadDeniedError):
            return ReloadOperationErrorRecord(
                "capability.denied",
                "capability",
                False,
                "the reload authority was revoked before application",
            )
        if isinstance(error, ReloadCancelledError):
            return ReloadOperationErrorRecord(
                "operation.cancelled",
                "protocol",
                True,
                "the reload was cancelled before any mutation",
            )
        if isinstance(error, ReloadTransactionError):
            return ReloadOperationErrorRecord(
                "config.reload.failed",
                "config",
                True,
                (
                    "the validated delta failed during application; the "
                    "instance state was restored"
                ),
                dict(error.context) if error.context else None,
            )
        raise error

    # -- main entry ------------------------------------------------------

    def handle(self, request: ReloadRequestEnvelope) -> ReloadOperationOutcome:
        """Admit, evaluate, and execute one reload operation request."""

        deadline = self._clock() + request.timeout_ms
        if request.trace_id in self._active_traces:
            return self._completed(
                request,
                ReloadOperationErrorRecord(
                    "validation.failed",
                    "protocol",
                    False,
                    "a reload with this trace id is already active",
                ),
                audit_status="duplicate-trace",
            )
        if len(self._active_traces) >= self._max_active_traces:
            return self._completed(
                request,
                ReloadOperationErrorRecord(
                    "operation.timeout",
                    "protocol",
                    True,
                    "the reload admission queue is saturated",
                ),
                audit_status="queue-saturated",
            )
        self._active_traces.add(request.trace_id)
        try:
            return self._handle_admitted(request, deadline)
        finally:
            self._active_traces.discard(request.trace_id)

    def _dispatch_authority(
        self, request: ReloadRequestEnvelope
    ) -> ReloadOperationErrorRecord | None:
        """Run the dispatch-time authority check (ADR-0002 D7)."""

        if self._authorize is None:
            return None
        try:
            self._authorize(request.target)
        except ReloadDeniedError:
            return ReloadOperationErrorRecord(
                "capability.denied",
                "capability",
                False,
                "the session does not hold the config.reload grant",
            )
        except Exception as error:  # noqa: BLE001 - authority hook contract
            if is_process_fatal(error):
                raise
            return ReloadOperationErrorRecord(
                "capability.denied",
                "capability",
                False,
                "the session does not hold the config.reload grant",
            )
        return None

    def _handle_admitted(
        self, request: ReloadRequestEnvelope, deadline: int
    ) -> ReloadOperationOutcome:
        # Dispatch-time authority check (ADR-0002 D7): after argument
        # validation (which happened in decode) and before queue
        # submission.
        denial = self._dispatch_authority(request)
        if denial is not None:
            self._audit_append(
                request,
                "capability.check",
                "denied",
                payload=self._audit_payload(request),
                capability_check=AuditCapabilityCheck(RELOAD_GRANT, "denied"),
                error_code="capability.denied",
            )
            return self._completed(request, denial)
        self._audit_append(
            request,
            "capability.check",
            "granted",
            payload=self._audit_payload(request),
            capability_check=AuditCapabilityCheck(RELOAD_GRANT, "granted"),
        )

        if request.session_id not in {None, "internal"} and self._sessions is not None:
            record = self._sessions.find_for_admission(request.session_id or "")
            if record is None or record.state is not SessionState.ACTIVE:
                return self._completed(
                    request,
                    ReloadOperationErrorRecord(
                        "session.not-active",
                        "capability",
                        True,
                        "control session is not active",
                        {"sessionId": request.session_id},
                    ),
                )
        if self._admission_gate is not None:
            try:
                self._admission_gate(request)
            except Exception as error:  # noqa: BLE001 - admission contract
                if is_process_fatal(error):
                    raise
                return self._completed(
                    request,
                    ReloadOperationErrorRecord(
                        "validation.failed",
                        "protocol",
                        False,
                        "the reload was not admitted to the operation queue",
                    ),
                )
        if self._clock() >= deadline:
            return self._timeout(request)

        # Server-authoritative revalidation (ADR-0002 D3): under the
        # instance's profile, trust stance, and roots. Zero target
        # activity happens before this point on a content failure.
        try:
            candidate = reload_candidate_from_document(request.document)
        except ReloadValidationError as error:
            if is_process_fatal(error):
                raise
            return self._completed(
                request,
                ReloadOperationErrorRecord(
                    "validation.failed",
                    "config",
                    False,
                    "the received document failed the instance validation pipeline",
                    {"engine_code": error.code},
                ),
            )
        plan = evaluate_reload_plan(
            candidate,
            self._target,
            allow_provider_restart=request.allow_provider_restart,
            allow_view_rebuild=request.allow_view_rebuild,
        )
        if self._clock() >= deadline:
            return self._timeout(request)

        if request.session_id not in {None, "internal"} and self._consent is not None:
            try:
                self._consent.consent(consent_summary(plan))
            except ConsentRequiredError:
                return self._completed(
                    request,
                    ReloadOperationErrorRecord(
                        "consent.required",
                        "capability",
                        False,
                        "the reload consent decision is still pending",
                    ),
                )
            except ConsentDeniedError:
                return self._completed(
                    request,
                    ReloadOperationErrorRecord(
                        "consent.denied",
                        "capability",
                        False,
                        "the consent decision refused this reload",
                    ),
                )
            except Exception as error:  # noqa: BLE001 - contained hook failure
                if is_process_fatal(error):
                    raise
                return self._completed(
                    request,
                    ReloadOperationErrorRecord(
                        "consent.denied",
                        "capability",
                        False,
                        "the consent policy refused this reload",
                    ),
                )

        authorize = (
            (lambda: self._authorize(request.target))
            if self._authorize is not None
            else None
        )
        try:
            result = execute_reload_plan(
                plan,
                self._target,
                candidate.document,
                authorize=authorize,
                cancelled=self._cancelled,
            )
        except (
            ReloadValidationError,
            ReloadDeniedError,
            ReloadCancelledError,
            ReloadTransactionError,
        ) as error:
            if is_process_fatal(error):
                raise
            return self._completed(request, self._engine_error(error))
        return self._completed(request, None, result=validate_reload_result(result))

    def _timeout(self, request: ReloadRequestEnvelope) -> ReloadOperationOutcome:
        return self._completed(
            request,
            ReloadOperationErrorRecord(
                "operation.timeout",
                "protocol",
                True,
                "control operation exceeded its timeout",
                {"method": RELOAD_METHOD, "target": request.target},
            ),
        )

    def _audit_payload(self, request: ReloadRequestEnvelope) -> dict[str, object]:
        # Identity comes from the session/client fields, integrity from
        # the verified digest; the raw document payload is never stored
        # (ADR-0002 D7, [file 13, 14.2.2] redaction-before-retention).
        return {
            "method": RELOAD_METHOD,
            "target": request.target,
            "documentDigest": request.document_digest,
            "allow": {
                "providerRestart": request.allow_provider_restart,
                "viewRebuild": request.allow_view_rebuild,
            },
        }

    def _completed(
        self,
        request: ReloadRequestEnvelope,
        error: ReloadOperationErrorRecord | None,
        *,
        result: Mapping[str, object] | None = None,
        audit_status: str | None = None,
    ) -> ReloadOperationOutcome:
        outcome = ReloadOperationOutcome(
            request.id, request.trace_id, result=result, error=error
        )
        status = audit_status or ("succeeded" if outcome.ok else "failed")
        self._audit_append(
            request,
            "operation.result",
            status,
            payload=outcome.to_json(),
            error_code=None if error is None else error.code,
        )
        return outcome


def advertise_reload_operation(*, target_wired: bool) -> Mapping[str, object] | None:
    """Return the reload capability advertisement when it is usable.

    Capability truth (invariant 7): the operation is advertised only
    when a live ``ReloadTarget`` is wired into an adapter; a host
    without reload support advertises nothing rather than a link-only
    surface.
    """

    if not target_wired:
        return None
    return {
        "method": RELOAD_METHOD,
        "grant": RELOAD_GRANT,
        "sideEffect": RELOAD_SIDE_EFFECT,
        "idempotent": RELOAD_IDEMPOTENT,
        "timeout": {
            "defaultMs": RELOAD_DEFAULT_TIMEOUT_MS,
            "minMs": RELOAD_MIN_TIMEOUT_MS,
            "maxMs": RELOAD_MAX_TIMEOUT_MS,
        },
        "argumentsSchema": RELOAD_ARGUMENTS_SCHEMA,
        "resultSchema": RELOAD_RESULT_SCHEMA,
        "allow": {
            "providerRestart": "Admit deltas classified provider-restart.",
            "viewRebuild": "Admit deltas classified view-rebuild.",
        },
        "maxEnvelopeBytes": RELOAD_MAX_ENVELOPE_BYTES,
        "maxDocumentDepth": RELOAD_MAX_DOCUMENT_DEPTH,
    }

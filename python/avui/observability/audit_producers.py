"""Producer adapters for the operator audit log (AVUI-OBS-018/020).

The audit *storage* itself is complete (``avui.control.audit.AuditLog`` and
``avui.persistence.audit_storage``); this module adds the missing
consequential-action producers of spec file 13 Table 14.24: ordinary local
command invocation, process execution, generic framework file writes,
configuration reloads, exports, approval decisions, and plugin
lifecycle/override/quarantine actions.

Producer contract:

- Every record carries a mandatory caller-supplied trace ID, so one query
  reconstructs an incident end to end (trace IDs correlate with the
  observability session's trace buffer).
- Records ride the ordinary ``avui.audit/v1`` machinery: redaction runs
  before retention, ``payloadDigest`` commits to the pre-redaction payload,
  and the record set stays schema-valid under the closed event vocabulary
  of [file 10 §11.7.3].
- Sink or storage failure is contained: the local action is never lost, the
  failure is counted and retained as one bounded diagnostic. Only a host
  that explicitly selects ``fail_closed`` converts audit failure into action
  refusal.
- Bounded backpressure: diagnostics retention is bounded with a visible
  drop counter; emission never blocks.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from avui.control.audit import (
    AuditCapabilityCheck,
    AuditEntry,
    AuditLog,
    AuditRecord,
    INTERNAL_AUDIT_IDENTITY,
)
from avui.core.persistence import JsonValue, exact_json_value
from avui.errors import AvuiError

INTERNAL_SESSION: Final = "internal"
INTERNAL_ADAPTER: Final = "host"
MAX_DIAGNOSTICS: Final = 256
MAX_PAYLOAD_KEYS: Final = 64


class AuditProducerError(AvuiError):
    """A producer invocation violated the closed producer contract."""

    default_code = "observability.audit_producer_invalid"
    default_remediation = (
        "Supply a mandatory trace ID and a bounded payload mapping."
    )


@dataclass(frozen=True, slots=True)
class ProducerDiagnostic:
    """One bounded, sanitized audit-pipeline failure."""

    code: str
    summary: str


@dataclass(frozen=True, slots=True)
class ProducerCounters:
    """Visible producer accounting (bounded backpressure story)."""

    emitted: int
    contained: int
    diagnostics_dropped: int


def _trace_id(trace_id: object) -> str:
    if not isinstance(trace_id, str) or not trace_id:
        raise AuditProducerError(
            "audit producers require a non-empty trace ID",
            code="observability.audit_trace_required",
            remediation="Thread the observability session trace ID into "
            "every consequential local action.",
        )
    if len(trace_id.encode("utf-8", "replace")) > 256:
        raise AuditProducerError(
            "audit trace ID must be bounded text",
            code="observability.audit_trace_required",
        )
    return trace_id


def _bounded_payload(payload: Mapping[str, object] | None) -> dict[str, JsonValue]:
    if payload is None:
        return {}
    if not isinstance(payload, Mapping) or len(payload) > MAX_PAYLOAD_KEYS:
        raise AuditProducerError(
            "audit payload must be a bounded mapping",
            code="observability.audit_payload_invalid",
        )
    converted = exact_json_value(dict(payload), context="audit producer payload")
    if not isinstance(converted, dict):
        raise AuditProducerError(
            "audit payload must be a JSON object",
            code="observability.audit_payload_invalid",
        )
    return converted


class LocalAuditProducers:
    """Producer adapters over one writer-owned :class:`AuditLog`."""

    def __init__(
        self,
        audit_log: AuditLog,
        *,
        session_id: str = INTERNAL_SESSION,
        fail_closed: bool = False,
    ) -> None:
        if not isinstance(audit_log, AuditLog):
            raise AuditProducerError(
                "audit producers require an AuditLog",
                code="observability.audit_producer_invalid",
            )
        if not isinstance(session_id, str) or not session_id:
            raise AuditProducerError(
                "audit producer session id must be non-empty text",
                code="observability.audit_producer_invalid",
            )
        self._audit_log = audit_log
        self._session_id = session_id
        self._fail_closed = bool(fail_closed)
        self._emitted = 0
        self._contained = 0
        self._diagnostics: list[ProducerDiagnostic] = []
        self._dropped = 0

    # -- accounting --------------------------------------------------------

    @property
    def counters(self) -> ProducerCounters:
        return ProducerCounters(self._emitted, self._contained, self._dropped)

    @property
    def diagnostics(self) -> tuple[ProducerDiagnostic, ...]:
        return tuple(self._diagnostics)

    @property
    def fail_closed(self) -> bool:
        return self._fail_closed

    def _record(
        self,
        event: str,
        trace_id: str,
        status: str,
        payload: Mapping[str, object] | None,
        *,
        operation: str | None = None,
        target: str | None = None,
        approval_ref: str | None = None,
        error_code: str | None = None,
        capability_check: AuditCapabilityCheck | None = None,
    ) -> AuditRecord | None:
        entry = AuditEntry(
            self._session_id,
            INTERNAL_ADAPTER,
            INTERNAL_AUDIT_IDENTITY,
            _trace_id(trace_id),
            event,
            status,
            _bounded_payload(payload),
            operation=operation,
            target=target,
            approval_ref=approval_ref,
            error_code=error_code,
            capability_check=capability_check,
        )
        try:
            record = self._audit_log.append(entry)
        except Exception as error:  # noqa: BLE001 - containment boundary
            self._contained += 1
            diagnostic = ProducerDiagnostic(
                "observability.audit_write_contained",
                f"{type(error).__name__}",
            )
            if len(self._diagnostics) >= MAX_DIAGNOSTICS:
                self._dropped += 1
                self._diagnostics.pop(0)
            self._diagnostics.append(diagnostic)
            if self._fail_closed:
                raise
            return None
        self._emitted += 1
        return record

    # -- producers ---------------------------------------------------------

    def command_invoked(
        self,
        trace_id: str,
        *,
        command: str,
        target: str | None = None,
        arguments: Mapping[str, object] | None = None,
        status: str = "ok",
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One ordinary local command invocation (Table 14.24)."""

        return self._record(
            "operation.invoke",
            trace_id,
            status,
            {"command": command, "arguments": dict(arguments or {})},
            operation="command.invoke",
            target=target,
            error_code=error_code,
        )

    def process_executed(
        self,
        trace_id: str,
        *,
        command_name: str,
        exit_code: int | None = None,
        status: str = "ok",
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One managed process execution ([file 06] command providers)."""

        return self._record(
            "operation.invoke",
            trace_id,
            status,
            {"command": command_name, "exitCode": exit_code},
            operation="process.execute",
            error_code=error_code,
        )

    def file_written(
        self,
        trace_id: str,
        *,
        path: str,
        byte_count: int | None = None,
        status: str = "ok",
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One generic framework file write."""

        return self._record(
            "operation.invoke",
            trace_id,
            status,
            {"path": path, "byteCount": byte_count},
            operation="framework.file-write",
            error_code=error_code,
        )

    def config_reload(
        self,
        trace_id: str,
        *,
        status: str,
        summary: Mapping[str, object] | None = None,
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One configuration reload attempt (applied/rejected/failed/denied)."""

        return self._record(
            "config.reload",
            trace_id,
            status,
            dict(summary or {}),
            operation="config.reload",
            error_code=error_code,
        )

    def export_performed(
        self,
        trace_id: str,
        *,
        export_format: str,
        byte_count: int | None = None,
        target: str | None = None,
        status: str = "ok",
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One data export (AVUI-SER-018)."""

        return self._record(
            "data.export",
            trace_id,
            status,
            {"format": export_format, "byteCount": byte_count},
            operation="model.export",
            target=target,
            error_code=error_code,
        )

    def approval_decided(
        self,
        trace_id: str,
        *,
        approval_ref: str,
        decision: str,
        grant: str | None = None,
        status: str = "ok",
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One local approval decision (mirrors [file 09, Table 10.6])."""

        capability_check = None
        if grant is not None:
            capability_check = AuditCapabilityCheck(grant, "granted")
        return self._record(
            "approval.decided",
            trace_id,
            status,
            {"decision": decision},
            operation=None,
            target=None,
            approval_ref=approval_ref,
            error_code=error_code,
            capability_check=capability_check,
        )

    def plugin_status_changed(
        self,
        trace_id: str,
        *,
        plugin: str,
        action: str,
        reason: str = "",
        status: str = "ok",
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One plugin enable/disable/quarantine operator action."""

        if action not in ("enable", "disable", "quarantine"):
            raise AuditProducerError(
                "plugin status action is unknown",
                code="observability.audit_producer_invalid",
                context={"action": str(action)},
            )
        return self._record(
            "lifecycle.control",
            trace_id,
            status,
            {"plugin": plugin, "reason": reason},
            operation=f"plugin.{action}",
            error_code=error_code,
        )

    def plugin_override(
        self,
        trace_id: str,
        audit_record: object,
        *,
        status: str = "ok",
        error_code: str | None = None,
    ) -> AuditRecord | None:
        """One registry override or status change audit intent (PLG-006).

        Consumes the unified plugin registry's
        ``RegistrationAuditRecord`` (P2) or the C++ manager's override
        records projected to the same document shape (P3).
        """

        document = audit_record.to_document()  # type: ignore[attr-defined]
        if not isinstance(document, Mapping):  # pragma: no cover - defensive
            raise AuditProducerError(
                "registry audit intent has an invalid document shape",
                code="observability.audit_producer_invalid",
            )
        return self._record(
            "operation.invoke",
            trace_id,
            status,
            dict(document),
            operation="registry.override",
            error_code=error_code,
        )


__all__ = [
    "INTERNAL_ADAPTER",
    "INTERNAL_SESSION",
    "MAX_DIAGNOSTICS",
    "AuditProducerError",
    "LocalAuditProducers",
    "ProducerCounters",
    "ProducerDiagnostic",
]

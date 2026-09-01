"""Shared widget-local ``model.export`` bridge."""

from __future__ import annotations

from collections.abc import Callable
import itertools
from pathlib import Path
from threading import Lock
from typing import Final, cast
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
)
from avui.control.audit import AuditEntry, AuditLog, INTERNAL_AUDIT_IDENTITY
from avui.core.persistence import JsonValue
from avui.persistence.export import (
    ExportDataset,
    ExportFormat,
    ExportOperationResult,
    ExportRequest,
    ExportScope,
    ExportService,
)
from avui.runtime import Lane, Message, PostResult, RuntimeQueue, Scheduler, Scope


MODEL_EXPORT_COMMAND_SCHEMA: Final = (
    ArgField("format", ArgKind.STRING, required=True),
    ArgField("destination", ArgKind.STRING, required=True),
    ArgField("scope", ArgKind.STRING, required=True),
    ArgField("force", ArgKind.BOOLEAN),
)

ExportDatasetFactory = Callable[[ExportScope], ExportDataset]
_SERVICE_IDS = itertools.count(1)
_SERVICE_IDS_LOCK = Lock()
_COMPLETION_RECOVERY_MS = 50


def _service_correlation() -> str:
    with _SERVICE_IDS_LOCK:
        return f"local-export-{next(_SERVICE_IDS)}"


def _safe_diagnostic(value: object) -> str:
    output = str(value).replace("\x00", " ").replace("\r", " ").replace("\n", " ")
    return (output or "export failed")[:1_024]


def _audit_payload(
    request: ExportRequest,
    terminal: ExportOperationResult,
) -> JsonValue:
    payload: dict[str, JsonValue] = {
        "destination": str(request.destination),
        "format": request.format.value,
        "scope": request.scope.value,
        "rowCount": terminal.result.row_count if terminal.result is not None else 0,
    }
    if terminal.result is not None:
        payload["result"] = cast(JsonValue, terminal.result.to_json())
    else:
        payload["error"] = terminal.status
    return payload


def _append_audit(
    audit: AuditLog | None,
    trace_id: str,
    target: str,
    request: ExportRequest,
    terminal: ExportOperationResult,
) -> None:
    if audit is None:
        return
    try:
        audit.append(
            AuditEntry(
                "internal",
                "host",
                INTERNAL_AUDIT_IDENTITY,
                trace_id,
                "data.export",
                "succeeded" if terminal.status == "completed" else "failed",
                _audit_payload(request, terminal),
                operation="model.export",
                target=target,
            )
        )
    except Exception:
        # Cleanup and command completion remain terminal if a caller closes an
        # externally supplied audit log out of order.
        pass


def _command_result(terminal: ExportOperationResult) -> CommandResult:
    if terminal.status == "completed" and terminal.result is not None:
        return CommandResult.completed(terminal.result.to_json())
    return CommandResult.failed(
        _safe_diagnostic(terminal.diagnostic or "export failed")
    )


class _Active:
    __slots__ = (
        "command_correlation",
        "target",
        "request",
        "terminal",
        "recovery_timer",
    )

    def __init__(
        self,
        command_correlation: str,
        target: str,
        request: ExportRequest,
    ) -> None:
        self.command_correlation = command_correlation
        self.target = target
        self.request = request
        self.terminal: ExportOperationResult | None = None
        self.recovery_timer = 0


class WidgetExportController:
    """Snapshot on the writer and complete one local command from the queue."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._queue: RuntimeQueue | None = None
        self._commands: CommandRegistry | None = None
        self._exports: ExportService | None = None
        self._audit: AuditLog | None = None
        self._scheduler: Scheduler | None = None
        self._scope: Scope | None = None
        self._owner_kind = ""
        self._active: dict[str, _Active] = {}
        self._attached = False

    def attach(
        self,
        queue: RuntimeQueue,
        commands: CommandRegistry,
        exports: ExportService,
        audit: AuditLog,
        scheduler: Scheduler | None,
        scope: Scope | None,
        owner_kind: str,
    ) -> None:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("widget export queue must be a RuntimeQueue")
        if not isinstance(commands, CommandRegistry):
            raise TypeError("widget export commands must be a CommandRegistry")
        if not isinstance(exports, ExportService):
            raise TypeError("widget export service must be an ExportService")
        if not isinstance(audit, AuditLog):
            raise TypeError("widget export audit must be an AuditLog")
        if scheduler is not None and not isinstance(scheduler, Scheduler):
            raise TypeError("widget export scheduler must be a Scheduler or None")
        if scheduler is not None and not isinstance(scope, Scope):
            raise TypeError("widget export scheduler requires an owning Scope")
        if not isinstance(owner_kind, str) or not owner_kind:
            raise ValueError("widget export owner kind cannot be empty")
        with self._lock:
            if self._attached or self._active:
                raise RuntimeError("widget export controller is already attached")
            self._queue = queue
            self._commands = commands
            self._exports = exports
            self._audit = audit
            self._scheduler = scheduler
            self._scope = scope
            self._owner_kind = owner_kind
            self._attached = True

    @property
    def available(self) -> bool:
        with self._lock:
            return (
                self._attached
                and self._queue is not None
                and self._commands is not None
                and self._exports is not None
                and self._audit is not None
            )

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def start(
        self,
        context: CommandContext,
        target: str,
        dataset_factory: ExportDatasetFactory,
    ) -> CommandResult:
        with self._lock:
            if not self.available_unlocked:
                return CommandResult.failed(
                    "model.export: export services are unavailable"
                )
            exports = self._exports
            audit = self._audit
            scheduler = self._scheduler
            scope = self._scope
        assert exports is not None
        if not callable(dataset_factory):
            return CommandResult.failed("model.export: dataset factory is unavailable")

        try:
            format_value = context.args["format"]
            destination_value = context.args["destination"]
            scope_value = context.args["scope"]
            force_value = context.args.get("force", False)
            if not isinstance(format_value, str):
                raise ValueError("format is not supported")
            if not isinstance(destination_value, str):
                raise ValueError("destination must be text")
            if not isinstance(scope_value, str):
                raise ValueError("scope is not supported")
            request = ExportRequest(
                ExportFormat(format_value),
                Path(destination_value),
                ExportScope(scope_value),
                force_value,
            )
        except (KeyError, TypeError, ValueError) as error:
            return CommandResult.failed(f"model.export: {_safe_diagnostic(error)}")

        service_id = _service_correlation()
        with self._lock:
            if not self._attached:
                return CommandResult.failed(
                    "model.export: export services are unavailable"
                )
            self._active[service_id] = _Active(
                context.trace_id,
                target,
                request,
            )

        if scheduler is not None:
            try:
                owner = weakref.ref(self)

                def recover() -> None:
                    selected = owner()
                    if selected is not None:
                        selected._finish_ready(service_id)

                recovery_timer = scheduler.call_every(
                    _COMPLETION_RECOVERY_MS,
                    recover,
                    scope,
                )
                with self._lock:
                    active = self._active.get(service_id)
                    if not self._attached or active is None:
                        scheduler.cancel(recovery_timer)
                        return CommandResult.failed(
                            "model.export: export services are unavailable"
                        )
                    active.recovery_timer = recovery_timer
            except Exception as error:
                with self._lock:
                    self._active.pop(service_id, None)
                terminal = ExportOperationResult(
                    "failed",
                    service_id,
                    diagnostic=_safe_diagnostic(error),
                )
                _append_audit(audit, context.trace_id, target, request, terminal)
                return _command_result(terminal)

        try:
            dataset = dataset_factory(request.scope)
            if not isinstance(dataset, ExportDataset):
                raise TypeError("dataset factory returned a non-export dataset")
            owner = weakref.ref(self)

            def complete(terminal: ExportOperationResult) -> None:
                selected = owner()
                if selected is not None:
                    selected._queue_terminal(terminal)

            started = exports.start(request, dataset, service_id, complete)
        except Exception as error:
            with self._lock:
                active = self._active.pop(service_id, None)
            if scheduler is not None and active is not None and active.recovery_timer:
                scheduler.cancel(active.recovery_timer)
            terminal = ExportOperationResult(
                "failed",
                service_id,
                diagnostic=_safe_diagnostic(error),
            )
            _append_audit(audit, context.trace_id, target, request, terminal)
            return _command_result(terminal)

        if started.terminal is not None:
            with self._lock:
                active = self._active.pop(service_id, None)
            if scheduler is not None and active is not None and active.recovery_timer:
                scheduler.cancel(active.recovery_timer)
            _append_audit(audit, context.trace_id, target, request, started.terminal)
            return _command_result(started.terminal)
        return CommandResult.pending()

    @property
    def available_unlocked(self) -> bool:
        return (
            self._attached
            and self._queue is not None
            and self._commands is not None
            and self._exports is not None
            and self._audit is not None
        )

    def _queue_terminal(self, terminal: ExportOperationResult) -> None:
        with self._lock:
            active = self._active.get(terminal.correlation_id)
            if not self._attached or active is None:
                return
            active.terminal = terminal
            queue = self._queue
        if queue is None:
            return
        owner = weakref.ref(self)

        def finish() -> None:
            selected = owner()
            if selected is not None:
                selected._finish_ready(terminal.correlation_id)

        result = queue.post(
            Message(
                Lane.PROVIDER,
                finish,
                coalesce_key=f"widget-export-complete:{terminal.correlation_id}",
                replace_on_coalesce=True,
            )
        )
        if result is PostResult.REJECTED:
            queue.post(Message(Lane.INTERNAL, finish))

    def _finish_ready(self, correlation_id: str) -> None:
        with self._lock:
            if not self._attached:
                return
            active = self._active.get(correlation_id)
            if active is None or active.terminal is None:
                return
            self._active.pop(correlation_id)
            commands = self._commands
            audit = self._audit
            scheduler = self._scheduler
        if scheduler is not None and active.recovery_timer:
            scheduler.cancel(active.recovery_timer)
        _append_audit(
            audit,
            active.command_correlation,
            active.target,
            active.request,
            active.terminal,
        )
        if commands is not None:
            commands.complete(
                active.command_correlation,
                _command_result(active.terminal),
            )

    def detach(self, reason: str) -> None:
        diagnostic = _safe_diagnostic(reason)
        with self._lock:
            if not self._attached and not self._active:
                return
            self._attached = False
            active = self._active
            self._active = {}
            commands = self._commands
            exports = self._exports
            audit = self._audit
            scheduler = self._scheduler
            self._queue = None
            self._commands = None
            self._exports = None
            self._audit = None
            self._scheduler = None
            self._scope = None
            self._owner_kind = ""
        for service_id, operation in active.items():
            if scheduler is not None and operation.recovery_timer:
                scheduler.cancel(operation.recovery_timer)
            if exports is not None:
                exports.cancel(service_id, diagnostic)
            terminal = ExportOperationResult(
                "cancelled",
                service_id,
                diagnostic=diagnostic,
            )
            _append_audit(
                audit,
                operation.command_correlation,
                operation.target,
                operation.request,
                terminal,
            )
            if commands is not None:
                commands.complete(
                    operation.command_correlation,
                    CommandResult.failed(diagnostic),
                )


__all__ = [
    "MODEL_EXPORT_COMMAND_SCHEMA",
    "WidgetExportController",
]

"""Explicit-endpoint ``config.reload`` client (AVUI-CFG-023/CLI-006).

Client half of the reload control operation (ADR-0002 D2/D3/D10): the
caller hands over an already-canonical document and an explicitly
configured control endpoint address. The client

- validates the document through the ordinary inert pipeline *before
  any transmission* (AVUI-CLI-002; a document that fails is a content
  failure and nothing is sent);
- binds the canonical serialization with its ``sha256`` digest in the
  closed ``avui.control.config.reload/v1`` arguments object;
- sends the ``config.reload`` envelope through the injected transport
  to the explicit endpoint — there is no ambient instance discovery of
  any kind (no port, process, environment, or home-directory scans);
- decodes the stable response, validates the ``ConfigReloadResult``
  shape, and maps the outcome onto the stable exit codes (0 applied,
  1 local validation failure or rejected delta, 2 usage/environment
  fault with the failing step named).

The local Unix-domain-socket transport itself is host wiring (the
``avui-host`` framed-envelope machinery per ADR-0002 D6.3); the client
takes it as an injected :class:`ReloadTransport` seam, which keeps the
mapping deterministic and testable.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
import json
import re
from typing import Final, Protocol

from ..config.reload import (
    OUTCOME_APPLIED,
    ReloadCandidate,
    ReloadValidationError,
)
from ..core import AddressError, canonicalize_address, parse_address
from ..core.persistence import exact_json_value
from ..errors import ProtocolError, is_process_fatal
from .capabilities import CONTROL_ENVELOPE
from .reload_operation import (
    RELOAD_DEFAULT_TIMEOUT_MS,
    RELOAD_MAX_ENVELOPE_BYTES,
    RELOAD_MAX_TIMEOUT_MS,
    RELOAD_METHOD,
    RELOAD_MIN_TIMEOUT_MS,
    RELOAD_TARGET_CLASS,
    ReloadOperationError,
    document_digest,
    reload_candidate_from_document,
    validate_reload_result,
)

#: Stable exit codes (ADR-0002 D10, AVUI-CLI-003 mapping).
class ReloadExitCode(IntEnum):
    APPLIED = 0
    CONTENT = 1
    ENVIRONMENT = 2


#: The failing step named by every exit-2 diagnostic (ADR-0002 D10).
RELOAD_CLIENT_STEPS: Final = ("resolve", "connect", "handshake", "transmit", "decode")

_DIGEST: Final = re.compile(r"^sha256:[0-9a-f]{64}$")

_CLOSED_ERROR_CODES: Final = frozenset(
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


class ReloadClientError(ProtocolError):
    """A reload client request could not be prepared or completed."""

    default_code = "config.reload.failed"


@dataclass(frozen=True, slots=True)
class ReloadClientFailure:
    """One stable client-side failure with its failing step and exit."""

    code: str
    step: str
    exit_code: ReloadExitCode
    message: str
    context: dict[str, object] | None = None

    def __post_init__(self) -> None:
        if self.code not in _CLOSED_ERROR_CODES:
            raise ValueError(f"reload client error code {self.code!r} is not closed")
        if self.step not in RELOAD_CLIENT_STEPS:
            raise ValueError(f"reload client step {self.step!r} is not closed")
        if not isinstance(self.exit_code, ReloadExitCode):
            raise TypeError("reload client exit code must be a ReloadExitCode")
        if (
            not isinstance(self.message, str)
            or not self.message
            or "\n" in self.message
            or "\r" in self.message
            or "\x00" in self.message
            or len(self.message) > 1024
        ):
            raise ValueError("reload client message must be bounded single-line text")

    def to_json(self) -> dict[str, object]:
        output: dict[str, object] = {
            "code": self.code,
            "step": self.step,
            "exitCode": int(self.exit_code),
            "message": self.message,
        }
        if self.context is not None:
            output["context"] = dict(self.context)
        return output


@dataclass(frozen=True, slots=True)
class ReloadClientResult:
    """The terminal outcome of one client reload attempt.

    ``result`` is the validated ``ConfigReloadResult`` on exit 0/1; on
    exit 2, ``failure`` names the failing step and no partial result is
    reported (ADR-0002 D10).
    """

    exit_code: ReloadExitCode
    endpoint: str
    trace_id: str
    result: dict[str, object] | None = None
    failure: ReloadClientFailure | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.exit_code, ReloadExitCode):
            raise TypeError("reload result exit code must be a ReloadExitCode")
        if (self.result is None) == (self.failure is None):
            raise ValueError(
                "reload result requires exactly one result or failure"
            )
        if self.exit_code is ReloadExitCode.APPLIED and self.failure is not None:
            raise ValueError("an applied outcome reports no failure")
        if self.exit_code is ReloadExitCode.ENVIRONMENT and self.result is not None:
            raise ValueError("an environment fault reports no partial result")


class ReloadTransport(Protocol):
    """The injected endpoint transport seam (ADR-0002 D6.3).

    Implementations transmit one encoded ``avui.control/v1`` envelope to
    the explicit endpoint and return the raw response bytes, honoring
    the operation timeout budget.
    """

    def request(
        self, endpoint: str, payload: bytes, *, timeout_ms: int
    ) -> bytes:
        ...


def prepare_reload_document(
    document: Mapping[str, object],
    *,
    source_name: str = "<reload>",
) -> ReloadCandidate:
    """Validate the document through the pipeline before transmission.

    Client-side pass of ADR-0002 D3: this confers no authority and the
    instance still revalidates server-side; it exists to fail fast and
    to keep the no-unvalidated-execution-path property (AVUI-CLI-002).
    A failing document raises
    :class:`avui.config.reload.ReloadValidationError` (content failure,
    exit 1) and nothing is ever sent.
    """

    return reload_candidate_from_document(document, source_name=source_name)


def build_reload_request(
    candidate: ReloadCandidate | Mapping[str, object],
    *,
    target: str,
    id: str,
    trace_id: str,
    allow_provider_restart: bool = False,
    allow_view_rebuild: bool = False,
    timeout_ms: int | None = None,
    capability_token: str | None = None,
    session_id: str | None = None,
    cancellation_token: str | None = None,
    idempotency_key: str | None = None,
    max_bytes: int = RELOAD_MAX_ENVELOPE_BYTES,
) -> bytes:
    """Encode one ``config.reload`` request envelope (canonical JSON).

    ``candidate`` is either a prepared :class:`ReloadCandidate` or the
    already-validated canonical document mapping. The digest binds the
    exact canonical serialization transmitted.
    """

    if type(max_bytes) is not int or max_bytes < 1024:
        raise ValueError("max_bytes must be an integer of at least 1024")
    document = (
        candidate.document if isinstance(candidate, ReloadCandidate) else candidate
    )
    try:
        canonical = exact_json_value(document, context="config.reload document")
    except ValueError as error:
        raise ReloadClientError(
            f"config.reload document is not exact finite JSON: {error}"
        ) from error
    if not isinstance(canonical, dict):
        raise ReloadClientError("config.reload document must be an object")
    try:
        parsed_target = parse_address(target)
        canonical_target = canonicalize_address(target)
    except (AddressError, TypeError) as error:
        raise ReloadClientError(
            f"control target is not a valid avui address: {target}"
        ) from error
    if parsed_target.object_class != RELOAD_TARGET_CLASS:
        raise ReloadClientError(
            f"operation {RELOAD_METHOD!r} does not admit target class "
            f"{parsed_target.object_class!r}"
        )
    for name, value in (
        ("id", id),
        ("traceId", trace_id),
        ("capabilityToken", capability_token),
        ("sessionId", session_id),
        ("cancellationToken", cancellation_token),
        ("idempotencyKey", idempotency_key),
    ):
        if value is None:
            continue
        if not isinstance(value, str) or not value or "\x00" in value:
            raise ReloadClientError(f"{name} must be non-empty text")
        if len(value) > 256:
            raise ReloadClientError(f"{name} exceeds 256 characters")
    selected_timeout = RELOAD_DEFAULT_TIMEOUT_MS if timeout_ms is None else timeout_ms
    if type(selected_timeout) is not int:
        raise ReloadClientError("timeoutMs must be an integer")
    selected_timeout = min(
        max(selected_timeout, RELOAD_MIN_TIMEOUT_MS), RELOAD_MAX_TIMEOUT_MS
    )
    envelope: dict[str, object] = {
        "envelope": CONTROL_ENVELOPE,
        "id": id,
        "method": RELOAD_METHOD,
        "target": canonical_target,
        "arguments": {
            "document": canonical,
            "documentDigest": document_digest(canonical),
            "allow": {
                "providerRestart": allow_provider_restart,
                "viewRebuild": allow_view_rebuild,
            },
        },
        "traceId": trace_id,
        "timeoutMs": selected_timeout,
    }
    for key, value in (
        ("capabilityToken", capability_token),
        ("sessionId", session_id),
        ("cancellationToken", cancellation_token),
        ("idempotencyKey", idempotency_key),
    ):
        if value is not None:
            envelope[key] = value
    payload = json.dumps(
        envelope,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if len(payload) > max_bytes:
        raise ReloadClientError(
            f"envelope size {len(payload)} exceeds ceiling {max_bytes}"
        )
    return payload


def send_reload(
    transport: ReloadTransport,
    endpoint: str,
    payload: bytes,
    *,
    request_id: str,
    trace_id: str,
    timeout_ms: int = RELOAD_DEFAULT_TIMEOUT_MS,
) -> ReloadClientResult:
    """Transmit one encoded request and decode the stable response.

    No partial result is reported on an environment fault: every exit-2
    outcome names its failing step (resolve happened in
    :func:`build_reload_request`; here the steps are connect, transmit,
    and decode).
    """

    if not isinstance(endpoint, str) or not endpoint.strip() or "\x00" in endpoint:
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint if isinstance(endpoint, str) else "",
            trace_id,
            failure=ReloadClientFailure(
                "address.unresolvable",
                "resolve",
                ReloadExitCode.ENVIRONMENT,
                "no reachable control endpoint was configured",
                {"reason": "endpoint-required"},
            ),
        )
    if not isinstance(payload, (bytes, bytearray)):
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                "validation.failed",
                "resolve",
                ReloadExitCode.ENVIRONMENT,
                "the reload request was not encoded",
                {"reason": "payload-required"},
            ),
        )
    try:
        raw = transport.request(
            endpoint, bytes(payload), timeout_ms=timeout_ms
        )
    except TimeoutError:
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                "operation.timeout",
                "transmit",
                ReloadExitCode.ENVIRONMENT,
                "the control endpoint did not answer within the timeout budget",
            ),
        )
    except OSError:
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                "address.unresolvable",
                "connect",
                ReloadExitCode.ENVIRONMENT,
                "the control endpoint refused or lost the connection",
            ),
        )
    except Exception as error:  # noqa: BLE001 - transport seam contract
        if is_process_fatal(error):
            raise
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                "address.unresolvable",
                "connect",
                ReloadExitCode.ENVIRONMENT,
                "the transport failed before a response was received",
            ),
        )
    return _decode_response(
        raw, endpoint=endpoint, request_id=request_id, trace_id=trace_id
    )


def send_reload_request(
    transport: ReloadTransport,
    endpoint: str,
    candidate: ReloadCandidate | Mapping[str, object],
    *,
    target: str,
    id: str,
    trace_id: str,
    allow_provider_restart: bool = False,
    allow_view_rebuild: bool = False,
    timeout_ms: int | None = None,
    capability_token: str | None = None,
    session_id: str | None = None,
    cancellation_token: str | None = None,
    idempotency_key: str | None = None,
    max_bytes: int = RELOAD_MAX_ENVELOPE_BYTES,
) -> ReloadClientResult:
    """Prepare, encode, transmit, and decode one reload end to end.

    A raw document mapping is validated through the full inert pipeline
    here (ADR-0002 D3): nothing unvalidated is ever transmitted. A
    locally failing document is a content failure (exit 1) and no
    transport call happens.
    """

    if not isinstance(endpoint, str) or not endpoint.strip() or "\x00" in endpoint:
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint if isinstance(endpoint, str) else "",
            trace_id,
            failure=ReloadClientFailure(
                "address.unresolvable",
                "resolve",
                ReloadExitCode.ENVIRONMENT,
                "no reachable control endpoint was configured",
                {"reason": "endpoint-required"},
            ),
        )
    try:
        prepared = (
            candidate
            if isinstance(candidate, ReloadCandidate)
            else prepare_reload_document(candidate)
        )
    except ReloadValidationError as error:
        return ReloadClientResult(
            ReloadExitCode.CONTENT,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                "validation.failed",
                "resolve",
                ReloadExitCode.CONTENT,
                "the document failed local validation; nothing was sent",
                {"engine_code": error.code},
            ),
        )
    try:
        payload = build_reload_request(
            prepared,
            target=target,
            id=id,
            trace_id=trace_id,
            allow_provider_restart=allow_provider_restart,
            allow_view_rebuild=allow_view_rebuild,
            timeout_ms=timeout_ms,
            capability_token=capability_token,
            session_id=session_id,
            cancellation_token=cancellation_token,
            idempotency_key=idempotency_key,
            max_bytes=max_bytes,
        )
    except ReloadOperationError as error:
        code = (
            "envelope.unsupported-version"
            if error.code == "envelope.unsupported-version"
            else "validation.failed"
        )
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                code,
                "resolve",
                ReloadExitCode.ENVIRONMENT,
                "the reload request could not be prepared for transmission",
                {"reason": error.code},
            ),
        )
    return send_reload(
        transport,
        endpoint,
        payload,
        request_id=id,
        trace_id=trace_id,
        timeout_ms=(
            RELOAD_DEFAULT_TIMEOUT_MS if timeout_ms is None else min(
                max(timeout_ms, RELOAD_MIN_TIMEOUT_MS), RELOAD_MAX_TIMEOUT_MS
            )
        ),
    )


def _decode_response(
    raw: bytes,
    *,
    endpoint: str,
    request_id: str,
    trace_id: str,
) -> ReloadClientResult:
    def failure(
        code: str, message: str, context: dict[str, object] | None = None
    ) -> ReloadClientResult:
        return ReloadClientResult(
            ReloadExitCode.ENVIRONMENT,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                code, "decode", ReloadExitCode.ENVIRONMENT, message, context
            ),
        )

    try:
        text = bytes(raw).decode("utf-8", errors="strict")
        value = json.loads(text)
        exact_json_value(value, context="config.reload response")
    except (UnicodeError, json.JSONDecodeError, ValueError):
        return failure(
            "validation.failed", "the control response is not valid bounded JSON"
        )
    if not isinstance(value, dict):
        return failure("validation.failed", "the control response must be an object")
    if value.get("envelope") != CONTROL_ENVELOPE:
        return failure(
            "envelope.unsupported-version",
            "the control response carries an unsupported envelope version",
        )
    if value.get("id") != request_id:
        return failure(
            "validation.failed", "the control response does not correlate with the request"
        )
    response_trace = value.get("traceId")
    if not isinstance(response_trace, str) or not response_trace:
        return failure("validation.failed", "the control response has no trace id")
    has_result = "result" in value
    has_error = "error" in value
    if has_result == has_error:
        return failure(
            "validation.failed",
            "the control response requires exactly one result or error",
        )
    if has_error:
        return _map_error(value["error"], endpoint=endpoint, trace_id=trace_id)
    try:
        result = validate_reload_result(value["result"])
    except ReloadOperationError:
        return failure(
            "validation.failed", "the control response result is not a ConfigReloadResult"
        )
    exit_code = (
        ReloadExitCode.APPLIED
        if result["outcome"] == OUTCOME_APPLIED
        else ReloadExitCode.CONTENT
    )
    return ReloadClientResult(
        exit_code,
        endpoint,
        trace_id,
        result=result,
    )


def _map_error(
    error: object,
    *,
    endpoint: str,
    trace_id: str,
) -> ReloadClientResult:
    def client_failure(
        code: str, exit_code: ReloadExitCode, message: str
    ) -> ReloadClientResult:
        return ReloadClientResult(
            exit_code,
            endpoint,
            trace_id,
            failure=ReloadClientFailure(
                code, "decode", exit_code, message
            ),
        )

    if not isinstance(error, Mapping):
        return client_failure(
            "validation.failed",
            ReloadExitCode.ENVIRONMENT,
            "the control response error record is malformed",
        )
    code = error.get("code")
    message = error.get("message")
    if (
        not isinstance(code, str)
        or code not in _CLOSED_ERROR_CODES
        or not isinstance(message, str)
        or not message
    ):
        return client_failure(
            "validation.failed",
            ReloadExitCode.ENVIRONMENT,
            "the control response error record is malformed",
        )
    context = error.get("context")
    if (
        code == "validation.failed"
        and isinstance(context, Mapping)
        and context.get("reason") == "unknown-operation"
    ):
        # A peer too old to know the operation is an environment fault,
        # not a content failure (ADR-0002 D10).
        return client_failure(
            "validation.failed",
            ReloadExitCode.ENVIRONMENT,
            "the instance does not support the config.reload operation",
        )
    if code == "validation.failed":
        return client_failure(
            "validation.failed",
            ReloadExitCode.CONTENT,
            message if len(message) <= 1024 else message[:1021] + "...",
        )
    return client_failure(
        code,
        ReloadExitCode.ENVIRONMENT,
        message if len(message) <= 1024 else message[:1021] + "...",
    )


__all__ = [
    "RELOAD_CLIENT_STEPS",
    "ReloadCandidate",
    "ReloadClientError",
    "ReloadClientFailure",
    "ReloadClientResult",
    "ReloadExitCode",
    "ReloadTransport",
    "build_reload_request",
    "prepare_reload_document",
    "send_reload",
    "send_reload_request",
]

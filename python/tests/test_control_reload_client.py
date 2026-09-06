"""Explicit-endpoint ``config.reload`` client (AVUI-CLI-006, ADR-0002 D10)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from avui.config.reload import ReloadValidationError
from avui.control.reload_client import (
    RELOAD_CLIENT_STEPS,
    ReloadClientFailure,
    ReloadClientResult,
    ReloadExitCode,
    build_reload_request,
    prepare_reload_document,
    send_reload,
    send_reload_request,
)
from avui.control.reload_operation import (
    document_digest,
)
from tests.test_control_reload_operation import _canonical, _mutated

TARGET = "avui://app/com.example.reload-demo"

APPLIED_RESULT = {
    "generation": 12,
    "outcome": "applied",
    "applied": [
        {
            "path": "settings.target_fps",
            "action": "updated",
            "classification": "live-safe",
            "detail": "30 -> 45",
        }
    ],
    "rejected": [],
    "diagnostics": [],
}

REJECTED_RESULT = {
    "generation": 7,
    "outcome": "rejected",
    "applied": [],
    "rejected": [
        {
            "path": "application.name",
            "action": "updated",
            "classification": "restart-required",
            "detail": "Renamed App -> Other App",
        }
    ],
    "diagnostics": [],
}


class FakeEndpointTransport:
    """Scripted endpoint transport with observable call evidence."""

    def __init__(
        self,
        respond: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
        *,
        error: Exception | None = None,
        raw_response: bytes | None = None,
    ) -> None:
        self.respond = respond
        self.error = error
        self.raw_response = raw_response
        self.calls: list[dict[str, object]] = []

    def request(
        self, endpoint: str, payload: bytes, *, timeout_ms: int
    ) -> bytes:
        self.calls.append(
            {
                "endpoint": endpoint,
                "payload": dict(json.loads(payload.decode("utf-8"))),
                "timeout_ms": timeout_ms,
            }
        )
        if self.error is not None:
            raise self.error
        if self.raw_response is not None:
            return self.raw_response
        assert self.respond is not None
        request_envelope = self.calls[-1]["payload"]
        assert isinstance(request_envelope, dict)
        response = self.respond(request_envelope)
        return json.dumps(
            response, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")


def _ok_response(request_envelope: Mapping[str, Any]) -> dict[str, object]:
    return {
        "envelope": "avui.control/v1",
        "id": request_envelope["id"],
        "traceId": request_envelope["traceId"],
        "result": APPLIED_RESULT,
    }


def _error_response(
    code: str,
    message: str,
    context: Mapping[str, object] | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, object]]:
    def respond(request_envelope: Mapping[str, Any]) -> dict[str, object]:
        error: dict[str, object] = {
            "code": code,
            "category": "capability" if code.startswith("consent") else "protocol",
            "retryable": False,
            "message": message,
        }
        if context is not None:
            error["context"] = dict(context)
        return {
            "envelope": "avui.control/v1",
            "id": request_envelope["id"],
            "traceId": request_envelope["traceId"],
            "error": error,
        }

    return respond


def _send(
    transport: FakeEndpointTransport,
    endpoint: str = "/state/avui/demo/demo.control.sock",
    **kwargs: Any,
) -> ReloadClientResult:
    return send_reload_request(
        transport,
        endpoint,
        _mutated(_canonical(), "settings.target_fps", 45),
        target=TARGET,
        id="op-9",
        trace_id="tr-9",
        **kwargs,
    )


# ----------------------------------------------------------------------
# Request preparation (client-side validation before transmission)


def test_invalid_document_fails_locally_and_nothing_is_sent() -> None:
    transport = FakeEndpointTransport(_ok_response)
    broken = _mutated(_canonical(), "settings.target_fps", "not-a-number")
    with pytest.raises(ReloadValidationError):
        prepare_reload_document(broken)
    result = send_reload_request(
        transport,
        "/state/avui/demo/demo.control.sock",
        broken,
        target=TARGET,
        id="op-1",
        trace_id="tr-1",
    )
    # A document that fails local validation is a content failure and
    # nothing is ever sent (ADR-0002 D3, AVUI-CLI-002).
    assert result.exit_code == ReloadExitCode.CONTENT
    assert result.result is None
    assert result.failure is not None
    assert result.failure.step == "resolve"
    assert transport.calls == []


def test_build_request_binds_canonical_document_and_digest() -> None:
    document = _mutated(_canonical(), "settings.target_fps", 45)
    payload = build_reload_request(
        document,
        target=TARGET,
        id="op-1",
        trace_id="tr-1",
        allow_provider_restart=True,
    )
    envelope = json.loads(payload.decode("utf-8"))
    assert envelope["envelope"] == "avui.control/v1"
    assert envelope["method"] == "config.reload"
    assert envelope["target"] == TARGET
    arguments = envelope["arguments"]
    assert arguments["documentDigest"] == document_digest(arguments["document"])
    assert arguments["allow"] == {"providerRestart": True, "viewRebuild": False}
    assert envelope["timeoutMs"] == 60_000


def test_build_request_rejects_non_app_target_and_bad_envelopes() -> None:
    document = _canonical()
    with pytest.raises(Exception, match="does not admit target class"):
        build_reload_request(
            document,
            target="avui://app/com.example.reload-demo/view/main",
            id="op-1",
            trace_id="tr-1",
        )
    with pytest.raises(Exception, match="not a valid avui address"):
        build_reload_request(document, target="junk", id="op-1", trace_id="tr-1")
    with pytest.raises(Exception, match="exceeds ceiling"):
        build_reload_request(
            document,
            target=TARGET,
            id="op-1",
            trace_id="tr-1",
            max_bytes=1024,
        )
    with pytest.raises(Exception, match="traceId"):
        build_reload_request(
            document, target=TARGET, id="op-1", trace_id="x" * 300
        )


# ----------------------------------------------------------------------
# End-to-end transmission and exit-code mapping


def test_applied_result_maps_to_exit_zero() -> None:
    transport = FakeEndpointTransport(_ok_response)
    result = _send(transport)
    assert result.exit_code == ReloadExitCode.APPLIED
    assert result.exit_code == 0
    assert result.result is not None
    assert result.result["outcome"] == "applied"
    assert result.failure is None
    call = transport.calls[0]
    assert call["endpoint"] == "/state/avui/demo/demo.control.sock"
    assert call["timeout_ms"] == 60_000
    payload_envelope = call["payload"]
    assert isinstance(payload_envelope, dict)
    assert payload_envelope["method"] == "config.reload"


def test_rejected_result_maps_to_exit_one_and_reports_changes() -> None:
    transport = FakeEndpointTransport(
        lambda request: {
            "envelope": "avui.control/v1",
            "id": request["id"],
            "traceId": request["traceId"],
            "result": REJECTED_RESULT,
        }
    )
    result = _send(transport)
    assert result.exit_code == ReloadExitCode.CONTENT
    assert result.exit_code == 1
    assert result.result is not None
    assert result.result["outcome"] == "rejected"
    assert result.result["rejected"][0]["classification"] == "restart-required"


def test_timeout_budget_is_clamped_and_forwarded() -> None:
    transport = FakeEndpointTransport(_ok_response)
    _send(transport, timeout_ms=400_000)
    assert transport.calls[0]["timeout_ms"] == 300_000
    transport = FakeEndpointTransport(_ok_response)
    _send(transport, timeout_ms=90_000)
    assert transport.calls[0]["timeout_ms"] == 90_000


@pytest.mark.parametrize(
    ("code", "context", "expected_exit"),
    [
        ("validation.failed", None, ReloadExitCode.CONTENT),
        (
            "validation.failed",
            {"reason": "unknown-operation"},
            ReloadExitCode.ENVIRONMENT,
        ),
        ("capability.denied", None, ReloadExitCode.ENVIRONMENT),
        ("consent.required", None, ReloadExitCode.ENVIRONMENT),
        ("consent.denied", None, ReloadExitCode.ENVIRONMENT),
        ("operation.timeout", None, ReloadExitCode.ENVIRONMENT),
        ("operation.cancelled", None, ReloadExitCode.ENVIRONMENT),
        ("config.reload.failed", None, ReloadExitCode.ENVIRONMENT),
        ("envelope.unsupported-version", None, ReloadExitCode.ENVIRONMENT),
    ],
)
def test_error_records_map_onto_stable_exits(
    code: str,
    context: Mapping[str, object] | None,
    expected_exit: ReloadExitCode,
) -> None:
    transport = FakeEndpointTransport(_error_response(code, "recorded message", context))
    result = _send(transport)
    assert result.exit_code == expected_exit
    assert result.result is None
    assert result.failure is not None
    assert result.failure.code == code
    assert result.failure.step == "decode"
    assert result.failure.exit_code == expected_exit


# ----------------------------------------------------------------------
# Environment faults name their failing step (ADR-0002 D10)


def test_transport_refusal_reports_connect_step() -> None:
    transport = FakeEndpointTransport(_ok_response, error=ConnectionRefusedError())
    result = _send(transport)
    assert result.exit_code == ReloadExitCode.ENVIRONMENT
    assert result.failure is not None
    assert result.failure.step == "connect"
    assert result.result is None


def test_transport_timeout_reports_transmit_step() -> None:
    transport = FakeEndpointTransport(_ok_response, error=TimeoutError())
    result = _send(transport)
    assert result.exit_code == ReloadExitCode.ENVIRONMENT
    assert result.failure is not None
    assert result.failure.step == "transmit"
    assert result.failure.code == "operation.timeout"


@pytest.mark.parametrize(
    "raw",
    [
        b"not json at all",
        b'{"envelope": "avui.control/v2", "id": "op-9"}',
        b'{"envelope": "avui.control/v1", "id": "other", "traceId": "tr-9", "result": {}}',
        b'{"envelope": "avui.control/v1", "id": "op-9", "traceId": "tr-9"}',
        b'{"envelope": "avui.control/v1", "id": "op-9", "traceId": "tr-9", '
        b'"result": {}, "error": {}}',
        b'{"envelope": "avui.control/v1", "id": "op-9", "traceId": "tr-9", '
        b'"result": {"generation": 12, "outcome": "applied"}}',
        b'{"envelope": "avui.control/v1", "id": "op-9", "traceId": "tr-9", '
        b'"error": {"code": "made.up.code", "message": "x"}}',
    ],
)
def test_malformed_responses_exit_two_at_the_decode_step(raw: bytes) -> None:
    transport = FakeEndpointTransport(raw_response=raw)
    result = _send(transport)
    assert result.exit_code == ReloadExitCode.ENVIRONMENT
    assert result.failure is not None
    assert result.failure.step == "decode"
    assert result.result is None


# ----------------------------------------------------------------------
# Explicit endpoint only: no ambient discovery (AVUI-CLI-006)


@pytest.mark.parametrize("endpoint", ["", "   ", "\x00sock"])
def test_missing_endpoint_fails_at_resolve_without_transmission(endpoint: str) -> None:
    transport = FakeEndpointTransport(_ok_response)
    result = send_reload_request(
        transport,
        endpoint,
        _canonical(),
        target=TARGET,
        id="op-1",
        trace_id="tr-1",
    )
    assert result.exit_code == ReloadExitCode.ENVIRONMENT
    assert result.failure is not None
    assert result.failure.step == "resolve"
    assert transport.calls == []


def test_transport_receives_exactly_the_configured_endpoint() -> None:
    endpoint = "/state/avui/demo/demo.control.sock"
    seen: list[str] = []

    class AssertingTransport(FakeEndpointTransport):
        def request(self, endpoint: str, payload: bytes, *, timeout_ms: int) -> bytes:
            seen.append(endpoint)
            return super().request(endpoint, payload, timeout_ms=timeout_ms)

    transport = AssertingTransport(_ok_response)
    _send(transport, endpoint=endpoint)
    assert seen == [endpoint]


def test_client_failure_records_are_closed_and_bounded() -> None:
    failure = ReloadClientFailure(
        "operation.timeout", "transmit", ReloadExitCode.ENVIRONMENT, "late"
    )
    assert failure.to_json() == {
        "code": "operation.timeout",
        "step": "transmit",
        "exitCode": 2,
        "message": "late",
    }
    with pytest.raises(ValueError):
        ReloadClientFailure("not.a.code", "decode", ReloadExitCode.ENVIRONMENT, "x")
    with pytest.raises(ValueError):
        ReloadClientFailure("operation.timeout", "teleport", ReloadExitCode.ENVIRONMENT, "x")
    with pytest.raises(ValueError):
        ReloadClientFailure("operation.timeout", "decode", ReloadExitCode.ENVIRONMENT, "bad\nline")


def test_exit_code_vocabulary_is_stable() -> None:
    assert [int(code) for code in ReloadExitCode] == [0, 1, 2]
    assert set(RELOAD_CLIENT_STEPS) == {
        "resolve",
        "connect",
        "handshake",
        "transmit",
        "decode",
    }


def test_send_reload_decodes_a_preencoded_payload() -> None:
    transport = FakeEndpointTransport(_ok_response)
    payload = build_reload_request(
        _canonical(),
        target=TARGET,
        id="op-2",
        trace_id="tr-2",
    )
    result = send_reload(
        transport,
        "/state/avui/demo/demo.control.sock",
        payload,
        request_id="op-2",
        trace_id="tr-2",
    )
    assert result.exit_code == ReloadExitCode.APPLIED
    assert transport.calls[0]["payload"]["id"] == "op-2"

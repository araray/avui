"""MCP protocol contract tests: versions, messages, error mapping."""

from __future__ import annotations

from pathlib import Path
import json

import pytest

from avui.mcp.protocol import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_PARSE_ERROR,
    JSONRPC_REQUEST_CANCELLED,
    JSONRPC_SERVER_ERROR,
    MCP_BASELINE,
    MCP_COMPAT_CATALOG,
    McpLimits,
    McpProtocolError,
    control_error_data,
    decode_message,
    error_from_control,
    error_from_protocol_failure,
    error_response,
    negotiate_version,
    request_protocol_version,
    result_response,
    session_metadata,
)

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads(
    (ROOT / "tests/mcp/fixtures/mcp_contract_corpus.json").read_text(encoding="utf-8")
)


def test_corpus_matches_protocol_module_catalogs() -> None:
    versions = CORPUS["versionCatalog"]
    assert versions["baseline"] == MCP_BASELINE
    assert tuple(versions["compat"]) == MCP_COMPAT_CATALOG
    assert set(CORPUS["jsonrpcErrorCodes"].values()) == {
        JSONRPC_PARSE_ERROR,
        JSONRPC_INVALID_REQUEST,
        -32601,
        JSONRPC_INVALID_PARAMS,
        -32603,
        JSONRPC_SERVER_ERROR,
        JSONRPC_REQUEST_CANCELLED,
    }


def test_baseline_version_negotiates_statelessly() -> None:
    assert negotiate_version("2026-07-28") == "2026-07-28"
    assert negotiate_version("2026-07-28", allow_compat=True) == "2026-07-28"


def test_compat_version_requires_declaration() -> None:
    with pytest.raises(McpProtocolError) as denied:
        negotiate_version("2025-11-25")
    assert denied.value.code == JSONRPC_INVALID_PARAMS
    assert denied.value.data == {
        "supported": ["2026-07-28"],
        "requested": "2025-11-25",
    }
    assert negotiate_version("2025-11-25", allow_compat=True) == "2025-11-25"


@pytest.mark.parametrize("value", [None, 42, "", "2025-06-18", "2030-01-01"])
def test_unknown_and_malformed_versions_fail_closed(value: object) -> None:
    with pytest.raises(McpProtocolError):
        negotiate_version(value)
    with pytest.raises(McpProtocolError):
        negotiate_version(value, allow_compat=True)


def test_decode_message_bounds_size_and_structure() -> None:
    document = decode_message(b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}')
    assert document["method"] == "ping"
    with pytest.raises(McpProtocolError) as oversize:
        decode_message(
            b'{"jsonrpc":"2.0","id":1,"method":"ping","pad":"' + b"x" * 300_000 + b'"}'
        )
    assert oversize.value.code == JSONRPC_PARSE_ERROR
    deep = (
        '{"jsonrpc":"2.0","id":1,"method":"ping","params":{"payload":'
        + "[" * 60
        + "]" * 60
        + "}}"
    )
    with pytest.raises(McpProtocolError) as depth:
        decode_message(deep, McpLimits(max_structure_depth=48))
    assert depth.value.code == JSONRPC_PARSE_ERROR


def test_batch_arrays_and_bad_envelopes_rejected() -> None:
    with pytest.raises(McpProtocolError) as batch:
        decode_message('[{"jsonrpc":"2.0","id":1,"method":"ping"}]')
    assert batch.value.code == JSONRPC_INVALID_REQUEST
    for bad in (
        b"not json",
        b'{"jsonrpc":"1.0","id":1,"method":"ping"}',
        b'{"jsonrpc":"2.0","id":1,"method":3}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}',
        b'{"jsonrpc":"2.0","id":{"x":1},"method":"ping"}',
    ):
        with pytest.raises(McpProtocolError):
            decode_message(bad)


def test_stateless_requests_carry_per_request_versions() -> None:
    params = {"protocolVersion": "2026-07-28", "capabilities": {}}
    assert request_protocol_version(params) == "2026-07-28"
    meta_params = {"_meta": {"protocolVersion": "2025-11-25"}}
    assert request_protocol_version(meta_params) == "2025-11-25"
    assert request_protocol_version({}) is None


def test_session_metadata_is_ignored_not_honored() -> None:
    legacy = {"_meta": {"Mcp-Session-Id": "abc123"}}
    assert session_metadata(legacy) == "abc123"
    assert session_metadata({"sessionId": "abc123"}) == "abc123"
    assert session_metadata({}) is None


def test_control_error_mapping_preserves_code_and_retryable() -> None:
    for fixture in CORPUS["errorMapping"]:
        structured = {
            "code": fixture["controlCode"],
            "category": "capability",
            "retryable": fixture["retryable"],
            "message": "structured failure",
        }
        data = control_error_data(structured)
        assert data["code"] == fixture["controlCode"]
        assert data["retryable"] is fixture["retryable"]
        response = error_from_control(7, structured)
        assert response["error"]["code"] == fixture["jsonrpcCode"]
        assert response["error"]["data"]["code"] == fixture["controlCode"]
        assert response["error"]["data"]["retryable"] is fixture["retryable"]


def test_error_and_result_shells_match_jsonrpc() -> None:
    result = result_response(3, {"answer": 42})
    assert result == {"jsonrpc": "2.0", "id": 3, "result": {"answer": 42}}
    error = error_response("x", -32000, "boom", {"code": "capability.denied"})
    assert error["error"]["data"] == {"code": "capability.denied"}
    notification = result_response(None, {})
    assert "id" not in notification


def test_protocol_failure_carries_its_shell_code() -> None:
    failure = McpProtocolError(JSONRPC_PARSE_ERROR, "bad json")
    response = error_from_protocol_failure(5, failure)
    assert response == {
        "jsonrpc": "2.0",
        "id": 5,
        "error": {"code": JSONRPC_PARSE_ERROR, "message": "bad json"},
    }

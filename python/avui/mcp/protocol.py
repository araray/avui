"""Pinned MCP 2026-07-28 protocol contract for the AVUI projection core.

Freezes, for both runtimes (AVUI-MCP-015):

- the protocol-version catalog: baseline ``2026-07-28``, optional
  capability-declared compat ``2025-11-25`` negotiated per request onto the
  same stateless handling, never resurrecting the removed session handshake
  or ``Mcp-Session-Id`` behavior (AVUI-MCP-005, AVUI-MCP-009);
- the bounded JSON-RPC 2.0 message codec (stateless self-contained requests
  carrying per-request protocol-version metadata);
- the exact mapping of the §11.3.2 structured control-error taxonomy onto MCP
  errors without loss of ``code`` or ``retryable`` (AVUI-MCP-007).

The shared fixture corpus under ``tests/mcp/fixtures`` pins every wire shape
in this module; both runtests diff against it.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Final, Mapping

from avui.errors import ProtocolError

JSONRPC_VERSION: Final = "2.0"
MCP_BASELINE: Final = "2026-07-28"
MCP_COMPAT_CATALOG: Final = ("2025-11-25",)

# Pinned JSON-RPC error codes used by the mapping table below.
JSONRPC_PARSE_ERROR: Final = -32700
JSONRPC_INVALID_REQUEST: Final = -32600
JSONRPC_METHOD_NOT_FOUND: Final = -32601
JSONRPC_INVALID_PARAMS: Final = -32602
JSONRPC_INTERNAL_ERROR: Final = -32603
JSONRPC_SERVER_ERROR: Final = -32000
JSONRPC_REQUEST_CANCELLED: Final = -32800

_DEFAULT_MAX_MESSAGE_BYTES: Final = 256 * 1024
_DEFAULT_MAX_STRUCTURE_DEPTH: Final = 48


class McpProtocolError(ProtocolError):
    """An MCP message or protocol-version use is malformed or unsupported."""

    def __init__(self, code: int, message: str, data: object | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def to_json(self) -> dict[str, object]:
        error: dict[str, object] = {"code": self.code, "message": self.message}
        if self.data is not None:
            error["data"] = self.data
        return {"error": error}


@dataclass(frozen=True, slots=True)
class McpLimits:
    """Resource limits negotiated with harnesses instead of probed."""

    max_message_bytes: int = _DEFAULT_MAX_MESSAGE_BYTES
    max_structure_depth: int = _DEFAULT_MAX_STRUCTURE_DEPTH
    max_list_page_items: int = 1_000
    max_list_items: int = 10_000
    max_progress_events_per_call: int = 8
    max_content_text_characters: int = 8_192
    max_prompt_arguments: int = 32
    max_template_characters: int = 16_384
    max_subscriptions_per_peer: int = 64

    def __post_init__(self) -> None:
        limits = (
            ("max_message_bytes", 1_024, 16 * 1024 * 1024),
            ("max_structure_depth", 4, 512),
            ("max_list_page_items", 1, 10_000),
            ("max_list_items", 1, 100_000),
            ("max_progress_events_per_call", 1, 64),
            ("max_content_text_characters", 128, 1_048_576),
            ("max_prompt_arguments", 0, 256),
            ("max_template_characters", 64, 1_048_576),
            ("max_subscriptions_per_peer", 0, 4_096),
        )
        for field, minimum, maximum in limits:
            value = getattr(self, field)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"MCP limit {field} must be an integer in bounds")


def negotiate_version(
    requested: object,
    *,
    allow_compat: bool = False,
) -> str:
    """Negotiate one request's protocol version under the stateless rule.

    The baseline is always accepted. The compat version is accepted only when
    the capability profile declared it; it is handled by exactly the same
    stateless request path. Anything else — including unknown and malformed
    versions — is rejected with the supported set named in the error data.
    """

    catalog = (MCP_BASELINE,) + (MCP_COMPAT_CATALOG if allow_compat else ())
    if not isinstance(requested, str) or requested not in catalog:
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS,
            "unsupported MCP protocol version",
            {"supported": list(catalog), "requested": requested},
        )
    return requested


def _bounded_json_depth(value: object, depth: int, maximum: int) -> None:
    if depth > maximum:
        raise McpProtocolError(
            JSONRPC_PARSE_ERROR,
            "MCP message structure exceeds its depth bound",
        )
    if isinstance(value, dict):
        for item in value.values():
            _bounded_json_depth(item, depth + 1, maximum)
    elif isinstance(value, list):
        for item in value:
            _bounded_json_depth(item, depth + 1, maximum)


def decode_message(
    payload: bytes | str,
    limits: McpLimits | None = None,
) -> dict[str, object]:
    """Decode one bounded JSON-RPC 2.0 message object.

    Batch arrays are rejected: batching is not part of the stateless baseline
    and the compat profile must not resurrect removed behavior.
    """

    selected = limits if limits is not None else McpLimits()
    if isinstance(payload, str):
        try:
            encoded = payload.encode("utf-8", errors="strict")
        except UnicodeError as error:
            raise McpProtocolError(
                JSONRPC_PARSE_ERROR, "MCP message is not valid UTF-8"
            ) from error
    elif isinstance(payload, (bytes, bytearray)):
        encoded = bytes(payload)
    else:
        raise McpProtocolError(JSONRPC_PARSE_ERROR, "MCP message must be text")
    if len(encoded) > selected.max_message_bytes:
        raise McpProtocolError(
            JSONRPC_PARSE_ERROR,
            f"MCP message size {len(encoded)} exceeds ceiling "
            f"{selected.max_message_bytes}",
        )
    try:
        document = json.loads(encoded.decode("utf-8", errors="strict"))
    except (UnicodeError, ValueError) as error:
        raise McpProtocolError(
            JSONRPC_PARSE_ERROR, "MCP message is not valid JSON"
        ) from error
    if isinstance(document, list):
        raise McpProtocolError(
            JSONRPC_INVALID_REQUEST,
            "MCP batch requests are not supported by the stateless baseline",
        )
    if not isinstance(document, dict):
        raise McpProtocolError(JSONRPC_INVALID_REQUEST, "MCP message must be an object")
    if document.get("jsonrpc") != JSONRPC_VERSION:
        raise McpProtocolError(
            JSONRPC_INVALID_REQUEST, "MCP message must declare jsonrpc 2.0"
        )
    method = document.get("method")
    if not isinstance(method, str) or not method:
        raise McpProtocolError(
            JSONRPC_INVALID_REQUEST, "MCP message must carry a method"
        )
    params = document.get("params", {})
    if not isinstance(params, dict):
        raise McpProtocolError(
            JSONRPC_INVALID_REQUEST, "MCP message params must be an object"
        )
    _bounded_json_depth(params, 0, selected.max_structure_depth)
    identifier = document.get("id")
    if identifier is not None and not isinstance(identifier, (str, int)):
        raise McpProtocolError(
            JSONRPC_INVALID_REQUEST, "MCP request id must be a string or integer"
        )
    return document


def request_id(document: Mapping[str, object]) -> str | int | None:
    """Return the message id; ``None`` means the message is a notification."""

    return document.get("id")  # type: ignore[return-value]


def is_notification(document: Mapping[str, object]) -> bool:
    return "id" not in document


def result_response(
    identifier: str | int | None, result: Mapping[str, object]
) -> dict[str, object]:
    response: dict[str, object] = {
        "jsonrpc": JSONRPC_VERSION,
        "id": identifier,
        "result": dict(result),
    }
    if identifier is None:
        response.pop("id")
    return response


def error_response(
    identifier: str | int | None,
    code: int,
    message: str,
    data: object | None = None,
) -> dict[str, object]:
    error: dict[str, object] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    response: dict[str, object] = {
        "jsonrpc": JSONRPC_VERSION,
        "id": identifier,
        "error": error,
    }
    if identifier is None:
        response.pop("id")
    return response


def error_from_protocol_failure(
    identifier: str | int | None,
    failure: McpProtocolError,
) -> dict[str, object]:
    return error_response(identifier, failure.code, failure.message, failure.data)


# The pinned control-taxonomy → JSON-RPC mapping (AVUI-MCP-007). The control
# ``code`` and ``retryable`` always survive inside ``data``; only the JSON-RPC
# shell code varies. ``tests/mcp/fixtures`` freezes this table.
_CONTROL_JSONRPC_CODES: Final[dict[str, int]] = {
    "validation.failed": JSONRPC_INVALID_PARAMS,
    "envelope.unsupported-version": JSONRPC_INVALID_REQUEST,
    "operation.cancelled": JSONRPC_REQUEST_CANCELLED,
}


def control_error_data(error: Mapping[str, object]) -> dict[str, object]:
    """Project one §11.3.2 structured error onto MCP error data, loss-free."""

    data: dict[str, object] = {
        "code": error.get("code"),
        "category": error.get("category"),
        "retryable": error.get("retryable"),
    }
    context = error.get("context")
    if isinstance(context, Mapping):
        data["context"] = dict(context)
    return data


def error_from_control(
    identifier: str | int | None,
    structured_error: Mapping[str, object],
) -> dict[str, object]:
    code = structured_error.get("code")
    shell = (
        _CONTROL_JSONRPC_CODES.get(code, JSONRPC_SERVER_ERROR)
        if isinstance(code, str)
        else JSONRPC_SERVER_ERROR
    )
    message = structured_error.get("message")
    return error_response(
        identifier,
        shell,
        message if isinstance(message, str) else "control operation failed",
        control_error_data(structured_error),
    )


def request_protocol_version(params: Mapping[str, object]) -> object:
    """Extract the per-request protocol-version metadata.

    Accepts ``params.protocolVersion`` and the ``params._meta.protocolVersion``
    spelling; unknown members are ignored (additive within the baseline).
    """

    version = params.get("protocolVersion")
    if version is None:
        meta = params.get("_meta")
        if isinstance(meta, Mapping):
            version = meta.get("protocolVersion")
    return version


def session_metadata(params: Mapping[str, object]) -> object:
    """Return client-supplied session metadata, which the core ignores.

    MCP 2025-11-25 clients may present ``Mcp-Session-Id``-style metadata. The
    AVUI adapter never honors it as baseline behavior: neutral session
    correlation is an adapter-internal concern keyed by client identity
    (AVUI-MCP-012). The value is surfaced only so hosts can audit it.
    """

    meta = params.get("_meta")
    if isinstance(meta, Mapping):
        for key in ("sessionId", "session-id", "mcpSessionId", "Mcp-Session-Id"):
            if key in meta:
                return meta[key]
    return params.get("sessionId")

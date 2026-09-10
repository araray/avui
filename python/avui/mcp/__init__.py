"""AVUI MCP projection core (server and client, no wire transports).

This package is the optional ``avui[mcp]`` adapter core. It is never imported
by the AVUI core package: a minimal core install contains and imports none of
it (file 10 §11.1.1 build gate). It only depends on the standard library, the
protocol-neutral ``avui.control`` plane, and the structured extra-gate plumbing
(``avui._extras``), so importing it is safe whenever ``avui`` itself is
installed, and the I04-declared extra only gates whether a host wires it up.
An export whose submodule cannot import is diagnosed as a structured
missing-extra ``CapabilityError`` (AVUI-PY-025), never a bare ``ImportError``.

Ownership: batch B04-MC/MP (adapter core); the wire transports (stdio,
Streamable HTTP, justified WebSocket) are batch B04-MT and live in the
``avui.mcp.transport`` submodule.
"""

from __future__ import annotations

from avui._extras import gated_import

_EXPORTS: dict[str, tuple[str, str]] = {
    "McpClientAdapter": ("adapter", "McpClientAdapter"),
    "McpServerAdapter": ("adapter", "McpServerAdapter"),
    "IMPORT_RISK_CATALOG": ("client", "IMPORT_RISK_CATALOG"),
    "ImportedPrompt": ("client", "ImportedPrompt"),
    "ImportedResource": ("client", "ImportedResource"),
    "ImportedTool": ("client", "ImportedTool"),
    "McpClientCore": ("client", "McpClientCore"),
    "McpClientError": ("client", "McpClientError"),
    "McpClientStatus": ("client", "McpClientStatus"),
    "McpImportPolicy": ("client", "McpImportPolicy"),
    "McpServerDescriptor": ("client", "McpServerDescriptor"),
    "JSONRPC_VERSION": ("protocol", "JSONRPC_VERSION"),
    "MCP_BASELINE": ("protocol", "MCP_BASELINE"),
    "MCP_COMPAT_CATALOG": ("protocol", "MCP_COMPAT_CATALOG"),
    "McpLimits": ("protocol", "McpLimits"),
    "McpProtocolError": ("protocol", "McpProtocolError"),
    "MCP_RESOURCE_CLASSES": ("projection", "MCP_RESOURCE_CLASSES"),
    "McpPromptArgument": ("projection", "McpPromptArgument"),
    "McpPromptTemplate": ("projection", "McpPromptTemplate"),
    "McpRegistryGeneration": ("projection", "McpRegistryGeneration"),
    "McpServerExposure": ("projection", "McpServerExposure"),
    "negotiate_version": ("protocol", "negotiate_version"),
    "encode_page_cursor": ("projection", "encode_page_cursor"),
    "decode_page_cursor": ("projection", "decode_page_cursor"),
    "page_slice": ("projection", "page_slice"),
    "McpServerError": ("server", "McpServerError"),
    "McpServerCore": ("server", "McpServerCore"),
    "CommandToolField": ("projection", "CommandToolField"),
    "CommandToolSource": ("projection", "CommandToolSource"),
    "ClientCredentialProvider": ("transport", "ClientCredentialProvider"),
    "HttpRequestHead": ("transport", "HttpRequestHead"),
    "McpConnectionView": ("transport", "McpConnectionView"),
    "McpHttpServerConfig": ("transport", "McpHttpServerConfig"),
    "McpStdioServerTransport": ("transport", "McpStdioServerTransport"),
    "McpStreamableHttpClientTransport": (
        "transport",
        "McpStreamableHttpClientTransport",
    ),
    "McpStreamableHttpServerTransport": (
        "transport",
        "McpStreamableHttpServerTransport",
    ),
    "McpTransportError": ("transport", "McpTransportError"),
    "McpTransportLimits": ("transport", "McpTransportLimits"),
    "PeerCredentialVerifier": ("transport", "PeerCredentialVerifier"),
    "TlsTerminator": ("transport", "TlsTerminator"),
    "TransportByteStream": ("transport", "TransportByteStream"),
    "TransportConnector": ("transport", "TransportConnector"),
    "TransportListener": ("transport", "TransportListener"),
    "WebSocketCodec": ("transport", "WebSocketCodec"),
    "WebSocketError": ("transport", "WebSocketError"),
    "WsInboundEvent": ("transport", "WsInboundEvent"),
    "encode_http_response": ("transport", "encode_http_response"),
    "http_content_length": ("transport", "http_content_length"),
    "parse_http_request_head": ("transport", "parse_http_request_head"),
    "verify_spawned_server_binary": ("transport", "verify_spawned_server_binary"),
    "websocket_accept_key": ("transport", "websocket_accept_key"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> object:
    """Lazily resolve exports so importing ``avui.mcp`` stays cheap."""
    # Guarded import: a missing submodule cannot break the package import,
    # and a genuine failure is diagnosed as a structured missing-extra
    # error (AVUI-PY-025), never a bare ImportError.
    try:
        target = _EXPORTS[name]
    except KeyError as error:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
        ) from error
    value = gated_import("mcp", f"{__name__}.{target[0]}")
    attr = getattr(value, target[1])
    globals()[name] = attr
    return attr


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))

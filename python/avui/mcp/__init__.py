"""AVUI MCP projection core (server and client, no wire transports).

This package is the optional ``avui[mcp]`` adapter core. It is never imported
by the AVUI core package: a minimal core install contains and imports none of
it (file 10 §11.1.1 build gate). It only depends on the standard library and
the protocol-neutral ``avui.control`` plane, so importing it is safe whenever
``avui`` itself is installed, and the I04-declared extra only gates whether a
host wires it up.

Ownership: batch B04-MC/MP. Wire transports (stdio, Streamable HTTP,
WebSocket) are batch B04-MT and live outside this package.
"""

from __future__ import annotations

from importlib import import_module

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
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> object:
    """Lazily resolve exports so importing ``avui.mcp`` stays cheap."""
    # Guarded import: a missing submodule cannot break the package import.
    try:
        target = _EXPORTS[name]
    except KeyError as error:
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
        ) from error
    module = import_module(f".{target[0]}", __name__)
    value = getattr(module, target[1])
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))

"""MCP surface projection: tools, resources, prompts, pagination.

The projection rules are the shared cross-runtime contract (AVUI-MCP-015):

- **Tools** are derived only from addressable control-plane objects: public
  commands the application author marked agent-exposable, and the closed
  family of catalog operations the author enabled. Every tool invocation
  translates to exactly one ``avui.control/v1`` envelope; no orphan tools
  (AVUI-MCP-002).
- **Resources** are read-only context produced by ``get``/``inspect``
  envelopes; subscription is a ``watch`` envelope. Resources can never mutate
  application state (AVUI-MCP-001).
- **Prompts** are content-only parameterized templates; expansion yields
  messages and never executes anything (AVUI-MCP-003).
- **Annotations** are presentation hints derived truthfully from the closed
  operation-catalog side-effect taxonomy. They never lower capability policy
  (AVUI-MCP-008).
- **Pagination** follows the MCP cursor model with deterministic pages for a
  fixed registry generation (AVUI-MCP-006).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, cast

from avui.control import (
    CapabilityMode,
    OperationDescriptor,
    SideEffectLevel,
    operation_catalog,
)

from .protocol import JSONRPC_INVALID_PARAMS, McpLimits, McpProtocolError

MCP_RESOURCE_CLASSES: Final = (
    "binding",
    "command",
    "diagnostic",
    "model",
    "provider",
    "selection",
    "semantree",
    "snapshot",
    "tag",
    "view",
    "widget",
)
# Classes whose live state may be projected as MCP resources. Approval and
# session records are deliberately excluded: their content is oversight, not
# read-only application context.

OPERATION_TOOL_PREFIX: Final = "avui:"
TOOL_ADDRESS_DESCRIPTION: Final = (
    "target avui:// address of the addressable control-plane object"
)
# Operations that are never projected as generic operation tools: command
# invocation is surfaced only through author-exposed command tools, watch is
# the resource-subscription surface, and inspect/list carry no capability
# surface at all (AVUI-MCP-002: no tool without an authorizable object).
NON_TOOL_OPERATIONS: Final = frozenset({"command.invoke", "watch", "inspect", "list"})

_TOOL_KIND_JSON: Final[dict[str, str]] = {
    "string": "string",
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "object": "object",
    "array": "array",
    "any": "object",
}


@dataclass(frozen=True, slots=True)
class CommandToolSource:
    """Runtime-neutral snapshot of one author-exposed public command.

    Hosts derive this from their command registry; the projection never
    reaches into runtime objects directly, so C++ and Python feed identical
    shapes and produce identical descriptors (AVUI-MCP-015).
    """

    identifier: str
    title: str
    description: str
    arg_schema: tuple[CommandToolField, ...]
    provider_id: str = ""

    def __post_init__(self) -> None:
        if (
            not self.identifier
            or "\x00" in self.identifier
            or len(self.identifier) > 128
        ):
            raise ValueError("command tool identifier must be bounded non-empty text")
        for value, maximum in (
            (self.title, 256),
            (self.description, 1_024),
            (self.provider_id, 128),
        ):
            if not isinstance(value, str) or "\x00" in value or len(value) > maximum:
                raise ValueError("command tool text fields must be bounded")
        if any(not isinstance(item, CommandToolField) for item in self.arg_schema):
            raise TypeError("command tool fields must be CommandToolField values")


@dataclass(frozen=True, slots=True)
class CommandToolField:
    """One typed command argument field (file 04 §5.6.7 declaration)."""

    name: str
    kind: str = "any"
    required: bool = False

    def __post_init__(self) -> None:
        if not self.name or "\x00" in self.name or len(self.name) > 256:
            raise ValueError("command argument field name must be bounded non-empty")
        if self.kind not in _TOOL_KIND_JSON:
            raise ValueError(f"command argument kind {self.kind!r} is unknown")
        if type(self.required) is not bool:
            raise TypeError("command argument required flag must be a boolean")


@dataclass(frozen=True, slots=True)
class McpPromptTemplate:
    """One author-declared reusable operator workflow (content, no authority)."""

    name: str
    description: str
    template: str
    arguments: tuple[McpPromptArgument, ...] = ()

    def __post_init__(self) -> None:
        if (
            not self.name
            or "\x00" in self.name
            or len(self.name) > 128
            or self.name.startswith(OPERATION_TOOL_PREFIX)
        ):
            raise ValueError("prompt name must be bounded text and not tool-reserved")
        for value, maximum in ((self.description, 1_024), (self.template, 16_384)):
            if not isinstance(value, str) or "\x00" in value or len(value) > maximum:
                raise ValueError("prompt text fields must be bounded")
        if len(self.arguments) > 32:
            raise ValueError("prompt declares too many arguments")
        if len({item.name for item in self.arguments}) != len(self.arguments):
            raise ValueError("prompt argument names must be unique")


@dataclass(frozen=True, slots=True)
class McpPromptArgument:
    name: str
    description: str = ""
    required: bool = False

    def __post_init__(self) -> None:
        if not self.name or "\x00" in self.name or len(self.name) > 128:
            raise ValueError("prompt argument name must be bounded non-empty")
        if not isinstance(self.description, str) or len(self.description) > 512:
            raise ValueError("prompt argument description must be bounded")
        if type(self.required) is not bool:
            raise TypeError("prompt argument required flag must be a boolean")


@dataclass(frozen=True, slots=True)
class McpServerExposure:
    """Author enablement declaration (declaration gate, file 07 §8.6.3).

    Discovery lists exactly this declaration, independent of any session's
    current grant set: what the server publishes is author-chosen metadata,
    while invocation and content access stay grant- and consent-checked
    (AVUI-MCP-006).
    """

    resource_classes: tuple[str, ...] = ()
    operation_tools: tuple[str, ...] = ()
    prompts: tuple[McpPromptTemplate, ...] = ()

    def __post_init__(self) -> None:
        for name, values, catalog in (
            ("resource_classes", self.resource_classes, MCP_RESOURCE_CLASSES),
            ("operation_tools", self.operation_tools, _operation_names()),
        ):
            if any(not isinstance(item, str) for item in values):
                raise TypeError(f"MCP exposure {name} must be text")
            if len(set(values)) != len(values):
                raise ValueError(f"MCP exposure {name} entries must be unique")
            unknown = [item for item in values if item not in catalog]
            if unknown:
                raise ValueError(
                    f"MCP exposure {name} contains unknown value {unknown[0]!r}"
                )
        if any(not isinstance(item, McpPromptTemplate) for item in self.prompts):
            raise TypeError("MCP exposure prompts must be McpPromptTemplate values")
        if len({item.name for item in self.prompts}) != len(self.prompts):
            raise ValueError("MCP exposure prompt names must be unique")
        reserved_hits = [
            item for item in self.operation_tools if item in NON_TOOL_OPERATIONS
        ]
        if reserved_hits:
            raise ValueError(
                f"operation {reserved_hits[0]!r} is never projected as a tool"
            )

    def admits_resource_class(self, object_class: str) -> bool:
        return object_class in self.resource_classes


def _operation_names() -> tuple[str, ...]:
    return tuple(descriptor.name for descriptor in operation_catalog().descriptors)


def annotations_for(descriptor: OperationDescriptor) -> dict[str, bool]:
    """Truthful MCP annotations derived from the closed catalog metadata.

    S0 reads are read-only; S2/S3 declare destructive; only S3 declares
    open-world interaction beyond the application; idempotence copies the
    catalog row. Descriptions never widen authority (AVUI-MCP-008).
    """

    read_only = descriptor.side_effect is SideEffectLevel.READ
    return {
        "readOnlyHint": read_only,
        "destructiveHint": descriptor.side_effect
        in {SideEffectLevel.MUTATING, SideEffectLevel.CRITICAL},
        "idempotentHint": descriptor.idempotent,
        "openWorldHint": descriptor.side_effect is SideEffectLevel.CRITICAL,
    }


def _input_schema_from_fields(
    fields: Sequence[CommandToolField], *, include_target: bool
) -> dict[str, object]:
    properties: dict[str, object] = {}
    required: list[str] = []
    if include_target:
        properties["target"] = {
            "type": "string",
            "description": TOOL_ADDRESS_DESCRIPTION,
        }
        required.append("target")
    for item in fields:
        properties[item.name] = {"type": _TOOL_KIND_JSON[item.kind]}
        if item.required:
            required.append(item.name)
    schema: dict[str, object] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = sorted(required)
    return schema


def command_tool_descriptor(
    source: CommandToolSource, limits: McpLimits | None = None
) -> dict[str, object]:
    """Project one author-exposed command onto an MCP tool descriptor."""

    selected = limits if limits is not None else McpLimits()
    identifier = source.identifier
    if len(identifier) > 128:
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS, "command tool identifier exceeds its bound"
        )
    descriptor = operation_catalog().descriptor("command.invoke")
    tool: dict[str, object] = {
        "name": identifier,
        "title": source.title or identifier,
        "description": source.description or source.title or identifier,
        "inputSchema": _input_schema_from_fields(
            source.arg_schema, include_target=False
        ),
        "annotations": annotations_for(descriptor),
    }
    del selected
    if source.provider_id:
        tool["avuiCapability"] = "provider.exec"
    else:
        tool["avuiCapability"] = "command.invoke"
    return tool


_OPERATION_ARGUMENT_SCHEMAS: Final[dict[str, dict[str, object]]] = {
    "inspect": {},
    "list": {
        "cursor": {"type": "string"},
        "pageSize": {"type": "integer"},
    },
    "get": {},
    "property.set": {
        "property": {"type": "string"},
        "value": {},
    },
    "focus.set": {},
    "selection.apply": {"ranges": {"type": "array"}},
    "scroll.to": {
        "offset": {"type": "object"},
        "anchor": {},
        "column": {"type": "integer"},
    },
    "input.inject": {"events": {"type": "array"}},
    "provider.refresh": {},
    "binding.update": {},
    "model.export": {
        "format": {"type": "string"},
        "destination": {"type": "string"},
        "scope": {"type": "string"},
        "force": {"type": "boolean"},
        "presentation": {"type": "string"},
    },
    "snapshot.capture": {},
    "snapshot.restore": {"snapshot": {"type": "string"}},
    "approval.decide": {
        "outcome": {"type": "string"},
        "scope": {"type": "string"},
    },
    "lifecycle.control": {
        "action": {"type": "string"},
        "reason": {"type": "string"},
    },
    "config.reload": {
        "document": {"type": "object"},
        "documentDigest": {"type": "string"},
        "allow": {"type": "object"},
    },
}

_OPERATION_REQUIRED_ARGUMENTS: Final[dict[str, tuple[str, ...]]] = {
    "list": (),
    "property.set": ("property", "value"),
    "selection.apply": ("ranges",),
    "scroll.to": (),
    "input.inject": ("events",),
    "model.export": ("format", "destination", "scope", "force"),
    "snapshot.restore": ("snapshot",),
    "approval.decide": ("outcome",),
    "lifecycle.control": ("action",),
    "config.reload": ("document", "documentDigest", "allow"),
}


def operation_tool_descriptor(
    operation: str, limits: McpLimits | None = None
) -> dict[str, object]:
    """Project one catalog operation onto an MCP tool descriptor.

    The operation tool's target is an explicit argument; the projection core
    validates it as an ``avui://`` address inside this application before any
    envelope is built. There is no operation without a catalog row, so no
    tool can be orphaned (AVUI-MCP-002).
    """

    descriptor = operation_catalog().descriptor(operation)
    if descriptor.capability_mode is CapabilityMode.NONE:
        raise ValueError(f"operation {operation!r} carries no capability surface")
    argument_schema = _OPERATION_ARGUMENT_SCHEMAS[operation]
    required = _OPERATION_REQUIRED_ARGUMENTS.get(operation, ())
    properties: dict[str, object] = {
        "target": {"type": "string", "description": TOOL_ADDRESS_DESCRIPTION}
    }
    properties.update(argument_schema)
    input_schema: dict[str, object] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        input_schema["required"] = sorted({"target", *required})
    timeout = descriptor.timeout
    tool: dict[str, object] = {
        "name": f"{OPERATION_TOOL_PREFIX}{operation}",
        "title": f"AVUI control operation {operation}",
        "description": (
            f"Invokes the AVUI control-plane operation {operation!r} "
            f"(side effect {descriptor.side_effect.value}, "
            f"default timeout {timeout.default_ms} ms, "
            f"cancellation {descriptor.cancellation.value}). "
            "Authorization derives from the neutral capability policy; "
            "these annotations are hints only."
        ),
        "inputSchema": input_schema,
        "annotations": annotations_for(descriptor),
        "avuiCapability": _capability_label(descriptor),
    }
    del limits
    return tool


def _capability_label(
    descriptor: OperationDescriptor,
) -> str | list[str]:
    """The one grant (or closed grant set) that authorizes this tool."""

    if len(descriptor.required_capabilities) == 1:
        return descriptor.required_capabilities[0]
    return list(descriptor.required_capabilities)


def resource_descriptor(
    address: str,
    object_class: str,
    summary: str,
    limits: McpLimits | None = None,
) -> dict[str, object]:
    """Project one addressable read object onto an MCP resource descriptor."""

    del limits
    if not address.startswith("avui://"):
        raise ValueError("resource uri must be an avui:// address")
    return {
        "uri": address,
        "name": address.rsplit("/", 1)[-1] or address,
        "title": f"AVUI {object_class} {address.rsplit('/', 1)[-1]}",
        "description": summary,
        "mimeType": "application/json",
        "avuiClass": object_class,
    }


def resource_read_operation(object_class: str) -> str:
    """The S0 catalog operation that produces one resource class's content.

    ``get`` serves live object state; classes ``get`` does not admit fall back
    to ``inspect``. Both are S0 reads, so the resource surface can never
    mutate application state (AVUI-MCP-001).
    """

    descriptor = operation_catalog().descriptor("get")
    if descriptor.admits_target(object_class):
        return "get"
    return "inspect"


def resource_watch_admitted(object_class: str) -> bool:
    return operation_catalog().descriptor("watch").admits_target(object_class)


def prompt_descriptor(template: McpPromptTemplate) -> dict[str, object]:
    return {
        "name": template.name,
        "description": template.description,
        "arguments": [
            {
                "name": argument.name,
                "description": argument.description,
                "required": argument.required,
            }
            for argument in template.arguments
        ],
    }


def expand_prompt(
    template: McpPromptTemplate,
    arguments: Mapping[str, object],
    limits: McpLimits | None = None,
) -> dict[str, object]:
    """Expand one prompt into content-only messages.

    Expansion substitutes bounded text placeholders and yields plain text
    messages. It can never execute: no tool calls, no resource links, and no
    content type other than text ever leaves this function (AVUI-MCP-003).
    """

    selected = limits if limits is not None else McpLimits()
    if not isinstance(arguments, Mapping):
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS, "prompt arguments must be an object"
        )
    declared = {argument.name: argument for argument in template.arguments}
    unknown = sorted(set(arguments) - set(declared))
    if unknown:
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS, f"unknown prompt argument {unknown[0]!r}"
        )
    missing = [
        argument.name
        for argument in template.arguments
        if argument.required and argument.name not in arguments
    ]
    if missing:
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS, f"required prompt argument {missing[0]!r} missing"
        )
    rendered = template.template
    for name in sorted(declared):
        placeholder = "{" + name + "}"
        if placeholder not in rendered:
            continue
        value = arguments.get(name)
        rendered = rendered.replace(placeholder, _prompt_text(value, selected))
    text = rendered[: selected.max_content_text_characters]
    return {
        "description": template.description,
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }


def _prompt_text(value: object, limits: McpLimits) -> str:
    if value is None or type(value) is bool or type(value) in {int, float, str}:
        rendered = "" if value is None else str(value)
    else:
        rendered = _json_text(value)
    rendered = rendered.replace("\x00", "")
    return rendered[: limits.max_content_text_characters]


def _json_text(value: object) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _thaw_json(value: object) -> object:
    """Convert frozen JSON (mappings/proxies/tuples) into plain JSON types."""

    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_json(item) for item in value]
    return value


def render_result_text(
    result: Mapping[str, object], limits: McpLimits | None = None
) -> str:
    """Deterministic bounded human-readable text fallback for tool results."""

    selected = limits if limits is not None else McpLimits()
    thawed = _thaw_json(dict(result))
    assert isinstance(thawed, dict)
    result = cast(Mapping[str, object], thawed)
    lines: list[str] = []
    status = result.get("status")
    if isinstance(status, str):
        lines.append(f"status: {status}")
        correlation = result.get("correlationId")
        if isinstance(correlation, str) and correlation:
            lines.append(f"correlationId: {correlation}")
        diagnostic = result.get("diagnostic")
        if isinstance(diagnostic, str) and diagnostic:
            lines.append(f"diagnostic: {diagnostic}")
        if "value" in result and result["value"] is not None:
            lines.append(f"value: {_json_text(result['value'])}")
    else:
        lines.append(_json_text(dict(result)))
    text = "\n".join(lines)[: selected.max_content_text_characters]
    if len(text) == selected.max_content_text_characters:
        text = text[: selected.max_content_text_characters - 3].rstrip() + "..."
    return text


def tool_result_payload(
    result: Mapping[str, object], limits: McpLimits | None = None
) -> dict[str, object]:
    """MCP structured content plus text fallback (AVUI-MCP-004)."""

    return {
        "content": [{"type": "text", "text": render_result_text(result, limits)}],
        "structuredContent": _thaw_json(dict(result)),
        "isError": False,
    }


def encode_page_cursor(generation: int, offset: int) -> str:
    if type(generation) is not int or generation < 0:
        raise ValueError("page cursor generation must be a non-negative integer")
    if type(offset) is not int or offset < 0:
        raise ValueError("page cursor offset must be a non-negative integer")
    return f"avui-mcp-1:{generation}:{offset}"


def decode_page_cursor(cursor: object) -> tuple[int, int]:
    if (
        not isinstance(cursor, str)
        or not cursor.startswith("avui-mcp-1:")
        or len(cursor) > 128
    ):
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, "MCP cursor is invalid")
    body = cursor[len("avui-mcp-1:") :]
    parts = body.split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, "MCP cursor is invalid")
    return int(parts[0]), int(parts[1])


def page_slice(
    items: Sequence[object],
    *,
    generation: int,
    page_size: int,
    offset: int,
    limits: McpLimits | None = None,
) -> tuple[list[object], str | None]:
    """One deterministic MCP page with its opaque next cursor."""

    selected = limits if limits is not None else McpLimits()
    if type(page_size) is not int or not 1 <= page_size <= selected.max_list_page_items:
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS,
            f"pageSize must be an integer in [1, {selected.max_list_page_items}]",
        )
    if type(offset) is not int or offset < 0:
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, "page offset must be bounded")
    if offset > len(items):
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS, "page offset is past the end of the registry"
        )
    page = list(items[offset : offset + page_size])
    next_offset = offset + page_size
    next_cursor = (
        encode_page_cursor(generation, next_offset)
        if next_offset < len(items)
        else None
    )
    return page, next_cursor


@dataclass(slots=True)
class McpRegistryGeneration:
    """Registry-generation tracker for deterministic discovery output.

    The catalog is the tuple of projected addresses in registry order; the
    generation advances exactly when the catalog changes, so a fixed registry
    generation always yields byte-identical list responses (AVUI-MCP-006).
    """

    generation: int = field(default=0, init=False)
    _fingerprint: tuple[object, ...] | None = field(default=None, init=False)

    def observe(self, catalog: Sequence[object]) -> int:
        fingerprint = tuple(catalog)
        if fingerprint != self._fingerprint:
            self.generation += 1
            self._fingerprint = fingerprint
        return self.generation

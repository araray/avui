"""MCP projection tests: tools, resources, prompts, pagination, hints.

Every projected tool names exactly one catalog capability — no MCP-side
operation, capability, or error code exists without a control-plane
counterpart (AVUI-MCP-014).
"""

from __future__ import annotations

from pathlib import Path
import json

import pytest

from avui.control import SideEffectLevel, operation_catalog
from avui.mcp.protocol import (
    McpLimits,
    McpProtocolError,
)
from avui.mcp.projection import (
    MCP_RESOURCE_CLASSES,
    OPERATION_TOOL_PREFIX,
    CommandToolField,
    CommandToolSource,
    McpPromptArgument,
    McpPromptTemplate,
    McpRegistryGeneration,
    McpServerExposure,
    annotations_for,
    command_tool_descriptor,
    decode_page_cursor,
    encode_page_cursor,
    expand_prompt,
    operation_tool_descriptor,
    page_slice,
    prompt_descriptor,
    render_result_text,
    resource_descriptor,
    resource_read_operation,
    resource_watch_admitted,
    tool_result_payload,
)

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads(
    (ROOT / "tests/mcp/fixtures/mcp_contract_corpus.json").read_text(encoding="utf-8")
)


def test_corpus_covers_the_full_closed_operation_catalog() -> None:
    names = {fixture["name"] for fixture in CORPUS["annotations"]}
    assert names == set(operation_catalog().names)


@pytest.mark.parametrize("fixture", CORPUS["annotations"])
def test_annotations_are_truthful_per_catalog_row(fixture: dict) -> None:
    descriptor = operation_catalog().descriptor(fixture["name"])
    assert descriptor.side_effect.value == fixture["sideEffect"]
    assert descriptor.idempotent is fixture["idempotent"]
    annotations = annotations_for(descriptor)
    assert annotations == {
        "readOnlyHint": fixture["readOnlyHint"],
        "destructiveHint": fixture["destructiveHint"],
        "idempotentHint": fixture["idempotentHint"],
        "openWorldHint": fixture["openWorldHint"],
    }


def test_read_operations_are_s0_only() -> None:
    for fixture in CORPUS["resourceReadOperations"]:
        operation = resource_read_operation(fixture["class"])
        descriptor = operation_catalog().descriptor(operation)
        assert descriptor.side_effect is SideEffectLevel.READ
        assert operation == fixture["readOperation"]
        assert resource_watch_admitted(fixture["class"]) is fixture["watchAdmitted"]


def test_resource_classes_match_corpus() -> None:
    assert MCP_RESOURCE_CLASSES == tuple(CORPUS["resourceClasses"])


def test_command_tool_schema_derives_from_typed_arguments() -> None:
    source = CommandToolSource(
        identifier="files.write",
        title="Write file",
        description="Writes a redacted file",
        arg_schema=(
            CommandToolField("path", "string", True),
            CommandToolField("content", "string", True),
            CommandToolField("append", "boolean", False),
        ),
    )
    descriptor = command_tool_descriptor(source)
    assert descriptor["name"] == "files.write"
    schema = descriptor["inputSchema"]
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == ["content", "path"]
    assert schema["properties"]["path"] == {"type": "string"}
    assert descriptor["annotations"]["readOnlyHint"] is False
    assert descriptor["annotations"]["destructiveHint"] is True
    assert descriptor["avuiCapability"] == "command.invoke"


def test_operation_tools_exist_only_for_catalog_rows() -> None:
    descriptor = operation_tool_descriptor("property.set")
    assert descriptor["name"] == f"{OPERATION_TOOL_PREFIX}property.set"
    schema = descriptor["inputSchema"]
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == ["property", "target", "value"]
    with pytest.raises(Exception):
        operation_catalog().descriptor("nonexistent")


def test_no_orphan_tools_without_catalog_capability() -> None:
    # The inspect/list pair carries no capability surface and is never
    # projected as a tool; every projected tool names exactly one grant.
    for name in ("inspect", "list"):
        with pytest.raises(Exception):
            operation_tool_descriptor(name)


def test_pagination_is_deterministic_and_generation_stable() -> None:
    items = list(range(2_500))
    generation = 7
    first, cursor = page_slice(items, generation=generation, page_size=1_000, offset=0)
    assert first == list(range(1_000))
    assert cursor == "avui-mcp-1:7:1000"
    cursor_generation, offset = decode_page_cursor(cursor)
    assert (cursor_generation, offset) == (generation, 1_000)
    second, cursor2 = page_slice(
        items, generation=generation, page_size=1_000, offset=offset
    )
    assert second == list(range(1_000, 2_000))
    third, done = page_slice(
        items, generation=generation, page_size=1_000, offset=2_000
    )
    assert third == list(range(2_000, 2_500))
    assert done is None
    for fixture in CORPUS["pagination"]["cursorExamples"]:
        cursor = encode_page_cursor(fixture["generation"], fixture["offset"])
        assert cursor == fixture["cursor"]
        assert decode_page_cursor(cursor) == (
            fixture["generation"],
            fixture["offset"],
        )


def test_pagination_rejects_out_of_bounds_and_bad_cursors() -> None:
    items = list(range(10))
    for options in (
        {"page_size": 0},
        {"page_size": 1_001},
        {"offset": -1},
        {"offset": 11},
    ):
        merged = {"page_size": 100, "offset": 0} | options
        with pytest.raises(McpProtocolError):
            page_slice(items, generation=1, **merged)
    for cursor in (
        "",
        "other:1:2",
        "avui-mcp-1:x:0",
        "avui-mcp-1:1",
        "avui-mcp-1:1:2:3",
    ):
        with pytest.raises(McpProtocolError):
            decode_page_cursor(cursor)


def test_registry_generation_advances_only_on_change() -> None:
    tracker = McpRegistryGeneration()
    assert tracker.observe(("a", "b")) == 1
    assert tracker.observe(("a", "b")) == 1
    assert tracker.observe(("a", "b", "c")) == 2
    assert tracker.observe(("a", "b", "c")) == 2


def test_prompt_expansion_is_content_only() -> None:
    fixture = CORPUS["promptExpansion"]
    template = McpPromptTemplate(
        fixture["template"]["name"],
        fixture["template"]["description"],
        fixture["template"]["template"],
        tuple(
            McpPromptArgument(
                argument["name"], argument["description"], argument["required"]
            )
            for argument in fixture["template"]["arguments"]
        ),
    )
    expanded = expand_prompt(template, {"provider": "ingest", "limit": 5})
    assert expanded["messages"] == CORPUS["promptExpansion"]["expandedMessages"]
    assert all(message["content"]["type"] == "text" for message in expanded["messages"])
    prompt_descriptor(template)


def test_prompt_expansion_rejects_unknown_and_missing_arguments() -> None:
    template = McpPromptTemplate(
        "triage", "d", "Do {thing}", (McpPromptArgument("thing", "", True),)
    )
    with pytest.raises(McpProtocolError):
        expand_prompt(template, {"bogus": 1})
    with pytest.raises(McpProtocolError):
        expand_prompt(template, {})


def test_prompt_names_cannot_shadow_operation_tools() -> None:
    with pytest.raises(ValueError):
        McpPromptTemplate(f"{OPERATION_TOOL_PREFIX}property.set", "d", "t")


def test_tool_results_carry_structured_content_and_text_fallback() -> None:
    fixture = CORPUS["toolResultFallback"]
    payload = tool_result_payload(fixture["structured"])
    assert payload["structuredContent"] == fixture["structured"]
    assert payload["content"] == [{"type": "text", "text": fixture["text"]}]
    assert payload["isError"] is False
    assert render_result_text(fixture["structured"]) == fixture["text"]


def test_resource_descriptors_are_address_scoped() -> None:
    descriptor = resource_descriptor(
        "avui://app/demo/view/main", "view", "application view main"
    )
    assert descriptor["uri"] == "avui://app/demo/view/main"
    assert descriptor["avuiClass"] == "view"
    assert descriptor["mimeType"] == "application/json"
    with pytest.raises(ValueError):
        resource_descriptor("http://elsewhere", "widget", "s")


def test_exposure_validates_its_vocabulary() -> None:
    exposure = McpServerExposure(
        resource_classes=("view", "widget"),
        operation_tools=("property.set", "focus.set"),
    )
    assert exposure.admits_resource_class("view")
    assert not exposure.admits_resource_class("approval")
    with pytest.raises(ValueError):
        McpServerExposure(resource_classes=("approval",))
    with pytest.raises(ValueError):
        McpServerExposure(operation_tools=("command.invoke",))
    with pytest.raises(ValueError):
        McpServerExposure(operation_tools=("not-an-operation",))


def test_bounded_text_fallback_truncates_deterministically() -> None:
    limits = McpLimits(max_content_text_characters=256)
    text = render_result_text({"blob": "x" * 500}, limits)
    assert len(text) == 256
    assert text.endswith("...")

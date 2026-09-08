// MCP projection core tests: annotations, resources, prompts, pagination —
// all pinned by the shared cross-runtime corpus (AVUI-MCP-015).
#include <gtest/gtest.h>

#include <fstream>
#include <string>

#include <avui/mcp/projection.hpp>

namespace avui::mcp::test {
namespace {

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

nlohmann::json corpus() {
  const std::string path = std::string(AVUI_SOURCE_DIR) +
                           "/tests/mcp/fixtures/mcp_contract_corpus.json";
  std::ifstream stream(path);
  EXPECT_TRUE(stream.good()) << path;
  return nlohmann::json::parse(stream);
}

TEST(McpProjection, AnnotationsMatchCorpus) {
  const nlohmann::json corpus_doc = corpus();
  for (const nlohmann::json &row : corpus_doc["annotations"]) {
    const control::OperationDescriptor &descriptor =
        control::operation_catalog().descriptor(row["name"].get<std::string>());
    const nlohmann::json annotations = annotations_for(descriptor);
    EXPECT_EQ(annotations["readOnlyHint"], row["readOnlyHint"]) << row["name"];
    EXPECT_EQ(annotations["destructiveHint"], row["destructiveHint"])
        << row["name"];
    EXPECT_EQ(annotations["idempotentHint"], row["idempotentHint"])
        << row["name"];
    EXPECT_EQ(annotations["openWorldHint"], row["openWorldHint"])
        << row["name"];
    EXPECT_EQ(control::to_string(descriptor.side_effect),
              row["sideEffect"].get<std::string>())
        << row["name"];
  }
}

TEST(McpProjection, ResourceClassesMatchCorpus) {
  EXPECT_EQ(nlohmann::json(kMcpResourceClasses), corpus()["resourceClasses"]);
}

TEST(McpProjection, ResourceReadOperationsMatchCorpus) {
  const nlohmann::json corpus_doc = corpus();
  for (const nlohmann::json &row : corpus_doc["resourceReadOperations"]) {
    const std::string object_class = row["class"].get<std::string>();
    EXPECT_EQ(resource_read_operation(object_class),
              row["readOperation"].get<std::string>())
        << object_class;
    EXPECT_EQ(resource_watch_admitted(object_class),
              row["watchAdmitted"].get<bool>())
        << object_class;
  }
}

TEST(McpProjection, PaginationCursorsMatchCorpus) {
  const nlohmann::json pagination = corpus()["pagination"];
  EXPECT_EQ(pagination["cursorPrefix"].get<std::string>(), "avui-mcp-1");
  EXPECT_EQ(pagination["defaultPageSize"].get<std::int64_t>(), 1000);
  EXPECT_EQ(pagination["maxPageSize"].get<std::int64_t>(), 1000);
  for (const nlohmann::json &example : pagination["cursorExamples"]) {
    const std::string cursor =
        encode_page_cursor(example["generation"].get<std::int64_t>(),
                           example["offset"].get<std::int64_t>());
    EXPECT_EQ(cursor, example["cursor"].get<std::string>());
    const auto [generation, offset] = decode_page_cursor(cursor);
    EXPECT_EQ(generation, example["generation"].get<std::int64_t>());
    EXPECT_EQ(offset, example["offset"].get<std::int64_t>());
  }
  const std::vector<nlohmann::json> bad_cursors = {
      "avui-mcp-1:3", "avui-mcp-1:3:x", "other:1:2", "avui-mcp-1::2", 7};
  for (const nlohmann::json &bad : bad_cursors) {
    EXPECT_THROW(decode_page_cursor(bad), McpProtocolError) << bad.dump();
  }
}

TEST(McpProjection, PageSliceIsDeterministicAndBounded) {
  std::vector<nlohmann::json> items;
  for (int index = 0; index < 5; ++index) {
    items.push_back({{"name", "item-" + std::to_string(index)}});
  }
  auto [first, cursor] = page_slice(items, 3, 2, 0, McpLimits{});
  ASSERT_EQ(first.size(), 2u);
  ASSERT_TRUE(cursor.has_value());
  EXPECT_EQ(*cursor, "avui-mcp-1:3:2");
  auto [second, next] = page_slice(items, 3, 2, 2, McpLimits{});
  EXPECT_EQ(second.size(), 2u);
  ASSERT_TRUE(next.has_value());
  auto [last, done] = page_slice(items, 3, 2, 4, McpLimits{});
  EXPECT_EQ(last.size(), 1u);
  EXPECT_FALSE(done.has_value());
  EXPECT_THROW(page_slice(items, 3, 0, 0, McpLimits{}), McpProtocolError);
  EXPECT_THROW(page_slice(items, 3, 1001, 0, McpLimits{}), McpProtocolError);
  EXPECT_THROW(page_slice(items, 3, 2, -1, McpLimits{}), McpProtocolError);
  EXPECT_THROW(page_slice(items, 3, 2, 6, McpLimits{}), McpProtocolError);
}

TEST(McpProjection, RegistryGenerationAdvancesOnlyOnChange) {
  McpRegistryGeneration tracker;
  EXPECT_EQ(tracker.observe({"a", "b"}), 1);
  EXPECT_EQ(tracker.observe({"a", "b"}), 1);
  EXPECT_EQ(tracker.observe({"a", "c"}), 2);
  EXPECT_EQ(tracker.observe({"a", "c"}), 2);
}

TEST(McpProjection, PromptExpansionMatchesCorpus) {
  const nlohmann::json fixture = corpus()["promptExpansion"];
  const nlohmann::json &declared = fixture["template"];
  std::vector<McpPromptArgument> arguments;
  for (const nlohmann::json &argument : declared["arguments"]) {
    arguments.push_back(McpPromptArgument{
        argument["name"].get<std::string>(),
        argument.value("description", ""),
        argument.value("required", false),
    });
  }
  const McpPromptTemplate prompt_template{
      declared["name"].get<std::string>(),
      declared["description"].get<std::string>(),
      declared["template"].get<std::string>(),
      arguments,
  };
  const nlohmann::json expansion = expand_prompt(
      prompt_template, {{"provider", "ingest"}, {"limit", 5}}, McpLimits{});
  EXPECT_EQ(expansion["messages"], fixture["expandedMessages"]);
  EXPECT_EQ(expansion["description"], declared["description"]);
  // Expansion is content-only: text messages, nothing executable.
  for (const nlohmann::json &message : expansion["messages"]) {
    EXPECT_EQ(message["content"]["type"], "text");
  }
  EXPECT_THROW(expand_prompt(prompt_template, {{"limit", 5}}, McpLimits{}),
               McpProtocolError)
      << "missing required argument must fail";
  EXPECT_THROW(expand_prompt(prompt_template,
                             {{"provider", "x"}, {"limit", 1}, {"unknown", 1}},
                             McpLimits{}),
               McpProtocolError)
      << "unknown argument must fail";
}

TEST(McpProjection, ToolResultFallbackMatchesCorpus) {
  const nlohmann::json fixture = corpus()["toolResultFallback"];
  EXPECT_EQ(render_result_text(fixture["structured"], McpLimits{}),
            fixture["text"].get<std::string>());
  const nlohmann::json payload =
      tool_result_payload(fixture["structured"], McpLimits{});
  EXPECT_EQ(payload["structuredContent"], fixture["structured"]);
  EXPECT_FALSE(payload["isError"].get<bool>());
  ASSERT_EQ(payload["content"].size(), 1u);
  EXPECT_EQ(payload["content"][0]["type"], "text");
  EXPECT_EQ(payload["content"][0]["text"], fixture["text"]);
}

TEST(McpProjection, NoOrphanToolAndExposureGate) {
  // inspect/list/watch/command.invoke carry no tool surface (AVUI-MCP-002).
  for (const std::string &operation : kNonToolOperations) {
    EXPECT_THROW(operation_tool_descriptor(operation), McpProjectionError)
        << operation;
  }
  McpServerExposure exposure;
  exposure.operation_tools = {"property.set"};
  EXPECT_THROW(
      {
        McpServerExposure invalid;
        invalid.operation_tools = {"watch"};
        invalid.validate();
      },
      McpProjectionError);
  EXPECT_THROW(
      {
        McpServerExposure invalid;
        invalid.operation_tools = {"not-an-operation"};
        invalid.validate();
      },
      McpProjectionError);
  EXPECT_THROW(
      {
        McpServerExposure invalid;
        invalid.resource_classes = {"approval"};
        invalid.validate();
      },
      McpProjectionError);
  exposure.resource_classes = {"view", "widget"};
  exposure.validate();
  EXPECT_TRUE(exposure.admits_resource_class("view"));
  EXPECT_FALSE(exposure.admits_resource_class("tag"));
}

TEST(McpProjection, OperationToolDescriptorShape) {
  const nlohmann::json tool = operation_tool_descriptor("property.set");
  EXPECT_EQ(tool["name"], "avui:property.set");
  EXPECT_EQ(tool["title"], "AVUI control operation property.set");
  EXPECT_EQ(tool["avuiCapability"], "property.write");
  EXPECT_EQ(tool["annotations"]["destructiveHint"], true);
  EXPECT_EQ(tool["annotations"]["openWorldHint"], false);
  const nlohmann::json &schema = tool["inputSchema"];
  EXPECT_EQ(schema["type"], "object");
  EXPECT_EQ(schema["additionalProperties"], false);
  EXPECT_TRUE(schema["properties"].contains("target"));
  EXPECT_TRUE(schema["properties"].contains("property"));
  EXPECT_TRUE(schema["properties"].contains("value"));
  EXPECT_EQ(schema["required"],
            nlohmann::json::array({"property", "target", "value"}));
  EXPECT_NE(tool["description"].get<std::string>().find("side effect S2"),
            std::string::npos);
}

TEST(McpProjection, CommandToolDescriptorShape) {
  const CommandToolSource source{
      "note.append",
      "Append a note",
      "Append one note",
      {CommandToolField{"text", "string", true}},
      "",
  };
  const nlohmann::json tool = command_tool_descriptor(source);
  EXPECT_EQ(tool["name"], "note.append");
  EXPECT_EQ(tool["avuiCapability"], "command.invoke");
  EXPECT_EQ(tool["inputSchema"]["required"], nlohmann::json::array({"text"}));
  EXPECT_EQ(tool["inputSchema"]["properties"]["text"]["type"], "string");
  EXPECT_EQ(tool["annotations"],
            annotations_for(
                control::operation_catalog().descriptor("command.invoke")));
  const CommandToolSource provider_source{
      "ingest.run", "Run", "", {}, "ingest"};
  EXPECT_EQ(command_tool_descriptor(provider_source)["avuiCapability"],
            "provider.exec");
}

TEST(McpProjection, ResourceDescriptorShape) {
  const nlohmann::json resource = resource_descriptor(
      "avui://app/demo/view/main/widget/status", "widget", "summary");
  EXPECT_EQ(resource["uri"], "avui://app/demo/view/main/widget/status");
  EXPECT_EQ(resource["name"], "status");
  EXPECT_EQ(resource["title"], "AVUI widget status");
  EXPECT_EQ(resource["mimeType"], "application/json");
  EXPECT_EQ(resource["avuiClass"], "widget");
  EXPECT_THROW(resource_descriptor("https://example.com/x", "widget", "s"),
               McpProjectionError);
}

TEST(McpProjection, ClientImportCatalogsMatchCorpus) {
  // The risk-label and provenance closed sets are pinned for both runtimes.
  EXPECT_EQ(corpus()["clientImportRiskLabels"],
            nlohmann::json::array({"low", "moderate", "high"}));
  EXPECT_EQ(corpus()["clientProvenanceFields"],
            nlohmann::json::array({"server", "serverVersion", "transport",
                                   "origin", "protocolVersion"}));
}

} // namespace
} // namespace avui::mcp::test

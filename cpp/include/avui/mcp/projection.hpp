// MCP surface projection: tools, resources, prompts, pagination.
//
// C++ mirror of python/avui/mcp/projection.py (AVUI-MCP-015). The projection
// rules are the shared cross-runtime contract:
//
// - Tools are derived only from addressable control-plane objects: public
//   commands the application author marked agent-exposable, and the closed
//   family of catalog operations the author enabled. Every tool invocation
//   translates to exactly one avui.control/v1 envelope; no orphan tools
//   (AVUI-MCP-002).
// - Resources are read-only context produced by get/inspect envelopes;
//   subscription is a watch envelope. Resources can never mutate application
//   state (AVUI-MCP-001).
// - Prompts are content-only parameterized templates; expansion yields
//   messages and never executes anything (AVUI-MCP-003).
// - Annotations are presentation hints derived truthfully from the closed
//   operation-catalog side-effect taxonomy. They never lower capability
//   policy (AVUI-MCP-008).
// - Pagination follows the MCP cursor model with deterministic pages for a
//   fixed registry generation (AVUI-MCP-006).
#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/operation_catalog.hpp>
#include <avui/core/error.hpp>
#include <avui/mcp/protocol.hpp>

namespace avui::mcp {

// Classes whose live state may be projected as MCP resources. Approval and
// session records are deliberately excluded: their content is oversight, not
// read-only application context.
extern const std::vector<std::string> kMcpResourceClasses;

inline constexpr std::string_view kOperationToolPrefix = "avui:";
inline constexpr std::string_view kToolAddressDescription =
    "target avui:// address of the addressable control-plane object";

// Operations that are never projected as generic operation tools: command
// invocation is surfaced only through author-exposed command tools, watch is
// the resource-subscription surface, and inspect/list carry no capability
// surface at all (AVUI-MCP-002: no tool without an authorizable object).
extern const std::vector<std::string> kNonToolOperations;

class McpProjectionError : public Error {
public:
  explicit McpProjectionError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

// One typed command argument field (file 04 §5.6.7 declaration).
struct CommandToolField {
  std::string name;
  std::string kind = "any";
  bool required = false;

  void validate() const;
};

// Runtime-neutral snapshot of one author-exposed public command.
//
// Hosts derive this from their command registry; the projection never
// reaches into runtime objects directly, so C++ and Python feed identical
// shapes and produce identical descriptors (AVUI-MCP-015).
struct CommandToolSource {
  std::string identifier;
  std::string title;
  std::string description;
  std::vector<CommandToolField> arg_schema;
  std::string provider_id;

  void validate() const;
};

struct McpPromptArgument {
  std::string name;
  std::string description;
  bool required = false;

  void validate() const;
};

// One author-declared reusable operator workflow (content, no authority).
struct McpPromptTemplate {
  std::string name;
  std::string description;
  std::string template_text;
  std::vector<McpPromptArgument> arguments;

  void validate() const;
};

// Author enablement declaration (declaration gate, file 07 §8.6.3).
//
// Discovery lists exactly this declaration, independent of any session's
// current grant set: what the server publishes is author-chosen metadata,
// while invocation and content access stay grant- and consent-checked
// (AVUI-MCP-006).
struct McpServerExposure {
  std::vector<std::string> resource_classes;
  std::vector<std::string> operation_tools;
  std::vector<McpPromptTemplate> prompts;

  void validate() const;
  bool admits_resource_class(std::string_view object_class) const;
};

// Truthful MCP annotations derived from the closed catalog metadata. S0
// reads are read-only; S2/S3 declare destructive; only S3 declares open-world
// interaction beyond the application; idempotence copies the catalog row.
// Descriptions never widen authority (AVUI-MCP-008).
nlohmann::json annotations_for(const control::OperationDescriptor &descriptor);

// Project one author-exposed command onto an MCP tool descriptor.
nlohmann::json command_tool_descriptor(const CommandToolSource &source);

// Project one catalog operation onto an MCP tool descriptor.
//
// The operation tool's target is an explicit argument; the projection core
// validates it as an avui:// address inside this application before any
// envelope is built. There is no operation without a catalog row, so no tool
// can be orphaned (AVUI-MCP-002).
nlohmann::json operation_tool_descriptor(std::string_view operation);

// Project one addressable read object onto an MCP resource descriptor.
nlohmann::json resource_descriptor(std::string_view address,
                                   std::string_view object_class,
                                   std::string_view summary);

// The S0 catalog operation that produces one resource class's content: get
// serves live object state; classes get does not admit fall back to inspect.
// Both are S0 reads, so the resource surface can never mutate application
// state (AVUI-MCP-001).
std::string resource_read_operation(std::string_view object_class);
bool resource_watch_admitted(std::string_view object_class);

nlohmann::json prompt_descriptor(const McpPromptTemplate &prompt_template);

// Expand one prompt into content-only messages. Expansion substitutes bounded
// text placeholders and yields plain text messages. It can never execute: no
// tool calls, no resource links, and no content type other than text ever
// leaves this function (AVUI-MCP-003).
nlohmann::json expand_prompt(const McpPromptTemplate &prompt_template,
                             const nlohmann::json &arguments,
                             const McpLimits &limits = {});

// Deterministic bounded human-readable text fallback for tool results.
std::string render_result_text(const nlohmann::json &result,
                               const McpLimits &limits = {});

// MCP structured content plus text fallback (AVUI-MCP-004).
nlohmann::json tool_result_payload(const nlohmann::json &result,
                                   const McpLimits &limits = {});

std::string encode_page_cursor(std::int64_t generation, std::int64_t offset);
std::pair<std::int64_t, std::int64_t>
decode_page_cursor(const nlohmann::json &cursor);

// One deterministic MCP page with its opaque next cursor.
using McpPageSlice =
    std::pair<std::vector<nlohmann::json>, std::optional<std::string>>;
McpPageSlice page_slice(const std::vector<nlohmann::json> &items,
                        std::int64_t generation, std::int64_t page_size,
                        std::int64_t offset, const McpLimits &limits = {});

// Registry-generation tracker for deterministic discovery output.
//
// The catalog is the vector of projected addresses in registry order; the
// generation advances exactly when the catalog changes, so a fixed registry
// generation always yields byte-identical list responses (AVUI-MCP-006).
class McpRegistryGeneration {
public:
  std::int64_t observe(const std::vector<std::string> &catalog);
  std::int64_t generation() const noexcept { return generation_; }

private:
  std::int64_t generation_ = 0;
  std::optional<std::vector<std::string>> fingerprint_;
};

} // namespace avui::mcp

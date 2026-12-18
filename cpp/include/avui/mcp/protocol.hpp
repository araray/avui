// Pinned MCP 2026-07-28 protocol contract for the AVUI projection core.
//
// C++ mirror of python/avui/mcp/protocol.py (AVUI-MCP-015): protocol-version
// catalog, bounded JSON-RPC 2.0 codec, and the loss-free mapping of the
// §11.3.2 structured control-error taxonomy onto MCP errors. Wire shapes are
// frozen by tests/mcp/fixtures/mcp_contract_corpus.json.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

namespace avui::mcp {

inline constexpr const char *kMcpJsonRpcVersion = "2.0";
inline constexpr const char *kMcpBaseline = "2026-07-28";
inline constexpr const char *kMcpCompat = "2025-11-25";

inline constexpr int kJsonRpcParseError = -32700;
inline constexpr int kJsonRpcInvalidRequest = -32600;
inline constexpr int kJsonRpcMethodNotFound = -32601;
inline constexpr int kJsonRpcInvalidParams = -32602;
inline constexpr int kJsonRpcInternalError = -32603;
inline constexpr int kJsonRpcServerError = -32000;
inline constexpr int kJsonRpcRequestCancelled = -32800;

class McpProtocolError : public Error {
public:
  McpProtocolError(int code, std::string message,
                   nlohmann::json data = nullptr);

  int code() const noexcept { return code_; }
  const nlohmann::json &data() const noexcept { return data_; }
  nlohmann::json to_error_json() const;

private:
  int code_;
  nlohmann::json data_;
};

struct McpLimits {
  std::size_t max_message_bytes = 256u * 1024u;
  std::size_t max_structure_depth = 48;
  std::size_t max_list_page_items = 1000;
  std::size_t max_list_items = 10'000;
  std::size_t max_progress_events_per_call = 8;
  std::size_t max_content_text_characters = 8'192;
  std::size_t max_prompt_arguments = 32;
  std::size_t max_template_characters = 16'384;
  std::size_t max_subscriptions_per_peer = 64;

  void validate() const;
};

// Highest mutually supported version for one request; the compat version is
// only accepted when the capability profile declared it, and it rides the
// same stateless request path (AVUI-MCP-005/009).
std::string negotiate_version(const nlohmann::json &requested,
                              bool allow_compat);

// Decode one bounded JSON-RPC 2.0 message object; batch arrays are rejected.
nlohmann::json decode_message(const nlohmann::json &document,
                              const McpLimits &limits);

// Byte-level entry point: the message-size ceiling and JSON/UTF-8 validity
// are enforced before the document checks above.
nlohmann::json decode_message_bytes(std::string_view payload,
                                    const McpLimits &limits);

bool is_notification(const nlohmann::json &message);
// String, signed integer, or null id; JSON-RPC ids are never float or bool.
nlohmann::json request_id(const nlohmann::json &message);

nlohmann::json result_response(const nlohmann::json &id, nlohmann::json result);
nlohmann::json error_response(const nlohmann::json &id, int code,
                              std::string message,
                              nlohmann::json data = nullptr);
nlohmann::json error_from_protocol_failure(const nlohmann::json &id,
                                           const McpProtocolError &failure);

nlohmann::json request_protocol_version(const nlohmann::json &params);
// Client-supplied session metadata is surfaced only for audit; the core
// never honors it as baseline behavior (AVUI-MCP-012).
nlohmann::json session_metadata(const nlohmann::json &params);

// Map one §11.3.2 structured error {code, category, retryable, message,
// context?} onto an MCP error without loss of code or retryable
// (AVUI-MCP-007).
nlohmann::json control_error_data(const nlohmann::json &structured_error);
nlohmann::json error_from_control(const nlohmann::json &id,
                                  const nlohmann::json &structured_error);

} // namespace avui::mcp

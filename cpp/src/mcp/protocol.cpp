#include <avui/mcp/protocol.hpp>

#include <string_view>
#include <utility>

namespace avui::mcp {
namespace {

bool text_ok(const nlohmann::json &value) noexcept {
  return value.is_string() && !value.get<std::string>().empty();
}

} // namespace

McpProtocolError::McpProtocolError(int code, std::string message,
                                   nlohmann::json data)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "protocol.error";
        options.category = ErrorCategory::Protocol;
        options.remediation = "Correct the protocol value or state before retrying.";
        return options;
    }()), code_(code),
      data_(std::move(data)) {}

nlohmann::json McpProtocolError::to_error_json() const {
  nlohmann::json error = {{"code", code_}, {"message", what()}};
  if (!data_.is_null()) {
    error["data"] = data_;
  }
  return error;
}

void McpLimits::validate() const {
  const auto check = [this](std::size_t value, std::size_t minimum,
                            std::size_t maximum, const char *field) {
    if (value < minimum || value > maximum) {
      throw McpProtocolError(kJsonRpcInternalError,
                             std::string("MCP limit ") + field +
                                 " is outside its bounds");
    }
  };
  check(max_message_bytes, 1024u, 16u * 1024u * 1024u, "max_message_bytes");
  check(max_structure_depth, 4u, 512u, "max_structure_depth");
  check(max_list_page_items, 1u, 10'000u, "max_list_page_items");
  check(max_list_items, 1u, 100'000u, "max_list_items");
  check(max_progress_events_per_call, 1u, 64u, "max_progress_events_per_call");
  check(max_content_text_characters, 128u, 1u << 20u,
        "max_content_text_characters");
  check(max_prompt_arguments, 0u, 256u, "max_prompt_arguments");
  check(max_template_characters, 64u, 1u << 20u, "max_template_characters");
  check(max_subscriptions_per_peer, 0u, 4'096u, "max_subscriptions_per_peer");
}

std::string negotiate_version(const nlohmann::json &requested,
                              bool allow_compat) {
  const bool baseline = requested.is_string() && requested == kMcpBaseline;
  const bool compat =
      allow_compat && requested.is_string() && requested == kMcpCompat;
  if (baseline || compat) {
    return requested.get<std::string>();
  }
  nlohmann::json supported = nlohmann::json::array({kMcpBaseline});
  if (allow_compat) {
    supported.push_back(kMcpCompat);
  }
  throw McpProtocolError(kJsonRpcInvalidParams,
                         "unsupported MCP protocol version",
                         {{"supported", supported}, {"requested", requested}});
}

namespace {

void check_depth(const nlohmann::json &value, std::size_t depth,
                 std::size_t maximum) {
  if (depth > maximum) {
    throw McpProtocolError(kJsonRpcParseError,
                           "MCP message structure exceeds its depth bound");
  }
  if (value.is_object()) {
    for (const auto &item : value.items()) {
      check_depth(item.value(), depth + 1, maximum);
    }
  } else if (value.is_array()) {
    for (const auto &item : value) {
      check_depth(item, depth + 1, maximum);
    }
  }
}

} // namespace

nlohmann::json decode_message(const nlohmann::json &document,
                              const McpLimits &limits) {
  if (!document.is_object()) {
    throw McpProtocolError(kJsonRpcInvalidRequest,
                           "MCP message must be an object");
  }
  const auto jsonrpc = document.find("jsonrpc");
  if (jsonrpc == document.end() || !jsonrpc->is_string() ||
      *jsonrpc != kMcpJsonRpcVersion) {
    throw McpProtocolError(kJsonRpcInvalidRequest,
                           "MCP message must declare jsonrpc 2.0");
  }
  const auto method = document.find("method");
  if (method == document.end() || !text_ok(*method)) {
    throw McpProtocolError(kJsonRpcInvalidRequest,
                           "MCP message must carry a method");
  }
  auto params = document.find("params");
  if (params == document.end()) {
    // params is optional in JSON-RPC; the projection treats it as {}.
  } else if (!params->is_object()) {
    throw McpProtocolError(kJsonRpcInvalidRequest,
                           "MCP message params must be an object");
  }
  check_depth(params == document.end() ? nlohmann::json::object() : *params, 0,
              limits.max_structure_depth);
  const auto id = document.find("id");
  if (id != document.end() && !id->is_null() && !id->is_string() &&
      !id->is_number_integer()) {
    throw McpProtocolError(kJsonRpcInvalidRequest,
                           "MCP request id must be a string or integer");
  }
  return document;
}

nlohmann::json decode_message_bytes(std::string_view payload,
                                    const McpLimits &limits) {
  if (payload.size() > limits.max_message_bytes) {
    throw McpProtocolError(kJsonRpcParseError,
                           "MCP message size exceeds its byte ceiling");
  }
  nlohmann::json document = nlohmann::json::parse(payload, nullptr, false);
  if (document.is_discarded()) {
    throw McpProtocolError(kJsonRpcParseError, "MCP message is not valid JSON");
  }
  if (document.is_array()) {
    throw McpProtocolError(
        kJsonRpcInvalidRequest,
        "MCP batch requests are not supported by the stateless baseline");
  }
  return decode_message(document, limits);
}

bool is_notification(const nlohmann::json &message) {
  return message.find("id") == message.end();
}

nlohmann::json request_id(const nlohmann::json &message) {
  const auto id = message.find("id");
  if (id == message.end() || id->is_null()) {
    return nullptr;
  }
  return *id;
}

nlohmann::json result_response(const nlohmann::json &id,
                               nlohmann::json result) {
  nlohmann::json response = {{"jsonrpc", kMcpJsonRpcVersion},
                             {"result", std::move(result)}};
  if (!id.is_null()) {
    response["id"] = id;
  }
  return response;
}

nlohmann::json error_response(const nlohmann::json &id, int code,
                              std::string message, nlohmann::json data) {
  nlohmann::json error = {{"code", code}, {"message", std::move(message)}};
  if (!data.is_null()) {
    error["data"] = std::move(data);
  }
  nlohmann::json response = {{"jsonrpc", kMcpJsonRpcVersion},
                             {"error", std::move(error)}};
  if (!id.is_null()) {
    response["id"] = id;
  }
  return response;
}

nlohmann::json error_from_protocol_failure(const nlohmann::json &id,
                                           const McpProtocolError &failure) {
  nlohmann::json response = {{"jsonrpc", kMcpJsonRpcVersion},
                             {"error", failure.to_error_json()}};
  if (!id.is_null()) {
    response["id"] = id;
  }
  return response;
}

nlohmann::json request_protocol_version(const nlohmann::json &params) {
  const auto direct = params.find("protocolVersion");
  if (direct != params.end()) {
    return *direct;
  }
  const auto meta = params.find("_meta");
  if (meta != params.end() && meta->is_object()) {
    const auto version = meta->find("protocolVersion");
    if (version != meta->end()) {
      return *version;
    }
  }
  return nullptr;
}

nlohmann::json session_metadata(const nlohmann::json &params) {
  const auto meta = params.find("_meta");
  if (meta != params.end() && meta->is_object()) {
    for (const char *key :
         {"sessionId", "session-id", "mcpSessionId", "Mcp-Session-Id"}) {
      const auto entry = meta->find(key);
      if (entry != meta->end()) {
        return *entry;
      }
    }
  }
  const auto direct = params.find("sessionId");
  if (direct != params.end()) {
    return *direct;
  }
  return nullptr;
}

nlohmann::json control_error_data(const nlohmann::json &structured_error) {
  nlohmann::json data = {
      {"code", structured_error.value("code", "")},
      {"category", structured_error.value("category", "")},
      {"retryable", structured_error.value("retryable", false)}};
  const auto context = structured_error.find("context");
  if (context != structured_error.end() && context->is_object()) {
    data["context"] = *context;
  }
  return data;
}

nlohmann::json error_from_control(const nlohmann::json &id,
                                  const nlohmann::json &structured_error) {
  const std::string code = structured_error.value("code", "");
  int shell = kJsonRpcServerError;
  if (code == "validation.failed") {
    shell = kJsonRpcInvalidParams;
  } else if (code == "envelope.unsupported-version") {
    shell = kJsonRpcInvalidRequest;
  } else if (code == "operation.cancelled") {
    shell = kJsonRpcRequestCancelled;
  }
  return error_response(
      id, shell, structured_error.value("message", "control operation failed"),
      control_error_data(structured_error));
}

} // namespace avui::mcp

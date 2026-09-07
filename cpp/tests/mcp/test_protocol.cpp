// MCP protocol core tests: the shared cross-runtime corpus pins every wire
// shape (tests/mcp/fixtures/mcp_contract_corpus.json, AVUI-MCP-015).
#include <gtest/gtest.h>

#include <fstream>
#include <sstream>
#include <string>

#include <avui/mcp/protocol.hpp>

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

std::string oversized_message(std::size_t pad) {
  return std::string("{\"jsonrpc\":\"2.0\",\"id\":9,\"method\":\"ping\","
                     "\"params\":{\"pad\":\"") +
         std::string(pad, 'x') + "\"}}";
}

TEST(McpProtocol, VersionCatalogMatchesCorpus) {
  const nlohmann::json catalog = corpus()["versionCatalog"];
  EXPECT_EQ(catalog["baseline"].get<std::string>(), kMcpBaseline);
  ASSERT_EQ(catalog["compat"].size(), 1u);
  EXPECT_EQ(catalog["compat"][0].get<std::string>(), kMcpCompat);
}

TEST(McpProtocol, JsonRpcErrorCodesMatchCorpus) {
  const nlohmann::json codes = corpus()["jsonrpcErrorCodes"];
  EXPECT_EQ(codes["parseError"].get<int>(), kJsonRpcParseError);
  EXPECT_EQ(codes["invalidRequest"].get<int>(), kJsonRpcInvalidRequest);
  EXPECT_EQ(codes["methodNotFound"].get<int>(), kJsonRpcMethodNotFound);
  EXPECT_EQ(codes["invalidParams"].get<int>(), kJsonRpcInvalidParams);
  EXPECT_EQ(codes["internalError"].get<int>(), kJsonRpcInternalError);
  EXPECT_EQ(codes["serverError"].get<int>(), kJsonRpcServerError);
  EXPECT_EQ(codes["requestCancelled"].get<int>(), kJsonRpcRequestCancelled);
}

TEST(McpProtocol, ControlErrorMappingMatchesCorpusLossFree) {
  const nlohmann::json corpus_doc = corpus();
  for (const nlohmann::json &row : corpus_doc["errorMapping"]) {
    const nlohmann::json structured = {
        {"code", row["controlCode"]},    {"category", "capability"},
        {"retryable", row["retryable"]}, {"message", "frozen row"},
        {"context", {{"probe", true}}},
    };
    const nlohmann::json response = error_from_control(7, structured);
    EXPECT_EQ(response["error"]["code"].get<int>(),
              row["jsonrpcCode"].get<int>())
        << row["controlCode"];
    const nlohmann::json &data = response["error"]["data"];
    EXPECT_EQ(data["code"], row["controlCode"]);
    EXPECT_EQ(data["retryable"], row["retryable"]);
    EXPECT_EQ(data["context"], nlohmann::json({{"probe", true}}));
    EXPECT_EQ(response["id"], 7);
  }
}

TEST(McpProtocol, NegotiationAcceptsBaselineAndDeclaredCompat) {
  EXPECT_EQ(negotiate_version(kMcpBaseline, false), kMcpBaseline);
  EXPECT_EQ(negotiate_version(kMcpBaseline, true), kMcpBaseline);
  EXPECT_EQ(negotiate_version(kMcpCompat, true), kMcpCompat);
}

TEST(McpProtocol, NegotiationRejectionsMatchCorpus) {
  const nlohmann::json corpus_doc = corpus();
  for (const nlohmann::json &row : corpus_doc["protocolRejections"]) {
    if (!row.contains("request")) {
      continue;
    }
    const nlohmann::json &request = row["request"];
    if (!request.is_object()) {
      continue;
    }
    try {
      negotiate_version(request_protocol_version(request["params"]), false);
      FAIL() << row["name"];
    } catch (const McpProtocolError &failure) {
      EXPECT_EQ(failure.code(), row["jsonrpcCode"].get<int>()) << row["name"];
      EXPECT_TRUE(failure.data()["supported"].is_array());
    }
  }
}

TEST(McpProtocol, CompatVersionRejectedUnlessDeclared) {
  try {
    negotiate_version(kMcpCompat, false);
    FAIL();
  } catch (const McpProtocolError &failure) {
    EXPECT_EQ(failure.code(), kJsonRpcInvalidParams);
    EXPECT_EQ(failure.data()["supported"],
              nlohmann::json::array({kMcpBaseline}));
  }
}

TEST(McpProtocol, BatchArrayRejected) {
  nlohmann::json row;
  const nlohmann::json corpus_doc = corpus();
  for (const nlohmann::json &entry : corpus_doc["protocolRejections"]) {
    if (entry.is_object() && entry.value("name", "") == "batch-array") {
      row = entry;
    }
  }
  ASSERT_TRUE(row.is_object());
  try {
    decode_message_bytes(row["request"].dump(), McpLimits{});
    FAIL();
  } catch (const McpProtocolError &failure) {
    EXPECT_EQ(failure.code(), row["jsonrpcCode"].get<int>());
  }
}

TEST(McpProtocol, OversizeMessageRejectedBeforeParsing) {
  std::size_t pad = 300'000;
  const nlohmann::json corpus_doc = corpus();
  for (const nlohmann::json &entry : corpus_doc["protocolRejections"]) {
    if (entry.value("name", "") == "oversize-message") {
      pad = entry["oversizePad"].get<std::size_t>();
    }
  }
  try {
    decode_message_bytes(oversized_message(pad), McpLimits{});
    FAIL();
  } catch (const McpProtocolError &failure) {
    EXPECT_EQ(failure.code(), kJsonRpcParseError);
  }
}

TEST(McpProtocol, MalformedMessagesFailClosed) {
  const McpLimits limits;
  EXPECT_THROW(decode_message_bytes("{not json", limits), McpProtocolError);
  try {
    decode_message_bytes("{\"jsonrpc\":\"1.0\",\"method\":\"ping\"}", limits);
    FAIL();
  } catch (const McpProtocolError &failure) {
    EXPECT_EQ(failure.code(), kJsonRpcInvalidRequest);
  }
  try {
    decode_message_bytes("{\"jsonrpc\":\"2.0\",\"id\":1.5,\"method\":\"ping\"}",
                         limits);
    FAIL();
  } catch (const McpProtocolError &failure) {
    EXPECT_EQ(failure.code(), kJsonRpcInvalidRequest);
  }
  // Depth bound.
  std::string deep = "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"ping\","
                     "\"params\":{\"a\":";
  for (std::size_t index = 0; index < limits.max_structure_depth + 4; ++index) {
    deep += "[";
  }
  try {
    decode_message_bytes(deep, limits);
    FAIL();
  } catch (const McpProtocolError &failure) {
    EXPECT_EQ(failure.code(), kJsonRpcParseError);
  }
}

TEST(McpProtocol, NotificationHasNoResponseId) {
  const nlohmann::json document = decode_message_bytes(
      "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}",
      McpLimits{});
  EXPECT_TRUE(is_notification(document));
  EXPECT_TRUE(request_id(document).is_null());
  const nlohmann::json result =
      result_response(nullptr, nlohmann::json::object());
  EXPECT_FALSE(result.contains("id"));
  const nlohmann::json error =
      error_response(nullptr, kJsonRpcMethodNotFound, "nope");
  EXPECT_FALSE(error.contains("id"));
}

TEST(McpProtocol, LimitsValidationBounds) {
  EXPECT_NO_THROW(McpLimits{}.validate());
  McpLimits broken;
  broken.max_structure_depth = 1;
  EXPECT_THROW(broken.validate(), McpProtocolError);
}

TEST(McpProtocol, SessionMetadataIsAuditOnly) {
  const nlohmann::json params = {
      {"_meta", {{"Mcp-Session-Id", "abc"}, {"protocolVersion", kMcpBaseline}}},
  };
  EXPECT_EQ(session_metadata(params), "abc");
  EXPECT_EQ(request_protocol_version(params), kMcpBaseline);
  EXPECT_TRUE(session_metadata(nlohmann::json::object()).is_null());
  EXPECT_TRUE(request_protocol_version(nlohmann::json::object()).is_null());
}

} // namespace
} // namespace avui::mcp::test

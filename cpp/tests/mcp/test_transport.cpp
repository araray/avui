// MCP transport matrix tests (AVUI-MCP-013, AVUI-CTL-019/020 MCP rows):
// stdio default row end to end through the C1 seam, Streamable HTTP remote
// row with auth-before-negotiation and mandatory TLS, the profile-justified
// WebSocket exception, the remote client row, and the shared wire corpus of
// tests/mcp/transport_frames_v1.json consumed byte-for-byte (malformed,
// slow/partial, oversized, masking, fragmentation).
#include <gtest/gtest.h>

#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <memory>
#include <optional>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/mcp/server.hpp>
#include <avui/mcp/transport.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::mcp::test {
namespace {

using control::CapabilityGrant;
using control::ClientIdentity;
using control::GrantId;

nlohmann::json load_corpus() {
  const std::filesystem::path path =
      std::filesystem::path(AVUI_MCP_DATA_DIR) / "transport_frames_v1.json";
  std::ifstream stream(path);
  EXPECT_TRUE(stream.good()) << path;
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return nlohmann::json::parse(buffer.str());
}

std::string hex_decode(std::string_view hex) {
  std::string bytes;
  for (std::size_t index = 0; index + 1 < hex.size(); index += 2) {
    const auto nibble = [](char value) -> unsigned {
      if (value >= '0' && value <= '9')
        return static_cast<unsigned>(value - '0');
      if (value >= 'a' && value <= 'f')
        return static_cast<unsigned>(value - 'a' + 10);
      if (value >= 'A' && value <= 'F')
        return static_cast<unsigned>(value - 'A' + 10);
      ADD_FAILURE() << "bad hex";
      return 0u;
    };
    bytes.push_back(
        static_cast<char>((nibble(hex[index]) << 4) | nibble(hex[index + 1])));
  }
  return bytes;
}

// Corpus generators. WebSocket chunks encode bytes as hex strings; stdio
// and HTTP inputs are literal text. Object form: {"hex"|"hexPrefix",
// "prefix", "fill", "count", "mask"?, "text", "suffix"}.
std::string synthesize_generated(const nlohmann::json &spec, bool hex_strings) {
  if (spec.is_string())
    return hex_strings ? hex_decode(spec.get<std::string>())
                       : spec.get<std::string>();
  std::string bytes;
  if (spec.contains("hex"))
    bytes += hex_decode(spec["hex"].get<std::string>());
  if (spec.contains("hexPrefix"))
    bytes += hex_decode(spec["hexPrefix"].get<std::string>());
  if (spec.contains("prefix"))
    bytes += spec["prefix"].get<std::string>();
  if (spec.contains("fill")) {
    const char fill = spec["fill"].get<std::string>().front();
    std::string payload(spec["count"].get<std::size_t>(), fill);
    if (spec.contains("mask")) {
      const std::string key = hex_decode(spec["mask"].get<std::string>());
      for (std::size_t index = 0; index < payload.size(); ++index)
        payload[index] = static_cast<char>(payload[index] ^ key[index % 4]);
    }
    bytes += payload;
  }
  if (spec.contains("text"))
    bytes += spec["text"].get<std::string>();
  if (spec.contains("suffix"))
    bytes += spec["suffix"].get<std::string>();
  if (spec.contains("segments")) {
    for (const nlohmann::json &segment : spec["segments"]) {
      if (segment.contains("hex"))
        bytes += hex_decode(segment["hex"].get<std::string>());
      if (segment.contains("text"))
        bytes += segment["text"].get<std::string>();
    }
  }
  return bytes;
}

std::string synthesize(const nlohmann::json &hex_chunk) {
  return synthesize_generated(hex_chunk, true);
}

std::string synthesize_text(const nlohmann::json &input) {
  return synthesize_generated(input, false);
}

std::string expected_message(const nlohmann::json &spec) {
  if (spec.is_string())
    return spec.get<std::string>();
  return std::string(spec["count"].get<std::size_t>(),
                     spec["fill"].get<std::string>().front());
}

// ---------------------------------------------------------------------------
// Fake injected services
// ---------------------------------------------------------------------------

class FakeStream final : public TransportByteStream {
public:
  std::size_t read(char *buffer, std::size_t size) override {
    const std::size_t count = std::min(size, inbound.size());
    std::memcpy(buffer, inbound.data(), count);
    inbound.erase(0, count);
    return count;
  }
  void write(std::string_view bytes) override {
    if (closed)
      throw McpTransportError("write on a closed stream");
    outbound.append(bytes);
    if (after_write)
      after_write();
  }
  void close() override { closed = true; }
  bool at_eof() const override { return eof && inbound.empty(); }
  bool tls_secured() const override { return tls; }
  std::string peer_description() const override { return description; }

  std::string inbound;
  std::string outbound;
  bool eof = false;
  bool tls = true;
  bool closed = false;
  std::string description = "198.51.100.7:41000";
  std::function<void()> after_write;
};

class FakeListener final : public TransportListener {
public:
  std::shared_ptr<TransportByteStream> accept() override {
    if (pending.empty())
      return nullptr;
    auto stream = pending.front();
    pending.erase(pending.begin());
    return stream;
  }
  void close() override { closed = true; }
  std::string listen_description() const override { return "test-listener"; }

  std::vector<std::shared_ptr<FakeStream>> pending;
  bool closed = false;
};

class FakeTls final : public TlsTerminator {
public:
  std::shared_ptr<TransportByteStream>
  wrap_server(std::shared_ptr<TransportByteStream> stream) override {
    wrapped_server = true;
    return stream;
  }
  std::shared_ptr<TransportByteStream>
  wrap_client(std::shared_ptr<TransportByteStream> stream,
              std::string_view) override {
    return stream;
  }
  std::string identity_label() const override { return "fake-tls"; }

  bool wrapped_server = false;
};

class TokenVerifier final : public PeerCredentialVerifier {
public:
  std::optional<ClientIdentity>
  verify(const std::map<std::string, std::string> &headers,
         std::string_view) const override {
    const auto authorization = headers.find("authorization");
    if (authorization == headers.end() ||
        authorization->second != "Bearer " + token)
      return std::nullopt;
    ClientIdentity identity;
    identity.name = "remote-console";
    identity.version = "2.1";
    identity.transport = "streamable-http";
    identity.origin = "unassigned";
    return identity;
  }

  std::string token = "opaque-test-token";
};

class TokenProvider final : public ClientCredentialProvider {
public:
  std::string authorization_header() override { return "Bearer " + token; }

  std::string token = "opaque-test-token";
};

// ---------------------------------------------------------------------------
// WebSocket codec corpus
// ---------------------------------------------------------------------------

TEST(McpTransportWebSocketCorpus, AcceptKeyExamples) {
  const nlohmann::json corpus = load_corpus();
  for (const nlohmann::json &example :
       corpus.at("websocket").at("acceptExamples")) {
    EXPECT_EQ(websocket_accept_key(example.at("key").get<std::string>()),
              example.at("accept").get<std::string>());
  }
}

TEST(McpTransportWebSocketCorpus, FrameCases) {
  const nlohmann::json corpus = load_corpus();
  for (const nlohmann::json &test_case : corpus.at("websocket").at("frames")) {
    const std::string name = test_case.at("name");
    const std::size_t limit =
        test_case.value("limit_bytes", std::size_t{256} * 1024);
    WebSocketCodec codec(test_case.at("role").get<std::string>() == "server"
                             ? WsRole::Server
                             : WsRole::Client,
                         limit, limit);
    std::vector<std::string> messages;
    std::size_t pongs = 0;
    std::optional<std::uint16_t> close_code;
    std::optional<WebSocketError> failure;
    try {
      for (const nlohmann::json &chunk : test_case.at("chunks")) {
        for (const WsInboundEvent &event : codec.feed(synthesize(chunk))) {
          switch (event.kind) {
          case WsEventKind::Message:
            messages.push_back(event.payload);
            break;
          case WsEventKind::Ping:
            codec.encode_pong(event.payload);
            ++pongs;
            break;
          case WsEventKind::Pong:
            break;
          case WsEventKind::Close:
            close_code = event.close_code;
            break;
          }
        }
      }
    } catch (const WebSocketError &error) {
      failure = error;
    }

    const std::string expect = test_case.at("expect");
    if (expect == "messages") {
      ASSERT_FALSE(failure.has_value()) << name << ": " << failure->what();
      std::vector<std::string> expected;
      for (const nlohmann::json &message : test_case.at("messages"))
        expected.push_back(expected_message(message));
      EXPECT_EQ(messages, expected) << name;
      EXPECT_EQ(pongs, test_case.value("pongs", std::size_t{0})) << name;
    } else if (expect == "pending") {
      EXPECT_FALSE(failure.has_value()) << name;
      EXPECT_TRUE(messages.empty()) << name;
    } else if (expect == "close") {
      ASSERT_FALSE(failure.has_value()) << name;
      ASSERT_TRUE(close_code.has_value()) << name;
      EXPECT_EQ(*close_code, test_case.at("closeCode").get<std::uint16_t>())
          << name;
    } else if (expect == "error") {
      ASSERT_TRUE(failure.has_value()) << name;
      const std::string tag = test_case.at("error");
      if (tag == "protocol")
        EXPECT_EQ(failure->close_code(), 1002) << name;
      else if (tag == "too-large")
        EXPECT_EQ(failure->close_code(), 1009) << name;
      else
        ADD_FAILURE() << name << ": unknown error tag " << tag;
    } else {
      ADD_FAILURE() << name << ": unknown expectation " << expect;
    }
  }
}

TEST(McpTransportHttpCorpus, RequestHeadCases) {
  const nlohmann::json corpus = load_corpus();
  const std::size_t default_limit =
      corpus.at("http").at("maxHeaderBytes").get<std::size_t>();
  for (const nlohmann::json &test_case : corpus.at("http").at("requests")) {
    const std::string name = test_case.at("name");
    const std::size_t limit = test_case.value("limit_bytes", default_limit);
    const std::string input = synthesize_text(test_case.at("input"));
    const std::string expect = test_case.at("expect");
    if (expect == "head") {
      HttpRequestHead head;
      try {
        head = parse_http_request_head(input, limit);
      } catch (const McpTransportError &error) {
        FAIL() << name << ": " << error.what();
      }
      EXPECT_EQ(head.method, test_case.at("method").get<std::string>()) << name;
      if (test_case.contains("target")) {
        EXPECT_EQ(head.target, test_case.at("target").get<std::string>())
            << name;
      }
      if (test_case.contains("headers")) {
        for (const auto &[key, value] : test_case.at("headers").items())
          EXPECT_EQ(head.headers.at(key), value.get<std::string>()) << name;
      }
    } else {
      // Error cases may fail either at head parse or at the Content-Length
      // check that immediately follows it.
      try {
        const HttpRequestHead head = parse_http_request_head(input, limit);
        if (head.method == "POST")
          http_content_length(head);
        FAIL() << name << ": expected " << test_case.at("error");
      } catch (const McpTransportError &error) {
        EXPECT_EQ(std::string(error.what()),
                  test_case.at("error").get<std::string>())
            << name;
      }
    }
  }
}

// ---------------------------------------------------------------------------
// stdio local row (through the C1 seam)
// ---------------------------------------------------------------------------

class FakeResolver final : public control::ControlObjectResolver {
public:
  std::optional<control::InspectionReport>
  inspect(std::string_view) const override {
    return std::nullopt;
  }
  std::optional<std::vector<std::string>>
  list(std::string_view) const override {
    return std::vector<std::string>{};
  }
  std::optional<control::ObjectState> get(std::string_view) const override {
    return std::nullopt;
  }
  std::optional<control::WatchSnapshot>
  watch_snapshot(std::string_view) const override {
    return std::nullopt;
  }
  std::optional<control::PropertySetResult>
  property_set(std::string_view, std::string_view,
               const nlohmann::json &) override {
    return std::nullopt;
  }
  std::optional<control::FocusSetResult> focus_set(std::string_view) override {
    return std::nullopt;
  }
  std::optional<control::ProviderResult>
  provider_refresh(std::string_view, std::string_view) override {
    return std::nullopt;
  }
  std::optional<control::BindingResult>
  binding_update(std::string_view) override {
    return std::nullopt;
  }
  std::optional<control::ScrollResult>
  scroll_to(std::string_view, std::optional<std::uint64_t>, std::uint32_t,
            std::optional<nlohmann::json>) override {
    return std::nullopt;
  }
  std::optional<control::SelectionResult>
  selection_apply(std::string_view, const nlohmann::json &) override {
    return std::nullopt;
  }
  std::optional<control::InputResult> input_inject(std::string_view,
                                                   const nlohmann::json &,
                                                   std::string_view) override {
    return std::nullopt;
  }
  std::optional<control::CommandInvocationAdmission>
  command_invocation_admission(std::string_view,
                               const nlohmann::json &) const override {
    return std::nullopt;
  }
  std::optional<control::CommandInvocationStart>
  command_invoke(std::string_view, const nlohmann::json &, std::string_view,
                 const control::CommandInvocationAdmission &,
                 CommandCompletion) override {
    return std::nullopt;
  }
  bool command_cancel(std::string_view, std::string) override { return true; }
  std::optional<persistence::ExportStart>
  model_export(std::string_view, persistence::ExportRequest, std::string_view,
               ExportCompletion) override {
    return std::nullopt;
  }
  bool model_export_cancel(std::string_view, std::string) override {
    return true;
  }
};

struct ServerHarness {
  ServerHarness()
      : emitter([this] { return ++event_sequence; }, clock, "mcp-mt-test"),
        approvals("avui://app/demo", scheduler, emitter, {}, {}, &audit),
        sessions(
            "avui://app/demo", scheduler, emitter, {}, &approvals,
            [this] {
              return "mcp_mt_token_factory_" + std::to_string(++next_token);
            },
            control::kMaximumControlSessions, &audit),
        resolver(std::make_shared<FakeResolver>()),
        policy(std::make_shared<control::CapabilityPolicyEngine>(
            control::CapabilityPolicyEngine::Resolver(
                [](const control::CapabilityPolicyRequest &) {
                  return control::CapabilityPolicyDecision::granted();
                }))),
        dispatcher(queue, scheduler, resolver, &sessions, &approvals, &audit,
                   policy),
        host("avui://app/demo", queue, scheduler, sessions, approvals,
             dispatcher, &audit),
        adapter(std::shared_ptr<McpServerAdapter>(new McpServerAdapter(
            control::AdapterDescriptor{
                "mcp", "1.0", control::SessionAdapter::Mcp, "same-user"},
            "avui://app/demo", McpServerExposure{},
            McpServerInfo{"demo", "1.0.0"}, McpLimits{}, false,
            [](const ClientIdentity &, const std::string &) {
              return std::vector<CapabilityGrant>{{GrantId::TreeRead, "*"},
                                                  {GrantId::StateRead, "*"}};
            },
            {},
            [this] {
              while (queue.drain(4096) > 0) {
              }
            }))) {
    host.register_adapter(adapter);
  }

  McpServerCore &start() {
    host.set_enabled("mcp", true, "author");
    host.start("mcp");
    return *adapter->core();
  }

  Queue queue;
  VirtualClock clock;
  Scheduler scheduler{clock, queue};
  std::uint64_t event_sequence = 0;
  EventEmitter emitter;
  control::AuditLog audit;
  std::uint64_t next_token = 0;
  control::ApprovalRegistry approvals;
  control::SessionRegistry sessions;
  std::shared_ptr<FakeResolver> resolver;
  std::shared_ptr<control::CapabilityPolicyEngine> policy;
  control::ControlDispatcher dispatcher;
  control::AdapterHost host;
  std::shared_ptr<McpServerAdapter> adapter;
};

ClientIdentity stdio_identity() {
  return ClientIdentity{"gtest-client", "1.0", "stdio", "same-user"};
}

TEST(McpTransportStdioCorpus, FramingCases) {
  const nlohmann::json corpus = load_corpus();
  for (const nlohmann::json &test_case : corpus.at("stdio").at("cases")) {
    const std::string name = test_case.at("name");
    ServerHarness harness;
    McpServerCore &core = harness.start();
    McpTransportLimits limits;
    if (test_case.contains("limit_bytes")) {
      limits.max_message_bytes = test_case.at("limit_bytes").get<std::size_t>();
      limits.max_frame_bytes = limits.max_message_bytes;
      limits.max_body_bytes = limits.max_message_bytes;
    }
    auto input = std::make_shared<FakeStream>();
    auto output = std::make_shared<FakeStream>();
    input->inbound = synthesize_text(test_case.at("input"));
    McpStdioServerTransport transport(core, stdio_identity(), input, output,
                                      limits);
    transport.open();

    const std::string expect = test_case.at("expect");
    if (expect == "messages") {
      EXPECT_TRUE(transport.poll()) << name;
      // Every dispatched request line produces exactly one NDJSON response.
      std::size_t responses = 0;
      std::size_t offset = 0;
      while (true) {
        const std::size_t newline = output->outbound.find('\n', offset);
        if (newline == std::string::npos)
          break;
        const nlohmann::json line = nlohmann::json::parse(
            output->outbound.substr(offset, newline - offset));
        EXPECT_EQ(line.value("jsonrpc", ""), "2.0") << name;
        ++responses;
        offset = newline + 1;
      }
      EXPECT_EQ(responses, test_case.at("messages").size()) << name;
      EXPECT_FALSE(transport.closed()) << name;
    } else if (expect == "pending") {
      EXPECT_TRUE(transport.poll()) << name;
      EXPECT_TRUE(output->outbound.empty()) << name;
      EXPECT_FALSE(transport.closed()) << name;
    } else if (expect == "error") {
      EXPECT_FALSE(transport.poll()) << name;
      EXPECT_TRUE(transport.closed()) << name;
      // Oversized input converges on the ordinary disconnect path.
      EXPECT_NE(core.peer_state(transport.peer_id()),
                std::optional<std::string>("ACTIVE"))
          << name;
    } else {
      ADD_FAILURE() << name << ": unknown expectation " << expect;
    }
  }
}

TEST(McpTransportStdio, RoundTripAndDisconnectTeardown) {
  ServerHarness harness;
  McpServerCore &core = harness.start();
  auto input = std::make_shared<FakeStream>();
  auto output = std::make_shared<FakeStream>();
  McpStdioServerTransport transport(core, stdio_identity(), input, output);
  transport.open();
  EXPECT_EQ(core.peer_state(transport.peer_id()),
            std::optional<std::string>("NEGOTIATING"));

  input->inbound =
      "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{"
      "\"protocolVersion\":\"2026-07-28\",\"capabilities\":{},\"clientInfo\":{"
      "\"name\":\"gtest\",\"version\":\"1\"}}}\n";
  ASSERT_TRUE(transport.poll());
  EXPECT_NE(output->outbound.find("\"id\":1"), std::string::npos);
  EXPECT_EQ(core.peer_state(transport.peer_id()),
            std::optional<std::string>("ACTIVE"));
  EXPECT_NE(transport.origin_label().find("no socket"), std::string::npos)
      << "origin label must state the absence of a socket";

  // stdio close → DISCONNECTED teardown through the C1 seam.
  input->eof = true;
  EXPECT_FALSE(transport.poll());
  EXPECT_TRUE(transport.closed());
  EXPECT_FALSE(core.peer_state(transport.peer_id()).has_value());
}

TEST(McpTransportStdio, VerifySpawnedServerBinary) {
  const std::filesystem::path root =
      std::filesystem::temp_directory_path() / "avui-mt-stdio-binary";
  std::error_code error;
  std::filesystem::remove_all(root, error);
  std::filesystem::create_directories(root / "bin");
  {
    std::ofstream binary(root / "bin" / "avui-mcp-server");
    binary << "#!/bin/sh\n";
  }
  const auto path = root / "bin" / "avui-mcp-server";
  std::filesystem::permissions(path, std::filesystem::perms::owner_all,
                               std::filesystem::perm_options::replace, error);

  EXPECT_TRUE(verify_spawned_server_binary(path, root / "bin"));
  EXPECT_FALSE(verify_spawned_server_binary(path, root / "other"));
  EXPECT_FALSE(verify_spawned_server_binary(root / "bin", root));
  EXPECT_FALSE(
      verify_spawned_server_binary(root / "bin" / "missing", root / "bin"));

  // World-writable binaries are not trustworthy spawn targets.
  std::filesystem::permissions(path, std::filesystem::perms::others_write,
                               std::filesystem::perm_options::add, error);
  EXPECT_FALSE(verify_spawned_server_binary(path, root / "bin"));
  std::filesystem::remove_all(root, error);
}

// ---------------------------------------------------------------------------
// Streamable HTTP remote row
// ---------------------------------------------------------------------------

struct HttpFixture {
  HttpFixture() { config.origin = "https://cpanel.example:8443/mcp"; }

  // Construct after adjusting config/limits.
  McpStreamableHttpServerTransport &make() {
    transport = std::make_unique<McpStreamableHttpServerTransport>(
        core, listener, tls, verifier, config, limits);
    return *transport;
  }

  ServerHarness harness;
  McpServerCore &core = harness.start();
  std::shared_ptr<FakeListener> listener = std::make_shared<FakeListener>();
  std::shared_ptr<FakeTls> tls = std::make_shared<FakeTls>();
  std::shared_ptr<TokenVerifier> verifier = std::make_shared<TokenVerifier>();
  McpHttpServerConfig config;
  McpTransportLimits limits;
  std::unique_ptr<McpStreamableHttpServerTransport> transport;

  static std::string post(const std::string &token, const std::string &body) {
    return "POST /mcp HTTP/1.1\r\nHost: cpanel.example\r\nAuthorization: "
           "Bearer " +
           token + "\r\nContent-Type: application/json\r\nContent-Length: " +
           std::to_string(body.size()) + "\r\n\r\n" + body;
  }

  static std::string initialize_body() {
    return "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":"
           "{\"protocolVersion\":\"2026-07-28\",\"capabilities\":{},"
           "\"clientInfo\":{\"name\":\"console\",\"version\":\"2.1\"}}}";
  }
};

TEST(McpTransportHttp, RequiresTlsAndAuthenticator) {
  ServerHarness harness;
  McpServerCore &core = harness.start();
  McpHttpServerConfig config;
  config.origin = "https://cpanel.example:8443/mcp";
  auto listener = std::make_shared<FakeListener>();
  EXPECT_THROW(
      McpStreamableHttpServerTransport(
          core, listener, nullptr, std::make_shared<TokenVerifier>(), config),
      McpTransportError);
  EXPECT_THROW(McpStreamableHttpServerTransport(core, listener,
                                                std::make_shared<FakeTls>(),
                                                nullptr, config),
               McpTransportError);
}

TEST(McpTransportHttp, PlaintextConnectionClosedUnread) {
  HttpFixture fixture;
  fixture.make();
  auto plain = std::make_shared<FakeStream>();
  plain->tls = false;
  plain->inbound =
      HttpFixture::post("opaque-test-token", HttpFixture::initialize_body());
  fixture.listener->pending.push_back(plain);
  fixture.transport->poll(1);
  EXPECT_TRUE(plain->closed);
  EXPECT_TRUE(plain->outbound.empty());
  EXPECT_EQ(fixture.transport->connection_count(), 0u);
  // No session was ever opened for the plaintext probe.
  EXPECT_EQ(fixture.transport->connections().size(), 0u);
}

TEST(McpTransportHttp, AuthenticationBeforeNegotiation) {
  HttpFixture fixture;
  fixture.make();
  auto stream = std::make_shared<FakeStream>();
  stream->inbound =
      HttpFixture::post("wrong-token", HttpFixture::initialize_body());
  fixture.listener->pending.push_back(stream);
  fixture.transport->poll(1);
  EXPECT_NE(stream->outbound.find("401"), std::string::npos);
  EXPECT_EQ(fixture.transport->connection_count(), 0u)
      << "unauthenticated connection must close before negotiation";
  EXPECT_TRUE(fixture.core.peer_state("http-1").has_value() == false);
}

TEST(McpTransportHttp, AuthenticatedRoundTripAndOriginDisplay) {
  HttpFixture fixture;
  fixture.make();
  auto stream = std::make_shared<FakeStream>();
  stream->inbound =
      HttpFixture::post("opaque-test-token", HttpFixture::initialize_body());
  fixture.listener->pending.push_back(stream);
  fixture.transport->poll(1);
  ASSERT_EQ(fixture.transport->connection_count(), 1u);
  EXPECT_NE(stream->outbound.find("200 OK"), std::string::npos);
  EXPECT_NE(stream->outbound.find("\"result\""), std::string::npos);
  EXPECT_EQ(fixture.core.peer_state("http-1"),
            std::optional<std::string>("ACTIVE"));

  const auto views = fixture.transport->connections();
  ASSERT_EQ(views.size(), 1u);
  EXPECT_EQ(views.front().identity_name, "remote-console");
  EXPECT_NE(views.front().origin.find("cpanel.example"), std::string::npos);
  EXPECT_NE(views.front().origin.find("198.51.100.7"), std::string::npos);
  // Secrets never appear in the operator-visible projection.
  EXPECT_EQ(views.front().to_json().dump().find("opaque-test-token"),
            std::string::npos);

  // Stream close → DISCONNECTED teardown.
  stream->eof = true;
  fixture.transport->poll(2);
  EXPECT_EQ(fixture.transport->connection_count(), 0u);
  EXPECT_FALSE(fixture.core.peer_state("http-1").has_value());
}

TEST(McpTransportHttp, OversizedHeadersRejected) {
  HttpFixture fixture;
  fixture.limits.max_header_bytes = 256;
  fixture.make();
  auto stream = std::make_shared<FakeStream>();
  stream->inbound =
      "POST /mcp HTTP/1.1\r\nX-Pad: " + std::string(4096, 'A') + "\r\n\r\n";
  fixture.listener->pending.push_back(stream);
  fixture.transport->poll(1);
  EXPECT_EQ(fixture.transport->connection_count(), 0u);
  EXPECT_NE(stream->outbound.find("400"), std::string::npos);
}

TEST(McpTransportHttp, RateWindowClosesAbusiveConnection) {
  HttpFixture fixture;
  fixture.limits.max_requests_per_window = 2;
  fixture.make();
  auto stream = std::make_shared<FakeStream>();
  for (int index = 0; index < 4; ++index)
    stream->inbound +=
        HttpFixture::post("opaque-test-token", HttpFixture::initialize_body());
  fixture.listener->pending.push_back(stream);
  fixture.transport->poll(1);
  EXPECT_NE(stream->outbound.find("429"), std::string::npos);
  EXPECT_EQ(fixture.transport->connection_count(), 0u);
}

TEST(McpTransportHttp, ConnectionBoundRefusesExcess) {
  HttpFixture fixture;
  fixture.limits.max_connections = 1;
  fixture.make();
  auto first = std::make_shared<FakeStream>();
  auto second = std::make_shared<FakeStream>();
  fixture.listener->pending.push_back(first);
  fixture.listener->pending.push_back(second);
  fixture.transport->poll(1);
  EXPECT_EQ(fixture.transport->connection_count(), 1u);
}

TEST(McpTransportHttp, WebSocketRequiresProfileJustification) {
  ServerHarness harness;
  McpServerCore &core = harness.start();
  auto listener = std::make_shared<FakeListener>();
  auto tls = std::make_shared<FakeTls>();
  auto verifier = std::make_shared<TokenVerifier>();
  McpHttpServerConfig config;
  config.origin = "https://cpanel.example:8443/mcp";
  config.allow_websocket = true;
  EXPECT_THROW(
      McpStreamableHttpServerTransport(core, listener, tls, verifier, config),
      McpTransportError)
      << "AVUI-MCP-013: WebSocket needs the selected profile's justification";

  config.websocket_profile_justification =
      "profile realtime-console requires push streaming";
  McpStreamableHttpServerTransport transport(core, listener, tls, verifier,
                                             config);
  const auto advertised = transport.advertised_transports();
  ASSERT_EQ(advertised.size(), 2u);
  EXPECT_NE(advertised.back().find("realtime-console"), std::string::npos);

  // Upgrade without justification is refused on the plain HTTP row.
  McpHttpServerConfig plain;
  plain.origin = "https://cpanel.example:8443/mcp";
  McpStreamableHttpServerTransport plain_transport(core, listener, tls,
                                                   verifier, plain);
  auto refused = std::make_shared<FakeStream>();
  refused->inbound =
      "GET /mcp HTTP/1.1\r\nHost: cpanel.example\r\nAuthorization: Bearer "
      "opaque-test-token\r\nUpgrade: websocket\r\nSec-WebSocket-Key: "
      "x3JJHMbDL1EzLkh9GBhXDw==\r\n\r\n";
  listener->pending.push_back(refused);
  plain_transport.poll(1);
  EXPECT_NE(refused->outbound.find("404"), std::string::npos);
}

TEST(McpTransportHttp, WebSocketRoundTripWithJustification) {
  HttpFixture fixture;
  fixture.config.allow_websocket = true;
  fixture.config.websocket_profile_justification =
      "profile realtime-console requires push streaming";
  fixture.make();

  auto stream = std::make_shared<FakeStream>();
  stream->inbound =
      "GET /mcp HTTP/1.1\r\nHost: cpanel.example\r\nAuthorization: Bearer "
      "opaque-test-token\r\nUpgrade: websocket\r\nSec-WebSocket-Key: "
      "x3JJHMbDL1EzLkh9GBhXDw==\r\n\r\n";
  fixture.listener->pending.push_back(stream);
  fixture.transport->poll(1);
  ASSERT_EQ(fixture.transport->connection_count(), 1u);
  EXPECT_NE(stream->outbound.find("101"), std::string::npos);
  EXPECT_NE(stream->outbound.find("HSmrc0sMlYUkAGmm5OPpG2HaGWk="),
            std::string::npos);
  EXPECT_EQ(fixture.transport->connections().front().transport, "websocket");

  // A masked text frame carries one JSON-RPC message; the response arrives
  // as an unmasked server frame.
  WebSocketCodec client_side(WsRole::Client, 65536, 65536);
  stream->inbound = client_side.encode_text(HttpFixture::initialize_body());
  fixture.transport->poll(2);
  WebSocketCodec decode(WsRole::Client, 65536, 65536);
  const std::size_t frames_begin = stream->outbound.find("\r\n\r\n");
  ASSERT_NE(frames_begin, std::string::npos);
  const auto events = decode.feed(stream->outbound.substr(frames_begin + 4));
  std::vector<std::string> payloads;
  for (const auto &event : events) {
    if (event.kind == WsEventKind::Message)
      payloads.push_back(event.payload);
  }
  ASSERT_FALSE(payloads.empty());
  EXPECT_NE(payloads.back().find("\"result\""), std::string::npos);

  // Unmasked client frames are a protocol violation → 1002 close.
  stream->inbound = std::string("\x81\x05Hello", 7);
  fixture.transport->poll(3);
  EXPECT_EQ(fixture.transport->connection_count(), 0u);
}

TEST(McpTransportHttp, SseStreamReceivesOutOfRequestCompletions) {
  HttpFixture fixture;
  fixture.make();
  auto stream = std::make_shared<FakeStream>();
  stream->inbound =
      HttpFixture::post("opaque-test-token", HttpFixture::initialize_body());
  fixture.listener->pending.push_back(stream);
  fixture.transport->poll(1);
  stream->inbound = "GET /mcp HTTP/1.1\r\nHost: cpanel.example\r\nAccept: "
                    "text/event-stream\r\n\r\n";
  fixture.transport->poll(2);
  EXPECT_NE(stream->outbound.find("text/event-stream"), std::string::npos);
  EXPECT_EQ(fixture.transport->connections().front().state, "streaming");
}

// ---------------------------------------------------------------------------
// Remote client row
// ---------------------------------------------------------------------------

TEST(McpTransportClient, RequiresHttpsAndCredentials) {
  auto connector = std::make_shared<FakeListener>(); // unused type guard
  class NullConnector final : public TransportConnector {
  public:
    std::shared_ptr<TransportByteStream> connect(std::string_view,
                                                 std::uint16_t) override {
      return nullptr;
    }
  };
  auto null_connector = std::make_shared<NullConnector>();
  auto credentials = std::make_shared<TokenProvider>();
  EXPECT_THROW(McpStreamableHttpClientTransport("http://plain.example/mcp",
                                                null_connector, credentials),
               McpTransportError)
      << "TLS is mandatory for remote MCP client rows";
  EXPECT_THROW(McpStreamableHttpClientTransport("https://ok.example/mcp",
                                                nullptr, credentials),
               McpTransportError);
  EXPECT_THROW(McpStreamableHttpClientTransport("https://ok.example/mcp",
                                                null_connector, nullptr),
               McpTransportError);
  McpStreamableHttpClientTransport transport("https://ok.example:8443/mcp",
                                             null_connector, credentials);
  EXPECT_EQ(transport.origin_label(), "https://ok.example:8443/mcp");
}

TEST(McpTransportClient, PostsAuthenticatedJsonOverTls) {
  class OneShotConnector final : public TransportConnector {
  public:
    std::shared_ptr<TransportByteStream> connect(std::string_view host,
                                                 std::uint16_t port) override {
      seen_host = std::string(host);
      seen_port = port;
      stream = std::make_shared<FakeStream>();
      const std::string body =
          "{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"ok\":true}}";
      stream->inbound = encode_http_response(
          200, "OK", {{"Content-Type", "application/json"}}, body);
      return stream;
    }
    std::shared_ptr<FakeStream> stream;
    std::string seen_host;
    std::uint16_t seen_port = 0;
  };
  auto connector = std::make_shared<OneShotConnector>();
  auto credentials = std::make_shared<TokenProvider>();
  McpStreamableHttpClientTransport transport("https://mcp.example/mcp",
                                             connector, credentials);
  const nlohmann::json response = transport(
      {{"jsonrpc", "2.0"}, {"id", 1}, {"method", "ping"}, {"params", {}}});
  EXPECT_EQ(response.at("result").at("ok"), true);
  EXPECT_EQ(connector->seen_host, "mcp.example");
  EXPECT_EQ(connector->seen_port, 443);
  ASSERT_TRUE(connector->stream != nullptr);
  EXPECT_NE(connector->stream->outbound.find("Bearer opaque-test-token"),
            std::string::npos);
  // The credential is sent on the wire but never kept on the transport.
  EXPECT_EQ(transport.origin_label().find("opaque-test-token"),
            std::string::npos);
}

TEST(McpTransportClient, PlaintextStreamRefused) {
  class PlainConnector final : public TransportConnector {
  public:
    std::shared_ptr<TransportByteStream> connect(std::string_view,
                                                 std::uint16_t) override {
      auto stream = std::make_shared<FakeStream>();
      stream->tls = false;
      return stream;
    }
  };
  McpStreamableHttpClientTransport transport("https://mcp.example/mcp",
                                             std::make_shared<PlainConnector>(),
                                             std::make_shared<TokenProvider>());
  EXPECT_THROW(
      transport(
          {{"jsonrpc", "2.0"}, {"id", 1}, {"method", "ping"}, {"params", {}}}),
      McpTransportError);
}

TEST(McpTransportClient, AuthFailureSurfacesAsTransportError) {
  class RefusingConnector final : public TransportConnector {
  public:
    std::shared_ptr<TransportByteStream> connect(std::string_view,
                                                 std::uint16_t) override {
      auto stream = std::make_shared<FakeStream>();
      stream->inbound = encode_http_response(
          401, "Unauthorized", {{"WWW-Authenticate", "Bearer"}}, "");
      return stream;
    }
  };
  McpStreamableHttpClientTransport transport(
      "https://mcp.example/mcp", std::make_shared<RefusingConnector>(),
      std::make_shared<TokenProvider>());
  EXPECT_THROW(
      transport(
          {{"jsonrpc", "2.0"}, {"id", 1}, {"method", "ping"}, {"params", {}}}),
      McpTransportError);
}

// Full loopback: the client row talks to the server row through paired
// streams; the server is pumped synchronously on every client write.
TEST(McpTransportClient, LoopbackThroughServerTransport) {
  HttpFixture fixture;
  fixture.make();

  class LoopbackConnector final : public TransportConnector {
  public:
    LoopbackConnector(FakeListener &listener,
                      McpStreamableHttpServerTransport &server,
                      std::int64_t &now)
        : listener_(listener), server_(server), now_(now) {}

    std::shared_ptr<TransportByteStream> connect(std::string_view,
                                                 std::uint16_t) override {
      auto client_side = std::make_shared<FakeStream>();
      auto server_side = std::make_shared<FakeStream>();
      client_side->after_write = [this, client_side, server_side] {
        server_side->inbound += client_side->outbound;
        client_side->outbound.clear();
        server_.poll(++now_);
        client_side->inbound += server_side->outbound;
        server_side->outbound.clear();
      };
      listener_.pending.push_back(server_side);
      server_.poll(++now_);
      stream = client_side;
      return client_side;
    }

    std::shared_ptr<FakeStream> stream;

  private:
    FakeListener &listener_;
    McpStreamableHttpServerTransport &server_;
    std::int64_t &now_;
  };

  std::int64_t now = 10;
  auto connector = std::make_shared<LoopbackConnector>(*fixture.listener,
                                                       *fixture.transport, now);
  McpStreamableHttpClientTransport client("https://cpanel.example:8443/mcp",
                                          connector,
                                          std::make_shared<TokenProvider>());
  const nlohmann::json response =
      client(nlohmann::json::parse(HttpFixture::initialize_body()));
  ASSERT_TRUE(response.contains("result")) << response.dump();
  EXPECT_EQ(fixture.core.peer_state("http-1"),
            std::optional<std::string>("ACTIVE"));
}

} // namespace
} // namespace avui::mcp::test

// AHP transport matrix tests (AVUI-AHP-013, AVUI-CTL-019/020 AHP rows):
// the local same-user IPC row (no network listener, peer-credential check),
// the remote authenticated TLS wss row, reconnect grace and ordered replay,
// backpressure/rate/connection bounds, and the shared wire corpus of
// tests/ahp/transport_frames_v1.json consumed byte-for-byte (corrupt,
// partial, oversized, masking, JSON-RPC vocabulary).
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

#include <avui/ahp/client.hpp>
#include <avui/ahp/host.hpp>
#include <avui/ahp/transport.hpp>
#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::ahp::test {
namespace {

using control::CapabilityGrant;
using control::ClientIdentity;
using control::GrantId;

constexpr std::string_view kChannel = "ahp://session/s1/channel/transcript";

nlohmann::json load_corpus() {
  const std::filesystem::path path =
      std::filesystem::path(AVUI_AHP_DATA_DIR) / "transport_frames_v1.json";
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

std::string synthesize(const nlohmann::json &spec) {
  if (spec.is_string())
    return hex_decode(spec.get<std::string>());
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

std::string expected_message(const nlohmann::json &spec) {
  if (spec.is_string())
    return spec.get<std::string>();
  return std::string(spec["count"].get<std::size_t>(),
                     spec["fill"].get<std::string>().front());
}

// Canonical transcript reducer, identical to the adapter-core tests.
nlohmann::json transcript_reducer(const nlohmann::json &state,
                                  const ChannelAction &action) {
  nlohmann::json next = state;
  if (action.kind == "message.append") {
    next["messages"].push_back({{"id", action.payload.at("id")},
                                {"text", action.payload.at("text")},
                                {"origin", action.origin.to_json()}});
  }
  return next;
}

// ---------------------------------------------------------------------------
// Fake injected services
// ---------------------------------------------------------------------------

class FakeStream final : public AhpByteStream {
public:
  std::size_t read(char *buffer, std::size_t size) override {
    const std::size_t count = std::min(size, inbound.size());
    std::memcpy(buffer, inbound.data(), count);
    inbound.erase(0, count);
    return count;
  }
  void write(std::string_view bytes) override {
    if (closed)
      throw AhpTransportError("write on a closed stream");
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
  std::string description = "peer";
  std::function<void()> after_write;
};

class FakeListener final : public AhpStreamListener {
public:
  std::shared_ptr<AhpByteStream> accept() override {
    if (pending.empty())
      return nullptr;
    auto stream = pending.front();
    pending.erase(pending.begin());
    return stream;
  }
  void close() override { closed = true; }
  std::string listen_description() const override { return description; }

  std::vector<std::shared_ptr<FakeStream>> pending;
  bool closed = false;
  std::string description = "test-listener";
};

class FakeTls final : public AhpTlsTerminator {
public:
  std::shared_ptr<AhpByteStream>
  wrap_server(std::shared_ptr<AhpByteStream> stream) override {
    return stream;
  }
  std::shared_ptr<AhpByteStream>
  wrap_client(std::shared_ptr<AhpByteStream> stream,
              std::string_view) override {
    return stream;
  }
};

class TokenVerifier final : public AhpCredentialVerifier {
public:
  std::optional<ClientIdentity>
  verify(const std::map<std::string, std::string> &headers,
         std::string_view) const override {
    const auto authorization = headers.find("authorization");
    if (authorization == headers.end() ||
        authorization->second != "Bearer " + token)
      return std::nullopt;
    return ClientIdentity{"remote-canvas", "1.4", "wss", "unassigned"};
  }

  std::string token = "opaque-ahp-token";
};

class TokenCredentials final : public AhpClientCredentials {
public:
  std::string authorization_header() override { return "Bearer " + token; }

  std::string token = "opaque-ahp-token";
};

class SameUserCheck final : public AhpPeerCredentialCheck {
public:
  bool same_user(const AhpByteStream &) const override { return pass; }
  bool pass = true;
};

// ---------------------------------------------------------------------------
// Codec corpora
// ---------------------------------------------------------------------------

TEST(AhpTransportWebSocketCorpus, FrameCases) {
  const nlohmann::json corpus = load_corpus();
  for (const nlohmann::json &test_case : corpus.at("websocket").at("frames")) {
    const std::string name = test_case.at("name");
    const std::size_t limit =
        test_case.value("limit_bytes", std::size_t{256} * 1024);
    AhpWsCodec codec(test_case.at("role").get<std::string>() == "server"
                         ? AhpWsRole::Server
                         : AhpWsRole::Client,
                     limit, limit);
    std::vector<std::string> messages;
    std::optional<AhpWsError> failure;
    try {
      for (const nlohmann::json &chunk : test_case.at("chunks")) {
        for (const AhpWsEvent &event : codec.feed(synthesize(chunk))) {
          if (event.kind == AhpWsEventKind::Message)
            messages.push_back(event.payload);
          if (event.kind == AhpWsEventKind::Ping)
            codec.encode_pong(event.payload);
        }
      }
    } catch (const AhpWsError &error) {
      failure = error;
    }
    const std::string expect = test_case.at("expect");
    if (expect == "messages") {
      ASSERT_FALSE(failure.has_value()) << name << ": " << failure->what();
      std::vector<std::string> expected;
      for (const nlohmann::json &message : test_case.at("messages"))
        expected.push_back(expected_message(message));
      EXPECT_EQ(messages, expected) << name;
    } else if (expect == "error") {
      ASSERT_TRUE(failure.has_value()) << name;
      const std::string tag = test_case.at("error");
      if (tag == "protocol")
        EXPECT_EQ(failure->close_code(), 1002) << name;
      else if (tag == "too-large")
        EXPECT_EQ(failure->close_code(), 1009) << name;
      else
        ADD_FAILURE() << name << ": unknown error tag " << tag;
      if (test_case.contains("closeCode")) {
        EXPECT_EQ(failure->close_code(),
                  test_case.at("closeCode").get<std::uint16_t>())
            << name;
      }
    } else {
      ADD_FAILURE() << name << ": unknown expectation " << expect;
    }
  }
}

TEST(AhpTransportIpcCorpus, FramingCases) {
  const nlohmann::json corpus = load_corpus();
  for (const nlohmann::json &test_case : corpus.at("ipc").at("cases")) {
    const std::string name = test_case.at("name");
    const std::size_t limit =
        test_case.value("limit_bytes", std::size_t{256} * 1024);
    AhpIpcFraming framing(limit);
    std::vector<std::string> messages;
    std::optional<AhpTransportError> failure;
    try {
      messages = framing.feed(synthesize(test_case.at("input")));
    } catch (const AhpTransportError &error) {
      failure = error;
    }
    const std::string expect = test_case.at("expect");
    if (expect == "messages") {
      ASSERT_FALSE(failure.has_value()) << name << ": " << failure->what();
      std::vector<std::string> expected;
      for (const nlohmann::json &message : test_case.at("messages"))
        expected.push_back(expected_message(message));
      EXPECT_EQ(messages, expected) << name;
    } else if (expect == "pending") {
      EXPECT_FALSE(failure.has_value()) << name;
      EXPECT_TRUE(messages.empty()) << name;
    } else if (expect == "error") {
      ASSERT_TRUE(failure.has_value()) << name;
      EXPECT_EQ(std::string(failure->what()),
                test_case.at("error").get<std::string>())
          << name;
    } else {
      ADD_FAILURE() << name << ": unknown expectation " << expect;
    }
  }
}

// ---------------------------------------------------------------------------
// Harness: one application hosting both an AHP host and an AHP client core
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

struct Harness {
  Harness()
      : emitter([this] { return ++event_sequence; }, clock, "ahp-at-test"),
        approvals("avui://app/demo", scheduler, emitter, {}, {}, &audit),
        sessions(
            "avui://app/demo", scheduler, emitter, {}, &approvals,
            [this] {
              return "ahp_at_token_factory_" + std::to_string(++next_token);
            },
            control::kMaximumControlSessions, &audit),
        resolver(std::make_shared<FakeResolver>()),
        policy(std::make_shared<control::CapabilityPolicyEngine>(
            control::CapabilityPolicyEngine::Resolver{})),
        dispatcher(queue, scheduler, resolver, &sessions, &approvals, &audit,
                   policy),
        host("avui://app/demo", queue, scheduler, sessions, approvals,
             dispatcher, &audit) {}

  template <typename Adapter>
  void enable_and_start(const std::shared_ptr<Adapter> &adapter) {
    host.register_adapter(adapter);
    host.set_enabled(adapter->descriptor().name, true, "author");
    host.start(adapter->descriptor().name);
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
};

std::shared_ptr<AhpHostCore> make_host_core(Harness &harness) {
  auto core = std::make_shared<AhpHostCore>(AhpHostOptions{});
  core->add_channel(std::string(kChannel), 0, transcript_reducer, {},
                    {{"messages", nlohmann::json::array()},
                     {"system", nlohmann::json::array()}});
  harness.enable_and_start(core);
  return core;
}

std::shared_ptr<AhpClientCore> make_client_core(Harness &harness,
                                                std::string client_id) {
  auto core = std::make_shared<AhpClientCore>(AhpClientOptions{}, harness.queue,
                                              "test", std::move(client_id));
  core->attach_channel(AhpChannelExpectation{
      std::string(kChannel), 0, ChannelReducer(transcript_reducer), 1});
  harness.enable_and_start(core);
  return core;
}

// Pump a client transport against a host transport until the client open
// completes or the step budget exhausts.
template <typename ClientTransport, typename HostTransport>
bool pump_until_open(ClientTransport &client, HostTransport &host_transport,
                     std::int64_t &now) {
  for (int step = 0; step < 32; ++step) {
    host_transport.poll(++now);
    if (client.poll())
      return true;
    host_transport.poll(++now);
    if (client.poll())
      return true;
  }
  return client.open_result().has_value();
}

// ---------------------------------------------------------------------------
// IPC host row
// ---------------------------------------------------------------------------

struct IpcFixture {
  IpcFixture()
      : core(make_host_core(harness)),
        transport(*core, listener, peer_check, "same-user") {}

  Harness harness;
  std::shared_ptr<AhpHostCore> core;
  std::shared_ptr<FakeListener> listener = [] {
    auto value = std::make_shared<FakeListener>();
    value->description = "unix:/run/user/1000/avui/ahp.sock";
    return value;
  }();
  std::shared_ptr<SameUserCheck> peer_check = std::make_shared<SameUserCheck>();
  AhpIpcHostTransport transport;
  std::int64_t now = 1;
};

std::string frame(const nlohmann::json &document) {
  AhpIpcFraming framing(256 * 1024);
  return framing.encode(document.dump());
}

std::vector<nlohmann::json> parse_frames(std::string_view bytes) {
  AhpIpcFraming framing(256 * 1024);
  std::vector<nlohmann::json> documents;
  for (const std::string &payload : framing.feed(bytes))
    documents.push_back(nlohmann::json::parse(payload));
  return documents;
}

nlohmann::json initialize_request(int id = 1,
                                  const std::string &client_id = "canvas-1") {
  return {{"jsonrpc", "2.0"},
          {"id", id},
          {"method", "ahp.initialize"},
          {"params",
           {{"client", {{"name", "canvas"}, {"version", "1.4"}}},
            {"clientId", client_id},
            {"supported", {{"minimum", "0.8.0"}, {"maximum", "0.8.0"}}},
            {"lastAccepted", nlohmann::json::object()}}}};
}

TEST(AhpTransportIpc, PlatformBindingIsDeclared) {
  // The local-row platform binding is recorded for the capability profile
  // (AVUI-AHP-013); this build is the POSIX unix-domain-socket row.
  EXPECT_EQ(ahp_ipc_platform_transport(), "unix-domain-socket");
}

TEST(AhpTransportIpc, PeerCredentialCheckGatesAccept) {
  IpcFixture fixture;
  auto denied = std::make_shared<FakeStream>();
  denied->description = "uid-1001";
  fixture.peer_check->pass = false;
  fixture.listener->pending.push_back(denied);
  fixture.transport.poll(fixture.now++);
  EXPECT_TRUE(denied->closed);
  EXPECT_TRUE(denied->outbound.empty());
  EXPECT_EQ(fixture.transport.connection_count(), 0u);

  fixture.peer_check->pass = true;
  auto allowed = std::make_shared<FakeStream>();
  allowed->description = "uid-1000";
  fixture.listener->pending.push_back(allowed);
  fixture.transport.poll(fixture.now++);
  EXPECT_EQ(fixture.transport.connection_count(), 1u);
}

TEST(AhpTransportIpc, InitializeSubscribeActionGoodbye) {
  IpcFixture fixture;
  auto stream = std::make_shared<FakeStream>();
  fixture.listener->pending.push_back(stream);
  fixture.transport.poll(fixture.now++);

  stream->inbound += frame(initialize_request());
  fixture.transport.poll(fixture.now++);
  auto responses = parse_frames(stream->outbound);
  stream->outbound.clear();
  ASSERT_EQ(responses.size(), 1u);
  EXPECT_TRUE(responses.front().at("result").at("accepted").get<bool>());
  EXPECT_EQ(responses.front().at("result").at("negotiatedVersion"), "0.8.0");

  // subscribe delivers the snapshot catch-up.
  stream->inbound += frame(
      {{"jsonrpc", "2.0"},
       {"id", 2},
       {"method", "ahp.subscribe"},
       {"params", {{"channel", std::string(kChannel)}, {"lastAccepted", 0}}}});
  fixture.transport.poll(fixture.now++);
  responses = parse_frames(stream->outbound);
  stream->outbound.clear();
  ASSERT_EQ(responses.size(), 1u);
  EXPECT_TRUE(responses.front().at("result").contains("catchUp"));

  // action accepted and broadcast back as ahp.message.
  stream->inbound += frame({{"jsonrpc", "2.0"},
                            {"id", 3},
                            {"method", "ahp.action"},
                            {"params",
                             {{"channel", std::string(kChannel)},
                              {"kind", "message.append"},
                              {"payload", {{"id", "m1"}, {"text", "hi"}}},
                              {"ordinal", 1},
                              {"baseSequence", 0},
                              {"traceId", "t-1"}}}});
  fixture.transport.poll(fixture.now++);
  responses = parse_frames(stream->outbound);
  stream->outbound.clear();
  // The accepted action is broadcast (ahp.message) and acknowledged
  // (result) on the same connection.
  ASSERT_EQ(responses.size(), 2u);
  const nlohmann::json *ack = nullptr;
  const nlohmann::json *broadcast = nullptr;
  for (const nlohmann::json &document : responses) {
    if (document.contains("result"))
      ack = &document;
    if (document.value("method", "") == "ahp.message")
      broadcast = &document;
  }
  ASSERT_TRUE(ack != nullptr && broadcast != nullptr);
  EXPECT_TRUE(ack->at("result").at("accepted").get<bool>());
  EXPECT_EQ(broadcast->at("params").at("type"), "ahp.action");

  // Duplicate ordinal resubmission is idempotent.
  stream->inbound += frame({{"jsonrpc", "2.0"},
                            {"id", 4},
                            {"method", "ahp.action"},
                            {"params",
                             {{"channel", std::string(kChannel)},
                              {"kind", "message.append"},
                              {"payload", {{"id", "m1"}, {"text", "hi"}}},
                              {"ordinal", 1},
                              {"baseSequence", 0},
                              {"traceId", "t-1"}}}});
  fixture.transport.poll(fixture.now++);
  responses = parse_frames(stream->outbound);
  stream->outbound.clear();
  bool duplicate_ack = false;
  for (const nlohmann::json &document : responses) {
    if (document.contains("result") &&
        document.at("result").value("duplicate", false))
      duplicate_ack = true;
  }
  EXPECT_TRUE(duplicate_ack);

  // goodbye tears the session down.
  stream->inbound += frame({{"jsonrpc", "2.0"},
                            {"method", "ahp.goodbye"},
                            {"params", nlohmann::json::object()}});
  fixture.transport.poll(fixture.now++);
  EXPECT_TRUE(fixture.core->peers().empty());
}

TEST(AhpTransportIpc, CorpusJsonRpcVocabulary) {
  const nlohmann::json corpus = load_corpus();
  for (const nlohmann::json &test_case : corpus.at("jsonrpc").at("documents")) {
    const std::string name = test_case.at("name");
    IpcFixture fixture;
    auto stream = std::make_shared<FakeStream>();
    fixture.listener->pending.push_back(stream);
    fixture.transport.poll(fixture.now++);

    const nlohmann::json &document = test_case.at("document");
    const bool is_initialize = name == "initialize-request";
    if (!is_initialize && document.is_object() &&
        document.value("method", "") != "ahp.initialize") {
      // Valid non-initialize requests run after a completed handshake.
      stream->inbound += frame(initialize_request(100, "corpus-peer"));
      fixture.transport.poll(fixture.now++);
      stream->outbound.clear();
    }
    stream->inbound += frame(document);
    fixture.transport.poll(fixture.now++);
    const auto responses = parse_frames(stream->outbound);

    const std::string expect = test_case.at("expect");
    if (expect == "valid") {
      if (name == "host-message-notification") {
        EXPECT_TRUE(responses.empty()) << name;
      } else {
        // A valid document is routed: a result (possibly an
        // application-level rejection such as a stale action) comes back,
        // never a JSON-RPC shape error.
        bool got_result = false;
        for (const nlohmann::json &document : responses) {
          ASSERT_FALSE(document.contains("error"))
              << name << ": " << document.dump();
          if (document.contains("result"))
            got_result = true;
        }
        EXPECT_TRUE(got_result) << name;
      }
    } else {
      ASSERT_EQ(responses.size(), 1u) << name;
      ASSERT_TRUE(responses.front().contains("error")) << name;
      const int code = responses.front().at("error").at("code").get<int>();
      const std::string tag = test_case.at("error");
      if (tag == "invalid-request")
        EXPECT_EQ(code, -32600) << name;
      else if (tag == "method-not-found")
        EXPECT_EQ(code, -32601) << name;
      else if (tag == "invalid-params")
        EXPECT_EQ(code, -32602) << name;
      else
        ADD_FAILURE() << name << ": unknown error tag " << tag;
    }
  }
}

TEST(AhpTransportIpc, CorruptPartialAndOversizedFrames) {
  IpcFixture fixture;
  auto stream = std::make_shared<FakeStream>();
  fixture.listener->pending.push_back(stream);
  fixture.transport.poll(fixture.now++);

  // Oversized declared length: connection closed, no response.
  auto big = std::make_shared<FakeStream>();
  fixture.listener->pending.push_back(big);
  fixture.transport.poll(fixture.now++);
  big->inbound = std::string("\xff\xff\xff\xff", 4);
  fixture.transport.poll(fixture.now++);
  EXPECT_EQ(fixture.transport.connection_count(), 1u)
      << "only the oversized connection drops";

  // Corrupt JSON inside a valid frame: error response, connection lives.
  stream->inbound += frame("__not json__");
  fixture.transport.poll(fixture.now++);
  const auto responses = parse_frames(stream->outbound);
  ASSERT_EQ(responses.size(), 1u);
  EXPECT_EQ(responses.front().at("error").at("code").get<int>(), -32600);
  EXPECT_EQ(fixture.transport.connection_count(), 1u);
}

TEST(AhpTransportIpc, ReconnectGraceAndExhaustion) {
  IpcFixture fixture;
  fixture.core->add_channel("ahp://session/s1/channel/other", 0,
                            ChannelReducer(transcript_reducer));
  auto stream = std::make_shared<FakeStream>();
  fixture.listener->pending.push_back(stream);
  fixture.transport.poll(fixture.now);
  stream->inbound += frame(initialize_request());
  fixture.transport.poll(fixture.now);
  stream->outbound.clear();

  // Transport loss inside the grace window keeps the session in grace.
  stream->eof = true;
  fixture.transport.poll(fixture.now);
  ASSERT_EQ(fixture.core->peers().size(), 1u);
  EXPECT_TRUE(fixture.core->peers().front().in_grace);

  // Reconnect inside grace rides the ordered reconnect path.
  auto back = std::make_shared<FakeStream>();
  fixture.listener->pending.push_back(back);
  fixture.transport.poll(fixture.now);
  back->inbound += frame(initialize_request(1, "canvas-1"));
  fixture.transport.poll(fixture.now);
  const auto responses = parse_frames(back->outbound);
  ASSERT_EQ(responses.size(), 1u);
  EXPECT_TRUE(responses.front().at("result").at("accepted").get<bool>());
  ASSERT_EQ(fixture.core->peers().size(), 1u);
  EXPECT_FALSE(fixture.core->peers().front().in_grace);

  // A second loss whose grace exhausts is swept through C1 teardown.
  back->eof = true;
  fixture.transport.poll(fixture.now);
  EXPECT_TRUE(fixture.core->peers().front().in_grace);
  const std::int64_t exhausted =
      fixture.now + fixture.core->peers().front().grace_deadline_ms + 1;
  fixture.transport.poll(exhausted + 60'000);
  EXPECT_TRUE(fixture.core->peers().empty());
}

TEST(AhpTransportIpc, RateAndConnectionBounds) {
  {
    // Default bound is 8 connections; the 9th waits in the listener.
    IpcFixture fixture;
    std::vector<std::shared_ptr<FakeStream>> streams;
    for (int index = 0; index < 9; ++index) {
      streams.push_back(std::make_shared<FakeStream>());
      fixture.listener->pending.push_back(streams.back());
    }
    fixture.transport.poll(fixture.now++);
    EXPECT_EQ(fixture.transport.connection_count(), 8u);
  }
  {
    IpcFixture fixture;
    auto stream = std::make_shared<FakeStream>();
    fixture.listener->pending.push_back(stream);
    fixture.transport.poll(fixture.now++);
    stream->inbound += frame(initialize_request());
    fixture.transport.poll(fixture.now++);
    stream->outbound.clear();
    // 65 requests inside the default 64/window: the connection is closed.
    for (int index = 0; index < 65; ++index)
      stream->inbound +=
          frame({{"jsonrpc", "2.0"},
                 {"id", 10 + index},
                 {"method", "ahp.unsubscribe"},
                 {"params", {{"channel", std::string(kChannel)}}}});
    fixture.transport.poll(fixture.now++);
    EXPECT_EQ(fixture.transport.connection_count(), 0u);
  }
}

// ---------------------------------------------------------------------------
// wss host row
// ---------------------------------------------------------------------------

struct WssFixture {
  WssFixture()
      : core(make_host_core(harness)),
        transport(*core, listener, tls, verifier,
                  "wss://canvas.example:9443/ahp") {}

  Harness harness;
  std::shared_ptr<AhpHostCore> core;
  std::shared_ptr<FakeListener> listener = [] {
    auto value = std::make_shared<FakeListener>();
    value->description = "wss://canvas.example:9443";
    return value;
  }();
  std::shared_ptr<FakeTls> tls = std::make_shared<FakeTls>();
  std::shared_ptr<TokenVerifier> verifier = std::make_shared<TokenVerifier>();
  AhpWssHostTransport transport;
  std::int64_t now = 1;
};

std::string upgrade_request(const std::string &token) {
  return "GET /ahp HTTP/1.1\r\nHost: canvas.example\r\nUpgrade: websocket\r\n"
         "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
         "Sec-WebSocket-Key: x3JJHMbDL1EzLkh9GBhXDw==\r\nAuthorization: "
         "Bearer " +
         token + "\r\n\r\n";
}

TEST(AhpTransportWss, RequiresTlsAndAuthenticator) {
  Harness harness;
  auto core = make_host_core(harness);
  auto listener = std::make_shared<FakeListener>();
  EXPECT_THROW(AhpWssHostTransport(*core, listener, nullptr,
                                   std::make_shared<TokenVerifier>(),
                                   "wss://canvas.example:9443/ahp"),
               AhpTransportError);
  EXPECT_THROW(AhpWssHostTransport(*core, listener, std::make_shared<FakeTls>(),
                                   nullptr, "wss://canvas.example:9443/ahp"),
               AhpTransportError);
}

TEST(AhpTransportWss, PlaintextAndAuthFailureBeforeNegotiation) {
  WssFixture fixture;
  auto plain = std::make_shared<FakeStream>();
  plain->tls = false;
  plain->inbound = upgrade_request("opaque-ahp-token");
  fixture.listener->pending.push_back(plain);
  fixture.transport.poll(fixture.now++);
  EXPECT_TRUE(plain->closed);
  EXPECT_TRUE(plain->outbound.empty());
  EXPECT_EQ(fixture.transport.connection_count(), 0u);

  auto wrong = std::make_shared<FakeStream>();
  wrong->inbound = upgrade_request("wrong-token");
  fixture.listener->pending.push_back(wrong);
  fixture.transport.poll(fixture.now++);
  EXPECT_NE(wrong->outbound.find("401"), std::string::npos);
  EXPECT_EQ(fixture.transport.connection_count(), 0u);
  EXPECT_TRUE(fixture.core->peers().empty())
      << "no negotiation state before authentication";
}

TEST(AhpTransportWss, UpgradeInitializeAndOriginDisplay) {
  WssFixture fixture;
  auto stream = std::make_shared<FakeStream>();
  stream->description = "203.0.113.9:51000";
  stream->inbound = upgrade_request("opaque-ahp-token");
  fixture.listener->pending.push_back(stream);
  fixture.transport.poll(fixture.now++);
  ASSERT_EQ(fixture.transport.connection_count(), 1u);
  EXPECT_NE(stream->outbound.find("101"), std::string::npos);
  EXPECT_NE(stream->outbound.find("HSmrc0sMlYUkAGmm5OPpG2HaGWk="),
            std::string::npos);

  AhpWsCodec client_side(AhpWsRole::Client, 65536, 65536);
  stream->inbound = client_side.encode_text(initialize_request().dump());
  fixture.transport.poll(fixture.now++);
  const std::size_t frames_begin = stream->outbound.find("\r\n\r\n");
  ASSERT_NE(frames_begin, std::string::npos);
  const auto events =
      client_side.feed(stream->outbound.substr(frames_begin + 4));
  ASSERT_FALSE(events.empty());
  const nlohmann::json response = nlohmann::json::parse(events.front().payload);
  EXPECT_TRUE(response.at("result").at("accepted").get<bool>());

  const auto views = fixture.transport.connections();
  ASSERT_EQ(views.size(), 1u);
  EXPECT_EQ(views.front().client_id, "canvas-1");
  EXPECT_EQ(views.front().identity_name, "remote-canvas");
  EXPECT_NE(views.front().origin.find("canvas.example"), std::string::npos);
  EXPECT_NE(views.front().origin.find("203.0.113.9"), std::string::npos);
  // Secrets never in the operator-visible projection.
  EXPECT_EQ(views.front().to_json().dump().find("opaque-ahp-token"),
            std::string::npos);

  // Socket close → reconnect grace, then the C1 teardown path.
  stream->eof = true;
  fixture.transport.poll(fixture.now++);
  ASSERT_EQ(fixture.core->peers().size(), 1u);
  EXPECT_TRUE(fixture.core->peers().front().in_grace);
}

// ---------------------------------------------------------------------------
// Full loopback: IPC and wss client rows against their host rows
// ---------------------------------------------------------------------------

class PairConnector final : public AhpStreamConnector {
public:
  // Wires a fresh client stream to a server stream enqueued on the
  // listener; `pump` runs after every client write.
  PairConnector(FakeListener &listener, std::function<void()> pump)
      : listener_(listener), pump_(std::move(pump)) {}

  std::shared_ptr<AhpByteStream> connect(std::string_view,
                                         std::uint16_t) override {
    return open();
  }
  std::shared_ptr<AhpByteStream> connect_local(std::string_view) override {
    return open();
  }

  std::shared_ptr<FakeStream> last_client;
  std::shared_ptr<FakeStream> last_server;

private:
  std::shared_ptr<FakeStream> open() {
    auto client = std::make_shared<FakeStream>();
    auto server = std::make_shared<FakeStream>();
    client->after_write = [this, client, server] {
      server->inbound += client->outbound;
      client->outbound.clear();
      pump_();
      client->inbound += server->outbound;
      server->outbound.clear();
    };
    server->description = "loopback-peer";
    last_client = client;
    last_server = server;
    listener_.pending.push_back(server);
    return client;
  }

  FakeListener &listener_;
  std::function<void()> pump_;
};

TEST(AhpTransportLoopback, IpcClientHostRoundTrip) {
  Harness harness;
  auto host_core = make_host_core(harness);
  auto client_core = make_client_core(harness, "canvas-1");
  auto listener = std::make_shared<FakeListener>();
  auto peer_check = std::make_shared<SameUserCheck>();
  AhpIpcHostTransport host_transport(*host_core, listener, peer_check,
                                     "same-user");
  std::int64_t now = 1;
  auto connector = std::make_shared<PairConnector>(
      *listener, [&] { host_transport.poll(++now); });
  AhpIpcClientTransport client(*client_core, "unix:/run/user/1000/avui.sock",
                               connector, {});
  client.begin_open("t-open");
  ASSERT_TRUE(pump_until_open(client, host_transport, now));
  ASSERT_TRUE(client.open_result().has_value());
  EXPECT_TRUE(client.open_result()->accepted);
  EXPECT_EQ(client.open_result()->negotiated_version->to_string(), "0.8.0");
  ASSERT_EQ(client.open_result()->channels.size(), 1u);
  EXPECT_TRUE(client.open_result()->channels.front().attached);

  // Subscribe: snapshot catch-up arrives as a response; the channel attaches.
  client.wire().handle(nlohmann::json::object(), "t-none"); // no-op guard
  // propose an optimistic action; the host accepts and broadcasts it back
  ASSERT_TRUE(client.propose(std::string(kChannel), "message.append",
                             {{"id", "m1"}, {"text", "hello"}}, "t-a1"));
  host_transport.poll(++now);
  client.poll();
  host_transport.poll(++now);
  client.poll();
  const nlohmann::json *state = client_core->channel_state(kChannel);
  ASSERT_TRUE(state != nullptr);
  ASSERT_EQ(state->at("messages").size(), 1u);
  EXPECT_EQ(state->at("messages").front().at("text"), "hello");
  // Authoritative acceptance clears the provisional marking.
  EXPECT_FALSE(client_core->is_provisional(kChannel, 1));

  // Clean shutdown: goodbye → host session teardown, no leak.
  client.close("test done");
  host_transport.poll(++now);
  EXPECT_TRUE(host_core->peers().empty());
}

TEST(AhpTransportLoopback, WssClientHostRoundTrip) {
  Harness harness;
  auto host_core = make_host_core(harness);
  auto client_core = make_client_core(harness, "canvas-9");
  auto listener = std::make_shared<FakeListener>();
  auto tls = std::make_shared<FakeTls>();
  auto verifier = std::make_shared<TokenVerifier>();
  AhpWssHostTransport host_transport(*host_core, listener, tls, verifier,
                                     "wss://canvas.example:9443/ahp");
  std::int64_t now = 1;
  auto connector = std::make_shared<PairConnector>(
      *listener, [&] { host_transport.poll(++now); });
  AhpWssClientTransport client(*client_core, "wss://canvas.example:9443/ahp",
                               connector, tls,
                               std::make_shared<TokenCredentials>(), {});
  client.begin_open("t-open");
  ASSERT_TRUE(pump_until_open(client, host_transport, now));
  ASSERT_TRUE(client.open_result().has_value());
  EXPECT_TRUE(client.open_result()->accepted);

  ASSERT_TRUE(client.propose(std::string(kChannel), "message.append",
                             {{"id", "m7"}, {"text", "wire"}}, "t-a7"));
  host_transport.poll(++now);
  client.poll();
  host_transport.poll(++now);
  client.poll();
  const nlohmann::json *state = client_core->channel_state(kChannel);
  ASSERT_TRUE(state != nullptr);
  ASSERT_EQ(state->at("messages").size(), 1u);
  EXPECT_EQ(state->at("messages").front().at("id"), "m7");

  client.close("test done");
  host_transport.poll(++now);
  EXPECT_TRUE(host_core->peers().empty());
}

TEST(AhpTransportClient, WssSchemeAndTlsMandatory) {
  Harness harness;
  auto client_core = make_client_core(harness, "canvas-2");
  auto listener = std::make_shared<FakeListener>();
  auto connector = std::make_shared<PairConnector>(*listener, [] {});
  EXPECT_THROW(AhpWssClientTransport(*client_core, "ws://plain.example/ahp",
                                     connector, std::make_shared<FakeTls>(),
                                     std::make_shared<TokenCredentials>(), {}),
               AhpTransportError);
  EXPECT_THROW(AhpWssClientTransport(*client_core, "wss://ok.example/ahp",
                                     nullptr, std::make_shared<FakeTls>(),
                                     std::make_shared<TokenCredentials>(), {}),
               AhpTransportError);
}

} // namespace
} // namespace avui::ahp::test

// The avui-host server over a scripted channel with the real control-plane
// dispatcher — AVUI-ABI-015/016, AVUI-RUN-020/023/024, AVUI-CTL-011.
#include <gtest/gtest.h>

#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/host/server.hpp>

#include "host/host_test_fixture.hpp"

namespace {

namespace host = avui::host;
namespace control = avui::control;
using avui::IpcDecodeError;
using avui::IpcErrorCode;
using avui::IpcFrame;
using avui::IpcMessageType;

class ScriptedHostChannel final : public host::HostServerChannel {
public:
  void set_callbacks(host::HostServerChannelCallbacks callbacks) override {
    callbacks_ = std::move(callbacks);
  }
  void start() override { started = true; }
  avui::IpcEnqueueResult send(IpcFrame frame) override {
    if (refuse_sends) {
      return avui::IpcEnqueueResult::Backpressure;
    }
    sent.push_back(std::move(frame));
    return avui::IpcEnqueueResult::Accepted;
  }
  void close() noexcept override { closed = true; }

  void deliver(IpcFrame frame) { callbacks_.on_frame(std::move(frame)); }
  void deliver_error(IpcDecodeError error) {
    callbacks_.on_decode_error(error);
  }
  void eof() { callbacks_.on_closed(); }

  std::vector<IpcFrame> sent;
  bool started = false;
  bool closed = false;
  bool refuse_sends = false;

private:
  host::HostServerChannelCallbacks callbacks_;
};

control::ControlEnvelope make_envelope(std::string id,
                                       std::string method = "inspect",
                                       std::string target = "avui://app/demo") {
  // The wire envelope carries a placeholder token for session-scoped
  // methods (the envelope codec requires the field); the server rebinds
  // session identity and the real capability token before dispatch.
  return control::ControlEnvelope::from_json(
      {{"envelope", "avui.control/v1"},
       {"id", id},
       {"method", std::move(method)},
       {"target", std::move(target)},
       {"arguments", nlohmann::json::object()},
       {"traceId", "trace-" + id},
       {"capabilityToken", "host-session"}});
}

IpcFrame hello_frame(std::string peer_id = "go-client",
                     std::string protocol = "1.0",
                     std::vector<std::string> capabilities = {},
                     avui::IpcPeerRole role = avui::IpcPeerRole::HostClient) {
  avui::IpcHello hello;
  hello.role = role;
  hello.peer_id = std::move(peer_id);
  hello.pid = 4321;
  if (!avui::ipc_protocol_version_from_string(protocol, hello.protocol)) {
    throw std::runtime_error("bad test protocol string");
  }
  hello.capabilities = std::move(capabilities);
  hello.capabilities.emplace_back("codec:json");
  IpcFrame frame;
  frame.type = IpcMessageType::Hello;
  frame.payload = avui::encode_ipc_json(avui::ipc_hello_to_json(hello));
  return frame;
}

struct HostServerFixture {
  avui::host::test::HostControlStack stack;
  ScriptedHostChannel *channel = nullptr;
  std::vector<std::string> shutdowns;
  std::vector<nlohmann::json> events;
  std::unique_ptr<host::HostServer> server;

  void attach(host::HostServerConfig config = {}) {
    if (config.app_address.empty()) {
      config.app_address = "avui://app/demo";
    }
    if (config.run_id.empty()) {
      config.run_id = "run-1";
    }
    host::HostServerCallbacks callbacks;
    callbacks.on_shutdown = [this](const std::string &reason) {
      shutdowns.push_back(reason);
    };
    callbacks.on_event = [this](nlohmann::json payload) {
      events.push_back(std::move(payload));
    };
    server = std::make_unique<host::HostServer>(
        stack.application.queue(), stack.application.scheduler(), stack.clock,
        *stack.dispatcher, std::move(config), std::move(callbacks),
        &stack.sessions);
    auto scripted = std::make_unique<ScriptedHostChannel>();
    channel = scripted.get();
    server->attach(std::move(scripted));
  }

  void ready(std::vector<std::string> capabilities =
                 host::host_all_grant_capabilities()) {
    channel->deliver(hello_frame("go-client", "1.0", std::move(capabilities)));
    ASSERT_EQ(server->state(), host::HostServerState::Ready);
  }

  void advance(std::int64_t ms) {
    stack.clock.advance_ms(ms);
    stack.pump();
  }

  const IpcFrame &last_frame() const { return channel->sent.back(); }

  host::HostOperationResult deliver_op(control::ControlEnvelope envelope) {
    IpcFrame frame;
    frame.type = IpcMessageType::HostOp;
    frame.payload = host::encode_host_op_request(envelope);
    channel->deliver(std::move(frame));
    stack.pump();
    return last_outcome();
  }

  host::HostOperationResult last_outcome() const {
    const IpcFrame &frame = last_frame();
    EXPECT_EQ(frame.type, IpcMessageType::HostOp);
    return host::decode_host_op_outcome(frame.payload);
  }
};

TEST(HostServerTest, HandshakeNegotiatesAndBindsTheSession) {
  HostServerFixture fixture;
  fixture.attach();
  ASSERT_EQ(fixture.server->state(), host::HostServerState::AwaitingHello);
  fixture.ready();
  const avui::IpcWelcome welcome = avui::ipc_welcome_from_json(
      avui::decode_ipc_json(fixture.channel->sent.back().payload));
  EXPECT_EQ(welcome.protocol, (avui::IpcProtocolVersion{1, 0}));
  EXPECT_EQ(welcome.codec, avui::IpcPayloadCodec::Json);
  EXPECT_EQ(welcome.run_id, "run-1");
  // Client/application/session identity: the server owns a real control
  // session for the connection (AVUI-CTL-011).
  ASSERT_TRUE(fixture.server->session_id().has_value());
  EXPECT_EQ(*fixture.server->session_id(), "host-go-client");
  const auto record = fixture.stack.sessions.find("host-go-client");
  ASSERT_TRUE(record.has_value());
  EXPECT_EQ(record->state, control::SessionState::Active);
  EXPECT_EQ(record->adapter, control::SessionAdapter::Host);
  EXPECT_EQ(record->identity.name, "go-client");
  EXPECT_EQ(record->identity.transport, "host");
  EXPECT_FALSE(record->grants.empty());
}

TEST(HostServerTest, MajorVersionMismatchIsRejected) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.channel->deliver(hello_frame("stale", "2.0"));
  ASSERT_EQ(fixture.server->state(), host::HostServerState::Closed);
  ASSERT_FALSE(fixture.channel->sent.empty());
  EXPECT_EQ(fixture.last_frame().type, IpcMessageType::Error);
  EXPECT_TRUE(fixture.channel->closed);
  ASSERT_EQ(fixture.shutdowns.size(), 1u);
}

TEST(HostServerTest, ForeignRoleIsRejected) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.channel->deliver(
      hello_frame("worker", "1.0", {}, avui::IpcPeerRole::ViewWorker));
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
  EXPECT_EQ(fixture.last_frame().type, IpcMessageType::Error);
  ASSERT_EQ(fixture.shutdowns.size(), 1u);
}

TEST(HostServerTest, MissingHelloAndMalformedHelloTearDown) {
  {
    HostServerFixture fixture;
    fixture.attach();
    fixture.channel->deliver(
        IpcFrame{0, IpcMessageType::Ping, std::vector<std::uint8_t>{}});
    EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
    EXPECT_EQ(fixture.last_frame().type, IpcMessageType::Error);
  }
  {
    HostServerFixture fixture;
    fixture.attach();
    fixture.channel->deliver(
        IpcFrame{0, IpcMessageType::Hello, {'n', 'o', 'p', 'e'}});
    EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
    EXPECT_EQ(fixture.server->counters().malformed_frames, 1u);
  }
}

TEST(HostServerTest, HandshakeTimeoutTearsDown) {
  HostServerFixture fixture;
  host::HostServerConfig config;
  config.handshake_timeout_ms = 100;
  fixture.attach(config);
  fixture.advance(100);
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
  ASSERT_EQ(fixture.shutdowns.size(), 1u);
}

TEST(HostServerTest, HostOpRoundTripThroughRealDispatcher) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  const host::HostOperationResult outcome =
      fixture.deliver_op(make_envelope("op-1"));
  ASSERT_TRUE(outcome.ok());
  EXPECT_EQ(outcome.id, "op-1");
  EXPECT_EQ(outcome.trace_id, "trace-op-1");
  EXPECT_EQ(outcome.result->at("class"), "app");
  EXPECT_EQ(fixture.server->counters().operations_completed, 1u);
}

TEST(HostServerTest, CapabilityChecksBindTheWireSession) {
  HostServerFixture fixture;
  fixture.attach();
  // The client asks for no grants: read operations on widget state are
  // denied by the ordinary capability checks (AVUI-CTL-011).
  fixture.ready({});
  const host::HostOperationResult denied = fixture.deliver_op(make_envelope(
      "op-denied", "get", "avui://app/demo/view/main/widget/root"));
  ASSERT_FALSE(denied.ok());
  EXPECT_EQ(denied.error->code, "capability.denied");

  // A client cannot self-assert authority: even an envelope carrying a
  // forged session/token is rebound server-side.
  control::ControlEnvelope forged = make_envelope(
      "op-forged", "get", "avui://app/demo/view/main/widget/root");
  forged.session_id = "internal";
  forged.capability_token = "internal";
  const host::HostOperationResult rebound = fixture.deliver_op(forged);
  ASSERT_FALSE(rebound.ok());
  EXPECT_EQ(rebound.error->code, "capability.denied");
}

TEST(HostServerTest, GrantedCapabilitiesPermitReads) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready({"grant:tree.read", "grant:state.read"});
  const host::HostOperationResult outcome = fixture.deliver_op(
      make_envelope("op-read", "get", "avui://app/demo/view/main/widget/root"));
  ASSERT_TRUE(outcome.ok());
  EXPECT_EQ(outcome.result->at("class"), "widget");
}

TEST(HostServerTest, MalformedHostOpIsCountedAndAnswered) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  fixture.channel->deliver(IpcFrame{0, IpcMessageType::HostOp, {'{', '1'}});
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Ready);
  EXPECT_EQ(fixture.last_frame().type, IpcMessageType::Error);
  EXPECT_EQ(fixture.server->counters().malformed_frames, 1u);
  // The connection is still usable.
  const host::HostOperationResult outcome =
      fixture.deliver_op(make_envelope("after"));
  EXPECT_TRUE(outcome.ok());
}

TEST(HostServerTest, FatalFramingErrorShutsDown) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  fixture.channel->deliver_error({IpcErrorCode::OversizeFrame, true});
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
  ASSERT_EQ(fixture.shutdowns.size(), 1u);
  EXPECT_FALSE(fixture.stack.sessions.find("host-go-client").has_value());
}

TEST(HostServerTest, TransportClosureRequestsShutdownWithinGracePath) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  fixture.channel->eof();
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
  ASSERT_EQ(fixture.shutdowns.size(), 1u);
  EXPECT_EQ(fixture.shutdowns[0], "transport closed");
  EXPECT_FALSE(fixture.stack.sessions.find("host-go-client").has_value());
}

TEST(HostServerTest, ServerHeartbeatDetectsDeadClient) {
  HostServerFixture fixture;
  host::HostServerConfig config;
  config.heartbeat_period_ms = 50;
  config.missed_heartbeat_limit = 2;
  fixture.attach(config);
  fixture.ready();
  fixture.advance(50); // server ping 1
  bool found_ping = false;
  for (const IpcFrame &frame : fixture.channel->sent) {
    if (frame.type == IpcMessageType::Ping) {
      found_ping = true;
    }
  }
  EXPECT_TRUE(found_ping);
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Ready);
  fixture.advance(50); // miss 1
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Ready);
  fixture.advance(50); // miss 2 -> client is dead
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
  ASSERT_EQ(fixture.shutdowns.size(), 1u);
  EXPECT_NE(fixture.shutdowns[0].find("heartbeat"), std::string::npos);
}

TEST(HostServerTest, ServerAnswersClientPings) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  fixture.channel->deliver(
      host::make_host_heartbeat_frame(IpcMessageType::Ping, 9, 0));
  ASSERT_EQ(fixture.last_frame().type, IpcMessageType::Pong);
  EXPECT_EQ(host::decode_host_heartbeat_nonce(fixture.last_frame()), 9u);
}

TEST(HostServerTest, UnexpectedFramesAreCountedAndAnswered) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  fixture.channel->deliver(
      IpcFrame{0, IpcMessageType::VmFull, std::vector<std::uint8_t>{}});
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Ready);
  EXPECT_EQ(fixture.last_frame().type, IpcMessageType::Error);
  EXPECT_EQ(fixture.server->counters().malformed_frames, 1u);
}

TEST(HostServerTest, EventsFlowBothDirections) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  IpcFrame event;
  event.type = IpcMessageType::Event;
  event.payload = avui::encode_ipc_json({{"$schema", "avui.ipc.event/v1"},
                                         {"channel", "input"},
                                         {"record", {{"key", "q"}}}});
  fixture.channel->deliver(std::move(event));
  ASSERT_EQ(fixture.events.size(), 1u);
  EXPECT_EQ(fixture.events[0].at("channel"), "input");

  ASSERT_TRUE(fixture.server->send_event({{"$schema", "avui.ipc.event/v1"},
                                          {"channel", "display"},
                                          {"record", {{"frame", 7}}}}));
  EXPECT_EQ(fixture.last_frame().type, IpcMessageType::Event);
}

TEST(HostServerTest, OutstandingSaturationYieldsStructuredFailure) {
  HostServerFixture fixture;
  host::HostServerConfig config;
  config.max_outstanding_operations = 1;
  fixture.attach(config);
  fixture.ready();
  // Park a slow command so the first operation stays outstanding.
  ASSERT_TRUE(fixture.stack.commands.register_command(
      "app.slow", "Slow",
      {avui::commands::ArgField{"value", avui::commands::ArgKind::Integer,
                                true}},
      avui::commands::CommandExposure::safe()));
  fixture.stack.commands.add_handler(
      "app.slow", avui::commands::HandlerTier::Application, "", {},
      [](const avui::commands::CommandContext &) {
        return avui::commands::CommandResult::pending();
      });
  control::ControlEnvelope slow = make_envelope(
      "slow", "command.invoke", "avui://app/demo/command/app.slow");
  slow.arguments = {{"value", 1}};
  IpcFrame first;
  first.type = IpcMessageType::HostOp;
  first.payload = host::encode_host_op_request(slow);
  fixture.channel->deliver(std::move(first));
  fixture.stack.pump();
  EXPECT_EQ(fixture.server->counters().operations_submitted, 1u);

  const host::HostOperationResult saturated =
      fixture.deliver_op(make_envelope("second"));
  ASSERT_FALSE(saturated.ok());
  EXPECT_EQ(saturated.id, "second");
  EXPECT_EQ(saturated.error->code, "operation.timeout");
  EXPECT_TRUE(saturated.error->retryable);
}

TEST(HostServerTest, CloseDisconnectsTheSessionWithoutShutdownCallback) {
  HostServerFixture fixture;
  fixture.attach();
  fixture.ready();
  fixture.server->close("local shutdown");
  EXPECT_EQ(fixture.server->state(), host::HostServerState::Closed);
  EXPECT_TRUE(fixture.channel->closed);
  EXPECT_TRUE(fixture.shutdowns.empty());
  EXPECT_FALSE(fixture.stack.sessions.find("host-go-client").has_value());
}

TEST(HostServerTest, ServesExactlyOneConnection) {
  HostServerFixture fixture;
  fixture.attach();
  EXPECT_THROW(fixture.server->attach(std::make_unique<ScriptedHostChannel>()),
               host::HostServerError);
}

} // namespace

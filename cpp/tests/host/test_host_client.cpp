// Embedding-side host client over a scripted transport — AVUI-ABI-015/016,
// AVUI-RUN-020/022/023/024.
#include <gtest/gtest.h>

#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/host/client.hpp>

namespace {

namespace host = avui::host;
namespace control = avui::control;
using avui::IpcDecodeError;
using avui::IpcErrorCode;
using avui::IpcFrame;
using avui::IpcMessageType;

class ScriptedHostTransport final : public host::HostTransport {
public:
  explicit ScriptedHostTransport(host::HostTransportCallbacks callbacks)
      : callbacks_(std::move(callbacks)) {}

  std::int64_t pid() const noexcept override { return 4242; }
  avui::IpcEnqueueResult send(IpcFrame frame) override {
    if (refuse_sends) {
      return avui::IpcEnqueueResult::Backpressure;
    }
    sent.push_back(std::move(frame));
    return avui::IpcEnqueueResult::Accepted;
  }
  void close_channel() noexcept override { channel_closed = true; }
  void request_terminate() noexcept override { terminated = true; }
  void force_kill() noexcept override { killed = true; }

  void deliver(IpcFrame frame) { callbacks_.on_frame(std::move(frame)); }
  void deliver_error(IpcDecodeError error) {
    callbacks_.on_decode_error(error);
  }
  void exit(host::HostClientExit exit) { callbacks_.on_exit(exit); }

  std::vector<IpcFrame> sent;
  bool refuse_sends = false;
  bool channel_closed = false;
  bool terminated = false;
  bool killed = false;

private:
  host::HostTransportCallbacks callbacks_;
};

control::ControlEnvelope make_envelope(std::string id) {
  return control::ControlEnvelope::from_json(
      {{"envelope", "avui.control/v1"},
       {"id", id},
       {"method", "inspect"},
       {"target", "avui://app/demo"},
       {"arguments", nlohmann::json::object()},
       {"traceId", "trace-" + id}});
}

struct HostClientFixture {
  avui::Queue queue;
  avui::VirtualClock clock;
  avui::Scheduler scheduler{clock, queue};
  ScriptedHostTransport *transport = nullptr;
  std::unique_ptr<host::HostClient> client;
  std::vector<std::pair<host::HostClientState, std::string>> states;

  void start(host::HostClientConfig config = {}) {
    client = std::make_unique<host::HostClient>(
        queue, scheduler, clock, std::move(config),
        [this](const host::HostClientConfig &,
               host::HostTransportCallbacks callbacks) {
          auto scripted =
              std::make_unique<ScriptedHostTransport>(std::move(callbacks));
          transport = scripted.get();
          return scripted;
        });
    client->set_state_callback(
        [this](host::HostClientState state, const std::string &reason) {
          states.emplace_back(state, reason);
        });
    client->start();
  }

  void negotiate(const std::vector<std::string> &capabilities = {}) {
    ASSERT_NE(transport, nullptr);
    ASSERT_FALSE(transport->sent.empty());
    ASSERT_EQ(transport->sent.front().type, IpcMessageType::Hello);
    const avui::IpcHello hello = avui::ipc_hello_from_json(
        avui::decode_ipc_json(transport->sent.front().payload));
    avui::IpcHandshakeConfig handshake;
    handshake.run_id = "run-1";
    handshake.theme_digest = "none";
    handshake.capabilities = capabilities;
    const avui::IpcWelcome welcome =
        avui::negotiate_ipc_hello(hello, handshake);
    IpcFrame frame;
    frame.type = IpcMessageType::Welcome;
    frame.payload = avui::encode_ipc_json(avui::ipc_welcome_to_json(welcome));
    transport->deliver(std::move(frame));
  }

  void start_ready(const std::vector<std::string> &capabilities = {}) {
    start();
    negotiate(capabilities);
    ASSERT_EQ(client->state(), host::HostClientState::Ready);
  }

  void advance(std::int64_t ms) {
    clock.advance_ms(ms);
    scheduler.run_due();
    queue.drain(4096);
  }

  void drain() { queue.drain(4096); }

  static host::HostOperationResult make_outcome(const std::string &id,
                                                nlohmann::json result) {
    host::HostOperationResult outcome;
    outcome.id = id;
    outcome.trace_id = "trace-" + id;
    outcome.result = std::move(result);
    return outcome;
  }

  void deliver_outcome(const host::HostOperationResult &outcome) {
    IpcFrame frame;
    frame.type = IpcMessageType::HostOp;
    const std::string document = outcome.to_json().dump();
    frame.payload.assign(document.begin(), document.end());
    transport->deliver(std::move(frame));
  }
};

TEST(HostClientTest, HandshakeNegotiatesBeforeAnyOperation) {
  HostClientFixture fixture;
  fixture.start_ready(host::host_all_grant_capabilities());
  EXPECT_EQ(fixture.client->welcome()->run_id, "run-1");
  EXPECT_EQ(fixture.client->welcome()->codec, avui::IpcPayloadCodec::Json);
  EXPECT_EQ(fixture.states.back().first, host::HostClientState::Ready);
}

TEST(HostClientTest, OperationRoundTripCarriesVerbatimEnvelope) {
  HostClientFixture fixture;
  fixture.start_ready();
  std::vector<host::HostOperationResult> outcomes;
  ASSERT_TRUE(fixture.client->submit(
      make_envelope("op-1"), [&outcomes](host::HostOperationResult outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  ASSERT_EQ(fixture.transport->sent.size(), 2u); // HELLO, then HOST_OP
  const IpcFrame &request = fixture.transport->sent.back();
  ASSERT_EQ(request.type, IpcMessageType::HostOp);
  // The payload is the Schema 11.1 envelope document verbatim.
  EXPECT_EQ(control::decode_control_envelope(
                std::string_view(
                    reinterpret_cast<const char *>(request.payload.data()),
                    request.payload.size()))
                .to_json(),
            make_envelope("op-1").to_json());

  fixture.deliver_outcome(fixture.make_outcome("op-1", {{"class", "app"}}));
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].ok());
  EXPECT_EQ(outcomes[0].result->at("class"), "app");
  EXPECT_EQ(fixture.client->counters().operations_completed, 1u);
  EXPECT_EQ(fixture.client->outstanding_operations(), 0u);
}

TEST(HostClientTest, SubmitBeforeReadyIsBackpressure) {
  HostClientFixture fixture;
  fixture.start();
  std::size_t completions = 0;
  EXPECT_FALSE(fixture.client->submit(
      make_envelope("early"),
      [&completions](host::HostOperationResult) { ++completions; }));
  EXPECT_EQ(completions, 0u);
  EXPECT_EQ(fixture.client->counters().operations_rejected, 1u);
}

TEST(HostClientTest, OutstandingBoundAppliesBackpressure) {
  HostClientFixture fixture;
  host::HostClientConfig config;
  config.max_outstanding_operations = 2;
  fixture.start(config);
  fixture.negotiate();
  EXPECT_TRUE(fixture.client->submit(make_envelope("a"), [](auto) {}));
  EXPECT_TRUE(fixture.client->submit(make_envelope("b"), [](auto) {}));
  EXPECT_FALSE(fixture.client->submit(make_envelope("c"), [](auto) {}));
  // Duplicate ids are rejected while outstanding.
  EXPECT_FALSE(fixture.client->submit(make_envelope("a"), [](auto) {}));
}

TEST(HostClientTest, WatchStreamAndConsentOutcomesAreNonTerminal) {
  HostClientFixture fixture;
  fixture.start_ready();
  std::vector<host::HostOperationResult> outcomes;
  ASSERT_TRUE(fixture.client->submit(
      make_envelope("watch-1"), [&outcomes](host::HostOperationResult out) {
        outcomes.push_back(std::move(out));
      }));
  fixture.deliver_outcome(fixture.make_outcome(
      "watch-1", {{"subscriptionId", "sub-1"}, {"kind", "snapshot"}}));
  fixture.deliver_outcome(fixture.make_outcome(
      "watch-1", {{"subscriptionId", "sub-1"}, {"kind", "renewed"}}));
  ASSERT_EQ(outcomes.size(), 2u);
  EXPECT_EQ(fixture.client->outstanding_operations(), 1u);
  host::HostOperationResult terminal;
  terminal.id = "watch-1";
  terminal.trace_id = "trace-watch-1";
  terminal.error = host::HostOperationError{"operation.cancelled", "runtime",
                                            false, "cancelled", std::nullopt};
  fixture.deliver_outcome(terminal);
  ASSERT_EQ(outcomes.size(), 3u);
  EXPECT_EQ(fixture.client->outstanding_operations(), 0u);
}

TEST(HostClientTest, MalformedAndStrayOutcomesAreCountedNotApplied) {
  HostClientFixture fixture;
  fixture.start_ready();
  std::vector<host::HostOperationResult> outcomes;
  ASSERT_TRUE(fixture.client->submit(
      make_envelope("op-1"), [&outcomes](host::HostOperationResult out) {
        outcomes.push_back(std::move(out));
      }));
  // Garbage payload.
  fixture.transport->deliver(IpcFrame{0, IpcMessageType::HostOp, {'{', '1'}});
  // Well-formed but unknown id.
  fixture.deliver_outcome(fixture.make_outcome("op-zzz", {{"class", "app"}}));
  EXPECT_TRUE(outcomes.empty());
  EXPECT_EQ(fixture.client->counters().malformed_frames, 2u);
  EXPECT_EQ(fixture.client->state(), host::HostClientState::Ready);
  EXPECT_EQ(fixture.client->outstanding_operations(), 1u);
}

TEST(HostClientTest, HandshakeRejectionLosesTheSession) {
  HostClientFixture fixture;
  fixture.start();
  IpcFrame error;
  error.type = IpcMessageType::Error;
  error.payload = avui::encode_ipc_json({{"$schema", "avui.ipc.error/v1"},
                                         {"source", "host"},
                                         {"kind", "handshake"},
                                         {"message", "major mismatch"},
                                         {"traceback_digest", nullptr},
                                         {"fatal", true}});
  fixture.transport->deliver(std::move(error));
  ASSERT_EQ(fixture.client->state(), host::HostClientState::Lost);
  EXPECT_TRUE(fixture.transport->killed);

  // Subsequent operations receive the structured host.lost error
  // (category=io) asynchronously (AVUI-ABI-016).
  std::vector<host::HostOperationResult> outcomes;
  EXPECT_TRUE(fixture.client->submit(
      make_envelope("after-loss"), [&outcomes](host::HostOperationResult out) {
        outcomes.push_back(std::move(out));
      }));
  fixture.drain();
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code, "host.lost");
  EXPECT_EQ(outcomes[0].error->category, "io");
  EXPECT_FALSE(outcomes[0].error->retryable);
}

TEST(HostClientTest, HandshakeTimeoutLosesTheSession) {
  HostClientFixture fixture;
  host::HostClientConfig config;
  config.handshake_timeout_ms = 100;
  fixture.start(config);
  fixture.advance(100);
  EXPECT_EQ(fixture.client->state(), host::HostClientState::Lost);
  EXPECT_TRUE(fixture.transport->killed);
}

TEST(HostClientTest, HeartbeatLossFansOutHostLostToOutstanding) {
  HostClientFixture fixture;
  host::HostClientConfig config;
  config.heartbeat_period_ms = 50;
  config.missed_heartbeat_limit = 2;
  fixture.start(config);
  fixture.negotiate();
  std::vector<host::HostOperationResult> outcomes;
  ASSERT_TRUE(fixture.client->submit(
      make_envelope("pending-1"), [&outcomes](host::HostOperationResult out) {
        outcomes.push_back(std::move(out));
      }));

  fixture.advance(50); // first ping
  ASSERT_EQ(fixture.client->state(), host::HostClientState::Ready);
  // Answer the first ping: find the PING frame and PONG it.
  const IpcFrame *ping = nullptr;
  for (const IpcFrame &frame : fixture.transport->sent) {
    if (frame.type == IpcMessageType::Ping) {
      ping = &frame;
    }
  }
  ASSERT_NE(ping, nullptr);
  const std::uint64_t nonce = host::decode_host_heartbeat_nonce(*ping);
  fixture.transport->deliver(host::make_host_heartbeat_frame(
      IpcMessageType::Pong, nonce, fixture.clock.now_ms()));
  fixture.advance(50); // second ping
  EXPECT_EQ(fixture.client->state(), host::HostClientState::Ready);
  fixture.advance(50); // missed
  EXPECT_EQ(fixture.client->state(), host::HostClientState::Ready);
  fixture.advance(50); // second miss -> lost
  ASSERT_EQ(fixture.client->state(), host::HostClientState::Lost);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code, "host.lost");
  EXPECT_EQ(outcomes[0].error->category, "io");
  EXPECT_EQ(fixture.client->counters().operations_lost, 1u);
  EXPECT_TRUE(fixture.transport->killed);
}

TEST(HostClientTest, ProcessExitMidOperationFansOutHostLost) {
  HostClientFixture fixture;
  fixture.start_ready();
  std::vector<host::HostOperationResult> outcomes;
  ASSERT_TRUE(fixture.client->submit(
      make_envelope("op-9"), [&outcomes](host::HostOperationResult out) {
        outcomes.push_back(std::move(out));
      }));
  host::HostClientExit exit;
  exit.term_signal = 9;
  fixture.transport->exit(exit);
  ASSERT_EQ(fixture.client->state(), host::HostClientState::Lost);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(outcomes[0].error->code, "host.lost");
  EXPECT_NE(outcomes[0].error->message.find("signal 9"), std::string::npos);
}

TEST(HostClientTest, FatalFramingErrorLosesNonFatalIsAnswered) {
  HostClientFixture fixture;
  fixture.start_ready();
  fixture.transport->deliver_error({IpcErrorCode::ReservedFlags, false});
  ASSERT_EQ(fixture.client->state(), host::HostClientState::Ready);
  ASSERT_FALSE(fixture.transport->sent.empty());
  EXPECT_EQ(fixture.transport->sent.back().type, IpcMessageType::Error);
  EXPECT_EQ(fixture.client->counters().malformed_frames, 1u);

  fixture.transport->deliver_error({IpcErrorCode::OversizeFrame, true});
  EXPECT_EQ(fixture.client->state(), host::HostClientState::Lost);
}

TEST(HostClientTest, UnexpectedFrameTypeIsAProtocolViolation) {
  HostClientFixture fixture;
  fixture.start_ready();
  fixture.transport->deliver(
      IpcFrame{0, IpcMessageType::VmFull, std::vector<std::uint8_t>{}});
  EXPECT_EQ(fixture.client->state(), host::HostClientState::Lost);
}

TEST(HostClientTest, ClientAnswersHostPings) {
  HostClientFixture fixture;
  fixture.start_ready();
  fixture.transport->deliver(
      host::make_host_heartbeat_frame(IpcMessageType::Ping, 77, 1000));
  ASSERT_FALSE(fixture.transport->sent.empty());
  const IpcFrame &pong = fixture.transport->sent.back();
  ASSERT_EQ(pong.type, IpcMessageType::Pong);
  EXPECT_EQ(host::decode_host_heartbeat_nonce(pong), 77u);
}

TEST(HostClientTest, OrderlyCloseEscalatesWithinGraceBounds) {
  HostClientFixture fixture;
  host::HostClientConfig config;
  config.shutdown_grace_ms = 100;
  fixture.start(config);
  fixture.negotiate();
  fixture.client->close("done");
  ASSERT_EQ(fixture.client->state(), host::HostClientState::Closing);
  EXPECT_TRUE(fixture.transport->channel_closed);
  EXPECT_FALSE(fixture.transport->terminated);
  fixture.advance(100); // grace elapsed -> terminate
  EXPECT_TRUE(fixture.transport->terminated);
  EXPECT_FALSE(fixture.transport->killed);
  fixture.advance(100); // second grace -> kill
  EXPECT_TRUE(fixture.transport->killed);
  fixture.transport->exit(host::HostClientExit{});
  EXPECT_EQ(fixture.client->state(), host::HostClientState::Closed);
}

TEST(HostClientTest, OrderlyCloseCompletesPendingsAsLost) {
  HostClientFixture fixture;
  fixture.start_ready();
  std::vector<host::HostOperationResult> outcomes;
  ASSERT_TRUE(fixture.client->submit(
      make_envelope("pending"), [&outcomes](host::HostOperationResult out) {
        outcomes.push_back(std::move(out));
      }));
  fixture.client->close("done");
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(outcomes[0].error->code, "host.lost");
}

TEST(HostClientTest, DestructorForceKillsWithoutClose) {
  auto fixture = std::make_unique<HostClientFixture>();
  fixture->start_ready();
  ScriptedHostTransport *transport = fixture->transport;
  fixture.reset();
  EXPECT_TRUE(transport->killed);
}

TEST(HostClientTest, EventsFlowBothDirections) {
  HostClientFixture fixture;
  fixture.start_ready();
  std::vector<nlohmann::json> received;
  fixture.client->set_event_callback([&received](nlohmann::json payload) {
    received.push_back(std::move(payload));
  });
  IpcFrame event;
  event.type = IpcMessageType::Event;
  event.payload = avui::encode_ipc_json({{"$schema", "avui.ipc.event/v1"},
                                         {"channel", "display"},
                                         {"record", {{"frame", 1}}}});
  fixture.transport->deliver(std::move(event));
  ASSERT_EQ(received.size(), 1u);
  EXPECT_EQ(received[0].at("channel"), "display");

  ASSERT_TRUE(fixture.client->send_event({{"$schema", "avui.ipc.event/v1"},
                                          {"channel", "input"},
                                          {"record", {{"key", "q"}}}}));
  EXPECT_EQ(fixture.transport->sent.back().type, IpcMessageType::Event);
}

} // namespace

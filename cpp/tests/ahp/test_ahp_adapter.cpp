// AHP adapter-core tests through the C1 adapter-host seam: enablement
// gating, one control session per peer, SemVer negotiation, reconnect grace
// and exhaustion, the §11.5.3 reconnect corpus end to end, multi-client
// ordering, channel degradation, authority-tier separation, and projection
// of application-authoritative state through the neutral dispatcher
// (AVUI-AHP-001…012/014).
#include <gtest/gtest.h>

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
#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/envelope.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::ahp::test {
namespace {

using control::CapabilityGrant;
using control::GrantId;

constexpr std::string_view kChannel = "ahp://session/s1/channel/transcript";

nlohmann::json load_corpus(std::string_view name) {
  const std::filesystem::path path =
      std::filesystem::path(AVUI_AHP_DATA_DIR) / std::string(name);
  std::ifstream stream(path);
  EXPECT_TRUE(stream.good()) << path;
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return nlohmann::json::parse(buffer.str());
}

// Canonical transcript reducer/precondition, identical to the Python side.
nlohmann::json transcript_reducer(const nlohmann::json &state,
                                  const ChannelAction &action) {
  nlohmann::json next = state;
  if (action.kind == "message.append") {
    next["messages"].push_back({{"id", action.payload.at("id")},
                                {"text", action.payload.at("text")},
                                {"origin", action.origin.to_json()}});
  } else if (action.kind == "message.retract") {
    const std::string id = action.payload.at("id").get<std::string>();
    auto &messages = next["messages"];
    messages.erase(std::remove_if(messages.begin(), messages.end(),
                                  [&](const nlohmann::json &message) {
                                    return message.at("id") == id;
                                  }),
                   messages.end());
  } else if (action.kind == "system.note") {
    next["system"].push_back(action.payload);
  }
  return next;
}

bool transcript_precondition(const nlohmann::json &state,
                             const ChannelAction &action) {
  if (action.kind != "message.retract") {
    return true;
  }
  const std::string id = action.payload.at("id").get<std::string>();
  for (const nlohmann::json &message : state.at("messages")) {
    if (message.at("id") == id) {
      return !message.value("pinned", false);
    }
  }
  return false;
}

// Canned resolver: the AHP tests prove adapter flow through the neutral
// dispatcher, not resolver behavior (covered by test_dispatcher.cpp).
class FakeResolver final : public control::ControlObjectResolver {
public:
  std::optional<control::InspectionReport>
  inspect(std::string_view canonical_target) const override {
    control::InspectionReport report;
    report.object_class = "app";
    report.identifier = "demo";
    report.summary = "fake inspection";
    report.child_addresses = {std::string(canonical_target) + "/view/main"};
    return report;
  }
  std::optional<std::vector<std::string>>
  list(std::string_view canonical_scope) const override {
    return std::vector<std::string>{std::string(canonical_scope) +
                                    "/view/main"};
  }
  std::optional<control::ObjectState>
  get(std::string_view canonical_target) const override {
    control::ObjectState state;
    state.object_class = "widget";
    state.identifier = "status";
    state.address = std::string(canonical_target);
    state.state = {{"value", "ok"}};
    return state;
  }
  std::optional<control::WatchSnapshot>
  watch_snapshot(std::string_view canonical_target) const override {
    control::WatchSnapshot snapshot;
    snapshot.object_class = "widget";
    snapshot.identifier = "status";
    snapshot.address = std::string(canonical_target);
    snapshot.state = {{"value", "ok"}};
    return snapshot;
  }
  std::optional<control::PropertySetResult>
  property_set(std::string_view, std::string_view,
               const nlohmann::json &value) override {
    return control::PropertySetResult{value, {}};
  }
  std::optional<control::FocusSetResult>
  focus_set(std::string_view canonical_target) override {
    return control::FocusSetResult{std::string(canonical_target), std::nullopt};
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
  command_invocation_admission(std::string_view canonical_target,
                               const nlohmann::json &arguments) const override {
    control::CommandInvocationAdmission admission;
    admission.capability = "command.invoke";
    admission.resource = std::string(canonical_target);
    admission.redacted_arguments = arguments;
    return admission;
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
      : emitter([this] { return ++event_sequence; }, clock, "ahp-test"),
        audit([] {
          control::AuditLogOptions options;
          options.timestamp_factory = [] { return "2026-09-01T10:14:03.512Z"; };
          return options;
        }()),
        approvals(
            "avui://app/demo", scheduler, emitter,
            [this](const Event &event) { events.push_back(event); }, {},
            &audit),
        sessions(
            "avui://app/demo", scheduler, emitter,
            [this](const Event &event) { events.push_back(event); }, &approvals,
            [this] {
              return "capt_deterministic_token_" + std::to_string(++next_token);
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
  std::vector<Event> events;
  control::AuditLog audit;
  std::uint64_t next_token = 0;
  control::ApprovalRegistry approvals;
  control::SessionRegistry sessions;
  std::shared_ptr<FakeResolver> resolver;
  std::shared_ptr<control::CapabilityPolicyEngine> policy;
  control::ControlDispatcher dispatcher;
  control::AdapterHost host;
};

// In-memory stand-in for the AT wire layer: host peer-sink documents are
// parked per client and pumped into the client core as parsed PeerMessages.
struct Wire {
  std::unordered_map<std::string, std::vector<nlohmann::json>> inbox;

  void pump(AhpClientCore &client, std::string_view client_id,
            std::string trace_id,
            std::vector<ChannelAction> *resubmit = nullptr) {
    auto &box = inbox[std::string(client_id)];
    for (const nlohmann::json &document : box) {
      const PeerMessage message = PeerMessage::from_json(document);
      if (message.type == PeerMessage::kAction) {
        client.apply_authoritative_action(message.channel, *message.action);
      } else if (message.type == PeerMessage::kRejected) {
        client.apply_rejection(message.channel, *message.origin, *message.error,
                               message.trace_id.empty() ? trace_id
                                                        : message.trace_id);
      } else if (message.type == PeerMessage::kSnapshot) {
        client.apply_snapshot(*message.snapshot);
      } else if (message.type == PeerMessage::kCatchUp) {
        std::vector<ChannelAction> local;
        client.apply_catch_up(*message.catch_up,
                              resubmit != nullptr ? *resubmit : local);
      }
    }
    box.clear();
  }

  std::vector<nlohmann::json> &box(std::string_view client_id) {
    return inbox[std::string(client_id)];
  }
};

control::ClientIdentity peer_identity(std::string name) {
  return control::ClientIdentity{std::move(name), "1.0", "ipc", "same-user"};
}

std::vector<CapabilityGrant> read_grants() {
  return {{GrantId::TreeRead, "*"}, {GrantId::StateRead, "*"}};
}

struct ConnectedHost {
  std::shared_ptr<AhpHostCore> core;
  Wire wire;
};

ConnectedHost make_host(Harness &harness, AhpHostOptions options = {}) {
  ConnectedHost connected;
  connected.core = std::make_shared<AhpHostCore>(std::move(options));
  connected.core->add_channel(std::string(kChannel), 1, transcript_reducer,
                              transcript_precondition,
                              {{"messages", nlohmann::json::array()},
                               {"system", nlohmann::json::array()}});
  connected.core->set_peer_sink(
      [&wire = connected.wire](const std::string &client_id,
                               nlohmann::json message) {
        wire.box(client_id).push_back(std::move(message));
      });
  harness.enable_and_start(connected.core);
  return connected;
}

AhpNegotiationResult connect_and_activate(AhpHostCore &core,
                                          std::string client_id,
                                          std::string trace_seed) {
  AhpNegotiationResult negotiation = core.connect_peer(
      AhpPeerHello{peer_identity("client-" + client_id), client_id,
                   VersionRange::pinned({0, 8, 0})},
      "trace-connect-" + trace_seed);
  EXPECT_TRUE(negotiation.accepted)
      << (negotiation.error.has_value() ? negotiation.error->message : "");
  if (negotiation.accepted) {
    core.activate_peer(client_id, read_grants(),
                       "trace-activate-" + trace_seed);
  }
  return negotiation;
}

TEST(AhpHostAdapter, DisabledByDefaultAndStartRequiresEnablement) {
  Harness harness;
  auto core = std::make_shared<AhpHostCore>(AhpHostOptions{});
  harness.host.register_adapter(core);
  EXPECT_EQ(core->descriptor().session_adapter, control::SessionAdapter::Ahp);
  EXPECT_EQ(core->descriptor().version, "0.8.0");
  EXPECT_FALSE(harness.host.is_enabled(core->descriptor().name));
  EXPECT_THROW(harness.host.start(core->descriptor().name),
               control::AdapterHostError);
  EXPECT_THROW(connect_and_activate(*core, "C", "x"), AhpError);

  harness.host.set_enabled(core->descriptor().name, true, "author");
  harness.host.start(core->descriptor().name);
  EXPECT_TRUE(harness.host.is_running(core->descriptor().name));
  EXPECT_TRUE(core->running());
}

TEST(AhpHostAdapter, NegotiationFailureEstablishesNoSession) {
  // Covers AVUI-AHP-008: initialize-time SemVer negotiation failure
  // establishes no session.
  Harness harness;
  ConnectedHost host = make_host(harness);
  const AhpNegotiationResult result =
      host.core->connect_peer(AhpPeerHello{peer_identity("client-E"), "E",
                                           VersionRange::pinned({0, 9, 0})},
                              "trace-neg-fail");
  EXPECT_FALSE(result.accepted);
  ASSERT_TRUE(result.error.has_value());
  EXPECT_EQ(result.error->code, control::ControlErrorCode::UnsupportedVersion);
  // Negotiation precedes session admission: no session, no peer, no
  // authority was ever established for the incompatible client.
  EXPECT_TRUE(result.session_id.empty());
  EXPECT_TRUE(host.core->peers().empty());
  EXPECT_TRUE(
      harness.host.snapshot(host.core->descriptor().name).sessions.empty());
}

TEST(AhpHostAdapter, OneSessionPerPeerAndSupersede) {
  // Covers AVUI-AHP-014: one §11.2.2 agent session per peer, and the
  // superseded session is torn down through the ordinary path.
  Harness harness;
  ConnectedHost host = make_host(harness);
  const AhpNegotiationResult first = connect_and_activate(*host.core, "C", "1");
  const AhpNegotiationResult second =
      connect_and_activate(*host.core, "C", "2");
  // A fresh connection supersedes: the first session is torn down through
  // the ordinary path (disconnected sessions leave the registry) and
  // exactly one live session remains for the peer.
  EXPECT_FALSE(harness.sessions.find(first.session_id).has_value());
  const auto second_session = harness.sessions.find(second.session_id);
  ASSERT_TRUE(second_session.has_value());
  EXPECT_EQ(second_session->state, control::SessionState::Active);
  ASSERT_EQ(host.core->peers().size(), 1u);
  EXPECT_EQ(host.core->peers().front().session_id, second.session_id);
  EXPECT_EQ(host.core->peers().front().state, control::SessionState::Active);
  EXPECT_EQ(host.core->negotiated_version("C"), SemanticVersion({0, 8, 0}));
}

TEST(AhpHostAdapter, SessionGatingAroundGrace) {
  // Covers AVUI-AHP-014: reconnect handling within the grace policy,
  // and exhaustion sweeps to full session teardown.
  Harness harness;
  ConnectedHost host = make_host(harness);
  const AhpNegotiationResult negotiation =
      connect_and_activate(*host.core, "C", "g");
  host.core->subscribe_peer("C", std::string(kChannel), 0);

  // In-grace peers cannot submit or resubscribe.
  host.core->peer_transport_lost("C", 1'000, "trace-drop", "ipc closed");
  ASSERT_EQ(host.core->peers().size(), 1u);
  EXPECT_TRUE(host.core->peers().front().in_grace);
  EXPECT_EQ(host.core->peers().front().state, control::SessionState::Active);
  const auto during_grace = host.core->submit_peer_action(
      "C", std::string(kChannel), "message.append",
      {{"id", "c1"}, {"text", "x"}}, 1, 0, "trace-during-grace");
  EXPECT_FALSE(during_grace.accepted);
  EXPECT_EQ(during_grace.error.code,
            control::ControlErrorCode::SessionNotActive);
  EXPECT_THROW(host.core->subscribe_peer("C", std::string(kChannel), 0),
               AhpError);

  // Grace exhaustion disconnects through the ordinary session teardown;
  // disconnected sessions leave the registry.
  EXPECT_EQ(host.core->sweep_grace(1'050), 0u);
  EXPECT_EQ(host.core->sweep_grace(31'001), 1u);
  EXPECT_TRUE(host.core->peers().empty());
  EXPECT_FALSE(harness.sessions.find(negotiation.session_id).has_value());
  // Reconnect after exhaustion fails closed: no interrupted session remains.
  EXPECT_THROW(static_cast<void>(host.core->reconnect_peer(
                   "C", VersionRange::pinned({0, 8, 0}), 31'002, "trace-late")),
               AhpError);
}

TEST(AhpHostAdapter, MultiClientOrderingAndConvergence) {
  // Covers AVUI-AHP-011: the stale rejection carries the current
  // head so the client can roll back its provisional effect.
  Harness harness;
  ConnectedHost host = make_host(harness);
  connect_and_activate(*host.core, "C", "c");
  connect_and_activate(*host.core, "D", "d");
  host.core->subscribe_peer("C", std::string(kChannel), 0);
  host.core->subscribe_peer("D", std::string(kChannel), 0);

  const auto c1 = host.core->submit_peer_action(
      "C", std::string(kChannel), "message.append",
      {{"id", "c1"}, {"text", "first"}}, 1, 0, "trace-c1");
  ASSERT_TRUE(c1.accepted);
  EXPECT_EQ(c1.sequence, 1u);
  // D computed against the same base: stale once C's action is in.
  const auto d1 = host.core->submit_peer_action(
      "D", std::string(kChannel), "message.append",
      {{"id", "d1"}, {"text", "second"}}, 1, 0, "trace-d1");
  EXPECT_FALSE(d1.accepted);
  EXPECT_EQ(d1.error.code, control::ControlErrorCode::ActionStale);
  EXPECT_EQ(d1.error.context->at("currentHead"), 1u);
  const auto d1_rebased = host.core->submit_peer_action(
      "D", std::string(kChannel), "message.append",
      {{"id", "d1"}, {"text", "second"}}, 1, 1, "trace-d1r");
  ASSERT_TRUE(d1_rebased.accepted);
  EXPECT_EQ(d1_rebased.sequence, 2u);

  // Both subscribed peers saw the same ordered action stream; D additionally
  // received the stale rejection for its first attempt.
  const auto actions_of = [](const std::vector<nlohmann::json> &box) {
    std::vector<nlohmann::json> actions;
    for (const nlohmann::json &document : box) {
      if (document.at("type") == PeerMessage::kAction) {
        actions.push_back(document);
      }
    }
    return actions;
  };
  ASSERT_EQ(host.wire.box("D").size(), 3u);
  EXPECT_EQ(host.wire.box("D").at(1).at("type"), PeerMessage::kRejected);
  ASSERT_EQ(actions_of(host.wire.box("C")).size(), 2u);
  EXPECT_EQ(actions_of(host.wire.box("C")), actions_of(host.wire.box("D")));
  const PeerMessage first_message =
      PeerMessage::from_json(host.wire.box("C").front());
  const PeerMessage second_message =
      PeerMessage::from_json(host.wire.box("C").back());
  EXPECT_EQ(first_message.action->sequence, 1u);
  EXPECT_EQ(second_message.action->sequence, 2u);
  // An ordinal that regressed below the peer's watermark without naming a
  // known origin is a replay attempt: rejected, not silently re-accepted.
  const auto replay = host.core->submit_peer_action(
      "C", std::string(kChannel), "message.append",
      {{"id", "cX"}, {"text", "replay"}}, 0, 2, "trace-replay");
  EXPECT_FALSE(replay.accepted);
  EXPECT_EQ(replay.error.code, control::ControlErrorCode::ValidationFailed);
}

TEST(AhpHostAdapter, DegradedChannelRejectsActionsButServesSnapshots) {
  // Covers AVUI-AHP-009: the degraded channel is read-only with a
  // diagnostic, while snapshots still serve.
  Harness harness;
  ConnectedHost host = make_host(harness);
  connect_and_activate(*host.core, "C", "c");
  host.core->subscribe_peer("C", std::string(kChannel), 0);
  host.wire.box("C").clear();

  host.core->set_channel_degraded(std::string(kChannel), true,
                                  "stability index advanced incompatibly");
  const auto outcome = host.core->submit_peer_action(
      "C", std::string(kChannel), "message.append",
      {{"id", "c1"}, {"text", "x"}}, 1, 0, "trace-degraded");
  EXPECT_FALSE(outcome.accepted);
  EXPECT_EQ(outcome.error.code, control::ControlErrorCode::ValidationFailed);
  // The degradation notice and the stale-style rejection both reached the
  // subscriber, and snapshots still serve.
  ASSERT_EQ(host.wire.box("C").size(), 2u);
  EXPECT_EQ(PeerMessage::from_json(host.wire.box("C").front()).type,
            PeerMessage::kChannelDegraded);
  EXPECT_EQ(PeerMessage::from_json(host.wire.box("C").back()).type,
            PeerMessage::kRejected);
  const ChannelCatchUp catch_up =
      host.core->subscribe_peer("C", std::string(kChannel), 0);
  EXPECT_EQ(catch_up.snapshot.uri, kChannel);
}

TEST(AhpHostAdapter, ProjectionFlowsThroughTheNeutralSeam) {
  Harness harness;
  ConnectedHost host = make_host(harness);
  connect_and_activate(*host.core, "C", "c");

  std::vector<control::ControlOutcome> outcomes;
  EXPECT_TRUE(host.core->project_get(
      "C", std::string(kChannel), "avui://app/demo/view/main/widget/status",
      "trace-project", [&outcomes](control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  harness.queue.drain();
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_TRUE(outcomes.front().ok()) << outcomes.front().to_json().dump();
  EXPECT_EQ(harness.dispatcher.counters().accepted, 1u);
  // The result was folded into the channel as a host-origin action.
  const ChannelLog *channel = host.core->find_channel(std::string(kChannel));
  ASSERT_NE(channel, nullptr);
  EXPECT_EQ(channel->head(), 1u);
  const ChannelCatchUp catch_up = channel->catch_up(0);
  ASSERT_EQ(catch_up.actions.size(), 1u);
  EXPECT_EQ(catch_up.actions.front().action.kind, "channel.state");
  EXPECT_EQ(catch_up.actions.front().action.origin.client_id, "host");

  // A peer-less projection fails closed through the seam error path.
  std::vector<control::ControlOutcome> rejected;
  EXPECT_TRUE(host.core->project_get(
      "ghost", std::string(kChannel), "avui://app/demo/view/main/widget/status",
      "trace-ghost", [&rejected](control::ControlOutcome outcome) {
        rejected.push_back(std::move(outcome));
      }));
  ASSERT_EQ(rejected.size(), 1u);
  EXPECT_FALSE(rejected.front().ok());
  EXPECT_EQ(rejected.front().error->code,
            control::ControlErrorCode::SessionNotActive);
}

TEST(AhpClientAdapter, StabilityMismatchDegradesReadOnly) {
  // Covers AVUI-AHP-009 and AVUI-AHP-012: the stability check
  // degrades the affected channel read-only with a diagnostic
  // instead of failing the session.
  Harness harness;
  auto client = std::make_shared<AhpClientCore>(
      AhpClientOptions{}, harness.queue, "local-ipc", "C");
  client->attach_channel(
      AhpChannelExpectation{std::string(kChannel), 1, transcript_reducer});
  harness.enable_and_start(client);

  AhpHostHello hello;
  hello.supported = VersionRange::pinned({0, 8, 0});
  hello.channels = {AhpChannelDeclaration{std::string(kChannel), 2, false}};
  const AhpClientOpenResult opened = client->open_host_session(
      peer_identity("embedded-host"), hello, read_grants(), "trace-open");
  ASSERT_TRUE(opened.accepted);
  ASSERT_EQ(opened.channels.size(), 1u);
  EXPECT_TRUE(opened.channels.front().degraded);
  EXPECT_NE(opened.channels.front().diagnostic.find("stability index"),
            std::string::npos);
  // Read-only: snapshots and the stream still land; writes are refused.
  EXPECT_FALSE(client
                   ->propose_action(std::string(kChannel), "message.append",
                                    {{"id", "c1"}, {"text", "x"}})
                   .has_value());
  EXPECT_TRUE(client->apply_snapshot(
      ChannelSnapshot{std::string(kChannel),
                      4,
                      {{"messages", nlohmann::json::array()},
                       {"system", nlohmann::json::array()}}}));
  EXPECT_EQ(client->channel_head(std::string(kChannel)), 4u);
  const auto session = harness.sessions.find(opened.session_id);
  ASSERT_TRUE(session.has_value());
  EXPECT_EQ(session->state, control::SessionState::Active);
  EXPECT_EQ(client->negotiated_version(), SemanticVersion({0, 8, 0}));
}

TEST(AhpClientAdapter, VersionMismatchEstablishesNoSession) {
  // Covers AVUI-AHP-008: client-side negotiation failure
  // establishes no session.
  Harness harness;
  auto client = std::make_shared<AhpClientCore>(
      AhpClientOptions{}, harness.queue, "local-ipc", "C");
  harness.enable_and_start(client);
  AhpHostHello hello;
  hello.supported = VersionRange::pinned({0, 7, 0});
  const AhpClientOpenResult opened = client->open_host_session(
      peer_identity("embedded-host"), hello, read_grants(), "trace-open-bad");
  EXPECT_FALSE(opened.accepted);
  ASSERT_TRUE(opened.error.has_value());
  EXPECT_EQ(opened.error->code, control::ControlErrorCode::UnsupportedVersion);
  EXPECT_TRUE(opened.session_id.empty());
  EXPECT_TRUE(
      harness.host.snapshot(client->descriptor().name).sessions.empty());
}

TEST(AhpClientAdapter, TiersStaySeparateAndProvisionalIsMarked) {
  // Covers AVUI-AHP-004 (external channels render through the
  // provider-backed frame projection; user actions go to the host),
  // AVUI-AHP-005 (write-ahead optimism visibly marked provisional),
  // AVUI-AHP-006 (authority tiers stay separate), and AVUI-AHP-007
  // (frames reach the canvas only as frame inputs through the queue).
  Harness harness;
  auto client = std::make_shared<AhpClientCore>(
      AhpClientOptions{}, harness.queue, "local-ipc", "C");
  client->attach_channel(
      AhpChannelExpectation{std::string(kChannel), 1, transcript_reducer});
  harness.enable_and_start(client);
  AhpHostHello hello;
  hello.channels = {AhpChannelDeclaration{std::string(kChannel), 1, false}};
  ASSERT_TRUE(client
                  ->open_host_session(peer_identity("embedded-host"), hello,
                                      read_grants(), "trace-open")
                  .accepted);
  EXPECT_TRUE(client->apply_snapshot(
      ChannelSnapshot{std::string(kChannel),
                      7,
                      {{"messages", nlohmann::json::array()},
                       {"system", nlohmann::json::array()}}}));

  // UI-local state is owned by the terminal and never synchronized.
  client->set_ui_local("scroll.offset", {{"lines", 12}});
  EXPECT_EQ(client->ui_local().at("scroll.offset").at("lines"), 12);

  // Write-ahead optimism: the provisional view shows the action, the
  // authoritative head does not move, and nothing crosses tiers silently.
  const auto proposed = client->propose_action(
      std::string(kChannel), "message.append", {{"id", "c9"}, {"text", "hi"}});
  ASSERT_TRUE(proposed.has_value());
  EXPECT_EQ(proposed->origin, (ActionOrigin{"C", 1}));
  EXPECT_EQ(proposed->base_sequence, 7u);
  EXPECT_TRUE(client->is_provisional(std::string(kChannel), 1));
  EXPECT_EQ(client->channel_head(std::string(kChannel)), 7u);
  const nlohmann::json frame = client->frame_payload(std::string(kChannel));
  EXPECT_EQ(frame.at("state").at("messages").size(), 1u);
  EXPECT_EQ(frame.at("provisional").size(), 1u);
  EXPECT_EQ(frame.at("sequence"), 7u);
  EXPECT_FALSE(frame.contains("scroll.offset"));

  // Frames reach the application only by draining the runtime queue.
  std::vector<nlohmann::json> frames;
  client->set_frame_observer(
      [&frames](const std::string &, const nlohmann::json &payload) {
        frames.push_back(payload);
      });
  client->apply_authoritative_action(std::string(kChannel),
                                     AcceptedAction{8, *proposed});
  EXPECT_TRUE(frames.empty());
  harness.queue.drain();
  ASSERT_FALSE(frames.empty());
  EXPECT_EQ(frames.back().at("sequence"), 8u);
  EXPECT_TRUE(frames.back().at("provisional").empty());
  EXPECT_FALSE(client->is_provisional(std::string(kChannel), 1));
  EXPECT_EQ(client->ui_local().at("scroll.offset").at("lines"), 12);
}

TEST(AhpClientAdapter, GapAndDuplicateStreamHandling) {
  Harness harness;
  auto client = std::make_shared<AhpClientCore>(
      AhpClientOptions{}, harness.queue, "local-ipc", "C");
  client->attach_channel(
      AhpChannelExpectation{std::string(kChannel), 1, transcript_reducer});
  harness.enable_and_start(client);
  AhpHostHello hello;
  hello.channels = {AhpChannelDeclaration{std::string(kChannel), 1, false}};
  ASSERT_TRUE(client
                  ->open_host_session(peer_identity("embedded-host"), hello,
                                      read_grants(), "trace-open")
                  .accepted);

  ChannelAction remote{
      {"D", 1}, 0, "message.append", {{"id", "d1"}, {"text", "hi"}}};
  // A gap is surfaced, not applied.
  EXPECT_EQ(client->apply_authoritative_action(std::string(kChannel),
                                               AcceptedAction{3, remote}),
            AhpClientCore::StreamResult::Gap);
  EXPECT_EQ(client->channel_head(std::string(kChannel)), 0u);
  EXPECT_EQ(client->apply_authoritative_action(std::string(kChannel),
                                               AcceptedAction{1, remote}),
            AhpClientCore::StreamResult::Applied);
  EXPECT_EQ(client->apply_authoritative_action(std::string(kChannel),
                                               AcceptedAction{1, remote}),
            AhpClientCore::StreamResult::Duplicate);
  EXPECT_EQ(client->apply_authoritative_action("ahp://session/s1/channel/ghost",
                                               AcceptedAction{1, remote}),
            AhpClientCore::StreamResult::UnknownChannel);
  EXPECT_EQ(client->channel_head(std::string(kChannel)), 1u);
}

// The §11.5.3 worked example, end to end through both adapter cores and the
// C1 seam, driven by the shared corpus.
TEST(AhpReconnect, WorkedExampleCorpus) {
  // Covers AVUI-AHP-010 (reconnect snapshot catch-up and ordered
  // replay from the last accepted sequence), AVUI-AHP-005 (origin
  // carry, rebase, resubmission, rollback), and AVUI-AHP-011 (stale
  // rejection with the current head, provisional discarded).
  const nlohmann::json corpus = load_corpus("reconnect_corpus.json");
  const std::string channel = corpus.at("channel").get<std::string>();
  Harness harness;

  AhpHostOptions host_options;
  host_options.reconnect_grace_ms = 30'000;
  auto host = std::make_shared<AhpHostCore>(host_options);
  // The host already sits at the disconnect-time head (snapshot at a
  // declared sequence, AVUI-AHP-002).
  host->add_channel(
      channel, corpus.at("stabilityIndex").get<std::uint32_t>(),
      transcript_reducer, transcript_precondition,
      corpus.at("stateAtDisconnect").at("state"),
      corpus.at("stateAtDisconnect").at("sequence").get<std::uint64_t>());
  Wire wire;
  host->set_peer_sink(
      [&wire](const std::string &client_id, nlohmann::json message) {
        wire.box(client_id).push_back(std::move(message));
      });
  harness.enable_and_start(host);

  auto client = std::make_shared<AhpClientCore>(
      AhpClientOptions{}, harness.queue, "local-ipc",
      corpus.at("clientId").get<std::string>());
  client->attach_channel(AhpChannelExpectation{
      channel, corpus.at("stabilityIndex").get<std::uint32_t>(),
      transcript_reducer,
      // C's ordinal counter is durable: ordinals 1–8 predate the corpus.
      9});
  harness.enable_and_start(client);

  // C connects, activates with channel-scoped grants, subscribes at 128.
  AhpNegotiationResult negotiation = host->connect_peer(
      AhpPeerHello{peer_identity("client-C"), corpus.at("clientId"),
                   VersionRange::pinned({0, 8, 0})},
      "trace-c-connect");
  ASSERT_TRUE(negotiation.accepted);
  host->activate_peer("C", {{GrantId::TreeRead, channel}}, "trace-c-activate");
  AhpHostHello hello;
  hello.channels = negotiation.channels;
  ASSERT_TRUE(client
                  ->open_host_session(peer_identity("embedded-host"), hello,
                                      {{GrantId::TreeRead, channel}},
                                      "trace-c-open")
                  .accepted);
  const ChannelCatchUp joined = host->subscribe_peer("C", channel, 0);
  EXPECT_EQ(joined.snapshot.sequence, 128u);
  ASSERT_TRUE(client->apply_snapshot(joined.snapshot));
  EXPECT_EQ(client->channel_head(channel), 128u);

  // (1) The transport drops; C buffers C#9 and C#10 as write-ahead
  // optimistic entries based on 128, rendered provisional.
  std::vector<ChannelAction> buffered;
  for (const nlohmann::json &pending : corpus.at("pendingAtDisconnect")) {
    const auto proposed = client->propose_action(
        channel, pending.at("kind").get<std::string>(), pending.at("payload"));
    ASSERT_TRUE(proposed.has_value());
    EXPECT_EQ(proposed->base_sequence, 128u);
    buffered.push_back(*proposed);
  }
  EXPECT_EQ(buffered.at(0).origin, (ActionOrigin{"C", 9}));
  EXPECT_EQ(buffered.at(1).origin, (ActionOrigin{"C", 10}));
  EXPECT_TRUE(client->is_provisional(channel, 9));
  EXPECT_TRUE(client->is_provisional(channel, 10));
  host->peer_transport_lost("C", 10'000, "trace-drop", "port closed");
  EXPECT_EQ(host->peers().front().state, control::SessionState::Active);

  // (2) While C is away, D's actions are accepted as 129–131.
  connect_and_activate(*host, "D", "d");
  host->subscribe_peer("D", channel, 0);
  for (const nlohmann::json &interim : corpus.at("interimActions")) {
    const nlohmann::json &interim_action = interim.at("action");
    const auto outcome = host->submit_peer_action(
        "D", channel, interim_action.at("kind").get<std::string>(),
        interim_action.at("payload"),
        interim_action.at("origin").at("ordinal").get<std::uint64_t>(),
        interim_action.at("baseSequence").get<std::uint64_t>(),
        "trace-interim");
    ASSERT_TRUE(outcome.accepted) << outcome.error.message;
    EXPECT_EQ(outcome.sequence, interim.at("sequence").get<std::uint64_t>());
  }
  // The host has compacted its log: catch-up must be snapshot-first.
  host->find_channel(channel)->compact();

  // (3) C reconnects inside grace: same C1 session, versions agree.
  const AhpNegotiationResult renegotiated = host->reconnect_peer(
      "C", VersionRange::pinned({0, 8, 0}), 12'000, "trace-reconnect");
  ASSERT_TRUE(renegotiated.accepted);
  EXPECT_EQ(renegotiated.session_id, negotiation.session_id);
  EXPECT_EQ(renegotiated.negotiated_version, SemanticVersion({0, 8, 0}));

  // (4) Snapshot catch-up at 131; (5) pending entries absent from the
  // authoritative history are rebased onto 131 and resubmitted.
  const ChannelCatchUp catch_up = host->subscribe_peer("C", channel, 128);
  EXPECT_EQ(catch_up.snapshot.sequence,
            corpus.at("snapshot").at("sequence").get<std::uint64_t>());
  EXPECT_EQ(catch_up.snapshot.state, corpus.at("snapshot").at("state"));
  std::vector<ChannelAction> resubmit;
  ASSERT_TRUE(client->apply_catch_up(catch_up, resubmit));
  ASSERT_EQ(resubmit.size(), 2u);
  for (const ChannelAction &action : resubmit) {
    EXPECT_EQ(action.base_sequence, 131u);
  }

  // (6) C#9 is accepted as 132; the stream delivery discards the provisional
  // entry. C#10 is rejected stale with the current head in its context.
  const auto accepted = host->submit_peer_action(
      "C", channel, resubmit.at(0).kind, resubmit.at(0).payload,
      resubmit.at(0).origin.ordinal, resubmit.at(0).base_sequence,
      "trace-resubmit-9");
  ASSERT_TRUE(accepted.accepted);
  EXPECT_EQ(accepted.sequence,
            corpus.at("resubmissions").at(0).at("expect").at("sequence"));
  wire.pump(*client, "C", "trace-reconnect");
  EXPECT_FALSE(client->is_provisional(channel, 9));
  EXPECT_EQ(client->channel_head(channel), 132u);

  const auto stale = host->submit_peer_action(
      "C", channel, resubmit.at(1).kind, resubmit.at(1).payload,
      resubmit.at(1).origin.ordinal, resubmit.at(1).base_sequence,
      "trace-resubmit-10");
  EXPECT_FALSE(stale.accepted);
  EXPECT_EQ(stale.error.code, control::ControlErrorCode::ActionStale);
  EXPECT_TRUE(stale.error.retryable);
  EXPECT_EQ(stale.error.context->at("currentHead"),
            corpus.at("resubmissions").at(1).at("expect").at("currentHead"));
  wire.pump(*client, "C", "trace-reconnect");

  // (7) Rollback and observable outcomes: exactly the corpus final state on
  // both sides, no provisional entries, the rejection recorded with the
  // reconnect trace id.
  EXPECT_EQ(client->channel_state(channel)->dump(),
            corpus.at("final").at("state").dump());
  EXPECT_EQ(host->find_channel(channel)->state(),
            corpus.at("final").at("state"));
  EXPECT_EQ(host->find_channel(channel)->head(),
            corpus.at("final").at("head").get<std::uint64_t>());
  EXPECT_TRUE(client->provisional_origins(channel).empty());
  ASSERT_EQ(client->rejections().size(), 1u);
  EXPECT_EQ(client->rejections().front().origin.ordinal, 10u);
  EXPECT_EQ(client->rejections().front().trace_id, "trace-resubmit-10");
  EXPECT_EQ(client->rejections().front().error.code,
            control::ControlErrorCode::ActionStale);

  bool saw_accept = false;
  bool saw_stale = false;
  for (const AhpActionAuditRecord &record : host->action_audit()) {
    if (record.outcome == "accepted" && record.origin.client_id == "C") {
      saw_accept = true;
      EXPECT_EQ(record.sequence, 132u);
      EXPECT_EQ(record.trace_id, "trace-resubmit-9");
    }
    if (record.outcome == "stale") {
      saw_stale = true;
      EXPECT_EQ(record.trace_id, "trace-resubmit-10");
    }
  }
  EXPECT_TRUE(saw_accept);
  EXPECT_TRUE(saw_stale);
}

} // namespace
} // namespace avui::ahp::test

// Adapter-host seam tests: enablement gating, session lifecycle delegation,
// per-request rechecks, bounds, teardown equivalence, and oversight.
#include <gtest/gtest.h>

#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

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

namespace avui::control::test {
namespace {

ControlEnvelope
envelope(std::string method, std::string target,
         nlohmann::json arguments = nlohmann::json::object(),
         std::string id = "request-1",
         std::optional<std::string> session_id = std::nullopt,
         std::optional<std::string> capability_token = std::nullopt,
         std::optional<std::string> cancellation_token = std::nullopt) {
  if (arguments.is_null()) {
    arguments = nlohmann::json::object();
  }
  nlohmann::json document = {
      {"envelope", "avui.control/v1"},     {"id", id},
      {"method", std::move(method)},       {"target", std::move(target)},
      {"arguments", std::move(arguments)}, {"traceId", "trace-" + id}};
  if (session_id) {
    document["sessionId"] = *session_id;
  }
  if (capability_token) {
    document["capabilityToken"] = *capability_token;
  }
  if (cancellation_token) {
    document["cancellationToken"] = *cancellation_token;
  }
  return ControlEnvelope::from_json(document);
}

// Canned resolver: the seam tests prove request flow through the neutral
// dispatcher, not resolver behavior (covered by test_dispatcher.cpp).
class FakeResolver final : public ControlObjectResolver {
public:
  std::optional<InspectionReport>
  inspect(std::string_view canonical_target) const override {
    InspectionReport report;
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
  std::optional<ObjectState>
  get(std::string_view canonical_target) const override {
    ObjectState state;
    state.object_class = "widget";
    state.identifier = "status";
    state.address = std::string(canonical_target);
    state.state = {{"value", "ok"}};
    return state;
  }
  std::optional<WatchSnapshot>
  watch_snapshot(std::string_view canonical_target) const override {
    WatchSnapshot snapshot;
    snapshot.object_class = "widget";
    snapshot.identifier = "status";
    snapshot.address = std::string(canonical_target);
    snapshot.state = {{"value", "ok"}};
    return snapshot;
  }
  std::optional<PropertySetResult>
  property_set(std::string_view, std::string_view,
               const nlohmann::json &value) override {
    return PropertySetResult{value, {}};
  }
  std::optional<FocusSetResult>
  focus_set(std::string_view canonical_target) override {
    return FocusSetResult{std::string(canonical_target), std::nullopt};
  }
  std::optional<ProviderResult> provider_refresh(std::string_view,
                                                 std::string_view) override {
    return std::nullopt;
  }
  std::optional<BindingResult> binding_update(std::string_view) override {
    return std::nullopt;
  }
  std::optional<ScrollResult>
  scroll_to(std::string_view, std::optional<std::uint64_t>, std::uint32_t,
            std::optional<nlohmann::json>) override {
    return std::nullopt;
  }
  std::optional<SelectionResult>
  selection_apply(std::string_view, const nlohmann::json &) override {
    return std::nullopt;
  }
  std::optional<InputResult> input_inject(std::string_view,
                                          const nlohmann::json &,
                                          std::string_view) override {
    return std::nullopt;
  }
  std::optional<CommandInvocationAdmission>
  command_invocation_admission(std::string_view canonical_target,
                               const nlohmann::json &arguments) const override {
    CommandInvocationAdmission admission;
    admission.capability = "command.invoke";
    admission.resource = std::string(canonical_target);
    admission.redacted_arguments = arguments;
    return admission;
  }
  std::optional<CommandInvocationStart>
  command_invoke(std::string_view, const nlohmann::json &, std::string_view,
                 const CommandInvocationAdmission &,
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

class FakeAdapter final : public ControlAdapter {
public:
  explicit FakeAdapter(AdapterDescriptor descriptor)
      : descriptor_(std::move(descriptor)) {}

  AdapterDescriptor descriptor() const override { return descriptor_; }
  void start(AdapterSessionApi &api) override {
    ++starts;
    api_ = api;
  }
  void stop() override { ++stops; }

  AdapterDescriptor descriptor_;
  int starts = 0;
  int stops = 0;
  std::optional<AdapterSessionApi> api_;
};

struct Harness {
  explicit Harness(AdapterHostLimits limits = {},
                   CapabilityPolicyEngine::Resolver policy_resolver = {})
      : emitter([this] { return ++event_sequence; }, clock,
                "adapter-host-test"),
        audit([] {
          AuditLogOptions options;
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
            kMaximumControlSessions, &audit),
        resolver(std::make_shared<FakeResolver>()),
        policy(std::make_shared<CapabilityPolicyEngine>(
            std::move(policy_resolver))),
        dispatcher(queue, scheduler, resolver, &sessions, &approvals, &audit,
                   policy),
        host("avui://app/demo", queue, scheduler, sessions, approvals,
             dispatcher, &audit, limits) {}

  std::shared_ptr<FakeAdapter>
  register_fake(std::string name = "fake-mcp",
                SessionAdapter adapter = SessionAdapter::Mcp) {
    auto fake = std::make_shared<FakeAdapter>(
        AdapterDescriptor{std::move(name), "1.0", adapter, "same-user"});
    host.register_adapter(fake);
    return fake;
  }

  void enable_and_start(const FakeAdapter &fake) {
    host.set_enabled(fake.descriptor_.name, true, "author");
    host.start(fake.descriptor_.name);
  }

  std::string open_active_session(
      AdapterSessionApi &api, std::string identifier = "ses-1",
      std::vector<CapabilityGrant> grants = {{GrantId::TreeRead, "*"},
                                             {GrantId::StateRead, "*"}},
      SessionCleanupHooks hooks = {}) {
    api.connect(identifier, {"fake-client", "1.0", "stdio", "same-user"},
                "trace-connect-" + identifier, std::move(hooks));
    api.authenticate(identifier, "trace-auth-" + identifier);
    return api
        .activate(identifier, {"2026-07-28"}, std::move(grants),
                  "trace-active-" + identifier)
        .token.value;
  }

  ControlDispatcher::Completion sink() {
    return [this](ControlOutcome outcome) {
      outcomes.push_back(std::move(outcome));
    };
  }

  std::vector<ControlOutcome> outcomes;

  Queue queue;
  VirtualClock clock;
  Scheduler scheduler{clock, queue};
  std::uint64_t event_sequence = 0;
  EventEmitter emitter;
  std::vector<Event> events;
  AuditLog audit;
  std::uint64_t next_token = 0;
  ApprovalRegistry approvals;
  SessionRegistry sessions;
  std::shared_ptr<FakeResolver> resolver;
  std::shared_ptr<CapabilityPolicyEngine> policy;
  ControlDispatcher dispatcher;
  AdapterHost host;
};

TEST(AdapterHost, RegistrationIsDisabledByDefaultAndStartRequiresEnablement) {
  Harness harness;
  const auto fake = harness.register_fake();
  EXPECT_TRUE(harness.host.is_enabled("fake-mcp") == false);
  EXPECT_FALSE(harness.host.is_running("fake-mcp"));
  EXPECT_EQ(fake->starts, 0);
  EXPECT_THROW(harness.host.start("fake-mcp"), AdapterHostError);
  EXPECT_EQ(fake->starts, 0);

  harness.host.set_enabled("fake-mcp", true, "author");
  harness.host.start("fake-mcp");
  EXPECT_TRUE(harness.host.is_enabled("fake-mcp"));
  EXPECT_TRUE(harness.host.is_running("fake-mcp"));
  EXPECT_EQ(fake->starts, 1);
  ASSERT_TRUE(fake->api_.has_value());
  EXPECT_TRUE(fake->api_->running());
  EXPECT_EQ(fake->api_->descriptor().origin, "same-user");

  const std::vector<AdapterLifecycleRecord> lifecycle =
      harness.host.lifecycle_log();
  ASSERT_EQ(lifecycle.size(), 3u);
  EXPECT_EQ(lifecycle[0].event, "registered");
  EXPECT_EQ(lifecycle[1].event, "enabled");
  EXPECT_EQ(lifecycle[1].enabled_by, "author");
  EXPECT_EQ(lifecycle[2].event, "started");
  EXPECT_EQ(lifecycle[2].descriptor.name, "fake-mcp");
  EXPECT_EQ(lifecycle[2].sequence, 3u);
  EXPECT_EQ(harness.host.adapter_names(),
            (std::vector<std::string>{"fake-mcp"}));
}

TEST(AdapterHost, NegotiationToActiveAndCoreOperationCoverage) {
  Harness harness;
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;

  const SessionRecord connecting = api.connect(
      "ses-1", {"fake-client", "1.0", "stdio", "same-user"}, "trace-connect");
  EXPECT_EQ(connecting.state, SessionState::Connecting);
  EXPECT_EQ(connecting.adapter, SessionAdapter::Mcp);
  const SessionRecord negotiating =
      api.authenticate("ses-1", "trace-authenticate");
  EXPECT_EQ(negotiating.state, SessionState::Negotiating);
  const SessionActivation activation = api.activate(
      "ses-1", {"2026-07-28"},
      {{GrantId::TreeRead, "*"}, {GrantId::StateRead, "*"}}, "trace-activate");
  EXPECT_EQ(activation.record.state, SessionState::Active);

  const std::string &token = activation.token.value;
  // inspect / get / list all flow through the seam into the neutral
  // dispatcher, the central queue, and the resolver.
  EXPECT_TRUE(api.submit(
      envelope("inspect", "avui://app/demo", {}, "op-inspect", "ses-1", token),
      harness.sink()));
  EXPECT_TRUE(
      api.submit(envelope("get", "avui://app/demo/view/main/widget/status", {},
                          "op-get", "ses-1", token),
                 harness.sink()));
  EXPECT_TRUE(api.submit(
      envelope("list", "avui://app/demo", {}, "op-list", "ses-1", token),
      harness.sink()));
  harness.queue.drain();
  ASSERT_EQ(harness.outcomes.size(), 3u);
  for (const ControlOutcome &outcome : harness.outcomes) {
    EXPECT_TRUE(outcome.ok()) << outcome.to_json().dump();
  }
  EXPECT_EQ(harness.dispatcher.counters().accepted, 3u);
  EXPECT_EQ(harness.dispatcher.counters().completed, 3u);
}

TEST(AdapterHost, PauseBlocksRequestsAndResumeRestores) {
  Harness harness;
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  const std::string token = harness.open_active_session(api);

  api.pause("ses-1", "trace-pause", "operator pause");
  EXPECT_TRUE(
      api.submit(envelope("get", "avui://app/demo/view/main/widget/status", {},
                          "op-1", "ses-1", token),
                 harness.sink()));
  ASSERT_EQ(harness.outcomes.size(), 1u);
  ASSERT_FALSE(harness.outcomes[0].ok());
  EXPECT_EQ(harness.outcomes[0].error->code,
            ControlErrorCode::SessionNotActive);
  // The request never reached the dispatcher.
  EXPECT_EQ(harness.dispatcher.counters().accepted, 0u);

  api.resume("ses-1", "trace-resume");
  EXPECT_TRUE(
      api.submit(envelope("get", "avui://app/demo/view/main/widget/status", {},
                          "op-2", "ses-1", token),
                 harness.sink()));
  harness.queue.drain();
  ASSERT_EQ(harness.outcomes.size(), 2u);
  EXPECT_TRUE(harness.outcomes[1].ok());
}

TEST(AdapterHost, QuarantineRevokesTokenAndBlocksRequests) {
  Harness harness;
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  const std::string token = harness.open_active_session(api);

  const SessionRecord quarantined =
      api.quarantine("ses-1", "trace-quarantine", "suspicious traffic");
  EXPECT_EQ(quarantined.state, SessionState::Quarantined);
  EXPECT_EQ(
      harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                 "avui://app/demo/view/main/widget/status"),
      AuthorizationResult::SessionNotActive);
  EXPECT_TRUE(
      api.submit(envelope("get", "avui://app/demo/view/main/widget/status", {},
                          "op-1", "ses-1", token),
                 harness.sink()));
  ASSERT_EQ(harness.outcomes.size(), 1u);
  ASSERT_FALSE(harness.outcomes[0].ok());
  EXPECT_EQ(harness.outcomes[0].error->code,
            ControlErrorCode::SessionNotActive);
  EXPECT_EQ(harness.dispatcher.counters().accepted, 0u);
}

TEST(AdapterHost, DisconnectWithdrawsPendingApprovalAndCancelsWatches) {
  Harness harness({}, [](const CapabilityPolicyRequest &request) {
    if (request.operation == "command.invoke" &&
        request.authorization == AuthorizationResult::Granted) {
      return CapabilityPolicyDecision::consent(ApprovalRisk::High,
                                               "Runs a command.");
    }
    return CapabilityPolicyDecision::granted();
  });
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;

  std::vector<std::string> hook_calls;
  SessionCleanupHooks hooks;
  hooks.release_transport = [&hook_calls] {
    hook_calls.push_back("release_transport");
  };
  hooks.flush_audit = [&hook_calls] { hook_calls.push_back("flush_audit"); };
  const std::string token = harness.open_active_session(
      api, "ses-1", {{GrantId::StateRead, "*"}, {GrantId::CommandInvoke, "*"}},
      std::move(hooks));

  // Park one consent-gated command and hold one live watch subscription.
  EXPECT_TRUE(api.submit(
      envelope("command.invoke", "avui://app/demo/command/files.write",
               {{"argv", nlohmann::json::array({"write"})}}, "op-command",
               "ses-1", token, "cancel-command"),
      harness.sink()));
  EXPECT_TRUE(
      api.submit(envelope("watch", "avui://app/demo/view/main/widget/status",
                          {}, "op-watch", "ses-1", token, "cancel-watch"),
                 harness.sink()));
  harness.queue.drain();
  // The command is parked behind consent (intermediate consent.required
  // notification); only the watch snapshot resolves.
  ASSERT_EQ(harness.outcomes.size(), 2u);
  ASSERT_FALSE(harness.outcomes[0].ok());
  EXPECT_EQ(harness.outcomes[0].error->code, ControlErrorCode::ConsentRequired);
  EXPECT_TRUE(harness.outcomes[1].ok());
  EXPECT_EQ(harness.dispatcher.counters().consent_required, 1u);
  ASSERT_EQ(harness.approvals.pending_identifiers().size(), 1u);
  const std::string approval_id = harness.approvals.pending_identifiers()[0];

  api.disconnect("ses-1", "trace-disconnect", "client goodbye");
  harness.queue.drain();

  // Pending approval withdrawn by session teardown; parked request resolved
  // as consent-denied; the watch was cancelled through the cleanup hook.
  const auto approval = harness.approvals.find(approval_id);
  ASSERT_TRUE(approval.has_value());
  EXPECT_EQ(approval->state, ApprovalState::Withdrawn);
  EXPECT_EQ(hook_calls,
            (std::vector<std::string>{"release_transport", "flush_audit"}));
  EXPECT_EQ(harness.dispatcher.counters().watch_cancelled, 1u);
  ASSERT_EQ(harness.outcomes.size(), 4u);
  EXPECT_EQ(harness.outcomes[2].error->code,
            ControlErrorCode::OperationCancelled);
  EXPECT_EQ(harness.outcomes[3].error->code, ControlErrorCode::ConsentDenied);
}

TEST(AdapterHost, TransportLossMatchesOperatorDisconnectTeardown) {
  Harness harness;
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;

  auto hook_recorder = [](std::vector<std::string> &calls) {
    SessionCleanupHooks hooks;
    hooks.cancel_all = [&calls] { calls.push_back("cancel_all"); };
    hooks.drop_subscriptions = [&calls] {
      calls.push_back("drop_subscriptions");
    };
    hooks.release_transport = [&calls] {
      calls.push_back("release_transport");
    };
    hooks.flush_audit = [&calls] { calls.push_back("flush_audit"); };
    return hooks;
  };
  std::vector<std::string> operator_calls;
  std::vector<std::string> transport_calls;
  harness.open_active_session(api, "ses-operator", {{GrantId::TreeRead, "*"}},
                              hook_recorder(operator_calls));
  harness.open_active_session(api, "ses-transport", {{GrantId::TreeRead, "*"}},
                              hook_recorder(transport_calls));

  const SessionRecord by_operator =
      api.disconnect("ses-operator", "trace-disconnect", "operator disconnect");
  const SessionRecord by_transport = api.transport_lost(
      "ses-transport", "trace-transport", "connection reset");
  EXPECT_EQ(by_operator.state, SessionState::Disconnected);
  EXPECT_EQ(by_transport.state, SessionState::Disconnected);
  EXPECT_EQ(operator_calls, transport_calls);
  EXPECT_EQ(operator_calls.front(), "cancel_all");
  EXPECT_EQ(operator_calls.back(), "flush_audit");
  EXPECT_EQ(harness.events.back().type, "session.disconnected");
}

TEST(AdapterHost, CloseAndStopAreReentrant) {
  Harness harness;
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  const std::string token = harness.open_active_session(api);

  harness.host.stop("fake-mcp");
  harness.host.stop("fake-mcp");
  EXPECT_EQ(fake->stops, 1);
  EXPECT_FALSE(api.running());
  EXPECT_THROW(api.connect("ses-2",
                           {"fake-client", "1.0", "stdio", "same-user"},
                           "trace-connect-2"),
               AdapterHostError);
  EXPECT_TRUE(
      api.submit(envelope("get", "avui://app/demo/view/main/widget/status", {},
                          "op-1", "ses-1", token),
                 harness.sink()));
  ASSERT_EQ(harness.outcomes.size(), 1u);
  EXPECT_EQ(harness.outcomes[0].error->code,
            ControlErrorCode::SessionNotActive);

  harness.host.close();
  harness.host.close();
  EXPECT_TRUE(harness.host.closed());
  EXPECT_EQ(fake->stops, 1);
  EXPECT_THROW(harness.host.start("fake-mcp"), AdapterHostError);
}

TEST(AdapterHost, DisableStopsAdapterAndDisconnectsSessions) {
  Harness harness;
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  harness.open_active_session(api);

  harness.host.set_enabled("fake-mcp", false, "");
  EXPECT_FALSE(harness.host.is_enabled("fake-mcp"));
  EXPECT_FALSE(harness.host.is_running("fake-mcp"));
  EXPECT_EQ(fake->stops, 1);
  EXPECT_FALSE(harness.sessions.find("ses-1").has_value());
  EXPECT_FALSE(api.running());
}

TEST(AdapterHost, RateLimitQuarantinesSessionThroughCentralQueue) {
  AdapterHostLimits limits;
  limits.max_requests_per_window = 2;
  limits.request_window_ms = 1'000;
  Harness harness(limits);
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  const std::string token = harness.open_active_session(api);

  for (int index = 0; index < 2; ++index) {
    EXPECT_TRUE(
        api.submit(envelope("get", "avui://app/demo/view/main/widget/status",
                            {}, "op-" + std::to_string(index), "ses-1", token),
                   harness.sink()));
  }
  harness.queue.drain();
  ASSERT_EQ(harness.outcomes.size(), 2u);

  EXPECT_TRUE(
      api.submit(envelope("get", "avui://app/demo/view/main/widget/status", {},
                          "op-2", "ses-1", token),
                 harness.sink()));
  ASSERT_EQ(harness.outcomes.size(), 3u);
  ASSERT_FALSE(harness.outcomes[2].ok());
  EXPECT_EQ(harness.outcomes[2].error->code,
            ControlErrorCode::SessionNotActive);
  // The quarantine is applied on the central queue, not inline.
  EXPECT_EQ(harness.sessions.find("ses-1")->state, SessionState::Active);
  harness.queue.drain();
  EXPECT_EQ(harness.sessions.find("ses-1")->state, SessionState::Quarantined);
  EXPECT_EQ(harness.events.back().type, "session.quarantined");
  EXPECT_EQ(harness.events.back().payload.at("reason"),
            "request rate limit exceeded");
  EXPECT_EQ(harness.dispatcher.counters().accepted, 2u);

  // The rejection was audited with the client identity and trace.
  const auto records = harness.audit.tail(8);
  const auto denial = std::find_if(
      records.begin(), records.end(), [](const AuditRecord &record) {
        return record.event == "operation.result" &&
               record.status == "denied" && record.error_code.has_value() &&
               *record.error_code == "session.not-active";
      });
  ASSERT_TRUE(denial != records.end());
  EXPECT_EQ(denial->adapter, "mcp");
  EXPECT_EQ(denial->client_identity.name, "fake-client");
  EXPECT_EQ(denial->trace_id, "trace-op-2");
}

TEST(AdapterHost, OversizedEnvelopeFailsBeforeParsing) {
  AdapterHostLimits limits;
  limits.max_envelope_bytes = 1'024;
  Harness harness(limits);
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;

  nlohmann::json document = {
      {"envelope", "avui.control/v1"},
      {"id", "op-big"},
      {"method", "get"},
      {"target", "avui://app/demo/view/main/widget/status"},
      {"arguments", {{"padding", std::string(2'048, 'x')}}},
      {"traceId", "trace-op-big"}};
  try {
    api.decode(document.dump());
    FAIL() << "oversized payload must fail before parsing";
  } catch (const ControlEnvelopeError &error) {
    EXPECT_EQ(error.code(), ControlErrorCode::ValidationFailed);
  }
  EXPECT_EQ(harness.dispatcher.counters().accepted, 0u);
}

TEST(AdapterHost, CrossApplicationTargetsAreDeniedWithoutBroker) {
  Harness harness;
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  const std::string token = harness.open_active_session(api);

  EXPECT_TRUE(
      api.submit(envelope("get", "avui://app/other/view/main/widget/status", {},
                          "op-1", "ses-1", token),
                 harness.sink()));
  ASSERT_EQ(harness.outcomes.size(), 1u);
  ASSERT_FALSE(harness.outcomes[0].ok());
  EXPECT_EQ(harness.outcomes[0].error->code,
            ControlErrorCode::AddressUnresolvable);
  EXPECT_EQ(harness.dispatcher.counters().accepted, 0u);

  const auto records = harness.audit.tail(4);
  const auto denial = std::find_if(
      records.begin(), records.end(), [](const AuditRecord &record) {
        return record.event == "operation.result" &&
               record.error_code.has_value() &&
               *record.error_code == "address.unresolvable";
      });
  ASSERT_TRUE(denial != records.end());
  EXPECT_EQ(denial->target, "avui://app/other/view/main/widget/status");
}

TEST(AdapterHost, SubscriptionBoundIsEnforcedAndReleasedOnTerminalOutcome) {
  AdapterHostLimits limits;
  limits.max_subscriptions_per_session = 1;
  Harness harness(limits);
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  const std::string token = harness.open_active_session(api);

  EXPECT_TRUE(
      api.submit(envelope("watch", "avui://app/demo/view/main/widget/status",
                          {}, "watch-1", "ses-1", token, "cancel-watch-1"),
                 harness.sink()));
  harness.queue.drain();
  ASSERT_EQ(harness.outcomes.size(), 1u);
  EXPECT_TRUE(harness.outcomes[0].ok());

  EXPECT_TRUE(
      api.submit(envelope("watch", "avui://app/demo/view/main/widget/status",
                          {}, "watch-2", "ses-1", token, "cancel-watch-2"),
                 harness.sink()));
  ASSERT_EQ(harness.outcomes.size(), 2u);
  ASSERT_FALSE(harness.outcomes[1].ok());
  EXPECT_EQ(harness.outcomes[1].error->code,
            ControlErrorCode::ValidationFailed);
  EXPECT_EQ(harness.dispatcher.counters().accepted, 1u);

  // Cancelling the live subscription frees the bound for the next watch.
  harness.dispatcher.cancel("cancel-watch-1");
  harness.queue.drain();
  ASSERT_EQ(harness.outcomes.size(), 3u);
  EXPECT_FALSE(harness.outcomes[2].ok());
  EXPECT_TRUE(
      api.submit(envelope("watch", "avui://app/demo/view/main/widget/status",
                          {}, "watch-3", "ses-1", token, "cancel-watch-3"),
                 harness.sink()));
  harness.queue.drain();
  ASSERT_EQ(harness.outcomes.size(), 4u);
  EXPECT_TRUE(harness.outcomes[3].ok());
}

TEST(AdapterHost, CrossAdapterSessionUseIsDenied) {
  Harness harness;
  const auto first = harness.register_fake("fake-mcp", SessionAdapter::Mcp);
  const auto second = harness.register_fake("fake-ahp", SessionAdapter::Ahp);
  harness.enable_and_start(*first);
  harness.enable_and_start(*second);
  const std::string token = harness.open_active_session(*first->api_, "ses-1");

  EXPECT_TRUE(second->api_->submit(
      envelope("get", "avui://app/demo/view/main/widget/status", {}, "op-1",
               "ses-1", token),
      harness.sink()));
  ASSERT_EQ(harness.outcomes.size(), 1u);
  ASSERT_FALSE(harness.outcomes[0].ok());
  EXPECT_EQ(harness.outcomes[0].error->code,
            ControlErrorCode::SessionNotActive);
  EXPECT_EQ(harness.dispatcher.counters().accepted, 0u);
}

TEST(AdapterHost, PerAdapterSessionBoundPrunesAfterDisconnect) {
  AdapterHostLimits limits;
  limits.max_sessions_per_adapter = 1;
  Harness harness(limits);
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;

  harness.open_active_session(api, "ses-1");
  EXPECT_THROW(api.connect("ses-2",
                           {"fake-client", "1.0", "stdio", "same-user"},
                           "trace-connect-2"),
               AdapterHostError);
  api.disconnect("ses-1", "trace-disconnect", "client goodbye");
  EXPECT_NO_THROW(api.connect("ses-2",
                              {"fake-client", "1.0", "stdio", "same-user"},
                              "trace-connect-2"));
}

TEST(AdapterHost, OversightSnapshotReportsAdapterAndSessionState) {
  AdapterHostLimits limits;
  limits.max_subscriptions_per_session = 4;
  Harness harness(limits);
  const auto fake = harness.register_fake();
  harness.enable_and_start(*fake);
  AdapterSessionApi &api = *fake->api_;
  const std::string token = harness.open_active_session(api);

  EXPECT_TRUE(
      api.submit(envelope("watch", "avui://app/demo/view/main/widget/status",
                          {}, "watch-1", "ses-1", token, "cancel-watch-1"),
                 harness.sink()));
  harness.queue.drain();

  const AdapterHostSnapshot snapshot = harness.host.snapshot("fake-mcp");
  EXPECT_TRUE(snapshot.enabled);
  EXPECT_TRUE(snapshot.running);
  EXPECT_EQ(snapshot.enabled_by, "author");
  ASSERT_EQ(snapshot.sessions.size(), 1u);
  EXPECT_EQ(snapshot.sessions[0].identifier, "ses-1");
  EXPECT_EQ(snapshot.sessions[0].state, SessionState::Active);
  EXPECT_EQ(snapshot.sessions[0].active_subscriptions, 1u);
  EXPECT_EQ(snapshot.sessions[0].requests_in_window, 1u);
  EXPECT_EQ(snapshot.to_json().at("descriptor").at("sessionAdapter"), "mcp");
}

} // namespace
} // namespace avui::control::test

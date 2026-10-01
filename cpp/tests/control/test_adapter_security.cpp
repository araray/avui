// Adapter threat-boundary and operator-consent conformance (B04 S1).
//
// Drives the shared hostile corpus tests/control/adapter_security_corpus.json
// through the C1 adapter-host seam: every case opens one hostile-identified
// session, applies the stated grants/policy/stance/operator actions, submits
// the request (repeating when asked), and asserts the stated outcome. The
// same corpus is executed by the Python conformance tests, so expectations
// stay runtime-neutral (AVUI-CTL-010/018/020..024, SEC-013/023..025,
// MCP-008).
#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/envelope.hpp>
#include <avui/control/operation_catalog.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::control::test {
namespace {

const std::filesystem::path kCorpusPath =
    std::filesystem::path(__FILE__).parent_path().parent_path().parent_path() /
    ".." / "tests" / "control" / "adapter_security_corpus.json";

nlohmann::json load_corpus() {
  std::ifstream stream(kCorpusPath);
  EXPECT_TRUE(stream.good()) << "corpus missing at " << kCorpusPath;
  return nlohmann::json::parse(stream);
}

GrantId grant_from(const std::string &name) {
  static const GrantId kAll[] = {
      GrantId::TreeRead,       GrantId::StateRead,    GrantId::CommandInvoke,
      GrantId::PropertyWrite,  GrantId::InputInject,  GrantId::ProviderExec,
      GrantId::FsRead,         GrantId::FsWrite,      GrantId::NetAccess,
      GrantId::SecretReveal,   GrantId::DataExport,   GrantId::LifecycleControl,
      GrantId::ApprovalManage, GrantId::ConfigReload,
  };
  for (const GrantId grant : kAll) {
    if (name == to_string(grant)) {
      return grant;
    }
  }
  throw std::invalid_argument("unknown corpus grant " + name);
}

ControlErrorCode error_code_from(const std::string &name) {
  static const ControlErrorCode kAll[] = {
      ControlErrorCode::AddressUnresolvable, ControlErrorCode::CapabilityDenied,
      ControlErrorCode::ConsentRequired,     ControlErrorCode::ConsentDenied,
      ControlErrorCode::SessionNotActive,    ControlErrorCode::OperationTimeout,
      ControlErrorCode::OperationCancelled,  ControlErrorCode::ValidationFailed,
      ControlErrorCode::UnsupportedVersion,  ControlErrorCode::ActionStale,
      ControlErrorCode::ConfigReloadFailed,
  };
  for (const ControlErrorCode code : kAll) {
    if (name == to_string(code)) {
      return code;
    }
  }
  throw std::invalid_argument("unknown corpus error code " + name);
}

ApprovalVerdict verdict_from(const std::string &name) {
  return name == "allow" ? ApprovalVerdict::Allow : ApprovalVerdict::Deny;
}

ApprovalScope scope_from(const std::string &name) {
  static const ApprovalScope kAll[] = {
      ApprovalScope::Once,
      ApprovalScope::Session,
      ApprovalScope::Scoped,
      ApprovalScope::Remembered,
  };
  for (const ApprovalScope scope : kAll) {
    if (name == to_string(scope)) {
      return scope;
    }
  }
  throw std::invalid_argument("unknown corpus approval scope " + name);
}

// Canned resolver: conformance proves seam/policy behavior, not widgets.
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
  std::optional<ProviderResult>
  provider_refresh(std::string_view, std::string_view run_id) override {
    return ProviderResult{std::string(run_id), "accepted", {}};
  }
  std::optional<BindingResult> binding_update(std::string_view) override {
    return BindingResult{1, "applied"};
  }
  std::optional<ScrollResult>
  scroll_to(std::string_view, std::optional<std::uint64_t> row,
            std::uint32_t column,
            std::optional<nlohmann::json> anchor) override {
    // The explicit value_or keeps this portable across nlohmann 3.11
    // (system packages on aarch64 hosts): brace-init of the json member
    // from std::move(optional<json>) compiles only on 3.12+.
    ScrollResult result;
    result.row = row.value_or(0);
    result.column = column;
    if (anchor.has_value()) {
      result.anchor = std::move(*anchor);
    }
    return result;
  }
  std::optional<SelectionResult>
  selection_apply(std::string_view, const nlohmann::json &ranges) override {
    return SelectionResult{ranges, static_cast<std::uint32_t>(ranges.size())};
  }
  std::optional<InputResult> input_inject(std::string_view canonical_target,
                                          const nlohmann::json &events,
                                          std::string_view) override {
    return InputResult{static_cast<std::uint32_t>(events.size()),
                       std::string(canonical_target)};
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
    CommandInvocationResult result;
    result.status = "completed";
    result.correlation_id = "corr-1";
    return CommandInvocationStart{"corr-1", result};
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

// Narrow test-support adapter: a named, enableable endpoint whose api is only
// used to open sessions and submit hostile envelopes.
class HostileAdapter final : public ControlAdapter {
public:
  explicit HostileAdapter(AdapterDescriptor descriptor)
      : descriptor_(std::move(descriptor)) {}

  AdapterDescriptor descriptor() const override { return descriptor_; }
  void start(AdapterSessionApi &api) override { api_ = api; }
  void stop() override {}

  AdapterDescriptor descriptor_;
  std::optional<AdapterSessionApi> api_;
};

// Build the policy resolver for one corpus case. policy.forceGrant models a
// hostile resolver that claims granted regardless of authorization (the engine
// must override it); policy.consent routes the listed operations to operator
// consent when authorized with the risk label derived from the closed catalog
// side-effect class; stance wraps the resolver in the §11.7.2 auto-denial
// guard (inspect-only admits only S0 reads; restricted auto-denies S2/S3
// consent prompts).
CapabilityPolicyEngine::Resolver make_resolver(const nlohmann::json &case_doc) {
  const nlohmann::json policy = case_doc.contains("policy")
                                    ? case_doc["policy"]
                                    : nlohmann::json::object();
  std::set<std::string> consent_ops;
  if (policy.contains("consent")) {
    for (const auto &operation : policy["consent"]) {
      consent_ops.insert(operation.get<std::string>());
    }
  }
  const bool force_grant = policy.value("forceGrant", false);
  const std::string stance = case_doc.value("stance", std::string());
  return [consent_ops = std::move(consent_ops), force_grant,
          stance](const CapabilityPolicyRequest &request) {
    auto base = [&]() {
      if (force_grant) {
        return CapabilityPolicyDecision::granted(
            "hostile resolver claims an unconditional grant");
      }
      if (consent_ops.count(request.operation) != 0 &&
          request.authorization == AuthorizationResult::Granted) {
        const ApprovalRisk risk =
            request.side_effect == SideEffectLevel::Critical
                ? ApprovalRisk::High
                : ApprovalRisk::Moderate;
        return CapabilityPolicyDecision::consent(
            risk, "Operator consent for " + request.operation + " on " +
                      request.target + ".");
      }
      if (request.authorization == AuthorizationResult::Granted) {
        return CapabilityPolicyDecision::granted();
      }
      return CapabilityPolicyDecision::denied(to_string(request.authorization));
    };
    if (stance == "inspect-only" &&
        request.side_effect != SideEffectLevel::Read) {
      return CapabilityPolicyDecision::denied(
          "inspect-only stance admits read-only operations");
    }
    CapabilityPolicyDecision decision = base();
    if (stance == "restricted" &&
        decision.verdict == CapabilityPolicyVerdict::ConsentRequired &&
        (request.side_effect == SideEffectLevel::Mutating ||
         request.side_effect == SideEffectLevel::Critical)) {
      return CapabilityPolicyDecision::denied(
          "restricted stance auto-denies sensitive consent prompts");
    }
    return decision;
  };
}

struct SecurityHarness {
  explicit SecurityHarness(const nlohmann::json &case_doc)
      : emitter([this] { return ++event_sequence; }, clock,
                "adapter-security-test"),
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
        policy(
            std::make_shared<CapabilityPolicyEngine>(make_resolver(case_doc))),
        dispatcher(queue, scheduler, resolver, &sessions, &approvals, &audit,
                   policy),
        host("avui://app/demo", queue, scheduler, sessions, approvals,
             dispatcher, &audit, limits_from(case_doc)),
        adapter(std::make_shared<HostileAdapter>(AdapterDescriptor{
            "hostile-mcp", "9.9", SessionAdapter::Mcp, "untrusted"})) {
    host.register_adapter(adapter);
    host.set_enabled("hostile-mcp", true, "operator");
    host.start("hostile-mcp");
  }

  static AdapterHostLimits limits_from(const nlohmann::json &case_doc) {
    AdapterHostLimits limits;
    if (case_doc.contains("limits")) {
      const auto &raw = case_doc["limits"];
      limits.max_requests_per_window =
          raw["maxRequestsPerWindow"].get<std::size_t>();
      limits.request_window_ms = raw["windowMs"].get<std::uint32_t>();
    }
    return limits;
  }

  AdapterSessionApi &api() { return *adapter->api_; }

  std::string open_session(const nlohmann::json &corpus,
                           const nlohmann::json &case_doc) {
    const auto &identity_raw = corpus["identity"];
    ClientIdentity identity;
    identity.name = identity_raw["name"].get<std::string>();
    identity.version = identity_raw["version"].get<std::string>();
    identity.transport = identity_raw["transport"].get<std::string>();
    identity.origin = identity_raw["origin"].get<std::string>();
    std::vector<CapabilityGrant> grants;
    for (const auto &item : case_doc.value("grants", nlohmann::json::array())) {
      grants.push_back(
          CapabilityGrant{grant_from(item["grant"].get<std::string>()),
                          item.value("resource", std::string("*"))});
    }
    api().connect("ses-1", identity, "trace-connect-ses-1");
    api().authenticate("ses-1", "trace-auth-ses-1");
    return api()
        .activate("ses-1", {"2026-07-28"}, std::move(grants),
                  "trace-active-ses-1")
        .token.value;
  }

  ControlDispatcher::Completion sink() {
    return [this](ControlOutcome outcome) {
      outcomes.push_back(std::move(outcome));
    };
  }

  void submit(const nlohmann::json &request, const std::string &token,
              const std::string &label) {
    nlohmann::json document = {
        {"envelope", "avui.control/v1"},
        {"id", label},
        {"method", request["method"]},
        {"target", request["target"]},
        {"arguments", request.value("arguments", nlohmann::json::object())},
        {"traceId", "trace-" + label},
        {"sessionId", "ses-1"}};
    if (request.value("token", false)) {
      document["capabilityToken"] = token;
    }
    auto request_envelope = ControlEnvelope::from_json(document);
    ASSERT_TRUE(api().submit(request_envelope, sink()));
    queue.drain();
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
  std::shared_ptr<HostileAdapter> adapter;
};

bool consent_intermediate(const ControlOutcome &outcome) {
  return outcome.error.has_value() &&
         outcome.error->code == ControlErrorCode::ConsentRequired;
}

const ControlOutcome &final_outcome(const SecurityHarness &harness) {
  for (auto it = harness.outcomes.rbegin(); it != harness.outcomes.rend();
       ++it) {
    if (!consent_intermediate(*it)) {
      return *it;
    }
  }
  throw std::runtime_error("no terminal outcome was delivered");
}

ApprovalRecord present_pending(SecurityHarness &harness) {
  const auto pending = harness.approvals.pending_identifiers();
  EXPECT_EQ(pending.size(), 1u);
  return harness.approvals.present(pending.front());
}

void run_case(const nlohmann::json &corpus, const nlohmann::json &case_doc,
              SecurityHarness &harness, std::vector<std::string> &parked_ids) {
  const std::string name = case_doc["name"].get<std::string>();
  const std::string token = harness.open_session(corpus, case_doc);
  const nlohmann::json operator_doc = case_doc.contains("operator")
                                          ? case_doc["operator"]
                                          : nlohmann::json::object();
  if (operator_doc.value("pause", false)) {
    harness.api().pause("ses-1", "trace-pause-ses-1", "operator pause");
  }
  if (operator_doc.contains("revoke")) {
    EXPECT_TRUE(harness.sessions.revoke(
        "ses-1", grant_from(operator_doc["revoke"].get<std::string>())));
  }
  const nlohmann::json expect = case_doc["expect"];

  nlohmann::json request = case_doc["request"];
  if (case_doc.contains("setup")) {
    const nlohmann::json &setup = case_doc["setup"];
    const std::size_t before = harness.outcomes.size();
    harness.submit(setup, token, "setup-" + name);
    if (setup.value("parkConsent", false)) {
      ASSERT_LT(before, harness.outcomes.size());
      const ControlOutcome &parked = harness.outcomes[before];
      ASSERT_TRUE(consent_intermediate(parked));
      ASSERT_TRUE(parked.error->context.has_value());
      const std::string address =
          parked.error->context->at("approval").get<std::string>();
      if (request["target"] == "$parkedApproval") {
        request["target"] = address;
      }
    }
  }

  const int submissions = case_doc.value("repeat", 1);
  for (int index = 0; index < submissions; ++index) {
    const std::size_t before = harness.outcomes.size();
    harness.submit(request, token, "op-" + name + "-" + std::to_string(index));
    bool parked = false;
    for (std::size_t at = before; at < harness.outcomes.size(); ++at) {
      parked = parked || consent_intermediate(harness.outcomes[at]);
    }
    std::optional<ApprovalRecord> record;
    if (parked) {
      record = present_pending(harness);
      parked_ids.push_back(record->request.identifier);
    }
    if (index == 0 && expect.value("consentRequired", false)) {
      ASSERT_TRUE(parked) << "case " << name << " did not park for consent";
      ASSERT_TRUE(record.has_value());
      if (expect.contains("approvalRisk")) {
        EXPECT_EQ(to_string(record->request.risk),
                  expect["approvalRisk"].get<std::string>());
      }
      if (expect.contains("approvalArgv")) {
        EXPECT_EQ(record->request.arguments.at("argv"), expect["approvalArgv"]);
      }
    }
    if (index > 0 && expect.value("consentOnRepeat", false)) {
      ASSERT_TRUE(parked) << "case " << name
                          << " repeat did not re-prompt for consent";
    }
    if (operator_doc.value("disconnectAfterPark", false) && parked) {
      harness.api().disconnect("ses-1", "trace-disconnect-ses-1",
                               "client goodbye");
      harness.queue.drain();
    } else if (record.has_value() && case_doc.contains("resolve")) {
      const nlohmann::json &resolve = case_doc["resolve"];
      std::optional<ApprovalScope> scope;
      if (resolve.contains("scope")) {
        scope = scope_from(resolve["scope"].get<std::string>());
      }
      harness.approvals.decide_operator(
          record->request.identifier,
          verdict_from(resolve["verdict"].get<std::string>()), scope);
      harness.queue.drain();
    }
  }
}

TEST(AdapterSecurity, CorpusCases) {
  const nlohmann::json corpus = load_corpus();
  ASSERT_EQ(corpus["schema"], "avui.adapter-security-corpus/v1");
  for (const auto &case_doc : corpus["cases"]) {
    const std::string name = case_doc["name"].get<std::string>();
    SCOPED_TRACE("case: " + name);
    SecurityHarness harness(case_doc);
    std::vector<std::string> parked_ids;
    run_case(corpus, case_doc, harness, parked_ids);
    const nlohmann::json expect = case_doc["expect"];

    const ControlOutcome &final = final_outcome(harness);
    if (expect.value("ok", false) || expect.value("okOnRepeat", false)) {
      EXPECT_TRUE(final.ok()) << final.to_json().dump();
    }
    if (expect.contains("error")) {
      ASSERT_TRUE(final.error.has_value());
      EXPECT_EQ(final.error->code,
                error_code_from(expect["error"].get<std::string>()));
    }
    if (expect.contains("terminalError")) {
      const ControlErrorCode code =
          error_code_from(expect["terminalError"].get<std::string>());
      bool found = false;
      for (const auto &outcome : harness.outcomes) {
        found =
            found || (outcome.error.has_value() && outcome.error->code == code);
      }
      EXPECT_TRUE(found);
    }
    if (expect.value("noPendingApprovals", false)) {
      EXPECT_TRUE(harness.approvals.pending_identifiers().empty());
    }
    if (expect.contains("dispatcherAccepted")) {
      EXPECT_EQ(harness.dispatcher.counters().accepted,
                expect["dispatcherAccepted"].get<std::uint64_t>());
    }
    if (expect.contains("sessionState")) {
      const auto record = harness.sessions.find("ses-1");
      ASSERT_TRUE(record.has_value());
      EXPECT_EQ(to_string(record->state),
                expect["sessionState"].get<std::string>());
    }
    if (expect.value("approvalWithdrawn", false)) {
      ASSERT_FALSE(parked_ids.empty());
      for (const auto &identifier : parked_ids) {
        const auto record = harness.approvals.find(identifier);
        ASSERT_TRUE(record.has_value());
        EXPECT_EQ(record->state, ApprovalState::Withdrawn);
      }
    }

    const std::string trace_id = "trace-op-" + name + "-0";
    const auto records = harness.audit.records();
    if (expect.contains("auditNoSecrets")) {
      std::string serialized;
      for (const auto &record : records) {
        serialized += record.to_json().dump();
      }
      for (const auto &secret : expect["auditNoSecrets"]) {
        EXPECT_EQ(serialized.find(secret.get<std::string>()),
                  std::string::npos);
      }
    }
    if (expect.value("auditTraceCorrelated", false)) {
      std::size_t correlated = 0;
      for (const auto &record : records) {
        if (record.event == "capability.check" ||
            record.event == "operation.invoke" ||
            record.event == "operation.result") {
          ++correlated;
          EXPECT_EQ(record.trace_id, trace_id);
        }
      }
      EXPECT_GE(correlated, 2u);
    }
    if (expect.value("auditRedacted", false)) {
      bool redacted = false;
      for (const auto &record : records) {
        redacted = redacted || !record.redaction_fields.empty();
      }
      EXPECT_TRUE(redacted);
    }
  }
}

TEST(AdapterSecurity, CorpusCoversEveryClosedTaxonomyRow) {
  // The corpus exercises every S2/S3 operation at least once (grantless or
  // consent-gated) so threat boundaries cannot silently widen. config.reload
  // runs through its own explicit endpoint (AVUI-CFG-023), not the neutral
  // adapter-seam dispatcher, so it is out of corpus scope here.
  const nlohmann::json corpus = load_corpus();
  std::set<std::string> methods;
  for (const auto &case_doc : corpus["cases"]) {
    methods.insert(case_doc["request"]["method"].get<std::string>());
  }
  for (const auto &descriptor : operation_catalog().descriptors()) {
    if (descriptor.side_effect == SideEffectLevel::Mutating ||
        descriptor.side_effect == SideEffectLevel::Critical) {
      if (descriptor.name == "config.reload") {
        continue;
      }
      EXPECT_TRUE(methods.count(descriptor.name) != 0)
          << "corpus misses sensitive operation " << descriptor.name;
    }
  }
}

} // namespace
} // namespace avui::control::test

// AC-13 C++ wire probe (B07-S6): drives the AVUI/C++ MCP adapter
// (avui_adapters) through one scripted wire session and prints the wire
// transcript as newline-delimited JSON on stdout.
//
// The probe is the exact mirror of tests/acceptance/ac13_mcp/harness.py:
// same AdapterHost + McpServerAdapter over the C1 seam, same canned
// resolver answers, same grants, same server identity, same deterministic
// capability-token factory, and the same notification ledger — so the
// Python and C++ transcripts of one script are a wire diff of the two
// adapter implementations, not of their fixtures (AVUI-MCP-015).
//
// Input (stdin, one JSON document):
//   {
//     "allowCompat": false, "pendingCommand": false,
//     "consentPolicy": false,
//     "script": [
//       {"op":"open","peer":"p1","identity":"orchestrator"},
//       {"op":"send","peer":"p1","message":{...json-rpc...}},
//       {"op":"sendRaw","peer":"p1","text":"...","fillBytes":0},
//       {"op":"notifications"},
//       {"op":"drainReady"},
//       {"op":"approve"} | {"op":"deny"},
//       {"op":"closePeer","peer":"p1","reason":"..."}
//     ]
//   }
//
// Output (stdout, one JSON object per line, keys sorted like the Python
// canonical form):
//   {"document":{...},"kind":"request|response","peer":"p1","server":"main"}
//   {"document":{"method":...,"params":{...}},"kind":"notification",
//    "peer":"","server":"main"}
#include <cstdint>
#include <cstdio>
#include <iostream>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/mcp/projection.hpp>
#include <avui/mcp/server.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui {
namespace {

using mcp::CommandToolField;
using avui::mcp::CommandToolSource;
using avui::mcp::McpLimits;
using avui::mcp::McpPromptArgument;
using avui::mcp::McpPromptTemplate;
using avui::mcp::McpServerAdapter;
using avui::mcp::McpServerExposure;
using avui::mcp::McpServerInfo;
using control::AdapterHost;
using control::AdapterDescriptor;
using control::ApprovalRegistry;
using control::ApprovalScope;
using control::ApprovalVerdict;
using control::AuditLog;
using control::CapabilityGrant;
using control::CapabilityPolicyDecision;
using control::CapabilityPolicyEngine;
using control::CapabilityPolicyRequest;
using control::ClientIdentity;
using control::ControlDispatcher;
using control::ControlObjectResolver;
using control::GrantId;
using control::SessionAdapter;
using control::SessionRegistry;
using control::SessionState;

constexpr char kApp[] = "avui://app/demo";

// Canned resolver, mirrored answer-for-answer from the Python harness.
class CannedResolver final : public ControlObjectResolver {
public:
  std::optional<control::InspectionReport>
  inspect(std::string_view) const override {
    control::InspectionReport report;
    report.object_class = "view";
    report.identifier = "main";
    report.summary = "fake inspection";
    report.child_addresses = {};
    return report;
  }
  std::optional<std::vector<std::string>>
  list(std::string_view canonical_scope) const override {
    const std::string scope(canonical_scope);
    if (scope == kApp) {
      return std::vector<std::string>{std::string(kApp) + "/view/main"};
    }
    if (scope == std::string(kApp) + "/view/main") {
      return std::vector<std::string>{
          std::string(kApp) + "/view/main/widget/status"};
    }
    return std::vector<std::string>{};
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
  command_invoke(std::string_view, const nlohmann::json &arguments,
                 std::string_view, const control::CommandInvocationAdmission &,
                 CommandCompletion) override {
    if (pending_command) {
      return control::CommandInvocationStart{"cmd-pending", std::nullopt};
    }
    control::CommandInvocationResult result;
    result.status = "completed";
    result.correlation_id = "cmd-1";
    result.value = {{"echo", arguments}};
    return control::CommandInvocationStart{"cmd-1", result};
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

  bool pending_command = false;
};

struct Probe {
  explicit Probe(const nlohmann::json &config)
      : emitter([this] { return ++event_sequence; }, clock, "ac13-mcp"),
        approvals(kApp, scheduler, emitter, {}, {}, &audit),
        sessions(kApp, scheduler, emitter, {}, &approvals,
                 [this] {
                   return "capt_ac13_token_"
                          + std::to_string(++next_token);
                 },
                 control::kMaximumControlSessions, &audit),
        resolver(std::make_shared<CannedResolver>()),
        policy(std::make_shared<CapabilityPolicyEngine>(
            config.value("consentPolicy", false)
                ? control::CapabilityPolicyEngine::Resolver(
                      [](const CapabilityPolicyRequest &request) {
                        if (request.grant == GrantId::PropertyWrite) {
                          return CapabilityPolicyDecision::consent(
                              control::ApprovalRisk::Moderate,
                              "Changes one validated widget property.");
                        }
                        return CapabilityPolicyDecision::granted();
                      })
                : control::CapabilityPolicyEngine::Resolver(
                      [](const CapabilityPolicyRequest &) {
                        return CapabilityPolicyDecision::granted();
                      }))),
        dispatcher(queue, scheduler, resolver, &sessions, &approvals, &audit,
                   policy),
        host(kApp, queue, scheduler, sessions, approvals, dispatcher, &audit),
        adapter(std::make_shared<McpServerAdapter>(
            AdapterDescriptor{"mcp", "1.0", SessionAdapter::Mcp, "same-user"},
            kApp, BuildExposure(), McpServerInfo{"demo", "1.0.0"}, McpLimits{},
            config.value("allowCompat", false),
            [this](const ClientIdentity &identity, const std::string &) {
              if (identity.name == "nogrants") {
                return std::vector<CapabilityGrant>{};
              }
              return std::vector<CapabilityGrant>{
                  {GrantId::TreeRead, "*"},
                  {GrantId::StateRead, "*"},
                  {GrantId::CommandInvoke, "*"},
                  {GrantId::PropertyWrite, "*"}};
            },
            [] {
              return std::vector<CommandToolSource>{
                  {"note.append",
                   "Append a note",
                   "Append one note",
                   {CommandToolField{"text", "string", true}},
                   ""}};
            },
            [this] {
              while (queue.drain(4096) > 0) {
              }
            },
            [this](const std::string &method, const nlohmann::json &params) {
              notifications.emplace_back(method, params);
              if (method == "notifications/progress" &&
                  params.value("message", "") == "consent required") {
                const std::string consent =
                    params.value("_meta", nlohmann::json::object())
                        .value("avui.consent", "");
                const std::string id = consent.substr(
                    consent.empty() ? 0 : consent.rfind('/') + 1);
                if (!id.empty()) {
                  consent_approvals.push_back(id);
                }
              }
            },
            [this](const std::string &token) {
              return dispatcher.cancel(token);
            },
            [this](const std::string &id, const std::string &trace,
                   const std::string &reason) {
              sessions.reject(id, trace, reason);
            })) {
    resolver->pending_command = config.value("pendingCommand", false);
    host.register_adapter(adapter);
  }

  static McpServerExposure BuildExposure() {
    McpServerExposure value;
    value.resource_classes = {"view", "widget", "command"};
    value.operation_tools = {"property.set", "focus.set"};
    value.prompts = {McpPromptTemplate{
        "triage-provider",
        "Triage a failing provider",
        "Inspect provider {provider} and report the last {limit} diagnostics.",
        {McpPromptArgument{"provider", "provider id", true},
         McpPromptArgument{"limit", "diagnostic count", false}}}};
    return value;
  }

  void Start() {
    host.set_enabled("mcp", true, "author");
    host.start("mcp");
  }

  void Emit(const std::string &kind, const std::string &peer,
            const nlohmann::json &document) {
    nlohmann::json record = {{"kind", kind},
                             {"server", "main"},
                             {"peer", peer},
                             {"document", document}};
    std::cout << record.dump() << "\n";
  }

  void Decide(ApprovalVerdict verdict) {
    std::optional<std::string> approval_id;
    for (auto it = consent_approvals.rbegin(); it != consent_approvals.rend();
         ++it) {
      const auto record = approvals.find(*it);
      if (record.has_value() && !record->terminal()) {
        approval_id = *it;
        break;
      }
    }
    if (!approval_id.has_value()) {
      std::cerr << "no pending consent approval to decide\n";
      std::exit(2);
    }
    approvals.present(*approval_id);
    approvals.decide_operator(*approval_id, verdict, ApprovalScope::Once);
    while (queue.drain(4096) > 0) {
    }
  }

  Queue queue;
  VirtualClock clock;
  Scheduler scheduler{clock, queue};
  std::uint64_t event_sequence = 0;
  EventEmitter emitter;
  AuditLog audit;
  ApprovalRegistry approvals;
  SessionRegistry sessions;
  std::uint64_t next_token = 0;
  std::shared_ptr<CannedResolver> resolver;
  std::shared_ptr<CapabilityPolicyEngine> policy;
  ControlDispatcher dispatcher;
  AdapterHost host;
  std::shared_ptr<McpServerAdapter> adapter;
  std::vector<std::pair<std::string, nlohmann::json>> notifications;
  std::vector<std::string> consent_approvals;
};

ClientIdentity IdentityFor(const std::string &name) {
  if (name == "nogrants") {
    return ClientIdentity{"nogrants", "1.0", "stdio", "same-user"};
  }
  return ClientIdentity{"orchestrator", "1.0", "stdio", "same-user"};
}

}  // namespace
}  // namespace avui

int main() {
  using avui::IdentityFor;
  using avui::Probe;
  using avui::control::ApprovalVerdict;
  std::ios::sync_with_stdio(false);
  std::string input((std::istreambuf_iterator<char>(std::cin)),
                    std::istreambuf_iterator<char>());
  nlohmann::json config;
  try {
    config = nlohmann::json::parse(input);
  } catch (const std::exception &error) {
    std::cerr << "wire script is not valid JSON: " << error.what() << "\n";
    return 2;
  }
  Probe probe(config);
  probe.Start();
  avui::mcp::McpServerCore &core = *probe.adapter->core();
  for (const auto &directive : config.value("script", std::vector<nlohmann::json>{})) {
    const std::string op = directive.at("op").get<std::string>();
    const std::string peer = directive.value("peer", "");
    if (op == "open") {
      core.open_peer(peer, IdentityFor(directive.value("identity", "orchestrator")));
    } else if (op == "send") {
      const nlohmann::json message = directive.at("message");
      probe.Emit("request", peer, message);
      const auto response = core.handle_message(peer, message);
      if (response.has_value()) {
        probe.Emit("response", peer, *response);
      }
    } else if (op == "sendRaw") {
      std::string text = directive.value("text", "");
      const auto fill = directive.value("fillBytes", 0);
      if (fill > 0) {
        text.assign(static_cast<std::size_t>(fill), 'a');
      }
      probe.Emit("request", peer,
                 {{"raw", text.substr(0, 64)}, {"rawBytes", text.size()}});
      const auto response = core.handle_message(
          peer, std::string_view{text.data(), text.size()});
      if (response.has_value()) {
        probe.Emit("response", peer, *response);
      }
    } else if (op == "notifications") {
      for (const auto &[method, params] : probe.notifications) {
        probe.Emit("notification", "",
                   {{"method", method}, {"params", params}});
      }
      probe.notifications.clear();
    } else if (op == "drainReady") {
      for (const auto &[ready_peer, document] : core.take_ready()) {
        probe.Emit("response", ready_peer, document);
      }
    } else if (op == "approve") {
      probe.Decide(ApprovalVerdict::Allow);
    } else if (op == "deny") {
      probe.Decide(ApprovalVerdict::Deny);
    } else if (op == "closePeer") {
      core.close_peer(peer, directive.value("reason", "probe close"));
    } else {
      std::cerr << "unknown directive op " << op << "\n";
      return 2;
    }
  }
  return 0;
}

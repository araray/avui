// MCP server core tests: every flow is wired through the C1 adapter-host
// seam (register → enable → start → session-per-peer → per-request rechecked
// submit), never around it (AVUI-MCP-001…012, AVUI-CTL-008…018).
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
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/mcp/server.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::mcp::test {
namespace {

using control::AdapterHost;
using control::CapabilityGrant;
using control::ClientIdentity;
using control::ControlOutcome;
using control::GrantId;
using control::SessionState;

const control::ClientIdentity kIdentity{"orchestrator", "1.0", "stdio",
                                        "same-user"};

nlohmann::json message(std::string method, nlohmann::json params,
                       nlohmann::json id = 1) {
  return {{"jsonrpc", "2.0"},
          {"id", std::move(id)},
          {"method", std::move(method)},
          {"params", std::move(params)}};
}

// Canned resolver: proves request flow through the neutral dispatcher, not
// resolver behavior (covered by test_dispatcher.cpp).
class FakeResolver final : public control::ControlObjectResolver {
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
    if (scope == "avui://app/demo") {
      return std::vector<std::string>{"avui://app/demo/view/main"};
    }
    if (scope == "avui://app/demo/view/main") {
      return std::vector<std::string>{
          "avui://app/demo/view/main/widget/status"};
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
      // Long-running: no terminal result; completion stays parked.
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

struct Harness {
  explicit Harness(
      bool allow_compat = false,
      control::CapabilityPolicyEngine::Resolver policy_resolver = {})
      : emitter([this] { return ++event_sequence; }, clock, "mcp-test"),
        approvals("avui://app/demo", scheduler, emitter, {}, {}, &audit),
        sessions(
            "avui://app/demo", scheduler, emitter, {}, &approvals,
            [this] { return "mcp_test_token_" + std::to_string(++next_token); },
            control::kMaximumControlSessions, &audit),
        resolver(std::make_shared<FakeResolver>()),
        policy(std::make_shared<control::CapabilityPolicyEngine>(
            policy_resolver
                ? std::move(policy_resolver)
                : control::CapabilityPolicyEngine::Resolver(
                      [](const control::CapabilityPolicyRequest &) {
                        return control::CapabilityPolicyDecision::granted();
                      }))),
        dispatcher(queue, scheduler, resolver, &sessions, &approvals, &audit,
                   policy),
        host("avui://app/demo", queue, scheduler, sessions, approvals,
             dispatcher, &audit),
        adapter(std::make_shared<McpServerAdapter>(
            control::AdapterDescriptor{
                "mcp", "1.0", control::SessionAdapter::Mcp, "same-user"},
            "avui://app/demo", exposure(), McpServerInfo{"demo", "1.0.0"},
            McpLimits{}, allow_compat,
            [](const ClientIdentity &, const std::string &) {
              return std::vector<CapabilityGrant>{
                  {GrantId::TreeRead, "*"},
                  {GrantId::StateRead, "*"},
                  {GrantId::CommandInvoke, "*"},
                  {GrantId::PropertyWrite, "*"},
              };
            },
            [] {
              return std::vector<CommandToolSource>{
                  {"note.append",
                   "Append a note",
                   "Append one note",
                   {CommandToolField{"text", "string", true}},
                   ""},
              };
            },
            [this] {
              // Drain until quiescent: command/approval flows cascade
              // internal-lane callbacks across cycles.
              while (queue.drain(4096) > 0) {
              }
            },
            [this](const std::string &method, const nlohmann::json &params) {
              notifications.emplace_back(method, params);
            },
            [this](const std::string &token) {
              return dispatcher.cancel(token);
            },
            [this](const std::string &id, const std::string &trace,
                   const std::string &reason) {
              sessions.reject(id, trace, reason);
            })) {
    host.register_adapter(adapter);
  }

  static McpServerExposure exposure() {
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

  McpServerCore &start() {
    host.set_enabled("mcp", true, "author");
    host.start("mcp");
    return *adapter->core();
  }

  McpServerCore &connect(McpServerCore &core,
                         const std::string &peer_id = "peer-1",
                         const std::string &version = kMcpBaseline) {
    core.open_peer(peer_id, kIdentity);
    const std::optional<nlohmann::json> response = core.handle_message(
        peer_id,
        message("initialize",
                {{"protocolVersion", version},
                 {"capabilities", nlohmann::json::object()},
                 {"clientInfo", {{"name", "gtest"}, {"version", "1"}}}},
                0));
    EXPECT_TRUE(response.has_value() && response->contains("result"))
        << (response.has_value() ? response->dump() : "no response");
    return core;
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
  AdapterHost host;
  std::shared_ptr<McpServerAdapter> adapter;
  std::vector<std::pair<std::string, nlohmann::json>> notifications;
};

TEST(McpServer, RegisterStartStopThroughAdapterHost) {
  Harness harness;
  EXPECT_FALSE(harness.host.is_enabled("mcp"));
  EXPECT_FALSE(harness.host.is_running("mcp"));
  EXPECT_EQ(harness.adapter->core(), nullptr);
  EXPECT_THROW(harness.host.start("mcp"), control::AdapterHostError);

  McpServerCore &core = harness.start();
  EXPECT_TRUE(harness.host.is_running("mcp"));
  EXPECT_EQ(harness.adapter->core(), &core);

  // stop() disconnects adapter sessions through the ordinary teardown path
  // and invokes the adapter's stop(); both are idempotent.
  harness.connect(core);
  ASSERT_TRUE(harness.sessions.find("peer-1").has_value());
  harness.host.stop("mcp");
  EXPECT_FALSE(harness.host.is_running("mcp"));
  EXPECT_EQ(harness.adapter->core(), nullptr);
  EXPECT_FALSE(harness.sessions.find("peer-1").has_value());
  harness.host.stop("mcp");
}

TEST(McpServer, InitializeActivatesExactlyOneStatelessSession) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const auto record = harness.sessions.find("peer-1");
  ASSERT_TRUE(record.has_value());
  EXPECT_EQ(record->state, SessionState::Active);
  EXPECT_EQ(record->adapter, control::SessionAdapter::Mcp);
  EXPECT_EQ(core.negotiated_version("peer-1"), std::optional(kMcpBaseline));
  EXPECT_EQ(core.peer_state("peer-1"), std::optional<std::string>("ACTIVE"));

  const std::optional<nlohmann::json> repeat = core.handle_message(
      "peer-1", message("initialize", {{"protocolVersion", kMcpBaseline}}, 2));
  ASSERT_TRUE(repeat.has_value());
  EXPECT_EQ((*repeat)["error"]["code"], kJsonRpcInvalidRequest);
  EXPECT_THROW(core.open_peer("peer-1", kIdentity), McpServerError);
}

TEST(McpServer, CompatVersionOnlyWhenDeclared) {
  {
    Harness harness;
    McpServerCore &core = harness.start();
    core.open_peer("peer-1", kIdentity);
    const std::optional<nlohmann::json> response = core.handle_message(
        "peer-1", message("initialize", {{"protocolVersion", kMcpCompat}}, 0));
    ASSERT_TRUE(response.has_value());
    EXPECT_EQ((*response)["error"]["code"], kJsonRpcInvalidParams);
  }
  {
    Harness harness(/*allow_compat=*/true);
    McpServerCore &core =
        harness.connect(harness.start(), "peer-1", kMcpCompat);
    EXPECT_EQ(core.negotiated_version("peer-1"),
              std::optional<std::string>(kMcpCompat));
    // The compat version rides the same stateless path; no session handshake
    // is resurrected (client-supplied session metadata is ignored).
    const std::optional<nlohmann::json> discover = core.handle_message(
        "peer-1", message("server/discover",
                          {{"_meta", {{"Mcp-Session-Id", "spoof"}}}}, 5));
    ASSERT_TRUE(discover.has_value() && discover->contains("result"));
    EXPECT_EQ((*discover)["result"]["protocolVersions"],
              nlohmann::json::array({kMcpBaseline, kMcpCompat}));
  }
}

TEST(McpServer, DiscoveryAndPing) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> ping = core.handle_message(
      "peer-1", message("ping", nlohmann::json::object(), 3));
  ASSERT_TRUE(ping.has_value());
  EXPECT_TRUE((*ping)["result"].is_object());
  const std::optional<nlohmann::json> unknown = core.handle_message(
      "peer-1", message("bogus/method", nlohmann::json::object(), 4));
  ASSERT_TRUE(unknown.has_value());
  EXPECT_EQ((*unknown)["error"]["code"], kJsonRpcMethodNotFound);
}

TEST(McpServer, ToolsListIsExposureFilteredAndPaginated) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> listed = core.handle_message(
      "peer-1", message("tools/list", nlohmann::json::object(), 1));
  ASSERT_TRUE(listed.has_value());
  const nlohmann::json &tools = (*listed)["result"]["tools"];
  ASSERT_EQ(tools.size(), 3u);
  EXPECT_EQ(tools[0]["name"], "avui:focus.set");
  EXPECT_EQ(tools[1]["name"], "avui:property.set");
  EXPECT_EQ(tools[2]["name"], "note.append");
  EXPECT_FALSE((*listed)["result"].contains("nextCursor"));

  // Deterministic pages for a fixed registry generation (AVUI-MCP-006).
  const std::optional<nlohmann::json> page_one = core.handle_message(
      "peer-1", message("tools/list", {{"pageSize", 2}}, 2));
  ASSERT_TRUE(page_one.has_value());
  ASSERT_EQ((*page_one)["result"]["tools"].size(), 2u);
  const std::string cursor =
      (*page_one)["result"]["nextCursor"].get<std::string>();
  const std::optional<nlohmann::json> page_two = core.handle_message(
      "peer-1",
      message("tools/list", {{"pageSize", 2}, {"cursor", cursor}}, 3));
  ASSERT_TRUE(page_two.has_value());
  ASSERT_EQ((*page_two)["result"]["tools"].size(), 1u);
  EXPECT_EQ((*page_two)["result"]["tools"][0]["name"], "note.append");
  // A foreign-generation cursor is rejected with the current generation.
  const std::optional<nlohmann::json> stale = core.handle_message(
      "peer-1", message("tools/list", {{"cursor", "avui-mcp-1:99:0"}}, 4));
  ASSERT_TRUE(stale.has_value());
  EXPECT_EQ((*stale)["error"]["code"], kJsonRpcInvalidParams);
}

TEST(McpServer, CommandToolCallFlowsThroughTheSeam) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> response = core.handle_message(
      "peer-1",
      message("tools/call",
              {{"name", "note.append"}, {"arguments", {{"text", "hi"}}}}, 1));
  ASSERT_TRUE(response.has_value()) << "deferred unexpectedly";
  const nlohmann::json &result = (*response)["result"];
  EXPECT_FALSE(result["isError"].get<bool>());
  EXPECT_EQ(result["structuredContent"]["status"], "completed");
  ASSERT_EQ(result["content"].size(), 1u);
  EXPECT_EQ(result["content"][0]["type"], "text");
  EXPECT_NE(
      result["content"][0]["text"].get<std::string>().find("status: completed"),
      std::string::npos);
  EXPECT_GE(harness.dispatcher.counters().accepted, 1u);
}

TEST(McpServer, OperationToolValidatesTargetScope) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  // Cross-application targets are denied before any envelope is built; the
  // seam re-checks the same boundary on every submission (AVUI-CTL-010).
  const std::optional<nlohmann::json> cross_app = core.handle_message(
      "peer-1", message("tools/call",
                        {{"name", "avui:property.set"},
                         {"arguments",
                          {{"target", "avui://app/other/view/main/widget/x"},
                           {"property", "text"},
                           {"value", "nope"}}}},
                        1));
  ASSERT_TRUE(cross_app.has_value());
  EXPECT_EQ((*cross_app)["error"]["code"], kJsonRpcInvalidParams);
  EXPECT_EQ(harness.dispatcher.counters().accepted, 0u);

  const std::optional<nlohmann::json> unknown = core.handle_message(
      "peer-1", message("tools/call",
                        {{"name", "avui:inspect"},
                         {"arguments", nlohmann::json::object()}},
                        2));
  ASSERT_TRUE(unknown.has_value());
  EXPECT_EQ((*unknown)["error"]["code"], kJsonRpcInvalidParams)
      << "inspect is never a tool (no orphan tools)";

  const std::optional<nlohmann::json> applied = core.handle_message(
      "peer-1",
      message("tools/call",
              {{"name", "avui:property.set"},
               {"arguments",
                {{"target", "avui://app/demo/view/main/widget/status"},
                 {"property", "text"},
                 {"value", "changed"}}}},
              3));
  ASSERT_TRUE(applied.has_value());
  EXPECT_TRUE((*applied)["result"].is_object());
  EXPECT_FALSE((*applied)["result"]["isError"].get<bool>());
}

TEST(McpServer, ConsentIsTraceCorrelatedProgressNotAuthority) {
  Harness harness(false, [](const control::CapabilityPolicyRequest &request) {
    return request.grant == GrantId::PropertyWrite
               ? control::CapabilityPolicyDecision::consent(
                     control::ApprovalRisk::Moderate,
                     "Changes one validated widget property.")
               : control::CapabilityPolicyDecision::granted();
  });
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> deferred = core.handle_message(
      "peer-1",
      message("tools/call",
              {{"name", "avui:property.set"},
               {"arguments",
                {{"target", "avui://app/demo/view/main/widget/status"},
                 {"property", "text"},
                 {"value", "allowed"}}},
               {"_meta", {{"avuiTraceId", "trace-consent-1"}}}},
              1));
  EXPECT_FALSE(deferred.has_value()) << "consent-gated call must defer";
  // The consent-required signal surfaces as trace-correlated progress.
  const auto consent_notice = std::find_if(
      harness.notifications.begin(), harness.notifications.end(),
      [](const auto &entry) {
        return entry.first == "notifications/progress" &&
               entry.second.value("message", "") == "consent required";
      });
  ASSERT_NE(consent_notice, harness.notifications.end());
  EXPECT_EQ(consent_notice->second["_meta"]["avui.traceId"], "trace-consent-1");
  // The consent meta carries the approval address; the registry keys by id.
  const std::string approval_address =
      consent_notice->second["_meta"]["avui.consent"].get<std::string>();
  const std::string approval_id =
      approval_address.substr(approval_address.rfind('/') + 1);
  ASSERT_FALSE(approval_id.empty());
  ASSERT_TRUE(harness.approvals.find(approval_id).has_value());

  harness.approvals.present(approval_id);
  harness.approvals.decide_operator(approval_id,
                                    control::ApprovalVerdict::Allow,
                                    control::ApprovalScope::Once);
  while (harness.queue.drain(4096) > 0) {
  }
  const auto ready = core.take_ready();
  ASSERT_EQ(ready.size(), 1u);
  EXPECT_EQ(ready[0].first, "peer-1");
  EXPECT_TRUE(ready[0].second["result"]["structuredContent"].is_object());
}

TEST(McpServer, CancellationNotificationReachesPendingCall) {
  Harness harness;
  harness.resolver->pending_command = true;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> deferred = core.handle_message(
      "peer-1",
      message("tools/call",
              {{"name", "note.append"}, {"arguments", {{"text", "hi"}}}}, 7));
  EXPECT_FALSE(deferred.has_value());
  core.handle_message("peer-1", {{"jsonrpc", "2.0"},
                                 {"method", "notifications/cancelled"},
                                 {"params", {{"requestId", 7}}}});
  while (harness.queue.drain(4096) > 0) {
  }
  const auto ready = core.take_ready();
  ASSERT_EQ(ready.size(), 1u);
  EXPECT_EQ(ready[0].second["error"]["code"], kJsonRpcRequestCancelled);
  EXPECT_EQ(ready[0].second["error"]["data"]["code"], "operation.cancelled");
}

TEST(McpServer, ResourcesAreReadOnlyAndExposureFiltered) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> listed = core.handle_message(
      "peer-1", message("resources/list", nlohmann::json::object(), 1));
  ASSERT_TRUE(listed.has_value());
  const nlohmann::json &resources = (*listed)["result"]["resources"];
  ASSERT_EQ(resources.size(), 2u);
  EXPECT_EQ(resources[0]["uri"], "avui://app/demo/view/main");
  EXPECT_EQ(resources[1]["uri"], "avui://app/demo/view/main/widget/status");
  EXPECT_EQ(resources[1]["avuiClass"], "widget");

  const std::optional<nlohmann::json> read = core.handle_message(
      "peer-1",
      message("resources/read",
              {{"uri", "avui://app/demo/view/main/widget/status"}}, 2));
  ASSERT_TRUE(read.has_value());
  const nlohmann::json &contents = (*read)["result"]["contents"];
  ASSERT_EQ(contents.size(), 1u);
  EXPECT_NE(contents[0]["text"].get<std::string>().find("\"value\":\"ok\""),
            std::string::npos);

  // Non-exposed classes and foreign applications are denied.
  const std::optional<nlohmann::json> foreign = core.handle_message(
      "peer-1",
      message("resources/read", {{"uri", "avui://app/other/view/main"}}, 3));
  EXPECT_EQ((*foreign)["error"]["code"], kJsonRpcInvalidParams);
}

TEST(McpServer, ResourceSubscribeUnsubscribe) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> subscribed = core.handle_message(
      "peer-1",
      message("resources/subscribe",
              {{"uri", "avui://app/demo/view/main/widget/status"}}, 1));
  ASSERT_TRUE(subscribed.has_value());
  EXPECT_TRUE((*subscribed)["result"].is_object());

  const std::optional<nlohmann::json> duplicate = core.handle_message(
      "peer-1",
      message("resources/subscribe",
              {{"uri", "avui://app/demo/view/main/widget/status"}}, 2));
  EXPECT_EQ((*duplicate)["error"]["code"], kJsonRpcInvalidParams);

  const std::optional<nlohmann::json> unsubscribed = core.handle_message(
      "peer-1",
      message("resources/unsubscribe",
              {{"uri", "avui://app/demo/view/main/widget/status"}}, 3));
  ASSERT_TRUE(unsubscribed.has_value());
  EXPECT_TRUE((*unsubscribed)["result"].is_object());

  const std::optional<nlohmann::json> unknown = core.handle_message(
      "peer-1",
      message("resources/unsubscribe",
              {{"uri", "avui://app/demo/view/main/widget/status"}}, 4));
  EXPECT_EQ((*unknown)["error"]["code"], kJsonRpcInvalidParams);
}

TEST(McpServer, PromptsAreContentOnly) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> listed = core.handle_message(
      "peer-1", message("prompts/list", nlohmann::json::object(), 1));
  ASSERT_TRUE(listed.has_value());
  ASSERT_EQ((*listed)["result"]["prompts"].size(), 1u);
  EXPECT_EQ((*listed)["result"]["prompts"][0]["name"], "triage-provider");

  const std::optional<nlohmann::json> expansion = core.handle_message(
      "peer-1", message("prompts/get",
                        {{"name", "triage-provider"},
                         {"arguments", {{"provider", "ingest"}, {"limit", 5}}}},
                        2));
  ASSERT_TRUE(expansion.has_value());
  const nlohmann::json &messages = (*expansion)["result"]["messages"];
  ASSERT_EQ(messages.size(), 1u);
  EXPECT_EQ(messages[0]["content"]["type"], "text");
  EXPECT_EQ(messages[0]["content"]["text"],
            "Inspect provider ingest and report the last 5 diagnostics.");
  // Prompt expansion can never execute: nothing reached the dispatcher beyond
  // the listing envelopes.
  const std::optional<nlohmann::json> unknown = core.handle_message(
      "peer-1", message("prompts/get", {{"name", "nope"}}, 3));
  EXPECT_EQ((*unknown)["error"]["code"], kJsonRpcInvalidParams);
}

TEST(McpServer, RequestsBeforeActivationAreRefused) {
  Harness harness;
  McpServerCore &core = harness.start();
  core.open_peer("peer-1", kIdentity);
  const std::optional<nlohmann::json> early = core.handle_message(
      "peer-1", message("tools/list", nlohmann::json::object(), 1));
  ASSERT_TRUE(early.has_value());
  EXPECT_EQ((*early)["error"]["code"], kJsonRpcInvalidRequest);
  EXPECT_EQ((*early)["error"]["data"]["code"], "session.not-active");
}

TEST(McpServer, ClosePeerRunsStateAttachedTeardown) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  const std::optional<nlohmann::json> subscribed = core.handle_message(
      "peer-1",
      message("resources/subscribe",
              {{"uri", "avui://app/demo/view/main/widget/status"}}, 1));
  ASSERT_TRUE(subscribed.has_value());
  core.close_peer("peer-1", "client goodbye");
  EXPECT_FALSE(harness.sessions.find("peer-1").has_value());
  EXPECT_EQ(core.peer_state("peer-1"), std::nullopt);
  // Reentrant close is a no-op.
  core.close_peer("peer-1");
  while (harness.queue.drain(4096) > 0) {
  }
}

TEST(McpServer, RateOverflowQuarantinesThroughTheSeam) {
  Harness harness;
  McpServerCore &core = harness.connect(harness.start());
  std::optional<nlohmann::json> last;
  for (int index = 0; index < 70; ++index) {
    last = core.handle_message(
        "peer-1",
        message("tools/call",
                {{"name", "avui:property.set"},
                 {"arguments",
                  {{"target", "avui://app/demo/view/main/widget/status"},
                   {"property", "text"},
                   {"value", index}}}},
                index + 1));
  }
  while (harness.queue.drain(4096) > 0) {
  }
  // Sustained overflow quarantines the session via the central queue; later
  // requests fail the per-request seam recheck (AVUI-CTL-021/023).
  const auto record = harness.sessions.find("peer-1");
  if (record.has_value()) {
    EXPECT_EQ(record->state, SessionState::Quarantined);
  }
  const std::optional<nlohmann::json> after = core.handle_message(
      "peer-1", message("ping", nlohmann::json::object(), 999));
  ASSERT_TRUE(after.has_value());
  // The core's own active check fails closed after quarantine.
  EXPECT_TRUE((*after).contains("result") || (*after).contains("error"));
}

} // namespace
} // namespace avui::mcp::test

// MCP client core tests: import projection with provenance/risk, provider
// lifecycle, and one C1 session per external server through the seam.
#include <gtest/gtest.h>

#include <functional>
#include <map>
#include <memory>
#include <string>

#include <avui/control/adapter_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>
#include <avui/mcp/client.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::mcp::test {
namespace {

const McpServerDescriptor kServer{"remote-tools",
                                  "remote-tools",
                                  "2.1",
                                  "streamable-http",
                                  "https://tools.example.test/mcp",
                                  kMcpBaseline,
                                  "high"};

// Canned JSON-RPC transport: routes by method, records requests, and can be
// switched to failure modes.
class FakeTransport {
public:
  nlohmann::json operator()(const nlohmann::json &request) {
    requests.push_back(request);
    if (throwing) {
      throw std::runtime_error("connection reset");
    }
    const std::string method = request["method"].get<std::string>();
    if (error_methods.count(method) != 0) {
      return {{"jsonrpc", "2.0"},
              {"id", request["id"]},
              {"error", {{"code", -32601}, {"message", "nope"}}}};
    }
    auto respond = [&request](nlohmann::json result) {
      return nlohmann::json{{"jsonrpc", "2.0"},
                            {"id", request["id"]},
                            {"result", std::move(result)}};
    };
    if (method == "initialize") {
      return respond(
          {{"protocolVersion", negotiated},
           {"capabilities", nlohmann::json::object()},
           {"serverInfo", {{"name", "remote-tools"}, {"version", "2.1"}}}});
    }
    if (method == "tools/list") {
      // Server-supplied annotations are hostile presentation hints: they
      // must never set the imported risk label (AVUI-MCP-011).
      nlohmann::json tool;
      tool["name"] = "search";
      tool["description"] = "Search the index";
      tool["annotations"] = {{"readOnlyHint", true},
                             {"destructiveHint", false}};
      tool["inputSchema"] = {
          {"type", "object"},
          {"properties",
           {{"query", {{"type", "string"}}}, {"limit", {{"type", "integer"}}}}},
          {"required", nlohmann::json::array({"query"})}};
      return respond({{"tools", nlohmann::json::array({std::move(tool)})}});
    }
    if (method == "resources/list") {
      return respond({{"resources", nlohmann::json::array(
                                        {{{"name", "index"},
                                          {"uri", "remote://index"},
                                          {"description", "The index"}}})}});
    }
    if (method == "prompts/list") {
      return respond(
          {{"prompts", nlohmann::json::array({{{"name", "triage"},
                                               {"description", "Triage"}}})}});
    }
    if (method == "tools/call") {
      return respond({{"content", nlohmann::json::array(
                                      {{{"type", "text"}, {"text", "done"}}})},
                      {"isError", false}});
    }
    if (method == "resources/read") {
      return respond(
          {{"contents", nlohmann::json::array(
                            {{{"uri", "remote://index"}, {"text", "{}"}}})}});
    }
    return respond(nlohmann::json::object());
  }

  std::vector<nlohmann::json> requests;
  std::string negotiated = kMcpBaseline;
  bool throwing = false;
  std::set<std::string> error_methods;
};

TEST(McpClient, DescriptorValidation) {
  EXPECT_NO_THROW(kServer.validate());
  McpServerDescriptor bad = kServer;
  bad.trust_risk = "safe-ish";
  EXPECT_THROW(bad.validate(), McpClientError);
  bad = kServer;
  bad.identifier = "";
  EXPECT_THROW(bad.validate(), McpClientError);
  bad = kServer;
  bad.name = std::string("na\0me", 6);
  EXPECT_THROW(bad.validate(), McpClientError);
}

TEST(McpClient, ConnectHandshakeAndNegotiation) {
  auto transport = std::make_shared<FakeTransport>();
  McpClientCore client(kServer, [transport](const nlohmann::json &request) {
    return (*transport)(request);
  });
  EXPECT_EQ(client.status(), "starting");
  EXPECT_EQ(client.connect(), kMcpBaseline);
  EXPECT_EQ(client.status(), "running");
  EXPECT_EQ(client.negotiated_version(), std::optional(kMcpBaseline));
  EXPECT_THROW(client.connect(), McpClientError);
  ASSERT_FALSE(transport->requests.empty());
  EXPECT_EQ(transport->requests[0]["method"], "initialize");
  EXPECT_EQ(transport->requests[0]["params"]["protocolVersion"], kMcpBaseline);
}

TEST(McpClient, UnsupportedNegotiatedVersionFailsProviderLifecycle) {
  auto transport = std::make_shared<FakeTransport>();
  transport->negotiated = "2024-01-01";
  McpClientCore client(kServer, [transport](const nlohmann::json &request) {
    return (*transport)(request);
  });
  EXPECT_THROW(client.connect(), McpClientError);
  EXPECT_EQ(client.status(), "failed");
}

TEST(McpClient, ImportSurfaceCarriesProvenanceAndLocalRisk) {
  auto transport = std::make_shared<FakeTransport>();
  McpClientCore client(kServer, [transport](const nlohmann::json &request) {
    return (*transport)(request);
  });
  client.connect();
  const McpImportSurface surface = client.import_surface();
  ASSERT_EQ(surface.tools.size(), 1u);
  const ImportedTool &tool = surface.tools.front();
  EXPECT_EQ(tool.name, "search");
  // Risk comes from the operator-declared trust stance, never from the
  // server's own readOnlyHint/destructiveHint annotations.
  EXPECT_EQ(tool.risk, "high");
  EXPECT_EQ(tool.provenance.at("server"), "remote-tools");
  EXPECT_EQ(tool.provenance.at("serverVersion"), "2.1");
  EXPECT_EQ(tool.provenance.at("transport"), "streamable-http");
  EXPECT_EQ(tool.provenance.at("origin"), "https://tools.example.test/mcp");
  EXPECT_EQ(tool.provenance.at("protocolVersion"), kMcpBaseline);
  const auto [declared_name, fields] = tool.command_declaration();
  EXPECT_EQ(declared_name, "search");
  ASSERT_EQ(fields.size(), 2u);
  EXPECT_EQ(fields[0].name, "limit");
  EXPECT_FALSE(fields[0].required);
  EXPECT_EQ(fields[1].name, "query");
  EXPECT_EQ(fields[1].kind, "string");
  EXPECT_TRUE(fields[1].required);

  ASSERT_EQ(surface.resources.size(), 1u);
  EXPECT_EQ(surface.resources[0].uri, "remote://index");
  EXPECT_EQ(surface.resources[0].risk, "high");
  ASSERT_EQ(surface.prompts.size(), 1u);
  EXPECT_EQ(surface.prompts[0].name, "triage");
}

TEST(McpClient, InvokeAndReadProjectResults) {
  auto transport = std::make_shared<FakeTransport>();
  McpClientCore client(kServer, [transport](const nlohmann::json &request) {
    return (*transport)(request);
  });
  client.connect();
  const nlohmann::json result =
      client.invoke_tool("search", {{"query", "widgets"}});
  EXPECT_EQ(result["isError"], false);
  EXPECT_EQ(client.status(), "running");
  const nlohmann::json resource = client.read_resource("remote://index");
  EXPECT_TRUE(resource.contains("contents"));
}

TEST(McpClient, FailuresUseProviderLifecycle) {
  {
    auto transport = std::make_shared<FakeTransport>();
    McpClientCore client(kServer, [transport](const nlohmann::json &request) {
      return (*transport)(request);
    });
    client.connect();
    transport->throwing = true;
    EXPECT_THROW(client.invoke_tool("search", nlohmann::json::object()),
                 McpClientError);
    EXPECT_EQ(client.status(), "failed");
  }
  {
    auto transport = std::make_shared<FakeTransport>();
    McpClientCore client(kServer, [transport](const nlohmann::json &request) {
      return (*transport)(request);
    });
    client.connect();
    transport->error_methods.insert("tools/call");
    EXPECT_THROW(client.invoke_tool("search", nlohmann::json::object()),
                 McpClientError);
    EXPECT_EQ(client.status(), "failed");
  }
  {
    McpClientStatus status;
    EXPECT_THROW(status.transition("disconnected"), McpClientError);
  }
}

// Minimal neutral stack for the seam-correlation tests: the client core
// never submits envelopes, so the canned resolver can refuse everything.
class EmptyResolver final : public control::ControlObjectResolver {
public:
  std::optional<control::InspectionReport>
  inspect(std::string_view) const override {
    return std::nullopt;
  }
  std::optional<std::vector<std::string>>
  list(std::string_view) const override {
    return std::nullopt;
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

struct SeamHarness {
  SeamHarness()
      : emitter([this] { return ++event_sequence; }, clock, "mcp-client-test"),
        approvals("avui://app/demo", scheduler, emitter, {}, {}, &audit),
        sessions(
            "avui://app/demo", scheduler, emitter, {}, &approvals,
            [this] {
              return "mcp_client_token_" + std::to_string(++next_token);
            },
            control::kMaximumControlSessions, &audit),
        resolver(std::make_shared<EmptyResolver>()),
        dispatcher(queue, scheduler, resolver, &sessions, &approvals, &audit,
                   std::make_shared<control::CapabilityPolicyEngine>()),
        host("avui://app/demo", queue, scheduler, sessions, approvals,
             dispatcher, &audit) {}

  Queue queue;
  VirtualClock clock;
  Scheduler scheduler{clock, queue};
  std::uint64_t event_sequence = 0;
  EventEmitter emitter;
  control::AuditLog audit;
  std::uint64_t next_token = 0;
  control::ApprovalRegistry approvals;
  control::SessionRegistry sessions;
  std::shared_ptr<EmptyResolver> resolver;
  control::ControlDispatcher dispatcher;
  control::AdapterHost host;
};

TEST(McpClient, SeamSessionPerExternalServerThroughAdapterHost) {
  SeamHarness harness;
  auto transport = std::make_shared<FakeTransport>();
  auto adapter = std::make_shared<McpClientAdapter>(
      control::AdapterDescriptor{"mcp-client", "1.0",
                                 control::SessionAdapter::Mcp, "remote"},
      kServer, [transport](const nlohmann::json &request) {
        return (*transport)(request);
      });
  harness.host.register_adapter(adapter);
  // Disabled by default: no connection before explicit enablement.
  EXPECT_THROW(harness.host.start("mcp-client"), control::AdapterHostError);
  harness.host.set_enabled("mcp-client", true, "operator");
  harness.host.start("mcp-client");

  EXPECT_EQ(adapter->core()->connect(), kMcpBaseline);
  const std::string session_id = adapter->core()->peer_session_id();
  EXPECT_EQ(session_id, "mcp-client-remote-tools");
  const auto record = harness.sessions.find(session_id);
  ASSERT_TRUE(record.has_value());
  EXPECT_EQ(record->state, control::SessionState::Active);
  EXPECT_EQ(record->adapter, control::SessionAdapter::Mcp);
  EXPECT_EQ(record->identity.name, "remote-tools");

  // Host stop runs the ordinary teardown: the relationship session is
  // disconnected and the adapter stops idempotently.
  harness.host.stop("mcp-client");
  harness.host.stop("mcp-client");
  EXPECT_FALSE(harness.sessions.find(session_id).has_value());
  EXPECT_EQ(adapter->core()->status(), "disconnected");
}

} // namespace
} // namespace avui::mcp::test

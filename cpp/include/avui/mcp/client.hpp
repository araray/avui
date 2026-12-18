// MCP client-mode projection core: importing external servers.
//
// C++ mirror of python/avui/mcp/client.py. Each authenticated external MCP
// server relationship is represented as one neutral agent session opened
// through the C1 adapter-host seam when a session api is attached
// (AVUI-MCP-012), and imports are projected through the provider/command
// paths: external tools become typed command declarations on a
// provider-backed surface, resources become provider-backed model
// descriptors, and prompts become workflow templates. Importing a server
// changes discovery, never authority: imported tools are invoked as
// command.invoke under the profile's own trust stance and approval overlay
// (AVUI-MCP-010).
//
// Risk labels are assigned by the local import policy as a closed-set label
// derived from the server's declared trust — never copied from
// server-supplied annotations (AVUI-MCP-011). Provenance carries server
// identity, transport, origin, and the negotiated protocol version.
//
// Wire transports are batch B04-MT: the core speaks JSON-RPC through an
// injected transport callable.
#pragma once

#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/adapter_host.hpp>
#include <avui/core/error.hpp>
#include <avui/mcp/projection.hpp>
#include <avui/mcp/protocol.hpp>

namespace avui::mcp {

class McpClientError : public Error {
public:
  explicit McpClientError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

// Request → response JSON-RPC plumbing injected by the transport layer.
using McpTransport =
    std::function<nlohmann::json(const nlohmann::json &request)>;

extern const std::vector<std::string> kImportRiskCatalog;

// The operator-declared identity of one external MCP server.
struct McpServerDescriptor {
  std::string identifier;
  std::string name;
  std::string version;
  std::string transport;
  std::string origin;
  std::string requested_version = kMcpBaseline;
  std::string trust_risk = "moderate";

  void validate() const;
};

// Assigns closed-set risk labels; server annotations never set them. The
// policy is a deterministic function of the operator-declared server trust
// posture alone (AVUI-MCP-008, AVUI-MCP-011).
class McpImportPolicy {
public:
  virtual ~McpImportPolicy() = default;
  virtual std::string assign_risk(const nlohmann::json &tool,
                                  const McpServerDescriptor &descriptor) const;
};

// One external tool projected onto the provider/command path.
struct ImportedTool {
  std::string name;
  std::string description;
  std::map<std::string, std::string> provenance;
  std::string risk;
  std::vector<CommandToolField> input_schema;

  // The typed command declaration for the host command registry.
  std::pair<std::string, std::vector<CommandToolField>>
  command_declaration() const {
    return {name, input_schema};
  }
  nlohmann::json to_json() const;
};

struct ImportedResource {
  std::string name;
  std::string uri;
  std::string description;
  std::map<std::string, std::string> provenance;
  std::string risk;

  nlohmann::json to_json() const;
};

struct ImportedPrompt {
  std::string name;
  std::string description;
  std::map<std::string, std::string> provenance;

  nlohmann::json to_json() const;
};

// Provider-lifecycle mirror for one external server relationship.
class McpClientStatus {
public:
  const std::string &state() const noexcept { return state_; }
  void transition(const std::string &to);

private:
  std::string state_ = "starting";
};

struct McpImportSurface {
  std::vector<ImportedTool> tools;
  std::vector<ImportedResource> resources;
  std::vector<ImportedPrompt> prompts;
};

// Import one external MCP server through a neutral control session.
class McpClientCore {
public:
  McpClientCore(McpServerDescriptor descriptor, McpTransport transport,
                std::shared_ptr<const McpImportPolicy> policy = {},
                McpLimits limits = {}, bool allow_compat = false);

  const McpServerDescriptor &descriptor() const noexcept { return descriptor_; }
  const std::string &status() const { return status_.state(); }
  const std::optional<std::string> &negotiated_version() const noexcept {
    return negotiated_version_;
  }
  std::string peer_session_id() const {
    return "mcp-client-" + descriptor_.identifier;
  }

  // Attach the C1 seam handle (called by McpClientAdapter::start); the one
  // neutral session per external server is then opened through it.
  void attach_session_api(control::AdapterSessionApi api);

  // Run the stateless initialize handshake and open the peer session.
  std::string connect();
  void close(const std::string &reason = "client closed");
  // Surface a client failure through the provider lifecycle; the neutral
  // session tears down with the same state-attached cleanup as any
  // disconnect (AVUI-MCP-010, AVUI-CTL-014).
  void fail(const std::string &reason);

  // Import tools, resources, and prompts with provenance and risk.
  McpImportSurface import_surface();

  // Invoke one imported tool through the provider command path. Remote
  // failures surface as provider lifecycle failures, never silent results.
  nlohmann::json invoke_tool(const std::string &name,
                             const nlohmann::json &arguments);
  nlohmann::json read_resource(const std::string &uri);

private:
  std::string handshake();
  nlohmann::json request(const std::string &method,
                         const nlohmann::json &params);

  McpServerDescriptor descriptor_;
  McpTransport transport_;
  std::optional<control::AdapterSessionApi> api_;
  std::shared_ptr<const McpImportPolicy> policy_;
  McpLimits limits_;
  bool allow_compat_;
  std::optional<std::string> negotiated_version_;
  bool session_open_ = false;
  McpClientStatus status_;
  std::uint64_t next_request_ = 0;
};

// The C1 adapter face of an MCP client relationship: registered with the
// application-scoped AdapterHost so enablement, lifecycle, and the one
// session per external server go through the same seam as the server side.
class McpClientAdapter final : public control::ControlAdapter {
public:
  McpClientAdapter(control::AdapterDescriptor descriptor,
                   McpServerDescriptor server, McpTransport transport,
                   std::shared_ptr<const McpImportPolicy> policy = {},
                   McpLimits limits = {}, bool allow_compat = false);

  control::AdapterDescriptor descriptor() const override { return descriptor_; }
  void start(control::AdapterSessionApi &api) override;
  // Idempotent; closes the client relationship.
  void stop() override;

  McpClientCore *core() noexcept { return core_.get(); }

private:
  control::AdapterDescriptor descriptor_;
  std::unique_ptr<McpClientCore> core_;
};

} // namespace avui::mcp

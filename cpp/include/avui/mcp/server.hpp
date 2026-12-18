// MCP server-mode projection core over the neutral control plane.
//
// C++ mirror of python/avui/mcp/server.py. Every MCP request is translated
// into ordinary avui.control/v1 envelopes and submitted through the C1
// adapter-host seam (AdapterSessionApi), so enablement, session ownership,
// rate/subscription bounds, same-application targeting, capability checks,
// consent routing, audit, sessions, and cancellation are never duplicated or
// bypassed (AVUI-CTL-011, AVUI-MCP-002). The core owns only:
//
// - protocol translation (2026-07-28 stateless baseline, optional declared
//   2025-11-25 compat negotiated per request onto the same stateless path,
//   AVUI-MCP-005/009);
// - discovery/list pagination that is deterministic for a fixed registry
//   generation and filtered by author exposure, not session grants
//   (AVUI-MCP-006);
// - structured errors, cancellation, and trace-correlated progress
//   (AVUI-MCP-007);
// - one neutral agent session per authenticated peer identity, correlated
//   internally (AVUI-MCP-012).
//
// Wire transports are batch B04-MT and are not part of this core.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/adapter_host.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/session.hpp>
#include <avui/core/error.hpp>
#include <avui/mcp/projection.hpp>
#include <avui/mcp/protocol.hpp>

namespace avui::mcp {

class McpServerError : public Error {
public:
  explicit McpServerError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

struct McpServerInfo {
  std::string name;
  std::string version;

  void validate() const;
};

using GrantIssuer = std::function<std::vector<control::CapabilityGrant>(
    const control::ClientIdentity &, const std::string &)>;
using NotificationSink =
    std::function<void(const std::string &, const nlohmann::json &)>;
using CommandSourceProvider = std::function<std::vector<CommandToolSource>()>;
using PumpFn = std::function<void()>;
// Narrow exposures of the neutral owners the seam header explicitly permits:
// single-request cancellation (ControlDispatcher::cancel) and pre-active
// session rejection (SessionRegistry::reject), neither of which has an
// AdapterSessionApi verb.
using CancelRequest = std::function<bool(const std::string &)>;
using RejectSession = std::function<void(
    const std::string &, const std::string &, const std::string &)>;

// Translate MCP requests into neutral control envelopes and back.
//
// The AdapterSessionApi is the only control authority the core holds: one
// session per peer is opened through it, and every envelope is submitted
// through its per-request rechecked submit().
class McpServerCore {
public:
  McpServerCore(control::AdapterSessionApi api, std::string app_address,
                McpServerExposure exposure, McpServerInfo server_info,
                McpLimits limits = {}, bool allow_compat = false,
                GrantIssuer grant_issuer = {},
                CommandSourceProvider command_sources = {}, PumpFn pump = {},
                NotificationSink notification_sink = {},
                CancelRequest cancel = {}, RejectSession reject = {});
  ~McpServerCore();

  McpServerCore(const McpServerCore &) = delete;
  McpServerCore &operator=(const McpServerCore &) = delete;

  // Open the one neutral agent session for one client identity. Duplicate
  // peer ids are refused so one peer can never hold two sessions
  // (AVUI-MCP-012).
  void open_peer(const std::string &peer_id,
                 const control::ClientIdentity &identity);
  // Tear the peer's session down through the seam; cleanup is the registry's
  // state-attached teardown, identical for client goodbye, transport loss,
  // and shutdown (AVUI-CTL-014).
  void close_peer(const std::string &peer_id,
                  const std::string &reason = "peer closed");
  void close();
  bool closed() const noexcept { return closed_; }

  // Responses completed outside the calling request (consent-gated calls,
  // long-running commands).
  std::vector<std::pair<std::string, nlohmann::json>> take_ready();

  std::optional<std::string> peer_state(const std::string &peer_id) const;
  std::optional<std::string>
  negotiated_version(const std::string &peer_id) const;

  // Handle one JSON-RPC message; std::nullopt means no immediate response.
  std::optional<nlohmann::json> handle_message(const std::string &peer_id,
                                               const nlohmann::json &payload);
  std::optional<nlohmann::json> handle_message(const std::string &peer_id,
                                               std::string_view payload);

private:
  struct Peer {
    std::string identifier;
    control::ClientIdentity identity;
    std::optional<std::string> negotiated_version;
    std::optional<std::string> token;
    std::map<std::string, std::string> subscriptions;
  };

  struct PendingCall {
    std::string peer_id;
    nlohmann::json request_id;
    std::string name;
    std::string trace_id;
    std::string cancellation_token;
    std::size_t progress_events = 0;
  };

  struct AddressedTool {
    std::string method;
    std::optional<std::string> target;
    bool is_command = false;
  };

  using Handler = std::optional<nlohmann::json> (McpServerCore::*)(
      Peer &, const nlohmann::json &, const nlohmann::json &);

  Peer &require_peer(const std::string &peer_id);
  Peer &require_active(const std::string &peer_id);
  Handler route(const std::string &method);
  void handle_notification(const std::string &peer_id,
                           const std::string &method,
                           const nlohmann::json &params);
  void cancel_request(const std::string &peer_id,
                      const nlohmann::json &request_id);

  nlohmann::json capabilities() const;
  std::vector<std::string> protocol_versions() const;
  nlohmann::json server_description() const;
  std::optional<nlohmann::json>
  handle_initialize(Peer &, const nlohmann::json &, const nlohmann::json &);
  std::optional<nlohmann::json> handle_discover(Peer &, const nlohmann::json &,
                                                const nlohmann::json &);
  std::optional<nlohmann::json> handle_ping(Peer &, const nlohmann::json &,
                                            const nlohmann::json &);

  std::vector<nlohmann::json> tools_catalog();
  std::optional<nlohmann::json>
  handle_tools_list(Peer &, const nlohmann::json &, const nlohmann::json &);
  AddressedTool resolve_tool(const std::string &name);
  std::optional<nlohmann::json>
  handle_tools_call(Peer &, const nlohmann::json &, const nlohmann::json &);
  nlohmann::json tool_call_response(const nlohmann::json &request_id,
                                    const std::string &name,
                                    const control::ControlOutcome &outcome);
  void emit_progress(PendingCall &call, int progress,
                     const std::string &message);

  std::vector<std::string> registry_addresses(const Peer &peer);
  std::vector<std::string> view_widgets(const Peer &peer,
                                        const std::string &view_address);
  std::optional<nlohmann::json>
  handle_resources_list(Peer &, const nlohmann::json &, const nlohmann::json &);
  control::ControlOutcome dispatch_sync(const std::string &method,
                                        const std::string &target,
                                        const nlohmann::json &arguments,
                                        const Peer &peer);
  std::optional<nlohmann::json>
  handle_resources_read(Peer &, const nlohmann::json &, const nlohmann::json &);
  std::string resource_class(const nlohmann::json &uri) const;
  std::optional<nlohmann::json>
  handle_resources_subscribe(Peer &, const nlohmann::json &,
                             const nlohmann::json &);
  std::optional<nlohmann::json>
  handle_resources_unsubscribe(Peer &, const nlohmann::json &,
                               const nlohmann::json &);

  std::optional<nlohmann::json>
  handle_prompts_list(Peer &, const nlohmann::json &, const nlohmann::json &);
  std::optional<nlohmann::json>
  handle_prompts_get(Peer &, const nlohmann::json &, const nlohmann::json &);

  std::pair<const nlohmann::json *, std::int64_t>
  page_arguments(const nlohmann::json &params);
  std::int64_t page_size(const nlohmann::json &params);
  std::optional<nlohmann::json>
  paged_result(const nlohmann::json &request_id, std::string_view list_key,
               const std::vector<nlohmann::json> &catalog,
               std::int64_t generation, const nlohmann::json &params);
  void check_cursor_generation(const nlohmann::json &params,
                               std::int64_t generation, std::int64_t &offset);

  void notify(const std::string &method, const nlohmann::json &params);
  void pump_queue();
  void cancel_pending(const std::string &peer_id);
  std::string trace_id(const nlohmann::json &requested,
                       const std::string &fallback);
  std::optional<std::uint32_t> timeout_ms(const nlohmann::json &requested);
  void submit_or_throw(control::ControlEnvelope envelope,
                       control::ControlDispatcher::Completion completion,
                       const char *backpressure_message);

  control::AdapterSessionApi api_;
  std::string app_address_;
  McpServerExposure exposure_;
  McpServerInfo server_info_;
  McpLimits limits_;
  bool allow_compat_;
  GrantIssuer grant_issuer_;
  CommandSourceProvider command_sources_;
  PumpFn pump_;
  NotificationSink notification_sink_;
  CancelRequest cancel_;
  RejectSession reject_;
  std::map<std::string, Peer> peers_;
  std::map<std::string, PendingCall> pending_;
  std::vector<std::pair<std::string, nlohmann::json>> ready_;
  std::uint64_t next_envelope_ = 0;
  McpRegistryGeneration tool_generation_;
  McpRegistryGeneration resource_generation_;
  McpRegistryGeneration prompt_generation_;
  bool closed_ = false;
};

// The C1 adapter face of the MCP server core: registered with the
// application-scoped AdapterHost, started only after explicit enablement, and
// stopped idempotently. start() builds the projection core on the session
// api the host grants; transports (B04-MT) reach the core through core().
class McpServerAdapter final : public control::ControlAdapter {
public:
  McpServerAdapter(control::AdapterDescriptor descriptor,
                   std::string app_address, McpServerExposure exposure,
                   McpServerInfo server_info, McpLimits limits = {},
                   bool allow_compat = false, GrantIssuer grant_issuer = {},
                   CommandSourceProvider command_sources = {}, PumpFn pump = {},
                   NotificationSink notification_sink = {},
                   CancelRequest cancel = {}, RejectSession reject = {});

  control::AdapterDescriptor descriptor() const override { return descriptor_; }
  void start(control::AdapterSessionApi &api) override;
  // Idempotent; safe to call before start or repeatedly.
  void stop() override;

  McpServerCore *core() noexcept { return core_.get(); }

private:
  control::AdapterDescriptor descriptor_;
  std::string app_address_;
  McpServerExposure exposure_;
  McpServerInfo server_info_;
  McpLimits limits_;
  bool allow_compat_;
  GrantIssuer grant_issuer_;
  CommandSourceProvider command_sources_;
  PumpFn pump_;
  NotificationSink notification_sink_;
  CancelRequest cancel_;
  RejectSession reject_;
  std::unique_ptr<McpServerCore> core_;
};

} // namespace avui::mcp

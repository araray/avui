// Neutral adapter-host seam: application-scoped adapter lifecycle, bounded
// sessions, and per-request rechecked submission into the neutral dispatcher
// (AVUI-CTL-008…018/021…024 foundations).
//
// This header exposes — never duplicates — the neutral control owners: the
// envelope codec, operation catalog, resolver, dispatcher, sessions, grants,
// policy, approval, audit, subscriptions, and cancellation all stay with
// their existing implementations. MCP/AHP adapters implement ControlAdapter
// and receive an AdapterSessionApi at start; that handle is the only
// authority an adapter obtains, and every request through it re-enters the
// ordinary envelope → dispatcher → queue → writer path.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/dispatcher.hpp>
#include <avui/control/session.hpp>
#include <avui/core/error.hpp>

namespace avui {
class Queue;
class Scheduler;
} // namespace avui

namespace avui::control {

class ApprovalRegistry;
class AuditLog;

namespace detail {
struct AdapterHostShared;
} // namespace detail

class AdapterHostError : public Error {
public:
  explicit AdapterHostError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

inline constexpr std::size_t kDefaultMaxAdapterSessions = 4;
inline constexpr std::size_t kDefaultMaxAdapterSubscriptions = 16;
inline constexpr std::uint32_t kDefaultAdapterRequestWindowLimit = 64;
inline constexpr std::int64_t kDefaultAdapterRequestWindowMs = 1'000;

// Explicit adapter identity declared at registration. `origin` names the
// transport origin stance (for example "same-user" or a remote endpoint
// label); it is displayed to operators and recorded on lifecycle events.
struct AdapterDescriptor {
  std::string name;
  std::string version;
  SessionAdapter session_adapter = SessionAdapter::Mcp;
  std::string origin;

  void validate() const;
  nlohmann::json to_json() const;
};

struct AdapterHostLimits {
  std::size_t max_sessions_per_adapter = kDefaultMaxAdapterSessions;
  std::size_t max_envelope_bytes = kDefaultMaxEnvelopeBytes;
  std::size_t max_subscriptions_per_session = kDefaultMaxAdapterSubscriptions;
  std::uint32_t max_requests_per_window = kDefaultAdapterRequestWindowLimit;
  std::int64_t request_window_ms = kDefaultAdapterRequestWindowMs;

  void validate() const;
};

// One row of the per-session oversight projection (AVUI-CTL-024).
struct AdapterSessionView {
  std::string identifier;
  SessionState state = SessionState::Connecting;
  std::size_t active_subscriptions = 0;
  std::uint32_t requests_in_window = 0;

  nlohmann::json to_json() const;
};

// Oversight snapshot for one registered adapter: identity, enablement,
// run state, and its live sessions.
struct AdapterHostSnapshot {
  AdapterDescriptor descriptor;
  bool enabled = false;
  bool running = false;
  std::string enabled_by;
  std::vector<AdapterSessionView> sessions;

  nlohmann::json to_json() const;
};

// One adapter lifecycle transition recorded by the host. Runtime events and
// audit records use closed taxonomies (Table 5.9, Schema 11.2) that have no
// adapter-lifecycle vocabulary yet, so the host keeps this bounded in-memory
// log for oversight; session-level transitions remain audited through the
// ordinary session FSM records.
struct AdapterLifecycleRecord {
  std::string event;
  AdapterDescriptor descriptor;
  std::string enabled_by;
  std::string reason;
  std::uint64_t sequence = 0;

  nlohmann::json to_json() const;
};

inline constexpr std::size_t kMaximumAdapterLifecycleRecords = 256;

class AdapterSessionApi;

// Implemented by protocol adapters (MCP, AHP, …). The host calls start()
// only after explicit author/user enablement, and stop() on disable, host
// stop, or application shutdown; stop() must tolerate repeated invocation.
class ControlAdapter {
public:
  virtual ~ControlAdapter() = default;

  virtual AdapterDescriptor descriptor() const = 0;
  virtual void start(AdapterSessionApi &api) = 0;
  virtual void stop() = 0;
};

// The application-scoped authority an adapter holds while running. Session
// lifecycle delegates to SessionRegistry (state-attached cleanup hooks,
// pending-approval withdrawal, FSM audit); submit() rechecks enablement,
// session ownership/activity, rate/size/subscription bounds, and
// same-application targeting before forwarding to the central-queue
// dispatcher. The handle is a copyable value; every copy fails closed once
// the host closes. Lifecycle methods run on the application writer thread;
// submit()/decode()/find_session()/running()/descriptor() are
// admission-safe.
class AdapterSessionApi {
public:
  AdapterSessionApi(const AdapterSessionApi &) = default;
  AdapterSessionApi &operator=(const AdapterSessionApi &) = default;
  ~AdapterSessionApi();

  AdapterDescriptor descriptor() const;
  bool running() const;

  SessionRecord connect(std::string identifier, ClientIdentity identity,
                        std::string trace_id, SessionCleanupHooks hooks = {});
  SessionRecord authenticate(std::string_view identifier, std::string trace_id,
                             std::optional<ClientIdentity> identity = {});
  SessionActivation
  activate(std::string_view identifier,
           std::vector<std::string> negotiated_versions,
           std::vector<CapabilityGrant> grants, std::string trace_id,
           std::int64_t token_ttl_ms = kDefaultCapabilityTokenTtlMs);
  SessionRecord pause(std::string_view identifier, std::string trace_id,
                      std::string reason);
  SessionRecord resume(std::string_view identifier, std::string trace_id,
                       std::string reason = {});
  SessionRecord quarantine(std::string_view identifier, std::string trace_id,
                           std::string reason);
  SessionRecord disconnect(std::string_view identifier, std::string trace_id,
                           std::string reason);
  // Transport loss converges on the exact disconnect path (AVUI-CTL-014).
  SessionRecord transport_lost(std::string_view identifier,
                               std::string trace_id, std::string reason);

  // Bounded decode through the shared envelope codec: the byte ceiling is
  // enforced before parsing.
  ControlEnvelope decode(std::string_view payload) const;

  // Per-request rechecked submission. False means dispatcher backpressure;
  // seam-level rejections deliver a terminal failure outcome and return true.
  bool submit(ControlEnvelope envelope,
              ControlDispatcher::Completion completion);

  std::optional<SessionRecord> find_session(std::string_view identifier) const;

private:
  friend class AdapterHost;
  AdapterSessionApi(std::shared_ptr<detail::AdapterHostShared> state,
                    std::string adapter_name);

  std::shared_ptr<detail::AdapterHostShared> state_;
  std::string adapter_name_;
};

class AdapterHost {
public:
  AdapterHost(std::string app_address, Queue &queue, Scheduler &scheduler,
              SessionRegistry &sessions, ApprovalRegistry &approvals,
              ControlDispatcher &dispatcher, AuditLog *audit = nullptr,
              AdapterHostLimits limits = {});
  ~AdapterHost();

  AdapterHost(const AdapterHost &) = delete;
  AdapterHost &operator=(const AdapterHost &) = delete;

  // Registration is application-scoped and always starts disabled: no
  // connection is admitted before explicit enablement and start.
  void register_adapter(std::shared_ptr<ControlAdapter> adapter);
  void set_enabled(std::string_view name, bool enabled, std::string enabled_by);
  bool is_enabled(std::string_view name) const;
  bool is_running(std::string_view name) const;

  void start(std::string_view name);
  // Idempotent: disconnects the adapter's sessions through the ordinary
  // session teardown path, then invokes the adapter's stop().
  void stop(std::string_view name);

  std::optional<AdapterDescriptor> descriptor(std::string_view name) const;
  std::vector<std::string> adapter_names() const;
  AdapterHostSnapshot snapshot(std::string_view name) const;
  std::vector<AdapterLifecycleRecord> lifecycle_log() const;

  const std::string &app_address() const noexcept { return app_address_; }
  const AdapterHostLimits &limits() const noexcept { return limits_; }
  SessionRegistry &sessions() noexcept { return *sessions_; }
  ApprovalRegistry &approvals() noexcept { return *approvals_; }
  ControlDispatcher &dispatcher() noexcept { return *dispatcher_; }
  AuditLog *audit() const noexcept { return audit_; }

  // Idempotent; stops every running adapter in registration order.
  void close();
  bool closed() const noexcept { return closed_; }

private:
  friend class AdapterSessionApi;

  struct AdapterEntry {
    std::shared_ptr<ControlAdapter> adapter;
    AdapterDescriptor descriptor;
    bool enabled = false;
    bool running = false;
    std::string enabled_by;
    std::vector<std::string> session_order;
  };

  AdapterEntry &entry(std::string_view name);
  const AdapterEntry &entry(std::string_view name) const;
  void record_lifecycle(const AdapterEntry &selected, std::string event,
                        std::string_view reason);
  void publish_admission(const AdapterEntry &selected) const;
  void erase_admission(std::string_view name) const;

  SessionRecord api_connect(const std::string &adapter_name,
                            std::string identifier, ClientIdentity identity,
                            std::string trace_id, SessionCleanupHooks hooks);
  void api_forget_session(const std::string &adapter_name,
                          std::string_view identifier);
  void api_forget_sessions(const std::string &adapter_name);
  void api_prune_sessions(AdapterEntry &selected);
  void teardown_sessions(AdapterEntry &selected, const std::string &reason);
  void post_rate_limit_quarantine(
      const std::shared_ptr<detail::AdapterHostShared> &state,
      const std::string &adapter_name, const std::string &session_id,
      const std::string &trace_id);

  std::string app_address_;
  Queue *queue_ = nullptr;
  Scheduler *scheduler_ = nullptr;
  SessionRegistry *sessions_ = nullptr;
  ApprovalRegistry *approvals_ = nullptr;
  ControlDispatcher *dispatcher_ = nullptr;
  AuditLog *audit_ = nullptr;
  AdapterHostLimits limits_;
  std::vector<std::string> order_;
  std::unordered_map<std::string, AdapterEntry> entries_;
  std::vector<AdapterLifecycleRecord> lifecycle_;
  std::uint64_t next_lifecycle_sequence_ = 0;
  bool closed_ = false;
  std::shared_ptr<detail::AdapterHostShared> shared_;
};

} // namespace avui::control

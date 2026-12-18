// Addressable approval lifecycle and bounded retained registry.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>

namespace avui::control {

class AuditLog;
class RememberedPolicyRegistry;

inline constexpr std::int64_t kDefaultApprovalTimeoutMs = 60'000;
inline constexpr std::int64_t kMinimumApprovalTimeoutMs = 1'000;
inline constexpr std::int64_t kMaximumApprovalTimeoutMs = 300'000;
inline constexpr std::size_t kMaximumPendingApprovals = 64;
inline constexpr std::size_t kMaximumRetainedApprovals = 1'024;

class ApprovalError : public Error {
public:
  explicit ApprovalError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "capability.unavailable";
            options.category = ErrorCategory::Capability;
            options.scope = ErrorScope::Application;
            options.remediation = "Install, declare, and authorize the required capability.";
            return options;
        }()) {}
};

enum class ApprovalState : std::uint8_t {
  Requested,
  Presented,
  Decided,
  TimedOut,
  Withdrawn,
};

enum class ApprovalRisk : std::uint8_t { Low, Moderate, High };
enum class ApprovalVerdict : std::uint8_t { Allow, Deny };
enum class ApprovalScope : std::uint8_t { Once, Session, Scoped, Remembered };
enum class ApprovalVia : std::uint8_t {
  Policy,
  Operator,
  TimeoutDefault,
  Withdrawn,
};
enum class ApprovalOriginKind : std::uint8_t { Local, Session, External };

const char *to_string(ApprovalState value) noexcept;
const char *to_string(ApprovalRisk value) noexcept;
const char *to_string(ApprovalVerdict value) noexcept;
const char *to_string(ApprovalScope value) noexcept;
const char *to_string(ApprovalVia value) noexcept;
const char *to_string(ApprovalOriginKind value) noexcept;

struct ApprovalOrigin {
  ApprovalOriginKind kind = ApprovalOriginKind::Local;
  std::string name;
  std::string version;
  std::string transport;
  std::string adapter = "host";
  std::string transport_origin = "local";

  void validate() const;
  nlohmann::json to_json() const;
};

struct ApprovalRequest {
  std::string identifier;
  std::string capability;
  std::string operation;
  std::string target;
  nlohmann::json arguments = nlohmann::json::object();
  ApprovalOrigin origin;
  ApprovalRisk risk = ApprovalRisk::Low;
  std::string trace_id;
  std::string consequences;
  std::string preview_ref;
  bool data_leaving = false;
  std::int64_t timeout_ms = kDefaultApprovalTimeoutMs;
  ApprovalVerdict timeout_default = ApprovalVerdict::Deny;
  std::string session_id;
  // Capability scoping can differ from the presentation target (for example
  // provider-exposed commands). Empty means target.
  std::string capability_resource;

  void validate() const;
};

struct ApprovalRecord {
  ApprovalRequest request;
  std::string address;
  ApprovalState state = ApprovalState::Requested;
  std::int64_t created_ms = 0;
  std::int64_t updated_ms = 0;
  std::optional<ApprovalVerdict> verdict;
  std::optional<ApprovalScope> scope;
  std::optional<ApprovalVia> via;
  std::optional<std::string> remembered_policy_id;

  bool terminal() const noexcept;
};

struct ApprovalRegistryOptions {
  bool trusted = false;
  bool remembered_allowed = false;
  std::size_t max_pending = kMaximumPendingApprovals;
  std::size_t max_retained = kMaximumRetainedApprovals;
};

class ApprovalRegistry {
public:
  using EventSink = std::function<void(const Event &)>;
  using TerminalSink = std::function<void(const ApprovalRecord &)>;
  using TransitionObserver = std::function<void(const ApprovalRecord &)>;

  ApprovalRegistry(std::string app_address, Scheduler &scheduler,
                   const EventEmitter &emitter, EventSink event_sink = {},
                   ApprovalRegistryOptions options = {},
                   AuditLog *audit = nullptr,
                   RememberedPolicyRegistry *remembered_policy = nullptr);
  ~ApprovalRegistry();

  ApprovalRegistry(const ApprovalRegistry &) = delete;
  ApprovalRegistry &operator=(const ApprovalRegistry &) = delete;

  ApprovalRecord create(ApprovalRequest request,
                        Scope *requester_scope = nullptr);
  ApprovalRecord present(std::string_view identifier);
  ApprovalRecord
  decide_policy(std::string_view identifier, ApprovalVerdict verdict,
                std::optional<ApprovalScope> scope = std::nullopt);
  ApprovalRecord
  decide_operator(std::string_view identifier, ApprovalVerdict verdict,
                  std::optional<ApprovalScope> scope = std::nullopt);
  ApprovalRecord withdraw(std::string_view identifier);
  // Installs the single owner callback for a parked requester. If the record
  // is already terminal, the callback is invoked immediately. A terminal
  // transition consumes the callback exactly once after publishing its event.
  void set_terminal_sink(std::string_view identifier, TerminalSink sink);

  // Presentation observers are isolated from the authoritative lifecycle:
  // exceptions are counted and contained so a UI cannot roll back a policy
  // transition that has already been audited and published.
  std::uint64_t add_transition_observer(TransitionObserver observer);
  bool remove_transition_observer(std::uint64_t registration);
  std::uint64_t transition_observer_failures() const noexcept {
    return transition_observer_failures_;
  }

  // Exactly one mounted approval presenter may drain the modal queue. A
  // disappearing presenter releases the lease without changing records.
  bool claim_presenter(std::string owner_id);
  bool release_presenter(std::string_view owner_id);
  const std::string &presenter_owner() const noexcept { return presenter_owner_; }

  std::optional<ApprovalRecord> find(std::string_view identifier) const;
  std::optional<ApprovalRecord>
  find_for_admission(std::string_view identifier) const;
  std::size_t withdraw_session(std::string_view session_id);
  std::vector<std::string> identifiers() const;
  std::vector<std::string> pending_identifiers() const;
  std::string_view app_address() const noexcept { return app_address_; }

  void close();
  bool closed() const noexcept { return closed_; }
  bool remembered_allowed() const noexcept {
    return options_.remembered_allowed;
  }
  RememberedPolicyRegistry *remembered_policy() noexcept {
    return remembered_policy_;
  }
  const RememberedPolicyRegistry *remembered_policy() const noexcept {
    return remembered_policy_;
  }
  nlohmann::json remembered_policy_inspection() const;
  bool revoke_remembered_policy(std::string_view identifier);

private:
  struct Entry {
    ApprovalRecord record;
    Scheduler::TimerId timer_id = 0;
    Scope *requester_scope = nullptr;
    Scope::CleanupId cleanup_id = 0;
    TerminalSink terminal_sink;
    bool terminal_sink_installed = false;
  };

  std::string approval_address(std::string_view identifier) const;
  Entry &entry(std::string_view identifier);
  void emit(const ApprovalRecord &record, std::string event_type);
  bool evict_one_terminal();
  ApprovalRecord decide(Entry &selected, ApprovalVerdict verdict,
                        std::optional<ApprovalScope> scope, ApprovalVia via);
  ApprovalRecord finish(Entry &selected, ApprovalState state,
                        std::optional<ApprovalVerdict> verdict,
                        std::optional<ApprovalScope> scope, ApprovalVia via,
                        std::string event_type);
  void timeout(std::string identifier);
  void publish_admission_record(const ApprovalRecord &record) const;
  void erase_admission_record(std::string_view identifier) const;

  std::string app_address_;
  Scheduler *scheduler_ = nullptr;
  const EventEmitter *emitter_ = nullptr;
  EventSink event_sink_;
  ApprovalRegistryOptions options_;
  AuditLog *audit_ = nullptr;
  RememberedPolicyRegistry *remembered_policy_ = nullptr;
  std::unordered_map<std::string, Entry> entries_;
  std::vector<std::string> order_;
  bool closed_ = false;
  mutable std::mutex admission_mutex_;
  mutable std::unordered_map<std::string, ApprovalRecord> admission_records_;
  std::vector<std::pair<std::uint64_t, TransitionObserver>>
      transition_observers_;
  std::uint64_t next_transition_observer_id_ = 1;
  std::uint64_t transition_observer_failures_ = 0;
  std::string presenter_owner_;
  std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
};

} // namespace avui::control

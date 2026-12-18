// Agent control sessions, scoped grants, and revocable capability tokens.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <exception>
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

namespace avui::control {

class ApprovalRegistry;
class AuditLog;

inline constexpr std::int64_t kDefaultSessionTimeoutMs = 10'000;
inline constexpr std::int64_t kDefaultCapabilityTokenTtlMs = 900'000;
inline constexpr std::int64_t kMinimumCapabilityTokenTtlMs = 1'000;
inline constexpr std::int64_t kMaximumCapabilityTokenTtlMs = 86'400'000;
inline constexpr std::size_t kMaximumControlSessions = 8;

class SessionError : public Error {
public:
  explicit SessionError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

class SessionCleanupError : public Error {
public:
  explicit SessionCleanupError(std::vector<std::exception_ptr> errors);
  const std::vector<std::exception_ptr> &errors() const noexcept {
    return errors_;
  }

private:
  std::vector<std::exception_ptr> errors_;
};

enum class SessionState : std::uint8_t {
  Connecting,
  Negotiating,
  Active,
  Paused,
  Quarantined,
  Disconnected,
};

enum class SessionAdapter : std::uint8_t { Mcp, Ahp, Host };

enum class GrantId : std::uint8_t {
  TreeRead,
  StateRead,
  CommandInvoke,
  PropertyWrite,
  InputInject,
  ProviderExec,
  FsRead,
  FsWrite,
  NetAccess,
  SecretReveal,
  DataExport,
  LifecycleControl,
  ApprovalManage,
  ConfigReload,
};

enum class AuthorizationResult : std::uint8_t {
  Granted,
  Denied,
  SessionNotActive,
  TokenInvalid,
  TokenExpired,
  OutOfScope,
};

const char *to_string(SessionState value) noexcept;
const char *to_string(SessionAdapter value) noexcept;
const char *to_string(GrantId value) noexcept;
const char *to_string(AuthorizationResult value) noexcept;

struct ClientIdentity {
  std::string name;
  std::string version;
  std::string transport;
  std::string origin;

  void validate() const;
  nlohmann::json to_json() const;
};

struct CapabilityGrant {
  GrantId identifier = GrantId::TreeRead;
  std::string qualifier = "*";

  void validate() const;
  bool matches(std::string_view resource) const;
  nlohmann::json to_json() const;
};

struct SessionRecord {
  std::string identifier;
  std::string address;
  SessionAdapter adapter = SessionAdapter::Mcp;
  ClientIdentity identity;
  SessionState state = SessionState::Connecting;
  std::int64_t created_ms = 0;
  std::int64_t updated_ms = 0;
  std::uint64_t sequence = 0;
  std::vector<std::string> negotiated_versions;
  std::vector<CapabilityGrant> grants;
  std::optional<std::int64_t> token_expires_ms;
};

struct IssuedCapabilityToken {
  std::string value;
  std::string session_id;
  std::int64_t expires_ms = 0;
  std::vector<CapabilityGrant> grants;
};

struct SessionActivation {
  SessionRecord record;
  IssuedCapabilityToken token;
};

struct SessionCleanupHooks {
  std::function<void()> cancel_cancellable;
  std::function<void()> cancel_all;
  std::function<void()> suspend_subscriptions;
  std::function<void()> drop_subscriptions;
  std::function<void()> release_transport;
  std::function<void()> flush_audit;
};

class SessionRegistry {
public:
  using EventSink = std::function<void(const Event &)>;
  using TokenFactory = std::function<std::string()>;

  SessionRegistry(std::string app_address, Scheduler &scheduler,
                  const EventEmitter &emitter, EventSink event_sink = {},
                  ApprovalRegistry *approvals = nullptr,
                  TokenFactory token_factory = {},
                  std::size_t max_sessions = kMaximumControlSessions,
                  AuditLog *audit = nullptr);
  ~SessionRegistry();

  SessionRegistry(const SessionRegistry &) = delete;
  SessionRegistry &operator=(const SessionRegistry &) = delete;

  SessionRecord connect(std::string identifier, SessionAdapter adapter,
                        ClientIdentity identity, std::string trace_id,
                        SessionCleanupHooks hooks = {});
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
  SessionRecord reject(std::string_view identifier, std::string trace_id,
                       std::string reason);
  SessionRecord disconnect(std::string_view identifier, std::string trace_id,
                           std::string reason);

  SessionRecord grant(std::string_view identifier, CapabilityGrant grant);
  bool revoke(std::string_view identifier, GrantId grant_id,
              std::optional<std::string_view> qualifier = std::nullopt);
  AuthorizationResult authorize(std::string_view identifier,
                                std::optional<std::string_view> token,
                                GrantId grant_id, std::string_view resource);
  AuthorizationResult authorize_for_admission(
      std::string_view identifier, std::optional<std::string_view> token,
      GrantId grant_id, std::string_view resource, std::int64_t now_ms) const;
  std::optional<SessionRecord>
  find_for_admission(std::string_view identifier) const;
  bool address_visible(std::string_view identifier,
                       std::string_view address) const;

  std::optional<SessionRecord> find(std::string_view identifier) const;
  std::vector<std::string> identifiers() const;

  void close();
  bool closed() const noexcept { return closed_; }

private:
  struct Entry {
    SessionRecord record;
    SessionCleanupHooks hooks;
    Scheduler::TimerId timer_id = 0;
    std::optional<std::string> token;
  };

  struct AdmissionAuthority {
    SessionRecord record;
    std::optional<std::string> token;
  };

  std::string session_address(std::string_view identifier) const;
  Entry &entry(std::string_view identifier);
  void emit(const Entry &selected, std::string event_type,
            std::string_view trace_id, std::string_view reason) const;
  void set_state(Entry &selected, SessionState state, std::string event_type,
                 std::string_view trace_id, std::string_view reason);
  Scheduler::TimerId schedule_timeout(std::string identifier);
  void timeout(std::string identifier);
  void validate_grant(const CapabilityGrant &grant) const;
  std::vector<CapabilityGrant>
  normalize_grants(std::vector<CapabilityGrant> grants) const;
  std::string new_token() const;
  Entry remove(std::string_view identifier);
  SessionRecord finish_disconnected(std::string_view identifier,
                                    std::string trace_id, std::string reason,
                                    std::string event_type);
  void publish_admission_authority(const Entry &selected) const;
  void erase_admission_authority(std::string_view identifier) const;

  std::string app_address_;
  Scheduler *scheduler_ = nullptr;
  const EventEmitter *emitter_ = nullptr;
  EventSink event_sink_;
  ApprovalRegistry *approvals_ = nullptr;
  AuditLog *audit_ = nullptr;
  TokenFactory token_factory_;
  std::size_t max_sessions_ = kMaximumControlSessions;
  std::unordered_map<std::string, Entry> entries_;
  std::vector<std::string> order_;
  bool closed_ = false;
  mutable std::mutex admission_mutex_;
  mutable std::unordered_map<std::string, AdmissionAuthority>
      admission_authorities_;
  std::shared_ptr<const void> lifetime_ = std::make_shared<const int>(0);
};

} // namespace avui::control

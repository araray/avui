#include <avui/control/session.hpp>

#include <algorithm>
#include <array>
#include <iomanip>
#include <random>
#include <set>
#include <sstream>
#include <utility>

#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/core/address.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaximumQualifierCharacters = 4'096;

[[noreturn]] void fail(const std::string &message) {
  throw SessionError("avui::control::session: " + message);
}

void bounded_text(std::string_view value, std::string_view field,
                  std::size_t maximum, bool empty = false) {
  if ((!empty && value.empty()) || value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > maximum) {
    fail(std::string(field) + " must be bounded valid text");
  }
}

template <typename Enum>
bool enum_valid(Enum value, std::initializer_list<Enum> values) {
  return std::find(values.begin(), values.end(), value) != values.end();
}

std::string random_token() {
  std::random_device source;
  std::ostringstream output;
  output << "capt_" << std::hex << std::setfill('0');
  for (std::size_t index = 0; index < 32; ++index) {
    output << std::setw(2) << (source() & 0xffu);
  }
  return output.str();
}

void run_hooks(std::initializer_list<const std::function<void()> *> hooks) {
  std::vector<std::exception_ptr> errors;
  for (const std::function<void()> *hook : hooks) {
    if (hook == nullptr || !*hook) {
      continue;
    }
    try {
      (*hook)();
    } catch (...) {
      errors.push_back(std::current_exception());
    }
  }
  if (!errors.empty()) {
    throw SessionCleanupError(std::move(errors));
  }
}

} // namespace

SessionCleanupError::SessionCleanupError(std::vector<std::exception_ptr> errors)
    : Error(std::to_string(errors.size()) +
                         " session cleanup callback(s) failed", [&] {
        Error::Options options;
        options.code = "runtime.lifecycle_error";
        options.remediation = "Perform the operation from a legal lifecycle state.";
        return options;
    }()),
      errors_(std::move(errors)) {}

const char *to_string(SessionState value) noexcept {
  switch (value) {
  case SessionState::Connecting:
    return "CONNECTING";
  case SessionState::Negotiating:
    return "NEGOTIATING";
  case SessionState::Active:
    return "ACTIVE";
  case SessionState::Paused:
    return "PAUSED";
  case SessionState::Quarantined:
    return "QUARANTINED";
  case SessionState::Disconnected:
    return "DISCONNECTED";
  }
  return "?";
}

const char *to_string(SessionAdapter value) noexcept {
  switch (value) {
  case SessionAdapter::Mcp:
    return "mcp";
  case SessionAdapter::Ahp:
    return "ahp";
  case SessionAdapter::Host:
    return "host";
  }
  return "?";
}

const char *to_string(GrantId value) noexcept {
  switch (value) {
  case GrantId::TreeRead:
    return "tree.read";
  case GrantId::StateRead:
    return "state.read";
  case GrantId::CommandInvoke:
    return "command.invoke";
  case GrantId::PropertyWrite:
    return "property.write";
  case GrantId::InputInject:
    return "input.inject";
  case GrantId::ProviderExec:
    return "provider.exec";
  case GrantId::FsRead:
    return "fs.read";
  case GrantId::FsWrite:
    return "fs.write";
  case GrantId::NetAccess:
    return "net.access";
  case GrantId::SecretReveal:
    return "secret.reveal";
  case GrantId::DataExport:
    return "data.export";
  case GrantId::LifecycleControl:
    return "lifecycle.control";
  case GrantId::ApprovalManage:
    return "approval.manage";
  case GrantId::ConfigReload:
    return "config.reload";
  }
  return "?";
}

const char *to_string(AuthorizationResult value) noexcept {
  switch (value) {
  case AuthorizationResult::Granted:
    return "granted";
  case AuthorizationResult::Denied:
    return "denied";
  case AuthorizationResult::SessionNotActive:
    return "session-not-active";
  case AuthorizationResult::TokenInvalid:
    return "token-invalid";
  case AuthorizationResult::TokenExpired:
    return "token-expired";
  case AuthorizationResult::OutOfScope:
    return "out-of-scope";
  }
  return "?";
}

void ClientIdentity::validate() const {
  bounded_text(name, "client name", 256);
  bounded_text(version, "client version", 128);
  bounded_text(transport, "client transport", 128);
  bounded_text(origin, "client origin", 256);
}

nlohmann::json ClientIdentity::to_json() const {
  validate();
  return {{"name", name},
          {"version", version},
          {"transport", transport},
          {"origin", origin}};
}

void CapabilityGrant::validate() const {
  if (!enum_valid(identifier,
                  {GrantId::TreeRead, GrantId::StateRead,
                   GrantId::CommandInvoke, GrantId::PropertyWrite,
                   GrantId::InputInject, GrantId::ProviderExec, GrantId::FsRead,
                   GrantId::FsWrite, GrantId::NetAccess, GrantId::SecretReveal,
                   GrantId::DataExport, GrantId::LifecycleControl,
                   GrantId::ApprovalManage})) {
    fail("grant id is invalid");
  }
  bounded_text(qualifier, "grant qualifier", kMaximumQualifierCharacters);
}

bool CapabilityGrant::matches(std::string_view resource) const {
  validate();
  bounded_text(resource, "grant resource", kMaximumQualifierCharacters);
  if (qualifier == "*") {
    return true;
  }
  if (!qualifier.empty() && qualifier.back() == '*') {
    const std::string_view prefix(qualifier.data(), qualifier.size() - 1);
    return resource.substr(0, prefix.size()) == prefix;
  }
  return resource == qualifier;
}

nlohmann::json CapabilityGrant::to_json() const {
  validate();
  return {{"id", to_string(identifier)}, {"qualifier", qualifier}};
}

SessionRegistry::SessionRegistry(std::string app_address, Scheduler &scheduler,
                                 const EventEmitter &emitter,
                                 EventSink event_sink,
                                 ApprovalRegistry *approvals,
                                 TokenFactory token_factory,
                                 std::size_t max_sessions, AuditLog *audit)
    : app_address_(std::move(app_address)), scheduler_(&scheduler),
      emitter_(&emitter), event_sink_(std::move(event_sink)),
      approvals_(approvals), audit_(audit),
      token_factory_(token_factory ? std::move(token_factory)
                                   : TokenFactory(random_token)),
      max_sessions_(max_sessions) {
  try {
    const Address parsed = parse(app_address_);
    if (canonicalize(app_address_) != app_address_ || !parsed.chain.empty()) {
      fail("registry requires a canonical application address");
    }
  } catch (const AddressError &) {
    fail("registry requires a canonical application address");
  }
  if (max_sessions_ == 0 || max_sessions_ > 1'024) {
    fail("session bound is invalid");
  }
}

SessionRegistry::~SessionRegistry() {
  try {
    close();
  } catch (...) {
  }
}

std::string
SessionRegistry::session_address(std::string_view identifier) const {
  return app_address_ + "/session/" + encode_segment(identifier);
}

SessionRegistry::Entry &SessionRegistry::entry(std::string_view identifier) {
  const auto found = entries_.find(std::string(identifier));
  if (found == entries_.end()) {
    fail("session is not registered");
  }
  return found->second;
}

std::optional<SessionRecord>
SessionRegistry::find(std::string_view identifier) const {
  const auto found = entries_.find(std::string(identifier));
  return found == entries_.end()
             ? std::optional<SessionRecord>{}
             : std::optional<SessionRecord>{found->second.record};
}

std::vector<std::string> SessionRegistry::identifiers() const { return order_; }

void SessionRegistry::emit(const Entry &selected, std::string event_type,
                           std::string_view trace_id,
                           std::string_view reason) const {
  bounded_text(trace_id, "trace id", 256);
  bounded_text(reason, "transition reason", 1'024, true);
  nlohmann::json versions = selected.record.negotiated_versions;
  nlohmann::json grants = nlohmann::json::array();
  for (const CapabilityGrant &grant : selected.record.grants) {
    grants.push_back(grant.to_json());
  }
  const nlohmann::json payload = {
      {"session", selected.record.address},
      {"sessionId", selected.record.identifier},
      {"state", to_string(selected.record.state)},
      {"adapter", to_string(selected.record.adapter)},
      {"clientIdentity", selected.record.identity.to_json()},
      {"reason", reason},
      {"sessionSequence", selected.record.sequence},
      {"negotiatedVersions", versions},
      {"grants", grants}};
  publish_admission_authority(selected);
  const Event event =
      emitter_->emit(event_type, payload, selected.record.address,
                     EventPhase::Target, {}, std::string(trace_id));
  if (audit_ != nullptr) {
    AuditEntry entry;
    entry.session_id = selected.record.identifier;
    entry.adapter = to_string(selected.record.adapter);
    entry.client_identity = {
        selected.record.identity.name, selected.record.identity.version,
        selected.record.identity.transport, selected.record.identity.origin};
    entry.trace_id = std::string(trace_id);
    entry.event = std::move(event_type);
    entry.status = to_string(selected.record.state);
    entry.payload = payload;
    entry.target = selected.record.address;
    audit_->append(std::move(entry));
  }
  if (event_sink_) {
    event_sink_(event);
  }
}

void SessionRegistry::set_state(Entry &selected, SessionState state,
                                std::string event_type,
                                std::string_view trace_id,
                                std::string_view reason) {
  selected.record.state = state;
  selected.record.updated_ms = scheduler_->now_ms();
  ++selected.record.sequence;
  emit(selected, std::move(event_type), trace_id, reason);
}

Scheduler::TimerId SessionRegistry::schedule_timeout(std::string identifier) {
  const std::weak_ptr<const void> weak = lifetime_;
  return scheduler_->call_later(
      kDefaultSessionTimeoutMs,
      [weak, this, identifier = std::move(identifier)] {
        if (weak.lock()) {
          timeout(identifier);
        }
      });
}

SessionRecord SessionRegistry::connect(std::string identifier,
                                       SessionAdapter adapter,
                                       ClientIdentity identity,
                                       std::string trace_id,
                                       SessionCleanupHooks hooks) {
  if (closed_) {
    fail("registry is closed");
  }
  bounded_text(identifier, "id", 256);
  if (identifier == "." || identifier == ".." || identifier == "internal") {
    fail("session id is reserved");
  }
  if (!enum_valid(adapter, {SessionAdapter::Mcp, SessionAdapter::Ahp,
                            SessionAdapter::Host})) {
    fail("adapter is invalid");
  }
  identity.validate();
  if (entries_.count(identifier) != 0) {
    fail("session id is already registered");
  }
  if (entries_.size() >= max_sessions_) {
    fail("session bound is full");
  }
  const std::int64_t now = scheduler_->now_ms();
  Entry selected;
  selected.record = SessionRecord{identifier,
                                  session_address(identifier),
                                  adapter,
                                  std::move(identity),
                                  SessionState::Connecting,
                                  now,
                                  now,
                                  1,
                                  {},
                                  {},
                                  std::nullopt};
  selected.hooks = std::move(hooks);
  selected.timer_id = schedule_timeout(identifier);
  entries_.emplace(identifier, std::move(selected));
  order_.push_back(identifier);
  try {
    emit(entries_.at(identifier), "session.connecting", trace_id, "");
  } catch (...) {
    scheduler_->cancel(entries_.at(identifier).timer_id);
    entries_.erase(identifier);
    order_.pop_back();
    erase_admission_authority(identifier);
    throw;
  }
  return entries_.at(identifier).record;
}

SessionRecord
SessionRegistry::authenticate(std::string_view identifier, std::string trace_id,
                              std::optional<ClientIdentity> identity) {
  Entry &selected = entry(identifier);
  if (selected.record.state != SessionState::Connecting) {
    fail("session can authenticate only from CONNECTING");
  }
  if (identity) {
    identity->validate();
    selected.record.identity = std::move(*identity);
  }
  scheduler_->cancel(selected.timer_id);
  selected.timer_id = schedule_timeout(selected.record.identifier);
  set_state(selected, SessionState::Negotiating, "session.authenticated",
            trace_id, "");
  return selected.record;
}

void SessionRegistry::validate_grant(const CapabilityGrant &grant) const {
  grant.validate();
  if (grant.qualifier.rfind("avui://", 0) != 0) {
    return;
  }
  const std::string probe =
      !grant.qualifier.empty() && grant.qualifier.back() == '*'
          ? grant.qualifier.substr(0, grant.qualifier.size() - 1) + "probe"
          : grant.qualifier;
  try {
    const Address parsed = parse(probe);
    if (canonicalize(probe) != probe ||
        "avui://app/" + encode_segment(parsed.app) != app_address_) {
      fail("grant address qualifier escapes the application");
    }
  } catch (const AddressError &) {
    fail("grant address qualifier is invalid");
  }
}

std::vector<CapabilityGrant>
SessionRegistry::normalize_grants(std::vector<CapabilityGrant> grants) const {
  std::set<std::pair<GrantId, std::string>> identifiers;
  for (const CapabilityGrant &grant : grants) {
    validate_grant(grant);
    if (!identifiers.emplace(grant.identifier, grant.qualifier).second) {
      fail("session grant id and qualifier are duplicated");
    }
  }
  std::sort(grants.begin(), grants.end(),
            [](const CapabilityGrant &left, const CapabilityGrant &right) {
              const auto left_id = std::string_view(to_string(left.identifier));
              const auto right_id =
                  std::string_view(to_string(right.identifier));
              return left_id == right_id ? left.qualifier < right.qualifier
                                         : left_id < right_id;
            });
  return grants;
}

std::string SessionRegistry::new_token() const {
  for (std::size_t attempt = 0; attempt < 8; ++attempt) {
    const std::string value = token_factory_();
    const bool characters =
        std::all_of(value.begin(), value.end(), [](unsigned char character) {
          return (character >= 'a' && character <= 'z') ||
                 (character >= 'A' && character <= 'Z') ||
                 (character >= '0' && character <= '9') || character == '-' ||
                 character == '.' || character == '_' || character == '~';
        });
    const bool unique = std::none_of(
        entries_.begin(), entries_.end(),
        [&value](const auto &pair) { return pair.second.token == value; });
    if (value.size() >= 16 && value.size() <= 256 && characters && unique) {
      return value;
    }
  }
  fail("token factory did not produce a unique opaque token");
}

SessionActivation
SessionRegistry::activate(std::string_view identifier,
                          std::vector<std::string> negotiated_versions,
                          std::vector<CapabilityGrant> grants,
                          std::string trace_id, std::int64_t token_ttl_ms) {
  Entry &selected = entry(identifier);
  if (selected.record.state != SessionState::Negotiating) {
    fail("session can activate only from NEGOTIATING");
  }
  if (negotiated_versions.empty() || negotiated_versions.size() > 16) {
    fail("negotiated versions must be bounded and unique");
  }
  std::set<std::string> unique_versions;
  for (const std::string &version : negotiated_versions) {
    bounded_text(version, "negotiated version", 128);
    if (!unique_versions.insert(version).second) {
      fail("negotiated versions must be bounded and unique");
    }
  }
  grants = normalize_grants(std::move(grants));
  if (token_ttl_ms < kMinimumCapabilityTokenTtlMs ||
      token_ttl_ms > kMaximumCapabilityTokenTtlMs) {
    fail("token lifetime is outside supported bounds");
  }
  scheduler_->cancel(selected.timer_id);
  selected.timer_id = 0;
  selected.token = new_token();
  const std::int64_t expires = scheduler_->now_ms() + token_ttl_ms;
  selected.record.negotiated_versions = std::move(negotiated_versions);
  selected.record.grants = std::move(grants);
  selected.record.token_expires_ms = expires;
  set_state(selected, SessionState::Active, "session.active", trace_id, "");
  return SessionActivation{
      selected.record,
      IssuedCapabilityToken{*selected.token, selected.record.identifier,
                            expires, selected.record.grants}};
}

SessionRecord SessionRegistry::pause(std::string_view identifier,
                                     std::string trace_id, std::string reason) {
  Entry &selected = entry(identifier);
  if (selected.record.state != SessionState::Active) {
    fail("session can pause only from ACTIVE");
  }
  set_state(selected, SessionState::Paused, "session.paused", trace_id, reason);
  run_hooks({&selected.hooks.cancel_cancellable,
             &selected.hooks.suspend_subscriptions});
  return selected.record;
}

SessionRecord SessionRegistry::resume(std::string_view identifier,
                                      std::string trace_id,
                                      std::string reason) {
  Entry &selected = entry(identifier);
  if (selected.record.state != SessionState::Paused) {
    fail("session can resume only from PAUSED");
  }
  set_state(selected, SessionState::Active, "session.resumed", trace_id,
            reason);
  return selected.record;
}

SessionRecord SessionRegistry::quarantine(std::string_view identifier,
                                          std::string trace_id,
                                          std::string reason) {
  Entry &selected = entry(identifier);
  if (selected.record.state != SessionState::Active &&
      selected.record.state != SessionState::Paused) {
    fail("session can quarantine only from ACTIVE or PAUSED");
  }
  selected.token.reset();
  selected.record.token_expires_ms.reset();
  set_state(selected, SessionState::Quarantined, "session.quarantined",
            trace_id, reason);
  run_hooks({&selected.hooks.cancel_all, &selected.hooks.drop_subscriptions});
  return selected.record;
}

SessionRegistry::Entry SessionRegistry::remove(std::string_view identifier) {
  const std::string key(identifier);
  Entry selected = std::move(entries_.at(key));
  entries_.erase(key);
  order_.erase(std::find(order_.begin(), order_.end(), key));
  scheduler_->cancel(selected.timer_id);
  selected.timer_id = 0;
  selected.token.reset();
  erase_admission_authority(identifier);
  return selected;
}

SessionRecord SessionRegistry::finish_disconnected(std::string_view identifier,
                                                   std::string trace_id,
                                                   std::string reason,
                                                   std::string event_type) {
  Entry &selected = entry(identifier);
  selected.token.reset();
  selected.record.token_expires_ms.reset();
  set_state(selected, SessionState::Disconnected, std::move(event_type),
            trace_id, reason);
  const SessionRecord final_record = selected.record;
  Entry removed = remove(identifier);
  std::vector<std::exception_ptr> errors;
  for (const std::function<void()> *hook :
       {&removed.hooks.cancel_all, &removed.hooks.drop_subscriptions,
        &removed.hooks.release_transport, &removed.hooks.flush_audit}) {
    if (!*hook) {
      continue;
    }
    try {
      (*hook)();
    } catch (...) {
      errors.push_back(std::current_exception());
    }
  }
  if (approvals_ != nullptr) {
    try {
      approvals_->withdraw_session(final_record.identifier);
    } catch (...) {
      errors.push_back(std::current_exception());
    }
  }
  if (!errors.empty()) {
    throw SessionCleanupError(std::move(errors));
  }
  return final_record;
}

SessionRecord SessionRegistry::reject(std::string_view identifier,
                                      std::string trace_id,
                                      std::string reason) {
  const SessionState state = entry(identifier).record.state;
  if (state != SessionState::Connecting && state != SessionState::Negotiating) {
    fail("session can reject only before ACTIVE");
  }
  return finish_disconnected(identifier, std::move(trace_id), std::move(reason),
                             "session.rejected");
}

SessionRecord SessionRegistry::disconnect(std::string_view identifier,
                                          std::string trace_id,
                                          std::string reason) {
  const SessionState state = entry(identifier).record.state;
  if (state != SessionState::Active && state != SessionState::Paused &&
      state != SessionState::Quarantined) {
    fail("active session cannot disconnect from this state");
  }
  return finish_disconnected(identifier, std::move(trace_id), std::move(reason),
                             "session.disconnected");
}

void SessionRegistry::timeout(std::string identifier) {
  const auto found = entries_.find(identifier);
  if (found == entries_.end()) {
    return;
  }
  if (found->second.record.state == SessionState::Connecting) {
    reject(identifier, "session-timeout:" + identifier, "connect timeout");
  } else if (found->second.record.state == SessionState::Negotiating) {
    reject(identifier, "session-timeout:" + identifier, "negotiation timeout");
  }
}

SessionRecord SessionRegistry::grant(std::string_view identifier,
                                     CapabilityGrant grant) {
  Entry &selected = entry(identifier);
  if (selected.record.state != SessionState::Negotiating &&
      selected.record.state != SessionState::Active &&
      selected.record.state != SessionState::Paused) {
    fail("session grants cannot change in this state");
  }
  validate_grant(grant);
  auto found =
      std::find_if(selected.record.grants.begin(), selected.record.grants.end(),
                   [&grant](const CapabilityGrant &current) {
                     return current.identifier == grant.identifier &&
                            current.qualifier == grant.qualifier;
                   });
  if (found == selected.record.grants.end()) {
    selected.record.grants.push_back(std::move(grant));
  } else {
    *found = std::move(grant);
  }
  selected.record.grants = normalize_grants(std::move(selected.record.grants));
  selected.record.updated_ms = scheduler_->now_ms();
  publish_admission_authority(selected);
  return selected.record;
}

bool SessionRegistry::revoke(std::string_view identifier, GrantId grant_id,
                             std::optional<std::string_view> qualifier) {
  if (qualifier) {
    bounded_text(*qualifier, "grant qualifier", kMaximumQualifierCharacters);
  }
  Entry &selected = entry(identifier);
  const std::size_t before = selected.record.grants.size();
  selected.record.grants.erase(
      std::remove_if(selected.record.grants.begin(),
                     selected.record.grants.end(),
                     [grant_id, qualifier](const CapabilityGrant &grant) {
                       return grant.identifier == grant_id &&
                              (!qualifier || grant.qualifier == *qualifier);
                     }),
      selected.record.grants.end());
  if (selected.record.grants.size() == before) {
    return false;
  }
  selected.record.updated_ms = scheduler_->now_ms();
  publish_admission_authority(selected);
  return true;
}

AuthorizationResult
SessionRegistry::authorize(std::string_view identifier,
                           std::optional<std::string_view> token,
                           GrantId grant_id, std::string_view resource) {
  Entry *selected = nullptr;
  const auto found = entries_.find(std::string(identifier));
  if (found != entries_.end()) {
    selected = &found->second;
  }
  if (selected == nullptr || selected->record.state != SessionState::Active) {
    return AuthorizationResult::SessionNotActive;
  }
  if (!token || !selected->token || *token != *selected->token) {
    return AuthorizationResult::TokenInvalid;
  }
  if (!selected->record.token_expires_ms ||
      scheduler_->now_ms() >= *selected->record.token_expires_ms) {
    selected->token.reset();
    selected->record.token_expires_ms.reset();
    publish_admission_authority(*selected);
    return AuthorizationResult::TokenExpired;
  }
  const bool present = std::any_of(selected->record.grants.begin(),
                                   selected->record.grants.end(),
                                   [grant_id](const CapabilityGrant &grant) {
                                     return grant.identifier == grant_id;
                                   });
  if (!present) {
    return AuthorizationResult::Denied;
  }
  return std::any_of(
             selected->record.grants.begin(), selected->record.grants.end(),
             [grant_id, resource](const CapabilityGrant &grant) {
               return grant.identifier == grant_id && grant.matches(resource);
             })
             ? AuthorizationResult::Granted
             : AuthorizationResult::OutOfScope;
}

void SessionRegistry::publish_admission_authority(const Entry &selected) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  admission_authorities_[selected.record.identifier] =
      AdmissionAuthority{selected.record, selected.token};
}

void SessionRegistry::erase_admission_authority(
    std::string_view identifier) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  admission_authorities_.erase(std::string(identifier));
}

std::optional<SessionRecord>
SessionRegistry::find_for_admission(std::string_view identifier) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  const auto found = admission_authorities_.find(std::string(identifier));
  return found == admission_authorities_.end()
             ? std::optional<SessionRecord>{}
             : std::optional<SessionRecord>{found->second.record};
}

AuthorizationResult SessionRegistry::authorize_for_admission(
    std::string_view identifier, std::optional<std::string_view> token,
    GrantId grant_id, std::string_view resource, std::int64_t now_ms) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  const auto found = admission_authorities_.find(std::string(identifier));
  if (found == admission_authorities_.end() ||
      found->second.record.state != SessionState::Active) {
    return AuthorizationResult::SessionNotActive;
  }
  const AdmissionAuthority &selected = found->second;
  if (!token || !selected.token || *token != *selected.token) {
    return AuthorizationResult::TokenInvalid;
  }
  if (!selected.record.token_expires_ms ||
      now_ms >= *selected.record.token_expires_ms) {
    return AuthorizationResult::TokenExpired;
  }
  const bool present =
      std::any_of(selected.record.grants.begin(), selected.record.grants.end(),
                  [grant_id](const CapabilityGrant &grant) {
                    return grant.identifier == grant_id;
                  });
  if (!present) {
    return AuthorizationResult::Denied;
  }
  return std::any_of(
             selected.record.grants.begin(), selected.record.grants.end(),
             [grant_id, resource](const CapabilityGrant &grant) {
               return grant.identifier == grant_id && grant.matches(resource);
             })
             ? AuthorizationResult::Granted
             : AuthorizationResult::OutOfScope;
}

bool SessionRegistry::address_visible(std::string_view identifier,
                                      std::string_view address) const {
  const auto found = entries_.find(std::string(identifier));
  if (found == entries_.end() ||
      found->second.record.state != SessionState::Active) {
    return false;
  }
  Address parsed;
  try {
    parsed = parse(address);
    if (canonicalize(address) != address ||
        "avui://app/" + encode_segment(parsed.app) != app_address_) {
      return false;
    }
  } catch (const AddressError &) {
    return false;
  }
  const std::string object_class = parsed.object_class();
  if (object_class == "app" || object_class == "view" ||
      object_class == "overlay") {
    return true;
  }
  if (object_class == "session") {
    return !parsed.chain.empty() && parsed.chain.back().second == identifier;
  }
  std::optional<GrantId> required;
  if (object_class == "semantree") {
    required = GrantId::TreeRead;
  } else if (object_class == "widget" || object_class == "provider" ||
             object_class == "model" || object_class == "binding" ||
             object_class == "selection" || object_class == "tag" ||
             object_class == "diagnostic") {
    required = GrantId::StateRead;
  } else if (object_class == "command") {
    required = GrantId::CommandInvoke;
  } else if (object_class == "snapshot") {
    required = GrantId::DataExport;
  } else if (object_class == "approval") {
    required = GrantId::ApprovalManage;
  }
  if (!required) {
    return false;
  }
  std::string resource(address);
  if (object_class == "approval") {
    if (approvals_ == nullptr || parsed.chain.empty()) {
      return false;
    }
    const auto approval = approvals_->find(parsed.chain.back().second);
    if (!approval) {
      return false;
    }
    resource = approval->request.capability;
  }
  return std::any_of(
      found->second.record.grants.begin(), found->second.record.grants.end(),
      [required, &resource](const CapabilityGrant &grant) {
        return grant.identifier == *required && grant.matches(resource);
      });
}

void SessionRegistry::close() {
  if (closed_) {
    return;
  }
  closed_ = true;
  std::vector<std::exception_ptr> errors;
  for (const std::string &identifier : identifiers()) {
    const auto found = entries_.find(identifier);
    if (found == entries_.end()) {
      continue;
    }
    try {
      if (found->second.record.state == SessionState::Connecting ||
          found->second.record.state == SessionState::Negotiating) {
        reject(identifier, "session-close:" + identifier,
               "application shutdown");
      } else {
        disconnect(identifier, "session-close:" + identifier,
                   "application shutdown");
      }
    } catch (...) {
      errors.push_back(std::current_exception());
    }
  }
  for (auto &[identifier, selected] : entries_) {
    (void)identifier;
    scheduler_->cancel(selected.timer_id);
  }
  entries_.clear();
  order_.clear();
  {
    std::lock_guard<std::mutex> lock(admission_mutex_);
    admission_authorities_.clear();
  }
  event_sink_ = {};
  approvals_ = nullptr;
  audit_ = nullptr;
  lifetime_.reset();
  if (!errors.empty()) {
    throw SessionCleanupError(std::move(errors));
  }
}

} // namespace avui::control

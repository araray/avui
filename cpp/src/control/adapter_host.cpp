#include <avui/control/adapter_host.hpp>

#include <algorithm>
#include <mutex>
#include <utility>

#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/core/address.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

[[noreturn]] void fail(const std::string &message) {
  throw AdapterHostError("avui::control::adapter_host: " + message);
}

void bounded_text(std::string_view value, std::string_view field,
                  std::size_t maximum, bool empty = false) {
  if ((!empty && value.empty()) || value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > maximum) {
    fail(std::string(field) + " must be bounded valid text");
  }
}

StructuredControlError seam_error(ControlErrorCode code, std::string category,
                                  bool retryable, std::string message,
                                  std::optional<nlohmann::json> context = {}) {
  StructuredControlError error;
  error.code = code;
  error.category = std::move(category);
  error.retryable = retryable;
  error.message = std::move(message);
  error.context = std::move(context);
  return error;
}

} // namespace

void AdapterDescriptor::validate() const {
  bounded_text(name, "adapter name", 64);
  if (name == "internal" || name == "host") {
    fail("adapter name is reserved");
  }
  bounded_text(version, "adapter version", 128);
  bounded_text(origin, "adapter origin", 256);
}

nlohmann::json AdapterDescriptor::to_json() const {
  return {{"name", name},
          {"version", version},
          {"sessionAdapter", to_string(session_adapter)},
          {"origin", origin}};
}

void AdapterHostLimits::validate() const {
  if (max_sessions_per_adapter == 0 ||
      max_sessions_per_adapter > kMaximumControlSessions) {
    fail("max sessions per adapter must be within control-session bounds");
  }
  if (max_envelope_bytes < 1'024 ||
      max_envelope_bytes > kDefaultMaxEnvelopeBytes) {
    fail("max envelope bytes must be within the envelope byte ceiling");
  }
  if (max_subscriptions_per_session == 0 ||
      max_subscriptions_per_session > 64) {
    fail("max subscriptions per session must stay within dispatcher bounds");
  }
  if (max_requests_per_window == 0 || max_requests_per_window > 10'000 ||
      request_window_ms < 1 || request_window_ms > 60'000) {
    fail("request rate window must be bounded");
  }
}

nlohmann::json AdapterSessionView::to_json() const {
  return {{"identifier", identifier},
          {"state", to_string(state)},
          {"activeSubscriptions", active_subscriptions},
          {"requestsInWindow", requests_in_window}};
}

nlohmann::json AdapterLifecycleRecord::to_json() const {
  return {{"event", event},
          {"descriptor", descriptor.to_json()},
          {"enabledBy", enabled_by},
          {"reason", reason},
          {"sequence", sequence}};
}

nlohmann::json AdapterHostSnapshot::to_json() const {
  nlohmann::json sessions = nlohmann::json::array();
  for (const AdapterSessionView &view : this->sessions) {
    sessions.push_back(view.to_json());
  }
  return {{"descriptor", descriptor.to_json()},
          {"enabled", enabled},
          {"running", running},
          {"enabledBy", enabled_by},
          {"sessions", std::move(sessions)}};
}

namespace detail {

// Per-session request/subscription accounting. Watches are counted from
// submission until their terminal (failure) outcome; one-shot operations
// release their cancellation token on first completion. All watch streams
// in the neutral dispatcher terminate with a failure outcome (expiry,
// cancellation, authorization loss, or denial), so terminal detection is
// uniform.
struct AdapterSessionTrack {
  std::string identifier;
  std::int64_t window_start_ms = -1;
  std::uint32_t window_requests = 0;
  std::size_t active_subscriptions = 0;
  bool quarantine_posted = false;
  // cancellation token -> is_watch
  std::unordered_map<std::string, bool> cancellation_tokens;
};

// Admission-side mirror of adapter enablement/run state plus request
// accounting, readable from adapter transport threads. `host` is cleared by
// AdapterHost::close()/destruction, after which api handles fail closed.
struct AdapterHostShared {
  struct Admission {
    AdapterDescriptor descriptor;
    bool enabled = false;
    bool running = false;
  };

  AdapterHost *host = nullptr;
  mutable std::mutex mutex;
  std::unordered_map<std::string, Admission> adapters;
  // adapter name -> session identifier -> track
  std::unordered_map<std::string,
                     std::unordered_map<std::string, AdapterSessionTrack>>
      tracks;
};

} // namespace detail

using detail::AdapterHostShared;
using detail::AdapterSessionTrack;

namespace {

// Resolves the live host for an api handle, requiring the adapter to be
// enabled and running. Admission-safe.
AdapterHost &require_running(const std::shared_ptr<AdapterHostShared> &state,
                             const std::string &adapter_name) {
  if (state == nullptr) {
    fail("adapter host is closed");
  }
  std::lock_guard<std::mutex> lock(state->mutex);
  AdapterHost *host = state->host;
  if (host == nullptr || host->closed()) {
    fail("adapter host is closed");
  }
  const auto found = state->adapters.find(adapter_name);
  if (found == state->adapters.end() || !found->second.enabled ||
      !found->second.running) {
    fail("adapter '" + adapter_name + "' is not enabled and running");
  }
  return *host;
}

void audit_rejection(AdapterHost &host, const AdapterDescriptor &descriptor,
                     const ControlEnvelope &envelope,
                     const SessionRecord *session, ControlErrorCode code,
                     const std::string &message) {
  AuditLog *audit = host.audit();
  if (audit == nullptr || audit->closed()) {
    return;
  }
  AuditEntry entry;
  entry.session_id = envelope.session_id.value_or("");
  entry.adapter = to_string(descriptor.session_adapter);
  entry.client_identity = session != nullptr
                              ? AuditClientIdentity{session->identity.name,
                                                    session->identity.version,
                                                    session->identity.transport,
                                                    session->identity.origin}
                              : internal_audit_identity();
  entry.trace_id = envelope.trace_id;
  entry.event = "operation.result";
  entry.status = "denied";
  entry.payload = {{"reason", message}, {"adapter", descriptor.name}};
  entry.operation = envelope.method;
  try {
    if (!envelope.target.empty() &&
        envelope.target.rfind("avui://app/", 0) == 0 &&
        canonicalize(envelope.target) == envelope.target) {
      entry.target = envelope.target;
    }
  } catch (const AddressError &) {
    entry.target.reset();
  }
  entry.error_code = to_string(code);
  audit->append(std::move(entry));
}

} // namespace

AdapterSessionApi::AdapterSessionApi(std::shared_ptr<AdapterHostShared> state,
                                     std::string adapter_name)
    : state_(std::move(state)), adapter_name_(std::move(adapter_name)) {}

AdapterSessionApi::~AdapterSessionApi() = default;

AdapterDescriptor AdapterSessionApi::descriptor() const {
  if (state_ == nullptr) {
    fail("adapter host is closed");
  }
  std::lock_guard<std::mutex> lock(state_->mutex);
  const auto found = state_->adapters.find(adapter_name_);
  if (state_->host == nullptr || found == state_->adapters.end()) {
    fail("adapter is no longer registered");
  }
  return found->second.descriptor;
}

bool AdapterSessionApi::running() const {
  if (state_ == nullptr) {
    return false;
  }
  std::lock_guard<std::mutex> lock(state_->mutex);
  const auto found = state_->adapters.find(adapter_name_);
  return state_->host != nullptr && found != state_->adapters.end() &&
         found->second.enabled && found->second.running;
}

SessionRecord AdapterSessionApi::connect(std::string identifier,
                                         ClientIdentity identity,
                                         std::string trace_id,
                                         SessionCleanupHooks hooks) {
  AdapterHost &host = require_running(state_, adapter_name_);
  return host.api_connect(adapter_name_, std::move(identifier),
                          std::move(identity), std::move(trace_id),
                          std::move(hooks));
}

SessionRecord
AdapterSessionApi::authenticate(std::string_view identifier,
                                std::string trace_id,
                                std::optional<ClientIdentity> identity) {
  AdapterHost &host = require_running(state_, adapter_name_);
  return host.sessions().authenticate(identifier, std::move(trace_id),
                                      std::move(identity));
}

SessionActivation
AdapterSessionApi::activate(std::string_view identifier,
                            std::vector<std::string> negotiated_versions,
                            std::vector<CapabilityGrant> grants,
                            std::string trace_id, std::int64_t token_ttl_ms) {
  AdapterHost &host = require_running(state_, adapter_name_);
  return host.sessions().activate(identifier, std::move(negotiated_versions),
                                  std::move(grants), std::move(trace_id),
                                  token_ttl_ms);
}

SessionRecord AdapterSessionApi::pause(std::string_view identifier,
                                       std::string trace_id,
                                       std::string reason) {
  AdapterHost &host = require_running(state_, adapter_name_);
  return host.sessions().pause(identifier, std::move(trace_id),
                               std::move(reason));
}

SessionRecord AdapterSessionApi::resume(std::string_view identifier,
                                        std::string trace_id,
                                        std::string reason) {
  AdapterHost &host = require_running(state_, adapter_name_);
  return host.sessions().resume(identifier, std::move(trace_id),
                                std::move(reason));
}

SessionRecord AdapterSessionApi::quarantine(std::string_view identifier,
                                            std::string trace_id,
                                            std::string reason) {
  AdapterHost &host = require_running(state_, adapter_name_);
  // The quarantine transition runs the session's cancel_all and
  // drop_subscriptions cleanup, which cancels this session's tracked
  // dispatcher operations before the accounting row is dropped.
  SessionRecord record = host.sessions().quarantine(
      identifier, std::move(trace_id), std::move(reason));
  host.api_forget_session(adapter_name_, identifier);
  return record;
}

SessionRecord AdapterSessionApi::disconnect(std::string_view identifier,
                                            std::string trace_id,
                                            std::string reason) {
  AdapterHost &host = require_running(state_, adapter_name_);
  SessionRecord record = host.sessions().disconnect(
      identifier, std::move(trace_id), std::move(reason));
  host.api_forget_session(adapter_name_, identifier);
  return record;
}

SessionRecord AdapterSessionApi::transport_lost(std::string_view identifier,
                                                std::string trace_id,
                                                std::string reason) {
  // Identical teardown to operator disconnect (AVUI-CTL-014).
  return disconnect(identifier, std::move(trace_id), std::move(reason));
}

ControlEnvelope AdapterSessionApi::decode(std::string_view payload) const {
  std::size_t max_bytes = kDefaultMaxEnvelopeBytes;
  if (state_ != nullptr) {
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (state_->host != nullptr) {
      max_bytes = state_->host->limits().max_envelope_bytes;
    }
  }
  return decode_control_envelope(payload, max_bytes);
}

bool AdapterSessionApi::submit(ControlEnvelope envelope,
                               ControlDispatcher::Completion completion) {
  if (!completion) {
    throw std::invalid_argument("control completion must not be empty");
  }
  if (state_ == nullptr) {
    fail("adapter host is closed");
  }
  std::unique_lock<std::mutex> lock(state_->mutex);
  AdapterHost *host = state_->host;
  const auto admission_it = state_->adapters.find(adapter_name_);
  if (host == nullptr || host->closed() ||
      admission_it == state_->adapters.end()) {
    lock.unlock();
    completion(ControlOutcome::failure(
        envelope, seam_error(ControlErrorCode::SessionNotActive, "capability",
                             true, "adapter host is closed")));
    return true;
  }
  const AdapterHostShared::Admission admission = admission_it->second;
  if (!admission.enabled || !admission.running) {
    lock.unlock();
    audit_rejection(*host, admission.descriptor, envelope, nullptr,
                    ControlErrorCode::SessionNotActive,
                    "adapter is not enabled and running");
    completion(ControlOutcome::failure(
        envelope, seam_error(ControlErrorCode::SessionNotActive, "capability",
                             true, "adapter is not enabled and running")));
    return true;
  }

  // Session ownership: the envelope must name a session this adapter opened
  // through this api, and the neutral registry must still hold it.
  const std::optional<std::string> session_id = envelope.session_id;
  auto adapter_tracks = state_->tracks.find(adapter_name_);
  AdapterSessionTrack *track = nullptr;
  if (session_id && adapter_tracks != state_->tracks.end()) {
    const auto found = adapter_tracks->second.find(*session_id);
    if (found != adapter_tracks->second.end()) {
      track = &found->second;
    }
  }
  std::optional<SessionRecord> record =
      session_id ? host->sessions().find_for_admission(*session_id)
                 : std::nullopt;
  if (!session_id || track == nullptr || !record ||
      record->adapter != admission.descriptor.session_adapter) {
    if (session_id && track != nullptr && !record) {
      // The session disappeared outside this api; drop the stale row.
      adapter_tracks->second.erase(*session_id);
    }
    lock.unlock();
    audit_rejection(*host, admission.descriptor, envelope, nullptr,
                    ControlErrorCode::SessionNotActive,
                    "session is not owned by this adapter or is gone");
    completion(ControlOutcome::failure(
        envelope,
        seam_error(ControlErrorCode::SessionNotActive, "capability", true,
                   "control session is not active",
                   nlohmann::json{{"sessionId", session_id.value_or("")}})));
    return true;
  }
  if (record->state != SessionState::Active) {
    lock.unlock();
    audit_rejection(*host, admission.descriptor, envelope, &*record,
                    ControlErrorCode::SessionNotActive,
                    "control session is not active");
    completion(ControlOutcome::failure(
        envelope, seam_error(ControlErrorCode::SessionNotActive, "capability",
                             true, "control session is not active",
                             nlohmann::json{{"sessionId", *session_id}})));
    return true;
  }

  // No cross-application resolution absent an explicit broker (AVUI-CTL-010):
  // targets must be canonical addresses inside the hosting application.
  bool same_application = false;
  try {
    if (canonicalize(envelope.target) == envelope.target) {
      const Address parsed = parse(envelope.target);
      same_application =
          "avui://app/" + encode_segment(parsed.app) == host->app_address();
    }
  } catch (const AddressError &) {
    same_application = false;
  }
  if (!same_application) {
    lock.unlock();
    audit_rejection(*host, admission.descriptor, envelope, &*record,
                    ControlErrorCode::AddressUnresolvable,
                    "control target is outside the hosting application");
    completion(ControlOutcome::failure(
        envelope,
        seam_error(ControlErrorCode::AddressUnresolvable, "protocol", false,
                   "control target is outside the hosting application",
                   nlohmann::json{{"target", envelope.target}})));
    return true;
  }

  // Rate bound: sustained overflow quarantines the session through the
  // ordinary central-queue path.
  const AdapterHostLimits limits = host->limits();
  const std::int64_t now_ms = host->scheduler_->now_ms();
  if (track->window_start_ms < 0 ||
      now_ms - track->window_start_ms >= limits.request_window_ms) {
    track->window_start_ms = now_ms;
    track->window_requests = 0;
    track->quarantine_posted = false;
  }
  if (track->window_requests >= limits.max_requests_per_window) {
    const bool post_quarantine = !track->quarantine_posted;
    track->quarantine_posted = true;
    const SessionRecord snapshot = *record;
    lock.unlock();
    if (post_quarantine) {
      host->post_rate_limit_quarantine(state_, adapter_name_, *session_id,
                                       envelope.trace_id);
    }
    audit_rejection(*host, admission.descriptor, envelope, &snapshot,
                    ControlErrorCode::SessionNotActive,
                    "request rate limit exceeded; session quarantined");
    completion(ControlOutcome::failure(
        envelope,
        seam_error(ControlErrorCode::SessionNotActive, "capability", false,
                   "request rate limit exceeded; session quarantined",
                   nlohmann::json{{"sessionId", *session_id}})));
    return true;
  }
  ++track->window_requests;

  // Subscription bound (tighter than, and never replacing, the dispatcher's
  // own per-session bound).
  const bool is_watch = envelope.method == "watch";
  if (is_watch &&
      track->active_subscriptions >= limits.max_subscriptions_per_session) {
    lock.unlock();
    audit_rejection(*host, admission.descriptor, envelope, &*record,
                    ControlErrorCode::ValidationFailed,
                    "session watch-subscription bound is full");
    completion(ControlOutcome::failure(
        envelope,
        seam_error(ControlErrorCode::ValidationFailed, "protocol", true,
                   "session watch-subscription bound is full",
                   nlohmann::json{{"maxSubscriptionsPerSession",
                                   limits.max_subscriptions_per_session}})));
    return true;
  }

  const std::optional<std::string> cancellation = envelope.cancellation_token;
  if (is_watch) {
    ++track->active_subscriptions;
  }
  if (cancellation) {
    track->cancellation_tokens.emplace(*cancellation, is_watch);
  }

  // The wrapper releases seam accounting exactly once per operation: on the
  // first completion of a one-shot operation, or on the terminal (failure)
  // outcome of a watch stream.
  std::weak_ptr<AdapterHostShared> weak_state = state_;
  const std::string adapter_name = adapter_name_;
  const std::string session_key = *session_id;
  ControlDispatcher::Completion wrapped =
      [weak_state, adapter_name, session_key, cancellation, is_watch,
       completion = std::move(completion)](ControlOutcome outcome) mutable {
        if (!is_watch || !outcome.ok()) {
          if (const std::shared_ptr<AdapterHostShared> selected =
                  weak_state.lock()) {
            std::lock_guard<std::mutex> guard(selected->mutex);
            const auto adapter_it = selected->tracks.find(adapter_name);
            if (adapter_it != selected->tracks.end()) {
              const auto session_it = adapter_it->second.find(session_key);
              if (session_it != adapter_it->second.end()) {
                if (is_watch && session_it->second.active_subscriptions > 0) {
                  --session_it->second.active_subscriptions;
                }
                if (cancellation) {
                  session_it->second.cancellation_tokens.erase(*cancellation);
                }
              }
            }
          }
        }
        completion(std::move(outcome));
      };

  // The dispatcher may complete a denied request inline
  // (complete_before_queue runs the wrapped completion synchronously), and
  // the wrapped completion re-acquires the seam mutex to release accounting,
  // so the dispatcher must always be entered with the seam lock released.
  auto rollback_accounting = [&] {
    std::lock_guard<std::mutex> guard(state_->mutex);
    const auto adapter_it = state_->tracks.find(adapter_name_);
    if (adapter_it == state_->tracks.end()) {
      return;
    }
    const auto session_it = adapter_it->second.find(*session_id);
    if (session_it == adapter_it->second.end()) {
      return;
    }
    if (is_watch && session_it->second.active_subscriptions > 0) {
      --session_it->second.active_subscriptions;
    }
    if (cancellation) {
      session_it->second.cancellation_tokens.erase(*cancellation);
    }
  };
  lock.unlock();
  bool accepted = false;
  try {
    accepted =
        host->dispatcher().submit(std::move(envelope), std::move(wrapped));
  } catch (...) {
    rollback_accounting();
    throw;
  }
  if (!accepted) {
    rollback_accounting();
  }
  return accepted;
}

std::optional<SessionRecord>
AdapterSessionApi::find_session(std::string_view identifier) const {
  if (state_ == nullptr) {
    return std::nullopt;
  }
  std::lock_guard<std::mutex> lock(state_->mutex);
  AdapterHost *host = state_->host;
  if (host == nullptr || host->closed()) {
    return std::nullopt;
  }
  const auto adapter_it = state_->tracks.find(adapter_name_);
  if (adapter_it == state_->tracks.end() ||
      adapter_it->second.find(std::string(identifier)) ==
          adapter_it->second.end()) {
    return std::nullopt;
  }
  return host->sessions().find_for_admission(identifier);
}

AdapterHost::AdapterHost(std::string app_address, Queue &queue,
                         Scheduler &scheduler, SessionRegistry &sessions,
                         ApprovalRegistry &approvals,
                         ControlDispatcher &dispatcher, AuditLog *audit,
                         AdapterHostLimits limits)
    : app_address_(std::move(app_address)), queue_(&queue),
      scheduler_(&scheduler), sessions_(&sessions), approvals_(&approvals),
      dispatcher_(&dispatcher), audit_(audit), limits_(limits),
      shared_(std::make_shared<AdapterHostShared>()) {
  limits_.validate();
  bounded_text(app_address_, "application address", 4'096);
  if (canonicalize(app_address_) != app_address_ ||
      parse(app_address_).object_class() != "app") {
    fail("application address must be a canonical application address");
  }
  shared_->host = this;
}

AdapterHost::~AdapterHost() {
  try {
    close();
  } catch (...) {
  }
}

AdapterHost::AdapterEntry &AdapterHost::entry(std::string_view name) {
  const auto found = entries_.find(std::string(name));
  if (found == entries_.end()) {
    fail("adapter is not registered");
  }
  return found->second;
}

const AdapterHost::AdapterEntry &
AdapterHost::entry(std::string_view name) const {
  const auto found = entries_.find(std::string(name));
  if (found == entries_.end()) {
    fail("adapter is not registered");
  }
  return found->second;
}

void AdapterHost::record_lifecycle(const AdapterEntry &selected,
                                   std::string event, std::string_view reason) {
  bounded_text(reason, "adapter lifecycle reason", 1'024, true);
  if (lifecycle_.size() >= kMaximumAdapterLifecycleRecords) {
    lifecycle_.erase(lifecycle_.begin());
  }
  AdapterLifecycleRecord record;
  record.event = std::move(event);
  record.descriptor = selected.descriptor;
  record.enabled_by = selected.enabled_by;
  record.reason = std::string(reason);
  record.sequence = ++next_lifecycle_sequence_;
  lifecycle_.push_back(std::move(record));
}

void AdapterHost::publish_admission(const AdapterEntry &selected) const {
  std::lock_guard<std::mutex> lock(shared_->mutex);
  AdapterHostShared::Admission admission;
  admission.descriptor = selected.descriptor;
  admission.enabled = selected.enabled;
  admission.running = selected.running;
  shared_->adapters[selected.descriptor.name] = std::move(admission);
}

void AdapterHost::erase_admission(std::string_view name) const {
  std::lock_guard<std::mutex> lock(shared_->mutex);
  shared_->adapters.erase(std::string(name));
}

void AdapterHost::register_adapter(std::shared_ptr<ControlAdapter> adapter) {
  if (closed_) {
    fail("adapter host is closed");
  }
  if (!adapter) {
    fail("adapter must not be null");
  }
  AdapterDescriptor descriptor = adapter->descriptor();
  descriptor.validate();
  if (entries_.find(descriptor.name) != entries_.end()) {
    fail("adapter '" + descriptor.name + "' is already registered");
  }
  AdapterEntry selected;
  selected.adapter = std::move(adapter);
  selected.descriptor = std::move(descriptor);
  const std::string name = selected.descriptor.name;
  entries_.emplace(name, std::move(selected));
  order_.push_back(name);
  publish_admission(entries_.at(name));
  record_lifecycle(entries_.at(name), "registered", "");
}

void AdapterHost::set_enabled(std::string_view name, bool enabled,
                              std::string enabled_by) {
  if (closed_) {
    fail("adapter host is closed");
  }
  bounded_text(enabled_by, "enablement source", 64, !enabled);
  AdapterEntry &selected = entry(name);
  if (!enabled) {
    if (selected.running) {
      stop(name);
    }
    selected.enabled = false;
    selected.enabled_by.clear();
    publish_admission(selected);
    record_lifecycle(selected, "disabled", "");
    return;
  }
  selected.enabled = true;
  selected.enabled_by = std::move(enabled_by);
  publish_admission(selected);
  record_lifecycle(selected, "enabled", "");
}

bool AdapterHost::is_enabled(std::string_view name) const {
  const auto found = entries_.find(std::string(name));
  return found != entries_.end() && found->second.enabled;
}

bool AdapterHost::is_running(std::string_view name) const {
  const auto found = entries_.find(std::string(name));
  return found != entries_.end() && found->second.running;
}

void AdapterHost::start(std::string_view name) {
  if (closed_) {
    fail("adapter host is closed");
  }
  AdapterEntry &selected = entry(name);
  if (selected.running) {
    return;
  }
  if (!selected.enabled) {
    fail("adapter '" + selected.descriptor.name +
         "' must be explicitly enabled before start");
  }
  selected.running = true;
  publish_admission(selected);
  record_lifecycle(selected, "started", "");
  AdapterSessionApi api(shared_, selected.descriptor.name);
  try {
    selected.adapter->start(api);
  } catch (...) {
    selected.running = false;
    try {
      teardown_sessions(selected, "adapter start failed");
    } catch (...) {
    }
    publish_admission(selected);
    record_lifecycle(selected, "stopped", "adapter start failed");
    throw;
  }
}

void AdapterHost::stop(std::string_view name) {
  AdapterEntry &selected = entry(name);
  if (!selected.running) {
    return;
  }
  // Mark not-running first so a reentrant stop/close during teardown or the
  // adapter's own stop() is a no-op.
  selected.running = false;
  publish_admission(selected);
  teardown_sessions(selected, "adapter stopped");
  record_lifecycle(selected, "stopped", "");
  selected.adapter->stop();
}

void AdapterHost::teardown_sessions(AdapterEntry &selected,
                                    const std::string &reason) {
  api_prune_sessions(selected);
  const std::vector<std::string> identifiers = selected.session_order;
  std::vector<std::exception_ptr> errors;
  for (const std::string &identifier : identifiers) {
    const auto record = sessions_->find(identifier);
    if (!record) {
      continue;
    }
    try {
      if (record->state == SessionState::Connecting ||
          record->state == SessionState::Negotiating) {
        sessions_->reject(identifier, "adapter-teardown:" + identifier, reason);
      } else {
        sessions_->disconnect(identifier, "adapter-teardown:" + identifier,
                              reason);
      }
    } catch (...) {
      errors.push_back(std::current_exception());
    }
  }
  api_forget_sessions(selected.descriptor.name);
  selected.session_order.clear();
  if (!errors.empty()) {
    throw SessionCleanupError(std::move(errors));
  }
}

std::optional<AdapterDescriptor>
AdapterHost::descriptor(std::string_view name) const {
  const auto found = entries_.find(std::string(name));
  if (found == entries_.end()) {
    return std::nullopt;
  }
  return found->second.descriptor;
}

std::vector<std::string> AdapterHost::adapter_names() const { return order_; }

std::vector<AdapterLifecycleRecord> AdapterHost::lifecycle_log() const {
  return lifecycle_;
}

AdapterHostSnapshot AdapterHost::snapshot(std::string_view name) const {
  const AdapterEntry &selected = entry(name);
  AdapterHostSnapshot result;
  result.descriptor = selected.descriptor;
  result.enabled = selected.enabled;
  result.running = selected.running;
  result.enabled_by = selected.enabled_by;
  std::lock_guard<std::mutex> lock(shared_->mutex);
  const auto tracks = shared_->tracks.find(selected.descriptor.name);
  for (const std::string &identifier : selected.session_order) {
    const auto record = sessions_->find_for_admission(identifier);
    AdapterSessionView view;
    view.identifier = identifier;
    view.state = record ? record->state : SessionState::Disconnected;
    if (tracks != shared_->tracks.end()) {
      const auto track = tracks->second.find(identifier);
      if (track != tracks->second.end()) {
        view.active_subscriptions = track->second.active_subscriptions;
        view.requests_in_window = track->second.window_requests;
      }
    }
    result.sessions.push_back(std::move(view));
  }
  return result;
}

void AdapterHost::close() {
  if (closed_) {
    return;
  }
  closed_ = true;
  {
    std::lock_guard<std::mutex> lock(shared_->mutex);
    shared_->host = nullptr;
  }
  std::vector<std::exception_ptr> errors;
  for (const std::string &name : order_) {
    try {
      stop(name);
    } catch (...) {
      errors.push_back(std::current_exception());
    }
  }
  {
    std::lock_guard<std::mutex> lock(shared_->mutex);
    shared_->tracks.clear();
    shared_->adapters.clear();
  }
  entries_.clear();
  order_.clear();
  if (!errors.empty()) {
    throw SessionCleanupError(std::move(errors));
  }
}

void AdapterHost::api_prune_sessions(AdapterEntry &selected) {
  std::vector<std::string> retained;
  retained.reserve(selected.session_order.size());
  for (const std::string &identifier : selected.session_order) {
    if (sessions_->find(identifier)) {
      retained.push_back(identifier);
    } else {
      api_forget_session(selected.descriptor.name, identifier);
    }
  }
  selected.session_order = std::move(retained);
}

void AdapterHost::api_forget_session(const std::string &adapter_name,
                                     std::string_view identifier) {
  const auto found = entries_.find(adapter_name);
  if (found != entries_.end()) {
    std::vector<std::string> &order = found->second.session_order;
    order.erase(std::remove(order.begin(), order.end(), identifier),
                order.end());
  }
  std::lock_guard<std::mutex> lock(shared_->mutex);
  const auto adapter_it = shared_->tracks.find(adapter_name);
  if (adapter_it != shared_->tracks.end()) {
    adapter_it->second.erase(std::string(identifier));
  }
}

void AdapterHost::api_forget_sessions(const std::string &adapter_name) {
  std::lock_guard<std::mutex> lock(shared_->mutex);
  shared_->tracks.erase(adapter_name);
}

SessionRecord AdapterHost::api_connect(const std::string &adapter_name,
                                       std::string identifier,
                                       ClientIdentity identity,
                                       std::string trace_id,
                                       SessionCleanupHooks hooks) {
  AdapterEntry &selected = entry(adapter_name);
  api_prune_sessions(selected);
  if (selected.session_order.size() >= limits_.max_sessions_per_adapter) {
    fail("adapter '" + adapter_name + "' session bound is full");
  }
  bounded_text(identifier, "session identifier", 256);

  // Compose state-attached cleanup: the host cancels this session's tracked
  // dispatcher operations (subscriptions and in-flight requests), then the
  // adapter's own hooks run (transport release, audit flush, …).
  std::weak_ptr<AdapterHostShared> weak_state = shared_;
  const std::string session_key = identifier;
  const std::string owner_name = adapter_name;
  auto cancel_matching = [weak_state, session_key, owner_name](bool watches) {
    const std::shared_ptr<AdapterHostShared> state = weak_state.lock();
    if (state == nullptr) {
      return;
    }
    std::vector<std::string> tokens;
    AdapterHost *host = nullptr;
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      host = state->host;
      const auto adapter_it = state->tracks.find(owner_name);
      if (adapter_it == state->tracks.end()) {
        return;
      }
      const auto session_it = adapter_it->second.find(session_key);
      if (session_it == adapter_it->second.end()) {
        return;
      }
      for (const auto &[token, is_watch] :
           session_it->second.cancellation_tokens) {
        if (is_watch == watches) {
          tokens.push_back(token);
        }
      }
    }
    if (host == nullptr) {
      return;
    }
    for (const std::string &token : tokens) {
      host->dispatcher().cancel(token);
    }
  };
  auto compose = [](std::function<void()> first,
                    std::function<void()> second) -> std::function<void()> {
    if (!first) {
      return second;
    }
    if (!second) {
      return first;
    }
    return [first = std::move(first), second = std::move(second)]() mutable {
      first();
      second();
    };
  };
  SessionCleanupHooks composed;
  composed.cancel_cancellable =
      compose([cancel_matching] { cancel_matching(false); },
              std::move(hooks.cancel_cancellable));
  composed.cancel_all = compose(
      [cancel_matching] {
        cancel_matching(false);
        cancel_matching(true);
      },
      std::move(hooks.cancel_all));
  composed.suspend_subscriptions = std::move(hooks.suspend_subscriptions);
  composed.drop_subscriptions =
      compose([cancel_matching] { cancel_matching(true); },
              std::move(hooks.drop_subscriptions));
  composed.release_transport = std::move(hooks.release_transport);
  composed.flush_audit = std::move(hooks.flush_audit);

  SessionRecord record = sessions_->connect(
      std::move(identifier), selected.descriptor.session_adapter,
      std::move(identity), std::move(trace_id), std::move(composed));
  {
    std::lock_guard<std::mutex> lock(shared_->mutex);
    AdapterSessionTrack track;
    track.identifier = record.identifier;
    shared_->tracks[adapter_name].emplace(record.identifier, std::move(track));
  }
  selected.session_order.push_back(record.identifier);
  return record;
}

void AdapterHost::post_rate_limit_quarantine(
    const std::shared_ptr<AdapterHostShared> &state,
    const std::string &adapter_name, const std::string &session_id,
    const std::string &trace_id) {
  std::weak_ptr<AdapterHostShared> weak_state = state;
  Message message;
  message.lane = Lane::Internal;
  message.fn = [weak_state, adapter_name, session_id, trace_id]() mutable {
    const std::shared_ptr<AdapterHostShared> selected = weak_state.lock();
    if (selected == nullptr) {
      return;
    }
    AdapterHost *host = nullptr;
    {
      std::lock_guard<std::mutex> lock(selected->mutex);
      host = selected->host;
    }
    if (host == nullptr) {
      return;
    }
    try {
      host->sessions().quarantine(session_id, trace_id,
                                  "request rate limit exceeded");
    } catch (const SessionError &) {
      // Already quarantined, disconnected, or rejected by the session FSM.
    }
    (void)adapter_name;
  };
  queue_->post(std::move(message));
}

} // namespace avui::control

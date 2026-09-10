#include <avui/control/approval.hpp>

#include <avui/messages.hpp>

#include <algorithm>
#include <cmath>
#include <exception>
#include <utility>

#include <avui/control/audit.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/core/address.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaximumApprovalArgumentBytes = 65'536;
constexpr std::size_t kMaximumJsonDepth = 64;
constexpr std::size_t kMaximumJsonNodes = 100'000;

[[noreturn]] void fail(const std::string &message) {
  throw ApprovalError("avui::control::approval: " + message);
}

void bounded_text(std::string_view value, std::string_view field,
                  std::size_t maximum, bool empty = false) {
  if ((!empty && value.empty()) || value.size() > maximum ||
      value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value)) {
    fail(std::string(field) + " must be bounded valid text");
  }
}

bool exact_json(const nlohmann::json &value, std::size_t depth,
                std::size_t &nodes) {
  ++nodes;
  if (depth > kMaximumJsonDepth || nodes > kMaximumJsonNodes) {
    return false;
  }
  if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
      value.is_number_unsigned()) {
    return true;
  }
  if (value.is_number_float()) {
    return std::isfinite(value.get<double>());
  }
  if (value.is_string()) {
    return text::is_valid_utf8(value.get_ref<const std::string &>());
  }
  if (value.is_array()) {
    for (const auto &entry : value) {
      if (!exact_json(entry, depth + 1, nodes)) {
        return false;
      }
    }
    return true;
  }
  if (value.is_object()) {
    for (const auto &[key, entry] : value.items()) {
      if (!text::is_valid_utf8(key) || !exact_json(entry, depth + 1, nodes)) {
        return false;
      }
    }
    return true;
  }
  return false;
}

template <typename Enum>
bool enum_valid(Enum value, std::initializer_list<Enum> values) {
  return std::find(values.begin(), values.end(), value) != values.end();
}

} // namespace

const char *to_string(ApprovalState value) noexcept {
  switch (value) {
  case ApprovalState::Requested:
    return "REQUESTED";
  case ApprovalState::Presented:
    return "PRESENTED";
  case ApprovalState::Decided:
    return "DECIDED";
  case ApprovalState::TimedOut:
    return "TIMED_OUT";
  case ApprovalState::Withdrawn:
    return "WITHDRAWN";
  }
  return "?";
}

const char *to_string(ApprovalRisk value) noexcept {
  switch (value) {
  case ApprovalRisk::Low:
    return "low";
  case ApprovalRisk::Moderate:
    return "moderate";
  case ApprovalRisk::High:
    return "high";
  }
  return "?";
}

const char *to_string(ApprovalVerdict value) noexcept {
  return value == ApprovalVerdict::Allow ? "allow" : "deny";
}

const char *to_string(ApprovalScope value) noexcept {
  switch (value) {
  case ApprovalScope::Once:
    return "once";
  case ApprovalScope::Session:
    return "session";
  case ApprovalScope::Scoped:
    return "scoped";
  case ApprovalScope::Remembered:
    return "remembered";
  }
  return "?";
}

const char *to_string(ApprovalVia value) noexcept {
  switch (value) {
  case ApprovalVia::Policy:
    return "policy";
  case ApprovalVia::Operator:
    return "operator";
  case ApprovalVia::TimeoutDefault:
    return "timeout-default";
  case ApprovalVia::Withdrawn:
    return "withdrawn";
  }
  return "?";
}

const char *to_string(ApprovalOriginKind value) noexcept {
  switch (value) {
  case ApprovalOriginKind::Local:
    return "local";
  case ApprovalOriginKind::Session:
    return "session";
  case ApprovalOriginKind::External:
    return "external";
  }
  return "?";
}

void ApprovalOrigin::validate() const {
  if (!enum_valid(kind, {ApprovalOriginKind::Local, ApprovalOriginKind::Session,
                         ApprovalOriginKind::External})) {
    fail("origin kind is invalid");
  }
  bounded_text(name, "origin name", 256);
  bounded_text(version, "origin version", 128, true);
  bounded_text(transport, "origin transport", 128, true);
  if (adapter != "mcp" && adapter != "ahp" && adapter != "host") {
    fail("origin adapter is invalid");
  }
  bounded_text(transport_origin, "origin transport origin", 256);
}

nlohmann::json ApprovalOrigin::to_json() const {
  validate();
  return {{"kind", to_string(kind)}, {"name", name},
          {"version", version},      {"transport", transport},
          {"adapter", adapter},      {"origin", transport_origin}};
}

void ApprovalRequest::validate() const {
  bounded_text(identifier, "id", 256);
  if (identifier == "." || identifier == "..") {
    fail(messages::translate("control.approval.id_reserved").text);
  }
  bounded_text(capability, "capability", 256);
  bounded_text(operation, "operation", 128);
  bounded_text(trace_id, "trace id", 256);
  bounded_text(consequences, "consequences", 4'096);
  bounded_text(preview_ref, "preview reference", 4'096, true);
  if (!preview_ref.empty()) {
    try {
      if (canonicalize(preview_ref) != preview_ref) {
        fail(messages::translate("control.approval.preview_ref_address").text);
      }
    } catch (const AddressError &) {
      fail(messages::translate("control.approval.preview_ref_address").text);
    }
  }
  bounded_text(session_id, "session id", 256, true);
  bounded_text(capability_resource, "capability resource", 4'096, true);
  try {
    if (canonicalize(target) != target) {
      fail(messages::translate("control.approval.target_address").text);
    }
  } catch (const AddressError &) {
    fail(messages::translate("control.approval.target_address").text);
  }
  origin.validate();
  if (!enum_valid(risk, {ApprovalRisk::Low, ApprovalRisk::Moderate,
                         ApprovalRisk::High})) {
    fail("risk is invalid");
  }
  if (!enum_valid(timeout_default,
                  {ApprovalVerdict::Allow, ApprovalVerdict::Deny})) {
    fail("timeout default is invalid");
  }
  if (timeout_ms < kMinimumApprovalTimeoutMs ||
      timeout_ms > kMaximumApprovalTimeoutMs) {
    fail(messages::translate("control.approval.timeout_bounds").text);
  }
  if (!arguments.is_object()) {
    fail(messages::translate("control.approval.arguments_type").text);
  }
  std::size_t nodes = 0;
  if (!exact_json(arguments, 0, nodes) ||
      arguments.dump().size() > kMaximumApprovalArgumentBytes) {
    fail("arguments exceed exact JSON bounds");
  }
}

bool ApprovalRecord::terminal() const noexcept {
  return state == ApprovalState::Decided || state == ApprovalState::TimedOut ||
         state == ApprovalState::Withdrawn;
}

ApprovalRegistry::ApprovalRegistry(
    std::string app_address, Scheduler &scheduler, const EventEmitter &emitter,
    EventSink event_sink, ApprovalRegistryOptions options, AuditLog *audit,
    RememberedPolicyRegistry *remembered_policy)
    : app_address_(std::move(app_address)), scheduler_(&scheduler),
      emitter_(&emitter), event_sink_(std::move(event_sink)), options_(options),
      audit_(audit), remembered_policy_(remembered_policy) {
  try {
    const Address parsed = parse(app_address_);
    if (canonicalize(app_address_) != app_address_ || !parsed.chain.empty()) {
      fail("registry requires a canonical application address");
    }
  } catch (const AddressError &) {
    fail("registry requires a canonical application address");
  }
  if (options_.remembered_allowed && !options_.trusted) {
    fail("remembered approvals require a trusted posture");
  }
  if (options_.remembered_allowed && remembered_policy_ == nullptr) {
    fail("remembered approvals require a persisted policy registry");
  }
  if (options_.remembered_allowed && !remembered_policy_->enabled()) {
    fail("remembered approvals require an enabled policy registry");
  }
  if (remembered_policy_ != nullptr &&
      remembered_policy_->trusted() != options_.trusted) {
    fail("remembered policy trust posture does not match the approval registry");
  }
  if (options_.max_pending == 0 || options_.max_pending > 1'024) {
    fail("pending bound is invalid");
  }
  if (options_.max_retained < options_.max_pending ||
      options_.max_retained > 10'000) {
    fail("retention bound is invalid");
  }
}

ApprovalRegistry::~ApprovalRegistry() {
  try {
    close();
  } catch (...) {
  }
}

std::string
ApprovalRegistry::approval_address(std::string_view identifier) const {
  return app_address_ + "/approval/" + encode_segment(identifier);
}

std::vector<std::string> ApprovalRegistry::identifiers() const {
  return order_;
}

std::vector<std::string> ApprovalRegistry::pending_identifiers() const {
  std::vector<std::string> result;
  for (const std::string &identifier : order_) {
    const auto found = entries_.find(identifier);
    if (found != entries_.end() && !found->second.record.terminal()) {
      result.push_back(identifier);
    }
  }
  return result;
}

std::optional<ApprovalRecord>
ApprovalRegistry::find(std::string_view identifier) const {
  const auto found = entries_.find(std::string(identifier));
  return found == entries_.end()
             ? std::optional<ApprovalRecord>{}
             : std::optional<ApprovalRecord>{found->second.record};
}

std::optional<ApprovalRecord>
ApprovalRegistry::find_for_admission(std::string_view identifier) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  const auto found = admission_records_.find(std::string(identifier));
  return found == admission_records_.end()
             ? std::optional<ApprovalRecord>{}
             : std::optional<ApprovalRecord>{found->second};
}

void ApprovalRegistry::publish_admission_record(
    const ApprovalRecord &record) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  admission_records_[record.request.identifier] = record;
}

void ApprovalRegistry::erase_admission_record(
    std::string_view identifier) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  admission_records_.erase(std::string(identifier));
}

std::size_t ApprovalRegistry::withdraw_session(std::string_view session_id) {
  bounded_text(session_id, "session id", 256);
  std::vector<std::string> identifiers;
  for (const std::string &identifier : order_) {
    const auto found = entries_.find(identifier);
    if (found != entries_.end() && !found->second.record.terminal() &&
        found->second.record.request.session_id == session_id) {
      identifiers.push_back(identifier);
    }
  }
  for (const std::string &identifier : identifiers) {
    withdraw(identifier);
  }
  return identifiers.size();
}

ApprovalRegistry::Entry &ApprovalRegistry::entry(std::string_view identifier) {
  const auto found = entries_.find(std::string(identifier));
  if (found == entries_.end()) {
    fail("request is not registered");
  }
  return found->second;
}

void ApprovalRegistry::emit(const ApprovalRecord &record,
                            std::string event_type) {
  publish_admission_record(record);
  const auto nullable_verdict = record.verdict.has_value()
                                    ? nlohmann::json(to_string(*record.verdict))
                                    : nlohmann::json(nullptr);
  const auto nullable_scope = record.scope.has_value()
                                  ? nlohmann::json(to_string(*record.scope))
                                  : nlohmann::json(nullptr);
  const auto nullable_via = record.via.has_value()
                                ? nlohmann::json(to_string(*record.via))
                                : nlohmann::json(nullptr);
  const auto nullable_policy = record.remembered_policy_id.has_value()
                                   ? nlohmann::json(
                                         *record.remembered_policy_id)
                                   : nlohmann::json(nullptr);
  const Event event = emitter_->emit(event_type,
                                     {{"approval", record.address},
                                      {"state", to_string(record.state)},
                                      {"capability", record.request.capability},
                                      {"risk", to_string(record.request.risk)},
                                      {"verdict", nullable_verdict},
                                      {"scope", nullable_scope},
                                      {"via", nullable_via},
                                      {"rememberedPolicyId", nullable_policy}},
                                     record.address, EventPhase::Target, {},
                                     record.request.trace_id);
  if (audit_ != nullptr) {
    AuditEntry entry;
    entry.session_id = record.request.session_id.empty()
                           ? "internal"
                           : record.request.session_id;
    entry.adapter = record.request.origin.adapter;
    entry.client_identity = {record.request.origin.name,
                             record.request.origin.version,
                             record.request.origin.transport.empty()
                                 ? "internal"
                                 : record.request.origin.transport,
                             record.request.origin.transport_origin};
    entry.trace_id = record.request.trace_id;
    entry.event = std::move(event_type);
    entry.status = to_string(record.state);
    entry.payload = {{"capability", record.request.capability},
                     {"arguments", record.request.arguments},
                     {"risk", to_string(record.request.risk)},
                     {"verdict", nullable_verdict},
                     {"scope", nullable_scope},
                     {"via", nullable_via},
                     {"rememberedPolicyId", nullable_policy}};
    entry.operation = record.request.operation;
    entry.target = record.request.target;
    entry.approval_ref = record.address;
    audit_->append(std::move(entry));
  }
  if (event_sink_) {
    event_sink_(event);
  }
  const auto observers = transition_observers_;
  for (const auto &[registration, observer] : observers) {
    (void)registration;
    try {
      observer(record);
    } catch (...) {
      ++transition_observer_failures_;
    }
  }
}

std::uint64_t
ApprovalRegistry::add_transition_observer(TransitionObserver observer) {
  if (!observer) {
    fail("transition observer must not be empty");
  }
  const std::uint64_t registration = next_transition_observer_id_++;
  transition_observers_.emplace_back(registration, std::move(observer));
  return registration;
}

bool ApprovalRegistry::remove_transition_observer(std::uint64_t registration) {
  const auto found = std::find_if(
      transition_observers_.begin(), transition_observers_.end(),
      [registration](const auto &entry) { return entry.first == registration; });
  if (found == transition_observers_.end()) {
    return false;
  }
  transition_observers_.erase(found);
  return true;
}

bool ApprovalRegistry::claim_presenter(std::string owner_id) {
  bounded_text(owner_id, "presenter owner", 256);
  if (closed_ || (!presenter_owner_.empty() && presenter_owner_ != owner_id)) {
    return false;
  }
  presenter_owner_ = std::move(owner_id);
  return true;
}

bool ApprovalRegistry::release_presenter(std::string_view owner_id) {
  if (presenter_owner_ != owner_id) {
    return false;
  }
  presenter_owner_.clear();
  return true;
}

bool ApprovalRegistry::evict_one_terminal() {
  const auto selected = std::find_if(
      order_.begin(), order_.end(), [this](const std::string &identifier) {
        const auto found = entries_.find(identifier);
        return found != entries_.end() && found->second.record.terminal();
      });
  if (selected == order_.end()) {
    return false;
  }
  entries_.erase(*selected);
  erase_admission_record(*selected);
  order_.erase(selected);
  return true;
}

ApprovalRecord ApprovalRegistry::create(ApprovalRequest request,
                                        Scope *requester_scope) {
  if (closed_) {
    fail("registry is closed");
  }
  request.validate();
  if (requester_scope != nullptr &&
      (requester_scope->cancel_requested() || requester_scope->torn_down())) {
    fail("requester scope is not alive");
  }
  if (request.timeout_default == ApprovalVerdict::Allow && !options_.trusted) {
    fail("allow-on-timeout requires a trusted posture");
  }
  if (entries_.count(request.identifier) != 0) {
    fail("id is already registered");
  }
  if (pending_identifiers().size() >= options_.max_pending) {
    fail("pending bound is full");
  }
  while (entries_.size() >= options_.max_retained) {
    if (!evict_one_terminal()) {
      fail("retention bound is full");
    }
  }

  const std::string identifier = request.identifier;
  const std::int64_t now = scheduler_->now_ms();
  Entry selected;
  selected.record = ApprovalRecord{std::move(request),
                                   approval_address(identifier),
                                   ApprovalState::Requested,
                                   now,
                                   now,
                                   std::nullopt,
                                   std::nullopt,
                                   std::nullopt,
                                   std::nullopt};
  const std::weak_ptr<const void> weak = lifetime_;
  selected.timer_id = scheduler_->call_later(selected.record.request.timeout_ms,
                                             [weak, this, identifier] {
                                               if (weak.lock()) {
                                                 timeout(identifier);
                                               }
                                             });
  if (requester_scope != nullptr) {
    selected.requester_scope = requester_scope;
    try {
      selected.cleanup_id =
          requester_scope->on_cleanup([weak, this, identifier] {
            if (weak.lock()) {
              withdraw(identifier);
            }
          });
    } catch (...) {
      scheduler_->cancel(selected.timer_id);
      throw;
    }
  }
  entries_.emplace(identifier, std::move(selected));
  order_.push_back(identifier);
  try {
    emit(entries_.at(identifier).record, "approval.requested");
  } catch (...) {
    Entry rollback = std::move(entries_.at(identifier));
    entries_.erase(identifier);
    order_.pop_back();
    erase_admission_record(identifier);
    scheduler_->cancel(rollback.timer_id);
    if (rollback.requester_scope != nullptr && rollback.cleanup_id != 0) {
      rollback.requester_scope->remove_cleanup(rollback.cleanup_id);
    }
    throw;
  }
  return entries_.at(identifier).record;
}

ApprovalRecord ApprovalRegistry::present(std::string_view identifier) {
  Entry &selected = entry(identifier);
  if (selected.record.state != ApprovalState::Requested) {
    fail("approval can be presented only from REQUESTED");
  }
  selected.record.state = ApprovalState::Presented;
  selected.record.updated_ms = scheduler_->now_ms();
  emit(selected.record, "approval.presented");
  return selected.record;
}

ApprovalRecord ApprovalRegistry::finish(Entry &selected, ApprovalState state,
                                        std::optional<ApprovalVerdict> verdict,
                                        std::optional<ApprovalScope> scope,
                                        ApprovalVia via,
                                        std::string event_type) {
  scheduler_->cancel(selected.timer_id);
  selected.timer_id = 0;
  if (selected.requester_scope != nullptr && selected.cleanup_id != 0) {
    try {
      selected.requester_scope->remove_cleanup(selected.cleanup_id);
    } catch (const std::logic_error &) {
    }
    selected.cleanup_id = 0;
  }
  selected.record.state = state;
  selected.record.updated_ms = scheduler_->now_ms();
  selected.record.verdict = verdict;
  selected.record.scope = scope;
  selected.record.via = via;
  TerminalSink terminal_sink = std::move(selected.terminal_sink);
  std::exception_ptr first_error;
  try {
    emit(selected.record, std::move(event_type));
  } catch (...) {
    first_error = std::current_exception();
  }
  if (terminal_sink) {
    try {
      terminal_sink(selected.record);
    } catch (...) {
      if (!first_error) {
        first_error = std::current_exception();
      }
    }
  }
  if (first_error) {
    std::rethrow_exception(first_error);
  }
  return selected.record;
}

void ApprovalRegistry::set_terminal_sink(std::string_view identifier,
                                         TerminalSink sink) {
  if (!sink) {
    fail("terminal sink must not be empty");
  }
  Entry &selected = entry(identifier);
  if (selected.terminal_sink_installed) {
    fail("terminal sink is already installed");
  }
  selected.terminal_sink_installed = true;
  if (selected.record.terminal()) {
    sink(selected.record);
    return;
  }
  selected.terminal_sink = std::move(sink);
}

ApprovalRecord ApprovalRegistry::decide(Entry &selected,
                                        ApprovalVerdict verdict,
                                        std::optional<ApprovalScope> scope,
                                        ApprovalVia via) {
  if (!enum_valid(verdict, {ApprovalVerdict::Allow, ApprovalVerdict::Deny})) {
    fail("verdict is invalid");
  }
  if (scope.has_value() &&
      !enum_valid(*scope, {ApprovalScope::Once, ApprovalScope::Session,
                           ApprovalScope::Scoped, ApprovalScope::Remembered})) {
    fail("scope is invalid");
  }
  if (verdict == ApprovalVerdict::Allow && !scope.has_value()) {
    scope = ApprovalScope::Once;
  }
  if (verdict == ApprovalVerdict::Deny) {
    scope.reset();
  }
  if (scope == ApprovalScope::Remembered && !options_.remembered_allowed) {
    fail("remembered approval scope is not permitted");
  }
  if (scope == ApprovalScope::Remembered) {
    const auto capability =
        remembered_policy_grant_from_string(selected.record.request.capability);
    if (!capability) {
      fail("remembered approval capability is unknown");
    }
    const RememberedPolicyDecision policy = remembered_policy_->remember(
        *capability, selected.record.request.operation,
        selected.record.request.capability_resource.empty()
            ? selected.record.request.target
            : selected.record.request.capability_resource,
        selected.record.request.arguments);
    selected.record.remembered_policy_id = policy.identifier;
  }
  return finish(selected, ApprovalState::Decided, verdict, scope, via,
                "approval.decided");
}

nlohmann::json ApprovalRegistry::remembered_policy_inspection() const {
  return remembered_policy_ != nullptr
             ? remembered_policy_->inspection()
             : nlohmann::json{{"schema", "avui.approvals.policy/v1"},
                              {"enabled", false},
                              {"trusted", options_.trusted},
                              {"count", 0},
                              {"entries", nlohmann::json::array()}};
}

bool ApprovalRegistry::revoke_remembered_policy(std::string_view identifier) {
  bounded_text(identifier, "remembered policy id", 256);
  return remembered_policy_ != nullptr && remembered_policy_->revoke(identifier);
}

ApprovalRecord
ApprovalRegistry::decide_policy(std::string_view identifier,
                                ApprovalVerdict verdict,
                                std::optional<ApprovalScope> scope) {
  Entry &selected = entry(identifier);
  if (selected.record.state != ApprovalState::Requested) {
    fail("policy can decide only a REQUESTED approval");
  }
  return decide(selected, verdict, scope, ApprovalVia::Policy);
}

ApprovalRecord
ApprovalRegistry::decide_operator(std::string_view identifier,
                                  ApprovalVerdict verdict,
                                  std::optional<ApprovalScope> scope) {
  Entry &selected = entry(identifier);
  if (selected.record.state != ApprovalState::Presented) {
    fail("operator can decide only a PRESENTED approval");
  }
  return decide(selected, verdict, scope, ApprovalVia::Operator);
}

void ApprovalRegistry::timeout(std::string identifier) {
  const auto found = entries_.find(identifier);
  if (found == entries_.end() || found->second.record.terminal()) {
    return;
  }
  const ApprovalVerdict verdict = found->second.record.request.timeout_default;
  finish(found->second, ApprovalState::TimedOut, verdict,
         verdict == ApprovalVerdict::Allow
             ? std::optional<ApprovalScope>{ApprovalScope::Once}
             : std::optional<ApprovalScope>{},
         ApprovalVia::TimeoutDefault, "approval.timed_out");
}

ApprovalRecord ApprovalRegistry::withdraw(std::string_view identifier) {
  Entry &selected = entry(identifier);
  if (selected.record.terminal()) {
    fail("terminal approval cannot be withdrawn");
  }
  return finish(selected, ApprovalState::Withdrawn, std::nullopt, std::nullopt,
                ApprovalVia::Withdrawn, "approval.withdrawn");
}

void ApprovalRegistry::close() {
  if (closed_) {
    return;
  }
  closed_ = true;
  std::exception_ptr first_error;
  for (const std::string &identifier : pending_identifiers()) {
    try {
      withdraw(identifier);
    } catch (...) {
      if (!first_error) {
        first_error = std::current_exception();
      }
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
    admission_records_.clear();
  }
  event_sink_ = {};
  audit_ = nullptr;
  remembered_policy_ = nullptr;
  transition_observers_.clear();
  presenter_owner_.clear();
  lifetime_.reset();
  if (first_error) {
    std::rethrow_exception(first_error);
  }
}

} // namespace avui::control

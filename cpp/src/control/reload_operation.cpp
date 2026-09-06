// Server-side `config.reload` operation adapter (AVUI-CFG-023, ADR-0002,
// spec file 10 §11.3.4/§11.7). See reload_operation.hpp for the contract.
#include <avui/control/reload_operation.hpp>

#include <algorithm>
#include <atomic>
#include <deque>
#include <map>
#include <mutex>
#include <set>
#include <utility>
#include <vector>

#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/operation_catalog.hpp>
#include <avui/control/session.hpp>
#include <avui/core/address.hpp>
#include <avui/core/error.hpp>
#include <avui/persistence/snapshot.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaxTextScalars = 1024;
constexpr std::size_t kMaximumIdempotencyEntries = 1024;
constexpr std::size_t kMaximumDeltaSummaryEntries = 4096;

[[noreturn]] void envelope_fail(ControlErrorCode code,
                                const std::string &message) {
  throw ControlEnvelopeError(code, message);
}

void require_bounded_text(const std::string &value, std::string_view field) {
  if (value.empty() || value.find('\0') != std::string::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > kMaxTextScalars) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "envelope field '" + std::string(field) +
                      "' must be bounded non-empty text");
  }
}

void require_single_line(std::string value, std::string &into) {
  for (char &character : value) {
    if (character == '\n' || character == '\r') {
      character = ' ';
    }
  }
  if (value.empty() || value.find('\0') != std::string::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > kMaxTextScalars) {
    value = "operation failed with an unusable diagnostic";
  }
  into = std::move(value);
}

bool known_category(std::string_view category) {
  static const std::set<std::string> values = {"config", "application",
                                               "protocol", "capability"};
  return values.count(std::string(category)) != 0;
}

bool known_code(std::string_view code) {
  static const std::set<std::string> values = {
      "validation.failed",    "capability.denied",
      "consent.required",     "consent.denied",
      "session.not-active",   "operation.timeout",
      "operation.cancelled",  "config.reload.failed",
      "address.unresolvable", "envelope.unsupported-version"};
  return values.count(std::string(code)) != 0;
}

ConfigReloadError make_error(std::string code, std::string category,
                             bool retryable, std::string message,
                             std::optional<nlohmann::json> context = {}) {
  ConfigReloadError result;
  require_single_line(std::move(code), result.code);
  require_single_line(std::move(category), result.category);
  result.retryable = retryable;
  require_single_line(std::move(message), result.message);
  result.context = std::move(context);
  return result;
}

// Deterministic canonical serialization: sorted keys (nlohmann's ordered
// object), compact separators, raw UTF-8, strict error handling — byte-form
// equivalent to the shared Python canonical serialization.
std::string canonical_serialization(const nlohmann::json &value) {
  return value.dump(-1, ' ', false, nlohmann::json::error_handler_t::strict);
}

void validate_json_domain(const nlohmann::json &value, std::size_t depth,
                          std::size_t &nodes) {
  if (++nodes > 100'000) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload document exceeds its node bound");
  }
  if (depth > kConfigReloadMaxDocumentDepth) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload document exceeds the canonical depth bound of 64");
  }
  if (value.is_object()) {
    for (auto entry = value.begin(); entry != value.end(); ++entry) {
      validate_json_domain(entry.value(), depth + 1, nodes);
    }
    return;
  }
  if (value.is_array()) {
    for (const auto &item : value) {
      validate_json_domain(item, depth + 1, nodes);
    }
  }
}

nlohmann::json redacted_envelope_payload(const ConfigReloadEnvelope &envelope) {
  nlohmann::json arguments = {
      {"documentDigest", envelope.arguments.document_digest},
      {"allow",
       {{"providerRestart", envelope.arguments.allowance.provider_restart},
        {"viewRebuild", envelope.arguments.allowance.view_rebuild}}}};
  return {{"id", envelope.id},
          {"method", std::string(kConfigReloadMethod)},
          {"target", envelope.target},
          {"traceId", envelope.trace_id},
          {"arguments", std::move(arguments)}};
}

std::string idempotency_fingerprint(const ConfigReloadEnvelope &envelope) {
  return envelope.target + "\x1f" + envelope.arguments.document_digest +
         "\x1f" + (envelope.arguments.allowance.provider_restart ? "1" : "0") +
         (envelope.arguments.allowance.view_rebuild ? "1" : "0");
}

struct AuditOrigin {
  std::string session_id;
  std::string adapter;
  AuditClientIdentity identity;
};

AuditOrigin audit_origin(SessionRegistry *sessions,
                         const ConfigReloadEnvelope &envelope) {
  if (!envelope.session_id || *envelope.session_id == "internal") {
    return {"internal", "host", internal_audit_identity()};
  }
  const auto record = sessions == nullptr
                          ? std::optional<SessionRecord>{}
                          : sessions->find_for_admission(*envelope.session_id);
  if (!record) {
    return {
        *envelope.session_id, "host", {"unknown", "", "unknown", "unknown"}};
  }
  return {record->identifier,
          to_string(record->adapter),
          {record->identity.name, record->identity.version,
           record->identity.transport, record->identity.origin}};
}

void audit_append(AuditLog *audit, SessionRegistry *sessions,
                  const ConfigReloadEnvelope &envelope, std::string event,
                  std::string status, nlohmann::json payload,
                  std::optional<AuditCapabilityCheck> capability_check = {},
                  std::optional<std::string> approval_ref = {},
                  std::optional<std::string> error_code = {}) {
  if (audit == nullptr) {
    return;
  }
  const AuditOrigin origin = audit_origin(sessions, envelope);
  AuditEntry entry;
  entry.session_id = origin.session_id;
  entry.adapter = origin.adapter;
  entry.client_identity = origin.identity;
  entry.trace_id = envelope.trace_id;
  entry.event = std::move(event);
  entry.status = std::move(status);
  entry.payload = std::move(payload);
  entry.operation = std::string(kConfigReloadMethod);
  if (!envelope.target.empty()) {
    entry.target = envelope.target;
  }
  entry.capability_check = std::move(capability_check);
  entry.approval_ref = std::move(approval_ref);
  entry.error_code = std::move(error_code);
  audit->append(std::move(entry));
}

void audit_capability(AuditLog *audit, SessionRegistry *sessions,
                      const ConfigReloadEnvelope &envelope,
                      ConfigReloadAuthority decision) {
  const char *result = decision == ConfigReloadAuthority::Granted ? "granted"
                       : decision == ConfigReloadAuthority::ConsentRequired
                           ? "consent-required"
                           : "denied";
  std::optional<std::string> error_code;
  if (decision == ConfigReloadAuthority::Denied) {
    error_code = to_string(ControlErrorCode::CapabilityDenied);
  } else if (decision == ConfigReloadAuthority::ConsentRequired) {
    error_code = to_string(ControlErrorCode::ConsentRequired);
  }
  audit_append(audit, sessions, envelope, "capability.check", result,
               redacted_envelope_payload(envelope),
               AuditCapabilityCheck{std::string(kConfigReloadGrant), result},
               {}, std::move(error_code));
}

// Map an engine failure carrying a stable `avui::Error` code onto the
// closed response vocabulary. The message and context already went through
// the error root's sanitization pipeline, so no raw secret or hostile text
// survives the mapping.
ConfigReloadError map_engine_error(const avui::Error &failure) {
  const std::string &code = failure.code();
  nlohmann::json context = failure.context().is_object()
                               ? failure.context()
                               : nlohmann::json::object();
  if (code == "config.reload.failed") {
    return make_error(code, "config", failure.retryable(), failure.summary(),
                      std::move(context));
  }
  if (code == "capability.denied") {
    return make_error(to_string(ControlErrorCode::CapabilityDenied),
                      "capability", failure.retryable(), failure.summary(),
                      std::move(context));
  }
  if (code == "operation.cancelled") {
    return make_error(to_string(ControlErrorCode::OperationCancelled),
                      "protocol", false, failure.summary(), std::move(context));
  }
  if (code == "config.reload.validation_failed") {
    context["engineCode"] = code;
    return make_error(to_string(ControlErrorCode::ValidationFailed),
                      "application", true, failure.summary(),
                      std::move(context));
  }
  context["engineCode"] = code;
  return make_error(to_string(ControlErrorCode::ValidationFailed),
                    "application", false, failure.summary(),
                    std::move(context));
}

void invoke_completion(
    const std::function<void(ConfigReloadOutcome)> &completion,
    ConfigReloadOutcome outcome, ConfigReloadServiceCounters &counters,
    std::mutex &mutex) {
  try {
    completion(std::move(outcome));
  } catch (...) {
    std::lock_guard<std::mutex> lock(mutex);
    ++counters.completion_failures;
  }
}

} // namespace

std::string config_reload_document_digest(const nlohmann::json &document) {
  // persistence::sha256_digest already emits the `sha256:<hex>` spelling.
  return persistence::sha256_digest(canonical_serialization(document));
}

void validate_config_reload_document(const nlohmann::json &document) {
  if (!document.is_object()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload document must be a canonical avui.app/v1 object");
  }
  std::size_t nodes = 0;
  validate_json_domain(document, 0, nodes);
}

ConfigReloadArguments
parse_config_reload_arguments(const nlohmann::json &arguments) {
  if (!arguments.is_object()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "config.reload arguments must be an object");
  }
  for (auto entry = arguments.begin(); entry != arguments.end(); ++entry) {
    if (entry.key() != "document" && entry.key() != "documentDigest" &&
        entry.key() != "allow") {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "config.reload arguments contain an unknown field");
    }
  }
  const auto document = arguments.find("document");
  const auto digest = arguments.find("documentDigest");
  if (document == arguments.end() || digest == arguments.end()) {
    envelope_fail(
        ControlErrorCode::ValidationFailed,
        "config.reload arguments require document and documentDigest");
  }
  validate_config_reload_document(*document);
  if (!digest->is_string()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "config.reload documentDigest must be a sha256: string");
  }
  const std::string digest_value = digest->get<std::string>();
  if (digest_value.size() != 71 || digest_value.rfind("sha256:", 0) != 0 ||
      !std::all_of(digest_value.begin() + 7, digest_value.end(),
                   [](unsigned char character) {
                     return (character >= '0' && character <= '9') ||
                            (character >= 'a' && character <= 'f');
                   })) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "config.reload documentDigest must be a sha256: string");
  }
  const std::string computed = config_reload_document_digest(*document);
  if (computed != digest_value) {
    envelope_fail(
        ControlErrorCode::ValidationFailed,
        "config.reload documentDigest does not match the received document");
  }
  ConfigReloadArguments result;
  result.document = *document;
  result.document_digest = digest_value;
  const auto allow = arguments.find("allow");
  if (allow != arguments.end() && !allow->is_null()) {
    if (!allow->is_object()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "config.reload allow must be an object");
    }
    for (auto entry = allow->begin(); entry != allow->end(); ++entry) {
      if (entry.key() != "providerRestart" && entry.key() != "viewRebuild") {
        envelope_fail(ControlErrorCode::ValidationFailed,
                      "config.reload allow contains an unknown member");
      }
      if (!entry.value().is_boolean()) {
        envelope_fail(ControlErrorCode::ValidationFailed,
                      "config.reload allow members must be booleans");
      }
    }
    if (const auto provider = allow->find("providerRestart");
        provider != allow->end()) {
      result.allowance.provider_restart = provider->get<bool>();
    }
    if (const auto view = allow->find("viewRebuild"); view != allow->end()) {
      result.allowance.view_rebuild = view->get<bool>();
    }
  }
  return result;
}

bool ConfigReloadEnvelope::internal_consumer() const noexcept {
  return !session_id.has_value() || *session_id == "internal";
}

ConfigReloadEnvelope
decode_config_reload_envelope(const nlohmann::json &document) {
  if (!document.is_object()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "control envelope must be an object");
  }
  const auto envelope_field = document.find("envelope");
  if (envelope_field == document.end() || !envelope_field->is_string() ||
      envelope_field->get<std::string>() != kControlEnvelope) {
    envelope_fail(ControlErrorCode::UnsupportedVersion,
                  "unsupported envelope; supported versions: avui.control/v1");
  }
  for (const std::string_view field :
       {"id", "method", "target", "arguments", "traceId"}) {
    if (document.find(std::string(field)) == document.end()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "envelope is missing required field '" +
                        std::string(field) + "'");
    }
  }
  ConfigReloadEnvelope result;
  {
    const std::string id = document.at("id").get<std::string>();
    require_bounded_text(id, "id");
    result.id = id;
  }
  {
    const std::string method = document.at("method").get<std::string>();
    if (method != kConfigReloadMethod) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "envelope method is not config.reload");
    }
  }
  {
    const std::string target = document.at("target").get<std::string>();
    require_bounded_text(target, "target");
    Address address;
    try {
      address = parse(target);
      result.target = canonicalize(target);
    } catch (const AddressError &) {
      envelope_fail(ControlErrorCode::AddressUnresolvable,
                    "control target is not a valid avui address");
    }
    if (address.object_class() != "app") {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "config.reload targets the application scope only "
                    "(avui://app/{app})");
    }
  }
  try {
    result.arguments = parse_config_reload_arguments(document.at("arguments"));
  } catch (const ControlEnvelopeError &) {
    throw;
  } catch (const std::exception &) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "config.reload arguments are invalid");
  }
  {
    const std::string trace = document.at("traceId").get<std::string>();
    require_bounded_text(trace, "traceId");
    result.trace_id = trace;
  }
  result.capability_token = [&]() -> std::optional<std::string> {
    const auto token = document.find("capabilityToken");
    if (token == document.end() || token->is_null()) {
      return std::nullopt;
    }
    if (!token->is_string()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "capabilityToken must be bounded text");
    }
    return token->get<std::string>();
  }();
  if (!result.capability_token) {
    envelope_fail(ControlErrorCode::CapabilityDenied,
                  "operation 'config.reload' requires a capability token");
  }
  const auto session = document.find("sessionId");
  if (session != document.end() && !session->is_null()) {
    if (!session->is_string()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "sessionId must be bounded text");
    }
    result.session_id = session->get<std::string>();
    require_bounded_text(*result.session_id, "sessionId");
  }
  const auto cancellation = document.find("cancellationToken");
  if (cancellation != document.end() && !cancellation->is_null()) {
    if (!cancellation->is_string()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "cancellationToken must be bounded text");
    }
    result.cancellation_token = cancellation->get<std::string>();
    require_bounded_text(*result.cancellation_token, "cancellationToken");
  }
  const auto idempotency = document.find("idempotencyKey");
  if (idempotency != document.end() && !idempotency->is_null()) {
    if (!idempotency->is_string()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "idempotencyKey must be bounded text");
    }
    result.idempotency_key = idempotency->get<std::string>();
    require_bounded_text(*result.idempotency_key, "idempotencyKey");
  }
  result.timeout_ms = kConfigReloadDefaultTimeoutMs;
  const auto timeout = document.find("timeoutMs");
  if (timeout != document.end() && !timeout->is_null()) {
    // Schema 11.1: exceeding the catalog bound clamps to the bound.
    if (!timeout->is_number_unsigned() && !timeout->is_number_integer()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "timeoutMs must be a bounded integer");
    }
    if (timeout->is_number_integer() && timeout->get<std::int64_t>() < 0) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "timeoutMs must be a bounded integer");
    }
    const std::uint64_t requested =
        timeout->is_number_unsigned()
            ? timeout->get<std::uint64_t>()
            : static_cast<std::uint64_t>(timeout->get<std::int64_t>());
    result.timeout_ms = requested <= kConfigReloadMinimumTimeoutMs
                            ? kConfigReloadMinimumTimeoutMs
                        : requested >= kConfigReloadMaximumTimeoutMs
                            ? kConfigReloadMaximumTimeoutMs
                            : static_cast<std::uint32_t>(requested);
  }
  return result;
}

ConfigReloadAuthority
default_config_reload_authorizer(const ConfigReloadEnvelope &envelope) {
  return envelope.internal_consumer() ? ConfigReloadAuthority::Granted
                                      : ConfigReloadAuthority::ConsentRequired;
}

void ConfigReloadError::validate() const {
  if (!known_code(code)) {
    throw std::invalid_argument("config.reload error code is unknown");
  }
  if (!known_category(category)) {
    throw std::invalid_argument("config.reload error category is unknown");
  }
  if (message.empty() || message.find('\0') != std::string::npos ||
      !text::is_valid_utf8(message) ||
      message.find('\n') != std::string::npos ||
      message.find('\r') != std::string::npos) {
    throw std::invalid_argument(
        "config.reload error message must be bounded single-line text");
  }
  if (context && !context->is_object()) {
    throw std::invalid_argument(
        "config.reload error context must be an object");
  }
}

nlohmann::json ConfigReloadError::to_json() const {
  validate();
  nlohmann::json result = {{"code", code},
                           {"category", category},
                           {"retryable", retryable},
                           {"message", message}};
  if (context) {
    result["context"] = *context;
  }
  return result;
}

void ConfigReloadOutcome::validate() const {
  if (id.empty() || trace_id.empty()) {
    throw std::invalid_argument(
        "config.reload outcome requires id and trace id");
  }
  if (result.has_value() == error.has_value()) {
    throw std::invalid_argument(
        "config.reload outcome requires exactly one result or error");
  }
  if (result && !result->is_object()) {
    throw std::invalid_argument(
        "config.reload outcome result must be an object");
  }
  if (error) {
    error->validate();
  }
}

nlohmann::json ConfigReloadOutcome::to_json() const {
  validate();
  nlohmann::json output = {{"id", id}, {"traceId", trace_id}};
  if (result) {
    output["result"] = *result;
  } else {
    output["error"] = error->to_json();
  }
  return output;
}

ConfigReloadOutcome
ConfigReloadOutcome::success(const ConfigReloadEnvelope &envelope,
                             nlohmann::json result) {
  ConfigReloadOutcome output;
  output.id = envelope.id;
  output.trace_id = envelope.trace_id;
  output.result = std::move(result);
  output.validate();
  return output;
}

ConfigReloadOutcome
ConfigReloadOutcome::failure(const ConfigReloadEnvelope &envelope,
                             ConfigReloadError error) {
  ConfigReloadOutcome output;
  output.id = envelope.id;
  output.trace_id = envelope.trace_id;
  output.error = std::move(error);
  output.validate();
  return output;
}

ControlOutcome ConfigReloadOutcome::to_control_outcome() const {
  validate();
  ControlEnvelope envelope;
  envelope.id = id;
  envelope.trace_id = trace_id;
  envelope.method = std::string(kConfigReloadMethod);
  envelope.target = "avui://app/reload";
  if (result) {
    return ControlOutcome::success(envelope, *result);
  }
  ControlErrorCode code = ControlErrorCode::ValidationFailed;
  if (error->code == "capability.denied") {
    code = ControlErrorCode::CapabilityDenied;
  } else if (error->code == "consent.required") {
    code = ControlErrorCode::ConsentRequired;
  } else if (error->code == "consent.denied") {
    code = ControlErrorCode::ConsentDenied;
  } else if (error->code == "session.not-active") {
    code = ControlErrorCode::SessionNotActive;
  } else if (error->code == "operation.timeout") {
    code = ControlErrorCode::OperationTimeout;
  } else if (error->code == "operation.cancelled") {
    code = ControlErrorCode::OperationCancelled;
  } else if (error->code == "address.unresolvable") {
    code = ControlErrorCode::AddressUnresolvable;
  } else if (error->code == "envelope.unsupported-version") {
    code = ControlErrorCode::UnsupportedVersion;
  } else if (error->code == "config.reload.failed") {
    code = ControlErrorCode::ConfigReloadFailed;
  }
  StructuredControlError mapped;
  mapped.code = code;
  mapped.category = error->category;
  mapped.retryable = error->retryable;
  mapped.message = error->message;
  mapped.context = error->context;
  return ControlOutcome::failure(envelope, std::move(mapped));
}

struct ConfigReloadService::State
    : public std::enable_shared_from_this<ConfigReloadService::State> {
  struct InFlight {
    ConfigReloadEnvelope envelope;
    Completion completion;
    std::int64_t submitted_ms = 0;
    std::shared_ptr<std::atomic<bool>> cancelled;
    std::shared_ptr<std::atomic<bool>> delivered;
    Scheduler::TimerId timer_id = 0;
    bool consent_parked = false;
    bool consent_once = false;
    std::string approval_identifier;
    std::string approval_address; // canonical avui://app/{app}/approval/{id}

    // Exactly-once delivery across the timeout, cancellation, and
    // completion races; every copy of one operation shares the flag.
    bool claim_delivery() const { return delivered->exchange(true); }
  };

  struct IdempotencyEntry {
    std::string fingerprint;
    std::vector<std::pair<std::string, Completion>> waiters;
    std::optional<ConfigReloadOutcome> terminal;
  };

  State(Queue &selected_queue, Scheduler &selected_scheduler,
        ConfigReloadExecutor selected_executor,
        ConfigReloadPreviewer selected_previewer,
        ApprovalRegistry *selected_approvals, AuditLog *selected_audit,
        ConfigReloadAuthorizer selected_authorizer,
        SessionRegistry *selected_sessions)
      : queue(&selected_queue), scheduler(&selected_scheduler),
        executor(std::move(selected_executor)),
        previewer(std::move(selected_previewer)), approvals(selected_approvals),
        audit(selected_audit), authorizer(std::move(selected_authorizer)),
        sessions(selected_sessions) {}

  ConfigReloadAuthority authority(const ConfigReloadEnvelope &envelope,
                                  bool consent_once) const {
    if (consent_once) {
      return ConfigReloadAuthority::Granted;
    }
    return authorizer ? authorizer(envelope)
                      : default_config_reload_authorizer(envelope);
  }

  void deliver(InFlight operation, ConfigReloadOutcome outcome) {
    if (operation.claim_delivery()) {
      return;
    }
    if (operation.timer_id != 0) {
      scheduler->cancel(operation.timer_id);
    }
    std::vector<std::pair<std::string, Completion>> waiters;
    {
      std::lock_guard<std::mutex> lock(mutex);
      active.erase(operation.envelope.trace_id);
      if (operation.envelope.cancellation_token) {
        tokens.erase(*operation.envelope.cancellation_token);
      }
      if (outcome.ok()) {
        ++counters.completed;
      } else {
        ++counters.failed;
      }
    }
    audit_terminal(operation, outcome);
    if (operation.envelope.idempotency_key) {
      std::lock_guard<std::mutex> lock(mutex);
      const std::string key =
          operation.envelope.session_id.value_or("internal") + "\x1f" +
          *operation.envelope.idempotency_key;
      auto &entry = idempotency[key];
      entry.terminal = outcome;
      completed_idempotency.push_back(key);
      while (completed_idempotency.size() > kMaximumIdempotencyEntries) {
        idempotency.erase(completed_idempotency.front());
        completed_idempotency.pop_front();
      }
      waiters = std::move(entry.waiters);
      entry.waiters.clear();
    }
    // Joined retries receive the recorded first outcome under their own
    // envelope ids; every completion runs outside the state lock.
    for (auto &[waiter_id, waiter_completion] : waiters) {
      ConfigReloadOutcome replayed = outcome;
      replayed.id = waiter_id;
      invoke_completion(waiter_completion, std::move(replayed), counters,
                        mutex);
    }
    invoke_completion(operation.completion, std::move(outcome), counters,
                      mutex);
  }

  void audit_terminal(const InFlight &operation,
                      const ConfigReloadOutcome &outcome) {
    nlohmann::json payload = redacted_envelope_payload(operation.envelope);
    payload["outcome"] = outcome.ok() ? "completed" : "failed";
    if (outcome.result) {
      if (outcome.result->contains("generation")) {
        payload["generation"] = outcome.result->at("generation");
      }
      if (outcome.result->contains("outcome")) {
        payload["reloadOutcome"] = outcome.result->at("outcome");
      }
    }
    if (outcome.error) {
      payload["errorCode"] = outcome.error->code;
    }
    audit_append(audit, sessions, operation.envelope, "operation.result",
                 outcome.ok() ? "succeeded" : "failed", std::move(payload), {},
                 operation.approval_address.empty()
                     ? std::optional<std::string>{}
                     : std::optional<std::string>{operation.approval_address},
                 outcome.error ? std::optional<std::string>{outcome.error->code}
                               : std::optional<std::string>{});
  }

  void execute(InFlight operation) {
    const std::int64_t now = scheduler->now_ms();
    const std::uint64_t elapsed =
        now >= operation.submitted_ms
            ? static_cast<std::uint64_t>(now - operation.submitted_ms)
            : 0;
    if (elapsed >= operation.envelope.timeout_ms) {
      {
        std::lock_guard<std::mutex> lock(mutex);
        ++counters.timed_out;
      }
      audit_capability(audit, sessions, operation.envelope,
                       authority(operation.envelope, operation.consent_once));
      deliver(operation,
              ConfigReloadOutcome::failure(
                  operation.envelope,
                  make_error(
                      to_string(ControlErrorCode::OperationTimeout), "protocol",
                      true, "config.reload exceeded its timeout",
                      nlohmann::json{{"target", operation.envelope.target}})));
      return;
    }
    // Duplicate trace or cancellation token is a fail-closed conflict.
    bool conflict = false;
    {
      std::lock_guard<std::mutex> lock(mutex);
      conflict = active.count(operation.envelope.trace_id) != 0 ||
                 (operation.envelope.cancellation_token &&
                  tokens.count(*operation.envelope.cancellation_token) != 0);
      if (!conflict) {
        active.emplace(operation.envelope.trace_id, operation);
        if (operation.envelope.cancellation_token) {
          tokens.emplace(*operation.envelope.cancellation_token,
                         operation.envelope.trace_id);
        }
      }
    }
    if (conflict) {
      deliver(operation,
              ConfigReloadOutcome::failure(
                  operation.envelope,
                  make_error(
                      to_string(ControlErrorCode::ValidationFailed), "protocol",
                      false,
                      "reload trace or cancellation token is already active")));
      return;
    }
    // Cooperative cancellation and the twice-checked authority discipline:
    // the engine invokes `authorize` at engine admission and again on the
    // writer immediately before the transaction, and polls `cancelled` at
    // both points (D7).
    std::shared_ptr<std::atomic<bool>> cancelled = operation.cancelled;
    const bool consent_once = operation.consent_once;
    ConfigReloadHooks hooks;
    hooks.authorize = [this, envelope = operation.envelope, consent_once]() {
      const ConfigReloadAuthority decision = authority(envelope, consent_once);
      if (decision != ConfigReloadAuthority::Granted) {
        audit_capability(audit, sessions, envelope, decision);
        throw avui::Error(
            decision == ConfigReloadAuthority::Denied
                ? "config.reload authority was revoked before application"
                : "config.reload requires operator consent",
            [&] {
              avui::Error::Options options;
              options.code = decision == ConfigReloadAuthority::Denied
                                 ? "capability.denied"
                                 : to_string(ControlErrorCode::ConsentRequired);
              options.category = avui::ErrorCategory::Capability;
              options.retry_safe = false;
              options.address = envelope.target;
              return options;
            }());
      }
      audit_capability(audit, sessions, envelope,
                       ConfigReloadAuthority::Granted);
    };
    hooks.cancelled = [cancelled]() { return cancelled->load(); };
    const std::uint64_t remaining = operation.envelope.timeout_ms - elapsed;
    const Scheduler::TimerId timer_id = scheduler->call_later(
        static_cast<std::int64_t>(remaining),
        [owner = weak_from_this(), trace = operation.envelope.trace_id] {
          if (const std::shared_ptr<State> state = owner.lock()) {
            state->timeout(trace);
          }
        });
    operation.timer_id = timer_id;
    {
      std::lock_guard<std::mutex> lock(mutex);
      const auto found = active.find(operation.envelope.trace_id);
      if (found == active.end()) {
        scheduler->cancel(timer_id);
      } else {
        found->second.timer_id = timer_id;
      }
    }
    nlohmann::json result;
    try {
      result = executor(operation.envelope.arguments.document,
                        operation.envelope.arguments.allowance, hooks);
    } catch (const avui::Error &failure) {
      deliver(operation, ConfigReloadOutcome::failure(
                             operation.envelope, map_engine_error(failure)));
      return;
    } catch (const std::exception &failure) {
      // Ordinary containment: bounded, sanitized, no hostile echo.
      std::string message;
      require_single_line(failure.what(), message);
      deliver(operation,
              ConfigReloadOutcome::failure(
                  operation.envelope,
                  make_error(to_string(ControlErrorCode::ValidationFailed),
                             "application", false,
                             "reload target rejected the validated delta",
                             nlohmann::json{{"diagnostic", message}})));
      return;
    }
    // Non-`std::exception` conditions propagate untouched (fatal
    // propagation invariant).
    if (!result.is_object()) {
      deliver(operation,
              ConfigReloadOutcome::failure(
                  operation.envelope,
                  make_error(to_string(ControlErrorCode::ValidationFailed),
                             "protocol", false,
                             "reload engine returned an unusable result")));
      return;
    }
    deliver(operation, ConfigReloadOutcome::success(operation.envelope,
                                                    std::move(result)));
  }

  void timeout(std::string trace_id) {
    InFlight operation;
    {
      std::lock_guard<std::mutex> lock(mutex);
      const auto found = active.find(trace_id);
      if (found == active.end()) {
        return;
      }
      operation = found->second;
      ++counters.timed_out;
    }
    operation.timer_id = 0; // already fired
    deliver(
        operation,
        ConfigReloadOutcome::failure(
            operation.envelope,
            make_error(to_string(ControlErrorCode::OperationTimeout),
                       "protocol", true, "config.reload exceeded its timeout",
                       nlohmann::json{{"target", operation.envelope.target}})));
  }

  void cancel_by_token(std::string cancellation_token) {
    InFlight operation;
    {
      std::lock_guard<std::mutex> lock(mutex);
      const auto found = tokens.find(cancellation_token);
      if (found == tokens.end()) {
        return;
      }
      const auto active_entry = active.find(found->second);
      if (active_entry == active.end() ||
          !active_entry->second.envelope.cancellation_token ||
          *active_entry->second.envelope.cancellation_token !=
              cancellation_token) {
        return;
      }
      operation = active_entry->second;
      ++counters.cancelled;
    }
    operation.cancelled->store(true);
    deliver(
        operation,
        ConfigReloadOutcome::failure(
            operation.envelope,
            make_error(to_string(ControlErrorCode::OperationCancelled),
                       "protocol", false, "config.reload cancelled",
                       nlohmann::json{{"target", operation.envelope.target}})));
  }

  void approval_terminal(const ApprovalRecord &record) {
    const std::weak_ptr<State> owner = weak_from_this();
    Message message;
    message.lane = Lane::Internal;
    message.fn = [owner, record]() {
      const std::shared_ptr<State> selected = owner.lock();
      if (selected == nullptr) {
        return;
      }
      InFlight operation;
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        const auto parked_entry =
            selected->parked.find(record.request.identifier);
        if (parked_entry == selected->parked.end()) {
          return;
        }
        const auto pending_entry = selected->pending.find(parked_entry->second);
        if (pending_entry == selected->pending.end()) {
          selected->parked.erase(parked_entry);
          return;
        }
        operation = pending_entry->second;
        selected->pending.erase(pending_entry);
        selected->parked.erase(parked_entry);
      }
      const bool allowed = record.verdict == ApprovalVerdict::Allow &&
                           record.scope.has_value() &&
                           (record.state == ApprovalState::Decided ||
                            record.state == ApprovalState::TimedOut);
      if (!allowed) {
        {
          std::lock_guard<std::mutex> lock(selected->mutex);
          ++selected->counters.consent_denied;
        }
        selected->deliver(
            operation,
            ConfigReloadOutcome::failure(
                operation.envelope,
                make_error(
                    to_string(ControlErrorCode::ConsentDenied), "capability",
                    false, "operator consent was not granted",
                    nlohmann::json{{"approval", record.address},
                                   {"state", to_string(record.state)},
                                   {"target", operation.envelope.target}})));
        return;
      }
      {
        std::lock_guard<std::mutex> lock(selected->mutex);
        ++selected->counters.consent_resumed;
      }
      // The approved continuation executes the parked envelope exactly
      // once. `Once` satisfies the final-action recheck for this envelope
      // only; Session/Scoped/Remembered continuations execute this envelope
      // and would additionally need a durable `config.reload` grant, which
      // requires the central GrantId addition (recorded delta).
      operation.consent_once = *record.scope == ApprovalScope::Once;
      selected->execute(std::move(operation));
    };
    if (queue->post(std::move(message)) == PostResult::Rejected) {
      // The consent continuation could not be admitted: complete honestly.
      InFlight operation;
      {
        std::lock_guard<std::mutex> lock(mutex);
        const auto parked_entry = parked.find(record.request.identifier);
        if (parked_entry == parked.end()) {
          return;
        }
        const auto pending_entry = pending.find(parked_entry->second);
        if (pending_entry == pending.end()) {
          parked.erase(parked_entry);
          return;
        }
        operation = pending_entry->second;
        pending.erase(pending_entry);
        parked.erase(parked_entry);
        ++counters.consent_denied;
      }
      deliver(operation,
              ConfigReloadOutcome::failure(
                  operation.envelope,
                  make_error(to_string(ControlErrorCode::OperationCancelled),
                             "protocol", true,
                             "control queue rejected the consent continuation",
                             nlohmann::json{{"approval", record.address}})));
    }
  }

  Queue *queue = nullptr;
  Scheduler *scheduler = nullptr;
  ConfigReloadExecutor executor;
  ConfigReloadPreviewer previewer;
  ApprovalRegistry *approvals = nullptr;
  AuditLog *audit = nullptr;
  ConfigReloadAuthorizer authorizer;
  SessionRegistry *sessions = nullptr;
  bool closed = false;
  std::uint64_t next_request = 0;
  std::uint64_t next_approval = 0;
  std::map<std::uint64_t, InFlight> pending;
  std::map<std::string, InFlight> active;
  std::map<std::string, std::string> tokens;
  std::map<std::string, std::uint64_t> parked; // approval identifier -> request
  std::map<std::string, IdempotencyEntry> idempotency;
  std::deque<std::string> completed_idempotency;
  std::vector<std::pair<std::string, Completion>> waiters;
  mutable std::mutex mutex;
  ConfigReloadServiceCounters counters;
};

ConfigReloadService::ConfigReloadService(Queue &queue, Scheduler &scheduler,
                                         ConfigReloadExecutor executor,
                                         ConfigReloadPreviewer previewer,
                                         ApprovalRegistry *approvals,
                                         AuditLog *audit,
                                         ConfigReloadAuthorizer authorizer,
                                         SessionRegistry *sessions)
    : queue_(&queue), scheduler_(&scheduler),
      state_(std::make_shared<State>(queue, scheduler, std::move(executor),
                                     std::move(previewer), approvals, audit,
                                     std::move(authorizer), sessions)) {}

ConfigReloadService::~ConfigReloadService() { close(); }

bool ConfigReloadService::submit(const nlohmann::json &envelope_document,
                                 Completion completion) {
  const std::shared_ptr<State> state = state_;
  if (!completion) {
    throw std::invalid_argument("config.reload completion is required");
  }
  std::optional<ConfigReloadEnvelope> envelope;
  try {
    envelope = decode_config_reload_envelope(envelope_document);
  } catch (const ControlEnvelopeError &failure) {
    ConfigReloadError error;
    error.code = to_string(failure.code());
    error.category = "protocol";
    error.retryable = failure.code() == ControlErrorCode::OperationTimeout;
    require_single_line(failure.what(), error.message);
    ConfigReloadEnvelope rejected;
    rejected.id = envelope_document.is_object() &&
                          envelope_document.contains("id") &&
                          envelope_document.at("id").is_string()
                      ? envelope_document.at("id").get<std::string>()
                      : "unknown";
    rejected.trace_id = envelope_document.is_object() &&
                                envelope_document.contains("traceId") &&
                                envelope_document.at("traceId").is_string()
                            ? envelope_document.at("traceId").get<std::string>()
                            : "unknown";
    ConfigReloadOutcome outcome =
        ConfigReloadOutcome::failure(rejected, std::move(error));
    audit_append(state->audit, state->sessions, rejected, "operation.result",
                 "failed", nlohmann::json::object(), {}, {},
                 outcome.error->code);
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.failed;
    }
    invoke_completion(completion, std::move(outcome), state->counters,
                      state->mutex);
    return true;
  }
  if (state->closed) {
    ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
        *envelope,
        make_error(to_string(ControlErrorCode::OperationCancelled), "protocol",
                   false, "control dispatcher closed during admission"));
    invoke_completion(completion, std::move(outcome), state->counters,
                      state->mutex);
    return true;
  }

  // Dispatch-time session and authority checks (D7), before queue
  // submission. Internal consumers pass by transport trust stance.
  std::optional<ConfigReloadAuthority> routed;
  if (!envelope->internal_consumer()) {
    const auto record =
        state->sessions == nullptr
            ? std::optional<SessionRecord>{}
            : state->sessions->find_for_admission(*envelope->session_id);
    if (!record || record->state != SessionState::Active) {
      ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
          *envelope,
          make_error(to_string(ControlErrorCode::SessionNotActive),
                     "capability", true, "control session is not active",
                     nlohmann::json{{"sessionId", *envelope->session_id}}));
      {
        std::lock_guard<std::mutex> lock(state->mutex);
        ++state->counters.failed;
      }
      invoke_completion(completion, std::move(outcome), state->counters,
                        state->mutex);
      return true;
    }
    const ConfigReloadAuthority decision = state->authority(*envelope, false);
    audit_capability(state->audit, state->sessions, *envelope, decision);
    if (decision != ConfigReloadAuthority::Granted) {
      routed = decision;
    }
  }

  State::InFlight operation;
  operation.envelope = std::move(*envelope);
  operation.completion = std::move(completion);
  operation.cancelled = std::make_shared<std::atomic<bool>>(false);
  operation.delivered = std::make_shared<std::atomic<bool>>(false);

  if (routed == ConfigReloadAuthority::Denied) {
    ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
        operation.envelope,
        make_error(
            to_string(ControlErrorCode::CapabilityDenied), "capability", false,
            "control session cannot reload this application",
            nlohmann::json{{"target", operation.envelope.target},
                           {"capability", std::string(kConfigReloadGrant)}}));
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      ++state->counters.denied;
      ++state->counters.failed;
    }
    state->audit_terminal(operation, outcome);
    invoke_completion(operation.completion, std::move(outcome), state->counters,
                      state->mutex);
    return true;
  }

  // Idempotency (D1): non-idempotent operation, retries join or replay.
  if (operation.envelope.idempotency_key) {
    const std::string key = operation.envelope.session_id.value_or("internal") +
                            "\x1f" + *operation.envelope.idempotency_key;
    const std::string fingerprint = idempotency_fingerprint(operation.envelope);
    bool conflict = false;
    bool joined = false;
    std::optional<ConfigReloadOutcome> cached;
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      auto found = state->idempotency.find(key);
      if (found == state->idempotency.end()) {
        State::IdempotencyEntry entry;
        entry.fingerprint = fingerprint;
        state->idempotency.emplace(key, std::move(entry));
      } else if (found->second.fingerprint != fingerprint) {
        conflict = true;
      } else if (found->second.terminal) {
        cached = found->second.terminal;
      } else {
        found->second.waiters.emplace_back(operation.envelope.id,
                                           operation.completion);
        joined = true;
      }
    }
    if (conflict) {
      ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
          operation.envelope,
          make_error(to_string(ControlErrorCode::ValidationFailed), "protocol",
                     false,
                     "idempotencyKey was reused for a different reload"));
      invoke_completion(operation.completion, std::move(outcome),
                        state->counters, state->mutex);
      return true;
    }
    if (cached) {
      ConfigReloadOutcome replayed = *cached;
      replayed.id = operation.envelope.id;
      invoke_completion(operation.completion, std::move(replayed),
                        state->counters, state->mutex);
      return true;
    }
    if (joined) {
      return true;
    }
  }

  // Consent routing for external sessions (S3, D7): park behind an approval
  // request carrying the redacted delta summary, emit consent.required
  // immediately, and resume on the approval's terminal state.
  if (routed == ConfigReloadAuthority::ConsentRequired) {
    if (state->approvals == nullptr) {
      ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
          operation.envelope,
          make_error(to_string(ControlErrorCode::ConsentDenied), "capability",
                     false, "approval service is unavailable",
                     nlohmann::json{{"target", operation.envelope.target}}));
      {
        std::lock_guard<std::mutex> lock(state->mutex);
        ++state->counters.consent_denied;
        ++state->counters.failed;
      }
      state->audit_terminal(operation, outcome);
      invoke_completion(operation.completion, std::move(outcome),
                        state->counters, state->mutex);
      return true;
    }
    nlohmann::json summary = nlohmann::json::array();
    if (state->previewer) {
      try {
        summary = state->previewer(operation.envelope.arguments.document,
                                   operation.envelope.arguments.allowance);
      } catch (const std::exception &) {
        summary = nlohmann::json::array();
      }
      if (!summary.is_array()) {
        summary = nlohmann::json::array();
      }
      if (summary.size() > kMaximumDeltaSummaryEntries) {
        summary = nlohmann::json::array({nlohmann::json{{"truncated", true}}});
      }
    }
    const auto record =
        state->sessions->find_for_admission(*operation.envelope.session_id);
    ApprovalRequest request;
    request.capability = std::string(kConfigReloadGrant);
    request.operation = std::string(kConfigReloadMethod);
    request.target = operation.envelope.target;
    request.arguments = {
        {"documentDigest", operation.envelope.arguments.document_digest},
        {"allow",
         {{"providerRestart",
           operation.envelope.arguments.allowance.provider_restart},
          {"viewRebuild",
           operation.envelope.arguments.allowance.view_rebuild}}},
        {"deltaSummary", std::move(summary)}};
    request.origin =
        ApprovalOrigin{ApprovalOriginKind::External, record->identity.name,
                       record->identity.version,     record->identity.transport,
                       to_string(record->adapter),   record->identity.origin};
    request.risk = ApprovalRisk::High;
    request.trace_id = operation.envelope.trace_id;
    request.consequences =
        "Applies a validated configuration delta to the running application; "
        "provider restarts and View rebuilds stop or remount live surfaces.";
    request.data_leaving = false;
    request.session_id = *operation.envelope.session_id;
    request.capability_resource = operation.envelope.target;

    std::string approval_identifier;
    bool parked_full = false;
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      if (state->parked.size() >= kMaximumPendingApprovals) {
        parked_full = true;
      } else {
        do {
          approval_identifier =
              "reload-" + std::to_string(++state->next_approval);
        } while (state->parked.count(approval_identifier) != 0 ||
                 state->approvals->find(approval_identifier).has_value());
      }
    }
    if (parked_full) {
      ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
          operation.envelope,
          make_error(to_string(ControlErrorCode::ConsentDenied), "capability",
                     true, "parked consent-request bound is full",
                     nlohmann::json{{"target", operation.envelope.target}}));
      {
        std::lock_guard<std::mutex> lock(state->mutex);
        ++state->counters.consent_denied;
        ++state->counters.failed;
      }
      state->audit_terminal(operation, outcome);
      invoke_completion(operation.completion, std::move(outcome),
                        state->counters, state->mutex);
      return true;
    }
    bool created = false;
    std::string approval_address;
    try {
      request.identifier = approval_identifier;
      const ApprovalRecord created_record =
          state->approvals->create(std::move(request));
      approval_address = created_record.address;
      state->approvals->set_terminal_sink(
          approval_identifier, [owner = std::weak_ptr<State>(state)](
                                   const ApprovalRecord &terminal) {
            if (const std::shared_ptr<State> selected = owner.lock()) {
              selected->approval_terminal(terminal);
            }
          });
      // The service presents its own overlay request: the operator decides
      // a PRESENTED approval (spec 09 §10.3.1 lifecycle).
      state->approvals->present(approval_identifier);
      created = true;
    } catch (const std::exception &) {
      created = false;
    }
    if (!created) {
      ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
          operation.envelope,
          make_error(to_string(ControlErrorCode::ConsentDenied), "capability",
                     true, "approval request could not be created",
                     nlohmann::json{{"target", operation.envelope.target}}));
      {
        std::lock_guard<std::mutex> lock(state->mutex);
        ++state->counters.consent_denied;
        ++state->counters.failed;
      }
      state->audit_terminal(operation, outcome);
      invoke_completion(operation.completion, std::move(outcome),
                        state->counters, state->mutex);
      return true;
    }
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      const std::uint64_t request_id = ++state->next_request;
      operation.approval_identifier = approval_identifier;
      operation.approval_address = approval_address;
      operation.consent_parked = true;
      state->pending.emplace(request_id, operation);
      state->parked.emplace(approval_identifier, request_id);
      ++state->counters.accepted;
      ++state->counters.consent_required;
    }
    audit_append(state->audit, state->sessions, operation.envelope,
                 "operation.invoke", "pending",
                 redacted_envelope_payload(operation.envelope), {},
                 approval_address);
    invoke_completion(
        operation.completion,
        ConfigReloadOutcome::failure(
            operation.envelope,
            make_error(
                to_string(ControlErrorCode::ConsentRequired), "capability",
                true, "operator consent is required for config.reload",
                nlohmann::json{{"approval", approval_address},
                               {"capability", std::string(kConfigReloadGrant)},
                               {"risk", to_string(ApprovalRisk::High)},
                               {"target", operation.envelope.target}})),
        state->counters, state->mutex);
    return true;
  }

  std::uint64_t request = 0;
  std::int64_t submitted_ms = 0;
  bool closed_during_admission = false;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      closed_during_admission = true;
    } else {
      request = ++state->next_request;
      submitted_ms = state->scheduler->now_ms();
      operation.submitted_ms = submitted_ms;
      state->pending.emplace(request, operation);
    }
  }
  if (closed_during_admission) {
    ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
        operation.envelope,
        make_error(to_string(ControlErrorCode::OperationCancelled), "protocol",
                   false, "control dispatcher closed during admission"));
    invoke_completion(operation.completion, std::move(outcome), state->counters,
                      state->mutex);
    return true;
  }

  const std::weak_ptr<State> owner = state;
  Message message;
  message.lane = Lane::Internal;
  message.fn = [owner, request]() {
    const std::shared_ptr<State> selected = owner.lock();
    if (selected == nullptr) {
      return;
    }
    State::InFlight operation;
    {
      std::lock_guard<std::mutex> lock(selected->mutex);
      const auto found = selected->pending.find(request);
      if (found == selected->pending.end()) {
        return;
      }
      operation = found->second;
      selected->pending.erase(found);
    }
    selected->execute(std::move(operation));
  };
  if (queue_->post(std::move(message)) == PostResult::Rejected) {
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      state->pending.erase(request);
      ++state->counters.rejected;
    }
    ConfigReloadOutcome outcome = ConfigReloadOutcome::failure(
        operation.envelope,
        make_error(to_string(ControlErrorCode::OperationCancelled), "protocol",
                   true, "control queue rejected the admitted request"));
    state->audit_terminal(operation, outcome);
    return false;
  }
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    ++state->counters.accepted;
  }
  audit_append(state->audit, state->sessions, operation.envelope,
               "operation.invoke", "pending",
               redacted_envelope_payload(operation.envelope), {}, {});
  return true;
}

bool ConfigReloadService::cancel(std::string cancellation_token) {
  if (cancellation_token.empty() ||
      cancellation_token.find('\0') != std::string::npos ||
      !text::is_valid_utf8(cancellation_token) ||
      text::decode_to_utf32(cancellation_token).size() > 256) {
    throw std::invalid_argument(
        "control cancellation token must be bounded text");
  }
  const std::shared_ptr<State> state = state_;
  if (state->closed) {
    return false;
  }
  const std::weak_ptr<State> owner = state;
  Message message;
  message.lane = Lane::Internal;
  message.fn = [owner, cancellation_token = std::move(cancellation_token)]() {
    if (const std::shared_ptr<State> selected = owner.lock()) {
      selected->cancel_by_token(cancellation_token);
    }
  };
  return queue_->post(std::move(message)) != PostResult::Rejected;
}

void ConfigReloadService::close() noexcept {
  const std::shared_ptr<State> state = state_;
  if (state == nullptr) {
    return;
  }
  std::vector<State::InFlight> pending;
  std::vector<State::InFlight> active;
  {
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->closed) {
      return;
    }
    state->closed = true;
    pending.reserve(state->pending.size());
    for (auto &[request, entry] : state->pending) {
      (void)request;
      pending.push_back(std::move(entry));
    }
    state->pending.clear();
    active.reserve(state->active.size());
    for (auto &[trace, entry] : state->active) {
      (void)trace;
      active.push_back(std::move(entry));
    }
    state->active.clear();
    state->tokens.clear();
    state->parked.clear();
    state->idempotency.clear();
    state->completed_idempotency.clear();
  }
  for (State::InFlight &operation : active) {
    if (operation.claim_delivery()) {
      continue;
    }
    if (operation.timer_id != 0) {
      state->scheduler->cancel(operation.timer_id);
    }
    invoke_completion(
        operation.completion,
        ConfigReloadOutcome::failure(
            operation.envelope,
            make_error(to_string(ControlErrorCode::OperationCancelled),
                       "protocol", false,
                       "control dispatcher closed during reload")),
        state->counters, state->mutex);
  }
  for (State::InFlight &operation : pending) {
    if (operation.claim_delivery()) {
      continue;
    }
    if (state->approvals != nullptr && !operation.approval_identifier.empty()) {
      try {
        const auto record =
            state->approvals->find(operation.approval_identifier);
        if (record && !record->terminal()) {
          state->approvals->withdraw(operation.approval_identifier);
        }
      } catch (...) {
      }
    }
    invoke_completion(
        operation.completion,
        ConfigReloadOutcome::failure(
            operation.envelope,
            make_error(
                to_string(ControlErrorCode::OperationCancelled), "protocol",
                false, "control dispatcher closed parked consent request",
                nlohmann::json{
                    {"approval",
                     operation.approval_identifier.empty()
                         ? nlohmann::json(nullptr)
                         : nlohmann::json(operation.approval_identifier)},
                    {"target", operation.envelope.target}})),
        state->counters, state->mutex);
  }
}

ConfigReloadServiceCounters ConfigReloadService::counters() const {
  const std::shared_ptr<State> state = state_;
  std::lock_guard<std::mutex> lock(state->mutex);
  return state->counters;
}

bool ConfigReloadService::closed() const noexcept {
  const std::shared_ptr<State> state = state_;
  std::lock_guard<std::mutex> lock(state->mutex);
  return state->closed;
}

bool config_reload_advertisable(const OperationCatalog &catalog) {
  for (const std::string &name : catalog.names()) {
    if (name == kConfigReloadMethod) {
      return true;
    }
  }
  return false;
}

nlohmann::json config_reload_catalog_entry() {
  // Exactly the shared `avui.control.operations/v1` artifact entry (the
  // closed descriptor shape both runtimes validate): the 16 MiB envelope
  // override is enforced by this operation's own decoders, not by the
  // catalog descriptor shape.
  return {{"name", std::string(kConfigReloadMethod)},
          {"targetClasses", nlohmann::json::array({"app"})},
          {"sideEffect", "S3"},
          {"requiredCapabilities",
           nlohmann::json::array({std::string(kConfigReloadGrant)})},
          {"capabilityMode", "single"},
          {"capabilityByTargetClass", nlohmann::json::object()},
          {"idempotent", false},
          {"timeout",
           {{"defaultMs", kConfigReloadDefaultTimeoutMs},
            {"minMs", kConfigReloadMinimumTimeoutMs},
            {"maxMs", kConfigReloadMaximumTimeoutMs}}},
          {"cancellation", "cooperative"},
          {"resultSchema", std::string(kConfigReloadResultSchema)}};
}

} // namespace avui::control

#include <avui/control/envelope.hpp>

#include <cmath>
#include <set>
#include <utility>
#include <vector>

#include <avui/core/address.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaxJsonDepth = 64;
constexpr std::size_t kMaxJsonNodes = 100'000;
constexpr std::size_t kMaxTextCharacters = 256;
constexpr std::size_t kMaxTargetCharacters = 4096;

[[noreturn]] void fail(ControlErrorCode code, const std::string &message) {
  throw ControlEnvelopeError(code, message);
}

std::string require_text(const nlohmann::json &value, std::string_view field,
                         std::size_t maximum = kMaxTextCharacters) {
  if (!value.is_string()) {
    fail(ControlErrorCode::ValidationFailed,
         std::string(field) + " must be text");
  }
  std::string result = value.get<std::string>();
  if (result.empty() || result.find('\0') != std::string::npos ||
      !text::is_valid_utf8(result) ||
      text::decode_to_utf32(result).size() > maximum) {
    fail(ControlErrorCode::ValidationFailed,
         std::string(field) + " must be bounded non-empty text");
  }
  return result;
}

std::optional<std::string> optional_text(const nlohmann::json &document,
                                         std::string_view key) {
  const auto found = document.find(std::string(key));
  if (found == document.end()) {
    return std::nullopt;
  }
  return require_text(*found, key);
}

void validate_json(const nlohmann::json &value, std::size_t depth,
                   std::size_t &nodes) {
  ++nodes;
  if (depth > kMaxJsonDepth || nodes > kMaxJsonNodes) {
    fail(ControlErrorCode::ValidationFailed,
         "envelope JSON exceeds structural bounds");
  }
  if (value.is_discarded() || value.is_binary()) {
    fail(ControlErrorCode::ValidationFailed,
         "value is outside the JSON domain");
  }
  if (value.is_number_float() &&
      !std::isfinite(value.get<nlohmann::json::number_float_t>())) {
    fail(ControlErrorCode::ValidationFailed, "JSON number must be finite");
  }
  if (value.is_string() &&
      !text::is_valid_utf8(value.get_ref<const std::string &>())) {
    fail(ControlErrorCode::ValidationFailed,
         "envelope JSON contains invalid Unicode");
  }
  if (value.is_array()) {
    for (const auto &entry : value) {
      validate_json(entry, depth + 1, nodes);
    }
  } else if (value.is_object()) {
    for (const auto &[key, entry] : value.items()) {
      if (!text::is_valid_utf8(key)) {
        fail(ControlErrorCode::ValidationFailed,
             "envelope JSON contains invalid Unicode");
      }
      validate_json(entry, depth + 1, nodes);
    }
  }
}

nlohmann::json envelope_document(const ControlEnvelope &envelope) {
  nlohmann::json document = {
      {"envelope", std::string(kControlEnvelope)},
      {"id", envelope.id},
      {"method", envelope.method},
      {"target", envelope.target},
      {"arguments", envelope.arguments},
      {"traceId", envelope.trace_id},
  };
  if (envelope.capability_token) {
    document["capabilityToken"] = *envelope.capability_token;
  }
  if (envelope.session_id) {
    document["sessionId"] = *envelope.session_id;
  }
  if (envelope.timeout_ms) {
    document["timeoutMs"] = *envelope.timeout_ms;
  }
  if (envelope.cancellation_token) {
    document["cancellationToken"] = *envelope.cancellation_token;
  }
  if (envelope.idempotency_key) {
    document["idempotencyKey"] = *envelope.idempotency_key;
  }
  return document;
}

class BoundedJsonSax final : public nlohmann::json_sax<nlohmann::json> {
public:
  bool null() override { return node(); }
  bool boolean(bool) override { return node(); }
  bool number_integer(number_integer_t) override { return node(); }
  bool number_unsigned(number_unsigned_t) override { return node(); }
  bool number_float(number_float_t value, const string_t &) override {
    return std::isfinite(value) && node();
  }
  bool string(string_t &) override { return node(); }
  bool binary(binary_t &) override { return false; }
  bool start_object(std::size_t) override {
    if (!node()) {
      return false;
    }
    keys_.emplace_back();
    ++depth_;
    return true;
  }
  bool key(string_t &value) override {
    if (keys_.empty() || !keys_.back().insert(value).second) {
      duplicate_ = true;
      return false;
    }
    return true;
  }
  bool end_object() override {
    if (keys_.empty()) {
      return false;
    }
    --depth_;
    keys_.pop_back();
    return true;
  }
  bool start_array(std::size_t) override {
    if (!node()) {
      return false;
    }
    ++depth_;
    return true;
  }
  bool end_array() override {
    --depth_;
    return true;
  }
  bool parse_error(std::size_t, const std::string &,
                   const nlohmann::detail::exception &) override {
    parse_error_ = true;
    return false;
  }

  bool duplicate() const noexcept { return duplicate_; }
  bool parse_error_seen() const noexcept { return parse_error_; }
  bool bounded() const noexcept { return bounded_; }

private:
  bool node() {
    ++nodes_;
    if (depth_ > kMaxJsonDepth || nodes_ > kMaxJsonNodes) {
      bounded_ = true;
      return false;
    }
    return true;
  }

  std::vector<std::set<std::string>> keys_;
  std::size_t depth_ = 0;
  std::size_t nodes_ = 0;
  bool duplicate_ = false;
  bool parse_error_ = false;
  bool bounded_ = false;
};

nlohmann::json parse_json(std::string_view payload) {
  BoundedJsonSax checker;
  const bool checked = nlohmann::json::sax_parse(
      payload.begin(), payload.end(), &checker,
      nlohmann::json::input_format_t::json, true, false);
  if (checker.bounded()) {
    fail(ControlErrorCode::ValidationFailed,
         "envelope JSON exceeds structural bounds");
  }
  if (!checked || checker.duplicate() || checker.parse_error_seen()) {
    fail(ControlErrorCode::ValidationFailed,
         checker.duplicate() ? "envelope JSON contains a duplicate object key"
                             : "envelope is not valid UTF-8 JSON");
  }
  try {
    return nlohmann::json::parse(payload.begin(), payload.end(), nullptr, true,
                                 true);
  } catch (const std::exception &) {
    fail(ControlErrorCode::ValidationFailed,
         "envelope is not valid UTF-8 JSON");
  }
}

std::uint32_t require_timeout(const nlohmann::json &value) {
  if (!value.is_number_unsigned() && !value.is_number_integer()) {
    fail(ControlErrorCode::ValidationFailed, "timeoutMs must be an integer");
  }
  const bool in_range =
      value.is_number_unsigned()
          ? value.get<std::uint64_t>() >= kDefaultMinimumTimeoutMs &&
                value.get<std::uint64_t>() <= kDefaultMaximumTimeoutMs
          : value.get<std::int64_t>() >= kDefaultMinimumTimeoutMs &&
                value.get<std::int64_t>() <= kDefaultMaximumTimeoutMs;
  if (!in_range) {
    fail(ControlErrorCode::ValidationFailed,
         "timeoutMs must be an integer in [500, 300000]");
  }
  return value.get<std::uint32_t>();
}

} // namespace

const char *to_string(ControlErrorCode value) noexcept {
  switch (value) {
  case ControlErrorCode::AddressUnresolvable:
    return "address.unresolvable";
  case ControlErrorCode::CapabilityDenied:
    return "capability.denied";
  case ControlErrorCode::ConsentRequired:
    return "consent.required";
  case ControlErrorCode::ConsentDenied:
    return "consent.denied";
  case ControlErrorCode::SessionNotActive:
    return "session.not-active";
  case ControlErrorCode::OperationTimeout:
    return "operation.timeout";
  case ControlErrorCode::OperationCancelled:
    return "operation.cancelled";
  case ControlErrorCode::ValidationFailed:
    return "validation.failed";
  case ControlErrorCode::UnsupportedVersion:
    return "envelope.unsupported-version";
  case ControlErrorCode::ActionStale:
    return "action.stale";
  case ControlErrorCode::ConfigReloadFailed:
    return "config.reload.failed";
  }
  return "validation.failed";
}

ControlEnvelopeError::ControlEnvelopeError(ControlErrorCode code,
                                           std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "protocol.error";
        options.category = ErrorCategory::Protocol;
        options.remediation = "Correct the protocol value or state before retrying.";
        return options;
    }()), code_(code) {}

const OperationDescriptor &ControlEnvelope::descriptor() const {
  try {
    return operation_catalog().descriptor(method);
  } catch (const OperationCatalogError &error) {
    fail(ControlErrorCode::ValidationFailed, error.what());
  }
}

std::uint32_t ControlEnvelope::effective_timeout_ms() const {
  return timeout_ms.value_or(descriptor().timeout.default_ms);
}

nlohmann::json ControlEnvelope::to_json() const {
  // Revalidation also canonicalizes target and clamps timeout if a consumer
  // built this public value type directly.
  return envelope_document(from_json(envelope_document(*this)));
}

ControlEnvelope ControlEnvelope::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    fail(ControlErrorCode::ValidationFailed, "envelope must be an object");
  }
  std::size_t nodes = 0;
  validate_json(document, 0, nodes);
  const auto envelope = document.find("envelope");
  if (envelope == document.end() || !envelope->is_string() ||
      envelope->get<std::string>() != kControlEnvelope) {
    fail(ControlErrorCode::UnsupportedVersion,
         "unsupported envelope; supported versions: avui.control/v1");
  }
  for (std::string_view field :
       {"id", "method", "target", "arguments", "traceId"}) {
    if (document.find(std::string(field)) == document.end()) {
      fail(ControlErrorCode::ValidationFailed,
           "envelope is missing required field '" + std::string(field) + "'");
    }
  }

  ControlEnvelope result;
  result.id = require_text(document.at("id"), "id");
  result.method = require_text(document.at("method"), "method");
  const OperationDescriptor *operation = nullptr;
  try {
    operation = &operation_catalog().descriptor(result.method);
  } catch (const OperationCatalogError &error) {
    fail(ControlErrorCode::ValidationFailed, error.what());
  }
  result.target =
      require_text(document.at("target"), "target", kMaxTargetCharacters);
  Address address;
  try {
    address = parse(result.target);
    result.target = canonicalize(result.target);
  } catch (const AddressError &) {
    fail(ControlErrorCode::AddressUnresolvable,
         "control target is not a valid avui address: " + result.target);
  }
  if (!operation->admits_target(address.object_class())) {
    fail(ControlErrorCode::ValidationFailed,
         "operation '" + result.method + "' does not admit target class '" +
             address.object_class() + "'");
  }
  if (!document.at("arguments").is_object()) {
    fail(ControlErrorCode::ValidationFailed, "arguments must be an object");
  }
  result.arguments = document.at("arguments");
  result.trace_id = require_text(document.at("traceId"), "traceId");
  result.capability_token = optional_text(document, "capabilityToken");
  if (result.method != "inspect" && result.method != "list" &&
      !result.capability_token) {
    fail(ControlErrorCode::CapabilityDenied,
         "operation '" + result.method + "' requires a capability token");
  }
  result.session_id = optional_text(document, "sessionId");
  const auto timeout = document.find("timeoutMs");
  if (timeout != document.end()) {
    result.timeout_ms = operation->timeout.clamp(require_timeout(*timeout));
  }
  result.cancellation_token = optional_text(document, "cancellationToken");
  result.idempotency_key = optional_text(document, "idempotencyKey");
  return result;
}

ControlEnvelope decode_control_envelope(std::string_view payload,
                                        std::size_t max_bytes) {
  if (max_bytes < 1024) {
    throw std::invalid_argument("max_bytes must be at least 1024");
  }
  if (payload.size() > max_bytes) {
    fail(ControlErrorCode::ValidationFailed,
         "envelope exceeds configured byte ceiling");
  }
  return ControlEnvelope::from_json(parse_json(payload));
}

std::string encode_control_envelope(const ControlEnvelope &envelope,
                                    std::size_t max_bytes) {
  if (max_bytes < 1024) {
    throw std::invalid_argument("max_bytes must be at least 1024");
  }
  std::string payload = envelope.to_json().dump();
  if (payload.size() > max_bytes) {
    fail(ControlErrorCode::ValidationFailed,
         "envelope exceeds configured byte ceiling");
  }
  return payload;
}

} // namespace avui::control

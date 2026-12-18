// Strict, bounded `avui.control/v1` operation-envelope codec (Schema 11.1).
#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

#include <avui/control/capability_profile.hpp>
#include <avui/control/operation_catalog.hpp>
#include <avui/core/error.hpp>

namespace avui::control {

enum class ControlErrorCode : std::uint8_t {
  AddressUnresolvable,
  CapabilityDenied,
  ConsentRequired,
  ConsentDenied,
  SessionNotActive,
  OperationTimeout,
  OperationCancelled,
  ValidationFailed,
  UnsupportedVersion,
  ActionStale,
  ConfigReloadFailed,
};

const char *to_string(ControlErrorCode value) noexcept;

class ControlEnvelopeError : public Error {
public:
  ControlEnvelopeError(ControlErrorCode code, std::string message);

  ControlErrorCode code() const noexcept { return code_; }

private:
  ControlErrorCode code_;
};

struct ControlEnvelope {
  std::string id;
  std::string method;
  std::string target;
  nlohmann::json arguments = nlohmann::json::object();
  std::string trace_id;
  std::optional<std::string> capability_token;
  std::optional<std::string> session_id;
  std::optional<std::uint32_t> timeout_ms;
  std::optional<std::string> cancellation_token;
  std::optional<std::string> idempotency_key;

  const OperationDescriptor &descriptor() const;
  std::uint32_t effective_timeout_ms() const;
  nlohmann::json to_json() const;

  // Unknown top-level fields are deliberately ignored: additions within v1
  // are compatible. Known fields remain strict and bounded.
  static ControlEnvelope from_json(const nlohmann::json &document);
};

// The byte ceiling is checked before JSON parsing. Duplicate object keys,
// excessive nesting/node counts, invalid UTF-8 and non-finite numbers fail.
ControlEnvelope
decode_control_envelope(std::string_view payload,
                        std::size_t max_bytes = kDefaultMaxEnvelopeBytes);

std::string
encode_control_envelope(const ControlEnvelope &envelope,
                        std::size_t max_bytes = kDefaultMaxEnvelopeBytes);

} // namespace avui::control

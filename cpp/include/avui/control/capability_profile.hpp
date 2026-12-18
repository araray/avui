// Strict Schema 11.3 `avui.capability/v1` implementation profile.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::control {

inline constexpr std::string_view kCapabilityProfile = "avui.capability/v1";
inline constexpr std::string_view kControlEnvelope = "avui.control/v1";
inline constexpr std::size_t kDefaultMaxEnvelopeBytes = 256u * 1024u;
inline constexpr std::uint32_t kDefaultMinimumTimeoutMs = 500;
inline constexpr std::uint32_t kDefaultMaximumTimeoutMs = 300'000;

const std::vector<std::string> &control_operations();
const std::vector<std::string> &control_grants();

// Capability-truth seam for the `config.reload` advertisement: a host binds
// a live reload executor (a `ReloadTarget` implementation behind the L1
// engine) once it is wired. The advertisement stays off until then, while
// the operation still resolves in the shared catalog.
void bind_config_reload_executor();
bool config_reload_executor_bound();

class CapabilityProfileError : public Error {
public:
  explicit CapabilityProfileError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "capability.unavailable";
            options.category = ErrorCategory::Capability;
            options.scope = ErrorScope::Application;
            options.remediation = "Install, declare, and authorize the required capability.";
            return options;
        }()) {}
};

struct ImplementationIdentity {
  std::string name;
  std::string version;
  std::string runtime;
};

struct ControlPlaneCapabilities {
  std::vector<std::string> envelope_versions;
  std::vector<std::string> operations;
  std::size_t max_envelope_bytes = kDefaultMaxEnvelopeBytes;
};

struct McpCapabilities {
  bool present = false;
  std::optional<std::string> baseline;
  std::vector<std::string> compat;
  std::vector<std::string> transports;
  std::vector<std::string> extensions;
};

struct AhpCapabilities {
  bool present = false;
  std::vector<std::string> versions;
  std::vector<std::string> transports;
};

struct CapabilityLimits {
  std::uint32_t max_sessions = 0;
  std::uint32_t max_subscriptions_per_session = 0;
  std::uint32_t minimum_timeout_ms = kDefaultMinimumTimeoutMs;
  std::uint32_t maximum_timeout_ms = kDefaultMaximumTimeoutMs;
};

struct CapabilityDeviation {
  std::string id;
  std::string statement;
  std::string reason;
};

struct ImplementationCapabilityProfile {
  ImplementationIdentity implementation;
  ControlPlaneCapabilities control_plane;
  McpCapabilities mcp;
  AhpCapabilities ahp;
  std::vector<std::string> grants;
  CapabilityLimits limits;
  std::vector<CapabilityDeviation> deviations;

  nlohmann::json to_json() const;
  std::string serialize() const;

  static ImplementationCapabilityProfile from_json(const nlohmann::json &value);
  static ImplementationCapabilityProfile deserialize(std::string_view payload);
};

// Describes only facilities compiled into the current C++ realization.
ImplementationCapabilityProfile current_implementation_capability_profile();

// The v2 adapter-truth document for this C++ realization. v1 cannot express
// adapter enablement or carry conformance evidence, so the v1 producer keeps
// both protocols absent and liftable; this v2 document is where the B04
// MCP/AHP adapters are advertised (compiled in, disabled by default).
nlohmann::json current_implementation_capability_profile_v2();

} // namespace avui::control

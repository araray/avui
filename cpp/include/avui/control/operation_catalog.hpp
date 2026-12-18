// Closed file-10 control operation metadata registry (AVUI-CTL-017).
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::control {

inline constexpr std::string_view kOperationCatalogSchema =
    "avui.control.operations/v1";

enum class SideEffectLevel : std::uint8_t {
  Read,
  UiLocal,
  Mutating,
  Critical,
};

enum class CancellationMode : std::uint8_t {
  Immediate,
  CancelToken,
  Cooperative,
  PreDispatch,
  None,
};

enum class CapabilityMode : std::uint8_t {
  None,
  Single,
  AnyOf,
  ByTargetClass,
};

const char *to_string(SideEffectLevel value) noexcept;
const char *to_string(CancellationMode value) noexcept;
const char *to_string(CapabilityMode value) noexcept;

class OperationCatalogError : public Error {
public:
  explicit OperationCatalogError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

struct TimeoutPolicy {
  std::uint32_t default_ms = 0;
  std::uint32_t minimum_ms = 0;
  std::uint32_t maximum_ms = 0;

  std::uint32_t clamp(std::uint32_t requested_ms) const noexcept;
};

struct OperationDescriptor {
  std::string name;
  std::vector<std::string> target_classes;
  SideEffectLevel side_effect = SideEffectLevel::Read;
  std::vector<std::string> required_capabilities;
  CapabilityMode capability_mode = CapabilityMode::None;
  std::vector<std::pair<std::string, std::string>> capability_by_target_class;
  bool idempotent = false;
  TimeoutPolicy timeout;
  CancellationMode cancellation = CancellationMode::Immediate;
  std::string result_schema;

  bool admits_target(std::string_view object_class) const noexcept;
  std::vector<std::string>
  capabilities_for_target(std::string_view object_class) const;
  nlohmann::json to_json() const;
};

class OperationCatalog {
public:
  static OperationCatalog from_json(const nlohmann::json &document);

  const std::vector<OperationDescriptor> &descriptors() const noexcept {
    return descriptors_;
  }
  const std::vector<std::string> &names() const noexcept { return names_; }
  const OperationDescriptor &descriptor(std::string_view name) const;
  nlohmann::json to_json() const;

private:
  std::vector<OperationDescriptor> descriptors_;
  std::vector<std::string> names_;
  std::unordered_map<std::string, std::size_t> indexes_;
};

// Parses and validates the embedded shared artifact once.
const OperationCatalog &operation_catalog();

} // namespace avui::control

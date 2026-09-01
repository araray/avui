#include <avui/control/operation_catalog.hpp>

#include <algorithm>
#include <set>
#include <utility>

#include <avui/control/capability_profile.hpp>

#include <avui/control/control_artifacts.generated.hpp>

namespace avui::control {
namespace {

[[noreturn]] void fail(const std::string &message) {
  throw OperationCatalogError("avui::control::OperationCatalog: " + message);
}

void require_shape(const nlohmann::json &value,
                   std::initializer_list<std::string_view> expected,
                   std::string_view field) {
  if (!value.is_object() || value.size() != expected.size()) {
    fail(std::string(field) + " has an invalid object shape");
  }
  for (std::string_view key : expected) {
    if (value.find(std::string(key)) == value.end()) {
      fail(std::string(field) + " has an invalid object shape");
    }
  }
}

std::string require_text(const nlohmann::json &value, std::string_view field) {
  if (!value.is_string()) {
    fail(std::string(field) + " must be text");
  }
  std::string result = value.get<std::string>();
  if (result.empty() || result.find('\0') != std::string::npos ||
      result.size() > 256) {
    fail(std::string(field) + " must be bounded non-empty text");
  }
  return result;
}

std::vector<std::string> require_strings(const nlohmann::json &value,
                                         std::string_view field) {
  if (!value.is_array()) {
    fail(std::string(field) + " must be a string array");
  }
  std::vector<std::string> result;
  std::set<std::string> unique;
  result.reserve(value.size());
  for (const auto &entry : value) {
    std::string selected = require_text(entry, field);
    if (!unique.insert(selected).second) {
      fail(std::string(field) + " entries must be unique");
    }
    result.push_back(std::move(selected));
  }
  return result;
}

std::vector<std::pair<std::string, std::string>>
require_string_map(const nlohmann::json &value, std::string_view field) {
  if (!value.is_object()) {
    fail(std::string(field) + " must be a string-to-string object");
  }
  std::vector<std::pair<std::string, std::string>> result;
  result.reserve(value.size());
  for (const auto &[key, entry] : value.items()) {
    result.emplace_back(key, require_text(entry, field));
  }
  return result;
}

std::uint32_t require_timeout(const nlohmann::json &value,
                              std::string_view field) {
  if (!value.is_number_unsigned() && !value.is_number_integer()) {
    fail(std::string(field) + " must be an integer in [500, 300000]");
  }
  const bool in_range = value.is_number_unsigned()
                            ? value.get<std::uint64_t>() >= 500 &&
                                  value.get<std::uint64_t>() <= 300'000
                            : value.get<std::int64_t>() >= 500 &&
                                  value.get<std::int64_t>() <= 300'000;
  if (!in_range) {
    fail(std::string(field) + " must be an integer in [500, 300000]");
  }
  return value.get<std::uint32_t>();
}

SideEffectLevel parse_side_effect(std::string_view value) {
  if (value == "S0") {
    return SideEffectLevel::Read;
  }
  if (value == "S1") {
    return SideEffectLevel::UiLocal;
  }
  if (value == "S2") {
    return SideEffectLevel::Mutating;
  }
  if (value == "S3") {
    return SideEffectLevel::Critical;
  }
  fail("operation sideEffect contains an unknown value");
}

CancellationMode parse_cancellation(std::string_view value) {
  if (value == "immediate") {
    return CancellationMode::Immediate;
  }
  if (value == "cancel-token") {
    return CancellationMode::CancelToken;
  }
  if (value == "cooperative") {
    return CancellationMode::Cooperative;
  }
  if (value == "pre-dispatch") {
    return CancellationMode::PreDispatch;
  }
  if (value == "none") {
    return CancellationMode::None;
  }
  fail("operation cancellation contains an unknown value");
}

CapabilityMode parse_capability_mode(std::string_view value) {
  if (value == "none") {
    return CapabilityMode::None;
  }
  if (value == "single") {
    return CapabilityMode::Single;
  }
  if (value == "any-of") {
    return CapabilityMode::AnyOf;
  }
  if (value == "by-target-class") {
    return CapabilityMode::ByTargetClass;
  }
  fail("operation capabilityMode contains an unknown value");
}

const std::set<std::string> &target_classes() {
  static const std::set<std::string> values = {
      "app",      "session",  "view",     "overlay",    "widget",
      "provider", "model",    "binding",  "command",    "selection",
      "tag",      "snapshot", "approval", "diagnostic", "semantree"};
  return values;
}

void validate(const OperationDescriptor &descriptor) {
  if (std::find(control_operations().begin(), control_operations().end(),
                descriptor.name) == control_operations().end()) {
    fail("catalog contains an unknown operation");
  }
  if (descriptor.target_classes.empty()) {
    fail("operation targetClasses must not be empty");
  }
  for (const std::string &target : descriptor.target_classes) {
    if (target_classes().count(target) == 0) {
      fail("operation contains an unknown target class");
    }
  }
  for (const std::string &capability : descriptor.required_capabilities) {
    if (std::find(control_grants().begin(), control_grants().end(),
                  capability) == control_grants().end()) {
      fail("operation contains an unknown required capability");
    }
  }
  std::set<std::string> mapped_targets;
  std::set<std::string> mapped_capabilities;
  for (const auto &[target, capability] :
       descriptor.capability_by_target_class) {
    if (!mapped_targets.insert(target).second ||
        (target != "*" && !descriptor.admits_target(target))) {
      fail("operation capability map contains an invalid target");
    }
    if (std::find(descriptor.required_capabilities.begin(),
                  descriptor.required_capabilities.end(),
                  capability) == descriptor.required_capabilities.end()) {
      fail("operation capability map contains an invalid grant");
    }
    mapped_capabilities.insert(capability);
  }
  bool valid_capability_shape = false;
  switch (descriptor.capability_mode) {
  case CapabilityMode::None:
    valid_capability_shape =
        descriptor.required_capabilities.empty() && mapped_targets.empty();
    break;
  case CapabilityMode::Single:
    valid_capability_shape =
        descriptor.required_capabilities.size() == 1 && mapped_targets.empty();
    break;
  case CapabilityMode::AnyOf:
    valid_capability_shape =
        descriptor.required_capabilities.size() >= 2 && mapped_targets.empty();
    break;
  case CapabilityMode::ByTargetClass:
    valid_capability_shape =
        !descriptor.required_capabilities.empty() &&
        mapped_targets.count("*") == 1 &&
        mapped_capabilities.size() == descriptor.required_capabilities.size();
    break;
  }
  if (!valid_capability_shape) {
    fail("operation capability selection is inconsistent");
  }
  if (descriptor.timeout.minimum_ms > descriptor.timeout.default_ms ||
      descriptor.timeout.default_ms > descriptor.timeout.maximum_ms) {
    fail("operation timeout default is outside its bounds");
  }
  if (descriptor.result_schema.empty()) {
    fail("operation resultSchema must not be empty");
  }
}

OperationDescriptor parse_descriptor(const nlohmann::json &value) {
  require_shape(value,
                {"name", "targetClasses", "sideEffect", "requiredCapabilities",
                 "capabilityMode", "capabilityByTargetClass", "idempotent",
                 "timeout", "cancellation", "resultSchema"},
                "operation");
  const auto &timeout = value.at("timeout");
  require_shape(timeout, {"defaultMs", "minMs", "maxMs"}, "operation.timeout");
  if (!value.at("idempotent").is_boolean()) {
    fail("operation idempotent must be a boolean");
  }
  OperationDescriptor descriptor;
  descriptor.name = require_text(value.at("name"), "operation.name");
  descriptor.target_classes =
      require_strings(value.at("targetClasses"), "operation.targetClasses");
  descriptor.side_effect = parse_side_effect(
      require_text(value.at("sideEffect"), "operation.sideEffect"));
  descriptor.required_capabilities = require_strings(
      value.at("requiredCapabilities"), "operation.requiredCapabilities");
  descriptor.capability_mode = parse_capability_mode(
      require_text(value.at("capabilityMode"), "operation.capabilityMode"));
  descriptor.capability_by_target_class = require_string_map(
      value.at("capabilityByTargetClass"), "operation.capabilityByTargetClass");
  descriptor.idempotent = value.at("idempotent").get<bool>();
  descriptor.timeout = {
      require_timeout(timeout.at("defaultMs"), "timeout.defaultMs"),
      require_timeout(timeout.at("minMs"), "timeout.minMs"),
      require_timeout(timeout.at("maxMs"), "timeout.maxMs")};
  descriptor.cancellation = parse_cancellation(
      require_text(value.at("cancellation"), "operation.cancellation"));
  descriptor.result_schema =
      require_text(value.at("resultSchema"), "operation.resultSchema");
  validate(descriptor);
  return descriptor;
}

} // namespace

const char *to_string(SideEffectLevel value) noexcept {
  switch (value) {
  case SideEffectLevel::Read:
    return "S0";
  case SideEffectLevel::UiLocal:
    return "S1";
  case SideEffectLevel::Mutating:
    return "S2";
  case SideEffectLevel::Critical:
    return "S3";
  }
  return "S0";
}

const char *to_string(CancellationMode value) noexcept {
  switch (value) {
  case CancellationMode::Immediate:
    return "immediate";
  case CancellationMode::CancelToken:
    return "cancel-token";
  case CancellationMode::Cooperative:
    return "cooperative";
  case CancellationMode::PreDispatch:
    return "pre-dispatch";
  case CancellationMode::None:
    return "none";
  }
  return "none";
}

const char *to_string(CapabilityMode value) noexcept {
  switch (value) {
  case CapabilityMode::None:
    return "none";
  case CapabilityMode::Single:
    return "single";
  case CapabilityMode::AnyOf:
    return "any-of";
  case CapabilityMode::ByTargetClass:
    return "by-target-class";
  }
  return "none";
}

std::uint32_t TimeoutPolicy::clamp(std::uint32_t requested_ms) const noexcept {
  return std::min(std::max(requested_ms, minimum_ms), maximum_ms);
}

bool OperationDescriptor::admits_target(
    std::string_view object_class) const noexcept {
  return std::find(target_classes.begin(), target_classes.end(),
                   object_class) != target_classes.end();
}

std::vector<std::string> OperationDescriptor::capabilities_for_target(
    std::string_view object_class) const {
  if (!admits_target(object_class)) {
    fail("operation '" + name + "' does not admit target '" +
         std::string(object_class) + "'");
  }
  if (capability_mode == CapabilityMode::None) {
    return {};
  }
  if (capability_mode == CapabilityMode::Single ||
      capability_mode == CapabilityMode::AnyOf) {
    return required_capabilities;
  }
  std::string fallback;
  for (const auto &[target, capability] : capability_by_target_class) {
    if (target == object_class) {
      return {capability};
    }
    if (target == "*") {
      fallback = capability;
    }
  }
  return {fallback};
}

nlohmann::json OperationDescriptor::to_json() const {
  validate(*this);
  nlohmann::json capability_map = nlohmann::json::object();
  for (const auto &[target, capability] : capability_by_target_class) {
    capability_map[target] = capability;
  }
  return {{"name", name},
          {"targetClasses", target_classes},
          {"sideEffect", to_string(side_effect)},
          {"requiredCapabilities", required_capabilities},
          {"capabilityMode", to_string(capability_mode)},
          {"capabilityByTargetClass", std::move(capability_map)},
          {"idempotent", idempotent},
          {"timeout",
           {{"defaultMs", timeout.default_ms},
            {"minMs", timeout.minimum_ms},
            {"maxMs", timeout.maximum_ms}}},
          {"cancellation", to_string(cancellation)},
          {"resultSchema", result_schema}};
}

OperationCatalog OperationCatalog::from_json(const nlohmann::json &document) {
  require_shape(document, {"schema", "operations"}, "catalog");
  if (require_text(document.at("schema"), "catalog.schema") !=
      kOperationCatalogSchema) {
    fail("catalog has an unsupported schema");
  }
  if (!document.at("operations").is_array()) {
    fail("catalog operations must be an array");
  }
  OperationCatalog catalog;
  for (const auto &value : document.at("operations")) {
    OperationDescriptor descriptor = parse_descriptor(value);
    if (catalog.indexes_.count(descriptor.name) != 0) {
      fail("catalog operation names must be unique");
    }
    catalog.indexes_[descriptor.name] = catalog.descriptors_.size();
    catalog.names_.push_back(descriptor.name);
    catalog.descriptors_.push_back(std::move(descriptor));
  }
  if (catalog.names_ != control_operations()) {
    fail("catalog must contain the complete closed vocabulary in order");
  }
  if (catalog.to_json() != document) {
    fail("catalog is not canonical");
  }
  return catalog;
}

const OperationDescriptor &
OperationCatalog::descriptor(std::string_view name) const {
  const auto found = indexes_.find(std::string(name));
  if (found == indexes_.end()) {
    fail("unknown control operation '" + std::string(name) + "'");
  }
  return descriptors_.at(found->second);
}

nlohmann::json OperationCatalog::to_json() const {
  nlohmann::json operations = nlohmann::json::array();
  for (const OperationDescriptor &descriptor : descriptors_) {
    operations.push_back(descriptor.to_json());
  }
  return {{"schema", std::string(kOperationCatalogSchema)},
          {"operations", std::move(operations)}};
}

const OperationCatalog &operation_catalog() {
  static const OperationCatalog value = [] {
    try {
      return OperationCatalog::from_json(nlohmann::json::parse(
          generated::kOperationCatalogJson.begin(),
          generated::kOperationCatalogJson.end(), nullptr, true, true));
    } catch (const OperationCatalogError &) {
      throw;
    } catch (const std::exception &error) {
      fail(std::string("cannot load embedded catalog: ") + error.what());
    }
  }();
  return value;
}

} // namespace avui::control

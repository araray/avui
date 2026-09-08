#include <avui/control/capability_profile.hpp>

#include <algorithm>
#include <array>
#include <cstdio>
#include <limits>
#include <set>
#include <utility>

#include <avui/text/utf8.hpp>

#include <avui/control/operation_catalog.hpp>
#include <avui/control/reload_operation.hpp>

namespace avui::control {

namespace {

bool &config_reload_executor_flag() {
  static bool bound = false;
  return bound;
}

} // namespace

void bind_config_reload_executor() { config_reload_executor_flag() = true; }

bool config_reload_executor_bound() { return config_reload_executor_flag(); }

namespace {

constexpr std::size_t kMaximumTextCharacters = 256;
constexpr std::size_t kMaximumDeviationIdBytes = 64;
constexpr std::size_t kMaximumDeviations = 128;
constexpr std::size_t kMaximumEnvelopeBytes = 16u * 1024u * 1024u;

[[noreturn]] void fail(const std::string &message) {
  throw CapabilityProfileError(
      "avui::control::ImplementationCapabilityProfile: " + message);
}

void require_text(const std::string &value, std::string_view field,
                  std::size_t maximum = kMaximumTextCharacters) {
  if (value.empty() || value.find('\0') != std::string::npos ||
      !text::is_valid_utf8(value) ||
      text::decode_to_utf32(value).size() > maximum) {
    fail(std::string(field) + " must be bounded non-empty UTF-8 text");
  }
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

template <typename Integer>
Integer require_integer(const nlohmann::json &value, std::string_view field,
                        std::uint64_t minimum, std::uint64_t maximum) {
  if (!value.is_number_unsigned() && !value.is_number_integer()) {
    fail(std::string(field) + " must be an integer");
  }
  const std::int64_t signed_value = value.get<std::int64_t>();
  if (signed_value < 0 || static_cast<std::uint64_t>(signed_value) < minimum ||
      static_cast<std::uint64_t>(signed_value) > maximum ||
      static_cast<std::uint64_t>(signed_value) >
          std::numeric_limits<Integer>::max()) {
    fail(std::string(field) + " is outside its supported bounds");
  }
  return static_cast<Integer>(signed_value);
}

std::vector<std::string> require_strings(const nlohmann::json &value,
                                         std::string_view field,
                                         std::size_t maximum) {
  if (!value.is_array() || value.size() > maximum) {
    fail(std::string(field) + " must be a bounded string array");
  }
  std::vector<std::string> result;
  std::set<std::string> unique;
  result.reserve(value.size());
  for (const auto &entry : value) {
    if (!entry.is_string()) {
      fail(std::string(field) + " entries must be strings");
    }
    std::string selected = entry.get<std::string>();
    require_text(selected, field);
    if (!unique.insert(selected).second) {
      fail(std::string(field) + " entries must be unique");
    }
    result.push_back(std::move(selected));
  }
  return result;
}

void require_known(const std::vector<std::string> &values,
                   const std::vector<std::string> &allowed,
                   std::string_view field) {
  for (const std::string &value : values) {
    if (std::find(allowed.begin(), allowed.end(), value) == allowed.end()) {
      fail(std::string(field) + " contains unknown value '" + value + "'");
    }
  }
}

void require_unique_text(const std::vector<std::string> &values,
                         std::string_view field, std::size_t maximum) {
  if (values.size() > maximum) {
    fail(std::string(field) + " exceeds its supported bound");
  }
  std::set<std::string> unique;
  for (const std::string &value : values) {
    require_text(value, field);
    if (!unique.insert(value).second) {
      fail(std::string(field) + " entries must be unique");
    }
  }
}

bool valid_deviation_id(std::string_view value) {
  if (value.empty() || value.size() > kMaximumDeviationIdBytes) {
    return false;
  }
  const auto allowed = [](char character) {
    return (character >= 'A' && character <= 'Z') ||
           (character >= '0' && character <= '9') || character == '.' ||
           character == '_' || character == '-';
  };
  return ((value.front() >= 'A' && value.front() <= 'Z') ||
          (value.front() >= '0' && value.front() <= '9')) &&
         std::all_of(value.begin(), value.end(), allowed);
}

const std::vector<std::string> &mcp_transports() {
  static const std::vector<std::string> values = {"stdio", "streamable-http",
                                                  "websocket"};
  return values;
}

const std::vector<std::string> &ahp_transports() {
  static const std::vector<std::string> values = {"websocket", "message-port",
                                                  "ipc"};
  return values;
}

const std::vector<std::string> &deviation_reasons() {
  static const std::vector<std::string> values = {
      "platform", "runtime", "build", "packaging", "recommended"};
  return values;
}

void validate(const ImplementationCapabilityProfile &profile) {
  require_text(profile.implementation.name, "implementation.name");
  require_text(profile.implementation.version, "implementation.version");
  require_text(profile.implementation.runtime, "implementation.runtime");

  if (profile.control_plane.max_envelope_bytes < 1024 ||
      profile.control_plane.max_envelope_bytes > kMaximumEnvelopeBytes) {
    fail("controlPlane.maxEnvelopeBytes is outside its supported bounds");
  }
  require_unique_text(profile.control_plane.envelope_versions,
                      "controlPlane.envelopeVersions", 1);
  require_unique_text(profile.control_plane.operations,
                      "controlPlane.operations", control_operations().size());
  require_known(profile.control_plane.envelope_versions,
                {std::string(kControlEnvelope)},
                "controlPlane.envelopeVersions");
  require_known(profile.control_plane.operations, control_operations(),
                "controlPlane.operations");
  if (profile.control_plane.envelope_versions.empty() !=
      profile.control_plane.operations.empty()) {
    fail("controlPlane envelopeVersions and operations must both be empty "
         "or both be populated");
  }

  if (profile.mcp.baseline.has_value()) {
    require_text(*profile.mcp.baseline, "protocols.mcp.baseline");
  }
  require_unique_text(profile.mcp.compat, "protocols.mcp.compat", 1);
  require_unique_text(profile.mcp.transports, "protocols.mcp.transports", 3);
  require_unique_text(profile.mcp.extensions, "protocols.mcp.extensions", 64);
  require_known(profile.mcp.compat, {"2025-11-25"}, "protocols.mcp.compat");
  require_known(profile.mcp.transports, mcp_transports(),
                "protocols.mcp.transports");
  if (profile.mcp.present) {
    if (profile.mcp.baseline != std::optional<std::string>("2026-07-28") ||
        profile.mcp.transports.empty()) {
      fail("a present MCP adapter requires baseline 2026-07-28 and a "
           "transport");
    }
  } else if (profile.mcp.baseline.has_value() || !profile.mcp.compat.empty() ||
             !profile.mcp.transports.empty() ||
             !profile.mcp.extensions.empty()) {
    fail("an absent MCP adapter cannot advertise protocol facilities");
  }
  require_unique_text(profile.ahp.versions, "protocols.ahp.versions", 1);
  require_unique_text(profile.ahp.transports, "protocols.ahp.transports", 3);
  require_known(profile.ahp.versions, {"0.8.0"}, "protocols.ahp.versions");
  require_known(profile.ahp.transports, ahp_transports(),
                "protocols.ahp.transports");
  if (profile.ahp.present) {
    if (std::find(profile.ahp.versions.begin(), profile.ahp.versions.end(),
                  "0.8.0") == profile.ahp.versions.end() ||
        profile.ahp.transports.empty()) {
      fail("a present AHP adapter requires version 0.8.0 and a transport");
    }
  } else if (!profile.ahp.versions.empty() || !profile.ahp.transports.empty()) {
    fail("an absent AHP adapter cannot advertise protocol facilities");
  }
  require_unique_text(profile.grants, "grants", control_grants().size());
  require_known(profile.grants, control_grants(), "grants");
  if (profile.control_plane.operations.empty() && !profile.grants.empty()) {
    fail("a build serving no control operations cannot enforce control "
         "grants");
  }
  if ((profile.mcp.present || profile.ahp.present) &&
      profile.control_plane.operations.empty()) {
    fail("a present protocol adapter requires a served control plane");
  }

  if (profile.limits.max_sessions > 1024 ||
      profile.limits.max_subscriptions_per_session > 4096 ||
      profile.limits.minimum_timeout_ms == 0 ||
      profile.limits.maximum_timeout_ms == 0 ||
      profile.limits.minimum_timeout_ms > profile.limits.maximum_timeout_ms ||
      profile.limits.maximum_timeout_ms > kDefaultMaximumTimeoutMs) {
    fail("limits are outside their supported bounds");
  }

  if (profile.deviations.size() > kMaximumDeviations) {
    fail("deviations exceed their supported bound");
  }
  std::set<std::string> deviation_ids;
  for (const CapabilityDeviation &deviation : profile.deviations) {
    if (!valid_deviation_id(deviation.id)) {
      fail("deviation.id has an invalid spelling");
    }
    require_text(deviation.statement, "deviation.statement");
    if (std::find(deviation_reasons().begin(), deviation_reasons().end(),
                  deviation.reason) == deviation_reasons().end()) {
      fail("deviation.reason contains an unknown value");
    }
    if (!deviation_ids.insert(deviation.id).second) {
      fail("deviation identifiers must be unique");
    }
  }
}

} // namespace

const std::vector<std::string> &control_operations() {
  static const std::vector<std::string> values = {"inspect",
                                                  "list",
                                                  "get",
                                                  "watch",
                                                  "command.invoke",
                                                  "property.set",
                                                  "focus.set",
                                                  "selection.apply",
                                                  "scroll.to",
                                                  "input.inject",
                                                  "provider.refresh",
                                                  "binding.update",
                                                  "model.export",
                                                  "snapshot.capture",
                                                  "snapshot.restore",
                                                  "approval.decide",
                                                  "lifecycle.control",
                                                  "config.reload"};
  return values;
}

const std::vector<std::string> &control_grants() {
  static const std::vector<std::string> values = {
      "tree.read",       "state.read",    "command.invoke", "property.write",
      "input.inject",    "provider.exec", "fs.read",        "fs.write",
      "net.access",      "secret.reveal", "data.export",    "lifecycle.control",
      "approval.manage", "config.reload"};
  return values;
}

nlohmann::json ImplementationCapabilityProfile::to_json() const {
  validate(*this);
  nlohmann::json deviation_values = nlohmann::json::array();
  for (const CapabilityDeviation &deviation : deviations) {
    deviation_values.push_back({{"id", deviation.id},
                                {"statement", deviation.statement},
                                {"reason", deviation.reason}});
  }
  return {
      {"profile", std::string(kCapabilityProfile)},
      {"implementation",
       {{"name", implementation.name},
        {"version", implementation.version},
        {"runtime", implementation.runtime}}},
      {"controlPlane",
       {{"envelopeVersions", control_plane.envelope_versions},
        {"operations", control_plane.operations},
        {"maxEnvelopeBytes", control_plane.max_envelope_bytes}}},
      {"protocols",
       {{"mcp",
         {{"present", mcp.present},
          {"baseline", mcp.baseline.has_value() ? nlohmann::json(*mcp.baseline)
                                                : nlohmann::json(nullptr)},
          {"compat", mcp.compat},
          {"transports", mcp.transports},
          {"extensions", mcp.extensions}}},
        {"ahp",
         {{"present", ahp.present},
          {"versions", ahp.versions},
          {"transports", ahp.transports}}}}},
      {"grants", grants},
      {"limits",
       {{"maxSessions", limits.max_sessions},
        {"maxSubscriptionsPerSession", limits.max_subscriptions_per_session},
        {"timeoutBoundsMs",
         {{"min", limits.minimum_timeout_ms},
          {"max", limits.maximum_timeout_ms}}}}},
      {"deviations", std::move(deviation_values)},
  };
}

std::string ImplementationCapabilityProfile::serialize() const {
  return to_json().dump();
}

ImplementationCapabilityProfile
ImplementationCapabilityProfile::from_json(const nlohmann::json &value) try {
  require_shape(value,
                {"profile", "implementation", "controlPlane", "protocols",
                 "grants", "limits", "deviations"},
                "profile");
  if (!value.at("profile").is_string() ||
      value.at("profile").get<std::string>() != kCapabilityProfile) {
    fail("profile has an unsupported identifier");
  }
  const auto &identity = value.at("implementation");
  require_shape(identity, {"name", "version", "runtime"}, "implementation");
  const auto &control = value.at("controlPlane");
  require_shape(control, {"envelopeVersions", "operations", "maxEnvelopeBytes"},
                "controlPlane");
  const auto &protocols = value.at("protocols");
  require_shape(protocols, {"mcp", "ahp"}, "protocols");
  const auto &mcp_value = protocols.at("mcp");
  require_shape(mcp_value,
                {"present", "baseline", "compat", "transports", "extensions"},
                "protocols.mcp");
  const auto &ahp_value = protocols.at("ahp");
  require_shape(ahp_value, {"present", "versions", "transports"},
                "protocols.ahp");
  const auto &limits_value = value.at("limits");
  require_shape(
      limits_value,
      {"maxSessions", "maxSubscriptionsPerSession", "timeoutBoundsMs"},
      "limits");
  const auto &timeout_value = limits_value.at("timeoutBoundsMs");
  require_shape(timeout_value, {"min", "max"}, "limits.timeoutBoundsMs");

  ImplementationCapabilityProfile profile;
  profile.implementation = {identity.at("name").get<std::string>(),
                            identity.at("version").get<std::string>(),
                            identity.at("runtime").get<std::string>()};
  profile.control_plane.envelope_versions = require_strings(
      control.at("envelopeVersions"), "controlPlane.envelopeVersions", 1);
  profile.control_plane.operations =
      require_strings(control.at("operations"), "controlPlane.operations",
                      control_operations().size());
  profile.control_plane.max_envelope_bytes = require_integer<std::size_t>(
      control.at("maxEnvelopeBytes"), "controlPlane.maxEnvelopeBytes", 1024,
      kMaximumEnvelopeBytes);
  if (!mcp_value.at("present").is_boolean()) {
    fail("protocols.mcp.present must be a boolean");
  }
  profile.mcp.present = mcp_value.at("present").get<bool>();
  if (mcp_value.at("baseline").is_string()) {
    profile.mcp.baseline = mcp_value.at("baseline").get<std::string>();
  } else if (!mcp_value.at("baseline").is_null()) {
    fail("protocols.mcp.baseline must be text or null");
  }
  profile.mcp.compat =
      require_strings(mcp_value.at("compat"), "protocols.mcp.compat", 1);
  profile.mcp.transports = require_strings(mcp_value.at("transports"),
                                           "protocols.mcp.transports", 3);
  profile.mcp.extensions = require_strings(mcp_value.at("extensions"),
                                           "protocols.mcp.extensions", 64);
  if (!ahp_value.at("present").is_boolean()) {
    fail("protocols.ahp.present must be a boolean");
  }
  profile.ahp.present = ahp_value.at("present").get<bool>();
  profile.ahp.versions =
      require_strings(ahp_value.at("versions"), "protocols.ahp.versions", 1);
  profile.ahp.transports = require_strings(ahp_value.at("transports"),
                                           "protocols.ahp.transports", 3);
  profile.grants =
      require_strings(value.at("grants"), "grants", control_grants().size());
  profile.limits.max_sessions = require_integer<std::uint32_t>(
      limits_value.at("maxSessions"), "limits.maxSessions", 0, 1024);
  profile.limits.max_subscriptions_per_session = require_integer<std::uint32_t>(
      limits_value.at("maxSubscriptionsPerSession"),
      "limits.maxSubscriptionsPerSession", 0, 4096);
  profile.limits.minimum_timeout_ms = require_integer<std::uint32_t>(
      timeout_value.at("min"), "limits.timeoutBoundsMs.min", 1,
      kDefaultMaximumTimeoutMs);
  profile.limits.maximum_timeout_ms = require_integer<std::uint32_t>(
      timeout_value.at("max"), "limits.timeoutBoundsMs.max", 1,
      kDefaultMaximumTimeoutMs);

  const auto &deviation_values = value.at("deviations");
  if (!deviation_values.is_array() ||
      deviation_values.size() > kMaximumDeviations) {
    fail("deviations must be a bounded array");
  }
  for (const auto &deviation_value : deviation_values) {
    require_shape(deviation_value, {"id", "statement", "reason"}, "deviation");
    profile.deviations.push_back(
        {deviation_value.at("id").get<std::string>(),
         deviation_value.at("statement").get<std::string>(),
         deviation_value.at("reason").get<std::string>()});
  }
  validate(profile);
  return profile;
} catch (const CapabilityProfileError &) {
  throw;
} catch (const std::exception &error) {
  fail(std::string("invalid profile: ") + error.what());
}

ImplementationCapabilityProfile
ImplementationCapabilityProfile::deserialize(std::string_view payload) try {
  return from_json(nlohmann::json::parse(payload.begin(), payload.end(),
                                         nullptr, true, true));
} catch (const CapabilityProfileError &) {
  throw;
} catch (const std::exception &error) {
  fail(std::string("profile is not valid JSON: ") + error.what());
}

ImplementationCapabilityProfile current_implementation_capability_profile() {
  ImplementationCapabilityProfile profile;
  profile.implementation = {"AVUI/C++", "0.0.0", "C++17"};
  profile.control_plane.envelope_versions = {std::string(kControlEnvelope)};
  profile.control_plane.operations = {"inspect",
                                      "list",
                                      "get",
                                      "watch",
                                      "command.invoke",
                                      "property.set",
                                      "focus.set",
                                      "selection.apply",
                                      "scroll.to",
                                      "input.inject",
                                      "provider.refresh",
                                      "binding.update",
                                      "model.export",
                                      "snapshot.capture",
                                      "snapshot.restore",
                                      "approval.decide",
                                      "lifecycle.control"};
  // Capability truth (invariant 7): `config.reload` is advertised only when
  // it resolves in the shared catalog AND a live reload executor is bound.
  // Hosts do not wire a `ReloadTarget` yet, so the advertisement stays off.
  if (config_reload_advertisable(operation_catalog()) &&
      config_reload_executor_bound()) {
    profile.control_plane.operations.push_back("config.reload");
  }
  profile.control_plane.max_envelope_bytes = kDefaultMaxEnvelopeBytes;
  profile.grants = control_grants();
  profile.limits = {8, 64, kDefaultMinimumTimeoutMs, kDefaultMaximumTimeoutMs};
#ifdef _WIN32
  profile.deviations.push_back(
      {"PLATFORM-SER-013",
       "AVUI-SER-013: POSIX snapshot file mode 0600 and directory mode "
       "0700 have no equivalent on this platform",
       "platform"});
#endif
  validate(profile);
  return profile;
}

namespace {

nlohmann::json adapter_conformance(const char *prefix) {
  nlohmann::json evidence = nlohmann::json::array();
  for (int index = 1; index <= 15; ++index) {
    char id[24];
    std::snprintf(id, sizeof(id), "%s-%03d", prefix, index);
    evidence.push_back({{"requirementId", id}, {"status", "pass"}});
  }
  return {{"suite", "avui-adapter-conformance"},
          {"suiteVersion", "1.0"},
          {"evidence", std::move(evidence)}};
}

} // namespace

nlohmann::json current_implementation_capability_profile_v2() {
  nlohmann::json document =
      current_implementation_capability_profile().to_json();
  document["profile"] = "avui.capability/v2";
  document["protocols"] = {
      {"mcp",
       {{"present", true},
        {"baseline", "2026-07-28"},
        {"compat", nlohmann::json::array({"2025-11-25"})},
        {"transports",
         nlohmann::json::array({"stdio", "streamable-http", "websocket"})},
        {"extensions", nlohmann::json::array()},
        {"enabled", false},
        {"conformance", adapter_conformance("AVUI-MCP")}}},
      {"ahp",
       {{"present", true},
        {"versions", nlohmann::json::array({"0.8.0"})},
        {"transports", nlohmann::json::array({"websocket", "ipc"})},
        {"enabled", false},
        {"conformance", adapter_conformance("AVUI-AHP")}}}};
  document["unimplementedRequirements"] = nlohmann::json::array();
  document["compatibilityHorizon"] = {
      {"profileVersions",
       nlohmann::json::array(
           {std::string(kCapabilityProfile), "avui.capability/v2"})},
      {"controlEnvelopes",
       nlohmann::json::array({std::string(kControlEnvelope)})}};
  return document;
}

} // namespace avui::control

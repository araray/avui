#include <avui/ahp/reducer.hpp>

namespace avui::ahp {
namespace {

std::string bounded_string(const nlohmann::json &document, const char *field,
                           std::size_t maximum) {
  const auto it = document.find(field);
  if (it == document.end() || !it->is_string()) {
    throw AhpError(std::string("missing or invalid field: ") + field);
  }
  std::string value = it->get<std::string>();
  if (value.empty() || value.size() > maximum ||
      value.find('\0') != std::string::npos) {
    throw AhpError(std::string("field out of bounds: ") + field);
  }
  return value;
}

std::uint64_t bounded_u64(const nlohmann::json &document, const char *field) {
  const auto it = document.find(field);
  if (it == document.end() || !it->is_number_unsigned()) {
    throw AhpError(std::string("missing or invalid field: ") + field);
  }
  return it->get<std::uint64_t>();
}

} // namespace

void ActionOrigin::validate() const {
  if (client_id.empty() || client_id.size() > kMaxClientIdChars ||
      client_id.find('\0') != std::string::npos) {
    throw AhpError("action origin client id must be bounded valid text");
  }
}

nlohmann::json ActionOrigin::to_json() const {
  return {{"clientId", client_id}, {"ordinal", ordinal}};
}

ActionOrigin ActionOrigin::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    throw AhpError("action origin must be an object");
  }
  ActionOrigin origin{bounded_string(document, "clientId", kMaxClientIdChars),
                      bounded_u64(document, "ordinal")};
  origin.validate();
  return origin;
}

void ChannelAction::validate() const {
  origin.validate();
  if (kind.empty() || kind.size() > kMaxActionKindChars ||
      kind.find('\0') != std::string::npos) {
    throw AhpError("action kind must be bounded valid text");
  }
  if (!payload.is_object() && !payload.is_array()) {
    throw AhpError("action payload must be an object or array");
  }
  if (json_bytes(payload) > kMaxActionPayloadBytes) {
    throw AhpError("action payload exceeds the byte bound");
  }
}

nlohmann::json ChannelAction::to_json() const {
  return {{"origin", origin.to_json()},
          {"baseSequence", base_sequence},
          {"kind", kind},
          {"payload", payload}};
}

ChannelAction ChannelAction::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    throw AhpError("channel action must be an object");
  }
  ChannelAction action;
  const auto origin = document.find("origin");
  if (origin == document.end()) {
    throw AhpError("channel action is missing its origin");
  }
  action.origin = ActionOrigin::from_json(*origin);
  action.base_sequence = bounded_u64(document, "baseSequence");
  action.kind = bounded_string(document, "kind", kMaxActionKindChars);
  const auto payload = document.find("payload");
  action.payload =
      payload == document.end() ? nlohmann::json::object() : *payload;
  action.validate();
  return action;
}

void ReducerBounds::validate() const {
  if (max_state_bytes < 128 || max_state_bytes > 16 * 1024 * 1024) {
    throw AhpError("reducer state byte bound must stay within 128..16MiB");
  }
  if (max_log_actions == 0 || max_log_actions > 1'000'000) {
    throw AhpError("reducer log bound must be within 1..1e6");
  }
  if (max_compacted_origins == 0 || max_compacted_origins > 1'000'000) {
    throw AhpError("compacted origin bound must be within 1..1e6");
  }
  if (max_pending_actions == 0 || max_pending_actions > 100'000) {
    throw AhpError("pending action bound must be within 1..1e5");
  }
}

std::size_t json_bytes(const nlohmann::json &value) {
  return value.dump().size();
}

void validate_channel_uri(std::string_view uri) {
  constexpr std::string_view scheme = "ahp://";
  if (uri.size() <= scheme.size() || uri.size() > kMaxChannelUriChars ||
      uri.substr(0, scheme.size()) != scheme ||
      uri.find('\0') != std::string_view::npos) {
    throw AhpError("channel uri must be a bounded ahp:// URI");
  }
}

std::string sanitize_identifier_component(std::string_view label) {
  constexpr std::size_t kMaxComponentChars = 48;
  std::string out;
  out.reserve(label.size());
  for (const char c : label) {
    const bool safe = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                      (c >= '0' && c <= '9') || c == '.' || c == '_' ||
                      c == '-';
    out.push_back(safe ? c : '-');
    if (out.size() >= kMaxComponentChars) {
      break;
    }
  }
  if (out.empty()) {
    throw AhpError("identifier component must not be empty");
  }
  return out;
}

} // namespace avui::ahp

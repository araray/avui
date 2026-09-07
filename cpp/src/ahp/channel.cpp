#include <avui/ahp/channel.hpp>

#include <algorithm>

#include <avui/control/envelope.hpp>

namespace avui::ahp {
namespace {

std::string bounded_string(const nlohmann::json &document, const char *field,
                           std::size_t maximum, bool allow_empty = false) {
  const auto it = document.find(field);
  if (it == document.end() || !it->is_string()) {
    throw AhpError(std::string("missing or invalid field: ") + field);
  }
  std::string value = it->get<std::string>();
  if ((!allow_empty && value.empty()) || value.size() > maximum ||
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

bool bounded_bool(const nlohmann::json &document, const char *field,
                  bool fallback = false) {
  const auto it = document.find(field);
  if (it == document.end()) {
    return fallback;
  }
  if (!it->is_boolean()) {
    throw AhpError(std::string("missing or invalid field: ") + field);
  }
  return it->get<bool>();
}

control::StructuredControlError
error_from_json(const nlohmann::json &document) {
  using control::ControlErrorCode;
  static constexpr std::pair<std::string_view, ControlErrorCode> kCodes[] = {
      {"address.unresolvable", ControlErrorCode::AddressUnresolvable},
      {"capability.denied", ControlErrorCode::CapabilityDenied},
      {"consent.required", ControlErrorCode::ConsentRequired},
      {"consent.denied", ControlErrorCode::ConsentDenied},
      {"session.not-active", ControlErrorCode::SessionNotActive},
      {"operation.timeout", ControlErrorCode::OperationTimeout},
      {"operation.cancelled", ControlErrorCode::OperationCancelled},
      {"validation.failed", ControlErrorCode::ValidationFailed},
      {"envelope.unsupported-version", ControlErrorCode::UnsupportedVersion},
      {"action.stale", ControlErrorCode::ActionStale},
      {"config.reload.failed", ControlErrorCode::ConfigReloadFailed},
  };
  control::StructuredControlError error;
  const std::string code = bounded_string(document, "code", 64);
  bool known = false;
  for (const auto &[name, value] : kCodes) {
    if (name == code) {
      error.code = value;
      known = true;
      break;
    }
  }
  if (!known) {
    throw AhpError("unknown control error code in peer message");
  }
  error.category = bounded_string(document, "category", 64);
  error.retryable = bounded_bool(document, "retryable");
  error.message = bounded_string(document, "message", 1024);
  const auto context = document.find("context");
  if (context != document.end()) {
    if (!context->is_object() || json_bytes(*context) > 4096) {
      throw AhpError("control error context must be a bounded object");
    }
    error.context = *context;
  }
  error.validate();
  return error;
}

control::StructuredControlError rejected_error(std::string message) {
  control::StructuredControlError error;
  error.code = control::ControlErrorCode::ValidationFailed;
  error.category = "protocol";
  error.retryable = false;
  error.message = std::move(message);
  return error;
}

} // namespace

void ChannelSnapshot::validate() const { validate_channel_uri(uri); }

nlohmann::json ChannelSnapshot::to_json() const {
  return {{"channel", uri}, {"sequence", sequence}, {"state", state}};
}

ChannelSnapshot ChannelSnapshot::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    throw AhpError("channel snapshot must be an object");
  }
  ChannelSnapshot snapshot{
      bounded_string(document, "channel", kMaxChannelUriChars),
      bounded_u64(document, "sequence"),
  };
  const auto state = document.find("state");
  if (state == document.end() || !state->is_object()) {
    throw AhpError("channel snapshot state must be an object");
  }
  snapshot.state = *state;
  snapshot.validate();
  return snapshot;
}

void AcceptedAction::validate() const { action.validate(); }

nlohmann::json AcceptedAction::to_json() const {
  return {{"sequence", sequence}, {"action", action.to_json()}};
}

AcceptedAction AcceptedAction::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    throw AhpError("accepted action must be an object");
  }
  const auto action = document.find("action");
  if (action == document.end()) {
    throw AhpError("accepted action is missing its action");
  }
  return AcceptedAction{bounded_u64(document, "sequence"),
                        ChannelAction::from_json(*action)};
}

nlohmann::json ChannelCatchUp::to_json() const {
  nlohmann::json stream = nlohmann::json::array();
  for (const AcceptedAction &accepted : actions) {
    stream.push_back(accepted.to_json());
  }
  return {{"snapshot", snapshot.to_json()}, {"actions", std::move(stream)}};
}

ChannelCatchUp ChannelCatchUp::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    throw AhpError("channel catch-up must be an object");
  }
  const auto snapshot = document.find("snapshot");
  const auto actions = document.find("actions");
  if (snapshot == document.end() || actions == document.end() ||
      !actions->is_array() || actions->size() > 100'000) {
    throw AhpError("channel catch-up must carry a snapshot and a bounded "
                   "action stream");
  }
  ChannelCatchUp catch_up{ChannelSnapshot::from_json(*snapshot), {}};
  for (const nlohmann::json &entry : *actions) {
    catch_up.actions.push_back(AcceptedAction::from_json(entry));
  }
  return catch_up;
}

control::StructuredControlError stale_action_error(std::uint64_t current_head) {
  control::StructuredControlError error;
  error.code = control::ControlErrorCode::ActionStale;
  error.category = "protocol";
  error.retryable = true;
  error.message =
      "action base sequence or preconditions were invalidated by accepted "
      "actions; rebase onto the current head and resubmit";
  error.context = nlohmann::json{{"currentHead", current_head}};
  return error;
}

ChannelLog::ChannelLog(std::string uri, std::uint32_t stability_index,
                       ChannelReducer reducer, ChannelPrecondition precondition,
                       nlohmann::json initial_state, ReducerBounds bounds,
                       std::uint64_t initial_sequence)
    : uri_(std::move(uri)), stability_index_(stability_index),
      reducer_(std::move(reducer)), precondition_(std::move(precondition)),
      state_(std::move(initial_state)), head_(initial_sequence) {
  bounds.validate();
  bounds_ = bounds;
  validate_channel_uri(uri_);
  if (!reducer_) {
    throw AhpError("channel log requires a reducer");
  }
  if (!state_.is_object()) {
    throw AhpError("channel initial state must be an object");
  }
  if (json_bytes(state_) > bounds_.max_state_bytes) {
    throw AhpError("channel initial state exceeds the state byte bound");
  }
}

void ChannelLog::set_degraded(bool degraded, std::string diagnostic) {
  if (diagnostic.size() > kMaxDiagnosticChars) {
    throw AhpError("degradation diagnostic must be bounded");
  }
  degraded_ = degraded;
  degradation_diagnostic_ = degraded ? std::move(diagnostic) : std::string{};
}

ChannelLog::ApplyOutcome ChannelLog::apply(ChannelAction action) {
  action.validate();
  ApplyOutcome outcome;
  outcome.action.action.origin = action.origin;
  // Idempotent resubmission: the origin is already authoritative.
  if (contains_origin(action.origin)) {
    outcome.accepted = true;
    outcome.duplicate = true;
    const auto found =
        std::find_if(log_.begin(), log_.end(), [&](const AcceptedAction &a) {
          return a.action.origin == action.origin;
        });
    if (found != log_.end()) {
      outcome.action = *found;
    } else {
      // Compacted: the exact sequence is no longer retained; report the
      // current head so the client can confirm it is at or past it.
      outcome.action = AcceptedAction{head_, std::move(action)};
    }
    return outcome;
  }
  if (degraded_) {
    outcome.error = rejected_error("channel is degraded read-only: " +
                                   degradation_diagnostic_);
    return outcome;
  }
  if (action.base_sequence != head_) {
    outcome.error = stale_action_error(head_);
    return outcome;
  }
  if (precondition_ && !precondition_(state_, action)) {
    outcome.error = stale_action_error(head_);
    return outcome;
  }
  nlohmann::json next = reducer_(state_, action);
  if (!next.is_object()) {
    outcome.error = rejected_error("channel reducer must produce an object");
    return outcome;
  }
  if (json_bytes(next) > bounds_.max_state_bytes) {
    outcome.error = rejected_error("channel state byte bound exceeded");
    return outcome;
  }
  state_ = std::move(next);
  ++head_;
  outcome.accepted = true;
  outcome.action = AcceptedAction{head_, std::move(action)};
  if (log_.size() >= bounds_.max_log_actions) {
    compact();
  }
  log_.push_back(outcome.action);
  return outcome;
}

ChannelCatchUp ChannelLog::catch_up(std::uint64_t last_accepted) const {
  ChannelCatchUp result;
  result.snapshot = snapshot();
  for (const AcceptedAction &accepted : log_) {
    if (accepted.sequence > last_accepted) {
      result.actions.push_back(accepted);
    }
  }
  return result;
}

void ChannelLog::compact() {
  for (const AcceptedAction &accepted : log_) {
    compacted_origins_.push_back(accepted.action.origin);
  }
  log_.clear();
  while (compacted_origins_.size() > bounds_.max_compacted_origins) {
    compacted_origins_.pop_front();
  }
}

bool ChannelLog::contains_origin(const ActionOrigin &origin) const {
  const auto in_log =
      std::find_if(log_.begin(), log_.end(), [&](const AcceptedAction &a) {
        return a.action.origin == origin;
      });
  if (in_log != log_.end()) {
    return true;
  }
  return std::find(compacted_origins_.begin(), compacted_origins_.end(),
                   origin) != compacted_origins_.end();
}

nlohmann::json PeerMessage::to_json() const {
  nlohmann::json document{{"type", type}, {"channel", channel}};
  if (!trace_id.empty()) {
    document["traceId"] = trace_id;
  }
  if (snapshot) {
    document["snapshot"] = snapshot->to_json();
  }
  if (action) {
    document["sequence"] = action->sequence;
    document["action"] = action->action.to_json();
  }
  if (origin) {
    document["origin"] = origin->to_json();
  }
  if (error) {
    document["error"] = error->to_json();
  }
  if (catch_up) {
    document["catchUp"] = catch_up->to_json();
  }
  if (type == kChannelDegraded) {
    document["degraded"] = degraded;
    document["diagnostic"] = diagnostic;
  }
  return document;
}

PeerMessage PeerMessage::from_json(const nlohmann::json &document) {
  if (!document.is_object()) {
    throw AhpError("peer message must be an object");
  }
  PeerMessage message;
  message.type = bounded_string(document, "type", 64);
  message.channel = bounded_string(document, "channel", kMaxChannelUriChars);
  const auto trace = document.find("traceId");
  if (trace != document.end()) {
    if (!trace->is_string() || trace->get<std::string>().size() > 128) {
      throw AhpError("peer message trace id must be bounded text");
    }
    message.trace_id = trace->get<std::string>();
  }
  if (message.type == kSnapshot) {
    const auto snapshot = document.find("snapshot");
    if (snapshot == document.end()) {
      throw AhpError("snapshot message is missing its snapshot");
    }
    message.snapshot = ChannelSnapshot::from_json(*snapshot);
  } else if (message.type == kAction) {
    const auto action = document.find("action");
    if (action == document.end()) {
      throw AhpError("action message is missing its action");
    }
    message.action = AcceptedAction{bounded_u64(document, "sequence"),
                                    ChannelAction::from_json(*action)};
    message.action->validate();
  } else if (message.type == kRejected) {
    const auto origin = document.find("origin");
    const auto error = document.find("error");
    if (origin == document.end() || error == document.end()) {
      throw AhpError("rejected message must carry origin and error");
    }
    message.origin = ActionOrigin::from_json(*origin);
    message.error = error_from_json(*error);
  } else if (message.type == kCatchUp) {
    const auto catch_up = document.find("catchUp");
    if (catch_up == document.end()) {
      throw AhpError("catch-up message is missing its catch-up");
    }
    message.catch_up = ChannelCatchUp::from_json(*catch_up);
  } else if (message.type == kChannelDegraded) {
    message.degraded = bounded_bool(document, "degraded");
    message.diagnostic =
        bounded_string(document, "diagnostic", kMaxDiagnosticChars, true);
  } else {
    throw AhpError("unknown AHP peer message type");
  }
  return message;
}

} // namespace avui::ahp

#include <avui/ahp/host.hpp>

#include <algorithm>
#include <utility>

#include <avui/control/envelope.hpp>

namespace avui::ahp {
namespace {

control::StructuredControlError negotiation_error(std::string message) {
  control::StructuredControlError error;
  error.code = control::ControlErrorCode::UnsupportedVersion;
  error.category = "protocol";
  error.retryable = false;
  error.message = std::move(message);
  return error;
}

control::StructuredControlError protocol_error(std::string message) {
  control::StructuredControlError error;
  error.code = control::ControlErrorCode::ValidationFailed;
  error.category = "protocol";
  error.retryable = false;
  error.message = std::move(message);
  return error;
}

control::StructuredControlError session_error(std::string message) {
  control::StructuredControlError error;
  error.code = control::ControlErrorCode::SessionNotActive;
  error.category = "capability";
  error.retryable = true;
  error.message = std::move(message);
  return error;
}

} // namespace

void AhpHostOptions::validate() const {
  supported.validate();
  reducer_bounds.validate();
  if (max_channels == 0 || max_channels > 256) {
    throw AhpError("host channel bound must be within 1..256");
  }
  if (max_subscriptions_per_peer == 0 || max_subscriptions_per_peer > 64) {
    throw AhpError("host per-peer subscription bound must be within 1..64");
  }
  if (reconnect_grace_ms < 0 || reconnect_grace_ms > 600'000) {
    throw AhpError("reconnect grace must be within 0..600000 ms");
  }
}

nlohmann::json AhpChannelDeclaration::to_json() const {
  return {{"uri", uri},
          {"stabilityIndex", stability_index},
          {"degraded", degraded}};
}

nlohmann::json AhpActionAuditRecord::to_json() const {
  return {{"channel", channel},
          {"origin", origin.to_json()},
          {"outcome", outcome},
          {"sequence", sequence},
          {"traceId", trace_id}};
}

nlohmann::json AhpPeerView::to_json() const {
  return {{"clientId", client_id},
          {"sessionId", session_id},
          {"state", control::to_string(state)},
          {"negotiatedVersion",
           negotiated_version ? negotiated_version->to_string() : ""},
          {"inGrace", in_grace},
          {"graceDeadlineMs", grace_deadline_ms},
          {"subscriptions", subscriptions}};
}

AhpHostCore::AhpHostCore(AhpHostOptions options, std::string origin,
                         std::string name) {
  options.validate();
  options_ = std::move(options);
  descriptor_ = control::AdapterDescriptor{
      std::move(name), std::string(kAhpProtocolVersion),
      control::SessionAdapter::Ahp, std::move(origin)};
  descriptor_.validate();
}

void AhpHostCore::start(control::AdapterSessionApi &api) { api_ = api; }

void AhpHostCore::stop() {
  // Idempotent. The C1 host has already torn the peer sessions down through
  // the ordinary session cleanup path before invoking stop().
  api_.reset();
  peers_.clear();
  peer_order_.clear();
}

ChannelLog &AhpHostCore::add_channel(std::string uri,
                                     std::uint32_t stability_index,
                                     ChannelReducer reducer,
                                     ChannelPrecondition precondition,
                                     nlohmann::json initial_state,
                                     std::uint64_t initial_sequence) {
  if (channels_.find(uri) != channels_.end()) {
    throw AhpError("channel is already registered");
  }
  if (channels_.size() >= options_.max_channels) {
    throw AhpError("host channel bound is full");
  }
  const std::string key = uri;
  auto [it, inserted] = channels_.emplace(
      key, ChannelLog(std::move(uri), stability_index, std::move(reducer),
                      std::move(precondition), std::move(initial_state),
                      options_.reducer_bounds, initial_sequence));
  channel_order_.push_back(it->first);
  return it->second;
}

ChannelLog *AhpHostCore::find_channel(std::string_view uri) {
  const auto it = channels_.find(std::string(uri));
  return it == channels_.end() ? nullptr : &it->second;
}

ChannelLog &AhpHostCore::require_channel(std::string_view uri) {
  ChannelLog *channel = find_channel(uri);
  if (channel == nullptr) {
    throw AhpError("unknown AHP channel");
  }
  return *channel;
}

void AhpHostCore::set_channel_degraded(std::string_view uri, bool degraded,
                                       std::string diagnostic) {
  ChannelLog &channel = require_channel(uri);
  channel.set_degraded(degraded, std::string(diagnostic));
  PeerMessage message;
  message.type = std::string(PeerMessage::kChannelDegraded);
  message.channel = channel.uri();
  message.degraded = degraded;
  message.diagnostic = channel.degradation_diagnostic();
  broadcast(channel.uri(), message.to_json());
}

AhpHostCore::Peer *AhpHostCore::find_peer(std::string_view client_id) {
  const auto it = peers_.find(std::string(client_id));
  return it == peers_.end() ? nullptr : &it->second;
}

const AhpHostCore::Peer *
AhpHostCore::find_peer(std::string_view client_id) const {
  const auto it = peers_.find(std::string(client_id));
  return it == peers_.end() ? nullptr : &it->second;
}

AhpHostCore::Peer &
AhpHostCore::require_active_peer(std::string_view client_id) {
  if (!api_ || !api_->running()) {
    throw AhpError("AHP host adapter is not running");
  }
  Peer *peer = find_peer(client_id);
  if (peer == nullptr || peer->in_grace) {
    throw AhpError("AHP peer is not connected");
  }
  const std::optional<control::SessionRecord> session =
      api_->find_session(peer->session_id);
  if (!session || session->state != control::SessionState::Active) {
    throw AhpError("AHP peer session is not active");
  }
  return *peer;
}

void AhpHostCore::record_action_audit(std::string_view channel,
                                      const ActionOrigin &origin,
                                      std::string outcome,
                                      std::uint64_t sequence,
                                      std::string_view trace_id) {
  if (action_audit_.size() >= kMaxAhpActionAuditRecords) {
    action_audit_.erase(action_audit_.begin());
  }
  action_audit_.push_back(AhpActionAuditRecord{std::string(channel), origin,
                                               std::move(outcome), sequence,
                                               std::string(trace_id)});
}

void AhpHostCore::deliver(std::string_view client_id, nlohmann::json message) {
  if (sink_) {
    sink_(std::string(client_id), std::move(message));
  }
}

void AhpHostCore::broadcast(std::string_view channel_uri,
                            const nlohmann::json &message) {
  if (!sink_) {
    return;
  }
  for (const std::string &client_id : peer_order_) {
    const Peer &peer = peers_.at(client_id);
    if (peer.in_grace) {
      continue;
    }
    if (std::find(peer.subscriptions.begin(), peer.subscriptions.end(),
                  channel_uri) != peer.subscriptions.end()) {
      sink_(client_id, message);
    }
  }
}

// Negotiation precedes session admission: the supported-range intersection
// is computed from the initialize hello, so an empty intersection establishes
// no session at all (authentication precedes negotiation on the wire, and no
// client relationship exists before a mutually supported version exists).
AhpNegotiationResult AhpHostCore::negotiate(Peer &peer,
                                            const VersionRange &supported,
                                            std::string_view trace_id) {
  (void)trace_id;
  AhpNegotiationResult result;
  result.session_id = peer.session_id;
  const std::optional<SemanticVersion> version =
      negotiate_version(supported, options_.supported);
  if (!version) {
    result.error =
        negotiation_error("no mutually supported AHP protocol version");
    return result;
  }
  result.accepted = true;
  result.negotiated_version = version;
  peer.negotiated = version;
  for (const std::string &uri : channel_order_) {
    const ChannelLog &channel = channels_.at(uri);
    result.channels.push_back(AhpChannelDeclaration{
        channel.uri(), channel.stability_index(), channel.degraded()});
  }
  return result;
}

AhpNegotiationResult AhpHostCore::connect_peer(AhpPeerHello hello,
                                               std::string trace_id) {
  if (!api_ || !api_->running()) {
    throw AhpError("AHP host adapter is not running");
  }
  hello.identity.validate();
  if (hello.client_id.empty() || hello.client_id.size() > kMaxClientIdChars ||
      hello.client_id == kHostClientId) {
    throw AhpError("peer client id must be bounded valid text");
  }
  // One C1 session per peer: a fresh connection supersedes any live one.
  if (find_peer(hello.client_id) != nullptr) {
    disconnect_peer(hello.client_id, trace_id, "peer superseded");
  }
  Peer peer;
  peer.client_id = hello.client_id;
  peer.identity = hello.identity;
  AhpNegotiationResult result = negotiate(peer, hello.supported, trace_id);
  if (!result.accepted) {
    return result;
  }
  peer.session_id = "ahp-peer-" +
                    sanitize_identifier_component(hello.client_id) + "-" +
                    std::to_string(++next_session_epoch_);
  result.session_id = peer.session_id;
  api_->connect(peer.session_id, hello.identity, trace_id);
  api_->authenticate(peer.session_id, trace_id);
  peers_.emplace(peer.client_id, std::move(peer));
  peer_order_.push_back(hello.client_id);
  return result;
}

control::SessionActivation
AhpHostCore::activate_peer(std::string_view client_id,
                           std::vector<control::CapabilityGrant> grants,
                           std::string trace_id) {
  Peer *peer = find_peer(client_id);
  if (peer == nullptr || !api_) {
    throw AhpError("AHP peer is not connected");
  }
  if (!peer->negotiated) {
    throw AhpError("AHP peer has not negotiated a protocol version");
  }
  control::SessionActivation activation =
      api_->activate(peer->session_id, {peer->negotiated->to_string()},
                     std::move(grants), std::move(trace_id));
  peer->token = activation.token.value;
  return activation;
}

void AhpHostCore::peer_transport_lost(std::string_view client_id,
                                      std::int64_t now_ms, std::string trace_id,
                                      std::string reason) {
  Peer *peer = find_peer(client_id);
  if (peer == nullptr) {
    return;
  }
  if (options_.reconnect_grace_ms == 0) {
    disconnect_peer(client_id, std::move(trace_id), std::move(reason));
    return;
  }
  // Reconnect grace: the session FSM stays ACTIVE (§11.5.3 step 1).
  peer->in_grace = true;
  peer->grace_deadline_ms = now_ms + options_.reconnect_grace_ms;
}

AhpNegotiationResult AhpHostCore::reconnect_peer(std::string_view client_id,
                                                 VersionRange supported,
                                                 std::int64_t now_ms,
                                                 std::string trace_id) {
  if (!api_ || !api_->running()) {
    throw AhpError("AHP host adapter is not running");
  }
  Peer *peer = find_peer(client_id);
  if (peer == nullptr || !peer->in_grace) {
    throw AhpError("AHP peer has no interrupted session to resume");
  }
  if (now_ms > peer->grace_deadline_ms) {
    disconnect_peer(client_id, trace_id, "reconnect grace exhausted");
    AhpNegotiationResult failed;
    failed.error = session_error("reconnect grace exhausted");
    return failed;
  }
  peer->in_grace = false;
  peer->grace_deadline_ms = 0;
  AhpNegotiationResult result = negotiate(*peer, supported, trace_id);
  if (!result.accepted) {
    // The resumed session is ACTIVE, so the ordinary teardown path applies.
    disconnect_peer(client_id, trace_id, "AHP version renegotiation failed");
    return result;
  }
  result.session_id = peer->session_id;
  return result;
}

void AhpHostCore::disconnect_peer(std::string_view client_id,
                                  std::string trace_id, std::string reason) {
  Peer *peer = find_peer(client_id);
  if (peer == nullptr || !api_) {
    return;
  }
  const std::string session_id = peer->session_id;
  const std::string owned_key = peer->client_id;
  if (api_->find_session(session_id).has_value()) {
    api_->disconnect(session_id, std::move(trace_id), std::move(reason));
  }
  peers_.erase(owned_key);
  peer_order_.erase(
      std::remove(peer_order_.begin(), peer_order_.end(), owned_key),
      peer_order_.end());
}

std::size_t AhpHostCore::sweep_grace(std::int64_t now_ms) {
  std::vector<std::string> exhausted;
  for (const auto &[client_id, peer] : peers_) {
    if (peer.in_grace && now_ms > peer.grace_deadline_ms) {
      exhausted.push_back(client_id);
    }
  }
  for (const std::string &client_id : exhausted) {
    disconnect_peer(client_id, "trace-grace-sweep-" + client_id,
                    "reconnect grace exhausted");
  }
  return exhausted.size();
}

ChannelCatchUp AhpHostCore::subscribe_peer(std::string_view client_id,
                                           std::string_view channel_uri,
                                           std::uint64_t last_accepted) {
  Peer &peer = require_active_peer(client_id);
  ChannelLog &channel = require_channel(channel_uri);
  if (std::find(peer.subscriptions.begin(), peer.subscriptions.end(),
                channel.uri()) == peer.subscriptions.end()) {
    if (peer.subscriptions.size() >= options_.max_subscriptions_per_peer) {
      throw AhpError("peer subscription bound is full");
    }
    peer.subscriptions.push_back(channel.uri());
  }
  return channel.catch_up(last_accepted);
}

void AhpHostCore::unsubscribe_peer(std::string_view client_id,
                                   std::string_view channel_uri) {
  Peer *peer = find_peer(client_id);
  if (peer == nullptr) {
    return;
  }
  peer->subscriptions.erase(std::remove(peer->subscriptions.begin(),
                                        peer->subscriptions.end(), channel_uri),
                            peer->subscriptions.end());
}

AhpHostCore::SubmitOutcome AhpHostCore::submit_peer_action(
    std::string_view client_id, std::string_view channel_uri, std::string kind,
    nlohmann::json payload, std::uint64_t ordinal, std::uint64_t base_sequence,
    std::string trace_id) {
  SubmitOutcome outcome;
  Peer *peer = nullptr;
  ChannelLog *channel = nullptr;
  try {
    peer = &require_active_peer(client_id);
    channel = &require_channel(channel_uri);
  } catch (const AhpError &error) {
    outcome.error = session_error(error.what());
    return outcome;
  }
  ChannelAction action{{std::string(client_id), ordinal},
                       base_sequence,
                       std::move(kind),
                       std::move(payload)};
  try {
    action.validate();
  } catch (const AhpError &error) {
    outcome.error = protocol_error(error.what());
    record_action_audit(channel->uri(), action.origin, "rejected", 0, trace_id);
    return outcome;
  }
  std::uint64_t &last_ordinal = peer->last_ordinal[channel->uri()];
  const bool known_origin = channel->contains_origin(action.origin);
  if (!known_origin && ordinal <= last_ordinal) {
    outcome.error = protocol_error("action ordinal must advance per peer");
    record_action_audit(channel->uri(), action.origin, "rejected", 0, trace_id);
    return outcome;
  }
  ChannelLog::ApplyOutcome applied = channel->apply(std::move(action));
  if (!applied.accepted) {
    outcome.error = applied.error;
    record_action_audit(channel->uri(), applied.action.action.origin,
                        applied.error.code ==
                                control::ControlErrorCode::ActionStale
                            ? "stale"
                            : "rejected",
                        channel->head(), trace_id);
    PeerMessage message;
    message.type = std::string(PeerMessage::kRejected);
    message.channel = channel->uri();
    message.trace_id = trace_id;
    message.origin = applied.action.action.origin;
    message.error = applied.error;
    deliver(peer->client_id, message.to_json());
    return outcome;
  }
  if (!applied.duplicate) {
    last_ordinal = ordinal;
  }
  outcome.accepted = true;
  outcome.duplicate = applied.duplicate;
  outcome.sequence = applied.action.sequence;
  record_action_audit(channel->uri(), applied.action.action.origin,
                      applied.duplicate ? "duplicate" : "accepted",
                      applied.action.sequence, trace_id);
  PeerMessage message;
  message.type = std::string(PeerMessage::kAction);
  message.channel = channel->uri();
  message.trace_id = trace_id;
  message.action = applied.action;
  const nlohmann::json document = message.to_json();
  if (applied.duplicate) {
    deliver(peer->client_id, document);
  } else {
    broadcast(channel->uri(), document);
  }
  return outcome;
}

AhpHostCore::SubmitOutcome
AhpHostCore::apply_host_action(std::string_view channel_uri, std::string kind,
                               nlohmann::json payload, std::string trace_id) {
  SubmitOutcome outcome;
  ChannelLog *channel = find_channel(channel_uri);
  if (channel == nullptr) {
    outcome.error = protocol_error("unknown AHP channel");
    return outcome;
  }
  ChannelAction action{{std::string(kHostClientId), ++host_ordinal_},
                       channel->head(),
                       std::move(kind),
                       std::move(payload)};
  ChannelLog::ApplyOutcome applied = channel->apply(std::move(action));
  if (!applied.accepted) {
    outcome.error = applied.error;
    record_action_audit(channel->uri(), applied.action.action.origin,
                        "rejected", channel->head(), trace_id);
    return outcome;
  }
  outcome.accepted = true;
  outcome.sequence = applied.action.sequence;
  record_action_audit(channel->uri(), applied.action.action.origin, "accepted",
                      applied.action.sequence, trace_id);
  PeerMessage message;
  message.type = std::string(PeerMessage::kAction);
  message.channel = channel->uri();
  message.trace_id = trace_id;
  message.action = applied.action;
  broadcast(channel->uri(), message.to_json());
  return outcome;
}

bool AhpHostCore::project_get(
    std::string_view client_id, std::string_view channel_uri,
    std::string target, std::string trace_id,
    control::ControlDispatcher::Completion completion) {
  Peer *peer = find_peer(client_id);
  if (!api_ || peer == nullptr || !peer->token) {
    control::ControlOutcome unadmitted;
    unadmitted.id = "ahp-projection-unadmitted";
    unadmitted.trace_id = trace_id;
    unadmitted.error = session_error("AHP peer is not connected or not active");
    completion(std::move(unadmitted));
    return true;
  }
  control::ControlEnvelope envelope = control::ControlEnvelope::from_json(
      {{"envelope", "avui.control/v1"},
       {"id", "ahp-projection-" + std::to_string(++projection_sequence_)},
       {"method", "get"},
       {"target", std::move(target)},
       {"arguments", nlohmann::json::object()},
       {"traceId", trace_id},
       {"sessionId", peer->session_id},
       {"capabilityToken", *peer->token}});
  const std::string channel_key(channel_uri);
  const std::string trace = trace_id;
  return api_->submit(
      std::move(envelope),
      [this, channel_key, trace,
       completion = std::move(completion)](control::ControlOutcome outcome) {
        if (outcome.ok() && outcome.result.has_value()) {
          apply_host_action(channel_key, "channel.state",
                            {{"result", *outcome.result}}, trace);
        }
        completion(std::move(outcome));
      });
}

std::vector<AhpPeerView> AhpHostCore::peers() const {
  std::vector<AhpPeerView> views;
  for (const std::string &client_id : peer_order_) {
    const Peer &peer = peers_.at(client_id);
    AhpPeerView view;
    view.client_id = peer.client_id;
    view.session_id = peer.session_id;
    view.negotiated_version = peer.negotiated;
    view.in_grace = peer.in_grace;
    view.grace_deadline_ms = peer.grace_deadline_ms;
    view.subscriptions = peer.subscriptions.size();
    if (api_) {
      const std::optional<control::SessionRecord> session =
          api_->find_session(peer.session_id);
      view.state =
          session ? session->state : control::SessionState::Disconnected;
    }
    views.push_back(std::move(view));
  }
  return views;
}

std::optional<SemanticVersion>
AhpHostCore::negotiated_version(std::string_view client_id) const {
  const Peer *peer = find_peer(client_id);
  return peer == nullptr ? std::nullopt : peer->negotiated;
}

} // namespace avui::ahp

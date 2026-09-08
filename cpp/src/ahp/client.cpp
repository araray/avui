#include <avui/ahp/client.hpp>

#include <algorithm>
#include <utility>

#include <avui/control/envelope.hpp>
#include <avui/runtime/queue.hpp>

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

control::StructuredControlError local_validation_error(std::string message) {
  control::StructuredControlError error;
  error.code = control::ControlErrorCode::ValidationFailed;
  error.category = "protocol";
  error.retryable = false;
  error.message = std::move(message);
  return error;
}

} // namespace

void AhpClientOptions::validate() const {
  supported.validate();
  reducer_bounds.validate();
  if (max_channels == 0 || max_channels > 256) {
    throw AhpError("client channel bound must be within 1..256");
  }
}

nlohmann::json AhpChannelStatus::to_json() const {
  return {{"uri", uri},
          {"attached", attached},
          {"degraded", degraded},
          {"diagnostic", diagnostic}};
}

nlohmann::json AhpRejectionRecord::to_json() const {
  return {{"channel", channel},
          {"origin", origin.to_json()},
          {"error", error.to_json()},
          {"traceId", trace_id}};
}

AhpClientCore::AhpClientCore(AhpClientOptions options, Queue &queue,
                             std::string endpoint_origin,
                             std::string own_client_id, std::string name)
    : queue_(queue), own_client_id_(std::move(own_client_id)) {
  options.validate();
  options_ = std::move(options);
  descriptor_ = control::AdapterDescriptor{
      std::move(name), std::string(kAhpProtocolVersion),
      control::SessionAdapter::Ahp, std::move(endpoint_origin)};
  descriptor_.validate();
  if (own_client_id_.empty() || own_client_id_.size() > kMaxClientIdChars ||
      own_client_id_ == kHostClientId) {
    throw AhpError("own client id must be bounded valid text");
  }
}

void AhpClientCore::start(control::AdapterSessionApi &api) { api_ = api; }

void AhpClientCore::stop() {
  // Idempotent; the C1 host has torn the host session down already.
  api_.reset();
  negotiated_.reset();
  session_id_.clear();
}

void AhpClientCore::attach_channel(AhpChannelExpectation expectation) {
  validate_channel_uri(expectation.uri);
  if (!expectation.reducer) {
    throw AhpError("client channel expectation requires a reducer");
  }
  if (expectation.first_ordinal == 0) {
    throw AhpError("first ordinal must be at least 1");
  }
  if (channels_.find(expectation.uri) != channels_.end()) {
    throw AhpError("channel is already attached");
  }
  if (channels_.size() >= options_.max_channels) {
    throw AhpError("client channel bound is full");
  }
  RemoteChannel channel;
  channel.uri = expectation.uri;
  channel.reducer = std::move(expectation.reducer);
  channel.expected_stability_index = expectation.expected_stability_index;
  channel.authoritative =
      ChannelSnapshot{expectation.uri, 0, nlohmann::json::object()};
  channel.provisional = nlohmann::json::object();
  channel.next_ordinal = expectation.first_ordinal;
  channels_.emplace(expectation.uri, std::move(channel));
  channel_order_.push_back(expectation.uri);
}

AhpClientCore::RemoteChannel *
AhpClientCore::find_channel(std::string_view uri) {
  const auto it = channels_.find(std::string(uri));
  return it == channels_.end() ? nullptr : &it->second;
}

const AhpClientCore::RemoteChannel *
AhpClientCore::find_channel(std::string_view uri) const {
  const auto it = channels_.find(std::string(uri));
  return it == channels_.end() ? nullptr : &it->second;
}

AhpClientOpenResult AhpClientCore::open_host_session(
    control::ClientIdentity host_identity, const AhpHostHello &hello,
    std::vector<control::CapabilityGrant> grants, std::string trace_id) {
  if (!api_ || !api_->running()) {
    throw AhpError("AHP client adapter is not running");
  }
  host_identity.validate();
  AhpClientOpenResult result;
  // Negotiation precedes session admission: an empty intersection
  // establishes no session at all.
  const std::optional<SemanticVersion> version =
      negotiate_version(options_.supported, hello.supported);
  if (!version) {
    result.error =
        negotiation_error("no mutually supported AHP protocol version");
    return result;
  }
  session_id_ = "ahp-host-" + sanitize_identifier_component(host_identity.name);
  result.session_id = session_id_;
  api_->connect(session_id_, host_identity, trace_id);
  api_->authenticate(session_id_, trace_id);
  negotiated_ = version;
  result.negotiated_version = version;

  // Channel stability checks (AVUI-AHP-009/012): degraded channels stay
  // attached but read-only with a diagnostic; the session itself proceeds.
  for (const std::string &uri : channel_order_) {
    RemoteChannel &channel = channels_.at(uri);
    const auto declared =
        std::find_if(hello.channels.begin(), hello.channels.end(),
                     [&](const AhpChannelDeclaration &declaration) {
                       return declaration.uri == uri;
                     });
    if (declared == hello.channels.end()) {
      channel.degraded = true;
      channel.diagnostic = "host does not serve this channel";
    } else if (declared->stability_index > channel.expected_stability_index) {
      channel.degraded = true;
      channel.diagnostic =
          "channel stability index advanced incompatibly: expected " +
          std::to_string(channel.expected_stability_index) + ", host serves " +
          std::to_string(declared->stability_index);
    } else if (declared->degraded) {
      channel.degraded = true;
      channel.diagnostic = "host marked the channel degraded";
    } else {
      channel.degraded = false;
      channel.diagnostic.clear();
    }
    result.channels.push_back(AhpChannelStatus{
        channel.uri, true, channel.degraded, channel.diagnostic});
    post_frame(channel);
  }
  api_->activate(session_id_, {version->to_string()}, std::move(grants),
                 std::move(trace_id));
  result.accepted = true;
  return result;
}

void AhpClientCore::recompute_provisional(RemoteChannel &channel) {
  nlohmann::json state = channel.authoritative.state;
  for (auto it = channel.pending.begin(); it != channel.pending.end();) {
    nlohmann::json next = channel.reducer(state, it->action);
    if (!next.is_object() ||
        json_bytes(next) > options_.reducer_bounds.max_state_bytes) {
      // The provisional result is unrepresentable within bounds: withdraw
      // the optimistic entry rather than masquerade as authority.
      const ActionOrigin origin = it->action.origin;
      it = channel.pending.erase(it);
      if (rejections_.size() >= kMaxAhpActionAuditRecords) {
        rejections_.erase(rejections_.begin());
      }
      rejections_.push_back(AhpRejectionRecord{
          channel.uri,
          origin,
          local_validation_error(
              "provisional state byte bound exceeded; optimistic action "
              "withdrawn"),
          {}});
      continue;
    }
    state = std::move(next);
    ++it;
  }
  channel.provisional = std::move(state);
}

void AhpClientCore::post_frame(const RemoteChannel &channel) {
  if (!observer_) {
    return;
  }
  const std::string uri = channel.uri;
  const nlohmann::json payload = frame_payload(uri);
  FrameObserver observer = observer_;
  const PostResult posted =
      queue_.post(Message{[observer, uri, payload] { observer(uri, payload); },
                          Lane::Provider, "ahp-frame-" + uri});
  if (posted == PostResult::Rejected) {
    ++dropped_frames_;
  }
}

bool AhpClientCore::apply_snapshot(const ChannelSnapshot &snapshot) {
  RemoteChannel *channel = find_channel(snapshot.uri);
  if (channel == nullptr ||
      snapshot.sequence < channel->authoritative.sequence) {
    return false;
  }
  if (json_bytes(snapshot.state) > options_.reducer_bounds.max_state_bytes) {
    channel->degraded = true;
    channel->diagnostic = "snapshot exceeds the state byte bound";
    return false;
  }
  channel->authoritative = snapshot;
  recompute_provisional(*channel);
  post_frame(*channel);
  return true;
}

AhpClientCore::StreamResult
AhpClientCore::apply_authoritative_action(std::string_view channel_uri,
                                          const AcceptedAction &accepted) {
  RemoteChannel *channel = find_channel(channel_uri);
  if (channel == nullptr) {
    return StreamResult::UnknownChannel;
  }
  const auto matches_pending = [&](const PendingAction &pending) {
    return pending.action.origin == accepted.action.origin;
  };
  if (accepted.sequence <= channel->authoritative.sequence) {
    // Duplicate delivery: still reconcile a matching pending entry.
    const auto found = std::find_if(channel->pending.begin(),
                                    channel->pending.end(), matches_pending);
    if (found != channel->pending.end()) {
      channel->pending.erase(found);
      recompute_provisional(*channel);
      post_frame(*channel);
    }
    return StreamResult::Duplicate;
  }
  if (accepted.sequence != channel->authoritative.sequence + 1) {
    // Ordered-stream gap: the transport must request snapshot catch-up.
    return StreamResult::Gap;
  }
  nlohmann::json next =
      channel->reducer(channel->authoritative.state, accepted.action);
  if (!next.is_object() ||
      json_bytes(next) > options_.reducer_bounds.max_state_bytes) {
    channel->degraded = true;
    channel->diagnostic = "authoritative stream exceeded the state byte bound";
    post_frame(*channel);
    return StreamResult::UnknownChannel;
  }
  channel->authoritative.state = std::move(next);
  channel->authoritative.sequence = accepted.sequence;
  const auto found = std::find_if(channel->pending.begin(),
                                  channel->pending.end(), matches_pending);
  if (found != channel->pending.end()) {
    // Origin reconciliation (client id plus ordinal): the provisional entry
    // is discarded when the authoritative stream delivers it.
    channel->pending.erase(found);
  }
  recompute_provisional(*channel);
  post_frame(*channel);
  return StreamResult::Applied;
}

bool AhpClientCore::apply_catch_up(const ChannelCatchUp &catch_up,
                                   std::vector<ChannelAction> &resubmit) {
  RemoteChannel *channel = find_channel(catch_up.snapshot.uri);
  if (channel == nullptr) {
    return false;
  }
  std::uint64_t previous = 0;
  for (const AcceptedAction &accepted : catch_up.actions) {
    if (accepted.sequence > catch_up.snapshot.sequence ||
        (previous != 0 && accepted.sequence <= previous)) {
      throw AhpError("catch-up stream must be ordered within the snapshot");
    }
    previous = accepted.sequence;
  }
  channel->authoritative = catch_up.snapshot;
  // Reconcile the pending queue against authoritative history: origins the
  // host accepted are discarded; the rest are rebased onto the new head.
  for (const AcceptedAction &accepted : catch_up.actions) {
    const auto found =
        std::find_if(channel->pending.begin(), channel->pending.end(),
                     [&](const PendingAction &pending) {
                       return pending.action.origin == accepted.action.origin;
                     });
    if (found != channel->pending.end()) {
      channel->pending.erase(found);
    }
  }
  for (PendingAction &pending : channel->pending) {
    pending.action.base_sequence = catch_up.snapshot.sequence;
    resubmit.push_back(pending.action);
  }
  recompute_provisional(*channel);
  post_frame(*channel);
  return true;
}

std::optional<ChannelAction>
AhpClientCore::propose_action(std::string_view channel_uri, std::string kind,
                              nlohmann::json payload) {
  RemoteChannel *channel = find_channel(channel_uri);
  if (channel == nullptr || channel->degraded) {
    return std::nullopt;
  }
  if (channel->pending.size() >= options_.reducer_bounds.max_pending_actions) {
    return std::nullopt;
  }
  ChannelAction action{{own_client_id_, channel->next_ordinal++},
                       channel->authoritative.sequence,
                       std::move(kind),
                       std::move(payload)};
  try {
    action.validate();
  } catch (const AhpError &) {
    return std::nullopt;
  }
  channel->pending.push_back(PendingAction{action});
  recompute_provisional(*channel);
  post_frame(*channel);
  return action;
}

bool AhpClientCore::apply_rejection(std::string_view channel_uri,
                                    const ActionOrigin &origin,
                                    control::StructuredControlError error,
                                    std::string trace_id) {
  RemoteChannel *channel = find_channel(channel_uri);
  if (channel == nullptr) {
    return false;
  }
  const auto found =
      std::find_if(channel->pending.begin(), channel->pending.end(),
                   [&](const PendingAction &pending) {
                     return pending.action.origin == origin;
                   });
  if (found == channel->pending.end()) {
    return false;
  }
  channel->pending.erase(found);
  // Rollback by replay: the provisional state is re-reduced from the
  // authoritative snapshot plus the surviving pending queue.
  recompute_provisional(*channel);
  error.validate();
  if (rejections_.size() >= kMaxAhpActionAuditRecords) {
    rejections_.erase(rejections_.begin());
  }
  rejections_.push_back(AhpRejectionRecord{
      channel->uri, origin, std::move(error), std::move(trace_id)});
  post_frame(*channel);
  return true;
}

std::unordered_map<std::string, std::uint64_t>
AhpClientCore::last_accepted_sequences() const {
  std::unordered_map<std::string, std::uint64_t> heads;
  for (const auto &[uri, channel] : channels_) {
    heads.emplace(uri, channel.authoritative.sequence);
  }
  return heads;
}

const nlohmann::json *AhpClientCore::channel_state(std::string_view uri) const {
  const RemoteChannel *channel = find_channel(uri);
  return channel == nullptr ? nullptr : &channel->provisional;
}

nlohmann::json AhpClientCore::frame_payload(std::string_view uri) const {
  const RemoteChannel *channel = find_channel(uri);
  if (channel == nullptr) {
    throw AhpError("unknown AHP channel");
  }
  nlohmann::json provisional = nlohmann::json::array();
  for (const PendingAction &pending : channel->pending) {
    provisional.push_back(pending.action.origin.to_json());
  }
  return {{"channel", channel->uri},
          {"sequence", channel->authoritative.sequence},
          {"state", channel->provisional},
          {"provisional", std::move(provisional)},
          {"degraded", channel->degraded},
          {"diagnostic", channel->diagnostic}};
}

bool AhpClientCore::is_provisional(std::string_view uri,
                                   std::uint64_t ordinal) const {
  const RemoteChannel *channel = find_channel(uri);
  if (channel == nullptr) {
    return false;
  }
  return std::any_of(channel->pending.begin(), channel->pending.end(),
                     [&](const PendingAction &pending) {
                       return pending.action.origin.client_id ==
                                  own_client_id_ &&
                              pending.action.origin.ordinal == ordinal;
                     });
}

std::vector<ActionOrigin>
AhpClientCore::provisional_origins(std::string_view uri) const {
  const RemoteChannel *channel = find_channel(uri);
  std::vector<ActionOrigin> origins;
  if (channel == nullptr) {
    return origins;
  }
  for (const PendingAction &pending : channel->pending) {
    origins.push_back(pending.action.origin);
  }
  return origins;
}

std::uint64_t AhpClientCore::channel_head(std::string_view uri) const {
  const RemoteChannel *channel = find_channel(uri);
  return channel == nullptr ? 0 : channel->authoritative.sequence;
}

void AhpClientCore::set_ui_local(std::string key, nlohmann::json value) {
  if (key.empty() || key.size() > 128 || key.find('\0') != std::string::npos) {
    throw AhpError("ui-local key must be bounded valid text");
  }
  if (json_bytes(value) > kMaxActionPayloadBytes) {
    throw AhpError("ui-local value exceeds the byte bound");
  }
  ui_local_[std::move(key)] = std::move(value);
}

std::optional<SemanticVersion> AhpClientCore::negotiated_version() const {
  return negotiated_;
}

std::vector<AhpChannelStatus> AhpClientCore::channel_statuses() const {
  std::vector<AhpChannelStatus> statuses;
  for (const std::string &uri : channel_order_) {
    const RemoteChannel &channel = channels_.at(uri);
    statuses.push_back(AhpChannelStatus{channel.uri, true, channel.degraded,
                                        channel.diagnostic});
  }
  return statuses;
}

} // namespace avui::ahp

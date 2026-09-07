// AHP embedded-host adapter core (AVUI-AHP-001/002/007…012/014): the
// application embeds an AHP host that owns authoritative, immutable channel
// state; clients never mutate channel state except by submitting actions.
//
// The adapter consumes the C1 adapter-host seam: every peer relationship is
// exactly one control session (connect → authenticate → activate, with
// reconnect grace inside the adapter before the ordinary teardown path),
// and application-authoritative state is projected into channels only
// through per-request rechecked AdapterSessionApi submissions — never
// through a side channel. Wire transports are owned by the transport layer
// (AVUI-AHP-013); this core is transport-agnostic and speaks in PeerMessage
// documents delivered through an injected sink.
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/ahp/channel.hpp>
#include <avui/ahp/version.hpp>
#include <avui/control/adapter_host.hpp>

namespace avui::ahp {

struct AhpHostOptions {
  VersionRange supported = VersionRange::pinned({0, 8, 0});
  std::size_t max_channels = 16;
  std::size_t max_subscriptions_per_peer = 16;
  std::int64_t reconnect_grace_ms = 30'000;
  ReducerBounds reducer_bounds = {};

  void validate() const;
};

// One peer's initialize declaration.
struct AhpPeerHello {
  control::ClientIdentity identity;
  std::string client_id;
  VersionRange supported = VersionRange::pinned({0, 8, 0});
};

struct AhpNegotiationResult {
  bool accepted = false;
  std::optional<SemanticVersion> negotiated_version;
  std::string session_id;
  std::vector<AhpChannelDeclaration> channels;
  std::optional<control::StructuredControlError> error;
};

// Bounded action-audit record (acceptance, idempotent duplicate, or stale /
// degraded rejection) correlated by trace id; session-level lifecycle stays
// audited through the ordinary session FSM records of the C1 seam.
struct AhpActionAuditRecord {
  std::string channel;
  ActionOrigin origin;
  std::string outcome; // "accepted" | "duplicate" | "stale" | "rejected"
  std::uint64_t sequence = 0;
  std::string trace_id;

  nlohmann::json to_json() const;
};

// Oversight projection of one connected peer.
struct AhpPeerView {
  std::string client_id;
  std::string session_id;
  control::SessionState state = control::SessionState::Connecting;
  std::optional<SemanticVersion> negotiated_version;
  bool in_grace = false;
  std::int64_t grace_deadline_ms = 0;
  std::size_t subscriptions = 0;

  nlohmann::json to_json() const;
};

class AhpHostCore final : public control::ControlAdapter {
public:
  // Stream delivery to a peer; the transport layer installs the sink.
  using PeerSink =
      std::function<void(const std::string &client_id, nlohmann::json message)>;

  AhpHostCore(AhpHostOptions options, std::string origin = "same-user",
              std::string name = "avui-ahp-host");

  // control::ControlAdapter
  control::AdapterDescriptor descriptor() const override { return descriptor_; }
  void start(control::AdapterSessionApi &api) override;
  void stop() override;

  bool running() const { return api_.has_value() && api_->running(); }

  // Channel registration (application writer thread; before or while
  // running). Channels own their reducers; the host never reduces outside
  // the writer thread.
  ChannelLog &
  add_channel(std::string uri, std::uint32_t stability_index,
              ChannelReducer reducer, ChannelPrecondition precondition = {},
              nlohmann::json initial_state = nlohmann::json::object(),
              std::uint64_t initial_sequence = 0);
  ChannelLog *find_channel(std::string_view uri);
  void set_channel_degraded(std::string_view uri, bool degraded,
                            std::string diagnostic = {});

  void set_peer_sink(PeerSink sink) { sink_ = std::move(sink); }

  // Peer lifecycle. connect_peer performs the SemVer negotiation first — an
  // empty version intersection establishes no session (negotiation precedes
  // session admission) — then the C1 connect/authenticate on success.
  AhpNegotiationResult connect_peer(AhpPeerHello hello, std::string trace_id);
  control::SessionActivation
  activate_peer(std::string_view client_id,
                std::vector<control::CapabilityGrant> grants,
                std::string trace_id);

  // Transport loss starts reconnect grace: the session FSM stays ACTIVE per
  // the §11.5.3 policy while the peer is marked in-grace. sweep_grace
  // disconnects peers whose grace has exhausted through the ordinary
  // teardown path (AVUI-CTL-014 equivalence).
  void peer_transport_lost(std::string_view client_id, std::int64_t now_ms,
                           std::string trace_id, std::string reason);
  // Reconnect inside grace: clears the grace mark and re-verifies the
  // version intersection and channel set for the same C1 session.
  AhpNegotiationResult reconnect_peer(std::string_view client_id,
                                      VersionRange supported,
                                      std::int64_t now_ms,
                                      std::string trace_id);
  void disconnect_peer(std::string_view client_id, std::string trace_id,
                       std::string reason);
  // Returns the number of grace-exhausted peers disconnected.
  std::size_t sweep_grace(std::int64_t now_ms);

  // Subscription is the channel-authorization unit: joining a channel
  // delivers its snapshot, then the ordered action stream.
  ChannelCatchUp subscribe_peer(std::string_view client_id,
                                std::string_view channel_uri,
                                std::uint64_t last_accepted);
  void unsubscribe_peer(std::string_view client_id,
                        std::string_view channel_uri);

  struct SubmitOutcome {
    bool accepted = false;
    bool duplicate = false;
    std::uint64_t sequence = 0;
    control::StructuredControlError error;
  };

  // Client action submission. The peer's session must be ACTIVE and not in
  // grace; the ordinal must advance per (peer, channel) unless the origin is
  // an idempotent resubmission. Acceptance is broadcast to subscribed peers
  // as an ahp.action message; rejections go to the submitting peer as
  // ahp.rejected carrying the structured error.
  SubmitOutcome submit_peer_action(std::string_view client_id,
                                   std::string_view channel_uri,
                                   std::string kind, nlohmann::json payload,
                                   std::uint64_t ordinal,
                                   std::uint64_t base_sequence,
                                   std::string trace_id);

  // Host-originated (application) action on a channel it owns.
  SubmitOutcome apply_host_action(std::string_view channel_uri,
                                  std::string kind, nlohmann::json payload,
                                  std::string trace_id);

  // Application-authoritative → channel projection through the neutral
  // seam: submits a bounded `get` envelope on behalf of the peer (its
  // session, its grants, per-request rechecks) and folds the result into
  // the channel as a host-origin `channel.state` action. False means the
  // seam rejected admission (returns through the completion as well).
  bool project_get(std::string_view client_id, std::string_view channel_uri,
                   std::string target, std::string trace_id,
                   control::ControlDispatcher::Completion completion);

  std::vector<AhpPeerView> peers() const;
  const std::vector<AhpActionAuditRecord> &action_audit() const {
    return action_audit_;
  }
  std::optional<SemanticVersion>
  negotiated_version(std::string_view client_id) const;

private:
  struct Peer {
    std::string client_id;
    std::string session_id;
    control::ClientIdentity identity;
    std::optional<SemanticVersion> negotiated;
    std::optional<std::string> token;
    bool in_grace = false;
    std::int64_t grace_deadline_ms = 0;
    std::vector<std::string> subscriptions;
    std::unordered_map<std::string, std::uint64_t> last_ordinal;
  };

  Peer *find_peer(std::string_view client_id);
  const Peer *find_peer(std::string_view client_id) const;
  Peer &require_active_peer(std::string_view client_id);
  ChannelLog &require_channel(std::string_view uri);
  void record_action_audit(std::string_view channel, const ActionOrigin &origin,
                           std::string outcome, std::uint64_t sequence,
                           std::string_view trace_id);
  void broadcast(std::string_view channel_uri, const nlohmann::json &message);
  void deliver(std::string_view client_id, nlohmann::json message);
  AhpNegotiationResult negotiate(Peer &peer, const VersionRange &supported,
                                 std::string_view trace_id);

  AhpHostOptions options_;
  control::AdapterDescriptor descriptor_;
  std::optional<control::AdapterSessionApi> api_;
  PeerSink sink_;
  std::vector<std::string> channel_order_;
  std::unordered_map<std::string, ChannelLog> channels_;
  std::vector<std::string> peer_order_;
  std::unordered_map<std::string, Peer> peers_;
  std::vector<AhpActionAuditRecord> action_audit_;
  std::uint64_t host_ordinal_ = 0;
  std::uint64_t projection_sequence_ = 0;
  std::uint64_t next_session_epoch_ = 0;
};

} // namespace avui::ahp

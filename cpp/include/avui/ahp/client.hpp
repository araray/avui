// AHP client adapter core (AVUI-AHP-004…012/014): the application connects
// to an external AHP host, renders remote channels as provider-backed
// projections, and sends user actions as write-ahead optimistic entries.
//
// Authority tiers stay explicit (AVUI-AHP-006): UI-local state lives in a
// separate map and is never synchronized; application-authoritative state is
// never written by this adapter — reducer outputs reach the application only
// as frame inputs posted through the runtime queue (AVUI-AHP-007);
// external-host-authoritative channel state is owned by the host and only
// reconciled here. One C1 session per external host peer, through the same
// adapter-host seam as every other adapter.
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

namespace avui {
class Queue;
} // namespace avui

namespace avui::ahp {

struct AhpClientOptions {
  VersionRange supported = VersionRange::pinned({0, 8, 0});
  std::size_t max_channels = 16;
  ReducerBounds reducer_bounds = {};

  void validate() const;
};

// What the client expects of a channel: its reducer (projection semantics
// shared with the host per AVUI-AHP-015) and the stability index the client
// was built against.
struct AhpChannelExpectation {
  std::string uri;
  std::uint32_t expected_stability_index = 0;
  ChannelReducer reducer;
  // Write-ahead ordinals are client-durable: a client resuming after a
  // restart continues its counter instead of reusing ordinals.
  std::uint64_t first_ordinal = 1;
};

// What the external host declares at initialize.
struct AhpHostHello {
  VersionRange supported = VersionRange::pinned({0, 8, 0});
  std::vector<AhpChannelDeclaration> channels;
};

struct AhpChannelStatus {
  std::string uri;
  bool attached = false;
  bool degraded = false;
  std::string diagnostic;

  nlohmann::json to_json() const;
};

struct AhpClientOpenResult {
  bool accepted = false;
  std::optional<SemanticVersion> negotiated_version;
  std::string session_id;
  std::vector<AhpChannelStatus> channels;
  std::optional<control::StructuredControlError> error;
};

// A stale rejection surfaced for the transcript (system block with the
// trace id, §11.5.3 step 7) and the audit tail.
struct AhpRejectionRecord {
  std::string channel;
  ActionOrigin origin;
  control::StructuredControlError error;
  std::string trace_id;

  nlohmann::json to_json() const;
};

class AhpClientCore final : public control::ControlAdapter {
public:
  // Frame inputs: reducer outputs are delivered to the application only by
  // draining the runtime queue (AVUI-AHP-007); the observer receives the
  // channel URI and the projection payload.
  using FrameObserver = std::function<void(
      const std::string &channel_uri, const nlohmann::json &frame_payload)>;

  AhpClientCore(AhpClientOptions options, Queue &queue,
                std::string endpoint_origin, std::string own_client_id,
                std::string name = "avui-ahp-client");

  // control::ControlAdapter
  control::AdapterDescriptor descriptor() const override { return descriptor_; }
  void start(control::AdapterSessionApi &api) override;
  void stop() override;

  bool running() const { return api_.has_value() && api_->running(); }

  void set_frame_observer(FrameObserver observer) {
    observer_ = std::move(observer);
  }

  // The durable client id used for action origins; the wire layer declares
  // it as the initialize clientId so host-assigned origins match the
  // client's write-ahead log across reconnects (AVUI-AHP-005/014).
  const std::string &own_client_id() const noexcept { return own_client_id_; }

  void attach_channel(AhpChannelExpectation expectation);

  // Session open: SemVer negotiation first (an empty intersection
  // establishes no session), then C1 connect/authenticate, channel
  // stability checks, and activation with the channel-scoped grants.
  // Channels whose host stability index advanced past the expectation, or
  // that the host does not serve, are attached degraded (read-only with a
  // diagnostic) rather than operated on stale assumptions
  // (AVUI-AHP-009/012).
  AhpClientOpenResult open_host_session(
      control::ClientIdentity host_identity, const AhpHostHello &hello,
      std::vector<control::CapabilityGrant> grants, std::string trace_id);

  // Stream entry points (transport-facing; messages arrive as PeerMessage
  // documents from the wire layer).
  enum class StreamResult : std::uint8_t {
    Applied,
    Duplicate,
    Gap,
    UnknownChannel,
  };
  bool apply_snapshot(const ChannelSnapshot &snapshot);
  StreamResult apply_authoritative_action(std::string_view channel_uri,
                                          const AcceptedAction &accepted);
  bool apply_catch_up(const ChannelCatchUp &catch_up,
                      std::vector<ChannelAction> &resubmit);

  // Write-ahead optimistic action (AVUI-AHP-005): reduces the provisional
  // state at once, tags the origin triple, and returns the action for the
  // transport to send. nullopt when the channel is unknown, degraded
  // (read-only), or the pending bound is full.
  std::optional<ChannelAction> propose_action(std::string_view channel_uri,
                                              std::string kind,
                                              nlohmann::json payload);

  // Stale rejection from the host: rolls the provisional effect back by
  // re-reducing the authoritative state plus the surviving pending queue,
  // and records the rejection for surfacing (AVUI-AHP-011).
  bool apply_rejection(std::string_view channel_uri, const ActionOrigin &origin,
                       control::StructuredControlError error,
                       std::string trace_id);

  // Reconnect: the transport presents these per-channel heads at initialize.
  std::unordered_map<std::string, std::uint64_t>
  last_accepted_sequences() const;

  // Read model: the external-host-authoritative tier. Provisional entries
  // are visibly marked (AVUI-AHP-005); the frame payload is the
  // provider-backed projection the application renders.
  const nlohmann::json *channel_state(std::string_view uri) const;
  nlohmann::json frame_payload(std::string_view uri) const;
  bool is_provisional(std::string_view uri, std::uint64_t ordinal) const;
  std::vector<ActionOrigin> provisional_origins(std::string_view uri) const;
  std::uint64_t channel_head(std::string_view uri) const;

  // UI-local tier (scroll offsets, composer drafts): owned by the terminal,
  // never synchronized into channels.
  void set_ui_local(std::string key, nlohmann::json value);
  const nlohmann::json &ui_local() const { return ui_local_; }

  std::optional<SemanticVersion> negotiated_version() const;
  std::vector<AhpChannelStatus> channel_statuses() const;
  const std::vector<AhpRejectionRecord> &rejections() const {
    return rejections_;
  }
  std::uint64_t dropped_frames() const { return dropped_frames_; }

private:
  struct PendingAction {
    ChannelAction action;
  };
  struct RemoteChannel {
    std::string uri;
    ChannelReducer reducer;
    std::uint32_t expected_stability_index = 0;
    ChannelSnapshot authoritative;
    std::vector<PendingAction> pending;
    nlohmann::json provisional = nlohmann::json::object();
    bool degraded = false;
    std::string diagnostic;
    std::uint64_t next_ordinal = 1;
  };

  RemoteChannel *find_channel(std::string_view uri);
  const RemoteChannel *find_channel(std::string_view uri) const;
  void recompute_provisional(RemoteChannel &channel);
  void post_frame(const RemoteChannel &channel);

  AhpClientOptions options_;
  Queue &queue_;
  control::AdapterDescriptor descriptor_;
  std::string own_client_id_;
  std::optional<control::AdapterSessionApi> api_;
  FrameObserver observer_;
  std::vector<std::string> channel_order_;
  std::unordered_map<std::string, RemoteChannel> channels_;
  std::optional<SemanticVersion> negotiated_;
  std::string session_id_;
  nlohmann::json ui_local_ = nlohmann::json::object();
  std::vector<AhpRejectionRecord> rejections_;
  std::uint64_t dropped_frames_ = 0;
};

} // namespace avui::ahp

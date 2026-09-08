// AHP channel model: the host-side authoritative log (snapshot at a declared
// sequence plus an ordered action stream with monotonic host-assigned
// sequence numbers, AVUI-AHP-002), snapshot catch-up, stale-action rejection
// carrying the current head (AVUI-AHP-011), compaction with bounded origin
// retention for idempotent resubmission, and read-only degradation
// (AVUI-AHP-009/012). Also the transport-neutral peer message documents the
// adapter exchanges with its peers; wire framing is owned by the transport
// layer (AVUI-AHP-013), not by this core.
#pragma once

#include <cstdint>
#include <deque>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/ahp/reducer.hpp>
#include <avui/control/dispatcher.hpp>

namespace avui::ahp {

// Snapshot of channel state at a declared sequence number.
struct ChannelSnapshot {
  std::string uri;
  std::uint64_t sequence = 0;
  nlohmann::json state = nlohmann::json::object();

  void validate() const;
  nlohmann::json to_json() const;
  static ChannelSnapshot from_json(const nlohmann::json &document);
};

// One action the host accepted into the authoritative stream.
struct AcceptedAction {
  std::uint64_t sequence = 0;
  ChannelAction action;

  void validate() const;
  nlohmann::json to_json() const;
  static AcceptedAction from_json(const nlohmann::json &document);
};

// Snapshot catch-up offered on join/reconnect: the snapshot at the current
// head (mandatory once the log has compacted, cheaper than replay) plus the
// retained ordered actions after the client's last accepted sequence, so the
// client can reconcile its pending origins against authoritative history.
struct ChannelCatchUp {
  ChannelSnapshot snapshot;
  std::vector<AcceptedAction> actions;

  nlohmann::json to_json() const;
  static ChannelCatchUp from_json(const nlohmann::json &document);
};

// Structured stale-action rejection (AVUI-AHP-011): the §11.3.2
// `action.stale` code, retryable after the client rebases onto the current
// head carried in the error context.
control::StructuredControlError stale_action_error(std::uint64_t current_head);

// The host-side authoritative channel log. Mutation happens only on the
// application writer thread through the owning adapter; the log itself is
// the synchronization authority for its channel (AVUI-AHP-001/007).
class ChannelLog {
public:
  ChannelLog(std::string uri, std::uint32_t stability_index,
             ChannelReducer reducer, ChannelPrecondition precondition = {},
             nlohmann::json initial_state = nlohmann::json::object(),
             ReducerBounds bounds = {}, std::uint64_t initial_sequence = 0);

  const std::string &uri() const noexcept { return uri_; }
  std::uint32_t stability_index() const noexcept { return stability_index_; }
  std::uint64_t head() const noexcept { return head_; }
  const nlohmann::json &state() const noexcept { return state_; }

  // Read-only degradation (AVUI-AHP-009/012): a degraded channel still
  // serves snapshots and its retained stream but rejects every action.
  bool degraded() const noexcept { return degraded_; }
  const std::string &degradation_diagnostic() const noexcept {
    return degradation_diagnostic_;
  }
  void set_degraded(bool degraded, std::string diagnostic = {});

  struct ApplyOutcome {
    bool accepted = false;
    bool duplicate = false; // origin already accepted; idempotent resubmission
    AcceptedAction action;
    control::StructuredControlError error;
  };

  // Host authority: rejects when the channel is degraded, when
  // base_sequence != head (stale, carries the current head), or when the
  // host-side precondition fails against the authoritative state; otherwise
  // reduces, assigns the next sequence, and appends. An origin already
  // present in the retained log or the bounded compacted-origin set is an
  // idempotent duplicate: the original sequence is reported without
  // re-applying. A reducer result exceeding the state byte bound is rejected
  // without mutating the log.
  ApplyOutcome apply(ChannelAction action);

  ChannelSnapshot snapshot() const {
    return ChannelSnapshot{uri_, head_, state_};
  }

  // Ordered retained actions with sequence > last_accepted (bounded by
  // ReducerBounds::max_log_actions), paired with the current snapshot.
  ChannelCatchUp catch_up(std::uint64_t last_accepted) const;

  // Compaction: the current state becomes the snapshot base and the action
  // log is dropped; origins are retained in a bounded set so resubmitted
  // actions stay idempotent. Catch-up after compaction is snapshot-first.
  void compact();

  bool contains_origin(const ActionOrigin &origin) const;

private:
  std::string uri_;
  std::uint32_t stability_index_;
  ChannelReducer reducer_;
  ChannelPrecondition precondition_;
  ReducerBounds bounds_;
  nlohmann::json state_;
  std::uint64_t head_ = 0;
  std::vector<AcceptedAction> log_;
  std::deque<ActionOrigin> compacted_origins_;
  bool degraded_ = false;
  std::string degradation_diagnostic_;
};

// Channel declaration served during negotiation (AVUI-AHP-009).
struct AhpChannelDeclaration {
  std::string uri;
  std::uint32_t stability_index = 0;
  bool degraded = false;

  nlohmann::json to_json() const;
};

// Bounded action/rejection record capacity for adapter-side audit tails.
inline constexpr std::size_t kMaxAhpActionAuditRecords = 512;

// Transport-neutral peer message documents exchanged between AHP peers. The
// JSON shapes are shared verbatim with AVUI/Python (AVUI-AHP-015).
struct PeerMessage {
  inline static constexpr std::string_view kSnapshot = "ahp.snapshot";
  inline static constexpr std::string_view kAction = "ahp.action";
  inline static constexpr std::string_view kRejected = "ahp.rejected";
  inline static constexpr std::string_view kCatchUp = "ahp.catchup";
  inline static constexpr std::string_view kChannelDegraded =
      "ahp.channel-degraded";

  std::string type;
  std::string channel;
  std::string trace_id;
  std::optional<ChannelSnapshot> snapshot;
  std::optional<AcceptedAction> action;
  std::optional<ActionOrigin> origin;
  std::optional<control::StructuredControlError> error;
  std::optional<ChannelCatchUp> catch_up;
  bool degraded = false;
  std::string diagnostic;

  nlohmann::json to_json() const;
  // Strict bounded parse; unknown types or malformed documents throw
  // AhpError.
  static PeerMessage from_json(const nlohmann::json &document);
};

} // namespace avui::ahp

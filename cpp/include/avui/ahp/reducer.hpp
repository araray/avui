// AHP channel primitives: origins, actions, and the pure bounded reducer
// contract (AVUI-AHP-002/003). Every channel state update flows through a
// pure reducer `state' = reduce(state, action)`: no I/O, no wall-clock reads,
// no hidden state; identical (state, action) inputs produce identical next
// state in both runtimes.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

#include <avui/ahp/version.hpp>

namespace avui::ahp {

inline constexpr std::size_t kMaxChannelUriChars = 512;
inline constexpr std::size_t kMaxClientIdChars = 64;
inline constexpr std::size_t kMaxActionKindChars = 64;
inline constexpr std::size_t kMaxActionPayloadBytes = 64 * 1024;
inline constexpr std::size_t kMaxDiagnosticChars = 512;

// Write-ahead origin triple of AVUI-AHP-005: client ID plus per-client
// ordinal (the base sequence rides on ChannelAction). Host-originated
// actions use the reserved client id "host".
struct ActionOrigin {
  std::string client_id;
  std::uint64_t ordinal = 0;

  friend bool operator==(const ActionOrigin &a, const ActionOrigin &b) {
    return a.client_id == b.client_id && a.ordinal == b.ordinal;
  }
  friend bool operator!=(const ActionOrigin &a, const ActionOrigin &b) {
    return !(a == b);
  }

  void validate() const;
  nlohmann::json to_json() const;
  static ActionOrigin from_json(const nlohmann::json &document);
};

inline constexpr std::string_view kHostClientId = "host";

// One action submitted to a channel: client origin, the base sequence the
// action was computed against, a bounded kind, and a bounded JSON payload.
struct ChannelAction {
  ActionOrigin origin;
  std::uint64_t base_sequence = 0;
  std::string kind;
  nlohmann::json payload = nlohmann::json::object();

  void validate() const;
  nlohmann::json to_json() const;
  static ChannelAction from_json(const nlohmann::json &document);
};

// Pure reducer contract. Implementations must be deterministic and total:
// unknown kinds are no-ops so reconnect replay is always defined.
using ChannelReducer = std::function<nlohmann::json(
    const nlohmann::json &state, const ChannelAction &action)>;

// Host-side precondition checked against the authoritative state at the
// moment of application (AVUI-AHP-011). A false result rejects the action as
// stale even when its base sequence matches the head.
using ChannelPrecondition = std::function<bool(const nlohmann::json &state,
                                               const ChannelAction &action)>;

// Resource bounds shared by host logs and client projections.
struct ReducerBounds {
  std::size_t max_state_bytes = 256 * 1024;
  std::size_t max_log_actions = 4096;
  std::size_t max_compacted_origins = 1024;
  std::size_t max_pending_actions = 256;

  void validate() const;
};

// Canonical serialized size used for all byte bounds.
std::size_t json_bytes(const nlohmann::json &value);

// Bounded channel-URI validation: the "ahp://" scheme with a non-empty path.
void validate_channel_uri(std::string_view uri);

// Maps a peer-supplied label (client id, endpoint name) onto a bounded
// session-identifier component: [A-Za-z0-9._-], everything else collapsed to
// '-', truncated.
std::string sanitize_identifier_component(std::string_view label);

} // namespace avui::ahp

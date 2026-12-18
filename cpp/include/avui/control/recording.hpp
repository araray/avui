// Per-session protocol recording and safe headless replay (AVUI-CTL-025,
// AVUI-SER-025/026; file 10 §11.8.2 capture set).
//
// Owns the `avui.protocol-record/v1` document: the per-session `protocol`
// section that recording hosts embed into the application recording
// envelope. Captures the ordered control-envelope stream (requests and
// results), optional protocol activity metadata (MCP tool-call / pagination
// annotations, AHP channel markers), approval requests and decisions, and
// AHP snapshots, authoritative actions, and reconciliation outcomes.
//
// Recording discipline mirrors Schema 11.2: every payload passes the shared
// redaction pipeline BEFORE retention, each entry's `payloadDigest` commits
// to the pre-redaction payload, the document carries a whole-artifact
// sha256 integrity digest, and capture is byte-bounded with an explicit
// truncation marker. Replay reconstructs the session headlessly through the
// ordinary neutral adapter paths (the caller wires the C1 seam's
// submit/drain/approval entry points as ReplayHooks), preserves ordering
// exactly, resolves approvals from the recording instead of prompting, and
// replays S3-critical operations as verified stubs unless the explicit
// `allow_live_destructive` opt-in is passed — the flag is recorded in the
// replay metadata (AVUI-SER-026).
//
// Deliberately neutral: never includes the optional MCP/AHP adapter
// headers. AHP state reconstruction folds recorded snapshot/action
// documents through an injected reducer.
//
// Cross-runtime parity: byte-identical to python/avui/control/recording.py
// (canonical compact JSON, sorted keys, UTF-8, same digests).
#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/approval.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/envelope.hpp>
#include <avui/control/session.hpp>
#include <avui/core/error.hpp>
#include <avui/data/redaction.hpp>

namespace avui::control {

inline constexpr std::string_view kProtocolRecordSchema =
    "avui.protocol-record/v1";
inline constexpr std::string_view kProtocolReplaySchema =
    "avui.protocol-replay/v1";
inline constexpr std::size_t kDefaultMaxProtocolRecordBytes =
    64u * 1024u * 1024u;
inline constexpr std::size_t kMinimumMaxProtocolRecordBytes = 4u * 1024u;
inline constexpr std::size_t kAbsoluteMaxProtocolRecordBytes =
    256u * 1024u * 1024u;

inline constexpr std::string_view kReplayVerified = "verified";
inline constexpr std::string_view kReplayDiverged = "diverged";
inline constexpr std::string_view kReplayInvalid = "invalid-recording";

class ProtocolRecordingError : public Error {
public:
  explicit ProtocolRecordingError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "control.protocol_recording";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            return options;
        }()) {}
};

// One ordered envelope-stream entry: a request or its terminal result.
struct EnvelopeRecord {
  std::uint64_t sequence = 0;
  std::string direction; // "request" | "result"
  nlohmann::json payload;
  std::optional<nlohmann::json> protocol;
  std::vector<std::string> redaction_fields;
  std::string payload_digest;
};

// One recorded approval request and its resolution.
struct ApprovalRecordEntry {
  std::uint64_t sequence = 0;
  std::string approval_id;
  std::string operation;
  std::string target;
  std::string risk;
  std::string state;
  std::optional<std::string> verdict;
  std::optional<std::string> scope;
  std::optional<std::string> via;
  nlohmann::json arguments;
  std::vector<std::string> redaction_fields;
  std::string payload_digest;
};

// One AHP capture: a channel snapshot, an authoritative action, or a
// reconciliation outcome (accepted/duplicate/stale/rejected).
struct AhpRecordEntry {
  std::uint64_t sequence = 0;
  std::string kind; // "snapshot" | "action" | "reconciliation"
  std::string channel;
  std::uint64_t channel_sequence = 0;
  std::optional<nlohmann::json> state;
  std::optional<nlohmann::json> action;
  std::optional<std::string> outcome;
  std::optional<std::string> trace_id;
  std::vector<std::string> redaction_fields;
  std::string payload_digest;
};

struct ProtocolRecordHeader {
  std::string application;
  SessionAdapter adapter = SessionAdapter::Mcp;
  std::string session_id;
  ClientIdentity client_identity;
  std::vector<std::string> negotiated_versions;

  nlohmann::json to_json() const;
};

struct LoadedProtocolRecording {
  ProtocolRecordHeader header;
  std::vector<EnvelopeRecord> envelopes;
  std::vector<ApprovalRecordEntry> approvals;
  std::vector<AhpRecordEntry> ahp;
  bool truncated = false;
  bool redaction_applied = false;
  std::size_t size_limit = 0;
  std::size_t size_bytes = 0;
  std::string integrity_digest;
  std::optional<std::filesystem::path> path;
};

// Captures one adapter session's protocol traffic under one size bound.
// Capture order defines the recorded order: every entry across all three
// streams takes the next per-session sequence number, and `payloadDigest`
// commits to the canonical pre-redaction payload of the entry.
class ProtocolRecorder {
public:
  ProtocolRecorder(std::string application, SessionAdapter adapter,
                   std::string session_id, ClientIdentity client_identity,
                   std::vector<std::string> negotiated_versions = {},
                   std::size_t max_bytes = kDefaultMaxProtocolRecordBytes,
                   data::RedactionPolicy redaction_policy = {});

  const ProtocolRecordHeader &header() const noexcept { return header_; }
  bool truncated() const noexcept { return truncated_; }
  bool redaction_applied() const noexcept { return redaction_applied_; }
  std::size_t size_bytes() const noexcept { return size_bytes_; }

  // Record one adapter-translated request envelope (pre-dispatch).
  bool capture_request(const ControlEnvelope &envelope,
                       std::optional<nlohmann::json> protocol = std::nullopt);
  // Record the terminal outcome of one recorded request envelope.
  bool capture_result(const ControlOutcome &outcome,
                      std::optional<nlohmann::json> protocol = std::nullopt);
  // Record one terminal approval request and its resolution (§11.7.2).
  bool capture_approval(const ApprovalRecord &record);
  // Record one AHP channel snapshot (ChannelSnapshot JSON document).
  bool capture_ahp_snapshot(nlohmann::json snapshot);
  // Record one authoritative AHP action (AcceptedAction JSON document).
  bool capture_ahp_action(std::string channel, nlohmann::json accepted);
  // Record one AHP reconciliation outcome for a client submission.
  bool capture_ahp_reconciliation(std::string channel,
                                  std::uint64_t channel_sequence,
                                  std::string outcome, std::string trace_id);

  // The canonical recording document, integrity digest included.
  nlohmann::json document() const;
  std::string to_bytes() const;
  // Atomically persist the recording (0600) and reload it verified.
  LoadedProtocolRecording finalize(const std::filesystem::path &path);

private:
  using EntryProjection =
      std::function<nlohmann::json(const nlohmann::json &redacted)>;
  bool capture(std::string_view stream, const nlohmann::json &payload,
               const EntryProjection &project);
  nlohmann::json document_with_digest(std::optional<std::string> digest) const;

  data::Redactor redactor_;
  ProtocolRecordHeader header_;
  std::vector<nlohmann::json> envelopes_;
  std::vector<nlohmann::json> approvals_;
  std::vector<nlohmann::json> ahp_;
  std::size_t max_bytes_ = kDefaultMaxProtocolRecordBytes;
  std::size_t size_bytes_ = 0;
  std::uint64_t next_sequence_ = 0;
  bool truncated_ = false;
  bool finalized_ = false;
  bool redaction_applied_ = false;
};

// Decode and fully validate one `avui.protocol-record/v1` artifact.
LoadedProtocolRecording decode_protocol_recording(std::string_view payload);
LoadedProtocolRecording load_protocol_recording(
    const std::filesystem::path &path,
    std::size_t max_bytes = kAbsoluteMaxProtocolRecordBytes);

// The ordinary neutral adapter paths a replay drives. `submit`/`drain` are
// the C1 seam's per-request submission and the application queue drain;
// `pending_approvals`/`decide_approval`/`withdraw_approval` are the approval
// registry's ordinary entry points — replay resolves recorded decisions
// through them instead of prompting. `prepare` lets the host substitute
// replay-session credentials (recorded capability tokens are redacted
// secrets). `cancel` replays a recorded cancellation by cancellation token.
// `ahp_reducer` folds AHP action documents for deterministic state
// reconstruction.
struct ReplayHooks {
  using Completion = std::function<void(const ControlOutcome &)>;
  std::function<bool(const ControlEnvelope &, Completion)> submit;
  std::function<void()> drain;
  std::function<std::vector<std::string>()> pending_approvals;
  std::function<void(const std::string &, ApprovalVerdict,
                     std::optional<ApprovalScope>)>
      decide_approval;
  std::function<void(const std::string &)> withdraw_approval;
  std::function<ControlEnvelope(const ControlEnvelope &)> prepare;
  std::function<void(const std::string &)> cancel;
  std::function<nlohmann::json(const nlohmann::json &state,
                               const nlohmann::json &action)>
      ahp_reducer;
};

struct ProtocolReplayReport {
  std::string outcome; // verified | diverged | invalid-recording
  std::string session_id;
  std::string adapter;
  std::uint64_t requests_replayed = 0;
  std::uint64_t stubs_verified = 0;
  std::uint64_t approvals_resolved = 0;
  std::uint64_t cancellations = 0;
  std::uint64_t ahp_actions = 0;
  std::uint64_t ahp_snapshots_verified = 0;
  std::optional<std::string> ahp_state_digest;
  bool truncated = false;
  bool live_destructive = false;
  std::vector<std::string> divergences;
  std::optional<std::string> reason;

  bool ok() const noexcept { return outcome == kReplayVerified; }
  nlohmann::json to_json() const;
};

// Headlessly replay one recorded session through the neutral paths.
// Ordering is preserved exactly (entries are replayed in recorded sequence,
// never re-timed); approvals resolve from the recording; S3-critical
// operations replay as verified stubs unless `allow_live_destructive` is
// passed explicitly — the flag is recorded in the replay metadata.
ProtocolReplayReport replay_protocol(const LoadedProtocolRecording &recording,
                                     const ReplayHooks &hooks,
                                     bool allow_live_destructive = false);
// Load and replay one artifact; malformed artifacts report, not throw.
ProtocolReplayReport
replay_protocol_file(const std::filesystem::path &path,
                     const ReplayHooks &hooks,
                     bool allow_live_destructive = false,
                     std::size_t max_bytes = kAbsoluteMaxProtocolRecordBytes);

} // namespace avui::control

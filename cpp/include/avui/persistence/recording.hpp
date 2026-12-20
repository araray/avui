// Bounded `avui.record/v1` application recording envelope and integrity
// codec — AVUI-SER-021/022/024 and ADR-0003 (self-contained reconstruction).
//
// The envelope is one canonical JSON document (UTF-8, sorted object keys,
// no insignificant whitespace, finite numbers only) capturing five streams:
// input events, provider samples, resolved capability profiles, virtual
// clock ticks, and the display-list stream. Every captured value passes the
// shared redaction filter (AVUI-DAT-040 / AVUI-SER-022) before retention, so
// a recording contains no recoverable secrets. The size ceiling (default
// 256 MiB, minimum 16 KiB) is enforced incrementally; reaching it finalizes
// the file cleanly with the closed truncation marker instead of failing.
//
// Cross-runtime contract: this codec is byte-identical with
// python/avui/persistence/recording.py — canonical serialization, header
// field set, stream-entry shapes, redaction mask, truncation accounting,
// integrity digest (sha256 over the canonical bytes with the top-level
// `integrity` member removed), metadata shape (`avui.record-metadata/v1`),
// and the whole-file rejection rules (unknown member, out-of-order stream,
// clock/display misalignment, digest mismatch) all agree by construction
// and are frozen by the shared corpus at tests/recording/ (AVUI-TEST-035).
//
// ADR-0003: the optional top-level `reconstruction` member (closed field
// set) embeds the canonical redacted normalized `avui.app/v1` document
// bound by `header.configuration_digest`; recordings without it decode
// exactly as before. An unsupported `$schema`, clock header, redaction
// policy, or integrity algorithm is a stable structured error, never a
// silent skip.
//
// Errors ride the module-local structured-error pattern of
// avui/persistence/snapshot.hpp: stable codes, bounded messages that never
// echo hostile input. Construction/argument-domain failures are
// std::invalid_argument; the recording-domain failures are RecordingError
// values. I/O failures are RecordingIOError. Like the snapshot codec, this
// module catches nothing and performs no ambient execution: recording is
// inert capture over injected state and an injected writer.
#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/capabilities.hpp>
#include <avui/control/recording.hpp>
#include <avui/core/error.hpp>
#include <avui/data/redaction.hpp>
#include <avui/data/sample.hpp>
#include <avui/render/display_list.hpp>
#include <avui/runtime/event.hpp>

namespace avui::persistence {

inline constexpr std::string_view kRecordingSchema = "avui.record/v1";
inline constexpr std::string_view kRecordingMetadataSchema =
    "avui.record-metadata/v1";
inline constexpr std::size_t kDefaultMaxRecordingBytes = 256u * 1024u * 1024u;
inline constexpr std::size_t kMinimumMaxRecordingBytes = 16u * 1024u;

enum class RecordingErrorCode : std::uint8_t {
  Malformed,          // structural/JSON/closed-set violation
  UnsupportedVersion, // schema/clock/redaction/integrity revision gap
  IntegrityMismatch,  // digest does not commit to the content
  Oversize,           // payload exceeds its declared/configured bound
  IO,                 // filesystem read/write failure
  CaptureState,       // capture after finalize/cancel or duplicate finalize
};

const char *to_string(RecordingErrorCode code) noexcept;

class RecordingError : public Error {
public:
  RecordingError(RecordingErrorCode code, std::string message);
  RecordingErrorCode code() const noexcept { return code_; }

private:
  RecordingErrorCode code_;
};

class RecordingIOError : public RecordingError {
public:
  explicit RecordingIOError(std::string message)
      : RecordingError(RecordingErrorCode::IO, std::move(message)) {}
};

// Encoder-side reconstruction declaration (ADR-0003 §2). `Omit` records the
// legacy envelope without a `reconstruction` member (byte-identical with the
// pre-ADR codec and with the Python recorder's default). `None` is the
// mandatory declaration of an embedded/library recording with no document
// (capability truth, AVUI-SER-029). `Declarative` embeds the already
// validated, redaction-normalized application document that
// `header.configuration_digest` commits to; the recorder exists only after
// the caller's pipeline has accepted that document (AVUI-CLI-002).
struct ReconstructionSpec {
  enum class Kind : std::uint8_t { Omit, None, Declarative };
  Kind kind = Kind::Omit;
  bool persistence_seed_applied = false;
};

struct RecordingOptions {
  std::string application_id;
  std::string application_version;
  // The normalized application configuration. Redacted before retention;
  // with ReconstructionSpec::Declarative this exact value is embedded as
  // the reconstruction document and the header digest commits to it.
  nlohmann::json configuration = nullptr;
  std::size_t max_bytes = kDefaultMaxRecordingBytes;
  data::RedactionPolicy redaction_policy{};
  std::string implementation_name = "avui-cpp";
  std::string implementation_version = "0.0.0";
  ReconstructionSpec reconstruction{};
};

// Atomic finalization target. `write` receives the exact final bytes (the
// canonical document plus one trailing newline) and must either publish
// them atomically at `target` or fail without leaving a partially written
// destination. Injected by tests; the filesystem implementation is
// FileRecordingWriter below.
class RecordingWriter {
public:
  virtual ~RecordingWriter() = default;
  RecordingWriter() = default;
  RecordingWriter(const RecordingWriter &) = delete;
  RecordingWriter &operator=(const RecordingWriter &) = delete;
  virtual void write(const std::filesystem::path &target,
                     std::string_view bytes) = 0;
};

// Crash-safe atomic filesystem publication: same-directory temporary file,
// 0600 permissions, fsync, rename. The destructor removes any surviving
// temporary, so a failed finalize leaves neither a partial destination nor
// a temporary file behind.
class FileRecordingWriter final : public RecordingWriter {
public:
  void write(const std::filesystem::path &target,
             std::string_view bytes) override;
};

// Closed `avui.record-metadata/v1` shape (AVUI-SER-024; ADR-0003 §7) —
// byte-identical with python/avui/persistence/recording.py
// RecordingMetadata.to_json().
struct RecordingMetadata {
  std::optional<std::filesystem::path> path;
  std::string application_id;
  std::string application_version;
  std::string implementation_name;
  std::string implementation_version;
  std::string configuration_digest;
  std::uint64_t input_events = 0;
  std::uint64_t provider_samples = 0;
  std::uint64_t capability_profiles = 0;
  std::uint64_t clock_ticks = 0;
  std::uint64_t frames = 0;
  std::uint64_t semantic_snapshots = 0;
  bool truncated = false;
  bool redaction_applied = false;
  std::uint64_t size_bytes = 0;

  nlohmann::json to_json() const;
};

// Decoded reconstruction section (ADR-0003 closed field set). `kind` is
// None or Declarative; `schema` names the embedded document's schema
// identifier (for 1.0 always avui.app/v1 — an identifier a reader does not
// support is a replay-time `reconstruction-unavailable` outcome, not a
// decode rejection); `document` is the canonical redacted normalized
// application document. The decoder enforces the digest binding
// `configuration_digest == sha256(canonical_json(document))` for every
// declarative reconstruction (AVUI-SER-029).
struct ReconstructionSection {
  enum class Kind : std::uint8_t { None, Declarative };
  Kind kind = Kind::None;
  std::string schema;
  bool redacted = false;
  bool persistence_seed_applied = false;
  nlohmann::json document = nullptr;
};

// One semantic-tree snapshot (avui.semantic/v1) captured at a display-frame
// boundary; `sequence`/`tick_ms` mirror the aligned clock entry.
struct SemanticSnapshot {
  std::uint64_t sequence = 0;
  std::uint64_t tick_ms = 0;
  nlohmann::json tree = nullptr;
};

struct LoadedRecording {
  nlohmann::json header;
  std::vector<Event> inputs;
  std::vector<data::Sample> providers;
  std::vector<std::pair<std::uint64_t, backend::CapabilityProfile>>
      capabilities;
  std::vector<std::pair<std::uint64_t, std::uint64_t>> clock;
  std::vector<DisplayList> display;
  // Optional (AVUI-A11Y-004): semantic-tree snapshots captured at frame
  // boundaries, sequence-aligned with the display stream.
  std::vector<SemanticSnapshot> semantic;
  std::optional<ReconstructionSection> reconstruction;
  bool truncated = false;
  bool redaction_applied = false;
  std::uint64_t size_limit = 0;
  std::uint64_t size_bytes = 0;
  std::string integrity_digest;
  std::optional<std::filesystem::path> path;

  std::map<std::string, control::LoadedProtocolRecording> protocol;

  RecordingMetadata metadata() const;
};

// Stable digest header value for a (redaction-normalized) configuration.
std::string recording_configuration_digest(const nlohmann::json &configuration);

// Capture the five deterministic application streams under one size bound.
// Single-writer: not thread-safe; every call must come from the owning
// (application writer) context. Redaction runs before retention on every
// stream and on the embedded configuration. The incremental size
// accounting is exact: the final encoded length always equals the tracked
// size, and any attempted overflow finalizes the capture with the closed
// truncation marker instead of failing.
class ApplicationRecorder {
public:
  explicit ApplicationRecorder(RecordingOptions options);

  ApplicationRecorder(const ApplicationRecorder &) = delete;
  ApplicationRecorder &operator=(const ApplicationRecorder &) = delete;

  // Each capture returns false when the recording is full (the entry was
  // dropped and the truncation marker is set) and true when retained.
  // Throws RecordingError(RecordingErrorCode::CaptureState) after
  // finalize()/cancel().
  // Freeze one session after it has finished, before application finalization.
  bool capture_protocol(const control::ProtocolRecorder &session);
  bool capture_input(const Event &event);
  bool capture_provider(const data::Sample &sample);
  bool capture_capabilities(std::uint64_t sequence,
                            const backend::CapabilityProfile &profile);
  bool capture_frame(std::uint64_t tick_ms, const DisplayList &frame);
  // Capture one semantic-tree snapshot (avui.semantic/v1) at a display-frame
  // boundary (AVUI-A11Y-004). The document is redacted with the shared
  // key filter before retention; `sequence`/`tick_ms` must mirror the
  // aligned display/clock entry. Returns false when the recording is full.
  bool capture_semantic(std::uint64_t sequence, std::uint64_t tick_ms,
                        const nlohmann::json &document);

  bool truncated() const noexcept { return truncated_; }
  bool redaction_applied() const noexcept { return redaction_applied_; }
  bool finalized() const noexcept { return finalized_; }
  std::uint64_t frames() const noexcept { return frame_count_; }
  std::uint64_t semantic_count() const noexcept { return semantic_count_; }

  // Crash-safe cleanup: the recording can never be finalized after a
  // cancel, and no further capture is accepted. Idempotent.
  void cancel() noexcept;

  // Encode, publish through `writer`, and self-verify the result by an
  // in-memory round trip. Idempotent for the same path; a different path
  // after a successful finalize is a CaptureState error. A failing write
  // is a RecordingIOError and leaves the recorder unfinalized.
  RecordingMetadata finalize(const std::filesystem::path &path,
                             RecordingWriter &writer);
  RecordingMetadata finalize(const std::filesystem::path &path);

  // Closed metadata shape for partial (not yet finalized) recordings.
  RecordingMetadata metadata() const;

private:
  nlohmann::json document_(const std::string *digest) const;
  std::string encoded_bytes() const;
  bool
  append_(const std::vector<std::pair<std::string, nlohmann::json>> &additions);
  nlohmann::json redact_(const nlohmann::json &value);

  bool truncate_();
  nlohmann::json protocol_ = nlohmann::json::object();
  nlohmann::json header_;
  std::map<std::string, std::vector<nlohmann::json>> streams_;
  nlohmann::json reconstruction_ = nullptr; // absent when null
  nlohmann::json last_capabilities_ = nullptr;
  data::Redactor redactor_;
  std::size_t max_bytes_ = kDefaultMaxRecordingBytes;
  std::uint64_t size_bytes_ = 0;
  std::uint64_t frame_count_ = 0;
  std::uint64_t semantic_count_ = 0;
  bool truncated_ = false;
  bool redaction_applied_ = false;
  bool finalized_ = false;
  bool cancelled_ = false;
  std::optional<RecordingMetadata> written_metadata_;
};

// Decode and fully validate one recording payload. Whole-file rejection:
// any malformed, unknown, out-of-order, misaligned, or digest-mismatching
// element rejects the entire recording with a stable structured error
// naming the offending stream.
LoadedRecording decode_recording(std::string_view payload,
                                 std::optional<std::filesystem::path> path);

// Read-bound load. `max_bytes` obeys the same closed domain as the
// recorder's ceiling.
LoadedRecording
load_recording(const std::filesystem::path &path,
               std::size_t max_bytes = kDefaultMaxRecordingBytes);

} // namespace avui::persistence

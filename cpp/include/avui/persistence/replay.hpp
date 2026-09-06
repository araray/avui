// Reconstructed deterministic application replay (AVUI-SER-023,
// AVUI-SER-029, ADR-0003 §§1–6) — the native counterpart of the replay half
// of python/avui/persistence/recording.py (B02-R2).
//
// Reconstructed replay rebuilds the application from the canonical redacted
// normalized `avui.app/v1` document embedded in a `avui.record/v1` recording
// through the ordinary inert declarative pipeline, mounts it on the ordinary
// headless runtime over an owned VirtualClock, feeds the recorded input,
// provider-sample, and clock streams at their recorded positions through
// public runtime paths, and compares each NEWLY PRODUCED display list with
// the recorded display stream. The default posture is the restricted trust
// stance; providers are scripted from the recorded sample stream, so no
// command, process, network, file, channel, or plugin action executes
// (ADR-0003 §5) and persistence/theme watching stay disabled (replay's only
// output is its report).
//
// Stored-frame verification (re-render each recorded frame through the real
// headless backend transaction path) remains a first-class mode: it is the
// `stored` strategy of the ADR-0003 §6 mode selector and the fallback for
// recordings without a usable reconstruction section.
//
// Cross-runtime contract: outcomes, modes, strategies, bounds, metadata
// shapes (`avui.replay-metadata/v1`), and the driver semantics are identical
// with python/avui/persistence/recording.py::replay_recording. The shared
// corpus at tests/recording/ is consumed by both runtimes; implementation-
// specific display differences are declared in
// tests/recording/parity.v1.json, never silently normalized (AVUI-TEST-035).
//
// Errors ride the recording module's structured-error pattern: stable
// RecordingError codes with bounded messages that never echo hostile input.
// The module catches nothing across its public boundary except the
// reconstruction failures it converts into the defined
// `reconstruction-unavailable` outcome; it performs no ambient execution and
// touches no terminal.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

#include <avui/config/validation.hpp>
#include <avui/data/registry.hpp>
#include <avui/persistence/recording.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::backend {
class HeadlessBackend;
}
namespace avui::config {
class DeclarativeRuntimeHost;
}

namespace avui::persistence {

inline constexpr std::string_view kReplayMetadataSchema =
    "avui.replay-metadata/v1";
// The embedded schema identifier this reader reconstructs (ADR-0003 §2); a
// recording embedding anything else is `reconstruction-unavailable` under
// `reconstruct` and falls back to stored-frame under `auto`.
inline constexpr std::string_view kReconstructionSupportedSchema =
    "avui.app/v1";

// Mode selector (ADR-0003 §6): auto reconstructs when the recording carries
// a usable reconstruction section and the reader supports its embedded
// schema, else falls back to stored-frame; stored never reconstructs;
// reconstruct requires reconstruction (a recording that cannot support it is
// a content failure, not a silent fallback).
enum class ReplayMode : std::uint8_t { Auto, Stored, Reconstruct };

const char *to_string(ReplayMode mode) noexcept;
// Throws std::invalid_argument for anything outside the closed mode set.
ReplayMode replay_mode_from_string(std::string_view mode);

// Stable replay outcome codes (ADR-0003 §6 failure table).
namespace replay_outcome {
inline constexpr std::string_view kVerified = "verified";
inline constexpr std::string_view kDiverged = "diverged";
inline constexpr std::string_view kVerifiedStored = "verified-stored";
inline constexpr std::string_view kDivergedStored = "diverged-stored";
inline constexpr std::string_view kReconstructionUnavailable =
    "reconstruction-unavailable";
inline constexpr std::string_view kInvalidRecording = "invalid-recording";
inline constexpr std::string_view kNoFrames = "no-frames";
} // namespace replay_outcome

// Closed result of one verification replay. `to_json()` emits the exact
// closed `avui.replay-metadata/v1` shape of Python ReplayResult.to_json().
struct ReplayResult {
  bool ok = false;
  std::uint64_t frames_verified = 0;
  std::optional<std::uint64_t> first_divergent_frame;
  std::optional<std::string> reason;
  bool truncated = false;
  std::string outcome = std::string(replay_outcome::kDivergedStored);
  std::string mode = "verification";
  std::string strategy = "stored";
  bool reconstructable = false;
  bool redacted = false;
  bool determinism_wall_clock_observed = false;
  // The decoded recording's `avui.record-metadata/v1` metadata, enriched
  // with the ADR-0003 §7 additive record fields (`reconstructable`,
  // `reconstruction_redacted`) exactly as the Python codec emits them.
  nlohmann::json recording_metadata = nlohmann::json::object();

  nlohmann::json to_json() const;
};

// Bounded release queue feeding one scripted replay provider. The driver
// releases recorded samples into the gate for their provider; the provider's
// poll re-delivers them through the ordinary ProviderManager fanout.
class ReplaySampleGate {
public:
  void release(const data::Sample &sample);
  std::optional<data::Sample> take();
  std::size_t size() const noexcept { return pending_.size(); }

private:
  std::deque<data::Sample> pending_;
};

// Everything an injected replay construction hook needs to build a runtime.
struct ReplayBlueprint {
  config::ConstructionPlan plan;
  Size frame_size{80, 24};
  std::size_t max_frames = 1024;
  bool force_ascii = false;
  std::map<std::string, std::shared_ptr<ReplaySampleGate>> sample_gates;
  std::optional<backend::CapabilityProfile> capability_profile;
};

// The driving surface the replay engine needs from a constructed runtime.
class ReplayRuntime {
public:
  virtual ~ReplayRuntime() = default;
  ReplayRuntime() = default;
  ReplayRuntime(const ReplayRuntime &) = delete;
  ReplayRuntime &operator=(const ReplayRuntime &) = delete;

  virtual Clock &clock() = 0;
  // The driver's fake-clock surface: virtual time advances exactly to the
  // recorded tick values, never beyond and never on wall time (ADR-0003 §5).
  virtual std::int64_t clock_now_ms() const = 0;
  virtual void clock_set_ms(std::int64_t now_ms) = 0;
  virtual void start() = 0;
  // Ordered, idempotent shutdown: the host stops, the backend shuts down,
  // and every provider is torn down. The object stays inspectable after
  // close() (teardown-ownership tests assert on its state).
  virtual void close() = 0;
  // Drains bounded session cycles while the application is RUNNING and work
  // is happening. Returns true when the last cycle did work.
  virtual bool run_cycles(std::size_t limit) = 0;
  virtual void deliver_input(const Event &event) = 0;
  virtual void release_sample(const data::Sample &sample) = 0;
  // Newly produced committed frames (backend snapshots with the session's
  // application-name title normalized out, mirroring the recorded stream).
  virtual std::vector<DisplayList> committed_frames() = 0;
};

// Shared ownership: the engine closes (never destroys) the runtime on every
// path; callers may keep the constructed runtime alive for inspection.
using ReplayRuntimeFactory =
    std::function<std::shared_ptr<ReplayRuntime>(const ReplayBlueprint &)>;

// The default construction hook: the ordinary DeclarativeRuntimeHost over a
// HeadlessBackend sized/profiled from the recording, an owned VirtualClock,
// and a replay-local copy of the core provider registry in which every
// declared provider type is replaced by a scripted PULL provider feeding
// from the recorded sample gates. Providers therefore never execute their
// real acquisition logic; their contributions come from the recorded stream.
class DeclarativeReplayRuntime final : public ReplayRuntime {
public:
  explicit DeclarativeReplayRuntime(ReplayBlueprint blueprint);
  ~DeclarativeReplayRuntime() override;

  DeclarativeReplayRuntime(const DeclarativeReplayRuntime &) = delete;
  DeclarativeReplayRuntime &
  operator=(const DeclarativeReplayRuntime &) = delete;

  Clock &clock() override { return clock_; }
  std::int64_t clock_now_ms() const override;
  void clock_set_ms(std::int64_t now_ms) override;
  void start() override;
  void close() override;
  bool run_cycles(std::size_t limit) override;
  void deliver_input(const Event &event) override;
  void release_sample(const data::Sample &sample) override;
  std::vector<DisplayList> committed_frames() override;

  // Teardown/ownership inspection (the ordinary host and backend this
  // runtime composes; both remain valid after close()).
  config::DeclarativeRuntimeHost &host();
  backend::HeadlessBackend &backend();
  VirtualClock &virtual_clock() { return clock_; }

private:
  void build_registry_();

  VirtualClock clock_;
  std::shared_ptr<ReplayBlueprint> blueprint_;
  data::ProviderRegistry registry_;
  std::unique_ptr<backend::HeadlessBackend> backend_;
  std::unique_ptr<config::DeclarativeRuntimeHost> host_;
  std::optional<std::string> session_title_;
  bool started_ = false;
  bool closed_ = false;
};

std::shared_ptr<ReplayRuntime>
make_declarative_replay_runtime(const ReplayBlueprint &blueprint);

// Explicit injected construction hooks for one replay invocation. The
// default security posture is the restricted trust stance / restricted
// profile (AVUI-CFG-026; ADR-0003 §6) — an explicit SecurityValidationOptions
// is the attributable elevation hook for a future `--trust` grant.
struct ReplayConstruction {
  std::optional<config::SecurityValidationOptions> security_options;
  bool force_ascii = false;
  ReplayRuntimeFactory runtime_factory;
};

// Shared driver bounds (identical with the Python replay engine).
inline constexpr std::size_t kMaxQuietCycles = 64;
inline constexpr std::size_t kMaxDriverIterations = 4096;
inline constexpr std::size_t kMaxDiffText = 160;
inline constexpr std::size_t kMaxReasonText = 512;

// Verify a recording (AVUI-SER-023). Reconstruction rebuilds the embedded
// application through the ordinary inert pipeline and compares newly
// produced frames; recordings without a usable reconstruction section fall
// back to stored-frame verification under `auto` and are a content failure
// under `reconstruct`. Malformed recordings are rejected earlier, at
// decode_recording/load_recording, with the whole-file structured error.
ReplayResult replay_recording(const LoadedRecording &recording,
                              ReplayMode mode = ReplayMode::Auto,
                              const ReplayConstruction &construction = {});

// Scripted scrub of stored frames through the real headless backend
// transaction path — no terminal acquisition (ADR-0003 §6 interactive-replay
// primitives; the live-terminal scrub is the CLI adapter's surface).
class RecordingScrubber {
public:
  explicit RecordingScrubber(LoadedRecording recording);

  std::size_t size() const noexcept { return recording_.display.size(); }
  // Throws std::out_of_range for an index outside the recording.
  const DisplayList &frame(std::size_t index);
  std::string plain_text(std::size_t index);
  void close();

private:
  LoadedRecording recording_;
  std::map<std::size_t, DisplayList> rendered_;
};

} // namespace avui::persistence

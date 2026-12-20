// Reconstructed deterministic application replay (AVUI-SER-023, ADR-0003
// §§1–6). See avui/persistence/replay.hpp for the module contract.
#include <avui/persistence/replay.hpp>

#include <algorithm>
#include <cctype>
#include <limits>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/schema.hpp>
#include <avui/config/source.hpp>
#include <avui/data/provider.hpp>
#include <avui/data/registry.hpp>
#include <avui/render/canvas.hpp>

namespace avui::persistence {
namespace {

using config::ConstructionPlan;
using config::SecurityValidationOptions;
using config::SourceDocument;
using config::SourceResult;

constexpr std::size_t kDiagnosticDetailLimit = 200;
constexpr std::size_t kDiagnosticDetailCount = 3;
constexpr std::size_t kShutdownDrainCycles = 4096;

std::string bounded_text(const std::string &text, std::size_t limit) {
  if (text.size() <= limit) {
    return text;
  }
  return text.substr(0, limit - 1) + "\u2026";
}

std::string bounded_json(const nlohmann::json &value, std::size_t limit) {
  try {
    return bounded_text(value.dump(), limit);
  } catch (const std::exception &) {
    return bounded_text("<unserializable>", limit);
  }
}

bool is_error(const config::Diagnostic &diagnostic) {
  return diagnostic.severity == config::DiagnosticSeverity::Error;
}

// Bounded, sanitized loader diagnostics: at most three messages, each
// bounded, never a raw exception text (structured-failure invariant).
std::string bounded_diagnostics(const std::vector<config::Diagnostic> &items) {
  std::string joined;
  std::size_t used = 0;
  for (const config::Diagnostic &item : items) {
    if (item.message.empty()) {
      continue;
    }
    if (used == kDiagnosticDetailCount) {
      break;
    }
    if (!joined.empty()) {
      joined += "; ";
    }
    joined += bounded_text(item.message, kDiagnosticDetailLimit);
    ++used;
  }
  return joined;
}

bool header_wall_clock_observed(const nlohmann::json &header) {
  if (!header.is_object()) {
    return false;
  }
  const auto determinism = header.find("determinism");
  if (determinism == header.end() || !determinism->is_object()) {
    return false;
  }
  const auto observed = determinism->find("wall_clock_observed");
  return observed != determinism->end() && observed->is_boolean() &&
         observed->get<bool>();
}

// The ADR-0003 §7 additive record-metadata fields, computed from the decoded
// reconstruction section exactly as the Python codec does.
nlohmann::json enriched_recording_metadata(const LoadedRecording &recording) {
  nlohmann::json metadata = recording.metadata().to_json();
  const bool reconstructable = recording.reconstruction.has_value() &&
                               recording.reconstruction->kind ==
                                   ReconstructionSection::Kind::Declarative;
  metadata["reconstructable"] = reconstructable;
  metadata["reconstruction_redacted"] = recording.reconstruction.has_value() &&
                                        recording.reconstruction->redacted;
  return metadata;
}

// Frame content comparison domain: the full display-list JSON minus the
// replay host's own sequence numbering (`seq`, `epoch`).
nlohmann::json frame_content(const DisplayList &frame) {
  nlohmann::json content = frame.to_json();
  content.erase("seq");
  content.erase("epoch");
  return content;
}

std::string bounded_frame_diff(const DisplayList &expected,
                               const DisplayList &actual) {
  const nlohmann::json left = frame_content(expected);
  const nlohmann::json right = frame_content(actual);
  for (auto it = left.begin(); it != left.end(); ++it) {
    const auto other = right.find(it.key());
    const nlohmann::json &left_value = it.value();
    const nlohmann::json right_value =
        other == right.end() ? nlohmann::json(nullptr) : *other;
    if (left_value == right_value) {
      continue;
    }
    if (it.key() == "ops" && left_value.is_array() && right_value.is_array()) {
      for (std::size_t index = 0;
           index < std::min(left_value.size(), right_value.size()); ++index) {
        if (left_value[index] != right_value[index]) {
          return "ops[" + std::to_string(index) + "] differs: recorded " +
                 bounded_json(left_value[index], kMaxDiffText) + "; replayed " +
                 bounded_json(right_value[index], kMaxDiffText);
        }
      }
      return "op count differs: recorded " + std::to_string(left_value.size()) +
             "; replayed " + std::to_string(right_value.size());
    }
    return it.key() + " differs: recorded " +
           bounded_json(left_value, kMaxDiffText) + "; replayed " +
           bounded_json(right_value, kMaxDiffText);
  }
  for (auto it = right.begin(); it != right.end(); ++it) {
    if (left.find(it.key()) == left.end()) {
      return it.key() + " differs: recorded null; replayed " +
             bounded_json(it.value(), kMaxDiffText);
    }
  }
  return "frame content differs";
}

std::string bounded_reason(const std::string &text) {
  return bounded_text(text, kMaxReasonText);
}

ReplayResult base_result(const LoadedRecording &recording,
                         std::string_view outcome, std::string_view strategy,
                         bool reconstructable) {
  ReplayResult result;
  result.truncated = recording.truncated;
  result.outcome = std::string(outcome);
  result.mode = "verification";
  result.strategy = std::string(strategy);
  result.reconstructable = reconstructable;
  result.redacted = recording.redaction_applied;
  result.determinism_wall_clock_observed =
      header_wall_clock_observed(recording.header);
  result.recording_metadata = enriched_recording_metadata(recording);
  return result;
}

// Stored-frame verification (ADR-0003 §1): re-render each recorded frame
// through the real headless backend transaction path and compare it with its
// stored snapshot. This verifies storage fidelity, never reconstruction.
DisplayList apply_stored_frame(const DisplayList &frame) {
  backend::HeadlessBackend backend({frame.size, "1.0", 1});
  backend.initialize();
  try {
    backend.begin_transaction();
    backend.clear_region(Rect{Point{0, 0}, frame.size}, Style{});
    for (const Op &operation : frame.ops) {
      if (const auto *run = std::get_if<RunOp>(&operation)) {
        backend.write_run(run->at, run->style, run->cells);
      } else if (const auto *clear = std::get_if<ClearOp>(&operation)) {
        backend.clear_region(clear->rect, clear->style);
      }
    }
    if (frame.cursor.has_value()) {
      backend.set_cursor(*frame.cursor);
    } else {
      backend.hide_cursor();
    }
    if (frame.title.has_value()) {
      backend.set_title(*frame.title);
    }
    if (!backend.commit()) {
      throw RecordingError(RecordingErrorCode::Malformed,
                           "headless replay commit was rejected");
    }
    DisplayList actual = backend.snapshot();
    actual.seq = frame.seq;
    actual.epoch = frame.epoch;
    actual.cursor = frame.cursor;
    return actual;
  } catch (...) {
    backend.shutdown();
    throw;
  }
}

ReplayResult stored_verification(const LoadedRecording &recording,
                                 bool reconstructable) {
  if (recording.display.empty()) {
    ReplayResult result = base_result(recording, replay_outcome::kNoFrames,
                                      "stored", reconstructable);
    result.ok = false;
    result.frames_verified = 0;
    result.reason = "recording contains no display frames";
    return result;
  }
  for (std::size_t index = 0; index < recording.display.size(); ++index) {
    DisplayList actual;
    try {
      actual = apply_stored_frame(recording.display[index]);
    } catch (const std::exception &error) {
      ReplayResult result =
          base_result(recording, replay_outcome::kDivergedStored, "stored",
                      reconstructable);
      result.ok = false;
      result.frames_verified = index;
      result.first_divergent_frame = index;
      result.reason = bounded_reason(error.what());
      return result;
    }
    if (actual.serialize() != recording.display[index].serialize()) {
      ReplayResult result =
          base_result(recording, replay_outcome::kDivergedStored, "stored",
                      reconstructable);
      result.ok = false;
      result.frames_verified = index;
      result.first_divergent_frame = index;
      result.reason = "replayed display list diverged from the recorded frame";
      return result;
    }
  }
  ReplayResult result = base_result(recording, replay_outcome::kVerifiedStored,
                                    "stored", reconstructable);
  result.ok = true;
  result.frames_verified = recording.display.size();
  return result;
}

std::optional<std::string>
provider_id_from_address(const std::string &address) {
  static const std::string marker = "/provider/";
  const std::size_t index = address.rfind(marker);
  if (index == std::string::npos) {
    return std::nullopt;
  }
  const std::string encoded = address.substr(index + marker.size());
  // Percent-decode the avui:// address segment (mirrors the Python driver).
  std::string decoded;
  for (std::size_t i = 0; i < encoded.size(); ++i) {
    if (encoded[i] == '%' && i + 2 < encoded.size() &&
        std::isxdigit(static_cast<unsigned char>(encoded[i + 1])) != 0 &&
        std::isxdigit(static_cast<unsigned char>(encoded[i + 2])) != 0) {
      const std::string hex = encoded.substr(i + 1, 2);
      decoded += static_cast<char>(std::stoi(hex, nullptr, 16));
      i += 2;
      continue;
    }
    decoded += encoded[i];
  }
  return decoded;
}

// PULL provider that re-delivers recorded samples through the ordinary
// ProviderManager fanout. Every declared provider type in a replay is
// replaced by this provider, so no command, process, file, network, channel,
// or plugin acquisition can ever execute its real logic (ADR-0003 §5).
class ScriptedReplayProvider final : public data::Provider {
public:
  ScriptedReplayProvider(data::ProviderConfig config,
                         std::shared_ptr<ReplaySampleGate> gate)
      : data::Provider(config), gate_(std::move(gate)) {}

  data::PollResult poll() override {
    const std::optional<data::Sample> sample = gate_->take();
    if (!sample.has_value()) {
      data::PollResult result;
      result.no_sample = true;
      return result;
    }
    if (sample->quality == data::SampleQuality::Error) {
      return data::PollResult::failure("recorded provider sample failed");
    }
    data::PollResult result;
    result.ok = true;
    result.value = sample->value;
    result.degraded = sample->quality == data::SampleQuality::Degraded;
    result.metadata = sample->metadata;
    return result;
  }

private:
  std::shared_ptr<ReplaySampleGate> gate_;
};

// Runs Table 8.8 stages 1-10 over the embedded document in memory. Any
// failing stage becomes the bounded `reconstruction is unavailable: …`
// RecordingError; reconstruction never reaches past the restricted posture.
ConstructionPlan load_embedded_application(
    const nlohmann::json &document,
    const std::optional<SecurityValidationOptions> &security_options) {
  std::string text;
  try {
    text = document.dump();
  } catch (const std::exception &) {
    throw RecordingError(RecordingErrorCode::Malformed,
                         "reconstruction document is not exact JSON");
  }
  SecurityValidationOptions options;
  options.trust = config::TrustStance::Restricted;
  options.profile_override = "restricted";
  if (security_options.has_value()) {
    options = *security_options;
  }

  std::vector<config::Diagnostic> diagnostics;
  std::optional<SourceDocument> current;
  {
    SourceResult parsed = config::parse_app_source(text, "<avui-recording>");
    diagnostics.insert(diagnostics.end(), parsed.diagnostics.begin(),
                       parsed.diagnostics.end());
    current = std::move(parsed.document);
  }
  auto advance = [&](SourceResult stage) {
    diagnostics.insert(diagnostics.end(), stage.diagnostics.begin(),
                       stage.diagnostics.end());
    current = std::move(stage.document);
  };
  if (current.has_value()) {
    advance(config::validate_app_structure(std::move(*current)));
  }
  if (current.has_value()) {
    advance(config::validate_app_registry(std::move(*current)));
  }
  if (current.has_value()) {
    advance(config::validate_app_references(std::move(*current)));
  }
  if (current.has_value()) {
    advance(config::validate_app_semantics(std::move(*current)));
  }
  if (current.has_value()) {
    advance(config::validate_app_security(std::move(*current), options));
  }
  const bool failed =
      !current.has_value() ||
      std::any_of(diagnostics.begin(), diagnostics.end(), is_error);
  if (failed) {
    const std::string detail = bounded_diagnostics(diagnostics);
    throw RecordingError(RecordingErrorCode::Malformed,
                         "reconstruction is unavailable: " +
                             (detail.empty()
                                  ? std::string("document failed validation")
                                  : detail));
  }

  config::ConstructionResult built =
      config::build_app_construction_plan(std::move(*current));
  diagnostics.insert(diagnostics.end(), built.source.diagnostics.begin(),
                     built.source.diagnostics.end());
  if (!built.plan.has_value() || !built.source.document.has_value() ||
      built.has_errors()) {
    const std::string detail = bounded_diagnostics(diagnostics);
    throw RecordingError(RecordingErrorCode::Malformed,
                         "reconstruction is unavailable: " +
                             (detail.empty()
                                  ? std::string("document failed construction")
                                  : detail));
  }
  return std::move(*built.plan);
}

// --- Replay driver ----------------------------------------------------------

struct TimelineEntry {
  std::int64_t timestamp_ms = 0;
  int priority = 0; // input 0, provider 1 (deterministic tiebreak)
  bool is_input = true;
  Event event;
  data::Sample sample;
};

std::deque<TimelineEntry> replay_timeline(const LoadedRecording &recording,
                                          std::int64_t horizon_ms) {
  std::vector<TimelineEntry> entries;
  entries.reserve(recording.inputs.size() + recording.providers.size());
  for (const Event &event : recording.inputs) {
    TimelineEntry entry;
    entry.timestamp_ms = event.ts_ms;
    entry.priority = 0;
    entry.is_input = true;
    entry.event = event;
    entries.push_back(std::move(entry));
  }
  for (const data::Sample &sample : recording.providers) {
    if (sample.timestamp_ms <= horizon_ms) {
      // Pre-released into its gate before startup; see sample_gates().
      continue;
    }
    TimelineEntry entry;
    entry.timestamp_ms = sample.timestamp_ms;
    entry.priority = 1;
    entry.is_input = false;
    entry.sample = sample;
    entries.push_back(std::move(entry));
  }
  std::stable_sort(entries.begin(), entries.end(),
                   [](const TimelineEntry &left, const TimelineEntry &right) {
                     if (left.timestamp_ms != right.timestamp_ms) {
                       return left.timestamp_ms < right.timestamp_ms;
                     }
                     return left.priority < right.priority;
                   });
  return std::deque<TimelineEntry>(std::make_move_iterator(entries.begin()),
                                   std::make_move_iterator(entries.end()));
}

std::map<std::string, std::shared_ptr<ReplaySampleGate>>
sample_gates(const LoadedRecording &recording, std::int64_t horizon_ms) {
  std::map<std::string, std::shared_ptr<ReplaySampleGate>> gates;
  for (const data::Sample &sample : recording.providers) {
    const std::optional<std::string> provider_id =
        provider_id_from_address(sample.source_id);
    if (!provider_id.has_value()) {
      continue;
    }
    auto &gate = gates[*provider_id];
    if (!gate) {
      gate = std::make_shared<ReplaySampleGate>();
    }
    if (sample.timestamp_ms <= horizon_ms) {
      gate->release(sample);
    }
  }
  return gates;
}

ReplayResult drive_replay(ReplayRuntime &runtime,
                          const LoadedRecording &recording,
                          std::int64_t horizon) {
  const std::vector<DisplayList> &frames = recording.display;
  const std::vector<DisplayList> harvested_frames(frames.begin(), frames.end());
  std::deque<TimelineEntry> entries = replay_timeline(recording, horizon);
  const std::size_t driver_bound =
      entries.size() + harvested_frames.size() * 4 + 128;
  ReplayResult result =
      base_result(recording, replay_outcome::kDiverged, "reconstructed", true);
  std::size_t consumed = 0;
  std::size_t harvested = 0;
  std::size_t iterations = 0;

  auto diverged = [&](std::string reason) {
    result.ok = false;
    result.frames_verified = consumed;
    result.first_divergent_frame = consumed;
    result.reason = bounded_reason(std::move(reason));
    return result;
  };

  while (consumed < harvested_frames.size()) {
    ++iterations;
    if (iterations > kMaxDriverIterations || iterations > driver_bound) {
      return diverged("replay exceeded its deterministic scheduling bound");
    }
    if (consumed >= recording.clock.size()) {
      return diverged("recording clock stream ended before its display stream");
    }
    const auto tick = static_cast<std::int64_t>(recording.clock[consumed].second);
    const std::optional<std::int64_t> next_entry_ts =
        entries.empty()
            ? std::nullopt
            : std::optional<std::int64_t>(entries.front().timestamp_ms);
    const std::int64_t target =
        next_entry_ts.has_value() ? std::min(tick, *next_entry_ts) : tick;
    if (target > runtime.clock_now_ms()) {
      runtime.clock_set_ms(target);
    }
    int fed = 0;
    while (!entries.empty() &&
           entries.front().timestamp_ms <= runtime.clock_now_ms()) {
      const TimelineEntry entry = std::move(entries.front());
      entries.pop_front();
      ++fed;
      if (entry.is_input) {
        runtime.deliver_input(entry.event);
      } else {
        runtime.release_sample(entry.sample);
      }
    }
    (void)runtime.run_cycles(kMaxQuietCycles);

    const std::vector<DisplayList> produced = runtime.committed_frames();
    for (std::size_t index = harvested; index < produced.size(); ++index) {
      if (consumed >= harvested_frames.size()) {
        break;
      }
      harvested = index + 1;
      const DisplayList &expected = harvested_frames[consumed];
      if (frame_content(expected) != frame_content(produced[index])) {
        result.ok = false;
        result.frames_verified = consumed;
        result.first_divergent_frame = consumed;
        result.reason = bounded_reason(
            "replayed frame " + std::to_string(consumed) +
            " diverges: " + bounded_frame_diff(expected, produced[index]));
        return result;
      }
      ++consumed;
    }
    if (consumed >= harvested_frames.size()) {
      break;
    }
    if (consumed >= recording.clock.size()) {
      return diverged("recording clock stream ended before its display stream");
    }
    const auto next_tick =
        static_cast<std::int64_t>(recording.clock[consumed].second);
    if (fed == 0 && runtime.clock_now_ms() >= next_tick) {
      return diverged("replay produced no frame " + std::to_string(consumed) +
                      " at recorded tick " +
                      std::to_string(next_tick));
    }
  }

  result.ok = true;
  result.outcome = std::string(replay_outcome::kVerified);
  result.frames_verified = harvested_frames.size();
  result.first_divergent_frame = std::nullopt;
  result.reason = std::nullopt;
  return result;
}

} // namespace

// --- ReplaySampleGate / ReplayResult / mode plumbing ------------------------

void ReplaySampleGate::release(const data::Sample &sample) {
  pending_.push_back(sample);
}

std::optional<data::Sample> ReplaySampleGate::take() {
  if (pending_.empty()) {
    return std::nullopt;
  }
  data::Sample sample = pending_.front();
  pending_.pop_front();
  return sample;
}

const char *to_string(ReplayMode mode) noexcept {
  switch (mode) {
  case ReplayMode::Auto:
    return "auto";
  case ReplayMode::Stored:
    return "stored";
  case ReplayMode::Reconstruct:
    return "reconstruct";
  }
  return "auto";
}

ReplayMode replay_mode_from_string(std::string_view mode) {
  if (mode == "auto") {
    return ReplayMode::Auto;
  }
  if (mode == "stored") {
    return ReplayMode::Stored;
  }
  if (mode == "reconstruct") {
    return ReplayMode::Reconstruct;
  }
  throw std::invalid_argument(
      "replay mode must be one of {auto, stored, reconstruct}");
}

nlohmann::json ReplayResult::to_json() const {
  return {{"$schema", std::string(kReplayMetadataSchema)},
          {"ok", ok},
          {"outcome", outcome},
          {"mode", mode},
          {"strategy", strategy},
          {"reconstructable", reconstructable},
          {"redacted", redacted},
          {"determinism_wall_clock_observed", determinism_wall_clock_observed},
          {"frames_verified", frames_verified},
          {"first_divergent_frame",
           first_divergent_frame.has_value()
               ? nlohmann::json(first_divergent_frame.value())
               : nlohmann::json(nullptr)},
          {"reason", reason.has_value() ? nlohmann::json(*reason)
                                        : nlohmann::json(nullptr)},
          {"truncated", truncated},
          {"live_sources_activated", false},
          {"network_accessed", false},
          {"recording", recording_metadata}};
}

// --- Default replay runtime -------------------------------------------------

DeclarativeReplayRuntime::DeclarativeReplayRuntime(ReplayBlueprint blueprint)
    : blueprint_(std::make_shared<ReplayBlueprint>(std::move(blueprint))) {
  // Backend sized from the recorded display list and profiled from the
  // recorded capability entry; the recorded profile's size fields are
  // overwritten with the frame size (scripted sizes win, Table 5.2).
  backend::HeadlessBackend::Config config;
  config.size = blueprint_->frame_size;
  config.max_recorded_frames = blueprint_->max_frames;
  if (blueprint_->capability_profile.has_value()) {
    backend_ = std::make_unique<backend::HeadlessBackend>(
        config, *blueprint_->capability_profile);
  } else {
    backend_ = std::make_unique<backend::HeadlessBackend>(config);
  }
  build_registry_();

  config::RuntimeHostConfig host_config;
  host_config.activate_providers = true;
  host_config.force_ascii = blueprint_->force_ascii;
  host_config.persistence_enabled = false;
  host_config.watch_theme = false;
  host_config.providers.registry = &registry_;
  const nlohmann::json &plan = blueprint_->plan.value;
  if (plan.is_object() && plan.contains("application") &&
      plan["application"].is_object() && plan["application"].contains("name") &&
      plan["application"]["name"].is_string()) {
    session_title_ = plan["application"]["name"].get<std::string>();
  }
  host_ = std::make_unique<config::DeclarativeRuntimeHost>(
      blueprint_->plan, *backend_, clock_, host_config);
}

DeclarativeReplayRuntime::~DeclarativeReplayRuntime() { close(); }

void DeclarativeReplayRuntime::build_registry_() {
  registry_ = data::make_core_provider_registry();
  for (const std::string &name : registry_.names()) {
    data::ProviderRegistration registration = *registry_.lookup(name);
    registration.mode = data::ProviderMode::Pull;
    registration.origin = "avui:replay";
    registration.factory = [this](data::ProviderConfig config,
                                  const nlohmann::json & /*type_config*/,
                                  data::ProviderFactoryServices /*services*/) {
      config.mode = data::ProviderMode::Pull;
      const auto gate = blueprint_->sample_gates.find(config.id);
      if (gate != blueprint_->sample_gates.end()) {
        return std::unique_ptr<data::Provider>(
            std::make_unique<ScriptedReplayProvider>(config, gate->second));
      }
      return std::unique_ptr<data::Provider>(
          std::make_unique<ScriptedReplayProvider>(
              config, std::make_shared<ReplaySampleGate>()));
    };
    registration.override_existing = true;
    registry_.add(std::move(registration));
  }
}

std::int64_t DeclarativeReplayRuntime::clock_now_ms() const {
  return clock_.now_ms();
}

void DeclarativeReplayRuntime::clock_set_ms(std::int64_t now_ms) {
  clock_.set_ms(now_ms);
}

void DeclarativeReplayRuntime::start() {
  if (closed_) {
    throw RecordingError(RecordingErrorCode::CaptureState,
                         "replay runtime was already closed");
  }
  host_->start();
  started_ = true;
}

void DeclarativeReplayRuntime::close() {
  if (closed_ || !host_) {
    return;
  }
  closed_ = true;
  if (!started_) {
    return;
  }
  if (host_->application().state() != AppState::TERMINATED) {
    (void)host_->request_shutdown("replay complete");
    for (std::size_t cycle = 0;
         cycle < kShutdownDrainCycles &&
         host_->application().state() != AppState::TERMINATED;
         ++cycle) {
      (void)host_->run_cycle();
    }
  }
  // Teardown ownership (ADR-0003 §5): replay leaves no live owners. The
  // provider graph is stopped explicitly (every provider reaches STOPPED and
  // the graph reports not-started), mirroring the Python host's close()
  // path; the host destructor completes the ordered remaining teardown
  // (including the manager's diagnostic-liveness flip) idempotently.
  host_->providers().stop();
}

bool DeclarativeReplayRuntime::run_cycles(std::size_t limit) {
  bool worked = false;
  for (std::size_t cycle = 0; cycle < limit; ++cycle) {
    if (host_->application().state() != AppState::RUNNING) {
      break;
    }
    const RuntimeCycle result = host_->run_cycle();
    if (!result.did_work()) {
      break;
    }
    worked = true;
  }
  return worked;
}

void DeclarativeReplayRuntime::deliver_input(const Event &event) {
  if (event.type == "view.resized" && event.payload.is_object()) {
    const auto new_size = event.payload.find("new");
    if (new_size != event.payload.end() && new_size->is_object()) {
      const auto width = new_size->find("width");
      const auto height = new_size->find("height");
      if (width != new_size->end() && height != new_size->end() &&
          width->is_number_integer() && height->is_number_integer()) {
        backend_->resize(
            Size(width->get<std::int32_t>(), height->get<std::int32_t>()));
      }
    }
  }
  backend_->push_event(event);
}

void DeclarativeReplayRuntime::release_sample(const data::Sample &sample) {
  const std::optional<std::string> provider_id =
      provider_id_from_address(sample.source_id);
  if (!provider_id.has_value()) {
    return;
  }
  const auto gate = blueprint_->sample_gates.find(*provider_id);
  if (gate == blueprint_->sample_gates.end()) {
    return;
  }
  gate->second->release(sample);
  data::Provider *provider = host_->providers().manager().lookup(*provider_id);
  if (provider != nullptr) {
    (void)provider->request_refresh();
  }
}

std::vector<DisplayList> DeclarativeReplayRuntime::committed_frames() {
  // New frames, mirroring the recorded display-stream shape: the recorded
  // stream carries the frame pipeline's display lists, which do not include
  // the session-level terminal title the host sets from the application
  // name; backend snapshots do. The session-injected title is normalized out
  // so both sides describe the same artifact.
  std::vector<DisplayList> frames;
  frames.reserve(backend_->recorded_frames().size());
  for (const DisplayList &frame : backend_->recorded_frames()) {
    DisplayList copy = frame;
    if (session_title_.has_value() && copy.title.has_value() &&
        *copy.title == *session_title_) {
      copy.title = std::nullopt;
    }
    frames.push_back(std::move(copy));
  }
  return frames;
}

config::DeclarativeRuntimeHost &DeclarativeReplayRuntime::host() {
  return *host_;
}

backend::HeadlessBackend &DeclarativeReplayRuntime::backend() {
  return *backend_;
}

std::shared_ptr<ReplayRuntime>
make_declarative_replay_runtime(const ReplayBlueprint &blueprint) {
  return std::make_shared<DeclarativeReplayRuntime>(blueprint);
}

// --- Verification replay entry point ----------------------------------------

ReplayResult replay_recording(const LoadedRecording &recording, ReplayMode mode,
                              const ReplayConstruction &construction) {
  const bool supported =
      recording.reconstruction.has_value() &&
      recording.reconstruction->kind ==
          ReconstructionSection::Kind::Declarative &&
      recording.reconstruction->schema == kReconstructionSupportedSchema;

  if (mode == ReplayMode::Reconstruct && !supported) {
    const std::string kind =
        recording.reconstruction.has_value()
            ? (recording.reconstruction->kind ==
                       ReconstructionSection::Kind::Declarative
                   ? "declarative"
                   : "none")
            : "absent";
    const std::string schema = recording.reconstruction.has_value() &&
                                       !recording.reconstruction->schema.empty()
                                   ? recording.reconstruction->schema
                                   : "unknown";
    ReplayResult result =
        base_result(recording, replay_outcome::kReconstructionUnavailable,
                    "reconstructed", false);
    result.ok = false;
    result.frames_verified = 0;
    result.reason = bounded_reason(
        "recording cannot support reconstruction (kind: " + kind +
        "; embedded schema: " + schema + ")");
    return result;
  }
  if (mode == ReplayMode::Stored || (mode == ReplayMode::Auto && !supported)) {
    return stored_verification(recording, supported);
  }

  if (recording.display.empty()) {
    ReplayResult result = base_result(recording, replay_outcome::kNoFrames,
                                      "reconstructed", supported);
    result.ok = false;
    result.frames_verified = 0;
    result.reason = "recording contains no display frames";
    return result;
  }

  try {
    // Stored frames support the full unsigned wire domain. Reconstruction
    // schedules every tick on a signed millisecond clock. Check the entire
    // stream before creating a runtime or converting the initial horizon.
    for (const auto &entry : recording.clock) {
      if (entry.second > static_cast<std::uint64_t>(
                             std::numeric_limits<std::int64_t>::max())) {
        throw RecordingError(RecordingErrorCode::Malformed,
                             "recording tick exceeds the native replay clock range");
      }
    }
    const ReconstructionSection &reconstruction = *recording.reconstruction;
    const ConstructionPlan plan = load_embedded_application(
        reconstruction.document, construction.security_options);

    ReplayBlueprint blueprint;
    blueprint.plan = plan;
    blueprint.frame_size = recording.display.empty()
                               ? Size{80, 24}
                               : recording.display.front().size;
    blueprint.max_frames = recording.display.size() + 8;
    blueprint.force_ascii = construction.force_ascii;
    const auto horizon = recording.clock.empty()
                             ? 0
                             : static_cast<std::int64_t>(recording.clock.front().second);
    blueprint.sample_gates = sample_gates(recording, horizon);
    if (!recording.capabilities.empty()) {
      blueprint.capability_profile = recording.capabilities.front().second;
    }

    ReplayRuntimeFactory factory = construction.runtime_factory;
    if (!factory) {
      factory = make_declarative_replay_runtime;
    }
    std::shared_ptr<ReplayRuntime> runtime = factory(blueprint);
    try {
      runtime->start();
      ReplayResult result = drive_replay(*runtime, recording, horizon);
      runtime->close();
      return result;
    } catch (...) {
      runtime->close();
      throw;
    }
  } catch (const RecordingError &error) {
    ReplayResult result =
        base_result(recording, replay_outcome::kReconstructionUnavailable,
                    "reconstructed", supported);
    result.ok = false;
    result.frames_verified = 0;
    result.reason = bounded_reason(error.what());
    return result;
  }
}

// --- Scripted scrub ---------------------------------------------------------

RecordingScrubber::RecordingScrubber(LoadedRecording recording)
    : recording_(std::move(recording)) {}

const DisplayList &RecordingScrubber::frame(std::size_t index) {
  const auto cached = rendered_.find(index);
  if (cached != rendered_.end()) {
    return cached->second;
  }
  if (index >= recording_.display.size()) {
    throw std::out_of_range("scrub frame index is outside the recording");
  }
  rendered_.emplace(index, apply_stored_frame(recording_.display[index]));
  return rendered_.at(index);
}

std::string RecordingScrubber::plain_text(std::size_t index) {
  const DisplayList &frame = this->frame(index);
  Canvas canvas(frame.size);
  for (const Op &operation : frame.ops) {
    if (const auto *run = std::get_if<RunOp>(&operation)) {
      for (std::size_t offset = 0; offset < run->cells.size(); ++offset) {
        const Cell &cell = run->cells[offset];
        if (cell.continuation) {
          continue;
        }
        const Point point{run->at.x + static_cast<std::int32_t>(offset),
                          run->at.y};
        if (canvas.in_bounds(point)) {
          canvas.set_cell(point, cell);
        }
      }
    }
  }
  std::string text;
  for (std::int32_t y = 0; y < frame.size.height; ++y) {
    std::string line;
    for (std::int32_t x = 0; x < frame.size.width; ++x) {
      const Cell &cell = canvas.cell(Point{x, y});
      if (cell.continuation) {
        continue;
      }
      line += cell.grapheme;
    }
    // Trim trailing spaces on every row (Python's line.rstrip(" ")).
    while (!line.empty() && line.back() == ' ') {
      line.pop_back();
    }
    if (y > 0) {
      text += "\n";
    }
    text += line;
  }
  return text;
}

void RecordingScrubber::close() { rendered_.clear(); }

} // namespace avui::persistence

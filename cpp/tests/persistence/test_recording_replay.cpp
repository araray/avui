// Reconstructed deterministic application replay tests (AVUI-SER-023,
// AVUI-SER-029, ADR-0003 §§1–6) — native parity with the B02-R2 Python
// replay engine (python/tests/test_persistence_replay.py) and with the
// shared record corpus at tests/recording/ via
// tests/recording/parity.v1.json.
//
// This file is registered in the avui_tests suite (cpp/tests/
// CMakeLists.txt); run its cases through the built suite, e.g.:
//   build/cpp/avui_tests --gtest_filter='Replay*'
#include <avui/persistence/replay.hpp>

#include <gtest/gtest.h>

#ifndef AVUI_RECORDING_DATA_DIR
#define AVUI_RECORDING_DATA_DIR "../../tests/recording"
#endif

#include <atomic>
#include <chrono>
#include <cstdio>
#include <fstream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/validation.hpp>
#include <avui/data/command.hpp>

namespace {

using namespace avui;
using avui::data::Sample;
using avui::persistence::ApplicationRecorder;
using avui::persistence::DeclarativeReplayRuntime;
using avui::persistence::decode_recording;
using avui::persistence::load_recording;
using avui::persistence::LoadedRecording;
using avui::persistence::ReconstructionSection;
using avui::persistence::ReconstructionSpec;
using avui::persistence::recording_configuration_digest;
using avui::persistence::RecordingError;
using avui::persistence::RecordingErrorCode;
using avui::persistence::RecordingOptions;
using avui::persistence::RecordingScrubber;
using avui::persistence::replay_recording;
using avui::persistence::ReplayBlueprint;
using avui::persistence::ReplayConstruction;
using avui::persistence::ReplayMode;
using avui::persistence::ReplayResult;
using avui::persistence::ReplaySampleGate;

constexpr const char *kProbeApp = R"yaml(
schema: avui.app/v1
application:
  name: Replay Probe
  id: com.example.replay-probe
  profile: core
providers:
  feed:
    type: static
    value: alpha
    stale_after: 3600
bindings:
  - id: feed-status
    source: provider:feed
    target: widget:status.text
commands:
  quit:
    command: command:app.quit
views:
  main:
    focus: entry
    children:
      - type: stack
        id: root
        children:
          - type: label
            id: status
            text: Loading…
          - type: text-input
            id: entry
            placeholder: type here
)yaml";

std::string corpus_path(const std::string &name) {
  return std::string(AVUI_RECORDING_DATA_DIR) + "/" + name;
}

std::string read_file(const std::string &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("missing file: " + path);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return buffer.str();
}

// Rebuilds a recording document with a fresh integrity digest after test
// edits (the digest commits to the canonical bytes minus `integrity`).
std::string resealed(const nlohmann::json &document) {
  nlohmann::json edited = document;
  nlohmann::json integrity = edited["integrity"];
  edited.erase("integrity");
  integrity["digest"] = recording_configuration_digest(edited);
  edited["integrity"] = std::move(integrity);
  return edited.dump() + "\n";
}

Event make_paste(std::uint64_t seq, std::int64_t ts_ms,
                 const std::string &text) {
  Event event;
  event.type = "input.paste";
  event.seq = seq;
  event.ts_ms = ts_ms;
  event.source = "backend:headless";
  event.payload = {{"text", text}};
  event.phase = EventPhase::Target;
  event.handled = false;
  event.default_prevented = false;
  event.trace_id = "";
  event.validate();
  return event;
}

std::filesystem::path unique_temp(const std::string &prefix,
                                  const std::string &suffix) {
  static std::atomic<std::uint64_t> sequence{0};
  return std::filesystem::temp_directory_path() /
         (prefix + "-" + std::to_string(++sequence) + suffix);
}

struct RecordedProbe {
  std::filesystem::path app;
  std::filesystem::path recording;
};

// Records a real headless session of the probe application: ordinary
// pipeline, ordinary provider paths, every captured stream fed into the
// recorder exactly as the (R4-owned) record path will. Inputs are pushed
// through the backend's public queue and captured at emission; frames and
// capabilities are captured through the frame pipeline's observer hook.
RecordedProbe record_probe(
    const std::string &source_text, const std::vector<std::string> &texts,
    std::size_t max_bytes = avui::persistence::kDefaultMaxRecordingBytes,
    config::RuntimeProviderServices services = {}) {
  RecordedProbe probe;
  probe.app = unique_temp("avui-replay-probe", ".yaml");
  probe.recording = unique_temp("avui-replay-probe", ".avui-record.json");
  {
    std::ofstream stream(probe.app, std::ios::binary | std::ios::trunc);
    stream << source_text;
  }
  const config::ConstructionResult loaded =
      config::load_fully_validated_app(probe.app.string());
  if (!loaded.ok() || !loaded.source.document.has_value()) {
    throw std::runtime_error("probe application did not load cleanly");
  }

  RecordingOptions options;
  options.application_id = "com.example.replay-probe";
  options.application_version = "1.0.0";
  options.configuration = loaded.source.document->value;
  options.reconstruction.kind = ReconstructionSpec::Kind::Declarative;
  options.max_bytes = max_bytes;
  ApplicationRecorder recorder(options);

  VirtualClock clock;
  backend::HeadlessBackend backend({{40, 8}, "1.0", 64});
  config::RuntimeHostConfig host_config;
  host_config.activate_providers = true;
  host_config.persistence_enabled = false;
  host_config.watch_theme = false;
  host_config.providers = std::move(services);
  config::DeclarativeRuntimeHost host(*loaded.plan, backend, clock,
                                      host_config);

  host.pipeline().set_frame_observer([&](const DisplayList &frame) {
    const backend::CapabilityProfile *capabilities =
        host.session().capabilities();
    if (capabilities != nullptr) {
      (void)recorder.capture_capabilities(frame.seq, *capabilities);
    }
    (void)recorder.capture_frame(clock.now_ms(), frame);
  });
  for (const std::string &provider_id : host.providers().provider_order()) {
    host.providers().manager().subscribe(
        provider_id, [&recorder](const Sample &sample) {
          (void)recorder.capture_provider(sample);
        });
  }

  host.start();
  std::uint64_t sequence = 0;
  for (const std::string &text : texts) {
    clock.advance_ms(40);
    Event event = make_paste(++sequence, clock.now_ms(), text);
    backend.push_event(event);
    (void)recorder.capture_input(event);
    (void)host.run_cycle();
  }
  (void)host.request_shutdown("record complete");
  while (host.application().state() != AppState::TERMINATED) {
    (void)host.run_cycle();
  }
  recorder.finalize(probe.recording);
  return probe;
}

RecordedProbe record_default_probe(const std::vector<std::string> &texts = {
                                       "x", "y"}) {
  return record_probe(kProbeApp, texts);
}

nlohmann::json load_document(const std::filesystem::path &path) {
  return nlohmann::json::parse(read_file(path.string()));
}

void write_document(const std::filesystem::path &path,
                    const nlohmann::json &document) {
  std::ofstream stream(path, std::ios::binary | std::ios::trunc);
  stream << resealed(document);
}

// Loads a recording, runs one replay mode, and returns the machine result
// fields the parity contract compares.
nlohmann::json machine_result(const LoadedRecording &recording,
                              ReplayMode mode) {
  const ReplayResult result = replay_recording(recording, mode);
  nlohmann::json fields = result.to_json();
  fields.erase("reason"); // bounded but runtime-specific prose
  fields.erase("recording");
  return fields;
}

// --- Reconstructed replay ---------------------------------------------------

TEST(ReplayReconstruction, OutOfRangeTicksRemainReadableInStoredMode) {
  const RecordedProbe probe = record_default_probe();
  LoadedRecording recording = load_recording(probe.recording);
  ASSERT_GT(recording.clock.size(), 1u);
  recording.clock.back().second = std::uint64_t{1} << 63;
  const ReplayResult rejected = replay_recording(recording);
  EXPECT_FALSE(rejected.ok);
  EXPECT_EQ(rejected.outcome, "reconstruction-unavailable");
  EXPECT_EQ(rejected.frames_verified, 0u);
  ASSERT_TRUE(rejected.reason.has_value());
  EXPECT_NE(rejected.reason->find("clock range"), std::string::npos);
  EXPECT_TRUE(replay_recording(recording, ReplayMode::Stored).ok);
}

TEST(ReplayReconstruction,
     DeclarativeRecordingEmbedsDocumentAndReplaysExactly) {
  const RecordedProbe probe = record_default_probe();
  const LoadedRecording recording = load_recording(probe.recording);
  ASSERT_TRUE(recording.reconstruction.has_value());
  EXPECT_EQ(recording.reconstruction->kind,
            ReconstructionSection::Kind::Declarative);
  EXPECT_EQ(recording.reconstruction->schema, "avui.app/v1");
  EXPECT_FALSE(recording.reconstruction->redacted);
  EXPECT_TRUE(recording.reconstruction->document.is_object());
  ASSERT_EQ(recording.display.size(), 3u);

  const ReplayResult result = replay_recording(recording);
  EXPECT_TRUE(result.ok);
  EXPECT_EQ(result.outcome, "verified");
  EXPECT_EQ(result.strategy, "reconstructed");
  EXPECT_EQ(result.mode, "verification");
  EXPECT_EQ(result.frames_verified, 3u);
  EXPECT_FALSE(result.first_divergent_frame.has_value());
  EXPECT_TRUE(result.reconstructable);
  const nlohmann::json metadata = result.to_json();
  EXPECT_FALSE(metadata["live_sources_activated"].get<bool>());
  EXPECT_FALSE(metadata["network_accessed"].get<bool>());
  EXPECT_EQ(metadata["recording"]["reconstructable"], true);
  EXPECT_EQ(metadata["$schema"], "avui.replay-metadata/v1");
}

// The headless CLI capture injects no input: the startup frame, the
// capabilities, and the provider samples alone (with live providers active)
// replay-verify — the direct underpinning of `record` without a
// terminal.
TEST(ReplayReconstruction, StartupOnlyCaptureWithProvidersReplaysVerified) {
  const RecordedProbe probe = record_probe(kProbeApp, {});
  const LoadedRecording recording = load_recording(probe.recording);
  ASSERT_TRUE(recording.reconstruction.has_value());
  EXPECT_EQ(recording.display.size(), 1u);
  EXPECT_TRUE(recording.inputs.empty());
  EXPECT_GE(recording.providers.size(), 1u);
  const ReplayResult result = replay_recording(recording);
  EXPECT_TRUE(result.ok);
  EXPECT_EQ(result.outcome, "verified");
  EXPECT_EQ(result.strategy, "reconstructed");
  EXPECT_EQ(result.frames_verified, 1u);
}

TEST(ReplayReconstruction,
     AlteredStoredFramePassesStoredVerificationButFailsReconstruction) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  nlohmann::json &frame = document["streams"]["display"][2];
  bool replaced = false;
  for (auto &op : frame["ops"]) {
    if (!op.is_object() || op.value("op", "") != "run") {
      continue;
    }
    for (auto &cell : op["cells"]) {
      if (cell.value("g", "") == "x") {
        cell["g"] = "z";
        replaced = true;
        break;
      }
    }
    if (replaced) {
      break;
    }
  }
  ASSERT_TRUE(replaced);
  const std::filesystem::path altered =
      unique_temp("avui-replay-altered", ".json");
  write_document(altered, document);

  const LoadedRecording recording = load_recording(altered);
  const ReplayResult stored = replay_recording(recording, ReplayMode::Stored);
  EXPECT_TRUE(stored.ok);
  EXPECT_EQ(stored.outcome, "verified-stored");

  const ReplayResult result = replay_recording(recording);
  EXPECT_FALSE(result.ok);
  EXPECT_EQ(result.outcome, "diverged");
  ASSERT_TRUE(result.first_divergent_frame.has_value());
  EXPECT_EQ(result.frames_verified, *result.first_divergent_frame);
  ASSERT_TRUE(result.reason.has_value());
  EXPECT_LE(result.reason->size(), 512u);
}

TEST(ReplayReconstruction, ReboundEmbeddedDocumentDivergesUnderReconstruction) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  document["reconstruction"]["document"]["views"]["main"]["children"][0]
          ["children"][1]["placeholder"] = "tampered";
  document["header"]["configuration_digest"] =
      recording_configuration_digest(document["reconstruction"]["document"]);
  const std::filesystem::path altered =
      unique_temp("avui-replay-rebound", ".json");
  write_document(altered, document);

  const LoadedRecording recording = load_recording(altered);
  EXPECT_TRUE(recording.reconstruction.has_value());
  const ReplayResult result = replay_recording(recording);
  EXPECT_FALSE(result.ok);
  EXPECT_EQ(result.outcome, "diverged");
  EXPECT_TRUE(result.first_divergent_frame.has_value());

  const ReplayResult stored = replay_recording(recording, ReplayMode::Stored);
  EXPECT_TRUE(stored.ok);
}

TEST(ReplayReconstruction, TamperedEmbeddedDocumentIsRejectedAtDecode) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  document["reconstruction"]["document"]["schema"] = "avui.app/v1-tampered";
  const std::filesystem::path altered =
      unique_temp("avui-replay-unbound", ".json");
  write_document(altered, document);

  bool threw = false;
  try {
    (void)decode_recording(read_file(altered.string()), altered);
  } catch (const RecordingError &error) {
    threw = true;
    EXPECT_EQ(error.code(), RecordingErrorCode::IntegrityMismatch)
        << error.what();
  }
  EXPECT_TRUE(threw);
}

TEST(ReplayReconstruction, AlteredProviderSampleDivergesAtFirstAffectedFrame) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  document["streams"]["providers"][0]["value"] = "beta";
  const std::filesystem::path altered =
      unique_temp("avui-replay-sample", ".json");
  write_document(altered, document);

  const ReplayResult result = replay_recording(load_recording(altered));
  EXPECT_FALSE(result.ok);
  EXPECT_EQ(result.outcome, "diverged");
  ASSERT_TRUE(result.first_divergent_frame.has_value());
  EXPECT_EQ(*result.first_divergent_frame, 0u);
}

TEST(ReplayReconstruction, ReorderedRecordedInputsDivergeAtTheRightFrame) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  ASSERT_EQ(document["streams"]["inputs"].size(), 2u);
  // Swap the delivered text while keeping the strictly increasing sequence
  // domain intact (whole-file decode rule): same positions, new content.
  nlohmann::json &first = document["streams"]["inputs"][0]["payload"]["text"];
  nlohmann::json &second = document["streams"]["inputs"][1]["payload"]["text"];
  std::swap(first, second);
  const std::filesystem::path altered =
      unique_temp("avui-replay-order", ".json");
  write_document(altered, document);

  const ReplayResult result = replay_recording(load_recording(altered));
  EXPECT_FALSE(result.ok);
  EXPECT_EQ(result.outcome, "diverged");
  ASSERT_TRUE(result.first_divergent_frame.has_value());
  EXPECT_EQ(*result.first_divergent_frame, 1u);
  ASSERT_TRUE(result.reason.has_value());
  EXPECT_NE(result.reason->find("ops"), std::string::npos);
}

TEST(ReplayReconstruction, InputTimingChangePointsToTheCorrectFrame) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  ASSERT_EQ(document["streams"]["inputs"].size(), 2u);
  document["streams"]["inputs"][0]["ts_ms"] = 200;
  const std::filesystem::path altered =
      unique_temp("avui-replay-timing", ".json");
  write_document(altered, document);

  const ReplayResult result = replay_recording(load_recording(altered));
  EXPECT_FALSE(result.ok);
  EXPECT_EQ(result.outcome, "diverged");
  ASSERT_TRUE(result.first_divergent_frame.has_value());
  EXPECT_EQ(*result.first_divergent_frame, 1u);
}

TEST(ReplayReconstruction, TruncatedRecordingReportsItsFinalValidHorizon) {
  const RecordedProbe probe = record_probe(
      kProbeApp, {"a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l"},
      avui::persistence::kMinimumMaxRecordingBytes);
  const LoadedRecording recording = load_recording(probe.recording);
  EXPECT_TRUE(recording.truncated);
  const std::size_t horizon = recording.display.size();
  EXPECT_LT(horizon, 12u);

  const ReplayResult result = replay_recording(recording);
  EXPECT_TRUE(result.ok);
  EXPECT_TRUE(result.truncated);
  EXPECT_EQ(result.frames_verified, horizon);
  EXPECT_EQ(result.outcome, "verified");
}

TEST(ReplayModes, KindNoneRecordingFallsBackToStoredAndReconstructFails) {
  RecordingOptions options;
  options.application_id = "com.example.embedded";
  options.application_version = "1.0.0";
  options.configuration = {{"schema", "avui.custom/v9"},
                           {"application", {{"id", "x"}}}};
  options.reconstruction.kind = ReconstructionSpec::Kind::None;
  ApplicationRecorder recorder(options);
  const std::filesystem::path path =
      unique_temp("avui-replay-embedded", ".avui-record.json");
  recorder.finalize(path);
  const LoadedRecording recording = load_recording(path);
  ASSERT_TRUE(recording.reconstruction.has_value());
  EXPECT_EQ(recording.reconstruction->kind, ReconstructionSection::Kind::None);

  const ReplayResult stored = replay_recording(recording);
  EXPECT_EQ(stored.outcome, "no-frames");
  EXPECT_EQ(stored.strategy, "stored");
  EXPECT_FALSE(stored.ok);
  EXPECT_EQ(stored.to_json()["frames_verified"], 0u);

  const ReplayResult rejected =
      replay_recording(recording, ReplayMode::Reconstruct);
  EXPECT_FALSE(rejected.ok);
  EXPECT_EQ(rejected.outcome, "reconstruction-unavailable");
  EXPECT_EQ(rejected.strategy, "reconstructed");

  const ReplayResult stored_only =
      replay_recording(recording, ReplayMode::Stored);
  EXPECT_FALSE(stored_only.ok);
  EXPECT_EQ(stored_only.outcome, "no-frames");
  ASSERT_TRUE(stored_only.reason.has_value());
  EXPECT_NE(stored_only.reason->find("no display frames"), std::string::npos);
}

TEST(ReplayModes, UnsupportedReconstructionSchemaIsAContentFailure) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  document["reconstruction"]["schema"] = "avui.app/v9";
  const std::filesystem::path altered = unique_temp("avui-replay-v9", ".json");
  write_document(altered, document);
  const LoadedRecording recording = load_recording(altered);
  ASSERT_TRUE(recording.reconstruction.has_value());
  EXPECT_EQ(recording.reconstruction->schema, "avui.app/v9");

  const ReplayResult result = replay_recording(recording);
  EXPECT_TRUE(result.ok);
  EXPECT_EQ(result.outcome, "verified-stored");
  EXPECT_EQ(result.strategy, "stored");
  EXPECT_FALSE(result.reconstructable);

  const ReplayResult forced =
      replay_recording(recording, ReplayMode::Reconstruct);
  EXPECT_FALSE(forced.ok);
  EXPECT_EQ(forced.outcome, "reconstruction-unavailable");
  EXPECT_EQ(forced.frames_verified, 0u);
}

TEST(ReplayModes, ModeStoredKeepsStoredFrameSemantics) {
  const RecordedProbe probe = record_default_probe();
  const LoadedRecording recording = load_recording(probe.recording);

  const ReplayResult result = replay_recording(recording, ReplayMode::Stored);
  EXPECT_TRUE(result.ok);
  EXPECT_EQ(result.strategy, "stored");
  EXPECT_EQ(result.outcome, "verified-stored");
  EXPECT_TRUE(result.reconstructable);

  bool threw = false;
  try {
    (void)avui::persistence::replay_mode_from_string("scrub");
  } catch (const std::invalid_argument &error) {
    threw = true;
    EXPECT_NE(std::string(error.what()).find("mode"), std::string::npos);
  }
  EXPECT_TRUE(threw);
}

TEST(ReplayMetadata, ReportsDeterminismAndRedaction) {
  const RecordedProbe probe = record_default_probe();
  nlohmann::json document = load_document(probe.recording);
  document["header"]["determinism"] = {{"wall_clock_observed", true}};
  const std::filesystem::path altered =
      unique_temp("avui-replay-determinism", ".json");
  write_document(altered, document);
  const LoadedRecording recording = load_recording(altered);

  const ReplayResult result = replay_recording(recording);
  EXPECT_TRUE(result.determinism_wall_clock_observed);
  EXPECT_EQ(result.to_json()["determinism_wall_clock_observed"], true);
}

TEST(ReplayScrub, ScrubberRendersStoredFramesWithoutTerminal) {
  const RecordedProbe probe = record_default_probe();
  const LoadedRecording recording = load_recording(probe.recording);

  RecordingScrubber scrubber(load_recording(probe.recording));
  EXPECT_EQ(scrubber.size(), recording.display.size());
  const std::string final_text =
      scrubber.plain_text(recording.display.size() - 1);
  EXPECT_NE(final_text.find("alpha"), std::string::npos) << final_text;
  EXPECT_NE(final_text.find("xy"), std::string::npos) << final_text;
  const DisplayList &first = scrubber.frame(0);
  EXPECT_EQ(first.seq, recording.display[0].seq);
  EXPECT_EQ(scrubber.size(), recording.display.size());
  EXPECT_THROW((void)scrubber.frame(recording.display.size()),
               std::out_of_range);
  scrubber.close();
}

TEST(ReplayTeardown, LeavesNoLiveOwners) {
  const RecordedProbe probe = record_default_probe();
  const LoadedRecording recording = load_recording(probe.recording);

  // The test keeps ownership of the constructed runtime (the replay engine
  // destroys the factory's unique_ptr before returning) and hands the engine
  // a non-owning view, mirroring the Python teardown test's captured object.
  std::shared_ptr<DeclarativeReplayRuntime> kept;
  ReplayConstruction construction;
  construction.runtime_factory = [&kept](const ReplayBlueprint &blueprint)
      -> std::shared_ptr<avui::persistence::ReplayRuntime> {
    kept = std::make_shared<DeclarativeReplayRuntime>(blueprint);
    return kept;
  };
  const ReplayResult result =
      replay_recording(recording, ReplayMode::Auto, construction);
  EXPECT_TRUE(result.ok);
  ASSERT_NE(kept, nullptr);
  EXPECT_TRUE(kept->backend().shutdown_called());
  EXPECT_EQ(kept->host().application().state(), AppState::TERMINATED);
  EXPECT_FALSE(kept->host().providers().started());
  for (const std::string &provider_id :
       kept->host().providers().provider_order()) {
    EXPECT_EQ(kept->host().providers().find(provider_id)->state(),
              data::ProviderState::STOPPED)
        << provider_id;
  }
  kept.reset();
}

TEST(ReplaySideEffects, CommandProviderIsNotReexecutedDuringReplay) {
  // Single-provider application: the recorded provider stream validates one
  // strict sequence domain, while recorded Sample.sequence values are
  // per-provider counters (Schema 7.1) — two delivering providers collide at
  // decode (see the B02-R3 report's spec discrepancies). The command
  // provider is therefore the only delivering provider here.
  const std::filesystem::path marker =
      unique_temp("avui-replay-marker", ".txt");
  std::string app_text = std::string(R"yaml(
schema: avui.app/v1
application:
  name: Replay Command Probe
  id: com.example.replay-command-probe
  profile: core
commands:
  quit:
    command: command:app.quit
views:
  main:
    focus: entry
    children:
      - type: stack
        id: root
        children:
          - type: label
            id: status
            text: Idle
          - type: text-input
            id: entry
            placeholder: type here
)yaml");
  const std::string insertion =
      std::string("\nproviders:\n  sheller:\n    type: command\n    argv: [") +
      "touch, " + marker.string() + "]\n    interval: 3600\n";
  const std::size_t position = app_text.find("views:");
  ASSERT_NE(position, std::string::npos);
  const std::string probe_text = app_text.insert(position, insertion);

  // Record with a synchronous fake exec so the live run exercises the
  // ordinary command provider path without spawning a real process.
  config::RuntimeProviderServices services;
  services.command_exec = [&marker](const data::ExecSpec &,
                                    std::shared_ptr<data::ProcessCancellation>,
                                    const data::OutputChunkSink &) {
    std::ofstream stream(marker, std::ios::binary | std::ios::trunc);
    stream << "recorded";
    data::ExecResult result;
    result.outcome = data::ExecOutcome::Exited;
    result.exit_code = 0;
    result.duration_ms = 1;
    return result;
  };
  const RecordedProbe probe =
      record_probe(probe_text, {}, avui::persistence::kDefaultMaxRecordingBytes,
                   std::move(services));
  // The command run executes on a bounded worker thread; its completion is
  // drained by the record teardown but the marker write is asynchronous
  // relative to the writer thread. Wait (bounded, real-time) for the worker
  // to finish before deleting the marker so the re-execution assertion
  // below is race-free.
  const auto marker_deadline =
      std::chrono::steady_clock::now() + std::chrono::seconds(2);
  while (!std::filesystem::exists(marker) &&
         std::chrono::steady_clock::now() < marker_deadline) {
    std::this_thread::yield();
  }
  EXPECT_TRUE(std::filesystem::exists(marker))
      << "recording must run live command providers";
  std::error_code ignored;
  std::filesystem::remove(marker, ignored);

  const ReplayResult result = replay_recording(load_recording(probe.recording));
  EXPECT_FALSE(std::filesystem::exists(marker))
      << "replay must never re-execute commands";
  EXPECT_EQ(result.to_json()["live_sources_activated"], false);
  if (result.ok) {
    EXPECT_EQ(result.strategy, "reconstructed");
  }
}

TEST(ReplayCodec, PersistenceSeedFlagRoundTrips) {
  RecordingOptions options;
  options.application_id = "com.example.seeded";
  options.application_version = "1.0.0";
  options.configuration = {{"schema", "avui.app/v1"}};
  options.reconstruction.kind = ReconstructionSpec::Kind::Declarative;
  options.reconstruction.persistence_seed_applied = true;
  ApplicationRecorder recorder(options);
  const std::filesystem::path path =
      unique_temp("avui-replay-seeded", ".avui-record.json");
  recorder.finalize(path);
  const LoadedRecording recording = load_recording(path);
  ASSERT_TRUE(recording.reconstruction.has_value());
  EXPECT_TRUE(recording.reconstruction->persistence_seed_applied);
}

TEST(ReplayCodec, SecretDocumentIsRedactedBeforeEmbedding) {
  RecordingOptions options;
  options.application_id = "com.example.secrets";
  options.application_version = "1.0.0";
  options.configuration = {{"schema", "avui.app/v1"},
                           {"application", {{"id", "com.example.secrets"}}},
                           {"settings", {{"token", "must-not-survive"}}}};
  options.reconstruction.kind = ReconstructionSpec::Kind::Declarative;
  ApplicationRecorder recorder(options);
  const std::filesystem::path path =
      unique_temp("avui-replay-secret", ".avui-record.json");
  recorder.finalize(path);
  const std::string payload = read_file(path.string());
  EXPECT_EQ(payload.find("must-not-survive"), std::string::npos);
  const LoadedRecording recording = load_recording(path);
  ASSERT_TRUE(recording.reconstruction.has_value());
  EXPECT_TRUE(recording.reconstruction->redacted);
  EXPECT_EQ(recording.reconstruction->document.dump().find("must-not-survive"),
            std::string::npos);
  // The ADR-0003 §7 additive metadata fields ride the replay metadata.
  const ReplayResult result = replay_recording(recording);
  EXPECT_TRUE(
      result.to_json()["recording"]["reconstruction_redacted"].get<bool>());
}

TEST(ReplayModes, EmptyReconstructedRecordingReportsNoFrames) {
  const RecordedProbe probe = record_probe(kProbeApp, {});
  const LoadedRecording recorded = load_recording(probe.recording);
  ASSERT_EQ(recorded.display.size(), 1u); // startup frame still commits

  const config::ConstructionResult loaded =
      config::load_fully_validated_app(probe.app.string());
  ASSERT_TRUE(loaded.ok());
  RecordingOptions options;
  options.application_id = "com.example.replay-probe";
  options.application_version = "1.0.0";
  options.configuration = loaded.source.document->value;
  options.reconstruction.kind = ReconstructionSpec::Kind::Declarative;
  ApplicationRecorder recorder(options);
  const std::filesystem::path path = unique_temp("avui-replay-empty", ".json");
  recorder.finalize(path);

  const ReplayResult result = replay_recording(load_recording(path));
  EXPECT_FALSE(result.ok);
  EXPECT_EQ(result.outcome, "no-frames");
}

TEST(ReplayReconstruction, RecordedFrameOpsMatchReplayedRunOps) {
  const RecordedProbe probe = record_default_probe();
  const LoadedRecording recording = load_recording(probe.recording);
  const DisplayList &final_frame = recording.display.back();
  bool saw_xy = false;
  bool saw_alpha = false;
  for (const Op &operation : final_frame.ops) {
    if (const auto *run = std::get_if<RunOp>(&operation)) {
      std::string text;
      for (const Cell &cell : run->cells) {
        text += cell.grapheme;
      }
      if (text.find("xy") != std::string::npos) {
        saw_xy = true;
      }
      if (text.find("alpha") != std::string::npos) {
        saw_alpha = true;
      }
    }
  }
  EXPECT_TRUE(saw_xy);
  EXPECT_TRUE(saw_alpha);
}

// --- Shared corpus parity ----------------------------------------------------

nlohmann::json parity_manifest() {
  return nlohmann::json::parse(read_file(corpus_path("parity.v1.json")));
}

TEST(ReplayCorpus, NativeMachineResultsMatchTheParityManifest) {
  const nlohmann::json parity = parity_manifest();
  ASSERT_EQ(parity["$schema"], "avui.record-parity/v1");
  for (const auto &artifact : parity["artifacts"]) {
    const std::string name = artifact["file"].get<std::string>();
    SCOPED_TRACE(name);
    if (artifact.contains("decode_error")) {
      bool threw = false;
      try {
        (void)decode_recording(read_file(corpus_path(name)), std::nullopt);
      } catch (const RecordingError &error) {
        threw = true;
        EXPECT_EQ(std::string(to_string(error.code())),
                  artifact["decode_error"]["native"].get<std::string>());
      }
      EXPECT_TRUE(threw);
      continue;
    }
    const LoadedRecording recording =
        decode_recording(read_file(corpus_path(name)), std::nullopt);
    for (const auto &entry : artifact["native"].items()) {
      SCOPED_TRACE(entry.key());
      const ReplayMode mode =
          avui::persistence::replay_mode_from_string(entry.key());
      const nlohmann::json actual = machine_result(recording, mode);
      for (const auto &field : entry.value().items()) {
        EXPECT_EQ(actual[field.key()], field.value())
            << name << " " << entry.key() << " field " << field.key();
      }
      // Cross-runtime parity: every differing machine field against the
      // Python reference must be a declared difference, never silent.
      if (artifact.contains("python") &&
          artifact["python"].contains(entry.key())) {
        const nlohmann::json &reference = artifact["python"][entry.key()];
        for (const auto &field : reference.items()) {
          if (actual[field.key()] == field.value()) {
            continue;
          }
          bool declared = false;
          for (const auto &difference : artifact["declared_differences"]) {
            declared =
                declared || (difference.value("mode", "") == entry.key() &&
                             difference.value("field", "") == field.key());
          }
          EXPECT_TRUE(declared)
              << name << " " << entry.key() << " field " << field.key()
              << ": native " << actual[field.key()].dump() << " vs python "
              << field.value().dump() << " without a declared difference";
        }
      }
    }
  }
}

} // namespace

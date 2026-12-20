// Focused tests for the native record/replay CLI command adapter module
// (AVUI-CLI-010, AVUI-CLI-003, ADR-0003 §6) — the native counterpart of
// python/tests/test_cli_recording_adapter.py and the native executor of the
// shared record/replay command matrix tests/cli/
// avui_cli_record_replay_matrix_v1.json (the Python executor lives at
// python/tests/test_cli_record_replay_matrix.py).
//
// This file is registered in the avui_tests suite (cpp/tests/
// CMakeLists.txt); run its cases through the built suite, e.g.:
//   build/cpp/avui_tests --gtest_filter='RecordingAdapter*:CliRecordReplayMatrix'

#include <avui/cli/recording_adapter.hpp>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#ifndef _WIN32
#include <sys/stat.h>
#endif

#include <avui/backend/headless.hpp>
#include <avui/config/repl_adapter_plugins.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/validation.hpp>
#include <avui/data/command.hpp>
#include <avui/persistence/replay.hpp>

#include "cli.hpp"

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

namespace {

using namespace avui;
using avui::persistence::ApplicationRecorder;
using avui::persistence::ReconstructionSpec;
using avui::persistence::RecordingMetadata;
using avui::persistence::RecordingOptions;
namespace recording = avui::cli::recording;

constexpr const char *kProbeApp = R"yaml(
schema: avui.app/v1
application:
  name: Recording Probe
  id: com.example.recording-probe
  profile: core
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: status, text: Idle}
          - {type: text-input, id: entry, placeholder: type here}
)yaml";

constexpr const char *kMatrixDocument = R"yaml(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: title, text: Hello}
          - {type: button, id: action, text: Go}
)yaml";

std::filesystem::path unique_temp(const std::string &prefix,
                                  const std::string &suffix) {
  static std::atomic<std::uint64_t> sequence{0};
  return std::filesystem::temp_directory_path() /
         (prefix + "-" + std::to_string(static_cast<long>(::getpid())) + "-" +
          std::to_string(++sequence) + suffix);
}

// RAII scratch guard: the path is removed on every exit path of the scope
// (EXPECT failures included), and the removal itself never throws.
struct TempPath {
  std::filesystem::path value;
  explicit TempPath(std::filesystem::path path) : value(std::move(path)) {}
  ~TempPath() {
    std::error_code ec;
    std::filesystem::remove(value, ec);
  }
};

// Same guard for a scratch directory tree (the matrix fixtures).
struct TempDir {
  std::filesystem::path value;
  explicit TempDir(std::filesystem::path path) : value(std::move(path)) {}
  ~TempDir() {
    std::error_code ec;
    std::filesystem::remove_all(value, ec);
  }
};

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

// Records a real headless session of a probe application (the ordinary
// pipeline; frames/capabilities through the frame observer, inputs through
// the backend's public queue, samples through the provider manager) —
// exactly the shape the integrated record path feeds. `with_document`
// controls whether the recording embeds the reconstruction document.
RecordingMetadata record_real_run(const std::filesystem::path &app_path,
                                  const std::filesystem::path &recording_path,
                                  bool with_document = true) {
  const config::ConstructionResult loaded =
      config::load_fully_validated_app(app_path.string());
  if (!loaded.ok() || !loaded.source.document.has_value()) {
    throw std::runtime_error("probe application did not load cleanly");
  }
  RecordingOptions options;
  options.application_id = "com.example.recording-probe";
  options.application_version = "1.0.0";
  options.configuration = loaded.source.document->value;
  options.reconstruction.kind = with_document
                                    ? ReconstructionSpec::Kind::Declarative
                                    : ReconstructionSpec::Kind::None;
  ApplicationRecorder recorder(options);

  VirtualClock clock;
  backend::HeadlessBackend backend({{40, 8}, "1.0", 64});
  config::RuntimeHostConfig host_config;
  host_config.activate_providers = true;
  host_config.persistence_enabled = false;
  host_config.watch_theme = false;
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

  host.start();
  std::uint64_t sequence = 0;
  for (const std::string &text : {"x", "y"}) {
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
  return recorder.finalize(recording_path);
}

// The test recording runner: a real headless recorded session of the
// requested configuration — stand-in for the integrator's interactive
// runner (terminal acquisition happens in a real runner, never here).
RecordingMetadata test_runner(const recording::RecordInvocation &invocation) {
  return record_real_run(invocation.config, invocation.recording_path);
}

const recording::RecordingRunner kTestRunner = &test_runner;

int run_record(const std::vector<std::string> &arguments,
               const recording::RecordingRunner *runner = &kTestRunner) {
  std::vector<char *> argv;
  argv.push_back(const_cast<char *>("avui"));
  for (const std::string &argument : arguments) {
    argv.push_back(const_cast<char *>(argument.c_str()));
  }
  return recording::record_command(static_cast<int>(argv.size()), argv.data(),
                                   runner);
}

int run_replay(const std::vector<std::string> &arguments,
               const recording::ScrubHooks *hooks = nullptr) {
  std::vector<char *> argv;
  argv.push_back(const_cast<char *>("avui"));
  for (const std::string &argument : arguments) {
    argv.push_back(const_cast<char *>(argument.c_str()));
  }
  return recording::replay_command(static_cast<int>(argv.size()), argv.data(),
                                   hooks);
}

int run_run(const std::vector<std::string> &arguments,
            const recording::RecordingRunner *runner = &kTestRunner,
            const recording::ScrubHooks *hooks = nullptr) {
  std::vector<char *> argv;
  argv.push_back(const_cast<char *>("avui"));
  for (const std::string &argument : arguments) {
    argv.push_back(const_cast<char *>(argument.c_str()));
  }
  return recording::run_recording_command(static_cast<int>(argv.size()),
                                          argv.data(), runner, hooks);
}

// Redirects std::cout/std::cerr for one command execution.
struct CapturedOutput {
  std::string out;
  std::string err;
};

template <typename Body> CapturedOutput capture(const Body &body) {
  CapturedOutput captured;
  std::ostringstream out_buffer;
  std::ostringstream err_buffer;
  std::streambuf *previous_out = std::cout.rdbuf(out_buffer.rdbuf());
  std::streambuf *previous_err = std::cerr.rdbuf(err_buffer.rdbuf());
  body();
  std::cout.rdbuf(previous_out);
  std::cerr.rdbuf(previous_err);
  captured.out = out_buffer.str();
  captured.err = err_buffer.str();
  return captured;
}

std::filesystem::path write_text(const std::string &content,
                                 const std::string &suffix) {
  const auto path = unique_temp("avui-recording-adapter", suffix);
  std::ofstream stream(path, std::ios::binary | std::ios::trunc);
  stream << content;
  return path;
}

// One probe session's scratch artifacts; the destructor removes all three
// on every exit path, so no probe file is ever left behind in /tmp.
struct Probe {
  std::filesystem::path app;
  std::filesystem::path recording;
  std::filesystem::path plain;

  ~Probe() {
    std::error_code ec;
    std::filesystem::remove(app, ec);
    std::filesystem::remove(recording, ec);
    std::filesystem::remove(plain, ec);
  }
};

Probe make_probe() {
  Probe probe;
  probe.app = write_text(kProbeApp, ".yaml");
  probe.recording = unique_temp("avui-recording-adapter", ".record.json");
  probe.plain = unique_temp("avui-recording-adapter", ".plain.json");
  record_real_run(probe.app, probe.recording);
  record_real_run(probe.app, probe.plain, false);
  return probe;
}

// ---------------------------------------------------------------------------
// Verification replay: real reconstruction, stable exits, metadata
// ---------------------------------------------------------------------------

TEST(RecordingAdapterReplay, AutoModeReconstructsAndVerifiesWithExitZero) {
  const Probe probe = make_probe();
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string()}),
              recording::kExitSuccess);
  });
  EXPECT_NE(output.out.find("replay: verified"), std::string::npos);
  EXPECT_NE(output.out.find("outcome: verified"), std::string::npos);
  EXPECT_TRUE(output.err.empty());
}

TEST(RecordingAdapterReplay, JsonMetadataIsTheVersionedReplayShape) {
  const Probe probe = make_probe();
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(
        run_replay({"replay", probe.recording.string(), "--format", "json"}),
        recording::kExitSuccess);
  });
  const nlohmann::json payload = nlohmann::json::parse(output.out);
  EXPECT_EQ(payload.at("$schema"), "avui.replay-metadata/v1");
  EXPECT_EQ(payload.at("outcome"), "verified");
  EXPECT_EQ(payload.at("live_sources_activated"), false);
  EXPECT_EQ(payload.at("network_accessed"), false);
}

TEST(RecordingAdapterReplay, StoredModeReportsStoredOutcome) {
  const Probe probe = make_probe();
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--replay-mode",
                          "stored"}),
              recording::kExitSuccess);
  });
  EXPECT_NE(output.out.find("outcome: verified-stored"), std::string::npos);
}

TEST(RecordingAdapterReplay,
     PlainRecordingFallsBackUnderAutoAndFailsReconstruct) {
  const Probe probe = make_probe();
  const CapturedOutput stored = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.plain.string(), "--format", "json"}),
              recording::kExitSuccess);
  });
  const nlohmann::json payload = nlohmann::json::parse(stored.out);
  EXPECT_EQ(payload.at("outcome"), "verified-stored");
  const CapturedOutput failed = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.plain.string(), "--replay-mode",
                          "reconstruct"}),
              recording::kExitContentFailure);
  });
  EXPECT_NE(failed.out.find("reconstruction-unavailable"), std::string::npos);
}

TEST(RecordingAdapterReplay, DivergenceIsAContentFailure) {
  const Probe probe = make_probe();
  std::ifstream stream(probe.recording, std::ios::binary);
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  nlohmann::json document = nlohmann::json::parse(buffer.str());
  document["streams"]["display"][0]["ops"] = nlohmann::json::array();
  nlohmann::json integrity = document["integrity"];
  document.erase("integrity");
  integrity["digest"] =
      avui::persistence::recording_configuration_digest(document);
  document["integrity"] = integrity;
  const TempPath mutated{write_text(document.dump() + "\n", ".mutated.json")};
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_replay({"replay", mutated.value.string(), "--format", "json"}),
              recording::kExitContentFailure);
  });
  EXPECT_EQ(nlohmann::json::parse(output.out).at("outcome"), "diverged");
}

TEST(RecordingAdapterReplay, StructuredFailuresKeepStableExits) {
  const Probe probe = make_probe();
  const CapturedOutput missing = capture([&] {
    EXPECT_EQ(run_replay({"replay", (probe.app.string() + ".missing")}),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(missing.err.find("cannot read recording"), std::string::npos);

  const TempPath invalid{write_text("certainly not a recording", ".json")};
  const CapturedOutput broken = capture([&] {
    EXPECT_EQ(run_replay({"replay", invalid.value.string()}),
              recording::kExitContentFailure);
  });
  EXPECT_NE(broken.err.find("invalid recording"), std::string::npos);

  const CapturedOutput stdin_target = capture([&] {
    EXPECT_EQ(run_replay({"replay", "-"}), recording::kExitUsageFailure);
  });
  EXPECT_NE(stdin_target.err.find("stdin"), std::string::npos);

  const CapturedOutput unknown_mode = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--replay-mode",
                          "fastest"}),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(unknown_mode.err.find("--replay-mode"), std::string::npos);

  const CapturedOutput extra = capture([&] {
    EXPECT_EQ(
        run_replay({"replay", probe.recording.string(), probe.app.string()}),
        recording::kExitUsageFailure);
  });
  EXPECT_NE(extra.err.find("exactly one recording PATH"), std::string::npos);
}

// ---------------------------------------------------------------------------
// The run spellings: one contract, singular forms
// ---------------------------------------------------------------------------

TEST(RecordingAdapterRun, FlagSpellingsReachTheSameHandlers) {
  const Probe probe = make_probe();
  const CapturedOutput replayed = capture([&] {
    EXPECT_EQ(run_run({"run", "--replay", probe.recording.string()}),
              recording::kExitSuccess);
  });
  EXPECT_NE(replayed.out.find("replay: verified"), std::string::npos);

  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  std::filesystem::remove(target.value);
  const CapturedOutput recorded = capture([&] {
    EXPECT_EQ(
        run_run({"run", probe.app.string(), "--record", target.value.string()}),
        recording::kExitSuccess);
  });
  EXPECT_NE(recorded.out.find("recording:"), std::string::npos);
  EXPECT_TRUE(std::filesystem::exists(target.value));
}

TEST(RecordingAdapterRun, MixingAndDocumentFaultsAreUsageErrors) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  EXPECT_EQ(run_run({"run", "--replay", probe.recording.string(), "--record",
                     target.value.string()}),
            recording::kExitUsageFailure);
  EXPECT_EQ(run_run({"run", probe.app.string(), "--replay",
                     probe.recording.string()}),
            recording::kExitUsageFailure);
  EXPECT_EQ(run_run({"run", probe.app.string(), "--theme", "dark"}),
            recording::kExitUsageFailure);
  EXPECT_EQ(run_run({"run", probe.app.string(), "--record", "-"}),
            recording::kExitUsageFailure);
}

// ---------------------------------------------------------------------------
// record: explicit paths, safe overwrite, fail-closed runner
// ---------------------------------------------------------------------------

TEST(RecordingAdapterRecord, RequiresExplicitConfigAndPath) {
  const Probe probe = make_probe();
  EXPECT_EQ(run_record({"record"}), recording::kExitUsageFailure);
  EXPECT_EQ(run_record({"record", probe.app.string()}),
            recording::kExitUsageFailure);
  EXPECT_EQ(
      run_record({"record", probe.app.string(), probe.app.string(), "extra"}),
      recording::kExitUsageFailure);
  EXPECT_EQ(run_record({"record", probe.app.string(), "-"}),
            recording::kExitUsageFailure);
}

TEST(RecordingAdapterRecord,
     RefusesExistingTargetWithoutForceAndOverwritesWithIt) {
  const Probe probe = make_probe();
  const TempPath target{write_text("keep me\n", ".json")};
  EXPECT_EQ(run_record({"record", probe.app.string(), target.value.string()}),
            recording::kExitUsageFailure);
  {
    std::ifstream stream(target.value, std::ios::binary);
    std::ostringstream buffer;
    buffer << stream.rdbuf();
    EXPECT_EQ(buffer.str(), "keep me\n");
  }
  EXPECT_EQ(
      run_record({"record", probe.app.string(), target.value.string(),
                  "--force"}),
      recording::kExitSuccess);
  std::ifstream stream(target.value, std::ios::binary);
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  EXPECT_EQ(buffer.str().at(0), '{');
}

TEST(RecordingAdapterRecord, JsonMetadataAndRealRoundTrip) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  std::filesystem::remove(target.value);
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(), target.value.string(),
                          "--format", "json"}),
              recording::kExitSuccess);
  });
  const nlohmann::json payload = nlohmann::json::parse(output.out);
  EXPECT_EQ(payload.at("$schema"), "avui.record-metadata/v1");
  EXPECT_TRUE(std::filesystem::exists(target.value));
  const CapturedOutput replayed = capture([&] {
    EXPECT_EQ(run_replay({"replay", target.value.string()}),
              recording::kExitSuccess);
  });
  EXPECT_NE(replayed.out.find("replay: verified"), std::string::npos);
}

TEST(RecordingAdapterRecord, FailsClosedWithoutInstalledRunner) {
  const Probe probe = make_probe();
  recording::clear_recording_runner();
  const TempPath target{unique_temp("avui-recording-adapter", ".json")};
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(), target.value.string()},
                        nullptr),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(output.err.find("no recording runner is installed"),
            std::string::npos);
}

// The shipped headless runner needs no terminal anywhere: the capture runs on
// the in-memory backend with no input, so `record` completes (and its
// recording replays) with stdin/stdout detached.
TEST(RecordingAdapterRecord, HeadlessRunnerRecordsWithoutATerminalAndReplays) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  std::filesystem::remove(target.value);
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(), target.value.string(),
                          "--format", "json"},
                         &headless),
              recording::kExitSuccess);
  });
  const nlohmann::json payload = nlohmann::json::parse(output.out);
  EXPECT_EQ(payload.at("$schema"), "avui.record-metadata/v1");
  EXPECT_TRUE(output.err.empty());
  EXPECT_TRUE(std::filesystem::exists(target.value));
  const CapturedOutput replayed = capture([&] {
    EXPECT_EQ(run_replay({"replay", target.value.string()}),
              recording::kExitSuccess);
  });
  EXPECT_NE(replayed.out.find("replay: verified"), std::string::npos);
}

// The safe-overwrite gate is runner-independent: without --force and without
// a terminal it fails fast (usage fault) and leaves the target untouched.
TEST(RecordingAdapterRecord, HeadlessOverwriteGateFailsFastWithoutATerminal) {
  const Probe probe = make_probe();
  const TempPath target{write_text("keep me\n", ".json")};
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput refused = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(), target.value.string()},
                         &headless),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(refused.err.find("pass --force"), std::string::npos);
  {
    std::ifstream stream(target.value, std::ios::binary);
    std::ostringstream buffer;
    buffer << stream.rdbuf();
    EXPECT_EQ(buffer.str(), "keep me\n");
  }
  EXPECT_EQ(
      run_record({"record", probe.app.string(), target.value.string(),
                  "--force"},
                 &headless),
      recording::kExitSuccess);
}

// The central dispatcher routes `run --record`/`run --replay` spellings to
// the recording adapter (which then reaches the installed runner) instead of
// the interactive runner entry.
int dispatch_cli(const std::vector<std::string> &arguments) {
  std::vector<char *> argv;
  argv.push_back(const_cast<char *>("avui-run"));
  for (const std::string &argument : arguments) {
    argv.push_back(const_cast<char *>(argument.c_str()));
  }
  return avui::cli::dispatch(static_cast<int>(argv.size()), argv.data());
}

TEST(RecordingAdapterDispatch, RunRecordReplayRoutingReachesTheAdapter) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  std::filesystem::remove(target.value);
  recording::install_recording_runner(&recording::headless_recording_runner);
  const CapturedOutput routed = capture([&] {
    EXPECT_EQ(dispatch_cli({"run", probe.app.string(), "--record",
                            target.value.string()}),
              recording::kExitSuccess);
    EXPECT_TRUE(std::filesystem::exists(target.value));
    // --fps rides the record path through the dispatcher (python parity:
    // `run CONFIG --record PATH --fps N`); --force confirms the
    // overwrite of the recording just written.
    EXPECT_EQ(dispatch_cli({"run", probe.app.string(), "--record",
                            target.value.string(), "--fps", "30", "--force"}),
              recording::kExitSuccess);
    // The replay spellings keep rejecting the run-only flag (exit 2).
    EXPECT_EQ(dispatch_cli({"run", "--replay", target.value.string(), "--fps",
                           "30"}),
              recording::kExitUsageFailure);
    EXPECT_EQ(dispatch_cli({"run", "--replay", target.value.string()}),
              recording::kExitSuccess);
  });
  EXPECT_NE(routed.out.find("replay: verified"), std::string::npos);
  EXPECT_NE(routed.err.find("unknown flag --fps"), std::string::npos);
  recording::install_recording_runner(kTestRunner);
}

// ---------------------------------------------------------------------------
// Trust posture: classification before execution, attributable elevation
// ---------------------------------------------------------------------------

TEST(RecordingAdapterTrust, ClassificationDisplayedBeforeExecution) {
  const Probe probe = make_probe();
  const CapturedOutput plain = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string()}),
              recording::kExitSuccess);
  });
  EXPECT_NE(plain.out.find("classification: executable"), std::string::npos);
  EXPECT_NE(plain.out.find("trust stance: restricted (no --trust grant)"),
            std::string::npos);

  const CapturedOutput elevated = capture([&] {
    EXPECT_EQ(
        run_replay({"replay", probe.recording.string(), "--trust", "trusted"}),
        recording::kExitSuccess);
  });
  EXPECT_NE(elevated.out.find("--trust grant attributed to this invocation"),
            std::string::npos);

  const CapturedOutput stored = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--replay-mode",
                          "stored"}),
              recording::kExitSuccess);
  });
  EXPECT_NE(stored.out.find("classification: inert"), std::string::npos);

  EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--trust", "sudo"}),
            recording::kExitUsageFailure);
}

// ---------------------------------------------------------------------------
// Terminal acquisition: only interactive scrub
// ---------------------------------------------------------------------------

class ScriptedTerminal {
public:
  recording::ScrubHooks hooks() {
    recording::ScrubHooks hooks;
    hooks.acquire = [this] {
      entered = true;
      return true;
    };
    hooks.read_key = [this] {
      keys_read += 1;
      return index < keys.size() ? keys[index++] : std::string();
    };
    hooks.present = [this](std::size_t frame, std::size_t count,
                           const std::string &) {
      presented_frames += 1;
      last_count = count;
      last_frame = frame;
    };
    return hooks;
  }

  std::vector<std::string> keys{"n", "n", "n"};
  std::size_t index = 0;
  bool entered = false;
  std::size_t presented_frames = 0;
  std::size_t last_count = 0;
  std::size_t last_frame = 0;
  std::size_t keys_read = 0;
};

TEST(RecordingAdapterScrub, InteractiveScrubAcquiresTerminalAndRenders) {
  const Probe probe = make_probe();
  ScriptedTerminal terminal;
  recording::ScrubHooks hooks = terminal.hooks();
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--interactive"},
                         &hooks),
              recording::kExitSuccess);
  });
  EXPECT_TRUE(terminal.entered);
  EXPECT_GE(terminal.presented_frames, 2u);
  EXPECT_GT(terminal.last_count, 0u);
  EXPECT_NE(output.out.find("scrub ended"), std::string::npos);
}

TEST(RecordingAdapterScrub, VerificationNeverAcquiresTheTerminal) {
  const Probe probe = make_probe();
  recording::ScrubHooks hooks = [] {
    recording::ScrubHooks hooks;
    hooks.acquire = [] {
      ADD_FAILURE() << "verification replay must not acquire the terminal";
      return false;
    };
    hooks.read_key = [] { return std::string(); };
    hooks.present = [](std::size_t, std::size_t, const std::string &) {};
    return hooks;
  }();
  EXPECT_EQ(run_replay({"replay", probe.recording.string()}, &hooks),
            recording::kExitSuccess);
}

TEST(RecordingAdapterScrub, WithoutTerminalInteractiveIsAUsageFault) {
  const Probe probe = make_probe();
  recording::ScrubHooks hooks;
  hooks.acquire = [] { return false; };
  hooks.read_key = [] { return std::string(); };
  hooks.present = [](std::size_t, std::size_t, const std::string &) {};
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--interactive"},
                         &hooks),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(output.err.find("live terminal"), std::string::npos);
}

// ---------------------------------------------------------------------------
// --fps: run/record acceptance, host bounds, replay rejection (python parity)
// ---------------------------------------------------------------------------

TEST(RecordingAdapterFps, FpsThreadsIntoTheRecordInvocation) {
  const Probe probe = make_probe();
  std::vector<std::optional<std::uint32_t>> seen;
  const recording::RecordingRunner capture_runner =
      [&](const recording::RecordInvocation &invocation) {
        seen.push_back(invocation.target_fps);
        return test_runner(invocation);
      };

  const TempPath run_target{unique_temp("avui-recording-adapter", ".record.json")};
  EXPECT_EQ(run_run({"run", probe.app.string(), "--record",
                     run_target.value.string(), "--fps", "30"},
                    &capture_runner),
            recording::kExitSuccess);
  EXPECT_TRUE(std::filesystem::exists(run_target.value));

  const TempPath record_target{
      unique_temp("avui-recording-adapter", ".record.json")};
  EXPECT_EQ(run_record({"record", probe.app.string(),
                        record_target.value.string(), "--fps", "60"},
                       &capture_runner),
            recording::kExitSuccess);

  const TempPath default_target{
      unique_temp("avui-recording-adapter", ".record.json")};
  EXPECT_EQ(
      run_record({"record", probe.app.string(), default_target.value.string()},
                 &capture_runner),
      recording::kExitSuccess);

  ASSERT_EQ(seen.size(), 3u);
  ASSERT_TRUE(seen[0].has_value());
  EXPECT_EQ(*seen[0], 30u);
  ASSERT_TRUE(seen[1].has_value());
  EXPECT_EQ(*seen[1], 60u);
  EXPECT_FALSE(seen[2].has_value());
}

TEST(RecordingAdapterFps, BoundsEdgesRecordSuccessfully) {
  const Probe probe = make_probe();
  for (const char *edge : {"1", "120"}) {
    const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
    const CapturedOutput output = capture([&] {
      EXPECT_EQ(run_record({"record", probe.app.string(),
                            target.value.string(), "--fps", edge},
                           &kTestRunner),
                recording::kExitSuccess);
    });
    EXPECT_NE(output.out.find("recording:"), std::string::npos) << edge;
    EXPECT_TRUE(std::filesystem::exists(target.value)) << edge;
  }
}

TEST(RecordingAdapterFps, OutOfBoundsFpsIsAUsageFaultBeforeTheRunner) {
  const Probe probe = make_probe();
  bool invoked = false;
  const recording::RecordingRunner guard_runner =
      [&](const recording::RecordInvocation &invocation) {
        invoked = true;
        return test_runner(invocation);
      };
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  for (const std::string &bad : {"0", "121", "-5", "fast", "30x", ""}) {
    const CapturedOutput output = capture([&] {
      EXPECT_EQ(run_record({"record", probe.app.string(),
                            target.value.string(), "--fps", bad},
                           &guard_runner),
                recording::kExitUsageFailure);
    });
    EXPECT_NE(output.err.find("--fps must be an integer in [1, 120]"),
             std::string::npos)
        << "value '" << bad << "'";
  }
  // The attached --fps=V spelling carries the same fault.
  const CapturedOutput attached = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--fps=0"},
                         &guard_runner),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(attached.err.find("--fps must be an integer in [1, 120]"),
            std::string::npos);
  EXPECT_FALSE(invoked);
  EXPECT_FALSE(std::filesystem::exists(target.value));
}

TEST(RecordingAdapterFps, ReplaySpellingsKeepRejectingFps) {
  const Probe probe = make_probe();
  const CapturedOutput standalone = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--fps", "30"}),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(standalone.err.find("unknown flag --fps"), std::string::npos);

  const CapturedOutput run_spelling = capture([&] {
    EXPECT_EQ(run_run({"run", "--replay", probe.recording.string(), "--fps",
                       "30"}),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(run_spelling.err.find("unknown flag --fps"), std::string::npos);

  // The fault fires before the recording is even read.
  const CapturedOutput missing = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.app.string() + ".absent",
                           "--fps", "30"}),
              recording::kExitUsageFailure);
  });
  EXPECT_NE(missing.err.find("unknown flag --fps"), std::string::npos);
}

// ---------------------------------------------------------------------------
// The run-flag surface: record == `run CONFIG --record PATH` (Table 8.10)
// ---------------------------------------------------------------------------

constexpr const char *kDrivenApp = R"yaml(
schema: avui.app/v1
application:
  name: Argument Probe
  id: com.example.argument-probe
  profile: core
themes:
  - name: probe-theme
    styles: {}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: status, text: "${arg:status}"}
)yaml";

TEST(RecordingAdapterRunFlags, RunFlagsThreadIntoTheRecordInvocation) {
  const Probe probe = make_probe();
  std::vector<recording::RecordInvocation> seen;
  const recording::RecordingRunner capture_runner =
      [&](const recording::RecordInvocation &invocation) {
        seen.push_back(invocation);
        return test_runner(invocation);
      };

  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const TempPath state{unique_temp("avui-recording-adapter", ".state.json")};
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--fps", "45", "--theme",
                          "dark", "--state", state.value.string(), "--set",
                          "status=Driven", "--no-persist"},
                         &capture_runner),
              recording::kExitSuccess);
  });
  EXPECT_NE(output.out.find("recording:"), std::string::npos);
  ASSERT_EQ(seen.size(), 1u);
  EXPECT_EQ(seen[0].config, probe.app);
  EXPECT_EQ(seen[0].recording_path, target.value);
  EXPECT_EQ(seen[0].target_fps, std::optional<std::uint32_t>(45u));
  EXPECT_EQ(seen[0].theme, std::optional<std::string>("dark"));
  EXPECT_EQ(seen[0].state,
            std::optional<std::filesystem::path>(state.value));
  ASSERT_EQ(seen[0].assignments.size(), 1u);
  EXPECT_EQ(seen[0].assignments.at("status"), nlohmann::json("Driven"));
  EXPECT_TRUE(seen[0].no_persist);
  // The untouched posture fields keep their defaults.
  EXPECT_FALSE(seen[0].no_shell);
  EXPECT_FALSE(seen[0].strict);
  EXPECT_FALSE(seen[0].strict_stdio);
  EXPECT_FALSE(seen[0].ascii);
  EXPECT_FALSE(seen[0].hardened_plugins);
  EXPECT_FALSE(seen[0].trust.has_value());
  EXPECT_FALSE(seen[0].profile.has_value());
  EXPECT_FALSE(seen[0].colors.has_value());
  EXPECT_TRUE(seen[0].plugin_paths.empty());
}

// The shipped headless runner applies the run flags to the load posture and
// the host config exactly like `run`'s headless paths: the --set argument
// reaches composition (the embedded reconstruction document is the composed
// form), and the theme/state flags reach the host without disturbing the
// capture.
TEST(RecordingAdapterRunFlags, HeadlessRunnerDrivesTheHostConfig) {
  const TempPath app{write_text(kDrivenApp, ".yaml")};
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const TempPath state{unique_temp("avui-recording-adapter", ".state.json")};
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", app.value.string(),
                          target.value.string(), "--set", "status=Driven",
                          "--no-persist", "--theme", "probe-theme", "--state",
                          state.value.string(), "--fps", "45"},
                         &headless),
              recording::kExitSuccess);
  });
  EXPECT_TRUE(output.err.empty()) << output.err;
  std::ifstream stream(target.value, std::ios::binary);
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  const nlohmann::json recording = nlohmann::json::parse(buffer.str());
  const nlohmann::json &document =
      recording.at("reconstruction").at("document");
  EXPECT_EQ(document.at("views")
                .at("main")
                .at("children")
                .at(0)
                .at("children")
                .at(0)
                .at("text"),
            "Driven");
  EXPECT_EQ(recording.dump().find("${arg:"), std::string::npos);
}

// A profile without an explicit --trust grant never elevates: the headless
// runner keeps the restricted posture and says so with run's notice.
TEST(RecordingAdapterRunFlags, ProfileWithoutTrustNotifiesLikeRun) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--profile", "core"},
                         &headless),
              recording::kExitSuccess);
  });
  EXPECT_NE(output.err.find("avui: --profile 'core' requires explicit "
                           "--trust; using restricted"),
            std::string::npos);
}

// The refused pair is recognized-then-rejected with run's exact sentence,
// on both spellings, before the overwrite gate or the runner.
TEST(RecordingAdapterRunFlags, RenderOnceAndSafeModeAreRefusedLikeRunRecord) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const std::string expected =
      "avui: recording cannot be combined with --render-once or "
      "--safe-mode\n";
  const CapturedOutput record_once = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--render-once"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(record_once.err, expected);
  const CapturedOutput run_once = capture([&] {
    EXPECT_EQ(run_run({"run", probe.app.string(), "--record",
                       target.value.string(), "--render-once"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(run_once.err, expected);
  const CapturedOutput record_safe = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--safe-mode"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(record_safe.err, expected);
  EXPECT_FALSE(std::filesystem::exists(target.value));
}

// The crash-artifact flags fault first with run's --safe-mode requirement,
// on both spellings; a crash flag riding on --safe-mode then hits the
// recording refusal (python parity: cli.run.crash_flags_require_safe_mode
// fires before cli.run.recording_incompatible).
TEST(RecordingAdapterRunFlags, CrashArtifactsRequireSafeModeLikeRun) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const std::string requirement =
      "avui: --crash-report and --export-diagnostics require "
      "--safe-mode\n";
  const std::string refusal =
      "avui: recording cannot be combined with --render-once or "
      "--safe-mode\n";
  const CapturedOutput record_crash = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--crash-report",
                          "crash.json"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(record_crash.err, requirement);
  const CapturedOutput record_diagnostics = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--export-diagnostics",
                          "diagnostics.json"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(record_diagnostics.err, requirement);
  const CapturedOutput run_crash = capture([&] {
    EXPECT_EQ(run_run({"run", probe.app.string(), "--record",
                       target.value.string(), "--crash-report",
                       "crash.json"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(run_crash.err, requirement);
  const CapturedOutput record_crash_safe = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--crash-report",
                          "crash.json", "--safe-mode"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(record_crash_safe.err, refusal);
  EXPECT_FALSE(std::filesystem::exists(target.value));
}

// The closed sets stay closed: unknown flags on record and every run flag
// on the replay spellings keep the pre-expansion `unknown flag` faults.
TEST(RecordingAdapterRunFlags, ClosedSetsStayClosedOnBothSpellings) {
  const Probe probe = make_probe();
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const CapturedOutput unknown = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          target.value.string(), "--bogus"}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(unknown.err, "avui: unknown flag --bogus\n");

  const CapturedOutput replay_state = capture([&] {
    EXPECT_EQ(run_replay({"replay", probe.recording.string(), "--state",
                          target.value.string()}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(replay_state.err, "avui: unknown flag --state\n");

  const CapturedOutput run_replay_state = capture([&] {
    EXPECT_EQ(run_run({"run", "--replay", probe.recording.string(), "--state",
                       target.value.string()}),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(run_replay_state.err, "avui: unknown flag --state\n");
}

// ---------------------------------------------------------------------------
// The run-flag parity extensions: --colors and --plugin-path apply natively
// ---------------------------------------------------------------------------

// --colors threads into the record invocation with run's closed
// vocabulary: a valid level reaches the runner, --ascii keeps both flags
// (the runner applies run's Colors8-first precedence), and an unknown
// value faults with run's exact colors-invalid sentence before the runner
// is reached.
TEST(RecordingAdapterRunFlags, ColorsThreadIntoTheRecordInvocation) {
  const Probe probe = make_probe();
  std::vector<recording::RecordInvocation> seen;
  const recording::RecordingRunner capture_runner =
      [&](const recording::RecordInvocation &invocation) {
        seen.push_back(invocation);
        return test_runner(invocation);
      };

  const TempPath first{unique_temp("avui-recording-adapter", ".record.json")};
  const CapturedOutput valid = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          first.value.string(), "--colors", "256"},
                         &capture_runner),
              recording::kExitSuccess);
  });
  EXPECT_EQ(valid.err, "");

  const TempPath second{unique_temp("avui-recording-adapter", ".record.json")};
  const CapturedOutput ascii = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          second.value.string(), "--ascii", "--colors",
                          "256"},
                         &capture_runner),
              recording::kExitSuccess);
  });
  EXPECT_EQ(ascii.err, "");

  ASSERT_EQ(seen.size(), 2u);
  EXPECT_EQ(seen[0].colors,
            std::optional<ColorLevel>(ColorLevel::Colors256));
  EXPECT_FALSE(seen[0].ascii);
  EXPECT_TRUE(seen[1].ascii);
  EXPECT_EQ(seen[1].colors,
            std::optional<ColorLevel>(ColorLevel::Colors256));

  const TempPath third{unique_temp("avui-recording-adapter", ".record.json")};
  const CapturedOutput invalid = capture([&] {
    EXPECT_EQ(run_record({"record", probe.app.string(),
                          third.value.string(), "--colors", "bogus"},
                         &capture_runner),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(invalid.err,
            "avui: --colors must be auto, truecolor, 256, 16, 8, or mono\n");
  EXPECT_EQ(seen.size(), 2u);
  EXPECT_FALSE(std::filesystem::exists(third.value));
}

// The shipped headless runner applies --colors to the recorded capability
// profile through the same discovery override `run`'s render-once path
// owns (the explicit level wins over every discovered layer).
TEST(RecordingAdapterRunFlags,
     HeadlessRunnerAppliesColorsToTheRecordedCapabilities) {
  const TempPath app{write_text(kMatrixDocument, ".yaml")};
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", app.value.string(),
                          target.value.string(), "--colors", "256",
                          "--no-persist"},
                         &headless),
              recording::kExitSuccess);
  });
  EXPECT_TRUE(output.err.empty()) << output.err;
  const persistence::LoadedRecording loaded =
      persistence::load_recording(target.value);
  ASSERT_FALSE(loaded.capabilities.empty());
  EXPECT_EQ(loaded.capabilities.front().second.color.level,
            ColorLevel::Colors256);
}

// The plugin-probe fixture: a secured package root carrying the real test
// module and its manifest (the discovery unit tests' exact shape). The
// document it builds declares the package from the trusted profile; the
// declaration path spelling selects the discovery-root form (the package
// directory) or the explicit-manifest form (the manifest file).
class PluginProbeRoot {
public:
  PluginProbeRoot() {
    static std::atomic<std::uint64_t> counter{0};
    while (true) {
      root_ = std::filesystem::temp_directory_path() /
              ("avui-recording-plugins-" + std::to_string(++counter));
      std::error_code error;
      if (std::filesystem::create_directory(root_, error)) {
        break;
      }
      if (error && error != std::make_error_code(std::errc::file_exists)) {
        throw std::filesystem::filesystem_error(
            "cannot create plugin probe directory", root_, error);
      }
    }
#ifndef _WIN32
    if (::chmod(root_.c_str(), 0700) != 0) {
      throw std::runtime_error("cannot secure plugin probe directory");
    }
#endif
    package_ = root_ / "com.example.repl";
    std::filesystem::create_directories(package_);
#ifndef _WIN32
    if (::chmod(package_.c_str(), 0700) != 0) {
      throw std::runtime_error("cannot secure plugin package directory");
    }
#endif
    const std::filesystem::path source = AVUI_REPL_ADAPTER_TEST_PLUGIN;
    manifest_ = package_ / "com.example.repl.avui-repl-plugin.json";
    const nlohmann::json manifest = {
        {"schema", config::kReplAdapterPluginSchema},
        {"name", "com.example.repl"},
        {"version", "1.2.3"},
        {"publisher", "com.example"},
        {"framework", ">=0.0.0 <1.0.0"},
        {"module", source.filename().string()},
        {"capabilities", nlohmann::json::array()},
        {"adapters",
         nlohmann::json::array(
             {{{"name", "example.line"},
               {"kind", "line-editing"},
               {"schema", {{"type", "object"}, {"additionalProperties", false}}}},
              {{"name", "example.complete"},
               {"kind", "completion"},
               {"schema", {{"type", "object"}, {"additionalProperties", false}}}},
              {{"name", "example.history"},
               {"kind", "history-import"},
               {"schema",
                {{"type", "object"},
                 {"properties", {{"entry", {{"type", "string"}}}}},
                 {"additionalProperties", false}}}},
              {{"name", "example.events"},
               {"kind", "event-stream"},
               {"schema", {{"type", "object"}, {"additionalProperties", false}}}}})},
    };
    {
      std::ofstream stream(manifest_, std::ios::binary | std::ios::trunc);
      stream << manifest.dump();
    }
#ifndef _WIN32
    if (::chmod(manifest_.c_str(), 0600) != 0) {
      throw std::runtime_error("cannot secure plugin manifest");
    }
#endif
    const std::filesystem::path module = package_ / source.filename();
    std::error_code copy_error;
    if (!std::filesystem::copy_file(
            source, module, std::filesystem::copy_options::overwrite_existing,
            copy_error)) {
      throw std::runtime_error("cannot copy adapter module: " +
                              copy_error.message());
    }
#ifndef _WIN32
    if (::chmod(module.c_str(), 0500) != 0) {
      throw std::runtime_error("cannot secure adapter module");
    }
#endif
  }

  ~PluginProbeRoot() {
    std::error_code error;
    std::filesystem::remove_all(root_, error);
  }

  PluginProbeRoot(const PluginProbeRoot &) = delete;
  PluginProbeRoot &operator=(const PluginProbeRoot &) = delete;

  const std::filesystem::path &root() const { return root_; }

  std::string document(bool manifest_declaration) const {
    const std::string declared =
        (manifest_declaration ? manifest_ : package_).string();
    return "schema: avui.app/v1\n"
           "application: {name: Plugin Probe, id: com.example.plugin-probe, "
           "profile: trusted}\n"
           "plugins:\n"
           "  - name: com.example.repl\n"
           "    version: \"1.2.3\"\n"
           "    path: \"" + declared + "\"\n"
           "views:\n"
           "  main:\n"
           "    children:\n"
           "      - type: stack\n"
           "        id: root\n"
           "        children:\n"
           "          - {type: label, id: status, text: Idle}\n";
  }

private:
  std::filesystem::path root_;
  std::filesystem::path package_;
  std::filesystem::path manifest_;
};

// A trusted document's plugins declaration loads through the same loader
// `run` uses: --plugin-path roots plus the declaration path discover
// the manifest, the native module loads, and the record completes with no
// adapter diagnostics on stderr.
TEST(RecordingAdapterRunFlags, TrustedDocumentLoadsDeclaredPluginsLikeRun) {
  PluginProbeRoot fixture;
  const TempPath app{write_text(fixture.document(false), ".yaml")};
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", app.value.string(),
                          target.value.string(), "--trust", "trusted",
                          "--plugin-path", fixture.root().string(),
                          "--no-persist"},
                         &headless),
              recording::kExitSuccess);
  });
  EXPECT_TRUE(output.err.empty()) << output.err;
  EXPECT_TRUE(std::filesystem::exists(target.value));
}

// --hardened-plugins keeps run's posture exactly: only the explicit
// manifest declaration loads cleanly, and the discovery-root declaration
// loads nothing and says so with the loader's exact not-loaded
// sentence (a diagnostic, never a fault).
TEST(RecordingAdapterRunFlags, HardenedPluginsLoadOnlyTheExplicitManifest) {
  PluginProbeRoot fixture;
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;

  const TempPath explicit_app{write_text(fixture.document(true), ".yaml")};
  const TempPath explicit_target{
      unique_temp("avui-recording-adapter", ".record.json")};
  const CapturedOutput loaded = capture([&] {
    EXPECT_EQ(run_record({"record", explicit_app.value.string(),
                          explicit_target.value.string(), "--trust",
                          "trusted", "--hardened-plugins", "--no-persist"},
                         &headless),
              recording::kExitSuccess);
  });
  EXPECT_TRUE(loaded.err.empty()) << loaded.err;
  EXPECT_TRUE(std::filesystem::exists(explicit_target.value));

  const TempPath root_app{write_text(fixture.document(false), ".yaml")};
  const TempPath root_target{unique_temp("avui-recording-adapter", ".record.json")};
  const CapturedOutput disabled = capture([&] {
    EXPECT_EQ(run_record({"record", root_app.value.string(),
                          root_target.value.string(), "--trust", "trusted",
                          "--hardened-plugins", "--no-persist"},
                         &headless),
              recording::kExitSuccess);
  });
  EXPECT_NE(disabled.err.find(
                "avui: optional adapter disabled: selected package "
                "'com.example.repl' did not load\n"),
            std::string::npos);
}

// An unavailable --plugin-path root is a loader diagnostic like `run`'s:
// the bad root is reported with the adapter_disabled sentence and the
// declared package with the not-loaded sentence; the record itself
// still completes.
TEST(RecordingAdapterRunFlags, UnavailablePluginRootReportsLikeRun) {
  const std::string document =
      "schema: avui.app/v1\n"
      "application: {name: Plugin Probe, id: com.example.plugin-probe, "
      "profile: trusted}\n"
      "plugins:\n"
      "  - name: com.example.repl\n"
      "    version: \"1.2.3\"\n"
      "views:\n"
      "  main:\n"
      "    children:\n"
      "      - type: stack\n"
      "        id: root\n"
      "        children:\n"
      "          - {type: label, id: status, text: Idle}\n";
  const TempPath app{write_text(document, ".yaml")};
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const std::filesystem::path absent =
      unique_temp("avui-recording-adapter", ".absent-plugins");
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput output = capture([&] {
    EXPECT_EQ(run_record({"record", app.value.string(),
                          target.value.string(), "--trust", "trusted",
                          "--plugin-path", absent.string(), "--no-persist"},
                         &headless),
              recording::kExitSuccess);
  });
  EXPECT_NE(output.err.find(
               "avui: optional adapter disabled: configured plugin root is "
               "unavailable"),
           std::string::npos);
  EXPECT_NE(output.err.find(
               "avui: optional adapter disabled: selected package "
               "'com.example.repl' did not load\n"),
           std::string::npos);
}

// A plugins declaration without an explicit --trust grant never elevates:
// the effective profile falls back to restricted and the load is the
// same content failure `run` reports for the same document.
TEST(RecordingAdapterRunFlags, PluginDeclarationWithoutTrustIsAContentFault) {
  PluginProbeRoot fixture;
  const TempPath app{write_text(fixture.document(false), ".yaml")};
  const TempPath target{unique_temp("avui-recording-adapter", ".record.json")};
  const recording::RecordingRunner headless =
      &recording::headless_recording_runner;
  const CapturedOutput refused = capture([&] {
    EXPECT_EQ(run_record({"record", app.value.string(),
                          target.value.string(), "--no-persist"},
                         &headless),
              recording::kExitContentFailure);
  });
  const CapturedOutput flagged = capture([&] {
    EXPECT_EQ(run_run({"run", app.value.string(), "--record",
                       target.value.string(), "--no-persist"}, &headless),
              recording::kExitContentFailure);
  });
  EXPECT_EQ(flagged.err, refused.err);
  EXPECT_EQ(flagged.out, refused.out);
  EXPECT_NE(refused.err.find("avui: cannot load"), std::string::npos);
  EXPECT_EQ(refused.err.find("cannot finalize recording"), std::string::npos);
  EXPECT_NE(refused.err.find("plugins.load"), std::string::npos);
  EXPECT_FALSE(std::filesystem::exists(target.value));
}

// ---------------------------------------------------------------------------
TEST(RecordingAdapterRunFlags, MissingInputDoesNotImplicateTheWriter) {
  const TempPath app{unique_temp("avui-missing-record-input", ".yaml")};
  const TempPath target{unique_temp("avui-missing-record-input", ".json")};
  const recording::RecordingRunner runner = &recording::headless_recording_runner;
  const auto direct = capture([&] {
    EXPECT_EQ(run_record({"record", app.value.string(), target.value.string()}, &runner),
              recording::kExitUsageFailure);
  });
  const auto flagged = capture([&] {
    EXPECT_EQ(run_run({"run", app.value.string(), "--record", target.value.string()}, &runner),
              recording::kExitUsageFailure);
  });
  EXPECT_EQ(direct.err, flagged.err);
  EXPECT_NE(direct.err.find("cannot load"), std::string::npos);
  EXPECT_EQ(direct.err.find("cannot write recording"), std::string::npos);
  EXPECT_FALSE(std::filesystem::exists(target.value));
}

// Scratch hygiene: the TempPath/TempDir guards remove files on every exit path
// ---------------------------------------------------------------------------

TEST(RecordingAdapterTempPath, GuardRemovesScratchOnEveryExitPath) {
  const std::filesystem::path inner_path =
      unique_temp("avui-recording-adapter", ".unit");
  {
    const TempPath inner{inner_path};
    std::ofstream stream(inner.value, std::ios::binary | std::ios::trunc);
    stream << "scratch";
    EXPECT_TRUE(std::filesystem::exists(inner.value));
  }
  EXPECT_FALSE(std::filesystem::exists(inner_path));

  // Destruction of a never-created path is a silent no-op.
  const TempPath absent{unique_temp("avui-recording-adapter", ".unit")};

  const std::filesystem::path dir_path =
      unique_temp("avui-recording-adapter", ".dir");
  {
    const TempDir dir{dir_path};
    std::filesystem::create_directories(dir.value);
    std::ofstream stream(dir.value / "f.txt", std::ios::binary |
                                                     std::ios::trunc);
    stream << "scratch";
    EXPECT_TRUE(std::filesystem::exists(dir.value / "f.txt"));
  }
  EXPECT_FALSE(std::filesystem::exists(dir_path));
}

// ---------------------------------------------------------------------------
// Shared matrix executor (native side of avui.cli-record-replay-matrix/v1)
// ---------------------------------------------------------------------------

const nlohmann::json &matrix() {
  static const nlohmann::json document = [] {
    std::ifstream stream(std::filesystem::path(AVUI_SOURCE_DIR) / "tests" /
                         "cli" / "avui_cli_record_replay_matrix_v1.json");
    if (!stream.is_open()) {
      throw std::runtime_error(
          "cannot open avui_cli_record_replay_matrix_v1.json");
    }
    nlohmann::json parsed = nlohmann::json::parse(stream);
    if (parsed.at("schema") != "avui.cli-record-replay-matrix/v1") {
      throw std::runtime_error("unexpected matrix schema");
    }
    return parsed;
  }();
  return document;
}

int dispatch_matrix_case(const std::vector<std::string> &arguments,
                         const recording::ScrubHooks *hooks = nullptr) {
  std::vector<char *> argv;
  argv.push_back(const_cast<char *>("avui"));
  for (const std::string &argument : arguments) {
    argv.push_back(const_cast<char *>(argument.c_str()));
  }
  const int argc = static_cast<int>(argv.size());
  char **argv_pointer = argv.data();
  const std::string &command = arguments[0];
  if (command == "replay") {
    return recording::replay_command(argc, argv_pointer, hooks);
  }
  if (command == "record") {
    return recording::record_command(argc, argv_pointer, &kTestRunner);
  }
  return recording::run_recording_command(argc, argv_pointer, &kTestRunner,
                                          hooks);
}

TEST(CliRecordReplayMatrix, EverySharedCaseAgreesWithThePythonExecutor) {
  recording::install_recording_runner(kTestRunner);
  const nlohmann::json &document = matrix();
  const std::filesystem::path base =
      std::filesystem::temp_directory_path() /
      ("avui-record-replay-matrix-" +
       std::to_string(static_cast<long>(::getpid())));
  std::filesystem::create_directories(base);
  const TempDir base_guard{base};

  const auto config = base / "probe.yaml";
  {
    std::ofstream stream(config, std::ios::binary | std::ios::trunc);
    stream << document.at("documents").at("valid").get<std::string>();
  }
  const auto recording = base / "probe.recording.json";
  const auto plain = base / "plain.recording.json";
  record_real_run(config, recording);
  record_real_run(config, plain, false);
  const auto invalid = base / "invalid.recording.json";
  {
    std::ofstream stream(invalid, std::ios::binary | std::ios::trunc);
    stream << "certainly not a recording\n";
  }

  const std::map<std::string, std::string> fixtures = {
      {"config", config.string()},
      {"recording", recording.string()},
      {"plain-recording", plain.string()},
      {"missing-recording", (base / "absent.recording.json").string()},
      {"invalid-recording", invalid.string()},
      {"output", (base / "out.recording.json").string()},
      {"preexisting", (base / "preexisting.recording.json").string()},
  };

  for (const auto &entry : document.at("cases")) {
    const std::string id = entry.at("id").get<std::string>();
    SCOPED_TRACE(id);
    std::vector<std::string> arguments;
    for (const auto &spelling : entry.at("argv")) {
      std::string expanded = spelling.get<std::string>();
      for (const auto &fixture : fixtures) {
        const std::string placeholder = "{" + fixture.first + "}";
        const std::size_t position = expanded.find(placeholder);
        if (position != std::string::npos) {
          expanded.replace(position, placeholder.size(), fixture.second);
        }
      }
      arguments.push_back(expanded);
    }
    // Fresh write-target fixture state per case.
    std::filesystem::remove(fixtures.at("output"));
    {
      std::ofstream stream(fixtures.at("preexisting"),
                           std::ios::binary | std::ios::trunc);
      stream << "keep me\n";
    }

    std::string captured_out;
    std::string captured_err;
    int code = 0;
    {
      std::ostringstream out_buffer;
      std::ostringstream err_buffer;
      std::streambuf *previous_out = std::cout.rdbuf(out_buffer.rdbuf());
      std::streambuf *previous_err = std::cerr.rdbuf(err_buffer.rdbuf());
      code = dispatch_matrix_case(arguments);
      std::cout.rdbuf(previous_out);
      std::cerr.rdbuf(previous_err);
      captured_out = out_buffer.str();
      captured_err = err_buffer.str();
    }

    EXPECT_EQ(code, entry.at("exit").get<int>()) << captured_err;
    const nlohmann::json expected_stdout = entry.at("stdout");
    if (expected_stdout.at("kind") == "json") {
      nlohmann::json payload;
      bool parsed = true;
      try {
        payload = nlohmann::json::parse(captured_out);
      } catch (const std::exception &) {
        parsed = false;
      }
      EXPECT_TRUE(parsed) << "stdout is not JSON: '" << captured_out << "'";
      if (parsed) {
        if (expected_stdout.contains("schema")) {
          EXPECT_EQ(payload.value("$schema", ""),
                    expected_stdout.at("schema").get<std::string>());
        }
        if (expected_stdout.contains("fields")) {
          for (auto field = expected_stdout.at("fields").begin();
               field != expected_stdout.at("fields").end(); ++field) {
            EXPECT_EQ(payload.value(field.key(), nlohmann::json()),
                      field.value())
                << id << ": field " << field.key();
          }
        }
      }
    } else {
      for (const auto &needle :
           expected_stdout.value("contains", nlohmann::json::array())) {
        EXPECT_NE(captured_out.find(needle.get<std::string>()),
                  std::string::npos)
            << id;
      }
    }
    if (entry.at("stderr") == "empty") {
      EXPECT_TRUE(captured_err.empty())
          << id << ": stderr '" << captured_err << "'";
    }
  }
}

} // namespace

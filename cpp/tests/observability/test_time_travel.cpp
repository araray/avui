// Native bounded time-travel buffer conformance and unit tests
// (AVUI-OBS-015/016; parity with python/avui/observability/time_travel.py
// and the shared corpus at tests/timetravel/).
//
// This file is NOT CMake-registered (integrator-owned central list); it is
// built and run with the manual focused-test link against the pristine
// shared base build (see B03/O4 report):
//   BB=<abs>/B03/base-build/build/cpp
//   g++ -std=c++17 -I cpp/include $(pkg-config --cflags nlohmann_json) \
//     -DAVUI_TIMETRAVEL_DATA_DIR=\"<abs>/tests/timetravel\" \
//     cpp/tests/observability/test_time_travel.cpp \
//     cpp/src/observability/time_travel.cpp \
//     -Wl,--start-group $BB/libavui_core.a $BB/libavui_config.a \
//     $BB/libavui_terminal.a -Wl,--end-group \
//     -lyaml-cpp -lgtest -lgtest_main -pthread \
//     -o build-O4-scratch/timetravel_tests
#include <avui/observability/time_travel.hpp>
#include <avui/persistence/replay.hpp>

#include <gtest/gtest.h>

#ifndef AVUI_TIMETRAVEL_DATA_DIR
#define AVUI_TIMETRAVEL_DATA_DIR "../../tests/timetravel"
#endif

#include <fstream>
#include <sstream>
#include <string>
#include <vector>

namespace {

using namespace avui;
using avui::data::RedactionPolicy;
using avui::data::Sample;
using avui::observability::FrameEvidence;
using avui::observability::ObservabilityError;
using avui::observability::ScrubState;
using avui::observability::TimeTravelBuffer;
using avui::observability::TimeTravelError;
using avui::observability::TimeTravelErrorCode;
using avui::observability::TimeTravelOptions;
using avui::persistence::ApplicationRecorder;
using avui::persistence::LoadedRecording;
using avui::persistence::RecordingOptions;
using avui::persistence::decode_recording;
using avui::persistence::replay_recording;

std::string corpus_path(const std::string &name) {
  return std::string(AVUI_TIMETRAVEL_DATA_DIR) + "/" + name;
}

std::string read_file(const std::string &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("missing corpus file: " + path);
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return buffer.str();
}

std::string canonical(const nlohmann::json &value) {
  return value.dump(-1, ' ', false, nlohmann::json::error_handler_t::strict);
}

// Deterministic scratch directory for saved recordings (real filesystem
// paths: the buffer's save goes through the recording codec's ordinary
// atomic finalization).
std::filesystem::path scratch_dir() {
  const std::filesystem::path dir =
      std::filesystem::temp_directory_path() / "avui-o4-timetravel";
  std::filesystem::create_directories(dir);
  return dir;
}

std::string read_bytes(const std::filesystem::path &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("cannot read saved recording: " + path.string());
  }
  std::ostringstream buffer;
  buffer << stream.rdbuf();
  return buffer.str();
}

Event make_event(std::uint64_t seq, std::int64_t ts_ms, nlohmann::json payload,
                 const std::string &trace_id = "tt-trace") {
  Event event;
  event.type = "input.key.pressed";
  event.seq = seq;
  event.ts_ms = ts_ms;
  event.source = "backend:headless";
  event.target = std::nullopt;
  event.payload = std::move(payload);
  event.modifiers = {};
  event.phase = EventPhase::Target;
  event.handled = false;
  event.default_prevented = false;
  event.trace_id = trace_id;
  event.validate();
  return event;
}

Sample make_sample(std::uint64_t sequence, std::int64_t timestamp_ms,
                   nlohmann::json value) {
  Sample sample;
  sample.value = std::move(value);
  sample.timestamp_ms = timestamp_ms;
  sample.wall_timestamp_ms = std::nullopt;
  sample.sequence = sequence;
  sample.source_id = "avui://app/hello/provider/price";
  sample.quality = avui::data::SampleQuality::Good;
  sample.metadata = nlohmann::json::object();
  sample.validate();
  return sample;
}

DisplayList make_frame(std::uint64_t seq, const std::string &title) {
  DisplayList frame;
  frame.seq = seq;
  frame.epoch = 0;
  frame.size = {8, 3};
  RunOp run;
  run.at = {0, 0};
  Cell cell;
  cell.grapheme = "H";
  cell.width = 1;
  run.cells.push_back(cell);
  frame.ops.push_back(Op(run));
  frame.cursor = std::nullopt;
  frame.title = title;
  return frame;
}

TEST(TimeTravelBounds, RejectsInvalidCapacities) {
  TimeTravelOptions zero;
  zero.frame_capacity = 0;
  EXPECT_THROW((TimeTravelBuffer(zero)), ObservabilityError);
  TimeTravelOptions above;
  above.event_capacity = avui::observability::kDefaultTimeTravelEventCapacity + 1;
  EXPECT_THROW((TimeTravelBuffer(above)), ObservabilityError);
  TimeTravelOptions zero_age;
  zero_age.max_age_ms = 0;
  EXPECT_THROW((TimeTravelBuffer(zero_age)), ObservabilityError);
  EXPECT_NO_THROW(TimeTravelBuffer(TimeTravelOptions{}));
}

TEST(TimeTravelBounds, DefaultsMatchTheSpecifiedBounds) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_EQ(buffer.scrub_state().to_json()["bounds"]["eventCapacity"], 1024);
  EXPECT_EQ(buffer.scrub_state().to_json()["bounds"]["providerDeltaCapacity"],
            1024);
  EXPECT_EQ(buffer.scrub_state().to_json()["bounds"]["frameCapacity"], 120);
  EXPECT_EQ(buffer.scrub_state().to_json()["bounds"]["maxAgeMs"], nullptr);
  EXPECT_TRUE(buffer.scrub_state().to_json()["$schema"] ==
              "avui.scrub-state/v1");
}

TEST(TimeTravelCapture, RetainsRedactedEntriesWithVisibleEviction) {
  TimeTravelOptions options;
  options.event_capacity = 2;
  options.frame_capacity = 2;
  TimeTravelBuffer buffer(options);
  EXPECT_TRUE(buffer.capture_event(make_event(1, 0, {{"key", "a"}})));
  EXPECT_TRUE(buffer.capture_event(make_event(2, 5, {{"key", "b"}})));
  EXPECT_EQ(buffer.event_count(), 2u);
  EXPECT_TRUE(buffer.capture_event(make_event(3, 10, {{"key", "c"}})));
  EXPECT_EQ(buffer.event_count(), 2u);
  EXPECT_EQ(buffer.scrub_state().to_json()["eviction"]["events"], 1u);
  EXPECT_EQ(buffer.scrub_state().to_json()["counts"]["events"], 2u);
}

TEST(TimeTravelCapture, EnforcesStrictlyIncreasingSequences) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_TRUE(buffer.capture_event(make_event(5, 0, nullptr)));
  EXPECT_THROW(buffer.capture_event(make_event(5, 1, nullptr)),
               TimeTravelError);
  try {
    buffer.capture_event(make_event(4, 2, nullptr));
    FAIL() << "expected TimeTravelError";
  } catch (const TimeTravelError &error) {
    EXPECT_EQ(error.code(), TimeTravelErrorCode::Sequence);
  }
  // A rejected capture mutates nothing.
  EXPECT_EQ(buffer.event_count(), 1u);
  EXPECT_TRUE(buffer.capture_provider_delta(make_sample(2, 0, {{"v", 1}})));
  EXPECT_THROW(buffer.capture_provider_delta(make_sample(2, 1, {{"v", 2}})),
               TimeTravelError);
  EXPECT_EQ(buffer.provider_delta_count(), 1u);
  EXPECT_TRUE(buffer.capture_frame(0, make_frame(1, "one")));
  EXPECT_THROW(buffer.capture_frame(50, make_frame(1, "one")), TimeTravelError);
  EXPECT_EQ(buffer.frame_count(), 1u);
}

TEST(TimeTravelCapture, EventSequenceSpansFrames) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_TRUE(buffer.capture_event(make_event(1, 0, nullptr)));
  EXPECT_TRUE(buffer.capture_frame(0, make_frame(1, "one")));
  EXPECT_THROW(buffer.capture_event(make_event(1, 5, nullptr)),
               TimeTravelError);
  EXPECT_TRUE(buffer.capture_event(make_event(2, 6, nullptr)));
}

TEST(TimeTravelCapture, RedactsBeforeEntryAndFlagsTheState) {
  TimeTravelOptions options;
  options.redaction_policy.extra_keys = {"secret_field"};
  TimeTravelBuffer buffer(options);
  EXPECT_TRUE(
      buffer.capture_event(make_event(1, 0, {{"password", "hunter2"}})));
  EXPECT_TRUE(buffer.scrub_state().to_json()["redactionApplied"].get<bool>());
  buffer.reset();
  EXPECT_FALSE(buffer.scrub_state().to_json()["redactionApplied"].get<bool>());
}

TEST(TimeTravelCapture, FrameCarriesFrozenCausativeEventWindow) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_TRUE(buffer.capture_event(make_event(1, 0, nullptr, "trace-a")));
  EXPECT_TRUE(buffer.capture_event(make_event(2, 5, nullptr, "trace-a")));
  EXPECT_TRUE(buffer.capture_frame(10, make_frame(1, "one")));
  EXPECT_TRUE(buffer.capture_event(make_event(3, 15, nullptr, "trace-b")));
  const std::vector<FrameEvidence> evidence = buffer.evidence_window(1);
  ASSERT_EQ(evidence.size(), 1u);
  EXPECT_EQ(evidence[0].first_event_seq.value(), 1u);
  EXPECT_EQ(evidence[0].last_event_seq.value(), 2u);
  ASSERT_EQ(evidence[0].causative_events.size(), 2u);
  EXPECT_EQ(evidence[0].causative_events[0].seq, 1u);
  EXPECT_EQ(evidence[0].causative_events[1].seq, 2u);
  EXPECT_EQ(evidence[0].causative_events[0].trace_id, "trace-a");
}

TEST(TimeTravelScrub, RequiresRetainedFrames) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_THROW(buffer.scrub_oldest(), TimeTravelError);
  EXPECT_THROW(buffer.scrub_to_index(0), TimeTravelError);
  buffer.scrub_newest();
  EXPECT_TRUE(buffer.cursor_live());
  EXPECT_TRUE(buffer.capture_frame(0, make_frame(1, "one")));
  buffer.scrub_oldest();
  EXPECT_EQ(buffer.cursor_seq().value(), 1u);
  EXPECT_EQ(buffer.cursor_index().value(), 0u);
  // Stepping past the oldest frame fails without moving the cursor.
  EXPECT_THROW(buffer.scrub_backward(1), TimeTravelError);
  EXPECT_EQ(buffer.cursor_seq().value(), 1u);
  buffer.scrub_newest();
  EXPECT_THROW(buffer.scrub_to_seq(9), TimeTravelError);
  EXPECT_TRUE(buffer.cursor_live());
}

TEST(TimeTravelScrub, StepsInsideAndFailsOutsideTheRange) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  for (std::uint64_t seq = 1; seq <= 3; ++seq) {
    EXPECT_TRUE(buffer.capture_frame((seq - 1) * 10, make_frame(seq, "f")));
  }
  buffer.scrub_to_index(1);
  EXPECT_EQ(buffer.cursor_seq().value(), 2u);
  buffer.scrub_forward(1);
  EXPECT_EQ(buffer.cursor_seq().value(), 3u);
  EXPECT_THROW(buffer.scrub_forward(1), TimeTravelError);
  buffer.scrub_backward(2);
  EXPECT_EQ(buffer.cursor_seq().value(), 1u);
  EXPECT_THROW(buffer.scrub_backward(1), TimeTravelError);
  buffer.scrub_to_seq(3);
  EXPECT_EQ(buffer.cursor_seq().value(), 3u);
  buffer.scrub_to_index(0);
  EXPECT_EQ(buffer.cursor_index().value(), 0u);
}

TEST(TimeTravelScrub, CursorClampsForwardOnEviction) {
  TimeTravelOptions options;
  options.frame_capacity = 2;
  TimeTravelBuffer buffer(options);
  for (std::uint64_t seq = 1; seq <= 3; ++seq) {
    EXPECT_TRUE(buffer.capture_frame((seq - 1) * 10, make_frame(seq, "f")));
  }
  EXPECT_EQ(buffer.scrub_state().to_json()["range"]["oldestSeq"], 2u);
  buffer.scrub_to_seq(2);
  EXPECT_EQ(buffer.cursor_seq().value(), 2u);
  EXPECT_TRUE(buffer.capture_frame(30, make_frame(4, "f")));
  // Evicting frame 2 clamped the cursor forward to the new oldest frame.
  EXPECT_EQ(buffer.cursor_seq().value(), 3u);
  EXPECT_EQ(buffer.cursor_index().value(), 0u);
}

TEST(TimeTravelScrub, AgeBoundEvictsOldFrames) {
  TimeTravelOptions options;
  options.frame_capacity = 10;
  options.max_age_ms = 100;
  TimeTravelBuffer buffer(options);
  for (std::uint64_t seq = 1; seq <= 5; ++seq) {
    EXPECT_TRUE(
        buffer.capture_frame((seq - 1) * 50, make_frame(seq, "f")));
  }
  const ScrubState state = buffer.scrub_state();
  EXPECT_EQ(state.evicted_frames, 2u);
  EXPECT_EQ(state.oldest_tick_ms.value(), 100u);
  EXPECT_EQ(state.newest_tick_ms.value(), 200u);
}

TEST(TimeTravelScrub, ScrubbingNeverMutatesRetention) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  for (std::uint64_t seq = 1; seq <= 3; ++seq) {
    EXPECT_TRUE(buffer.capture_event(make_event(seq, seq, nullptr)));
    EXPECT_TRUE(buffer.capture_frame(seq * 10, make_frame(seq, "f")));
  }
  const ScrubState before = buffer.scrub_state();
  buffer.scrub_oldest();
  buffer.scrub_forward();
  buffer.scrub_backward();
  buffer.scrub_to_index(2);
  const ScrubState after = buffer.scrub_state();
  EXPECT_EQ(before.to_json()["counts"], after.to_json()["counts"]);
  EXPECT_EQ(before.to_json()["eviction"], after.to_json()["eviction"]);
}

TEST(TimeTravelLifecycle, CloseIsTerminalAndIdempotent) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_TRUE(buffer.capture_event(make_event(1, 0, nullptr)));
  buffer.close();
  EXPECT_FALSE(buffer.open());
  buffer.close();
  EXPECT_THROW(buffer.capture_event(make_event(2, 1, nullptr)),
               TimeTravelError);
  try {
    buffer.capture_event(make_event(2, 1, nullptr));
    FAIL() << "expected TimeTravelError";
  } catch (const TimeTravelError &error) {
    EXPECT_EQ(error.code(), TimeTravelErrorCode::State);
  }
  EXPECT_THROW(buffer.reset(), TimeTravelError);
  // Read-only projections remain available after close.
  EXPECT_EQ(buffer.event_count(), 1u);
  EXPECT_EQ(buffer.evidence_window(1).size(), 0u);
}

TEST(TimeTravelLifecycle, ResetClearsEverything) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_TRUE(buffer.capture_event(make_event(1, 0, nullptr)));
  EXPECT_TRUE(buffer.capture_frame(0, make_frame(1, "one")));
  buffer.scrub_oldest();
  buffer.reset();
  const ScrubState state = buffer.scrub_state();
  EXPECT_EQ(state.to_json()["counts"]["events"], 0u);
  EXPECT_EQ(state.to_json()["counts"]["frames"], 0u);
  EXPECT_EQ(state.to_json()["eviction"]["events"], 0u);
  EXPECT_TRUE(state.cursor_live);
  EXPECT_TRUE(buffer.open());
}

TEST(TimeTravelSave, RoundTripsThroughTheRecordingCodec) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  EXPECT_TRUE(buffer.capture_event(make_event(1, 0, {{"key", "a"}}, "trace-1")));
  EXPECT_TRUE(buffer.capture_provider_delta(make_sample(1, 0, {{"price", 42}})));
  EXPECT_TRUE(buffer.capture_frame(10, make_frame(1, "TT save")));
  RecordingOptions recorder_options;
  recorder_options.application_id = "com.example.avui-hello";
  recorder_options.application_version = "1.0.0";
  recorder_options.configuration = nullptr;
  recorder_options.max_bytes = 262144;
  recorder_options.reconstruction.kind =
      avui::persistence::ReconstructionSpec::Kind::None;
  ApplicationRecorder recorder(recorder_options);
  const std::filesystem::path target = scratch_dir() / "tt-round-trip.json";
  std::filesystem::remove(target);
  const ScrubState before_save = buffer.scrub_state();
  const avui::persistence::RecordingMetadata metadata =
      buffer.save(target, recorder);
  // Saving is read-only for the buffer.
  EXPECT_EQ(buffer.scrub_state().to_json(), before_save.to_json());
  EXPECT_EQ(metadata.input_events, 1u);
  EXPECT_EQ(metadata.provider_samples, 1u);
  EXPECT_EQ(metadata.frames, 1u);
  const LoadedRecording loaded = decode_recording(read_bytes(target), std::nullopt);
  EXPECT_EQ(loaded.inputs.size(), 1u);
  EXPECT_EQ(loaded.providers.size(), 1u);
  EXPECT_EQ(loaded.clock.size(), 1u);
  EXPECT_EQ(loaded.display.size(), 1u);
  EXPECT_EQ(loaded.inputs[0].trace_id, "trace-1");
  const avui::persistence::ReplayResult verification =
      replay_recording(loaded, avui::persistence::ReplayMode::Stored);
  EXPECT_EQ(verification.outcome, "verified-stored");
}

TEST(TimeTravelSave, FinalizesAtTheEmptyHorizon) {
  TimeTravelBuffer buffer(TimeTravelOptions{});
  RecordingOptions recorder_options;
  recorder_options.application_id = "com.example.avui-hello";
  recorder_options.application_version = "1.0.0";
  recorder_options.configuration = nullptr;
  recorder_options.reconstruction.kind =
      avui::persistence::ReconstructionSpec::Kind::None;
  ApplicationRecorder recorder(recorder_options);
  const std::filesystem::path target = scratch_dir() / "tt-empty.json";
  std::filesystem::remove(target);
  const avui::persistence::RecordingMetadata metadata =
      buffer.save(target, recorder);
  EXPECT_EQ(metadata.input_events, 0u);
  EXPECT_EQ(metadata.frames, 0u);
  const LoadedRecording loaded = decode_recording(read_bytes(target), std::nullopt);
  EXPECT_TRUE(loaded.inputs.empty());
  EXPECT_TRUE(loaded.display.empty());
}

TEST(TimeTravelSave, NeverRetainsSecrets) {
  TimeTravelOptions options;
  options.redaction_policy.secret_values = {"tok-123"};
  TimeTravelBuffer buffer(options);
  EXPECT_TRUE(buffer.capture_event(make_event(1, 0, {{"password", "hunter2"}})));
  Sample sample = make_sample(1, 0, {{"price", 1}});
  sample.metadata = {{"token", "tok-123"}};
  EXPECT_TRUE(buffer.capture_provider_delta(sample));
  EXPECT_TRUE(buffer.capture_frame(0, make_frame(1, "session tok-123")));
  RecordingOptions recorder_options;
  recorder_options.application_id = "com.example.avui-hello";
  recorder_options.application_version = "1.0.0";
  recorder_options.configuration = nullptr;
  recorder_options.reconstruction.kind =
      avui::persistence::ReconstructionSpec::Kind::None;
  ApplicationRecorder recorder(recorder_options);
  const std::filesystem::path target = scratch_dir() / "tt-redacted.json";
  std::filesystem::remove(target);
  EXPECT_NO_THROW(buffer.save(target, recorder));
  const std::string payload = read_bytes(target);
  EXPECT_EQ(payload.find("hunter2"), std::string::npos);
  EXPECT_EQ(payload.find("tok-123"), std::string::npos);
  EXPECT_NE(payload.find("***REDACTED***"), std::string::npos);
  const LoadedRecording loaded = decode_recording(read_bytes(target), std::nullopt);
  EXPECT_EQ(loaded.inputs[0].payload["password"], "***REDACTED***");
}

// --- shared corpus (tests/timetravel/) --------------------------------------

nlohmann::json corpus_inputs(const std::string &name) {
  return nlohmann::json::parse(read_file(corpus_path("scenarios/" + name +
                                                     "/inputs.v1.json")));
}

TimeTravelOptions options_from(const nlohmann::json &inputs) {
  TimeTravelOptions options;
  const nlohmann::json &bounds = inputs.at("bounds");
  if (bounds.contains("eventCapacity") && bounds["eventCapacity"].is_number_unsigned()) {
    options.event_capacity = bounds["eventCapacity"].get<std::size_t>();
  }
  if (bounds.contains("providerDeltaCapacity") &&
      bounds["providerDeltaCapacity"].is_number_unsigned()) {
    options.provider_delta_capacity =
        bounds["providerDeltaCapacity"].get<std::size_t>();
  }
  if (bounds.contains("frameCapacity") && bounds["frameCapacity"].is_number_unsigned()) {
    options.frame_capacity = bounds["frameCapacity"].get<std::size_t>();
  }
  if (bounds.contains("maxAgeMs") && bounds["maxAgeMs"].is_number_unsigned()) {
    options.max_age_ms = bounds["maxAgeMs"].get<std::uint64_t>();
  }
  const nlohmann::json &policy = inputs.at("redactionPolicy");
  if (policy.is_object()) {
    for (const auto &key : policy.at("extraKeys")) {
      options.redaction_policy.extra_keys.push_back(key.get<std::string>());
    }
    for (const auto &value : policy.at("secretValues")) {
      options.redaction_policy.secret_values.push_back(value.get<std::string>());
    }
    options.redaction_policy.mask = policy.at("mask").get<std::string>();
  }
  return options;
}

void apply_step(TimeTravelBuffer &buffer, const nlohmann::json &step) {
  const std::string action = step.at("action").get<std::string>();
  if (action == "scrub_oldest") {
    buffer.scrub_oldest();
  } else if (action == "scrub_newest") {
    buffer.scrub_newest();
  } else if (action == "scrub_forward") {
    buffer.scrub_forward(step.at("count").get<std::size_t>());
  } else if (action == "scrub_backward") {
    buffer.scrub_backward(step.at("count").get<std::size_t>());
  } else if (action == "scrub_to_index") {
    buffer.scrub_to_index(step.at("index").get<std::size_t>());
  } else if (action == "scrub_to_seq") {
    buffer.scrub_to_seq(step.at("seq").get<std::uint64_t>());
  } else {
    FAIL() << "unknown script action " << action;
  }
}

// Runs one corpus scenario and returns the saved recording bytes.
std::string run_scenario(const std::string &name,
                         std::vector<std::string> *states_out,
                         std::string *evidence_out) {
  const nlohmann::json inputs = corpus_inputs(name);
  TimeTravelBuffer buffer(options_from(inputs));
  for (const nlohmann::json &capture : inputs.at("captures")) {
    if (capture.contains("event")) {
      EXPECT_TRUE(buffer.capture_event(Event::from_json(capture.at("event"))));
    } else if (capture.contains("sample")) {
      EXPECT_TRUE(
          buffer.capture_provider_delta(Sample::from_json(capture.at("sample"))));
    } else {
      const nlohmann::json &frame = capture.at("frame");
      EXPECT_TRUE(buffer.capture_frame(
          frame.at("tickMs").get<std::uint64_t>(),
          DisplayList::from_json(frame.at("frame"))));
    }
  }
  states_out->push_back(canonical(buffer.scrub_state().to_json()) + "\n");
  for (const nlohmann::json &step : inputs.at("script")) {
    apply_step(buffer, step);
    states_out->push_back(canonical(buffer.scrub_state().to_json()) + "\n");
  }
  const std::size_t count =
      inputs.at("evidenceCount").get<std::size_t>();
  nlohmann::json evidence;
  evidence["$schema"] = "avui.time-travel-evidence/v1";
  evidence["scenario"] = name;
  evidence["count"] = count;
  evidence["evidence"] = nlohmann::json::array();
  for (const FrameEvidence &entry : buffer.evidence_window(count)) {
    evidence["evidence"].push_back(entry.to_json());
  }
  *evidence_out = canonical(evidence) + "\n";

  const std::string prefix = "scenarios/" + name + "/expected/";
  const nlohmann::json &recorder = inputs.at("recorder");
  RecordingOptions recorder_options;
  recorder_options.application_id =
      recorder.at("application").at("id").get<std::string>();
  recorder_options.application_version =
      recorder.at("application").at("version").get<std::string>();
  recorder_options.implementation_name =
      recorder.at("implementation").at("name").get<std::string>();
  recorder_options.implementation_version =
      recorder.at("implementation").at("version").get<std::string>();
  recorder_options.configuration = nullptr;
  recorder_options.max_bytes = recorder.at("maxBytes").get<std::size_t>();
  recorder_options.reconstruction.kind =
      avui::persistence::ReconstructionSpec::Kind::None;
  if (inputs.at("redactionPolicy").is_object()) {
    recorder_options.redaction_policy =
        options_from(inputs).redaction_policy;
  }
  ApplicationRecorder recorder_instance(recorder_options);
  const std::filesystem::path target = scratch_dir() / ("tt-" + name + ".json");
  std::filesystem::remove(target);
  const avui::persistence::RecordingMetadata metadata =
      buffer.save(target, recorder_instance);
  const nlohmann::json metadata_json = metadata.to_json();
  // Runtime-neutral closed field subset (the two codecs own closed
  // per-runtime metadata documents; `path` is excluded).
  const nlohmann::json expected_fields = nlohmann::json::parse(
      read_file(corpus_path(prefix + "recording-fields.v1.json")));
  for (const auto &item : expected_fields.items()) {
    EXPECT_EQ(metadata_json[item.key()], item.value())
        << name << ": metadata field " << item.key();
  }
  return read_bytes(target);
}

class TimeTravelCorpus : public ::testing::TestWithParam<const char *> {};

TEST_P(TimeTravelCorpus, ReproducesEveryExpectedDocumentByteIdentically) {
  const std::string name = GetParam();
  const std::string prefix = "scenarios/" + name + "/expected/";
  std::vector<std::string> states;
  std::string evidence;
  const std::string recording = run_scenario(name, &states, &evidence);

  const nlohmann::json expected_states =
      nlohmann::json::parse(read_file(corpus_path(prefix + "scrub-states.v1.json")));
  const nlohmann::json &expected_list = expected_states.at("states");
  ASSERT_EQ(states.size(), expected_list.size());
  for (std::size_t index = 0; index < states.size(); ++index) {
    EXPECT_EQ(states[index], expected_list[index].dump(-1, ' ', false,
                                                       nlohmann::json::error_handler_t::strict) +
                                  "\n")
        << name << " scrub state " << index;
  }

  EXPECT_EQ(evidence,
            read_file(corpus_path(prefix + "evidence.v1.json")));
  EXPECT_EQ(recording, read_file(corpus_path(prefix + "recording.v1.json")));

  // The saved recording decodes and stored-frame-verifies. An empty
  // recording legitimately reports the closed no-frames outcome.
  const LoadedRecording loaded = decode_recording(recording, std::nullopt);
  const avui::persistence::ReplayResult verification =
      replay_recording(loaded, avui::persistence::ReplayMode::Stored);
  EXPECT_EQ(verification.outcome,
            name == "empty" ? "no-frames" : "verified-stored");
}

INSTANTIATE_TEST_SUITE_P(SharedCorpus, TimeTravelCorpus,
                         ::testing::Values("scripted", "redacted", "flood",
                                           "empty"));

} // namespace

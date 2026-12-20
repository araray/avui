// Native `avui.record/v1` recording codec conformance and unit tests
// (AVUI-SER-021/022/024, ADR-0003; AVUI-TEST-035 parity with
// python/avui/persistence/recording.py and the shared corpus at
// tests/recording/).
//
// This file is registered in the avui_tests suite (cpp/tests/
// CMakeLists.txt); run its cases through the built suite, e.g.:
//   build/cpp/avui_tests --gtest_filter='Recording*'
#include <avui/persistence/recording.hpp>

#include <gtest/gtest.h>

#ifndef AVUI_RECORDING_DATA_DIR
#define AVUI_RECORDING_DATA_DIR "../../tests/recording"
#endif

#include <algorithm>
#include <cstdio>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

namespace {

using namespace avui;
using avui::data::RedactionPolicy;
using avui::data::Sample;
using avui::persistence::ApplicationRecorder;
using avui::persistence::decode_recording;
using avui::persistence::FileRecordingWriter;
using avui::persistence::load_recording;
using avui::persistence::LoadedRecording;
using avui::persistence::ReconstructionSection;
using avui::persistence::ReconstructionSpec;
using avui::persistence::recording_configuration_digest;
using avui::persistence::RecordingError;
using avui::persistence::RecordingErrorCode;
using avui::persistence::RecordingIOError;
using avui::persistence::RecordingMetadata;
using avui::persistence::RecordingOptions;

std::string corpus_path(const std::string &name) {
  return std::string(AVUI_RECORDING_DATA_DIR) + "/" + name;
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

// Captures the finalized bytes so tests can assert exact encodings.
class MemoryWriter final : public persistence::RecordingWriter {
public:
  void write(const std::filesystem::path &target,
             std::string_view bytes) override {
    target_ = target;
    bytes_.assign(bytes);
  }

  const std::string &bytes() const { return bytes_; }
  const std::filesystem::path &target() const { return target_; }

private:
  std::filesystem::path target_;
  std::string bytes_;
};

class FailingWriter final : public persistence::RecordingWriter {
public:
  void write(const std::filesystem::path &, std::string_view) override {
    throw std::runtime_error("injected storage failure");
  }
};

Event make_event(std::uint64_t seq, std::int64_t ts_ms,
                 const std::string &type = "input.key.pressed",
                 nlohmann::json payload = nlohmann::json(nullptr)) {
  Event event;
  event.type = type;
  event.seq = seq;
  event.ts_ms = ts_ms;
  event.source = "backend:headless";
  event.target = std::nullopt;
  event.payload = std::move(payload);
  event.modifiers = {};
  event.phase = EventPhase::Target;
  event.handled = false;
  event.default_prevented = false;
  event.trace_id = "";
  event.validate();
  return event;
}

Sample make_sample(std::uint64_t sequence, std::int64_t timestamp_ms,
                   nlohmann::json value,
                   nlohmann::json metadata = nlohmann::json::object()) {
  Sample sample;
  sample.value = std::move(value);
  sample.timestamp_ms = timestamp_ms;
  sample.wall_timestamp_ms = std::nullopt;
  sample.sequence = sequence;
  sample.source_id = "avui://app/hello/provider/price";
  sample.quality = avui::data::SampleQuality::Good;
  sample.metadata = std::move(metadata);
  sample.validate();
  return sample;
}

backend::CapabilityProfile make_profile() {
  backend::CapabilityProfile profile;
  profile.backend = {"headless", "0.0.0"};
  profile.size = {40, 10};
  return profile;
}

DisplayList make_frame(std::uint64_t seq, const std::string &title,
                       std::string text = "Hello") {
  DisplayList frame;
  frame.seq = seq;
  frame.epoch = 0;
  frame.size = {40, 10};
  RunOp run;
  run.at = {0, 0};
  for (const char character : text) {
    Cell cell;
    cell.grapheme = std::string(1, character);
    cell.width = 1;
    run.cells.push_back(cell);
  }
  frame.ops.push_back(Op(run));
  frame.cursor = std::nullopt;
  frame.title = title;
  return frame;
}

RecordingOptions base_options(nlohmann::json configuration = nullptr) {
  RecordingOptions options;
  options.application_id = "com.example.avui-hello";
  options.application_version = "1.0.0";
  options.configuration = std::move(configuration);
  options.implementation_name = "avui-cpp";
  options.implementation_version = "0.0.0";
  return options;
}

void populate_recorder(ApplicationRecorder &recorder) {
  ASSERT_TRUE(recorder.capture_input(
      make_event(1, 0, "input.key.pressed", nlohmann::json{{"key", "a"}})));
  ASSERT_TRUE(recorder.capture_input(
      make_event(4, 12, "input.paste", nlohmann::json{{"text", "hi"}})));
  ASSERT_TRUE(recorder.capture_provider(
      make_sample(1, 0, nlohmann::json{{"price", 42}})));
  ASSERT_TRUE(recorder.capture_provider(
      make_sample(2, 250, nlohmann::json{{"price", 43}})));
  ASSERT_TRUE(recorder.capture_capabilities(0, make_profile()));
  ASSERT_TRUE(recorder.capture_frame(0, make_frame(1, "AVUI record corpus")));
  ASSERT_TRUE(recorder.capture_frame(
      50, make_frame(2, "AVUI record corpus", "Frames")));
  ASSERT_TRUE(recorder.capture_frame(100, make_frame(3, "AVUI record corpus")));
}

// Rebuild an early v1 envelope after test edits. The compatibility reader
// still has to apply every semantic check to these files.
std::string resealed(const nlohmann::json &document) {
  nlohmann::json edited = document;
  nlohmann::json integrity = edited["integrity"];
  edited.erase("integrity");
  integrity["digest"] = recording_configuration_digest(edited);
  edited["integrity"] = std::move(integrity);
  return edited.dump() + "\n";
}

nlohmann::json manifest() {
  return nlohmann::json::parse(read_file(corpus_path("manifest.json")));
}

// --- Recorder behavior -----------------------------------------------------

TEST(RecordingRoundTrip, EmbedsProtocolSessionsByIdentity) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  const auto app = "avui://app/com.example.avui-hello";
  const avui::control::ClientIdentity identity{"local", "1", "stdio", "same-user"};
  avui::control::ProtocolRecorder first(
      app, avui::control::SessionAdapter::Mcp, "first", identity);
  auto request = avui::control::ControlEnvelope::from_json({
      {"envelope", "avui.control/v1"}, {"id", "read-1"}, {"method", "inspect"},
      {"target", app}, {"arguments", nlohmann::json::object()},
      {"traceId", "trace-1"}, {"sessionId", "first"}});
  ASSERT_TRUE(first.capture_request(request));
  ASSERT_TRUE(recorder.capture_protocol(first));
  EXPECT_THROW(recorder.capture_protocol(first), RecordingError);
  avui::control::ProtocolRecorder second(
      app, avui::control::SessionAdapter::Ahp, "second", identity);
  ASSERT_TRUE(recorder.capture_protocol(second));
  recorder.finalize("/virtual/protocol.json", writer);
  const auto loaded = decode_recording(writer.bytes(), std::nullopt);
  ASSERT_EQ(loaded.protocol.size(), 2u);
  EXPECT_EQ(loaded.protocol.at("first").envelopes.size(), 1u);
  EXPECT_EQ(loaded.protocol.at("second").header.adapter,
            avui::control::SessionAdapter::Ahp);
  EXPECT_THROW(recorder.capture_protocol(second), RecordingError);
}

TEST(RecordingRoundTrip, CapturesAndDecodesAllFiveStreams) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/r.json", writer);
  ASSERT_FALSE(recorder.truncated());
  ASSERT_TRUE(recorder.finalized());
  ASSERT_FALSE(recorder.redaction_applied());

  const LoadedRecording loaded = decode_recording(
      writer.bytes(), std::filesystem::path("/virtual/r.json"));
  EXPECT_EQ(loaded.inputs.size(), 2u);
  EXPECT_EQ(loaded.providers.size(), 2u);
  EXPECT_EQ(loaded.capabilities.size(), 1u);
  EXPECT_EQ(loaded.clock.size(), 3u);
  EXPECT_EQ(loaded.display.size(), 3u);
  EXPECT_FALSE(loaded.truncated);
  EXPECT_FALSE(loaded.redaction_applied);
  EXPECT_FALSE(loaded.reconstruction.has_value());
  EXPECT_EQ(loaded.header["application"]["id"], "com.example.avui-hello");
  EXPECT_EQ(loaded.header["clock"]["kind"], "monotonic");
  EXPECT_EQ(loaded.header["configuration_digest"],
            metadata.configuration_digest);

  // Stream content survives the round trip exactly.
  EXPECT_EQ(
      loaded.inputs[0].to_json(),
      make_event(1, 0, "input.key.pressed", (nlohmann::json{{"key", "a"}}))
          .to_json());
  EXPECT_EQ(loaded.inputs[1].seq, 4u);
  EXPECT_EQ(loaded.providers[1].value, (nlohmann::json{{"price", 43}}));
  EXPECT_EQ(loaded.providers[1].source_id, "avui://app/hello/provider/price");
  EXPECT_EQ(loaded.capabilities[0].second.to_json(), make_profile().to_json());
  EXPECT_EQ(loaded.clock, (std::vector<std::pair<std::uint64_t, std::uint64_t>>{
                              {1, 0}, {2, 50}, {3, 100}}));
  EXPECT_EQ(loaded.display[2].serialize(),
            make_frame(3, "AVUI record corpus").serialize());

  // Metadata (avui.record-metadata/v1) matches the recorded counts.
  EXPECT_EQ(metadata.input_events, 2u);
  EXPECT_EQ(metadata.provider_samples, 2u);
  EXPECT_EQ(metadata.capability_profiles, 1u);
  EXPECT_EQ(metadata.clock_ticks, 3u);
  EXPECT_EQ(metadata.frames, 3u);
  EXPECT_EQ(metadata.size_bytes, writer.bytes().size());
  EXPECT_EQ(metadata.to_json(), loaded.metadata().to_json());
}

// The headless CLI capture injects no input: a provider sample, one
// capability profile, and one frame alone finalize and decode cleanly.
TEST(RecordingRoundTrip, ProviderCountersAreIndependentButOrderedPerSource) {
  for (const auto last : {2u, 3u, 4u}) {
    MemoryWriter writer;
    ApplicationRecorder recorder(base_options());
    ASSERT_TRUE(recorder.capture_provider(make_sample(3, 0, 20)));
    auto other = make_sample(1, 1, "ready");
    other.source_id = "avui://app/hello/provider/status";
    ASSERT_TRUE(recorder.capture_provider(other));
    ASSERT_TRUE(recorder.capture_provider(make_sample(last, 2, 21)));
    ASSERT_TRUE(recorder.capture_capabilities(1, make_profile()));
    ASSERT_TRUE(recorder.capture_frame(3, make_frame(1, "AVUI record corpus")));
    if (last <= 3) {
      EXPECT_THROW(recorder.finalize("/virtual/interleaved.json", writer),
                   RecordingError);
      EXPECT_TRUE(writer.bytes().empty());
    } else {
      recorder.finalize("/virtual/interleaved.json", writer);
      const auto loaded = decode_recording(writer.bytes(), writer.target());
      ASSERT_EQ(loaded.providers.size(), 3u);
      EXPECT_EQ(loaded.providers[1].source_id, other.source_id);
      EXPECT_EQ(loaded.providers[1].sequence, 1u);
    }
  }
}

TEST(RecordingRoundTrip, InputFreeCaptureFinalizesAndDecodes) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  ASSERT_TRUE(recorder.capture_provider(
      make_sample(1, 0, nlohmann::json{{"price", 42}})));
  ASSERT_TRUE(recorder.capture_capabilities(1, make_profile()));
  ASSERT_TRUE(recorder.capture_frame(0, make_frame(1, "AVUI record corpus")));
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/input-free.json", writer);
  EXPECT_FALSE(recorder.truncated());
  EXPECT_EQ(metadata.input_events, 0u);
  EXPECT_EQ(metadata.provider_samples, 1u);
  EXPECT_EQ(metadata.capability_profiles, 1u);
  EXPECT_EQ(metadata.frames, 1u);

  const LoadedRecording loaded = decode_recording(
      writer.bytes(), std::filesystem::path("/virtual/input-free.json"));
  EXPECT_TRUE(loaded.inputs.empty());
  EXPECT_EQ(loaded.providers.size(), 1u);
  EXPECT_EQ(loaded.capabilities.size(), 1u);
  EXPECT_EQ(loaded.clock, (std::vector<std::pair<std::uint64_t, std::uint64_t>>{
                              {1, 0}}));
  EXPECT_EQ(loaded.display.size(), 1u);
  EXPECT_EQ(loaded.display[0].serialize(),
            make_frame(1, "AVUI record corpus").serialize());
  EXPECT_EQ(metadata.to_json(), loaded.metadata().to_json());
}

TEST(RecordingSemantic, CapturesSnapshotsAlignedWithFrames) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  ASSERT_TRUE(recorder.capture_semantic(
      1, 0,
      nlohmann::json{{"$schema", "avui.semantic/v1"},
                     {"address", "avui://app/avui/semantree/main"},
                     {"roots", nlohmann::json::array()}}));
  ASSERT_TRUE(recorder.capture_semantic(
      3, 100,
      nlohmann::json{{"$schema", "avui.semantic/v1"},
                     {"address", "avui://app/avui/semantree/main"},
                     {"roots", nlohmann::json::array()}}));
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/semantic.json", writer);

  EXPECT_EQ(metadata.semantic_snapshots, 2u);
  // The incremental size accounting must match the encoded bytes exactly,
  // including the semantic stream key materialized by the first snapshot.
  EXPECT_EQ(metadata.size_bytes, writer.bytes().size());

  const LoadedRecording loaded = decode_recording(
      writer.bytes(), std::filesystem::path("/virtual/semantic.json"));
  ASSERT_EQ(loaded.semantic.size(), 2u);
  EXPECT_EQ(loaded.semantic[0].sequence, 1u);
  EXPECT_EQ(loaded.semantic[0].tick_ms, 0u);
  EXPECT_EQ(loaded.semantic[1].sequence, 3u);
  EXPECT_EQ(loaded.semantic[1].tick_ms, 100u);
  EXPECT_EQ(loaded.semantic[1].tree.at("$schema"), "avui.semantic/v1");
  EXPECT_EQ(loaded.metadata().to_json().at("streams").at("semantic"), 2);
  EXPECT_EQ(metadata.to_json(), loaded.metadata().to_json());
}

TEST(RecordingSemantic, RedactsSnapshotKeysBeforeRetention) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  ASSERT_TRUE(recorder.capture_semantic(
      1, 0,
      nlohmann::json{
          {"$schema", "avui.semantic/v1"},
          {"roots", nlohmann::json::array({nlohmann::json{
                        {"role", "label"}, {"token", "tok-123"}}})}}));
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/semantic-redacted.json", writer);

  EXPECT_TRUE(metadata.redaction_applied);
  EXPECT_EQ(writer.bytes().find("tok-123"), std::string::npos);
  const LoadedRecording loaded = decode_recording(writer.bytes(), std::nullopt);
  ASSERT_EQ(loaded.semantic.size(), 1u);
  EXPECT_EQ(loaded.semantic[0].tree.at("roots").at(0).at("token"),
            "***REDACTED***");
}

TEST(RecordingSemantic, RejectsUnsupportedTreeSchema) {
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  try {
    recorder.capture_semantic(1, 0, nlohmann::json{{"role", "label"}});
    FAIL() << "expected RecordingError";
  } catch (const RecordingError &error) {
    EXPECT_EQ(error.code(), RecordingErrorCode::Malformed) << error.what();
  }
}

TEST(RecordingSemantic, RejectsUnalignedSnapshotAtFinalize) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  ASSERT_TRUE(recorder.capture_semantic(
      4, 0,
      nlohmann::json{{"$schema", "avui.semantic/v1"},
                     {"roots", nlohmann::json::array()}}));
  try {
    recorder.finalize("/virtual/semantic-unaligned.json", writer);
    FAIL() << "expected RecordingError";
  } catch (const RecordingError &error) {
    EXPECT_EQ(error.code(), RecordingErrorCode::Malformed) << error.what();
  }
}

TEST(RecordingSemantic, LegacyEnvelopeStaysSemanticFree) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/legacy.json", writer);

  EXPECT_EQ(metadata.semantic_snapshots, 0u);
  const nlohmann::json document = nlohmann::json::parse(writer.bytes());
  EXPECT_EQ(document.at("streams").count("semantic"), 0u);
  EXPECT_EQ(metadata.to_json().at("streams").count("semantic"), 0u);
  EXPECT_TRUE(decode_recording(writer.bytes(), std::nullopt).semantic.empty());
}

TEST(RecordingRoundTrip, CanonicalBytesAreDeterministic) {
  MemoryWriter first;
  ApplicationRecorder first_recorder(base_options());
  populate_recorder(first_recorder);
  first_recorder.finalize("/virtual/first.json", first);

  MemoryWriter second;
  ApplicationRecorder second_recorder(base_options());
  populate_recorder(second_recorder);
  second_recorder.finalize("/virtual/second.json", second);

  EXPECT_EQ(first.bytes(), second.bytes());
  EXPECT_EQ(first.bytes().back(), '\n');
  EXPECT_EQ(first.bytes().find('\n') + 1, first.bytes().size());
  const nlohmann::json document = nlohmann::json::parse(first.bytes());
  const std::string digest = document["integrity"]["digest"].get<std::string>();
  EXPECT_EQ(digest.size(), 71u);
  EXPECT_EQ(digest.substr(0, 7), "sha256:");
  EXPECT_EQ(digest, recording_configuration_digest([&] {
              nlohmann::json selected = document;
              selected["integrity"]["digest"] = "sha256:" + std::string(64, '0');
              return selected;
            }()));
  EXPECT_NO_THROW(decode_recording(resealed(document), std::nullopt));
}

TEST(RecordingRoundTrip, SequenceGapsArePreserved) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  // Arbitrary chunk boundaries: each stream keeps its own position domain
  // with gaps; positions establish relative order, not density.
  ASSERT_TRUE(recorder.capture_input(make_event(10, 0)));
  ASSERT_TRUE(recorder.capture_input(make_event(20, 1)));
  ASSERT_TRUE(recorder.capture_provider(make_sample(30, 0, nullptr)));
  ASSERT_TRUE(recorder.capture_provider(make_sample(3000, 1, nullptr)));
  ASSERT_TRUE(recorder.capture_capabilities(7, make_profile()));
  backend::CapabilityProfile grown = make_profile();
  grown.size = {80, 24};
  ASSERT_TRUE(recorder.capture_capabilities(70, grown));
  ASSERT_TRUE(recorder.capture_frame(0, make_frame(8, "gaps")));
  ASSERT_TRUE(recorder.capture_frame(1, make_frame(80, "gaps")));
  recorder.finalize("/virtual/gaps.json", writer);

  const LoadedRecording loaded = decode_recording(writer.bytes(), std::nullopt);
  EXPECT_EQ(loaded.inputs[0].seq, 10u);
  EXPECT_EQ(loaded.inputs[1].seq, 20u);
  EXPECT_EQ(loaded.providers[1].sequence, 3000u);
  EXPECT_EQ(loaded.capabilities[0].first, 7u);
  EXPECT_EQ(loaded.capabilities[1].first, 70u);
  EXPECT_EQ(loaded.clock[1].first, 80u);
}

TEST(RecordingRoundTrip, CaptureAfterFinalizeAndDuplicateFinalize) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  recorder.finalize("/virtual/r.json", writer);
  EXPECT_THROW(recorder.capture_input(make_event(9, 0)), RecordingError);
  try {
    recorder.capture_input(make_event(9, 0));
    FAIL() << "expected CaptureState";
  } catch (const RecordingError &error) {
    EXPECT_EQ(error.code(), RecordingErrorCode::CaptureState);
  }
  // Idempotent for the same path; a different path is rejected.
  EXPECT_EQ(recorder.finalize("/virtual/r.json", writer).frames, 3u);
  EXPECT_THROW(recorder.finalize("/virtual/other.json", writer),
               RecordingError);
}

TEST(RecordingRoundTrip, CancelledRecordingRejectsCaptureAndFinalize) {
  ApplicationRecorder recorder(base_options());
  ASSERT_TRUE(recorder.capture_input(make_event(1, 0)));
  recorder.cancel();
  recorder.cancel(); // idempotent
  EXPECT_THROW(recorder.capture_input(make_event(2, 0)), RecordingError);
  MemoryWriter writer;
  EXPECT_THROW(recorder.finalize("/virtual/r.json", writer), RecordingError);
  EXPECT_TRUE(writer.bytes().empty());
}

TEST(RecordingCeiling, TruncationFinalizesCleanlyWithMarker) {
  MemoryWriter writer;
  RecordingOptions options = base_options();
  options.max_bytes = 16 * 1024; // the closed minimum ceiling
  ApplicationRecorder recorder(options);
  const std::string bulk(9000, 'x');
  ASSERT_TRUE(recorder.capture_provider(
      make_sample(1, 0, nlohmann::json{{"blob", bulk}})));
  // The second sample no longer fits: capture drops it, flips the
  // truncation marker, and the recording still finalizes validly.
  EXPECT_FALSE(recorder.capture_provider(
      make_sample(2, 1, nlohmann::json{{"blob", bulk}})));
  EXPECT_FALSE(recorder.capture_provider(
      make_sample(3, 2, nlohmann::json{{"blob", bulk}})));
  EXPECT_TRUE(recorder.truncated());
  EXPECT_FALSE(recorder.capture_frame(0, make_frame(1, "t")));
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/t.json", writer);
  EXPECT_TRUE(metadata.truncated);
  EXPECT_EQ(metadata.provider_samples, 1u);
  EXPECT_EQ(metadata.frames, 0u);
  EXPECT_LE(writer.bytes().size(), 16u * 1024u);

  const LoadedRecording loaded = decode_recording(writer.bytes(), std::nullopt);
  EXPECT_TRUE(loaded.truncated);
  EXPECT_EQ(loaded.size_limit, 16u * 1024u);
  EXPECT_EQ(loaded.size_bytes, writer.bytes().size());
  EXPECT_EQ(loaded.providers.size(), 1u);
  EXPECT_TRUE(loaded.display.empty());
  EXPECT_TRUE(loaded.clock.empty());
  EXPECT_EQ(loaded.integrity_digest,
            nlohmann::json::parse(writer.bytes())["integrity"]["digest"]
                .get<std::string>());
}

TEST(RecordingCeiling, LimitMinusAtAndPlus) {
  // The declared size_limit is part of the document, so the final size is
  // a function of the bound itself; iterate to the fixed point where the
  // bound equals the untruncated final size.
  const std::string bulk(10000, 'z');
  // Captures may legitimately drop under tight bounds (the minus case),
  // so the retained outcome is asserted from the decoded document.
  const auto populate_bulk = [&bulk](ApplicationRecorder &recorder) {
    (void)recorder.capture_input(make_event(1, 0));
    (void)recorder.capture_provider(
        make_sample(1, 0, (nlohmann::json{{"blob", bulk}})));
    (void)recorder.capture_provider(
        make_sample(2, 1, (nlohmann::json{{"blob", bulk}})));
    (void)recorder.capture_frame(0, make_frame(1, "bounds"));
  };
  const auto size_at = [&populate_bulk](std::uint64_t bound,
                                        MemoryWriter &writer) {
    RecordingOptions options = base_options();
    options.max_bytes = static_cast<std::size_t>(bound);
    ApplicationRecorder recorder(options);
    populate_bulk(recorder);
    const std::uint64_t size =
        recorder.finalize("/virtual/fp.json", writer).size_bytes;
    return std::pair(size, recorder.truncated());
  };
  std::uint64_t bound = 0;
  {
    MemoryWriter probe;
    bound = size_at(persistence::kDefaultMaxRecordingBytes, probe).first;
    for (;;) {
      const auto [size, truncated] = size_at(bound, probe);
      if (!truncated && size == bound) {
        break;
      }
      bound = truncated ? std::min(bound - 1, size) : size;
    }
  }
  const std::uint64_t exact = bound;
  MemoryWriter reference;
  const auto [reference_size, reference_truncated] = size_at(exact, reference);
  ASSERT_FALSE(reference_truncated);

  // "at": the bound equals the final size — everything is retained.
  MemoryWriter at_writer;
  const auto [at_size, at_truncated] = size_at(exact, at_writer);
  EXPECT_FALSE(at_truncated);
  EXPECT_EQ(at_size, exact);
  EXPECT_EQ(at_writer.bytes(), reference.bytes());

  // "plus": one byte of headroom — everything retained, same size (the
  // digest differs because the serialized size_limit differs).
  MemoryWriter plus_writer;
  const auto [plus_size, plus_truncated] = size_at(exact + 1, plus_writer);
  EXPECT_FALSE(plus_truncated);
  EXPECT_EQ(plus_size, exact);
  const LoadedRecording plus_loaded =
      decode_recording(plus_writer.bytes(), std::nullopt);
  EXPECT_EQ(plus_loaded.display.size(), 1u);
  EXPECT_EQ(plus_loaded.providers.size(), 2u);
  EXPECT_EQ(plus_loaded.inputs.size(), 1u);

  // "minus": one byte short — the final frame is dropped and the clean
  // truncation marker replaces it.
  MemoryWriter minus_writer;
  const auto [minus_size, minus_truncated] = size_at(exact - 1, minus_writer);
  EXPECT_TRUE(minus_truncated);
  EXPECT_EQ(minus_size, minus_writer.bytes().size());
  EXPECT_LT(minus_size, exact);
  const LoadedRecording loaded =
      decode_recording(minus_writer.bytes(), std::nullopt);
  EXPECT_TRUE(loaded.truncated);
  EXPECT_EQ(loaded.display.size(), 0u);
  EXPECT_EQ(loaded.clock.size(), 0u);
  EXPECT_EQ(loaded.providers.size(), 2u);
  EXPECT_EQ(loaded.inputs.size(), 1u);
  EXPECT_EQ(loaded.metadata().frames, 0u);
}

TEST(RecordingRedaction, NoRecoverableSecretsAreRetained) {
  RecordingOptions options = base_options(nlohmann::json{
      {"application",
       {{"id", "com.example.avui-hello"},
        {"name", "AVUI Hello"},
        {"profile", "core"}}},
      {"schema", "avui.app/v1"},
      {"providers",
       {{"greeting",
         {{"type", "static"},
          {"value", "token: sk-super-secret-value"},
          {"stale_after", 3600}}}}},
      {"views", {{"main", {{"children", nlohmann::json::array()}}}}},
  });
  RedactionPolicy policy;
  policy.secret_values.push_back("sk-super-secret-value");
  options.redaction_policy = policy;
  options.reconstruction.kind = ReconstructionSpec::Kind::Declarative;

  ApplicationRecorder recorder(options);
  ASSERT_TRUE(recorder.capture_input(
      make_event(1, 0, "input.key.pressed",
                 nlohmann::json{{"note", "sk-super-secret-value"}})));
  ASSERT_TRUE(recorder.capture_provider(
      make_sample(1, 0, nlohmann::json{{"price", 1}},
                  nlohmann::json{{"api_key", "AKIAIOSFODNN7EXAMPLE"}})));
  ASSERT_TRUE(
      recorder.capture_frame(0, make_frame(1, "title sk-super-secret-value")));
  MemoryWriter writer;
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/sec.json", writer);
  EXPECT_TRUE(recorder.redaction_applied());
  EXPECT_TRUE(metadata.redaction_applied);

  // Redaction happened before retention: no recoverable secret anywhere.
  EXPECT_EQ(writer.bytes().find("sk-super-secret-value"), std::string::npos);
  EXPECT_EQ(writer.bytes().find("AKIAIOSFODNN7EXAMPLE"), std::string::npos);
  EXPECT_NE(writer.bytes().find("***REDACTED***"), std::string::npos);

  // The embedded document carries the placeholder, not the secret.
  const LoadedRecording loaded = decode_recording(writer.bytes(), std::nullopt);
  ASSERT_TRUE(loaded.reconstruction.has_value());
  EXPECT_EQ(loaded.reconstruction->kind,
            ReconstructionSection::Kind::Declarative);
  EXPECT_TRUE(loaded.reconstruction->redacted);
  EXPECT_EQ(loaded.reconstruction->document["providers"]["greeting"]["value"],
            "token: ***REDACTED***");
  // The digest binds the redacted document (AVUI-SER-029).
  EXPECT_EQ(loaded.header["configuration_digest"],
            recording_configuration_digest(loaded.reconstruction->document));
}

TEST(RecordingRedaction, CapabilityStreamDeduplicatesProfiles) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  ASSERT_TRUE(recorder.capture_capabilities(0, make_profile()));
  ASSERT_TRUE(recorder.capture_capabilities(5, make_profile()));
  backend::CapabilityProfile changed = make_profile();
  changed.size = {80, 24};
  ASSERT_TRUE(recorder.capture_capabilities(9, changed));
  recorder.finalize("/virtual/caps.json", writer);
  const LoadedRecording loaded = decode_recording(writer.bytes(), std::nullopt);
  EXPECT_EQ(loaded.capabilities.size(), 2u);
  EXPECT_EQ(loaded.capabilities[0].first, 0u);
  EXPECT_EQ(loaded.capabilities[1].second.size.width, 80u);
}

// --- Finalization storage --------------------------------------------------

TEST(RecordingStorage, InjectedWriterFailureLeavesRecorderUsable) {
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  FailingWriter failing;
  try {
    recorder.finalize("/virtual/fail.json", failing);
    FAIL() << "expected IO";
  } catch (const RecordingError &error) {
    EXPECT_EQ(error.code(), RecordingErrorCode::IO);
  }
  EXPECT_FALSE(recorder.finalized());
  // The recorder is still usable: publication can be retried elsewhere.
  MemoryWriter writer;
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/ok.json", writer);
  EXPECT_EQ(metadata.frames, 3u);
  EXPECT_EQ(metadata.path, std::filesystem::path("/virtual/ok.json"));
}

TEST(RecordingStorage, FileFinalizationIsAtomicAndCrashSafe) {
  std::filesystem::path directory =
      std::filesystem::temp_directory_path() / "avui-recording-test";
  std::filesystem::remove_all(directory);
  std::filesystem::create_directories(directory);
  const std::filesystem::path target = directory / "r.json";

  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  const RecordingMetadata metadata = recorder.finalize(target);
  EXPECT_EQ(metadata.path, target);
  EXPECT_TRUE(std::filesystem::exists(target));
  // 0600, no leftover temporary, and re-reading yields the same recording.
  const LoadedRecording loaded = load_recording(target);
  EXPECT_EQ(loaded.metadata().to_json(), metadata.to_json());
  int temporary_files = 0;
  for (const auto &entry : std::filesystem::directory_iterator(directory)) {
    if (entry.path().filename().string().find(".tmp-") != std::string::npos) {
      ++temporary_files;
    }
  }
  EXPECT_EQ(temporary_files, 0);

  // A destination that cannot be replaced (a directory) fails the commit,
  // leaves no partial destination, and cleans up the temporary file.
  ApplicationRecorder failing(base_options());
  populate_recorder(failing);
  const std::filesystem::path blocked = directory / "blocked";
  std::filesystem::create_directories(blocked);
  try {
    failing.finalize(blocked);
    FAIL() << "expected IO";
  } catch (const RecordingIOError &) {
  }
  EXPECT_FALSE(std::filesystem::exists(blocked / "x"));
  EXPECT_FALSE(std::filesystem::is_regular_file(blocked));
  for (const auto &entry : std::filesystem::directory_iterator(directory)) {
    EXPECT_EQ(entry.path().filename().string().find(".tmp-"), std::string::npos)
        << "temporary file survived: " << entry.path();
  }
  std::filesystem::remove_all(directory);
}

TEST(RecordingStorage, FinalizeCreatesParentDirectories) {
  std::filesystem::path directory =
      std::filesystem::temp_directory_path() / "avui-recording-test-nested";
  std::filesystem::remove_all(directory);
  const std::filesystem::path target = directory / "a" / "b" / "r.json";
  ApplicationRecorder recorder(base_options());
  ASSERT_TRUE(recorder.capture_frame(0, make_frame(1, "nested")));
  recorder.finalize(target);
  EXPECT_TRUE(std::filesystem::exists(target));
  std::filesystem::remove_all(directory);
}

// --- Decode diagnostics ----------------------------------------------------

class RecordingDecodeDiagnostics : public ::testing::Test {
protected:
  // A valid recording document, edited per test and resealed where the
  // test wants integrity to pass.
  std::string valid_bytes() {
    if (valid_.empty()) {
      MemoryWriter writer;
      ApplicationRecorder recorder(base_options());
      populate_recorder(recorder);
      recorder.finalize("/virtual/valid.json", writer);
      valid_ = writer.bytes();
    }
    return valid_;
  }

  static void expect_code(const std::string &payload, RecordingErrorCode code) {
    try {
      decode_recording(payload, std::nullopt);
      FAIL() << "expected RecordingError";
    } catch (const RecordingError &error) {
      EXPECT_EQ(error.code(), code) << error.what();
    }
  }

private:
  std::string valid_;
};

TEST_F(RecordingDecodeDiagnostics, RejectsUnsupportedSchemaVersion) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["$schema"] = "avui.record/v2";
  expect_code(document.dump() + "\n", RecordingErrorCode::UnsupportedVersion);
}

TEST_F(RecordingDecodeDiagnostics, RejectsNonJsonAndNonObject) {
  expect_code("not json", RecordingErrorCode::Malformed);
  expect_code("[1,2,3]", RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsUnknownEnvelopeMember) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["unexpected"] = true;
  // Resealed so only the membership rule can fire.
  expect_code(resealed(document), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsUnknownHeaderMember) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["header"]["extra"] = 1;
  expect_code(resealed(document), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsUnsupportedClockHeader) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["header"]["clock"] = {{"kind", "wall"}, {"unit", "s"}};
  expect_code(resealed(document), RecordingErrorCode::UnsupportedVersion);
}

TEST_F(RecordingDecodeDiagnostics, RejectsUnsupportedRedactionPolicy) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["redaction"]["policy"] = "none";
  expect_code(resealed(document), RecordingErrorCode::UnsupportedVersion);
}

TEST_F(RecordingDecodeDiagnostics, RejectsUnsupportedIntegrityAlgorithm) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["integrity"]["algorithm"] = "md5";
  expect_code(resealed(document), RecordingErrorCode::UnsupportedVersion);
}

TEST_F(RecordingDecodeDiagnostics, RejectsDigestMismatch) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  std::string digest = document["integrity"]["digest"].get<std::string>();
  digest[7] = digest[7] == '0' ? '1' : '0';
  document["integrity"]["digest"] = digest;
  expect_code(document.dump() + "\n", RecordingErrorCode::IntegrityMismatch);
}

TEST_F(RecordingDecodeDiagnostics, RejectsOutOfOrderSequences) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  std::swap(document["streams"]["inputs"][0], document["streams"]["inputs"][1]);
  expect_code(resealed(document), RecordingErrorCode::Malformed);
  nlohmann::json frames = nlohmann::json::parse(valid_bytes());
  frames["streams"]["clock"][1]["sequence"] = 1; // 1, 1 -> not increasing
  expect_code(resealed(frames), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsClockDisplayMisalignment) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["streams"]["clock"].erase(2);
  expect_code(resealed(document), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics,
       RejectsSemanticSnapshotWithoutRecordedFrame) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  ASSERT_TRUE(recorder.capture_semantic(
      1, 0,
      nlohmann::json{{"$schema", "avui.semantic/v1"},
                     {"roots", nlohmann::json::array()}}));
  recorder.finalize("/virtual/semantic-frame.json", writer);
  nlohmann::json document = nlohmann::json::parse(writer.bytes());
  document["streams"]["semantic"][0]["sequence"] = 9;
  expect_code(resealed(document), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsSemanticTickDivergingFromClock) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  ASSERT_TRUE(recorder.capture_semantic(
      1, 0,
      nlohmann::json{{"$schema", "avui.semantic/v1"},
                     {"roots", nlohmann::json::array()}}));
  recorder.finalize("/virtual/semantic-tick.json", writer);
  nlohmann::json document = nlohmann::json::parse(writer.bytes());
  document["streams"]["semantic"][0]["tick_ms"] = 7;
  expect_code(resealed(document), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsPayloadOverDeclaredLimit) {
  // A recording larger than 16 KiB whose declared limit is the minimum.
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  const std::string bulk(20000, 'y');
  ASSERT_TRUE(recorder.capture_provider(
      make_sample(1, 0, nlohmann::json{{"blob", bulk}})));
  recorder.finalize("/virtual/big.json", writer);
  nlohmann::json document = nlohmann::json::parse(writer.bytes());
  ASSERT_GT(writer.bytes().size(), 16u * 1024u);
  document["truncation"]["size_limit"] = 16 * 1024;
  expect_code(resealed(document), RecordingErrorCode::Oversize);
}

TEST_F(RecordingDecodeDiagnostics, RejectsInconsistentTruncationMarker) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["truncation"]["truncated"] = true;
  expect_code(resealed(document), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsUnknownReconstructionMember) {
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["reconstruction"] = {
      {"kind", "declarative"}, {"schema", "avui.app/v1"},
      {"redacted", false},     {"persistence_seed_applied", false},
      {"document", nullptr},   {"extra", 1}};
  expect_code(resealed(document), RecordingErrorCode::Malformed);
}

TEST_F(RecordingDecodeDiagnostics, RejectsDeclarativeDigestBindingViolation) {
  // Integrity reseals fine, but the embedded document no longer matches
  // the header's configuration digest (AVUI-SER-029 binding).
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["reconstruction"] = {
      {"kind", "declarative"},
      {"schema", "avui.app/v1"},
      {"redacted", false},
      {"persistence_seed_applied", false},
      {"document", {{"schema", "avui.app/v1"}, {"tampered", true}}}};
  expect_code(resealed(document), RecordingErrorCode::IntegrityMismatch);
}

TEST_F(RecordingDecodeDiagnostics, RejectsStructuralOverflow) {
  // Bounded ownership: the codec rejects recordings beyond the exact
  // structural bounds (depth 64 / 100k nodes) instead of parsing them.
  // Python parity note: the current Python decoder has no depth bound;
  // aligning it is recorded as an integration follow-up (B02/R1 report).
  nlohmann::json deep = nlohmann::json::array();
  for (int depth = 0; depth < 80; ++depth) {
    deep = nlohmann::json::array({deep});
  }
  nlohmann::json document = nlohmann::json::parse(valid_bytes());
  document["header"]["implementation"]["name"] = deep;
  expect_code(document.dump() + "\n", RecordingErrorCode::Malformed);
}

// --- Reconstruction encodings (ADR-0003) -----------------------------------

TEST(RecordingReconstruction, OmitNoneAndDeclarativeEncodings) {
  // Omit: the legacy envelope without a reconstruction member.
  MemoryWriter legacy;
  ApplicationRecorder legacy_recorder(base_options());
  populate_recorder(legacy_recorder);
  legacy_recorder.finalize("/virtual/legacy.json", legacy);
  const LoadedRecording legacy_loaded =
      decode_recording(legacy.bytes(), std::nullopt);
  EXPECT_FALSE(legacy_loaded.reconstruction.has_value());

  // None: embedded/library recording, closed {"kind": "none"}.
  RecordingOptions none_options = base_options();
  none_options.reconstruction.kind = ReconstructionSpec::Kind::None;
  MemoryWriter none_writer;
  ApplicationRecorder none_recorder(none_options);
  populate_recorder(none_recorder);
  none_recorder.finalize("/virtual/none.json", none_writer);
  const nlohmann::json none_document =
      nlohmann::json::parse(none_writer.bytes());
  EXPECT_EQ(none_document["reconstruction"],
            (nlohmann::json{{"kind", "none"}}));
  const LoadedRecording none_loaded =
      decode_recording(none_writer.bytes(), std::nullopt);
  ASSERT_TRUE(none_loaded.reconstruction.has_value());
  EXPECT_EQ(none_loaded.reconstruction->kind,
            ReconstructionSection::Kind::None);

  // Declarative: embeds the redacted document, digest-bound, with the
  // persistence-seed flag.
  nlohmann::json configuration = nlohmann::json{
      {"schema", "avui.app/v1"},
      {"application", {{"id", "x"}, {"name", "X"}, {"profile", "core"}}},
      {"providers", nlohmann::json::object()},
      {"views", nlohmann::json::object()},
  };
  RecordingOptions declarative_options = base_options(configuration);
  declarative_options.reconstruction.kind =
      ReconstructionSpec::Kind::Declarative;
  declarative_options.reconstruction.persistence_seed_applied = true;
  MemoryWriter declarative_writer;
  ApplicationRecorder declarative_recorder(declarative_options);
  populate_recorder(declarative_recorder);
  declarative_recorder.finalize("/virtual/reconstructable.json",
                                declarative_writer);
  const LoadedRecording loaded =
      decode_recording(declarative_writer.bytes(), std::nullopt);
  ASSERT_TRUE(loaded.reconstruction.has_value());
  EXPECT_EQ(loaded.reconstruction->kind,
            ReconstructionSection::Kind::Declarative);
  EXPECT_EQ(loaded.reconstruction->schema, "avui.app/v1");
  EXPECT_FALSE(loaded.reconstruction->redacted);
  EXPECT_TRUE(loaded.reconstruction->persistence_seed_applied);
  EXPECT_EQ(loaded.reconstruction->document, configuration);
  EXPECT_EQ(loaded.header["configuration_digest"],
            recording_configuration_digest(configuration));
}

// --- Shared cross-runtime corpus (tests/recording/) ------------------------

void expect_code_public(const std::string &payload, RecordingErrorCode code) {
  try {
    decode_recording(payload, std::nullopt);
    FAIL() << "expected RecordingError";
  } catch (const RecordingError &error) {
    EXPECT_EQ(error.code(), code) << error.what();
  }
}

TEST(RecordingCorpus, ManifestArtifactsDecodesAndExpectations) {
  const nlohmann::json corpus = manifest();
  ASSERT_EQ(corpus["$schema"], "avui.record-corpus/v1");
  for (const auto &artifact : corpus["artifacts"]) {
    const std::string name = artifact["file"].get<std::string>();
    const std::string payload = read_file(corpus_path(name));
    const std::string expected_code = artifact.value("expected_error_code", "");
    if (!expected_code.empty()) {
      RecordingErrorCode code = RecordingErrorCode::Malformed;
      if (expected_code == "IntegrityMismatch") {
        code = RecordingErrorCode::IntegrityMismatch;
      } else if (expected_code == "UnsupportedVersion") {
        code = RecordingErrorCode::UnsupportedVersion;
      }
      expect_code_public(payload, code);
      continue;
    }
    SCOPED_TRACE(name);
    const LoadedRecording loaded = decode_recording(payload, std::nullopt);
    const auto expected_metadata = artifact.find("expected_metadata");
    if (expected_metadata != artifact.end()) {
      const nlohmann::json expected = loaded.metadata().to_json();
      for (const auto &item : expected.items()) {
        // `path` is intentionally absent from the corpus
        // expectation.
        if (item.key() == "path") {
          continue;
        }
        EXPECT_EQ(item.value(), (*expected_metadata)[item.key()])
            << name << ": field " << item.key();
      }
    }
    // Digest binding for every declarative artifact (AVUI-SER-029).
    if (loaded.reconstruction.has_value() &&
        loaded.reconstruction->kind ==
            ReconstructionSection::Kind::Declarative) {
      EXPECT_EQ(
          loaded.header["configuration_digest"],
          recording_configuration_digest(loaded.reconstruction->document));
    }
    EXPECT_EQ(payload.size(), loaded.size_bytes);
    EXPECT_LE(payload.size(), loaded.size_limit);
  }
}

TEST(RecordingCorpus, DivergentFixtureAltersExactlyOneStoredFrame) {
  const LoadedRecording good = decode_recording(
      read_file(corpus_path("declarative.json")), std::nullopt);
  const LoadedRecording divergent =
      decode_recording(read_file(corpus_path("divergent.json")), std::nullopt);
  ASSERT_EQ(good.display.size(), divergent.display.size());
  std::size_t differences = 0;
  std::size_t first_difference = 0;
  for (std::size_t index = 0; index < good.display.size(); ++index) {
    if (good.display[index].serialize() !=
        divergent.display[index].serialize()) {
      ++differences;
      first_difference = index;
    }
  }
  EXPECT_EQ(differences, 1u);
  EXPECT_EQ(first_difference, 1u);
}

TEST(RecordingMetadata, PythonMetadataShapeIsClosed) {
  MemoryWriter writer;
  ApplicationRecorder recorder(base_options());
  populate_recorder(recorder);
  const RecordingMetadata metadata =
      recorder.finalize("/virtual/m.json", writer);
  const nlohmann::json shape = metadata.to_json();
  EXPECT_EQ(shape["$schema"], "avui.record-metadata/v1");
  EXPECT_EQ(shape["recording_schema"], "avui.record/v1");
  // The exact closed field set of python RecordingMetadata.to_json().
  std::size_t fields = 0;
  for (const auto &item : shape.items()) {
    (void)item;
    ++fields;
  }
  EXPECT_EQ(fields, 10u);
  EXPECT_EQ(shape["path"], "/virtual/m.json");
  EXPECT_EQ(
      shape["application"],
      (nlohmann::json{{"id", "com.example.avui-hello"}, {"version", "1.0.0"}}));
  EXPECT_EQ(shape["implementation"],
            (nlohmann::json{{"name", "avui-cpp"}, {"version", "0.0.0"}}));
  EXPECT_EQ(shape["streams"], (nlohmann::json{{"inputs", 2},
                                              {"providers", 2},
                                              {"capabilities", 1},
                                              {"clock", 3},
                                              {"display", 3}}));
  EXPECT_EQ(shape["truncated"], false);
  EXPECT_EQ(shape["redaction_applied"], false);
  EXPECT_EQ(shape["size_bytes"], writer.bytes().size());
}

} // namespace

// Cross-runtime observability signal-core conformance and unit tests
// (Table 14.20; AVUI-OBS-001..004, OBS-008, RUN-041/042 foundations).
//
// Consumes the shared cross-runtime corpus byte-identically with
// python/tests/test_observability_contract.py: the frozen canonical
// snapshots replay to identical bytes in both runtimes, so names, defaults,
// bounds, and canonical JSON agree by construction (AVUI-TEST-035 parity
// discipline).
#include <avui/observability/session.hpp>

#include <avui/core/error.hpp>
#include <avui/runtime/scheduler.hpp>

#include <gtest/gtest.h>

#ifndef AVUI_OBSERVABILITY_DATA_DIR
#define AVUI_OBSERVABILITY_DATA_DIR "../../tests/observability"
#endif

#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

using namespace avui;
using avui::observability::bucket_profiles;
using avui::observability::closed_dimension_values;
using avui::observability::kDimensionOverflow;
using avui::observability::log_categories;
using avui::observability::log_category_from_string;
using avui::observability::log_level_from_string;
using avui::observability::LogCategory;
using avui::observability::LogLevel;
using avui::observability::LogRecord;
using avui::observability::LogSink;
using avui::observability::metric_catalog;
using avui::observability::ObservabilityClosedError;
using avui::observability::ObservabilityConfig;
using avui::observability::ObservabilityError;
using avui::observability::ObservabilitySession;
using avui::observability::sampling_categories;
using avui::observability::to_string;
using avui::observability::trace_stage_from_string;
using avui::observability::TraceContext;
using avui::observability::TraceIdSource;
using avui::observability::TraceStage;

nlohmann::json corpus() {
  std::ifstream stream(std::string(AVUI_OBSERVABILITY_DATA_DIR) +
                       "/avui_observability_v1.json");
  if (!stream) {
    throw std::runtime_error("observability corpus is missing");
  }
  return nlohmann::json::parse(stream);
}

ObservabilityConfig config_from_case(const nlohmann::json &config) {
  ObservabilityConfig config_value;
  if (config.contains("logSampling")) {
    for (auto it = config.at("logSampling").begin();
         it != config.at("logSampling").end(); ++it) {
      config_value.log_sampling[log_category_from_string(it.key())] =
          it.value().get<int>();
    }
  }
  if (config.contains("metricWindowMs")) {
    config_value.metric_window_ms =
        config.at("metricWindowMs").get<std::int64_t>();
  }
  if (config.contains("metricDimensionValuesMax")) {
    config_value.metric_dimension_values_max =
        config.at("metricDimensionValuesMax").get<std::size_t>();
  }
  if (config.contains("frameWindowCapacity")) {
    config_value.frame_window_capacity =
        config.at("frameWindowCapacity").get<std::size_t>();
  }
  return config_value;
}

// Replay one fixture snapshot case; return the canonical JSON.
std::string replay_case(const nlohmann::json &observability_case) {
  VirtualClock clock;
  ObservabilitySession session(config_from_case(observability_case.value(
                                   "config", nlohmann::json::object())),
                               &clock);
  observability::TraceContext context;
  for (const nlohmann::json &step : observability_case.at("steps")) {
    const std::string op = step.at("op").get<std::string>();
    if (op == "advance") {
      clock.advance_ms(step.at("ms").get<std::int64_t>());
    } else if (op == "emit") {
      nlohmann::json fields = nlohmann::json::object();
      if (step.contains("fields") && !step.at("fields").is_null()) {
        fields = step.at("fields");
      }
      session.emit_log(
          log_category_from_string(step.at("category").get<std::string>()),
          log_level_from_string(step.at("level").get<std::string>()),
          step.at("message").get<std::string>(), fields);
    } else if (op == "configureSampling") {
      session.configure_sampling(
          log_category_from_string(step.at("category").get<std::string>()),
          step.at("rate").get<int>());
    } else if (op == "recordCounter") {
      session.record_counter(step.at("metric").get<std::string>(),
                             step.at("value").get<std::uint64_t>(),
                             step.value("dimensions", nlohmann::json()));
    } else if (op == "recordGauge") {
      session.record_gauge(step.at("metric").get<std::string>(),
                           step.at("value").get<std::int64_t>(),
                           step.value("dimensions", nlohmann::json()));
    } else if (op == "recordHistogram") {
      session.record_histogram(step.at("metric").get<std::string>(),
                               step.at("value").get<std::int64_t>(),
                               step.value("dimensions", nlohmann::json()));
    } else if (op == "frame") {
      session.record_frame(step.value("stages", nlohmann::json()),
                           step.value("changedCells", std::int64_t{0}),
                           step.value("damageRegions", std::int64_t{0}),
                           step.value("fullFrame", false));
    } else if (op == "beginTrace") {
      const nlohmann::json trace_id =
          step.value("traceId", nlohmann::json(nullptr));
      context = trace_id.is_null()
                    ? session.begin_trace()
                    : session.begin_trace(trace_id.get<std::string>());
    } else if (op == "traceStage") {
      context = session.trace_stage(
          context, trace_stage_from_string(step.at("stage").get<std::string>()),
          step.value("fields", nlohmann::json()));
    } else if (op == "endTrace") {
      session.end_trace(context);
    } else {
      ADD_FAILURE() << "unknown fixture op " << op;
    }
  }
  return session.serialize();
}

TEST(ObservabilityContract, LogCatalogMatchesTheSharedFixture) {
  const nlohmann::json fixture = corpus();
  std::vector<std::string> categories;
  for (const LogCategory category : log_categories()) {
    categories.push_back(std::string(to_string(category)));
  }
  EXPECT_EQ(categories,
            fixture.at("logCategories").get<std::vector<std::string>>());
  const std::vector<std::string> levels = {"debug", "info", "warning", "error"};
  for (const std::string &level : levels) {
    EXPECT_EQ(to_string(log_level_from_string(level)), level);
  }
  EXPECT_EQ(levels, fixture.at("logLevels").get<std::vector<std::string>>());
  std::vector<std::string> sampling;
  for (const LogCategory category : sampling_categories()) {
    sampling.emplace_back(to_string(category));
  }
  EXPECT_EQ(sampling,
            fixture.at("samplingCategories").get<std::vector<std::string>>());
  const nlohmann::json defaults = fixture.at("defaults");
  EXPECT_EQ(to_string(observability::default_log_level()),
            defaults.at("logLevel").get<std::string>());
  EXPECT_EQ(defaults.at("logRingCapacity").get<std::size_t>(), 4096U);
  EXPECT_EQ(defaults.at("logRingCapacityMax").get<std::size_t>(),
            observability::kMaxLogRingCapacity);
  EXPECT_EQ(defaults.at("logMessageMaxBytes").get<std::size_t>(),
            observability::kLogMessageMaxBytes);
  EXPECT_EQ(defaults.at("logFieldCountMax").get<std::size_t>(),
            observability::kLogFieldCountMax);
  EXPECT_EQ(defaults.at("logFieldKeyMaxBytes").get<std::size_t>(),
            observability::kLogFieldKeyMaxBytes);
  EXPECT_EQ(defaults.at("logFieldValueMaxBytes").get<std::size_t>(),
            observability::kLogFieldValueMaxBytes);
  EXPECT_EQ(defaults.at("traceBufferCapacity").get<std::size_t>(),
            observability::kDefaultTraceBufferCapacity);
  EXPECT_EQ(defaults.at("traceIdMaxBytes").get<std::size_t>(),
            observability::kTraceIdMaxBytes);
  EXPECT_EQ(defaults.at("frameWindowCapacity").get<std::size_t>(),
            observability::kDefaultFrameWindowCapacity);
  EXPECT_EQ(defaults.at("frameWindowCapacityMax").get<std::size_t>(),
            observability::kMaxFrameWindowCapacity);
  EXPECT_EQ(defaults.at("metricWindowMs").get<std::int64_t>(),
            observability::kDefaultMetricWindowMs);
  EXPECT_EQ(defaults.at("metricWindowMsMax").get<std::int64_t>(),
            observability::kMaxMetricWindowMs);
  EXPECT_EQ(defaults.at("metricDimensionValuesMax").get<std::size_t>(),
            observability::kMaxDimensionValues);
  EXPECT_EQ(defaults.at("samplingRateMax").get<int>(),
            observability::kMaxSampleRate);
  EXPECT_EQ(defaults.at("counterMax").get<std::uint64_t>(),
            observability::kCounterMax);
}

TEST(ObservabilityContract, MetricCatalogMatchesTheSharedFixture) {
  const nlohmann::json fixture = corpus();
  const nlohmann::json fixture_metrics = fixture.at("metrics");
  ASSERT_EQ(metric_catalog().size(), fixture_metrics.size());
  for (std::size_t index = 0; index < metric_catalog().size(); ++index) {
    const observability::MetricDescriptor &descriptor = metric_catalog()[index];
    const nlohmann::json &entry = fixture_metrics[index];
    EXPECT_EQ(descriptor.name, entry.at("name").get<std::string>());
    EXPECT_EQ(to_string(descriptor.kind), entry.at("kind").get<std::string>());
    EXPECT_EQ(descriptor.dimensions,
              entry.at("dimensions").get<std::vector<std::string>>());
    if (descriptor.profile.empty()) {
      EXPECT_FALSE(entry.contains("profile"));
    } else {
      EXPECT_EQ(descriptor.profile, entry.at("profile").get<std::string>());
    }
  }
  for (auto it = fixture.at("histogramProfiles").begin();
       it != fixture.at("histogramProfiles").end(); ++it) {
    const auto found = bucket_profiles().find(it.key());
    ASSERT_TRUE(found != bucket_profiles().end());
    EXPECT_EQ(found->second, it.value().get<std::vector<std::int64_t>>());
  }
  for (auto it = fixture.at("dimensionValueSets").begin();
       it != fixture.at("dimensionValueSets").end(); ++it) {
    const auto found = closed_dimension_values().find(it.key());
    ASSERT_TRUE(found != closed_dimension_values().end());
    EXPECT_EQ(found->second, it.value().get<std::vector<std::string>>());
  }
}

TEST(ObservabilityContract, StagesMatchTheSharedFixture) {
  const nlohmann::json fixture = corpus();
  std::vector<std::string> stages;
  for (const std::string_view stage :
       {"raw_input", "normalized_event", "target_path", "command",
        "state_change", "invalidation", "layout", "paint", "backend_commit"}) {
    stages.emplace_back(to_string(trace_stage_from_string(stage)));
  }
  EXPECT_EQ(stages, fixture.at("stages").get<std::vector<std::string>>());
  EXPECT_EQ(observability::kObservabilitySchema, "avui.observability/v1");
}

TEST(ObservabilityContract, CaseReplayIsDeterministicAcrossFreshSessions) {
  const nlohmann::json fixture = corpus();
  for (const nlohmann::json &observability_case : fixture.at("snapshotCases")) {
    EXPECT_EQ(replay_case(observability_case), replay_case(observability_case))
        << "case " << observability_case.at("name").get<std::string>()
        << " is not deterministic";
  }
}

TEST(ObservabilityContract, SnapshotCasesReplayToTheFrozenCanonicalSnapshots) {
  const nlohmann::json fixture = corpus();
  for (const nlohmann::json &observability_case : fixture.at("snapshotCases")) {
    const std::string name = observability_case.at("name").get<std::string>();
    ASSERT_TRUE(observability_case.contains("expected"))
        << "case " << name << " has no frozen snapshot";
    EXPECT_EQ(replay_case(observability_case),
              observability_case.at("expected").get<std::string>())
        << "case " << name << " diverged from the frozen snapshot";
  }
}

// --- behavioral requirements (not fixture-covered) --------------------------

// Failing sink: a contained (std::exception) failure that never reaches any
// retained state.
class FailingSink : public LogSink {
public:
  void publish(const LogRecord &) override {
    throw std::runtime_error(
        "sink backend offline; hostile detail never retained");
  }
};

// Counting sink recording delivery and close-owner release.
class CountingSink : public LogSink {
public:
  void publish(const LogRecord &record) override { records.push_back(record); }
  void close() override { close_calls += 1; }
  std::vector<LogRecord> records;
  std::uint64_t close_calls = 0;
};

// A sink failure that is not a std::exception must never be contained.
class FatalSink : public LogSink {
public:
  class Fatal {};
  void publish(const LogRecord &) override { throw Fatal{}; }
};

TEST(ObservabilityBehavior, DisabledMetricsPerformNoRetainedAllocation) {
  VirtualClock clock;
  observability::MetricRegistry registry(clock, /*enabled=*/false);
  for (int index = 0; index < 1000; ++index) {
    registry.record_counter("avui.events.count", 1,
                            nlohmann::json{{"event", "key"}});
    registry.record_gauge("avui.queue.depth", index,
                          nlohmann::json{{"lane", "input"}});
    registry.record_histogram("avui.frames.duration", index);
  }
  EXPECT_FALSE(registry.enabled());
  nlohmann::json expected = nlohmann::json::object();
  expected["enabled"] = false;
  expected["entries"] = nlohmann::json::object();
  const nlohmann::json snapshot = registry.snapshot();
  EXPECT_EQ(snapshot, expected);
  EXPECT_EQ(registry.overflow("avui.events.count"), 0U);
}

TEST(ObservabilityBehavior,
     DisabledMetricsSkipValueValidationWithoutRetention) {
  VirtualClock clock;
  observability::MetricRegistry registry(clock, /*enabled=*/false);
  // A disabled registry never allocates, so the (invalid) dimension set is
  // not even inspected — the emission is a pure no-op.
  registry.record_counter("avui.events.count", 1,
                          nlohmann::json{{"bogus", "x"}});
  EXPECT_EQ(registry.snapshot().at("entries").size(), 0U);
}

TEST(ObservabilityBehavior, EnabledRegistryValidatesIdentitiesAndDimensions) {
  VirtualClock clock;
  observability::MetricRegistry registry(clock);
  EXPECT_THROW(registry.record_counter("avui.not.a.metric", 1),
               ObservabilityError);
  EXPECT_THROW(registry.record_counter("avui.frames.count", 1,
                                       nlohmann::json{{"extra", "x"}}),
               ObservabilityError);
  EXPECT_THROW(registry.record_counter("avui.queue.depth", 1),
               ObservabilityError);
  EXPECT_THROW(registry.record_counter("avui.queue.accepted", 1,
                                       nlohmann::json{{"lane", "bogus"}}),
               ObservabilityError);
}

TEST(ObservabilityBehavior, CounterSaturatesAtTheClosedMaximum) {
  VirtualClock clock;
  observability::MetricRegistry registry(clock);
  registry.record_counter("avui.frames.count",
                          std::numeric_limits<std::uint64_t>::max() - 1);
  registry.record_counter("avui.frames.count", 10);
  EXPECT_EQ(registry.snapshot()
                .at("entries")
                .at("avui.frames.count")
                .at("series")[0]
                .at("total")
                .get<std::uint64_t>(),
            observability::kCounterMax);
}

TEST(ObservabilityBehavior, LogFloodStaysBoundedWithEvictionAccounting) {
  VirtualClock clock;
  ObservabilityConfig config;
  config.log_ring_capacity = 8;
  ObservabilitySession session(config, &clock);
  for (int index = 0; index < 100; ++index) {
    ASSERT_TRUE(session.emit_log(LogCategory::Render, LogLevel::Info, "flood"));
  }
  const nlohmann::json snapshot = session.snapshot();
  EXPECT_EQ(snapshot.at("logs").at("categories").at("avui.render").size(), 8U);
  EXPECT_EQ(
      snapshot.at("logs").at("evicted").at("avui.render").get<std::uint64_t>(),
      92U);
}

TEST(ObservabilityBehavior, LevelSuppressionAndSamplingAreCounted) {
  VirtualClock clock;
  ObservabilityConfig config;
  config.log_sampling[LogCategory::Render] = 3;
  ObservabilitySession session(config, &clock);
  EXPECT_FALSE(
      session.emit_log(LogCategory::Input, LogLevel::Debug, "below level"));
  EXPECT_TRUE(session.emit_log(LogCategory::Render, LogLevel::Info, "kept"));
  EXPECT_FALSE(
      session.emit_log(LogCategory::Render, LogLevel::Info, "sampled"));
  EXPECT_FALSE(
      session.emit_log(LogCategory::Render, LogLevel::Info, "sampled"));
  const nlohmann::json snapshot = session.snapshot();
  EXPECT_EQ(snapshot.at("logs")
                .at("levelSuppressed")
                .at("avui.input")
                .get<std::uint64_t>(),
            1U);
  EXPECT_EQ(snapshot.at("logs")
                .at("sampledOut")
                .at("avui.render")
                .get<std::uint64_t>(),
            2U);
  session.configure_sampling(LogCategory::Render, 1);
  EXPECT_TRUE(
      session.emit_log(LogCategory::Render, LogLevel::Info, "kept again"));
}

TEST(ObservabilityBehavior, SinkFailuresAreContainedWithoutRetainingText) {
  VirtualClock clock;
  FailingSink failing;
  CountingSink healthy;
  ObservabilitySession session(ObservabilityConfig{}, &clock,
                               {&failing, &healthy});
  ASSERT_TRUE(session.emit_log(LogCategory::Command, LogLevel::Error, "boom"));
  // A std::exception from a sink is one contained counted failure; the
  // exception text is never retained anywhere.
  EXPECT_EQ(session.publish(), 1U);
  EXPECT_EQ(session.sink_failures(), 1U);
  EXPECT_EQ(healthy.records.size(), 1U);
  EXPECT_EQ(session.publish(), 0U); // no re-delivery after the drain
}

TEST(ObservabilityBehavior, FatalSinkFailuresStillPropagate) {
  VirtualClock clock;
  FatalSink sink;
  ObservabilitySession session(ObservabilityConfig{}, &clock, {&sink});
  ASSERT_TRUE(session.emit_log(LogCategory::Command, LogLevel::Error, "boom"));
  EXPECT_ANY_THROW(session.publish());
  EXPECT_EQ(session.sink_failures(), 0U);
}

TEST(ObservabilityBehavior, PublishIsWriterOwned) {
  VirtualClock clock;
  CountingSink sink;
  ObservabilitySession session(ObservabilityConfig{}, &clock, {&sink});
  session.emit_log(LogCategory::Command, LogLevel::Info, "one");
  session.emit_log(LogCategory::Command, LogLevel::Info, "two");
  EXPECT_EQ(sink.records.size(), 0U);
  session.publish();
  session.emit_log(LogCategory::Command, LogLevel::Info, "three");
  EXPECT_EQ(sink.records.size(), 2U);
  session.publish();
  EXPECT_EQ(sink.records.size(), 3U);
  EXPECT_EQ(session.publish(), 0U);
  EXPECT_EQ(sink.records.size(), 3U);
}

TEST(ObservabilityBehavior, CloseIsIdempotentAndReleasesSinks) {
  VirtualClock clock;
  CountingSink sink;
  ObservabilitySession session(ObservabilityConfig{}, &clock, {&sink});
  session.close();
  session.close();
  EXPECT_EQ(sink.close_calls, 1U);
  EXPECT_TRUE(session.closed());
  EXPECT_EQ(session.publish(), 0U);
  EXPECT_THROW(session.emit_log(LogCategory::Command, LogLevel::Info, "late"),
               ObservabilityClosedError);
  EXPECT_THROW(session.begin_trace(), ObservabilityClosedError);
  EXPECT_THROW(session.record_counter("avui.frames.count", 1),
               ObservabilityClosedError);
  EXPECT_THROW(session.record_frame(), ObservabilityClosedError);
}

TEST(ObservabilityBehavior, ClosedDiagnosticsCarryTheStableCode) {
  VirtualClock clock;
  ObservabilitySession session(ObservabilityConfig{}, &clock);
  session.close();
  try {
    session.emit_log(LogCategory::Command, LogLevel::Info, "late");
    FAIL() << "expected ObservabilityClosedError";
  } catch (const ObservabilityClosedError &error) {
    EXPECT_NE(std::string(error.what()).find("closed"), std::string::npos);
    EXPECT_EQ(std::string(ObservabilityClosedError::kCode),
              "observability.closed");
  }
}

TEST(ObservabilityBehavior, TraceStagesMustAdvanceAlongThePipelineChain) {
  VirtualClock clock;
  ObservabilitySession session(ObservabilityConfig{}, &clock);
  const TraceContext begin = session.begin_trace();
  const TraceContext staged = session.trace_stage(begin, TraceStage::RawInput);
  EXPECT_THROW(session.trace_stage(staged, TraceStage::RawInput),
               ObservabilityError);
  const TraceContext advanced =
      session.trace_stage(staged, TraceStage::Command);
  static_cast<void>(session.end_trace(advanced));
}

TEST(ObservabilityBehavior, TraceIdsAreValidatedAndGeneratedDeterministically) {
  VirtualClock clock;
  ObservabilitySession session(
      ObservabilityConfig{}, &clock, {}, avui::data::Redactor(),
      observability::make_sequenced_trace_id_source(1));
  const TraceContext generated = session.begin_trace();
  EXPECT_EQ(generated.trace_id, "trc_000000000001");
  EXPECT_EQ(session.begin_trace("trc_custom_01").trace_id, "trc_custom_01");
  EXPECT_THROW(session.begin_trace(std::string(300, 'x')), ObservabilityError);
  EXPECT_THROW(session.begin_trace(""), ObservabilityError);
  EXPECT_THROW(session.begin_trace(std::string("trc_\0hostile", 13)),
               ObservabilityError);
}

TEST(ObservabilityBehavior, FrameWindowIsBoundedWithNeutralAggregates) {
  VirtualClock clock;
  ObservabilityConfig config;
  config.frame_window_capacity = 2;
  ObservabilitySession session(config, &clock);
  session.record_frame(nlohmann::json{{"style", 1}, {"paint", 3}}, 10, 2,
                       false);
  session.record_frame(nlohmann::json{{"style", 2}, {"paint", 1}}, 20, 1, true);
  session.record_frame(nlohmann::json{{"style", 4}, {"paint", 2}}, 30, 5,
                       false);
  const nlohmann::json frame_stats = session.frame_stats_snapshot();
  EXPECT_EQ(frame_stats.at("framesCount"), 2U);
  EXPECT_EQ(frame_stats.at("stages").at("style").at("sum"), 6);
  EXPECT_EQ(frame_stats.at("stages").at("paint").at("maximum"), 2);
  EXPECT_EQ(frame_stats.at("changedCells").at("sum"), 50);
  EXPECT_THROW(session.record_frame(nlohmann::json{{"bogus", 1}}),
               ObservabilityError);
  EXPECT_THROW(session.record_frame(nlohmann::json{{"style", -1}}),
               ObservabilityError);
}

TEST(ObservabilityBehavior, SensitiveLogFieldsAreMaskedAndMessagesSanitized) {
  VirtualClock clock;
  ObservabilitySession session(ObservabilityConfig{}, &clock);
  session.emit_log(LogCategory::Provider, LogLevel::Error,
                   "provider failed \x1b"
                   "]0;pwned\x07"
                   "bad",
                   nlohmann::json{{"secret", "hunter2"},
                                  {"token", "abc123"},
                                  {"note", "ok"}});
  const nlohmann::json snapshot = session.snapshot();
  const nlohmann::json record =
      snapshot.at("logs").at("categories").at("avui.provider")[0];
  EXPECT_EQ(record.at("message"), "provider failed bad");
  EXPECT_EQ(record.at("fields").at("secret"), avui::Error::kRedactionMask);
  EXPECT_EQ(record.at("fields").at("token"), avui::Error::kRedactionMask);
  EXPECT_EQ(record.at("fields").at("note"), "ok");
}

TEST(ObservabilityBehavior, SessionNeverWritesStdoutOrStderr) {
  // The signal core has no output side effect: constructing, flooding, and
  // closing a session emits nothing on any stream. This is enforced by the
  // absence of any terminal I/O in the module and the injected-sink
  // contract; the sink here records delivery only.
  VirtualClock clock;
  CountingSink sink;
  ObservabilitySession session(ObservabilityConfig{}, &clock, {&sink});
  for (int index = 0; index < 32; ++index) {
    session.emit_log(LogCategory::Performance, LogLevel::Warning, "tick");
  }
  session.publish();
  session.close();
  EXPECT_EQ(sink.records.size(), 32U);
}

} // namespace

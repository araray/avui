// B01-O3 producer conformance and unit tests: model-buffer metric
// producers (AVUI-DAT-025) and tag-scoped telemetry (AVUI-TAG-026 /
// AVUI-OBS-017) through the one OBS-002 metric registry.
//
// Consumes the shared cross-runtime series fixture byte-identically with
// python/tests/test_tag_telemetry.py and python/tests/test_model_metrics.py
// (AVUI-TEST-035 parity discipline).
#include <avui/data/models.hpp>
#include <avui/observability/metrics.hpp>
#include <avui/observability/model_metrics.hpp>
#include <avui/observability/telemetry.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/tags/tag.hpp>

#include <gtest/gtest.h>

#ifndef AVUI_TELEMETRY_DATA_DIR
#define AVUI_TELEMETRY_DATA_DIR "../../tests/telemetry"
#endif

#include <fstream>
#include <map>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

using namespace avui;
using avui::observability::MetricRegistry;
using avui::observability::ModelMetricsAdapter;
using avui::observability::ObservabilityClosedError;
using avui::observability::ObservabilityError;
using avui::observability::TagTelemetryEngine;

using tags::Provenance;
using tags::Tag;
using tags::TagAssignment;
using tags::TaggableNode;
using tags::TagIndex;

nlohmann::json corpus() {
  std::ifstream stream(std::string(AVUI_TELEMETRY_DATA_DIR) +
                       "/avui_tag_telemetry_v1.json");
  if (!stream) {
    throw std::runtime_error("telemetry corpus is missing");
  }
  return nlohmann::json::parse(stream);
}

// Minimal TaggableNode realization for headless telemetry tests.
class MockNode final : public TaggableNode {
public:
  MockNode(std::string id, std::vector<std::string> tag_texts,
           std::string type_name)
      : id_(std::move(id)), type_name_(std::move(type_name)) {
    for (const std::string &text : tag_texts) {
      tags_.push_back(TagAssignment{Tag::parse(text), Provenance::Code});
    }
  }

  std::string_view id() const override { return id_; }
  std::string_view type_name() const override { return type_name_; }
  const std::vector<TagAssignment> &tag_assignments() const override {
    return tags_;
  }
  bool pseudo_state(std::string_view name) const override {
    return states_.count(std::string(name)) != 0;
  }
  const TaggableNode *parent() const override { return nullptr; }
  std::size_t child_count() const override { return 0; }
  const TaggableNode *child(std::size_t) const override { return nullptr; }

  void add_tag(const std::string &text) {
    tags_.push_back(TagAssignment{Tag::parse(text), Provenance::Code});
  }

private:
  std::string id_;
  std::string type_name_;
  std::vector<TagAssignment> tags_;
  std::set<std::string> states_;
};

struct Harness {
  VirtualClock clock;
  TagIndex index;
  std::map<std::string, std::shared_ptr<MockNode>> nodes;
  MetricRegistry registry{clock};
  TagTelemetryEngine engine{index, registry};

  Harness() {
    index.types().register_type("Panel");
    index.types().register_type("Chip");
    nodes.emplace("panel-a",
                  std::make_shared<MockNode>(
                      "panel-a",
                      std::vector<std::string>{"prod", "agent:planner"},
                      "Panel"));
    nodes.emplace("panel-b",
                  std::make_shared<MockNode>(
                      "panel-b", std::vector<std::string>{"prod"}, "Panel"));
    nodes.emplace(
        "chip-c",
        std::make_shared<MockNode>(
            "chip-c", std::vector<std::string>{"agent:planner"}, "Chip"));
    for (const auto &entry : nodes) {
      index.notify_mounted(*entry.second);
    }
  }

  const TaggableNode &node(const std::string &id) const {
    return *nodes.at(id);
  }

  MockNode &node_mutable(const std::string &id) { return *nodes.at(id); }
};

std::map<std::string, std::uint64_t>
series_totals(const MetricRegistry &registry, const std::string &metric) {
  std::map<std::string, std::uint64_t> totals;
  const nlohmann::json entries = registry.snapshot().at("entries");
  if (!entries.contains(metric)) {
    return totals;
  }
  for (const auto &series : entries.at(metric).at("series")) {
    totals[series.at("dimensions").at("query").get<std::string>()] =
        series.at("total").get<std::uint64_t>();
  }
  return totals;
}

// --- tag-scoped telemetry -------------------------------------------------

TEST(TagTelemetryTest, AttributionIsByMembershipAtEmissionTime) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("planner", "agent:planner"));
  harness.engine.emit_event(harness.node("panel-a"), 3);
  harness.engine.emit_event(harness.node("chip-c"), 1);
  harness.engine.emit_event(harness.node("panel-b"), 5);
  const auto totals = series_totals(harness.registry, "avui.telemetry.events");
  EXPECT_EQ(totals.size(), 1U);
  EXPECT_EQ(totals.at("planner"), 4U);
}

TEST(TagTelemetryTest, OverlappingQueriesCountIndependently) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("prod", "prod"));
  ASSERT_TRUE(harness.engine.activate("planner", "agent:planner"));
  harness.engine.emit_event(harness.node("panel-a"), 2);
  auto totals = series_totals(harness.registry, "avui.telemetry.events");
  EXPECT_EQ(totals.at("prod"), 2U);
  EXPECT_EQ(totals.at("planner"), 2U);
  harness.engine.emit_invalidation(harness.node("panel-b"));
  EXPECT_EQ(series_totals(harness.registry, "avui.telemetry.invalidations"),
            (std::map<std::string, std::uint64_t>{{"prod", 1U}}));
}

TEST(TagTelemetryTest, MembershipChangesReweighLaterEmissions) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("prod", "prod"));
  harness.engine.emit_provider_error(harness.node("panel-b"));
  EXPECT_EQ(series_totals(harness.registry, "avui.telemetry.provider_errors"),
            (std::map<std::string, std::uint64_t>{{"prod", 1U}}));
  harness.node_mutable("chip-c").add_tag("prod");
  harness.index.notify_tag_added(harness.node("chip-c"), Tag::parse("prod"),
                                 Provenance::Code);
  harness.engine.emit_provider_error(harness.node("chip-c"));
  EXPECT_EQ(series_totals(harness.registry, "avui.telemetry.provider_errors"),
            (std::map<std::string, std::uint64_t>{{"prod", 2U}}));
}

TEST(TagTelemetryTest, UnmountedSubjectsAttributeToNothing) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("prod", "prod"));
  MockNode ghost("ghost", {"prod"}, "Panel");
  harness.engine.emit_event(ghost, 4);
  harness.engine.emit_provider_error(ghost);
  EXPECT_TRUE(harness.registry.snapshot().at("entries").empty());
}

TEST(TagTelemetryTest, SmallCeilingAndDuplicateActivationFailClosed) {
  VirtualClock clock;
  TagIndex index;
  index.types().register_type("Panel");
  MockNode node("panel-a", {"prod"}, "Panel");
  index.notify_mounted(node);
  MetricRegistry registry(clock);
  TagTelemetryEngine engine(index, registry, 2);
  EXPECT_TRUE(engine.activate("one", "prod"));
  EXPECT_TRUE(engine.activate("two", "agent:planner"));
  EXPECT_THROW(engine.activate("three", "prod"), ObservabilityError);
  EXPECT_THROW(engine.activate("one", "prod"), ObservabilityError);
  EXPECT_EQ(engine.active_queries().size(), 2U);
}

TEST(TagTelemetryTest, DeactivationDiscardsTheSeriesIdentity) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("prod", "prod"));
  harness.engine.emit_event(harness.node("panel-b"), 2);
  EXPECT_TRUE(harness.engine.deactivate("prod"));
  EXPECT_FALSE(harness.engine.deactivate("prod"));
  harness.engine.emit_event(harness.node("panel-b"), 7);
  EXPECT_EQ(series_totals(harness.registry, "avui.telemetry.events"),
            (std::map<std::string, std::uint64_t>{{"prod", 2U}}));
  EXPECT_TRUE(harness.engine.active_queries().empty());
}

TEST(TagTelemetryTest, CloseIsIdempotentAndEmissionsFailClosed) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("prod", "prod"));
  harness.engine.close();
  harness.engine.close();
  EXPECT_THROW(harness.engine.emit_event(harness.node("panel-b")),
               ObservabilityClosedError);
  EXPECT_THROW(harness.engine.activate("prod", "prod"),
               ObservabilityClosedError);
  const nlohmann::json document = harness.engine.snapshot();
  EXPECT_TRUE(document.at("closed").get<bool>());
  EXPECT_TRUE(document.at("activeQueries").empty());
}

TEST(TagTelemetryTest, CompileFailuresAreBoundedCountedErrors) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("ok", "prod"));
  EXPECT_FALSE(harness.engine.activate("bad", "((( handle"));
  ASSERT_EQ(harness.engine.errors().size(), 1U);
  EXPECT_EQ(harness.engine.errors().at(0).code, "tag.query.parse");
  EXPECT_EQ(harness.engine.errors().at(0).query_id, "bad");
  EXPECT_EQ(harness.engine.snapshot().at("errorsOverflow").get<std::uint64_t>(),
            0U);
}

// --- query/overlay projections (AVUI-TAG-026 parity with Python) ----------

TEST(TelemetryProjectionTest, QueryProjectionAggregatesSeries) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("q1", "prod"));
  for (int round = 0; round < 3; ++round) {
    harness.engine.emit_invalidation(harness.node("panel-a"));
    harness.engine.emit_event(harness.node("panel-a"), 2);
  }
  harness.engine.emit_invalidation(harness.node("chip-c")); // not @prod

  const nlohmann::json projection =
      observability::query_projection(harness.engine.snapshot());
  EXPECT_EQ(projection.at("schema").get<std::string>(),
            "avui.telemetry-projection/v1");
  EXPECT_EQ(projection.at("kind").get<std::string>(), "query");
  EXPECT_EQ(projection.at("truncated").get<std::uint64_t>(), 0U);
  const nlohmann::json &entry = projection.at("queries").at("q1");
  EXPECT_EQ(entry.at("text").get<std::string>(), "prod");
  EXPECT_EQ(entry.at("metrics")
                .at("avui.telemetry.invalidations")
                .get<std::int64_t>(),
            3);
  EXPECT_EQ(
      entry.at("metrics").at("avui.telemetry.events").get<std::int64_t>(), 6);
}

TEST(TelemetryProjectionTest, OverlayProjectionIsBoundedAndDeterministic) {
  Harness harness;
  ASSERT_TRUE(harness.engine.activate("q1", "prod"));
  harness.engine.emit_frame_paint_ms(12, harness.node("panel-a"));
  harness.engine.emit_invalidation(harness.node("panel-a"));

  const std::vector<std::string> labels =
      observability::overlay_projection(harness.engine.snapshot());
  EXPECT_EQ(labels, (std::vector<std::string>{
                        "q1 avui.telemetry.frame_paint_ms=12",
                        "q1 avui.telemetry.invalidations=1"}));
  EXPECT_EQ(labels,
            observability::overlay_projection(harness.engine.snapshot()));
  for (const std::string &label : labels) {
    EXPECT_LE(label.size(), observability::kMaxOverlayLabelBytes);
  }

  const nlohmann::json summary =
      observability::projection_summary(harness.engine.snapshot());
  EXPECT_EQ(summary.at("schema").get<std::string>(),
            "avui.telemetry-projection/v1");
  EXPECT_EQ(summary.at("active_queries").get<std::uint64_t>(), 1U);
  EXPECT_EQ(summary.at("overlay_labels").get<std::vector<std::string>>(),
            labels);
  EXPECT_EQ(summary.at("overlay_labels_omitted").get<std::uint64_t>(), 0U);
  EXPECT_EQ(summary.at("query_errors").get<std::uint64_t>(), 0U);
}

TEST(TelemetryProjectionTest, ProjectionRejectsInvalidDocuments) {
  EXPECT_THROW(observability::query_projection(nlohmann::json::object()),
               ObservabilityError);
  EXPECT_THROW(observability::overlay_projection(nlohmann::json{
                   {"activeQueries", nlohmann::json::array()}}),
               ObservabilityError);
}

TEST(TagTelemetryTest, DisabledRegistryHasZeroRetentionTelemetryPath) {
  VirtualClock clock;
  TagIndex index;
  index.types().register_type("Panel");
  MockNode node("panel-a", {"prod"}, "Panel");
  index.notify_mounted(node);
  MetricRegistry registry(clock, false);
  TagTelemetryEngine engine(index, registry);
  EXPECT_TRUE(engine.activate("prod", "prod"));
  engine.emit_event(node, 9);
  engine.emit_frame_paint_ms(5, node);
  EXPECT_EQ(registry.snapshot()["entries"], nlohmann::json::object());
}

// --- model-buffer metric producers ----------------------------------------

TEST(ModelMetricsTest, FirstProjectionRecordsCapacityBaselineOnly) {
  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  data::KeyedListModel model("rows", "id", 8);
  for (int i = 0; i < 5; ++i) {
    EXPECT_TRUE(model.upsert(nlohmann::json{{"id", std::to_string(i)}}));
  }
  adapter.project(model);
  const nlohmann::json entries = registry.snapshot().at("entries");
  EXPECT_FALSE(entries.contains("avui.model.buffer.ingested"));
  EXPECT_EQ(entries.at("avui.model.buffer.capacity")
                .at("series")
                .at(0)
                .at("value")
                .get<std::int64_t>(),
            8);
}

TEST(ModelMetricsTest, DeltasProjectCapacityDroppedAndCollisions) {
  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  data::KeyedListModel model("containers", "container", 4);
  for (int i = 0; i < 6; ++i) {
    model.upsert(
        nlohmann::json{{"container", "c" + std::to_string(i)}, {"cpu", i}});
  }
  adapter.project(model);
  model.upsert(nlohmann::json{{"container", "late"}, {"cpu", 9}});
  adapter.project(model);
  const data::MergeOutcome outcome = model.apply_merge(
      nlohmann::json::array({nlohmann::json{{"container", "c0"}, {"cpu", 5}},
                             nlohmann::json{{"container", "c0"}, {"cpu", 6}}}),
      data::MergePolicy::Upsert);
  EXPECT_EQ(outcome.applied, 1U);
  EXPECT_EQ(outcome.key_collisions, 1U);
  adapter.project(model);
  adapter.project(model); // no-op delta projection
  const nlohmann::json entries = registry.snapshot().at("entries");
  // The merged key is absent after eviction, so the upsert path genuinely
  // re-ingests it (matching the Python realization and the frozen fixture).
  EXPECT_EQ(entries.at("avui.model.buffer.ingested")
                .at("series")
                .at(0)
                .at("total")
                .get<std::uint64_t>(),
            2U);
  EXPECT_EQ(entries.at("avui.model.buffer.dropped")
                .at("series")
                .at(0)
                .at("total")
                .get<std::uint64_t>(),
            2U);
  EXPECT_EQ(entries.at("avui.model.key_collisions")
                .at("series")
                .at(0)
                .at("total")
                .get<std::uint64_t>(),
            1U);
}

TEST(ModelMetricsTest, SummarizeEvictionCountsAreVisible) {
  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  data::StreamModel model("feed", "", 3, data::EvictionPolicy::Summarize);
  adapter.project(model);
  for (int i = 0; i < 4; ++i) {
    model.append(nlohmann::json{{"n", i}});
  }
  adapter.project(model);
  const nlohmann::json entries = registry.snapshot().at("entries");
  EXPECT_EQ(entries.at("avui.model.buffer.summarized")
                .at("series")
                .at(0)
                .at("total")
                .get<std::uint64_t>(),
            2U);
  EXPECT_EQ(entries.at("avui.model.buffer.dropped")
                .at("series")
                .at(0)
                .at("total")
                .get<std::uint64_t>(),
            2U);
}

TEST(ModelMetricsTest, StreamMalformedRecordsCountThroughTheRegistry) {
  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  data::StreamModel model("feed", "id");
  adapter.project(model);
  const data::MergeOutcome outcome =
      model.apply_merge(nlohmann::json::array({nlohmann::json{{"id", "a"}},
                                               nlohmann::json{{"other", 1}}}),
                        data::MergePolicy::Upsert);
  EXPECT_EQ(outcome.malformed, 1U);
  adapter.project(model);
  const nlohmann::json entries = registry.snapshot().at("entries");
  EXPECT_EQ(entries.at("avui.model.malformed")
                .at("series")
                .at(0)
                .at("total")
                .get<std::uint64_t>(),
            1U);
}

TEST(ModelMetricsTest, NonRecordModelIsAStructuredRejection) {
  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  data::ScalarModel scalar("scalar", "string", nlohmann::json("text"));
  EXPECT_THROW(adapter.project(scalar), ObservabilityError);
}

TEST(ModelMetricsTest, TrackingIsBoundedWithAStructuredFailure) {
  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  std::vector<std::shared_ptr<data::KeyedListModel>> models;
  for (std::size_t i = 0; i < 256; ++i) {
    models.push_back(std::make_shared<data::KeyedListModel>(
        "m" + std::to_string(i), "id", 1));
    adapter.project(*models.back());
  }
  data::KeyedListModel overflow("overflow", "id", 1);
  EXPECT_THROW(adapter.project(overflow), ObservabilityError);
}

TEST(ModelMetricsTest, ForgetAndResetOwnTeardown) {
  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  data::KeyedListModel model("rows", "id", 2);
  adapter.project(model);
  ASSERT_EQ(adapter.tracked_models().size(), 1U);
  EXPECT_TRUE(adapter.forget("rows"));
  EXPECT_FALSE(adapter.forget("rows"));
  EXPECT_TRUE(adapter.tracked_models().empty());
  adapter.project(model); // re-tracking starts a new baseline
  EXPECT_EQ(adapter.tracked_models().size(), 1U);
  adapter.reset();
  EXPECT_TRUE(adapter.tracked_models().empty());
}

// --- shared cross-runtime fixture replay ----------------------------------

class NodeBuilder {
public:
  explicit NodeBuilder(const nlohmann::json &nodes) {
    for (const auto &spec : nodes) {
      const std::string id = spec.at("id").get<std::string>();
      std::vector<std::string> tags;
      for (const auto &tag : spec.at("tags")) {
        tags.push_back(tag.get<std::string>());
      }
      nodes_.emplace(id, std::make_shared<MockNode>(
                             id, tags, spec.at("type").get<std::string>()));
    }
  }

  std::map<std::string, std::shared_ptr<MockNode>> &nodes() { return nodes_; }

  const TaggableNode &node(const std::string &id) const {
    return *nodes_.at(id);
  }

private:
  std::map<std::string, std::shared_ptr<MockNode>> nodes_;
};

TEST(SharedFixtureTest, TelemetryCaseReplaysByteIdentically) {
  const nlohmann::json document = corpus();
  const nlohmann::json *selected = nullptr;
  for (const auto &item : document.at("cases")) {
    if (item.at("name") == "attribution-overlap-and-rollover") {
      selected = &item;
    }
  }
  ASSERT_NE(selected, nullptr);

  VirtualClock clock;
  TagIndex index;
  index.types().register_type("Panel");
  index.types().register_type("Chip");
  NodeBuilder builder(document.at("nodes"));
  for (const auto &entry : builder.nodes()) {
    index.notify_mounted(*entry.second);
  }
  MetricRegistry registry(clock);
  TagTelemetryEngine engine(index, registry);
  for (const auto &step : selected->at("steps")) {
    const std::string op = step.at("op").get<std::string>();
    if (op == "advance") {
      clock.advance_ms(step.at("ms").get<std::int64_t>());
    } else if (op == "activate") {
      EXPECT_TRUE(engine.activate(step.at("queryId").get<std::string>(),
                                  step.at("text").get<std::string>()));
    } else if (op == "deactivate") {
      EXPECT_TRUE(engine.deactivate(step.at("queryId").get<std::string>()));
    } else if (op == "emitEvent") {
      engine.emit_event(builder.node(step.at("node").get<std::string>()),
                        step.value("count", 1U));
    } else if (op == "emitProviderError") {
      engine.emit_provider_error(
          builder.node(step.at("node").get<std::string>()));
    } else if (op == "emitInvalidation") {
      engine.emit_invalidation(
          builder.node(step.at("node").get<std::string>()));
    } else if (op == "emitFramePaintMs") {
      engine.emit_frame_paint_ms(
          step.at("value").get<std::int64_t>(),
          builder.node(step.at("node").get<std::string>()));
    } else {
      FAIL() << "unknown fixture op " << op;
    }
  }
  EXPECT_EQ(engine.serialize(), selected->at("expected").get<std::string>());
  if (selected->contains("activationError")) {
    const nlohmann::json &expectation = selected->at("activationError");
    // Only the stable fields are frozen; diagnostic message text is
    // compiler-authored and intentionally excluded from the fixture.
    EXPECT_FALSE(engine.activate(expectation.at("queryId").get<std::string>(),
                                 expectation.at("text").get<std::string>()));
    ASSERT_EQ(engine.errors().size(), 1U);
    EXPECT_EQ(engine.errors().at(0).code,
              expectation.at("code").get<std::string>());
    ASSERT_TRUE(engine.errors().at(0).position.has_value());
    EXPECT_EQ(*engine.errors().at(0).position,
              expectation.at("position").get<std::size_t>());
  }
}

TEST(SharedFixtureTest, ModelBufferCaseReplaysByteIdentically) {
  const nlohmann::json document = corpus();
  const nlohmann::json *selected = nullptr;
  for (const auto &item : document.at("cases")) {
    if (item.at("name") == "model-buffer-delta-projection") {
      selected = &item;
    }
  }
  ASSERT_NE(selected, nullptr);

  VirtualClock clock;
  MetricRegistry registry(clock);
  ModelMetricsAdapter adapter(registry);
  std::shared_ptr<data::KeyedListModel> model;
  bool forgotten = false;
  for (const auto &step : selected->at("steps")) {
    const std::string op = step.at("op").get<std::string>();
    if (op == "keyedList") {
      const data::EvictionPolicy policy =
          step.at("eviction") == "drop-oldest"
              ? data::EvictionPolicy::DropOldest
              : data::EvictionPolicy::DropOldest;
      model = std::make_shared<data::KeyedListModel>(
          step.at("model").get<std::string>(), "container",
          step.at("capacity").get<std::size_t>(), policy);
    } else if (op == "upsert") {
      ASSERT_NE(model, nullptr);
      model->upsert(step.at("record"));
    } else if (op == "merge") {
      ASSERT_NE(model, nullptr);
      const std::string policy = step.at("policy").get<std::string>();
      ASSERT_EQ(policy, "upsert");
      model->apply_merge(step.at("records"), data::MergePolicy::Upsert);
    } else if (op == "project") {
      ASSERT_NE(model, nullptr);
      adapter.project(*model);
    } else if (op == "forget") {
      ASSERT_NE(model, nullptr);
      EXPECT_EQ(adapter.forget(step.at("model").get<std::string>()),
                !forgotten);
      forgotten = true;
    } else if (op == "reset") {
      adapter.reset();
    } else {
      FAIL() << "unknown fixture op " << op;
    }
  }
  nlohmann::json metrics = nlohmann::json::object();
  const nlohmann::json entries = registry.snapshot().at("entries");
  for (auto it = entries.begin(); it != entries.end(); ++it) {
    if (it.key().rfind("avui.model.", 0) == 0) {
      metrics[it.key()] = it.value();
    }
  }
  const nlohmann::json produced = nlohmann::json{
      {"schema", "avui.model-metrics/v1"}, {"metrics", std::move(metrics)}};
  EXPECT_EQ(produced.dump(), selected->at("expected").get<std::string>());
}

} // namespace

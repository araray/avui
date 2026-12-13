// Runtime diagnostics conformance tests (AVUI-RUN-041/042;
// OBS-006/008/009/010).
//
// Replays the shared driver corpus
// tests/observability/avui_runtime_diagnostics_v1.json against the native
// Application/Queue/Scheduler/ViewRegistry and requires byte-identical
// canonical JSON snapshots (parity with
// python/tests/test_runtime_diagnostics.py), plus behavioral tests for the
// provider/worker sections, the worker census, frame-stat folding, and the
// widget-tree invalidation sink.
#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <fstream>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/observability/fields.hpp>
#include <avui/observability/session.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/diagnostics.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/runtime/widget_worker.hpp>
#include <avui/runtime/worker_supervisor.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/button.hpp>

#ifdef AVUI_RUNTIME_DIAGNOSTICS_DATA_DIR
static const char *kDataDir = AVUI_RUNTIME_DIAGNOSTICS_DATA_DIR;
#else
static const char *kDataDir = "tests/observability";
#endif

using namespace avui;
using namespace avui::runtime;

namespace {

nlohmann::json load_corpus() {
  std::ifstream stream(std::string(kDataDir) +
                       "/avui_runtime_diagnostics_v1.json");
  if (!stream) {
    throw std::runtime_error(std::string("cannot open fixture in ") + kDataDir);
  }
  nlohmann::json corpus;
  stream >> corpus;
  return corpus;
}

Lane lane_from_string(const std::string &name) {
  if (name == "lifecycle")
    return Lane::Lifecycle;
  if (name == "input")
    return Lane::Input;
  if (name == "provider")
    return Lane::Provider;
  if (name == "timer")
    return Lane::Timer;
  if (name == "internal")
    return Lane::Internal;
  throw std::runtime_error("unknown lane " + name);
}

AppState app_state_from_string(const std::string &name) {
  if (name == "CREATED")
    return AppState::CREATED;
  if (name == "VALIDATING")
    return AppState::VALIDATING;
  if (name == "STARTING")
    return AppState::STARTING;
  if (name == "RUNNING")
    return AppState::RUNNING;
  if (name == "SUSPENDED")
    return AppState::SUSPENDED;
  if (name == "STOPPING")
    return AppState::STOPPING;
  if (name == "FAILED")
    return AppState::FAILED;
  if (name == "TERMINATED")
    return AppState::TERMINATED;
  throw std::runtime_error("unknown app state " + name);
}

ViewState view_state_from_string(const std::string &name) {
  if (name == "ACTIVE")
    return ViewState::ACTIVE;
  if (name == "AVAILABLE")
    return ViewState::AVAILABLE;
  if (name == "UNAVAILABLE")
    return ViewState::UNAVAILABLE;
  if (name == "INACTIVE")
    return ViewState::INACTIVE;
  if (name == "WIP")
    return ViewState::WIP;
  if (name == "TERMINATED")
    return ViewState::TERMINATED;
  throw std::runtime_error("unknown view state " + name);
}

std::optional<std::string> optional_text(const nlohmann::json &step,
                                         const char *key) {
  if (!step.contains(key) || step[key].is_null()) {
    return std::nullopt;
  }
  return step[key].get<std::string>();
}

// Replays one fixture snapshot case against real runtime objects and returns
// the canonical JSON serialization of the diagnostics snapshot. Must produce
// the identical bytes as the Python realization.
std::string replay_case(const nlohmann::json &case_object) {
  VirtualClock clock;
  Application app("diag-app", clock);
  const nlohmann::json config =
      case_object.value("config", nlohmann::json::object());
  const std::size_t invalidation_capacity =
      config.value("invalidationHistoryCapacity", kMaxInvalidationHistory);
  InvalidationDiagnostics invalidations(invalidation_capacity);
  RuntimeDiagnostics collector(app, nullptr, nullptr, nullptr, &invalidations);

  for (const auto &step : case_object["steps"]) {
    const std::string op = step["op"].get<std::string>();
    if (op == "advance") {
      clock.advance_ms(step["ms"].get<std::int64_t>());
    } else if (op == "post" || op == "postFlood") {
      const Lane lane = lane_from_string(step["lane"].get<std::string>());
      const std::string key =
          step.contains("coalesceKey") && !step["coalesceKey"].is_null()
              ? step["coalesceKey"].get<std::string>()
              : std::string();
      const std::size_t count =
          step.contains("count") ? step["count"].get<std::size_t>() : 1;
      for (std::size_t i = 0; i < count; ++i) {
        Message msg;
        msg.lane = lane;
        msg.coalesce_key = key;
        (void)app.queue().post(std::move(msg));
      }
    } else if (op == "missedTicks") {
      app.queue().note_missed_ticks(step["count"].get<std::uint64_t>());
    } else if (op == "drain") {
      (void)app.queue().drain(step.value("budget", 256));
    } else if (op == "view") {
      const std::string id = step["id"].get<std::string>();
      const std::string action = step["action"].get<std::string>();
      if (action == "add") {
        app.views().add(id);
      } else if (action == "transition") {
        app.views().transition(
            id, view_state_from_string(step["to"].get<std::string>()),
            step["reason"].get<std::string>());
      } else {
        throw std::runtime_error("unknown view action " + action);
      }
    } else if (op == "timer") {
      app.scheduler().call_later(step["delayMs"].get<std::int64_t>(), [] {});
    } else if (op == "schedulerRunDue") {
      (void)app.scheduler().run_due();
    } else if (op == "invalidate" || op == "invalidateFlood") {
      const std::size_t count =
          step.contains("count") ? step["count"].get<std::size_t>() : 1;
      for (std::size_t i = 0; i < count; ++i) {
        invalidations.record(step["class"].get<std::string>(),
                             optional_text(step, "widgetId"),
                             optional_text(step, "callSite"));
      }
    } else if (op == "appTransition") {
      app.transition(app_state_from_string(step["to"].get<std::string>()),
                     step["reason"].get<std::string>());
    } else {
      throw std::runtime_error("unknown fixture op " + op);
    }
  }
  return collector.serialize();
}

} // namespace

TEST(RuntimeDiagnostics, FixtureReplaysToTheFrozenCanonicalSnapshots) {
  const nlohmann::json corpus = load_corpus();
  for (const auto &case_object : corpus["snapshotCases"]) {
    const std::string name = case_object["name"].get<std::string>();
    ASSERT_FALSE(case_object["expected"].get<std::string>().empty())
        << "case " << name << " has no frozen snapshot";
    const std::string first = replay_case(case_object);
    const std::string second = replay_case(case_object);
    EXPECT_EQ(first, second) << "case " << name << " non-deterministic";
    EXPECT_EQ(first, case_object["expected"].get<std::string>())
        << "case " << name << " diverged from the frozen snapshot";
  }
}

TEST(RuntimeDiagnostics, FixtureClassesMatchTheClosedTaxonomy) {
  const nlohmann::json corpus = load_corpus();
  std::vector<std::string> classes;
  for (const auto &name : invalidation_classes()) {
    classes.push_back(name);
  }
  EXPECT_EQ(classes,
            corpus["invalidationClasses"].get<std::vector<std::string>>());
}

TEST(RuntimeDiagnostics, ShutdownReasonAndTerminalStateAreReported) {
  VirtualClock clock;
  Application app("shutdown-app", clock);
  RuntimeDiagnostics collector(app);
  app.run_shutdown("operator stop");
  const nlohmann::json snapshot = collector.snapshot();
  EXPECT_EQ(snapshot["application"]["state"].get<std::string>(), "TERMINATED");
  EXPECT_EQ(snapshot["application"]["shutdownReason"].get<std::string>(),
            "operator stop");
  EXPECT_TRUE(snapshot["queue"]["shutdownAdmission"].get<bool>());
  const nlohmann::json &history = snapshot["application"]["lifecycleHistory"];
  ASSERT_FALSE(history.empty());
  EXPECT_EQ(history.back()["to"].get<std::string>(), "TERMINATED");
}

TEST(RuntimeDiagnostics, LifecycleHistoryIsBoundedWithVisibleEviction) {
  VirtualClock clock;
  Application app("flood-app", clock);
  RuntimeDiagnostics collector(app);
  app.transition(AppState::VALIDATING, "startup");
  app.transition(AppState::STARTING, "validation complete");
  app.confirm_first_frame_committed();
  app.transition(AppState::RUNNING, "running");
  for (int i = 0; i < 160; ++i) {
    if (i % 2 == 0) {
      app.transition(AppState::SUSPENDED, "suspend");
    } else {
      app.transition(AppState::RUNNING, "resume");
    }
  }
  const nlohmann::json snapshot = collector.snapshot();
  const auto &history = snapshot["application"]["lifecycleHistory"];
  EXPECT_EQ(history.size(), kMaxLifecycleHistory);
  EXPECT_EQ(
      snapshot["application"]["lifecycleHistoryEvicted"].get<std::uint64_t>(),
      160 + 3 - kMaxLifecycleHistory);
}

TEST(RuntimeDiagnostics, InvalidationHistoryRejectsUnknownClass) {
  InvalidationDiagnostics invalidations;
  EXPECT_THROW(invalidations.record("nonsense"),
               observability::ObservabilityError);
  EXPECT_THROW((InvalidationDiagnostics(kMaxInvalidationHistory + 1)),
               observability::ObservabilityError);
}

TEST(RuntimeDiagnostics, FrameMetricsFoldOntoTheClosedStageSet) {
  VirtualClock clock;
  Application app("frame-app", clock);
  observability::ObservabilitySession session(
      observability::ObservabilityConfig(), &clock);
  RuntimeDiagnostics collector(app, nullptr, nullptr, &session);
  render::FrameMetrics metrics;
  metrics.stages.style_ms = 3;
  metrics.stages.measure_ms = 4;
  metrics.stages.arrange_ms = 6;
  metrics.stages.paint_ms = 7;
  metrics.stages.diff_ms = 11;
  metrics.stages.commit_ms = 2;
  metrics.stages.compose_ms = 5; // not part of the closed stage set
  metrics.damage_rects = 3;
  metrics.cells_written = 40;
  metrics.commit_succeeded = true;

  collector.collect_frame_metrics(metrics);
  const nlohmann::json frames = session.frame_stats_snapshot();
  EXPECT_EQ(frames["framesCount"].get<int>(), 1);
  const nlohmann::json &record = frames["frames"][0];
  EXPECT_EQ(record["durations"]["style"].get<int>(), 3);
  EXPECT_EQ(record["durations"]["layout"].get<int>(), 10);
  EXPECT_EQ(record["durations"]["paint"].get<int>(), 7);
  EXPECT_EQ(record["durations"]["diff"].get<int>(), 11);
  EXPECT_EQ(record["durations"]["commit"].get<int>(), 2);
  EXPECT_EQ(record["damageRegions"].get<int>(), 3);
  EXPECT_EQ(record["changedCells"].get<int>(), 40);

  const nlohmann::json entries = session.metrics().snapshot()["entries"];
  EXPECT_EQ(entries["avui.frames.count"]["series"][0]["total"].get<int>(), 1);
  EXPECT_EQ(entries["avui.frames.duration"]["series"][0]["total"].get<int>(),
            33);
  EXPECT_EQ(
      entries["avui.frames.stage.layout"]["series"][0]["total"].get<int>(), 10);
  EXPECT_EQ(
      entries["avui.frames.changed_cells"]["series"][0]["total"].get<int>(),
      40);
  EXPECT_EQ(
      entries["avui.frames.damage_regions"]["series"][0]["total"].get<int>(),
      3);
}

TEST(RuntimeDiagnostics, RuntimeMetricEmissionUsesDeltas) {
  VirtualClock clock;
  Application app("metrics-app", clock);
  observability::ObservabilitySession session(
      observability::ObservabilityConfig(), &clock);
  RuntimeDiagnostics collector(app, nullptr, nullptr, &session);
  Message plain;
  plain.lane = Lane::Input;
  (void)app.queue().post(std::move(plain));
  Message resize;
  resize.lane = Lane::Input;
  resize.coalesce_key = "resize";
  (void)app.queue().post(std::move(resize));
  Message resize_again;
  resize_again.lane = Lane::Input;
  resize_again.coalesce_key = "resize";
  (void)app.queue().post(std::move(resize_again));

  collector.emit_runtime_metrics();
  nlohmann::json entries = session.metrics().snapshot()["entries"];
  EXPECT_EQ(entries["avui.queue.depth"]["series"][0]["value"].get<int>(), 2);
  nlohmann::json accepted = entries["avui.queue.accepted"];
  ASSERT_EQ(accepted["series"].size(), 5u); // one series per lane
  const nlohmann::json *input_series = nullptr;
  for (const auto &series : accepted["series"]) {
    if (series["dimensions"]["lane"].get<std::string>() == "input") {
      input_series = &series;
    }
  }
  ASSERT_NE(input_series, nullptr);
  EXPECT_EQ((*input_series)["total"].get<int>(), 2);

  collector.emit_runtime_metrics();
  entries = session.metrics().snapshot()["entries"];
  // Re-emission adds only the delta since the last publish (zero here).
  EXPECT_EQ(entries["avui.queue.accepted"]["series"][0]["total"].get<int>(), 2);
}

TEST(RuntimeDiagnostics, ProviderSectionReportsStateLatencyAndStaleness) {
  const nlohmann::json corpus = load_corpus();

  VirtualClock clock;
  Application app("provider-app", clock);
  data::ProviderManager manager(app);
  data::ProviderConfig config;
  config.id = "static";
  config.mode = data::ProviderMode::Pull;
  config.interval_ms = 10;
  config.stale_after_ms = 50;
  manager.add(std::make_unique<data::StaticProvider>(config, 2));
  std::vector<data::Sample> received;
  manager.subscribe(
      "static", [&received](const data::Sample &s) { received.push_back(s); });
  RuntimeDiagnostics collector(app, nullptr, &manager);

  const nlohmann::json section = collector.snapshot()["providerManager"];
  ASSERT_TRUE(section.is_object());
  EXPECT_EQ(section["closed"].get<bool>(), false);
  nlohmann::json providers = section["providers"];
  ASSERT_EQ(providers.size(), 1u);
  std::vector<std::string> keys;
  for (auto it = providers[0].begin(); it != providers[0].end(); ++it) {
    keys.push_back(it.key());
  }
  std::sort(keys.begin(), keys.end());
  EXPECT_EQ(
      keys,
      corpus["sectionKeys"]["providerEntry"].get<std::vector<std::string>>());

  (void)manager.start("static");
  clock.advance_ms(1);
  (void)app.drain(4096);
  const nlohmann::json after = collector.snapshot()["providerManager"];
  ASSERT_EQ(after["providers"].size(), 1u);
  EXPECT_EQ(after["providers"][0]["state"].get<std::string>(), "ready");
  EXPECT_GE(after["providers"][0]["samples"].get<int>(), 1);
  ASSERT_TRUE(after["providers"][0]["latencyMs"].is_number());
  ASSERT_TRUE(after["providers"][0]["staleMs"].is_number());

  nlohmann::json counters = after["counters"];
  std::vector<std::string> counter_keys;
  for (auto it = counters.begin(); it != counters.end(); ++it) {
    counter_keys.push_back(it.key());
  }
  std::sort(counter_keys.begin(), counter_keys.end());
  EXPECT_EQ(counter_keys, corpus["sectionKeys"]["providerManagerCounters"]
                              .get<std::vector<std::string>>());
}

TEST(RuntimeDiagnostics, ProviderSectionKeyParityWithFixtureWhenEmpty) {
  const nlohmann::json corpus = load_corpus();
  VirtualClock clock;
  Application app("empty-providers", clock);
  data::ProviderManager manager(app);
  RuntimeDiagnostics collector(app, nullptr, &manager);
  const nlohmann::json section = collector.snapshot()["providerManager"];
  std::vector<std::string> keys;
  for (auto it = section.begin(); it != section.end(); ++it) {
    keys.push_back(it.key());
  }
  std::sort(keys.begin(), keys.end());
  EXPECT_EQ(
      keys,
      corpus["sectionKeys"]["providerManager"].get<std::vector<std::string>>());
}

namespace {

class IdleTransport final : public ViewWorkerTransport {
public:
  explicit IdleTransport(ViewWorkerTransportCallbacks callbacks)
      : callbacks_(std::move(callbacks)) {}

  std::int64_t pid() const noexcept override { return 4242; }
  IpcEnqueueResult send(IpcFrame frame) override {
    (void)frame;
    return IpcEnqueueResult::Accepted;
  }
  void request_terminate() noexcept override {}
  void force_kill() noexcept override {}

private:
  ViewWorkerTransportCallbacks callbacks_;
};

} // namespace

TEST(RuntimeDiagnostics, WorkerSectionReportsSupervisedWorkerHealth) {
  const nlohmann::json corpus = load_corpus();
  VirtualClock clock;
  Application app("worker-app", clock);
  app.views().set_mode(ViewLifecycleMode::IsolationWarmth);
  app.views().add("metrics");
  ViewWorkerSupervisor supervisor(
      app.views(), app.scheduler(), clock, "run-1",
      [](const ViewWorkerConfig &, ViewWorkerTransportCallbacks callbacks)
          -> std::unique_ptr<ViewWorkerTransport> {
        return std::make_unique<IdleTransport>(std::move(callbacks));
      });
  ViewWorkerConfig config;
  config.view_id = "metrics";
  config.peer_id = "view:metrics";
  config.argv = {"worker"};
  config.theme_digest = "sha256:theme";
  supervisor.add(config);
  supervisor.start("metrics");

  RuntimeDiagnostics collector(app, &supervisor);
  const nlohmann::json section = collector.snapshot()["workers"];
  ASSERT_TRUE(section.is_object());
  std::vector<std::string> keys;
  for (auto it = section.begin(); it != section.end(); ++it) {
    keys.push_back(it.key());
  }
  std::sort(keys.begin(), keys.end());
  EXPECT_EQ(keys,
            corpus["sectionKeys"]["workers"].get<std::vector<std::string>>());
  ASSERT_EQ(section["workers"].size(), 1u);
  const nlohmann::json &worker = section["workers"][0];
  std::vector<std::string> worker_keys;
  for (auto it = worker.begin(); it != worker.end(); ++it) {
    worker_keys.push_back(it.key());
  }
  std::sort(worker_keys.begin(), worker_keys.end());
  EXPECT_EQ(
      worker_keys,
      corpus["sectionKeys"]["workerEntry"].get<std::vector<std::string>>());
  EXPECT_EQ(worker["viewId"].get<std::string>(), "metrics");
}

TEST(RuntimeDiagnostics, WidgetTreeInvalidationSinkRecordsHistoryAndMetric) {
  VirtualClock clock;
  Application app("sink-app", clock);
  observability::ObservabilitySession session(
      observability::ObservabilityConfig(), &clock);
  InvalidationDiagnostics invalidations;
  RuntimeDiagnostics collector(app, nullptr, nullptr, &session, &invalidations);

  Queue queue;
  Scheduler scheduler{clock, queue};
  WidgetTree::Config config;
  config.queue = &queue;
  config.scheduler = &scheduler;
  config.invalidation_sink = [&collector](const char *invalidation_class,
                                          const Widget &widget) {
    collector.note_widget_invalidation(invalidation_class, widget.id());
  };
  WidgetTree tree{std::move(config)};
  WidgetConfig widget_config;
  widget_config.id = "go-button";
  Widget &button = tree.mount_root(
      std::make_unique<widgets::Button>(std::move(widget_config)));

  tree.mark_invalidated(button, InvalidationClass::Style);
  tree.mark_invalidated(button, InvalidationClass::Paint);

  const nlohmann::json snapshot = collector.snapshot();
  const nlohmann::json &invalidations_json = snapshot["invalidations"];
  EXPECT_EQ(invalidations_json["countsByClass"]["style"].get<int>(), 1);
  EXPECT_EQ(invalidations_json["countsByClass"]["paint"].get<int>(), 1);
  const nlohmann::json &history = invalidations_json["history"];
  ASSERT_EQ(history.size(), 2u);
  EXPECT_EQ(history[0]["class"].get<std::string>(), "style");
  EXPECT_EQ(history[1]["class"].get<std::string>(), "paint");
  EXPECT_EQ(history[0]["widgetId"].get<std::string>(), "go-button");

  const nlohmann::json entries = session.metrics().snapshot()["entries"];
  const nlohmann::json &invalidation_metric =
      entries["avui.invalidation.count"];
  ASSERT_EQ(invalidation_metric["series"].size(), 2u);
  bool found_style = false;
  bool found_paint = false;
  for (const auto &series : invalidation_metric["series"]) {
    const std::string klass = series["dimensions"]["class"].get<std::string>();
    const std::string source =
        series["dimensions"]["source"].get<std::string>();
    EXPECT_EQ(source, "widget");
    found_style = found_style || klass == "style";
    found_paint = found_paint || klass == "paint";
  }
  EXPECT_TRUE(found_style);
  EXPECT_TRUE(found_paint);
}

namespace {

std::mutex census_blocker_mutex;
std::condition_variable census_blocker_cv;
bool census_blocker_release = false;

nlohmann::json census_blocker_role(const nlohmann::json &input) {
  std::unique_lock<std::mutex> lock(census_blocker_mutex);
  census_blocker_cv.wait(lock, [] { return census_blocker_release; });
  return input;
}

void release_census_blocker() {
  {
    std::lock_guard<std::mutex> lock(census_blocker_mutex);
    census_blocker_release = true;
  }
  census_blocker_cv.notify_all();
}

std::vector<std::string> sorted_object_keys(const nlohmann::json &object) {
  std::vector<std::string> keys;
  for (auto it = object.begin(); it != object.end(); ++it) {
    keys.push_back(it.key());
  }
  std::sort(keys.begin(), keys.end());
  return keys;
}

} // namespace

TEST(RuntimeDiagnostics, WorkerCensusSectionMatchesTheFixtureKeys) {
  // RUN-055: the census section shape is frozen by the shared corpus. The
  // native runtime has no ApplicationWorkers twin, so applicationWorkers is
  // always null — the declared cross-runtime difference the corpus records.
  const nlohmann::json corpus = load_corpus();
  VirtualClock clock;
  Application app("census-app", clock);
  RuntimeDiagnostics collector(app);
  const nlohmann::json section = collector.snapshot()["workerCensus"];
  ASSERT_TRUE(section.is_object());
  EXPECT_EQ(sorted_object_keys(section),
            corpus["sectionKeys"]["workerCensus"]
                .get<std::vector<std::string>>());
  EXPECT_TRUE(section["applicationWorkers"].is_null());
  EXPECT_EQ(section["bound"].get<std::size_t>(), kWorkerCensusBound);
  EXPECT_EQ(section["total"].get<std::size_t>(), 0u);
  EXPECT_FALSE(section["truncated"].get<bool>());

  const nlohmann::json &facility = section["widgetWorkers"];
  ASSERT_TRUE(facility.is_object());
  // The widget facility projection keeps its entries inline (unlike the
  // application-side facility shape in workerCensusFacility, which the
  // native runtime has no twin of); parity with the Python assertion.
  EXPECT_EQ(sorted_object_keys(facility),
            std::vector<std::string>({"config", "counters", "entries"}));
  EXPECT_TRUE(facility["entries"].is_array());
  EXPECT_TRUE(facility["entries"].empty());
  EXPECT_EQ(sorted_object_keys(facility["config"]),
            corpus["sectionKeys"]["widgetWorkersConfig"]
                .get<std::vector<std::string>>());
  EXPECT_EQ(sorted_object_keys(facility["counters"]),
            corpus["sectionKeys"]["widgetWorkersCounters"]
                .get<std::vector<std::string>>());
}

TEST(RuntimeDiagnostics, WorkerCensusCountsLiveWorkersAndClearsOnCancel) {
  const nlohmann::json corpus = load_corpus();
  VirtualClock clock;
  Application app("census-live", clock);
  WidgetWorkerFacility &facility = app.widget_workers();
  ASSERT_TRUE(
      facility.registry().add<census_blocker_role>("diag::blocker", "diag")
          .ok);
  const WidgetWorkerSubmission submission =
      facility.submit("diag::blocker", nlohmann::json(nullptr),
                      [](const WidgetWorkerCompletion &) {}, nullptr, "census",
                      false, "census-blocker");
  ASSERT_TRUE(submission.accepted);
  const auto started = std::chrono::steady_clock::now() +
                       std::chrono::seconds(5);
  while (std::chrono::steady_clock::now() < started) {
    (void)app.drain(4096);
    const auto current = facility.snapshot(submission.task_id);
    if (current.has_value() && current->state == WorkerState::Running) {
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  const auto running = facility.snapshot(submission.task_id);
  ASSERT_TRUE(running.has_value());
  ASSERT_EQ(running->state, WorkerState::Running);

  RuntimeDiagnostics collector(app);
  const nlohmann::json section = collector.snapshot()["workerCensus"];
  EXPECT_EQ(section["total"].get<std::size_t>(), 1u);
  const nlohmann::json &entries = section["widgetWorkers"]["entries"];
  ASSERT_EQ(entries.size(), 1u);
  EXPECT_EQ(sorted_object_keys(entries[0]),
            corpus["sectionKeys"]["workerCensusEntry"]
                .get<std::vector<std::string>>());
  EXPECT_EQ(entries[0]["state"].get<std::string>(), "running");
  EXPECT_EQ(entries[0]["id"].get<std::uint64_t>(), submission.task_id);
  EXPECT_EQ(entries[0]["name"].get<std::string>(), "census-blocker");
  EXPECT_EQ(entries[0]["group"].get<std::string>(), "census");

  ASSERT_TRUE(facility.cancel(submission.task_id));
  const auto cancelled = std::chrono::steady_clock::now() +
                         std::chrono::seconds(5);
  while (std::chrono::steady_clock::now() < cancelled) {
    (void)app.drain(4096);
    if (facility.live_worker_count() == 0) {
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  EXPECT_EQ(facility.live_worker_count(), 0u);
  const nlohmann::json after = collector.snapshot()["workerCensus"];
  EXPECT_EQ(after["total"].get<std::size_t>(), 0u);
  EXPECT_TRUE(after["widgetWorkers"]["entries"].empty());
  // Terminal entries persist for snapshot()/handle identity while the census
  // projection excludes them (RUN-049/055).
  const auto terminal = facility.snapshot(submission.task_id);
  ASSERT_TRUE(terminal.has_value());
  EXPECT_EQ(terminal->state, WorkerState::Cancelled);

  // The executor thread is still parked inside the blocker; release it
  // before close() or the owned executor's join would hang.
  release_census_blocker();
  facility.close();
}

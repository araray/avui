// Worker lifecycle event corpus replay (AVUI-RUN-048/049/055).
//
// Replays the shared driver corpus tests/workers/avui_worker_events_v1.json
// against a fresh WidgetWorkerFacility per case and requires the canonical
// serialized WorkerLifecycleRecord stream to be byte-identical to the
// frozen expectation (parity with python/tests/test_widget_worker.py).
// waitForState polls the facility snapshot while draining the queue, so
// every observed state is already backed by a queued record before the
// next drain collects it.
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <fstream>
#include <mutex>
#include <thread>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/widget_worker.hpp>

#ifdef AVUI_WORKER_EVENTS_DATA_DIR
static const char *kWorkerEventsDataDir = AVUI_WORKER_EVENTS_DATA_DIR;
#else
static const char *kWorkerEventsDataDir = "tests/workers";
#endif

using namespace avui;

namespace avui::test {
namespace {

std::mutex events_blocker_mutex;
std::condition_variable events_blocker_cv;
bool events_blocker_started = false;
bool events_blocker_release = false;

nlohmann::json blocking_role(const nlohmann::json &input) {
    std::unique_lock<std::mutex> lock(events_blocker_mutex);
    events_blocker_started = true;
    events_blocker_cv.notify_all();
    events_blocker_cv.wait(lock, [] { return events_blocker_release; });
    return input;
}

nlohmann::json double_role(const nlohmann::json &input) {
    return {{"value", input.at("value").get<int>() * 2}};
}

nlohmann::json throwing_role(const nlohmann::json &) {
    throw std::runtime_error("corpus worker failure");
}

void reset_events_blocker() {
    std::lock_guard<std::mutex> lock(events_blocker_mutex);
    events_blocker_started = false;
    events_blocker_release = false;
}

void release_events_blocker() {
    {
        std::lock_guard<std::mutex> lock(events_blocker_mutex);
        events_blocker_release = true;
    }
    events_blocker_cv.notify_all();
}

nlohmann::json load_corpus() {
    std::ifstream stream(std::string(kWorkerEventsDataDir) +
                          "/avui_worker_events_v1.json");
    if (!stream) {
        throw std::runtime_error(std::string("cannot open fixture in ") +
                                kWorkerEventsDataDir);
    }
    nlohmann::json corpus;
    stream >> corpus;
    return corpus;
}

// Drains twice per op: a record posted mid-drain (by the timer lane running
// inside the same cycle) is only delivered by a second pass.
void drain_all(Queue &queue) {
    (void)queue.drain(256);
    (void)queue.drain(256);
}

bool wait_for_worker_state(WidgetWorkerFacility &facility, Queue &queue,
                          std::uint64_t task_id, WorkerState state) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(5);
    while (std::chrono::steady_clock::now() < deadline) {
        (void)queue.drain(256);
        const auto snapshot = facility.snapshot(task_id);
        if (snapshot.has_value() && snapshot->state == state) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return false;
}

// Drive one corpus case against a fresh facility; returns the canonical
// record stream its observer collected. Returns nullopt (with a gtest
// failure recorded) when a step cannot complete.
std::optional<std::vector<std::string>> replay_worker_event_case(
    const nlohmann::json &case_object) {
    reset_events_blocker();
    VirtualClock clock;
    Queue queue;
    Scheduler scheduler(clock, queue);
    const nlohmann::json config =
        case_object.value("config", nlohmann::json::object());
    const std::size_t max_workers =
        config.value("maxWorkers", std::size_t{1});
    const std::size_t max_pending =
        config.value("maxPending", std::size_t{4});
    const std::int64_t completion_timeout_ms =
        config.value("completionTimeoutMs", std::int64_t{30000});
    WidgetWorkerFacility facility(queue, scheduler, nullptr, max_workers,
                                  max_pending, completion_timeout_ms);
    const std::string case_name = case_object["name"].get<std::string>();
    // Fatal ASSERT_* macros early-return void, which cannot exit this
    // non-void helper; failures are recorded non-fatally and surfaced as
    // nullopt so the caller reports the diverged case.
    if (!facility.registry()
             .add<blocking_role>("corpus::blocking_role", "corpus")
             .ok ||
        !facility.registry()
             .add<double_role>("corpus::double_role", "corpus")
             .ok ||
        !facility.registry()
             .add<throwing_role>("corpus::throwing_role", "corpus")
             .ok) {
        ADD_FAILURE() << "case " << case_name << ": role registration failed";
        return std::nullopt;
    }
    std::vector<WorkerLifecycleRecord> collected;
    if (facility.add_worker_observer(
            [&collected](const WorkerLifecycleRecord &record) {
                collected.push_back(record);
            }) <= 0) {
        ADD_FAILURE() << "case " << case_name << ": observer rejected";
        return std::nullopt;
    }

    for (const auto &step : case_object["steps"]) {
        const std::string op = step["op"].get<std::string>();
        if (op == "submit") {
            const std::string role = step["function"].get<std::string>();
            const std::string qualified_role =
                "corpus::" + role + "_role";
            const WidgetWorkerSubmission submission = facility.submit(
                qualified_role, step.contains("payload") ? step["payload"]
                                                          : nlohmann::json(nullptr),
                [](const WidgetWorkerCompletion &) {}, nullptr,
                step.contains("group") && !step["group"].is_null()
                    ? step["group"].get<std::string>()
                    : std::string(),
                step.contains("exclusive") && step["exclusive"].get<bool>(),
                step["name"].get<std::string>());
            if (!submission.accepted) {
                ADD_FAILURE() << "case " << case_name << ": submit rejected";
                return std::nullopt;
            }
        } else if (op == "waitForState") {
            const std::uint64_t task_id = step["taskId"].get<std::uint64_t>();
            const WorkerState expected = [](const std::string &text) {
                if (text == "pending") return WorkerState::Pending;
                if (text == "running") return WorkerState::Running;
                if (text == "completed") return WorkerState::Completed;
                if (text == "failed") return WorkerState::Failed;
                if (text == "cancelled") return WorkerState::Cancelled;
                if (text == "abandoned") return WorkerState::Abandoned;
                throw std::runtime_error("unknown worker state " + text);
            }(step["state"].get<std::string>());
            if (!wait_for_worker_state(facility, queue, task_id,
                                      expected)) {
                ADD_FAILURE()
                    << "case " << case_name << ": task " << task_id
                    << " never reached " << step["state"].get<std::string>();
                return std::nullopt;
            }
        } else if (op == "cancel") {
            if (!facility.cancel(step["taskId"].get<std::uint64_t>())) {
                ADD_FAILURE() << "case " << case_name << ": cancel refused";
                return std::nullopt;
            }
        } else if (op == "drain") {
            drain_all(queue);
        } else if (op == "advance") {
            clock.advance_ms(step["ms"].get<std::int64_t>());
        } else if (op == "runDue") {
            (void)scheduler.run_due();
        } else if (op == "releaseBlocker") {
            release_events_blocker();
        } else { // pragma: no cover - corpus grammar is closed
            ADD_FAILURE() << "unknown worker-event step op " << op;
            return std::nullopt;
        }
    }
    facility.close();
    std::vector<std::string> replayed;
    replayed.reserve(collected.size());
    for (const WorkerLifecycleRecord &record : collected) {
        replayed.push_back(canonical_worker_event(record));
    }
    return replayed;
}

} // namespace

TEST(WorkerEvents, CorpusGrammarIsClosed) {
    const nlohmann::json corpus = load_corpus();
    EXPECT_EQ(corpus["schema"].get<std::string>(), "avui.worker-events/v1");
    std::vector<std::string> states;
    for (const WorkerState state :
         {WorkerState::Pending, WorkerState::Running,
          WorkerState::Completed, WorkerState::Failed,
          WorkerState::Cancelled, WorkerState::Abandoned}) {
        states.push_back(to_string(state));
    }
    std::sort(states.begin(), states.end());
    EXPECT_EQ(states, corpus["states"].get<std::vector<std::string>>());
    EXPECT_EQ(corpus["exceptionKinds"].get<std::vector<std::string>>(),
              std::vector<std::string>({"", "error", "timeout"}));
    WorkerLifecycleRecord probe;
    probe.worker_id = 1;
    probe.name = "grammar";
    probe.group = "probe";
    probe.new_state = WorkerState::Pending;
    // items() borrows the document, so it must be materialized first:
    // iterating a temporary leaves the proxy dangling.
    const nlohmann::json document = worker_event_document(probe);
    std::vector<std::string> record_keys;
    for (const auto &entry : document.items()) {
        record_keys.push_back(entry.key());
    }
    std::sort(record_keys.begin(), record_keys.end());
    EXPECT_EQ(record_keys,
              corpus["recordKeys"].get<std::vector<std::string>>());
    EXPECT_EQ(corpus["functionRoles"].get<std::vector<std::string>>(),
              std::vector<std::string>({"blocking", "double", "throwing"}));
    for (const auto &case_object : corpus["cases"]) {
        EXPECT_FALSE(case_object["expectedRecords"]
                         .get<std::vector<std::string>>()
                         .empty())
            << "case " << case_object["name"].get<std::string>()
            << " has no frozen record stream";
    }
}

TEST(WorkerEvents, CorpusCasesReplayToFrozenRecordStreams) {
    const nlohmann::json corpus = load_corpus();
    for (const auto &case_object : corpus["cases"]) {
        const std::string name = case_object["name"].get<std::string>();
        const auto replayed = replay_worker_event_case(case_object);
        ASSERT_TRUE(replayed.has_value()) << "case " << name << " diverged";
        EXPECT_EQ(*replayed,
                  case_object["expectedRecords"]
                      .get<std::vector<std::string>>())
            << "case " << name << " diverged from the frozen record stream";
    }
}

} // namespace avui::test

// Golden E2E for the worker scalar-progress surface (AVUI-RUN-051/052):
// one mounted tile driven by the latest-value-coalesced progress channel,
// then by the typed per-call deadline. Cross-runtime parity with the Python
// golden tests/golden/display-lists/r6_worker_progress.jsonl (AVUI-TEST-035).
//
// Frame 1: the mounted idle tile. Frame 2: a 12-step call parks with its
// latest scalar on screen. Frame 3: a 3-step call at t=100. Frame 4: a
// deadline-bounded 99-step call coalesces "99/99" onto the provider lane,
// then the deadline overwrites "deadline" in one drain.
#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <utility>

#include <avui/runtime/application.hpp>
#include <avui/runtime/widget_worker.hpp>

#include "golden_harness.hpp"

namespace avui::golden {
namespace {

// File-local parking gate: the payload reports every step scalar first,
// then parks the call until the scenario releases it.
std::mutex gate_mutex;
std::condition_variable gate_cv;
bool gate_started = false;
bool gate_release = false;

void reset_gate() {
    std::lock_guard<std::mutex> lock(gate_mutex);
    gate_started = false;
    gate_release = false;
}

void release_gate() {
    {
        std::lock_guard<std::mutex> lock(gate_mutex);
        gate_release = true;
    }
    gate_cv.notify_all();
}

bool wait_for_started() {
    std::unique_lock<std::mutex> lock(gate_mutex);
    return gate_cv.wait_for(lock, std::chrono::seconds(5),
                            [] { return gate_started; });
}

nlohmann::json golden_progressing_payload(const nlohmann::json& input) {
    const int steps = input.at("steps").get<int>();
    const WorkerProgressReporter reporter = current_worker_progress();
    for (int index = 1; index <= steps; ++index) {
        reporter(static_cast<std::uint64_t>(index),
                static_cast<std::uint64_t>(steps));
    }
    {
        std::lock_guard<std::mutex> lock(gate_mutex);
        gate_started = true;
    }
    gate_cv.notify_all();
    std::unique_lock<std::mutex> lock(gate_mutex);
    gate_cv.wait(lock, [] { return gate_release; });
    return {{"value", steps}};
}

bool wait_for_provider_depth(Queue& queue, std::size_t depth) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(5);
    while (queue.depth(Lane::Provider) < depth &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::yield();
    }
    return queue.depth(Lane::Provider) >= depth;
}

TEST(GoldenR6WorkerProgress, ScalarProgressAndDeadlineAdvanceTheTile) {
    Harness harness;
    WidgetWorkerFacility& facility = harness.app().widget_workers();
    ASSERT_TRUE(facility.registry()
                    .add<&golden_progressing_payload>(
                        "golden::progressing_payload", "test")
                    .ok);

    auto tile_owner = std::make_unique<Label>("idle");
    Label* tile = tile_owner.get();
    ASSERT_GE(facility.add_progress_observer(
                  [&harness, tile](const WorkerProgressRecord& record) {
                      tile->set_text(
                          std::to_string(record.completed) + "/" +
                          (record.total.has_value()
                               ? std::to_string(*record.total)
                               : std::string("None")));
                      harness.pipeline().invalidate_all();
                  }),
              1);
    harness.mount("tiles", std::move(tile_owner));
    harness.app().drain(128);

    // Frame 1: the mounted idle tile.
    ASSERT_TRUE(harness.render());

    const auto on_completion =
        [&harness, tile](const WidgetWorkerCompletion& completion) {
            if (completion.error == WidgetWorkerErrorCode::DeadlineExceeded) {
                tile->set_text("deadline");
                harness.pipeline().invalidate_all();
            }
        };
    const auto submit = [&](int steps,
                            std::optional<std::int64_t> deadline_ms) {
        reset_gate();
        const WidgetWorkerSubmission submission = facility.submit(
            "golden::progressing_payload", {{"steps", steps}},
            on_completion, nullptr, "golden", false, "golden-worker",
            deadline_ms, nullptr);
        EXPECT_TRUE(submission.accepted);
        EXPECT_TRUE(wait_for_started());
        return submission.task_id;
    };

    // Frame 2: the 12-step call parks with its latest scalar on screen.
    (void)submit(12, std::nullopt);
    harness.advance_ms(50);
    harness.app().drain(128);
    ASSERT_TRUE(harness.render());

    release_gate();
    ASSERT_TRUE(wait_for_provider_depth(harness.app().queue(), 1));
    reset_gate();
    harness.app().drain(128);

    // Frame 3: the 3-step call at t=100.
    (void)submit(3, std::nullopt);
    harness.advance_ms(50);
    harness.app().drain(128);
    ASSERT_TRUE(harness.render());

    release_gate();
    ASSERT_TRUE(wait_for_provider_depth(harness.app().queue(), 1));
    reset_gate();
    harness.app().drain(128);

    // Frame 4: the deadline-bounded 99-step call coalesces "99/99" onto the
    // provider lane, then the deadline overwrites "deadline" in one drain.
    (void)submit(99, std::optional<std::int64_t>(50));
    harness.advance_ms(50);
    harness.app().drain(128);
    ASSERT_TRUE(harness.render());

    // The abandoned call still finishes on its own thread and counts as
    // completed without posting anything (RUN-052: never force-stopped).
    release_gate();
    const auto wall_deadline = std::chrono::steady_clock::now() +
                               std::chrono::seconds(5);
    while (facility.counters().completed < 3 &&
           std::chrono::steady_clock::now() < wall_deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(facility.counters().completed, 3u);
    harness.app().drain(128);
    facility.close();
    harness.expect_golden("r6_worker_progress");
}

} // namespace
} // namespace avui::golden

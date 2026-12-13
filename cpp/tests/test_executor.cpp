// Bounded thread executor tests — AVUI-RUN-040 (file 03 §4.4.5).
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <mutex>
#include <thread>

#include <avui/runtime/executor.hpp>

namespace avui::test {
namespace {

TEST(ThreadExecutor, RunsSubmittedTasks) {
    ThreadExecutor exec(2);
    std::atomic<int> count{0};
    for (int i = 0; i < 50; ++i) {
        ASSERT_TRUE(exec.try_submit([&count] { ++count; }));
    }
    exec.shutdown();
    EXPECT_EQ(count.load(), 50);
    const auto c = exec.counters();
    EXPECT_EQ(c.submitted, 50u);
    EXPECT_EQ(c.completed, 50u);
    EXPECT_EQ(c.skipped, 0u);
}

TEST(ThreadExecutor, BoundedSubmissionQueueSkipsAndCounts) {
    // AVUI-RUN-040: a full submission queue SKIPS the submission and counts
    // it — never blocks the poster, never grows unboundedly.
    ThreadExecutor exec(1, 2); // one worker, queue capacity 2
    std::mutex m;
    std::condition_variable cv;
    bool release = false;
    std::atomic<bool> held{false};
    // Occupy the single worker.
    ASSERT_TRUE(exec.try_submit([&] {
        held = true;
        std::unique_lock<std::mutex> lock(m);
        cv.wait(lock, [&] { return release; });
    }));
    // Wait until the worker holds the blocker (queue drained) so the
    // capacity accounting below is deterministic.
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(5);
    while (!held.load() && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_TRUE(held.load());
    while (exec.pending() != 0 &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(exec.pending(), 0u);
    // Fill the queue (2), the next two must be refused.
    std::atomic<int> ran{0};
    ASSERT_TRUE(exec.try_submit([&] { ++ran; }));
    ASSERT_TRUE(exec.try_submit([&] { ++ran; }));
    EXPECT_FALSE(exec.try_submit([&] { ++ran; }));
    EXPECT_FALSE(exec.try_submit([&] { ++ran; }));
    {
        std::lock_guard<std::mutex> lock(m);
        release = true;
    }
    cv.notify_all();
    exec.shutdown();
    const auto c = exec.counters();
    EXPECT_EQ(c.submitted, 3u);
    EXPECT_EQ(c.skipped, 2u);
    EXPECT_EQ(ran.load(), 2);
}

TEST(ThreadExecutor, DefaultPoolBound) {
    // min(32, 2 × CPUs), at least 1 (DS:DATA-031).
    const std::size_t pool = default_executor_pool_size();
    EXPECT_GE(pool, 1u);
    EXPECT_LE(pool, 32u);
}

TEST(ThreadExecutor, ThrowingTasksAreContained) {
    ThreadExecutor exec(1);
    ASSERT_TRUE(exec.try_submit([] { throw std::runtime_error("boom"); }));
    std::atomic<int> after{0};
    ASSERT_TRUE(exec.try_submit([&] { after = 1; }));
    exec.shutdown();
    EXPECT_EQ(after.load(), 1); // the worker survived
    EXPECT_EQ(exec.counters().exceptions, 1u);
}

TEST(ThreadExecutor, ShutdownRejectsNewSubmissions) {
    ThreadExecutor exec(1);
    exec.shutdown();
    EXPECT_FALSE(exec.try_submit([] {}));
    EXPECT_EQ(exec.counters().skipped, 1u);
}

TEST(ThreadExecutor, SubmissionHandleCancelsOnlyQueuedWork) {
    // AVUI-RUN-048: one typed handle removes its work while still queued;
    // a claimed or finished work refuses cancellation instead of pretending
    // success (AVUI-ADR-0009: running threads are never force-stopped).
    ThreadExecutor exec(1, 4);
    std::mutex m;
    std::condition_variable cv;
    bool release = false;
    std::atomic<bool> held{false};
    const auto blocker = exec.submit([&] {
        held = true;
        std::unique_lock<std::mutex> lock(m);
        cv.wait(lock, [&] { return release; });
    });
    ASSERT_TRUE(blocker.has_value());
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(5);
    while ((!held.load() || exec.pending() != 0) &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_TRUE(held.load());
    ASSERT_EQ(exec.pending(), 0u);
    EXPECT_EQ(blocker->state(), ThreadWorkState::Running);
    EXPECT_FALSE(blocker->cancel());

    const auto queued = exec.submit([] {});
    ASSERT_TRUE(queued.has_value());
    EXPECT_EQ(queued->state(), ThreadWorkState::Queued);
    EXPECT_TRUE(queued->cancel());
    EXPECT_EQ(queued->state(), ThreadWorkState::Cancelled);
    EXPECT_FALSE(queued->cancel()); // already removed; idempotent refusal
    EXPECT_EQ(exec.counters().cancelled, 1u);

    {
        std::lock_guard<std::mutex> lock(m);
        release = true;
    }
    cv.notify_all();
    exec.shutdown();
    EXPECT_EQ(blocker->state(), ThreadWorkState::Completed);
    EXPECT_FALSE(blocker->cancel()); // terminal work refuses cancellation
    const auto c = exec.counters();
    EXPECT_EQ(c.submitted, 2u);
    EXPECT_EQ(c.completed, 1u);
    EXPECT_EQ(c.cancelled, 1u);
    EXPECT_EQ(c.skipped, 0u);
}

TEST(ThreadExecutor, SubmissionHandleSkipsAndCountsWhenFull) {
    // The handle-returning submission refuses without blocking the poster;
    // a refused submission counts as skipped exactly like try_submit.
    ThreadExecutor exec(1, 1);
    std::mutex m;
    std::condition_variable cv;
    bool release = false;
    std::atomic<bool> held{false};
    ASSERT_TRUE(exec.submit([&] {
        held = true;
        std::unique_lock<std::mutex> lock(m);
        cv.wait(lock, [&] { return release; });
    }).has_value());
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(5);
    while (!held.load() && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_TRUE(held.load());
    ASSERT_TRUE(exec.submit([] {}).has_value());
    EXPECT_FALSE(exec.submit([] {}).has_value()); // queue full
    EXPECT_EQ(exec.counters().skipped, 1u);
    {
        std::lock_guard<std::mutex> lock(m);
        release = true;
    }
    cv.notify_all();
    exec.shutdown();
}

TEST(ThreadExecutor, ThrowingWorkMarksFailedState) {
    ThreadExecutor exec(1);
    const auto handle =
        exec.submit([] { throw std::runtime_error("boom"); });
    ASSERT_TRUE(handle.has_value());
    exec.shutdown();
    EXPECT_EQ(handle->state(), ThreadWorkState::Failed);
    EXPECT_EQ(exec.counters().exceptions, 1u);
}

TEST(ThreadExecutor, QueueCapacityAccessor) {
    ThreadExecutor defaulted;
    EXPECT_EQ(defaulted.queue_capacity(),
              ThreadExecutor::kDefaultQueueCapacity);
    ThreadExecutor custom(1, 7);
    EXPECT_EQ(custom.queue_capacity(), 7u);
    custom.shutdown();
    defaulted.shutdown();
}

} // namespace
} // namespace avui::test

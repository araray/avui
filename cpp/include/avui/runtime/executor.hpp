// Bounded thread executor for blocking work — AVUI-RUN-040 (file 03
// §4.2.2 constraint C3, §4.4.5). No blocking call ever executes on the
// UI-writer context; blocking work (process supervision, file I/O) runs on
// bounded executors whose submission queues are themselves bounded: a full
// submission queue SKIPS the submission and counts it — it never blocks the
// poster and never grows unboundedly. The default pool bound is
// min(32, 2 × CPUs) [DS:DATA-031].
//
// Each submission returns a typed handle (AVUI-RUN-048) that can remove its
// work while it is still queued; running threads are never force-stopped
// (AVUI-ADR-0009).
//
// The executor owns no clock and posts nothing to the runtime queue itself;
// completions ride lane 2 via explicit Queue::post from the submitted task
// (Queue::post is thread-safe).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <vector>

namespace avui {

// AVUI-RUN-040 / DS:DATA-031: default pool bound min(32, 2 × CPUs), at
// least 1 (hardware_concurrency may report 0).
std::size_t default_executor_pool_size() noexcept;

// Per-submission lifecycle of one executor work item (RUN-048).
enum class ThreadWorkState : std::uint8_t {
    Queued,
    Running,
    Completed,
    Failed,
    Cancelled,
};

struct ThreadExecutorWork; // internal per-submission state (defined privately)
class ThreadExecutor;

// Typed per-submission identity (RUN-048): one handle can remove its
// queued work before a worker claims it; a claimed or finished work
// refuses cancellation instead of pretending success.
class ThreadExecutorSubmission {
  public:
    ThreadWorkState state() const;
    // Remove this work while still queued (AVUI-ADR-0009: running
    // threads are never force-stopped); false otherwise.
    bool cancel();

  private:
    friend class ThreadExecutor;
    ThreadExecutorSubmission(ThreadExecutor* owner,
                              std::shared_ptr<ThreadExecutorWork> work);

    ThreadExecutor* owner_;
    std::shared_ptr<ThreadExecutorWork> work_;
};

class ThreadExecutor {
  public:
    struct Counters {
        std::uint64_t submitted = 0;  // accepted submissions
        std::uint64_t skipped = 0;    // submissions refused (queue full/stopping)
        std::uint64_t completed = 0;  // tasks that ran to completion
        std::uint64_t exceptions = 0; // tasks that threw (contained, counted)
        std::uint64_t cancelled = 0;   // queued works removed before start
    };

    // `threads` = worker pool size (0 → default_executor_pool_size());
    // `queue_capacity` = submission-queue bound (0 → kDefaultQueueCapacity).
    explicit ThreadExecutor(std::size_t threads = 0,
                            std::size_t queue_capacity = kDefaultQueueCapacity);
    ~ThreadExecutor(); // shutdown(): stop accepting, drain, join

    ThreadExecutor(const ThreadExecutor&) = delete;
    ThreadExecutor& operator=(const ThreadExecutor&) = delete;

    static constexpr std::size_t kDefaultQueueCapacity = 256;

    // Handle-returning submission (AVUI-RUN-040/048): nullopt when the
    // submission queue is full or the executor is shutting down; counted
    // either way, never blocking the poster.
    std::optional<ThreadExecutorSubmission> submit(std::function<void()> task);

    // Non-blocking submission (AVUI-RUN-040): false when the submission
    // queue is full or the executor is shutting down; counted either way.
    bool try_submit(std::function<void()> task);

    // Stop accepting submissions; waits for queued + running tasks to
    // finish. Idempotent.
    void shutdown();

    Counters counters() const;
    std::size_t pending() const; // queued, not yet started
    std::size_t threads() const { return workers_.size(); }
    std::size_t queue_capacity() const { return queue_capacity_; }

  private:
    friend class ThreadExecutorSubmission;

    void worker_loop();
    bool cancel_work(std::shared_ptr<ThreadExecutorWork> work);

    mutable std::mutex mutex_;
    std::condition_variable cv_;
    std::deque<std::shared_ptr<ThreadExecutorWork>> pending_;
    std::vector<std::thread> workers_;
    std::size_t queue_capacity_;
    Counters counters_;
    bool stopping_ = false;
};

} // namespace avui

// Bounded thread executor for blocking work — AVUI-RUN-040 (file 03
// §4.2.2 constraint C3, §4.4.5). No blocking call ever executes on the
// UI-writer context; blocking work (process supervision, file I/O) runs on
// bounded executors whose submission queues are themselves bounded: a full
// submission queue SKIPS the submission and counts it — it never blocks the
// poster and never grows unboundedly. The default pool bound is
// min(32, 2 × CPUs) [DS:DATA-031].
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
#include <mutex>
#include <thread>
#include <vector>

namespace avui {

// AVUI-RUN-040 / DS:DATA-031: default pool bound min(32, 2 × CPUs), at
// least 1 (hardware_concurrency may report 0).
std::size_t default_executor_pool_size() noexcept;

class ThreadExecutor {
  public:
    struct Counters {
        std::uint64_t submitted = 0;  // accepted submissions
        std::uint64_t skipped = 0;    // submissions refused (queue full/stopping)
        std::uint64_t completed = 0;  // tasks that ran to completion
        std::uint64_t exceptions = 0; // tasks that threw (contained, counted)
    };

    // `threads` = worker pool size (0 → default_executor_pool_size());
    // `queue_capacity` = submission-queue bound (0 → kDefaultQueueCapacity).
    explicit ThreadExecutor(std::size_t threads = 0,
                            std::size_t queue_capacity = kDefaultQueueCapacity);
    ~ThreadExecutor(); // shutdown(): stop accepting, drain, join

    ThreadExecutor(const ThreadExecutor&) = delete;
    ThreadExecutor& operator=(const ThreadExecutor&) = delete;

    static constexpr std::size_t kDefaultQueueCapacity = 256;

    // Non-blocking submission (AVUI-RUN-040): false when the submission
    // queue is full or the executor is shutting down; counted either way.
    bool try_submit(std::function<void()> task);

    // Stop accepting submissions; waits for queued + running tasks to
    // finish. Idempotent.
    void shutdown();

    Counters counters() const;
    std::size_t pending() const; // queued, not yet started
    std::size_t threads() const { return workers_.size(); }

  private:
    void worker_loop();

    mutable std::mutex mutex_;
    std::condition_variable cv_;
    std::deque<std::function<void()>> pending_;
    std::vector<std::thread> workers_;
    std::size_t queue_capacity_;
    Counters counters_;
    bool stopping_ = false;
};

} // namespace avui

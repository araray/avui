// Bounded thread executor implementation — AVUI-RUN-040, DS:DATA-031.
#include <avui/runtime/executor.hpp>

#include <algorithm>
#include <utility>

namespace avui {

std::size_t default_executor_pool_size() noexcept {
    const unsigned hw = std::thread::hardware_concurrency();
    const std::size_t twice = hw == 0 ? 2 : static_cast<std::size_t>(hw) * 2;
    // min(32, 2 × CPUs), at least 1 (AVUI-RUN-040, DS:DATA-031).
    return std::max<std::size_t>(1, std::min<std::size_t>(32, twice));
}

ThreadExecutor::ThreadExecutor(std::size_t threads, std::size_t queue_capacity)
    : queue_capacity_(queue_capacity == 0 ? kDefaultQueueCapacity
                                          : queue_capacity) {
    if (threads == 0) {
        threads = default_executor_pool_size();
    }
    workers_.reserve(threads);
    for (std::size_t i = 0; i < threads; ++i) {
        workers_.emplace_back([this] { worker_loop(); });
    }
}

ThreadExecutor::~ThreadExecutor() {
    shutdown();
}

bool ThreadExecutor::try_submit(std::function<void()> task) {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (stopping_ || pending_.size() >= queue_capacity_) {
            // Bounded submission queue: skip + count, never block the
            // poster (AVUI-RUN-040).
            ++counters_.skipped;
            return false;
        }
        pending_.push_back(std::move(task));
        ++counters_.submitted;
    }
    cv_.notify_one();
    return true;
}

void ThreadExecutor::shutdown() {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (stopping_) {
            return;
        }
        stopping_ = true;
    }
    cv_.notify_all();
    for (std::thread& worker : workers_) {
        if (worker.joinable()) {
            worker.join();
        }
    }
}

ThreadExecutor::Counters ThreadExecutor::counters() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return counters_;
}

std::size_t ThreadExecutor::pending() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return pending_.size();
}

void ThreadExecutor::worker_loop() {
    for (;;) {
        std::function<void()> task;
        {
            std::unique_lock<std::mutex> lock(mutex_);
            cv_.wait(lock, [this] {
                return stopping_ || !pending_.empty();
            });
            if (pending_.empty()) {
                return; // stopping and drained
            }
            task = std::move(pending_.front());
            pending_.pop_front();
        }
        try {
            task();
        } catch (...) {
            // A throwing task is contained and counted; it never kills the
            // worker (AVUI-DAT-005 analogue).
            std::lock_guard<std::mutex> lock(mutex_);
            ++counters_.exceptions;
            continue;
        }
        std::lock_guard<std::mutex> lock(mutex_);
        ++counters_.completed;
    }
}

} // namespace avui

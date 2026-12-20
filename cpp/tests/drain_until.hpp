#pragma once

#include <avui/runtime/queue.hpp>
#include <chrono>
#include <thread>

namespace avui::test_support {

// Persistence callbacks can post work back to the writer. Keep pumping until
// the observable completion, including a final drain after a slow fsync.
// The real-time deadline is a deadlock guard, independent of VirtualClock.
template <typename Predicate>
bool drain_until(Queue& queue, Predicate complete) {
    using namespace std::chrono;
    const auto deadline = steady_clock::now() + seconds(15);
    for (;;) {
        const auto processed = queue.drain(4096);
        if (complete()) {
            return true;
        }
        if (steady_clock::now() >= deadline) {
            queue.drain(4096);
            return complete();
        }
        if (processed == 0) {
            std::this_thread::sleep_for(milliseconds(1));
        }
    }
}

} // namespace avui::test_support

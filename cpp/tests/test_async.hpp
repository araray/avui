#pragma once

#include <chrono>
#include <thread>

#include <avui/runtime/application.hpp>

namespace avui::test_support {

template <typename Predicate>
bool wait_until(
    Application& application, Predicate&& predicate,
    std::chrono::milliseconds timeout = std::chrono::milliseconds(2000)) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    do {
        application.drain(4096);
        if (predicate()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    } while (std::chrono::steady_clock::now() < deadline);
    application.drain(4096);
    return predicate();
}

} // namespace avui::test_support

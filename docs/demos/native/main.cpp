// One bounded writer turn, no terminal required.
#include <avui/backend/headless.hpp>
#include <avui/runtime/embedding.hpp>
#include <avui/runtime/terminal_session.hpp>

#include <iostream>
#include <thread>

int main() {
    bool received = false;
    avui::Runtime runtime;
    avui::backend::HeadlessBackend screen(
        avui::backend::HeadlessBackend::Config{{32, 6}, "manual", 4});
    avui::TerminalOptions options;
    options.external_backend = &screen;
    avui::TerminalSession session(runtime, options);

    auto result = avui::PostResult::Rejected;
    std::thread producer([&] {
        result = runtime.post_to_ui([&] { received = runtime.is_writer_thread(); });
    });
    producer.join();
    if (result != avui::PostResult::Accepted) {
        return 1;
    }
    (void)runtime.run_loop_once();
    if (!received || runtime.request_shutdown("example complete") ==
                         avui::PostResult::Rejected) {
        return 2;
    }
    (void)runtime.run_loop_once();
    session.release();
    std::cout << "Delivered on the UI writer\n";
}

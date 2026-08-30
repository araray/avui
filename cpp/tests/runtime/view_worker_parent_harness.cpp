// Abrupt parent used to prove isolated worker parent-death enforcement.
#include <avui/runtime/worker_process.hpp>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <string>
#include <thread>
#include <utility>
#include <unistd.h>

int main(int argc, char** argv) {
    if (argc != 4) {
        return 2;
    }
    try {
        avui::Queue queue;
        auto spawner = avui::make_posix_view_worker_spawner(queue);
        avui::ViewWorkerConfig config;
        config.view_id = "metrics";
        config.peer_id = "view:metrics";
        config.argv = {argv[1], "linger", argv[3]};
        config.theme_digest = "sha256:theme";
        avui::ViewWorkerTransportCallbacks callbacks;
        callbacks.on_frame = [](avui::IpcFrame) {};
        callbacks.on_decode_error = [](avui::IpcDecodeError) {};
        callbacks.on_exit = [](avui::ViewWorkerExit) {};
        auto transport = spawner(config, std::move(callbacks));
        {
            std::ofstream pid_file(argv[2]);
            pid_file << transport->pid();
        }
        const auto deadline = std::chrono::steady_clock::now() +
                              std::chrono::seconds(5);
        while (!std::filesystem::exists(argv[3]) &&
               std::chrono::steady_clock::now() < deadline) {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        }
        if (!std::filesystem::exists(argv[3])) {
            return 4;
        }
        ::_exit(0);
    } catch (...) {
        return 3;
    }
}

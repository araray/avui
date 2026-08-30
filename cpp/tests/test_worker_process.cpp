// Real POSIX isolated-View process transport coverage — AVUI-RUN-017/023.
#ifndef _WIN32

#include <gtest/gtest.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <fstream>
#include <spawn.h>
#include <string>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <vector>

#include <avui/runtime/application.hpp>
#include <avui/runtime/worker_process.hpp>

extern char** environ;

namespace {

template <typename Predicate>
bool wait_until(avui::Application& app, Predicate predicate,
                std::chrono::milliseconds timeout = std::chrono::seconds(5)) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (std::chrono::steady_clock::now() < deadline) {
        (void)app.drain(4096);
        if (predicate()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    (void)app.drain(4096);
    return predicate();
}

TEST(WorkerProcess, RealHandshakeRedirectedStdioAndGracefulExit) {
    avui::VirtualClock clock;
    avui::Application app("process-worker", clock);
    app.views().set_mode(avui::ViewLifecycleMode::IsolationWarmth);
    app.views().add("metrics");
    avui::ViewWorkerSupervisor supervisor(
        app.views(), app.scheduler(), clock, "run-process",
        avui::make_posix_view_worker_spawner(app.queue()));
    std::vector<avui::IpcFrame> observed;
    supervisor.add_frame_observer(
        [&observed](std::string_view, const avui::IpcFrame& frame) {
            observed.push_back(frame);
        });
    avui::ViewWorkerConfig config;
    config.view_id = "metrics";
    config.peer_id = "view:metrics";
    config.argv = {AVUI_VIEW_WORKER_PROCESS_HELPER, "healthy"};
    config.theme_digest = "sha256:theme";
    supervisor.add(std::move(config));
    supervisor.start("metrics");

    ASSERT_TRUE(wait_until(app, [&] {
        return supervisor.status("metrics") ==
                   avui::ViewWorkerStatus::Running &&
               !observed.empty();
    }));
    const auto metric = std::find_if(
        observed.begin(), observed.end(), [](const avui::IpcFrame& frame) {
            return frame.type == avui::IpcMessageType::Metric;
        });
    ASSERT_NE(metric, observed.end());
    const auto payload = avui::decode_ipc_json(metric->payload);
    EXPECT_EQ(payload["stdio_isatty"],
              (nlohmann::json::array({false, false, false})));
    EXPECT_EQ(payload["view"], "metrics");

    supervisor.stop("metrics", "test complete");
    ASSERT_TRUE(wait_until(app, [&] {
        return supervisor.status("metrics") == avui::ViewWorkerStatus::Stopped;
    }));
    EXPECT_EQ(supervisor.inspect()["workers"][0]["pid"], nullptr);
}

TEST(WorkerProcess, FinalFrameIsDeliveredBeforeUnexpectedExit) {
    avui::VirtualClock clock;
    avui::Application app("final-frame", clock);
    app.views().set_mode(avui::ViewLifecycleMode::IsolationWarmth);
    app.views().add("metrics");
    avui::ViewWorkerSupervisor supervisor(
        app.views(), app.scheduler(), clock, "run-final-frame",
        avui::make_posix_view_worker_spawner(app.queue()));
    std::vector<avui::IpcFrame> observed;
    supervisor.add_frame_observer(
        [&observed](std::string_view, const avui::IpcFrame& frame) {
            observed.push_back(frame);
        });
    avui::ViewWorkerConfig config;
    config.view_id = "metrics";
    config.peer_id = "view:metrics";
    config.argv = {AVUI_VIEW_WORKER_PROCESS_HELPER, "exit-after-welcome"};
    config.theme_digest = "sha256:theme";
    config.restart_max_attempts = 0;
    supervisor.add(std::move(config));
    supervisor.start("metrics");

    ASSERT_TRUE(wait_until(app, [&] {
        return supervisor.status("metrics") ==
                   avui::ViewWorkerStatus::Exhausted &&
               std::any_of(observed.begin(), observed.end(),
                           [](const avui::IpcFrame& frame) {
                               return frame.type ==
                                      avui::IpcMessageType::Metric;
                           });
    }));
}

#ifdef __linux__
TEST(WorkerProcess, AbruptParentDeathKillsWorker) {
    const std::string stem =
        "/tmp/avui-worker-parent-" + std::to_string(::getpid());
    const std::string pid_path = stem + ".pid";
    const std::string ready_path = stem + ".ready";
    (void)::unlink(pid_path.c_str());
    (void)::unlink(ready_path.c_str());

    std::vector<std::string> storage{
        AVUI_VIEW_WORKER_PARENT_HARNESS,
        AVUI_VIEW_WORKER_PROCESS_HELPER,
        pid_path,
        ready_path,
    };
    std::vector<char*> argv;
    for (std::string& value : storage) {
        argv.push_back(value.data());
    }
    argv.push_back(nullptr);
    pid_t harness = -1;
    ASSERT_EQ(::posix_spawnp(&harness, storage[0].c_str(), nullptr, nullptr,
                             argv.data(), environ),
              0);
    int harness_status = 0;
    ASSERT_EQ(::waitpid(harness, &harness_status, 0), harness);
    ASSERT_TRUE(WIFEXITED(harness_status));
    ASSERT_EQ(WEXITSTATUS(harness_status), 0);

    std::ifstream pid_file(pid_path);
    pid_t worker = -1;
    ASSERT_TRUE(pid_file >> worker);
    ASSERT_GT(worker, 0);
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (::kill(worker, 0) == 0 &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    EXPECT_EQ(::kill(worker, 0), -1);
    EXPECT_EQ(errno, ESRCH);
    (void)::unlink(pid_path.c_str());
    (void)::unlink(ready_path.c_str());
}
#endif

} // namespace

#endif

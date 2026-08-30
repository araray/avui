// Portable Win32 isolated-View transport seam coverage — AVUI-RUN-017/023.
#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <thread>
#include <utility>
#include <vector>

#include <avui/runtime/application.hpp>
#include <avui/runtime/worker_process.hpp>

namespace {

struct WindowsProcessState {
    std::mutex mutex;
    std::condition_variable condition;
    std::vector<std::uint8_t> incoming;
    std::size_t incoming_offset = 0;
    std::vector<std::vector<std::uint8_t>> writes;
    bool pipe_closed = false;
    bool done = false;
    int exit_code = 0;
    int terminate_process_calls = 0;
    int terminate_job_calls = 0;
    int destroyed = 0;

    void feed(const std::vector<std::uint8_t>& data) {
        std::lock_guard<std::mutex> lock(mutex);
        incoming.insert(incoming.end(), data.begin(), data.end());
        condition.notify_all();
    }

    void finish(int selected_exit_code) {
        std::lock_guard<std::mutex> lock(mutex);
        exit_code = selected_exit_code;
        done = true;
        pipe_closed = true;
        condition.notify_all();
    }

    std::size_t write_count() {
        std::lock_guard<std::mutex> lock(mutex);
        return writes.size();
    }

    std::vector<std::uint8_t> written(std::size_t index) {
        std::lock_guard<std::mutex> lock(mutex);
        return writes.at(index);
    }

    int terminate_process_count() {
        std::lock_guard<std::mutex> lock(mutex);
        return terminate_process_calls;
    }

    int terminate_job_count() {
        std::lock_guard<std::mutex> lock(mutex);
        return terminate_job_calls;
    }
};

class FakeWindowsWorkerProcess final
    : public avui::WindowsViewWorkerOwnedProcess {
public:
    explicit FakeWindowsWorkerProcess(
        std::shared_ptr<WindowsProcessState> state)
        : state_(std::move(state)) {}

    ~FakeWindowsWorkerProcess() override {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->destroyed;
    }

    std::int64_t pid() const noexcept override { return 7001; }

    avui::WindowsWorkerRead read(std::size_t max_bytes) override {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (state_->incoming_offset < state_->incoming.size()) {
            const std::size_t amount = std::min(
                max_bytes, state_->incoming.size() - state_->incoming_offset);
            const auto begin =
                state_->incoming.begin() +
                static_cast<std::ptrdiff_t>(state_->incoming_offset);
            std::vector<std::uint8_t> selected(
                begin, begin + static_cast<std::ptrdiff_t>(amount));
            state_->incoming_offset += amount;
            return {avui::WindowsWorkerReadStatus::Data, std::move(selected)};
        }
        if (state_->pipe_closed) {
            return {avui::WindowsWorkerReadStatus::EndOfStream, {}};
        }
        return {avui::WindowsWorkerReadStatus::WouldBlock, {}};
    }

    void write(const std::vector<std::uint8_t>& data) override {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (state_->pipe_closed) {
            throw avui::ViewWorkerProcessError("fake pipe closed");
        }
        state_->writes.push_back(data);
        state_->condition.notify_all();
    }

    bool wait(std::uint32_t timeout_ms) override {
        std::unique_lock<std::mutex> lock(state_->mutex);
        if (!state_->done) {
            (void)state_->condition.wait_for(
                lock, std::chrono::milliseconds(timeout_ms));
        }
        return state_->done;
    }

    int exit_code() override {
        std::lock_guard<std::mutex> lock(state_->mutex);
        return state_->exit_code;
    }

    void terminate_process() noexcept override {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->terminate_process_calls;
    }

    void terminate_job() noexcept override {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->terminate_job_calls;
        state_->done = true;
        state_->pipe_closed = true;
        state_->condition.notify_all();
    }

private:
    std::shared_ptr<WindowsProcessState> state_;
};

template <typename Predicate>
bool wait_until(avui::Application& app, Predicate predicate,
                std::chrono::milliseconds timeout = std::chrono::seconds(3)) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (std::chrono::steady_clock::now() < deadline) {
        (void)app.drain(4096);
        if (predicate()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
    (void)app.drain(4096);
    return predicate();
}

struct WindowsFixture {
    avui::VirtualClock clock;
    avui::Application app{"windows-worker", clock};
    std::shared_ptr<WindowsProcessState> process =
        std::make_shared<WindowsProcessState>();
    std::unique_ptr<avui::ViewWorkerSupervisor> supervisor;

    WindowsFixture() {
        app.views().set_mode(avui::ViewLifecycleMode::IsolationWarmth);
        app.views().add("metrics");
        supervisor = std::make_unique<avui::ViewWorkerSupervisor>(
            app.views(), app.scheduler(), clock, "run-windows",
            avui::make_windows_view_worker_spawner(
                app.queue(), {},
                [state = process](const avui::ViewWorkerConfig&) {
                    return std::make_unique<FakeWindowsWorkerProcess>(state);
                }));
        avui::ViewWorkerConfig config;
        config.view_id = "metrics";
        config.peer_id = "view:metrics";
        config.argv = {"worker.exe", "--serve"};
        config.theme_digest = "sha256:theme";
        config.restart_max_attempts = 0;
        supervisor->add(std::move(config));
    }

    void hello() {
        avui::IpcHello hello{avui::IpcPeerRole::ViewWorker,
                             "view:metrics",
                             7001,
                             {1, 0},
                             {"codec:json", "heartbeat"}};
        process->feed(avui::encode_ipc_frame(
            {0, avui::IpcMessageType::Hello,
             avui::encode_ipc_json(avui::ipc_hello_to_json(hello))}));
    }
};

TEST(WindowsWorkerProcess, HandshakeAndFinalFramePrecedeExit) {
    WindowsFixture fixture;
    std::vector<avui::IpcFrame> observed;
    fixture.supervisor->add_frame_observer(
        [&observed](std::string_view, const avui::IpcFrame& frame) {
            observed.push_back(frame);
        });
    fixture.supervisor->start("metrics");
    fixture.hello();
    ASSERT_TRUE(wait_until(fixture.app, [&] {
        return fixture.supervisor->status("metrics") ==
                   avui::ViewWorkerStatus::Running &&
               fixture.process->write_count() != 0;
    }));
    avui::IpcFrameDecoder decoder;
    const auto welcome = decoder.feed(fixture.process->written(0));
    ASSERT_EQ(welcome.frames.size(), 1u);
    EXPECT_EQ(welcome.frames[0].type, avui::IpcMessageType::Welcome);

    fixture.process->feed(avui::encode_ipc_frame(
        {0, avui::IpcMessageType::Metric,
         avui::encode_ipc_json(
             {{"$schema", "avui.ipc.test-metric/v1"}, {"value", 42}})}));
    fixture.process->finish(7);
    ASSERT_TRUE(wait_until(fixture.app, [&] {
        return fixture.supervisor->status("metrics") ==
                   avui::ViewWorkerStatus::Exhausted &&
               std::any_of(observed.begin(), observed.end(),
                           [](const avui::IpcFrame& frame) {
                               return frame.type ==
                                      avui::IpcMessageType::Metric;
                           });
    }));
    EXPECT_EQ(fixture.process->terminate_job_count(), 1);
}

TEST(WindowsWorkerProcess, ShutdownEscalatesLeaderThenJob) {
    WindowsFixture fixture;
    fixture.supervisor->start("metrics");
    fixture.hello();
    ASSERT_TRUE(wait_until(fixture.app, [&] {
        return fixture.supervisor->status("metrics") ==
               avui::ViewWorkerStatus::Running;
    }));
    fixture.supervisor->stop("metrics", "test shutdown");
    ASSERT_TRUE(wait_until(
        fixture.app, [&] { return fixture.process->write_count() >= 2; }));
    avui::IpcFrameDecoder decoder;
    const auto control = decoder.feed(fixture.process->written(1));
    ASSERT_EQ(control.frames.size(), 1u);
    EXPECT_EQ(control.frames[0].type, avui::IpcMessageType::Control);

    fixture.clock.advance_ms(3'000);
    (void)fixture.app.drain(4096);
    EXPECT_EQ(fixture.process->terminate_process_count(), 1);
    EXPECT_EQ(fixture.process->terminate_job_count(), 0);
    fixture.clock.advance_ms(3'000);
    ASSERT_TRUE(wait_until(fixture.app, [&] {
        return fixture.supervisor->status("metrics") ==
               avui::ViewWorkerStatus::Stopped;
    }));
    EXPECT_GE(fixture.process->terminate_job_count(), 1);
}

TEST(WindowsWorkerProcess, NativeLauncherIsUnavailableOffWindows) {
#ifndef _WIN32
    avui::Queue queue;
    EXPECT_THROW((void)avui::make_windows_view_worker_spawner(queue),
                 avui::ViewWorkerProcessError);
#else
    GTEST_SKIP() << "native launcher exists on Windows";
#endif
}

#ifdef _WIN32
TEST(WindowsWorkerProcess, NativeHandshakeRedirectedStdioAndGracefulExit) {
    avui::VirtualClock clock;
    avui::Application app("native-windows-worker", clock);
    app.views().set_mode(avui::ViewLifecycleMode::IsolationWarmth);
    app.views().add("metrics");
    avui::ViewWorkerSupervisor supervisor(
        app.views(), app.scheduler(), clock, "run-native-windows",
        avui::make_windows_view_worker_spawner(app.queue()));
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
    ASSERT_TRUE(wait_until(
        app,
        [&] {
            return supervisor.status("metrics") ==
                       avui::ViewWorkerStatus::Running &&
                   std::any_of(observed.begin(), observed.end(),
                               [](const avui::IpcFrame& frame) {
                                   return frame.type ==
                                          avui::IpcMessageType::Metric;
                               });
        },
        std::chrono::seconds(10)));
    const auto metric = std::find_if(
        observed.begin(), observed.end(), [](const avui::IpcFrame& frame) {
            return frame.type == avui::IpcMessageType::Metric;
        });
    ASSERT_NE(metric, observed.end());
    EXPECT_EQ(avui::decode_ipc_json(metric->payload)["stdio_isatty"],
              (nlohmann::json::array({false, false, false})));
    supervisor.stop("metrics", "test complete");
    EXPECT_TRUE(wait_until(
        app,
        [&] {
            return supervisor.status("metrics") ==
                   avui::ViewWorkerStatus::Stopped;
        },
        std::chrono::seconds(10)));
}
#endif

} // namespace

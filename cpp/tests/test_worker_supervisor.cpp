// Deterministic supervision conformance — AVUI-RUN-017/020/042.
#include <gtest/gtest.h>

#include <cstdint>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/runtime/application.hpp>
#include <avui/runtime/worker_supervisor.hpp>

namespace {

struct FakeState {
    std::int64_t pid = 0;
    avui::ViewWorkerTransportCallbacks callbacks;
    std::vector<avui::IpcFrame> sent;
    int terminate_calls = 0;
    int kill_calls = 0;
    bool fail_sends = false;
};

class FakeTransport final : public avui::ViewWorkerTransport {
public:
    explicit FakeTransport(std::shared_ptr<FakeState> state)
        : state_(std::move(state)) {}

    std::int64_t pid() const noexcept override { return state_->pid; }
    avui::IpcEnqueueResult send(avui::IpcFrame frame) override {
        if (state_->fail_sends) {
            throw std::runtime_error("transport write failed");
        }
        state_->sent.push_back(std::move(frame));
        return avui::IpcEnqueueResult::Accepted;
    }
    void request_terminate() noexcept override { ++state_->terminate_calls; }
    void force_kill() noexcept override { ++state_->kill_calls; }

private:
    std::shared_ptr<FakeState> state_;
};

struct ReadyFixture {
    avui::VirtualClock clock;
    avui::Application app{"workers", clock};
    std::vector<std::shared_ptr<FakeState>> states;
    int spawn_calls = 0;
    bool fail_all_spawns = false;
    std::unique_ptr<avui::ViewWorkerSupervisor> supervisor;

    ReadyFixture() {
        app.views().set_mode(avui::ViewLifecycleMode::IsolationWarmth);
        supervisor = std::make_unique<avui::ViewWorkerSupervisor>(
            app.views(), app.scheduler(), clock, "run-1",
            [this](const avui::ViewWorkerConfig&,
                   avui::ViewWorkerTransportCallbacks callbacks)
                -> std::unique_ptr<avui::ViewWorkerTransport> {
                ++spawn_calls;
                if (fail_all_spawns) {
                    throw std::runtime_error("spawn failed");
                }
                auto state = std::make_shared<FakeState>();
                state->pid = 1000 + spawn_calls;
                state->callbacks = std::move(callbacks);
                states.push_back(state);
                return std::make_unique<FakeTransport>(state);
            });
    }

    avui::ViewWorkerConfig config(std::uint32_t attempts = 8) const {
        avui::ViewWorkerConfig result;
        result.view_id = "metrics";
        result.peer_id = "view:metrics";
        result.argv = {"worker"};
        result.theme_digest = "sha256:theme";
        result.view_spec = {{"view", "metrics"}};
        result.config_subset = {{"refresh_ms", 1000}};
        result.restart_max_attempts = attempts;
        return result;
    }

    void add_and_start(std::uint32_t attempts = 8) {
        app.views().add("metrics", {{"focus", "filter"}});
        supervisor->add(config(attempts));
        supervisor->start("metrics");
    }

    void hello(std::size_t index = 0,
               avui::IpcProtocolVersion version = {1, 0}) {
        const auto& state = states.at(index);
        avui::IpcHello hello{avui::IpcPeerRole::ViewWorker,
                             "view:metrics",
                             state->pid,
                             version,
                             {"codec:json", "heartbeat"}};
        state->callbacks.on_frame(
            {0, avui::IpcMessageType::Hello,
             avui::encode_ipc_json(avui::ipc_hello_to_json(hello))});
    }

    void advance(std::int64_t milliseconds) {
        clock.advance_ms(milliseconds);
        (void)app.drain(4096);
    }
};

TEST(WorkerSupervisor, StrictHandshakeMakesWorkerAvailableAndObservable) {
    ReadyFixture fixture;
    fixture.add_and_start();
    EXPECT_EQ(fixture.app.views().state("metrics"), avui::ViewState::WIP);
    ASSERT_EQ(fixture.states.size(), 1u);
    fixture.hello();

    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Running);
    EXPECT_EQ(fixture.app.views().state("metrics"),
              avui::ViewState::AVAILABLE);
    ASSERT_EQ(fixture.states[0]->sent.size(), 1u);
    EXPECT_EQ(fixture.states[0]->sent[0].type,
              avui::IpcMessageType::Welcome);
    const auto welcome = avui::ipc_welcome_from_json(
        avui::decode_ipc_json(fixture.states[0]->sent[0].payload));
    EXPECT_EQ(welcome.run_id, "run-1");
    EXPECT_EQ(welcome.capabilities,
              (std::vector<std::string>{"codec:json", "heartbeat"}));
    EXPECT_EQ(fixture.supervisor->inspect()["workers"][0]["pid"], 1001);
}

TEST(WorkerSupervisor, TwoMissesKillThenRestartWithMonotonicBackoff) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.hello();

    fixture.advance(5'000);
    ASSERT_EQ(fixture.states[0]->sent.back().type,
              avui::IpcMessageType::Ping);
    const auto ping = avui::decode_ipc_json(
        fixture.states[0]->sent.back().payload);
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::Pong,
         avui::encode_ipc_json(
             {{"$schema", "avui.ipc.pong/v1"},
              {"nonce", ping["nonce"]},
              {"ts_ms", fixture.clock.now_ms()}})});

    fixture.advance(5'000); // ping 2
    fixture.advance(5'000); // miss 1, ping 3
    EXPECT_EQ(fixture.states[0]->kill_calls, 0);
    fixture.advance(5'000); // miss 2: terminate
    EXPECT_EQ(fixture.states[0]->kill_calls, 1);
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::AwaitingExit);

    fixture.states[0]->callbacks.on_exit({-1, 9});
    EXPECT_EQ(fixture.app.views().state("metrics"),
              avui::ViewState::UNAVAILABLE);
    EXPECT_TRUE(fixture.app.views().stale("metrics"));
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Backoff);
    EXPECT_EQ(fixture.supervisor->inspect()["workers"][0]["next_restart_ms"],
              20'100);

    fixture.advance(99);
    EXPECT_EQ(fixture.spawn_calls, 1);
    fixture.advance(1);
    EXPECT_EQ(fixture.spawn_calls, 2);
    EXPECT_EQ(fixture.app.views().state("metrics"), avui::ViewState::WIP);
}

TEST(WorkerSupervisor, RestartAttemptsAreStrictlyBounded) {
    ReadyFixture fixture;
    fixture.fail_all_spawns = true;
    fixture.add_and_start(2);
    EXPECT_EQ(fixture.spawn_calls, 1);
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Backoff);
    fixture.advance(100);
    EXPECT_EQ(fixture.spawn_calls, 2);
    fixture.advance(200);
    EXPECT_EQ(fixture.spawn_calls, 3);
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Exhausted);
    fixture.advance(30'000);
    EXPECT_EQ(fixture.spawn_calls, 3);
    EXPECT_EQ(fixture.supervisor->inspect()["workers"][0]
                                               ["restart_attempts"],
              2);
}

TEST(WorkerSupervisor, ShutdownUsesControlThenTerminateThenKillWithoutRestart) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.hello();
    fixture.supervisor->stop("metrics", "application shutdown");
    ASSERT_EQ(fixture.states[0]->sent.back().type,
              avui::IpcMessageType::Control);
    const auto control = avui::decode_ipc_json(
        fixture.states[0]->sent.back().payload);
    EXPECT_EQ(control["operation"], "shutdown");

    fixture.advance(2'999);
    EXPECT_EQ(fixture.states[0]->terminate_calls, 0);
    fixture.advance(1);
    EXPECT_EQ(fixture.states[0]->terminate_calls, 1);
    fixture.advance(3'000);
    EXPECT_EQ(fixture.states[0]->kill_calls, 1);
    fixture.states[0]->callbacks.on_exit({0, 0});
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Stopped);
    fixture.supervisor->shutdown_all("application shutdown");
    fixture.supervisor->start("metrics");
    fixture.advance(30'000);
    EXPECT_EQ(fixture.spawn_calls, 1);
}

TEST(WorkerSupervisor, ViewTeardownCancelsRestartAndStopsWorkerActivity) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.states[0]->callbacks.on_exit({7, 0});
    ASSERT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Backoff);
    ASSERT_EQ(fixture.spawn_calls, 1);

    fixture.app.views().terminate("metrics", "View removed");
    fixture.app.views().end_frame();
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Stopped);
    EXPECT_EQ(fixture.app.scheduler().pending_count(), 0u);

    fixture.advance(30'000);
    EXPECT_EQ(fixture.spawn_calls, 1);
}

TEST(WorkerSupervisor, ReapingTimersSurvivePresentationScopeTeardown) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.hello();
    fixture.supervisor->stop("metrics", "View removed");

    fixture.app.root_scope().cancel();
    fixture.app.views().terminate("metrics", "View removed");
    fixture.app.views().end_frame();
    ASSERT_FALSE(fixture.app.views().contains("metrics"));
    EXPECT_EQ(fixture.app.scheduler().pending_count(), 1u);

    fixture.advance(2'999);
    EXPECT_EQ(fixture.states[0]->terminate_calls, 0);
    fixture.advance(1);
    EXPECT_EQ(fixture.states[0]->terminate_calls, 1);
    fixture.advance(3'000);
    EXPECT_EQ(fixture.states[0]->kill_calls, 1);
    fixture.states[0]->callbacks.on_exit({0, 0});
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Stopped);
}

TEST(WorkerSupervisor, BadHandshakeAndFatalFramingFailClosed) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.hello(0, {2, 0});
    EXPECT_EQ(fixture.states[0]->kill_calls, 1);
    fixture.states[0]->callbacks.on_exit({1, 0});
    fixture.advance(100);
    ASSERT_EQ(fixture.states.size(), 2u);
    fixture.hello(1);
    fixture.states[1]->callbacks.on_decode_error(
        {avui::IpcErrorCode::OversizeFrame, true});
    EXPECT_EQ(fixture.states[1]->kill_calls, 1);
}

TEST(WorkerSupervisor, TransportWriteFailureFailsClosedWithoutEscaping) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.states[0]->fail_sends = true;
    EXPECT_NO_THROW(fixture.hello());
    EXPECT_EQ(fixture.states[0]->kill_calls, 1);
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::AwaitingExit);
    EXPECT_EQ(fixture.app.views().state("metrics"), avui::ViewState::WIP);
}

TEST(WorkerSupervisor, LateTransportCallbacksAreInertAfterDestruction) {
    ReadyFixture fixture;
    fixture.add_and_start();
    ASSERT_EQ(fixture.states.size(), 1u);
    const auto state = fixture.states[0];
    fixture.supervisor.reset();

    EXPECT_NO_THROW(state->callbacks.on_frame(
        {0, avui::IpcMessageType::Ping,
         avui::encode_ipc_json({{"$schema", "avui.ipc.ping/v1"},
                                {"nonce", 1},
                                {"ts_ms", 0}})}));
    EXPECT_NO_THROW(state->callbacks.on_decode_error(
        {avui::IpcErrorCode::InvalidPayload, false}));
    EXPECT_NO_THROW(state->callbacks.on_exit({0, 0}));
    EXPECT_EQ(fixture.app.views().state("metrics"), avui::ViewState::WIP);
}

TEST(WorkerSupervisor, ViewModelFullDeltaDesyncAndRecoveryAreRevisioned) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.hello();
    std::vector<avui::IpcFrame> observed;
    fixture.supervisor->add_frame_observer(
        [&observed](std::string_view, const avui::IpcFrame& frame) {
            observed.push_back(frame);
        });

    const avui::IpcVmFull full = avui::make_ipc_vm_full(
        "metrics", "table", 7,
        nlohmann::json{{"rows", {{{"id", "a"}}}}});
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::VmFull,
         avui::encode_ipc_json(avui::ipc_vm_full_to_json(full))});
    ASSERT_TRUE(
        fixture.supervisor->view_model_revision("metrics", "table")
            .has_value());
    EXPECT_EQ(*fixture.supervisor->view_model_revision("metrics", "table"),
              7u);
    ASSERT_FALSE(observed.empty());
    EXPECT_EQ(observed.back().type, avui::IpcMessageType::VmFull);

    const avui::IpcVmDelta delta{
        "metrics", "table", 7,
        nlohmann::json::array({{{"op", "append"}, {"rows", {}}}})};
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::VmDelta,
         avui::encode_ipc_json(avui::ipc_vm_delta_to_json(delta))});
    EXPECT_EQ(*fixture.supervisor->view_model_revision("metrics", "table"),
              8u);
    EXPECT_EQ(observed.back().type, avui::IpcMessageType::VmDelta);

    const std::size_t observed_count = observed.size();
    const avui::IpcVmDelta stale{
        "metrics", "table", 4,
        nlohmann::json::array({{{"op", "meta"}}})};
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::VmDelta,
         avui::encode_ipc_json(avui::ipc_vm_delta_to_json(stale))});
    EXPECT_EQ(observed.size(), observed_count);
    EXPECT_EQ(*fixture.supervisor->view_model_revision("metrics", "table"),
              8u);
    ASSERT_EQ(fixture.states[0]->sent.back().type,
              avui::IpcMessageType::VmRequest);
    const avui::IpcVmRequest request = avui::ipc_vm_request_from_json(
        avui::decode_ipc_json(fixture.states[0]->sent.back().payload));
    EXPECT_EQ(request.reason, avui::IpcVmRequestReason::Desync);
    EXPECT_EQ(request.component, "table");

    const avui::IpcVmFull recovered =
        avui::make_ipc_vm_full("metrics", "table", 2,
                               nlohmann::json{{"rows", {}}});
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::VmFull,
         avui::encode_ipc_json(avui::ipc_vm_full_to_json(recovered))});
    EXPECT_EQ(*fixture.supervisor->view_model_revision("metrics", "table"),
              2u);
    const auto inspected = fixture.supervisor->inspect()["workers"][0];
    EXPECT_EQ(inspected["view_model_desyncs"], 1);
    EXPECT_EQ(inspected["view_models"],
              nlohmann::json::array({{{"component", "table"},
                                      {"revision", 2},
                                      {"synchronized", true}}}));
}

TEST(WorkerSupervisor, InvalidViewModelIsRecoverableAndRestartRequestsRevive) {
    ReadyFixture fixture;
    fixture.add_and_start();
    fixture.hello();
    const avui::IpcVmFull full = avui::make_ipc_vm_full(
        "metrics", "table", 5, nlohmann::json{{"rows", {}}});
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::VmFull,
         avui::encode_ipc_json(avui::ipc_vm_full_to_json(full))});
    nlohmann::json corrupted = avui::ipc_vm_full_to_json(full);
    corrupted["crc32"] = full.crc32 + 1;
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::VmFull,
         avui::encode_ipc_json(corrupted)});
    EXPECT_EQ(fixture.supervisor->status("metrics"),
              avui::ViewWorkerStatus::Running);
    EXPECT_EQ(fixture.states[0]->sent.back().type,
              avui::IpcMessageType::Error);
    EXPECT_EQ(fixture.supervisor->inspect()["workers"][0]
                                           ["invalid_view_model_payloads"],
              1);
    const avui::IpcVmDelta valid_after_error{
        "metrics", "table", 5,
        nlohmann::json::array({{{"op", "meta"}}})};
    fixture.states[0]->callbacks.on_frame(
        {0, avui::IpcMessageType::VmDelta,
         avui::encode_ipc_json(
             avui::ipc_vm_delta_to_json(valid_after_error))});
    EXPECT_EQ(*fixture.supervisor->view_model_revision("metrics", "table"),
              6u);

    fixture.states[0]->callbacks.on_exit({7, 0});
    fixture.advance(100);
    fixture.hello(1);
    ASSERT_EQ(fixture.states[1]->sent.back().type,
              avui::IpcMessageType::VmRequest);
    const avui::IpcVmRequest revive = avui::ipc_vm_request_from_json(
        avui::decode_ipc_json(fixture.states[1]->sent.back().payload));
    EXPECT_EQ(revive.reason, avui::IpcVmRequestReason::Revive);
    EXPECT_EQ(revive.component, "table");
    EXPECT_TRUE(fixture.supervisor->request_view_model(
        "metrics", "table", avui::IpcVmRequestReason::Resize));
    const avui::IpcVmRequest resize = avui::ipc_vm_request_from_json(
        avui::decode_ipc_json(fixture.states[1]->sent.back().payload));
    EXPECT_EQ(resize.reason, avui::IpcVmRequestReason::Resize);
}

} // namespace

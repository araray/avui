// Process-level avui-host tests: real spawned children, crash/kill,
// heartbeat loss, protocol violation, handle-inheritance audit, and
// zombie/reaping checks — AVUI-ABI-015/016, AVUI-RUN-024.
#ifndef _WIN32

#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <string>
#include <sys/types.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <utility>
#include <vector>

#include <avui/host/client.hpp>
#include <avui/host/process.hpp>

#ifndef AVUI_HOST_CHILD_PATH
#define AVUI_HOST_CHILD_PATH "./avui-test-host-child"
#endif

namespace {

namespace host = avui::host;
namespace control = avui::control;

control::ControlEnvelope make_envelope(std::string id) {
  return control::ControlEnvelope::from_json(
      {{"envelope", "avui.control/v1"},
       {"id", id},
       {"method", "inspect"},
       {"target", "avui://app/demo"},
       {"arguments", nlohmann::json::object()},
       {"traceId", "trace-" + id}});
}

struct ProcessFixture {
  avui::Queue queue;
  avui::SystemClock clock;
  avui::Scheduler scheduler{clock, queue};
  std::unique_ptr<host::HostClient> client;
  std::vector<host::HostOperationResult> outcomes;
  std::vector<nlohmann::json> events;
  std::vector<host::HostClientState> states;

  host::HostClientConfig config() const {
    host::HostClientConfig result;
    result.client_id = "process-test";
    result.capabilities = host::host_all_grant_capabilities();
    result.heartbeat_period_ms = 50;
    result.missed_heartbeat_limit = 2;
    result.handshake_timeout_ms = 10'000;
    result.shutdown_grace_ms = 500;
    return result;
  }

  void
  spawn(const std::string &mode,
        host::HostChannelMode channel = host::HostChannelMode::SocketpairFd) {
    host::HostProcessConfig process;
    process.argv = {AVUI_HOST_CHILD_PATH, mode};
    process.channel = channel;
    client = std::make_unique<host::HostClient>(
        queue, scheduler, clock, config(),
        host::make_posix_host_spawner(queue, std::move(process)));
    client->set_state_callback(
        [this](host::HostClientState state, const std::string &) {
          states.push_back(state);
        });
    client->set_event_callback([this](nlohmann::json payload) {
      events.push_back(std::move(payload));
    });
    client->start();
  }

  // Pump the queue/scheduler until the predicate holds or the deadline
  // (milliseconds) passes; returns the predicate outcome.
  template <typename Pred> bool pump_until(Pred pred, int timeout_ms = 5000) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::milliseconds(timeout_ms);
    while (std::chrono::steady_clock::now() < deadline) {
      scheduler.run_due();
      queue.drain(4096);
      if (pred()) {
        return true;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return pred();
  }

  bool submit(std::string id) {
    return client->submit(make_envelope(std::move(id)),
                          [this](host::HostOperationResult outcome) {
                            outcomes.push_back(std::move(outcome));
                          });
  }

  void expect_reaped(std::int64_t pid) {
    // The transport's waiter thread reaps: an external waitpid must
    // find no collectible zombie (ECHILD), proving ownership.
    ASSERT_GT(pid, 0);
    // Let the waiter thread reap, then verify externally.
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    int status = 0;
    const pid_t waited = ::waitpid(static_cast<pid_t>(pid), &status, WNOHANG);
    EXPECT_EQ(waited, -1);
    EXPECT_EQ(errno, ECHILD);
  }
};

TEST(HostProcessTest, RoundTripAndOrderlyCloseOverRealProcess) {
  ProcessFixture fixture;
  fixture.spawn("serve");
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Ready; }));
  ASSERT_TRUE(fixture.submit("op-1"));
  ASSERT_TRUE(fixture.pump_until([&] { return !fixture.outcomes.empty(); }));
  ASSERT_TRUE(fixture.outcomes[0].ok());
  EXPECT_EQ(fixture.outcomes[0].result->at("class"), "app");

  const std::int64_t pid = fixture.client->transport_pid();
  fixture.client->close("test done");
  ASSERT_TRUE(fixture.pump_until([&] {
    return fixture.client->state() == host::HostClientState::Closed;
  }));
  fixture.expect_reaped(pid);
}

TEST(HostProcessTest, RoundTripOverStdioChannel) {
  ProcessFixture fixture;
  fixture.spawn("serve", host::HostChannelMode::StdioPipes);
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Ready; }));
  ASSERT_TRUE(fixture.submit("op-stdio"));
  ASSERT_TRUE(fixture.pump_until([&] { return !fixture.outcomes.empty(); }));
  EXPECT_TRUE(fixture.outcomes[0].ok());
}

TEST(HostProcessTest, CrashBeforeHandshakeLosesTheSession) {
  ProcessFixture fixture;
  fixture.spawn("crash-now");
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Lost; }));
  ASSERT_TRUE(fixture.submit("after"));
  ASSERT_TRUE(fixture.pump_until([&] { return !fixture.outcomes.empty(); }));
  ASSERT_TRUE(fixture.outcomes[0].error.has_value());
  EXPECT_EQ(fixture.outcomes[0].error->code, "host.lost");
  EXPECT_EQ(fixture.outcomes[0].error->category, "io");
  fixture.expect_reaped(fixture.client->transport_pid());
}

TEST(HostProcessTest, CrashWithOutstandingOperationFansOutHostLost) {
  ProcessFixture fixture;
  fixture.spawn("crash-on-op");
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Ready; }));
  ASSERT_TRUE(fixture.submit("doomed"));
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Lost; }));
  ASSERT_EQ(fixture.outcomes.size(), 1u);
  ASSERT_TRUE(fixture.outcomes[0].error.has_value());
  EXPECT_EQ(fixture.outcomes[0].error->code, "host.lost");
  EXPECT_EQ(fixture.outcomes[0].error->category, "io");
  fixture.expect_reaped(fixture.client->transport_pid());
}

TEST(HostProcessTest, SigkilledChildIsDetectedAndReaped) {
  ProcessFixture fixture;
  fixture.spawn("serve");
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Ready; }));
  ASSERT_TRUE(fixture.submit("pending"));
  const std::int64_t pid = fixture.client->transport_pid();
  ASSERT_EQ(::kill(static_cast<pid_t>(pid), SIGKILL), 0);
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Lost; }));
  ASSERT_EQ(fixture.outcomes.size(), 1u);
  EXPECT_EQ(fixture.outcomes[0].error->code, "host.lost");
  fixture.expect_reaped(pid);
}

TEST(HostProcessTest, HungChildFailsHeartbeatAndIsKilled) {
  ProcessFixture fixture;
  fixture.spawn("hang");
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Ready; }));
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Lost; },
      5000));
  fixture.expect_reaped(fixture.client->transport_pid());
}

TEST(HostProcessTest, ProtocolViolatingChildIsLost) {
  ProcessFixture fixture;
  fixture.spawn("violate");
  ASSERT_TRUE(fixture.pump_until(
      [&] { return fixture.client->state() == host::HostClientState::Lost; }));
  // The handshake completed before the violation: Ready was reached.
  EXPECT_NE(std::find(fixture.states.begin(), fixture.states.end(),
                      host::HostClientState::Ready),
            fixture.states.end());
  EXPECT_GT(fixture.client->counters().malformed_frames, 0u);
  fixture.expect_reaped(fixture.client->transport_pid());
}

TEST(HostProcessTest, SpawnFailureIsAStructuredError) {
  ProcessFixture fixture;
  host::HostProcessConfig process;
  process.argv = {"/nonexistent/avui-host-binary"};
  host::HostClient client(
      fixture.queue, fixture.scheduler, fixture.clock, fixture.config(),
      host::make_posix_host_spawner(fixture.queue, std::move(process)));
  EXPECT_THROW(client.start(), host::HostClientError);
}

TEST(HostProcessTest, ChildInheritsOnlyStdioAndTheChannel) {
  ProcessFixture fixture;
  fixture.spawn("serve-audit");
  ASSERT_TRUE(fixture.pump_until([&] { return !fixture.events.empty(); }));
  const nlohmann::json &record = fixture.events[0].at("record");
  EXPECT_EQ(record.at("channel_is_tty"), false);
  std::vector<int> fds;
  for (const nlohmann::json &fd : record.at("fds")) {
    fds.push_back(fd.get<int>());
  }
  // Exactly stdin/stdout/stderr plus the fd-3 channel: no other handle
  // (in particular no extra terminal descriptor) crosses the exec.
  EXPECT_EQ(fds, (std::vector<int>{0, 1, 2, 3}));
}

} // namespace

#endif

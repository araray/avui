// Provider lifecycle FSM tests — Tables 7.2/7.3 (AVUI-DAT-006/007/008):
// the legal-transition matrix, illegal-transition diagnostics, event
// emission in the Application sequence domain, stale_after evaluation, and
// retry/backoff/self-healing probe timing — all under VirtualClock.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/runtime/application.hpp>

#include "../test_async.hpp"

namespace avui::data::test {
namespace {

// Scripted pull provider for FSM driving.
class ScriptedPoll final : public Provider {
  public:
    explicit ScriptedPoll(ProviderConfig config) : Provider(std::move(config)) {}
    std::vector<PollResult> script;
    std::size_t next = 0;

    PollResult poll() override {
        if (next < script.size()) {
            return script[next++];
        }
        return PollResult::good("steady");
    }
};

// Scripted push provider (manual delivery).
class ManualPush final : public Provider {
  public:
    explicit ManualPush(ProviderConfig config) : Provider(std::move(config)) {
        mutable_config().mode = ProviderMode::Push;
    }
    void emit(PollResult result) { deliver(std::move(result)); }
};

struct FsmFixture : ::testing::Test {
    VirtualClock clock;
    Application app{"fsm", clock};
    // Must outlive the manager: shutdown emits final stop transitions.
    std::vector<Event> events; // synchronous diagnostics tap
    ProviderManager manager{app};

    FsmFixture() {
        manager.set_state_observer(
            [this](const Event& e) { events.push_back(e); });
    }

    void pump() { app.drain(4096); }

    // Drive the clock to an absolute time and fully settle the runtime.
    void advance_to(std::int64_t now_ms) {
        clock.set_ms(now_ms);
        pump();
    }

    std::vector<std::string> transitions() const {
        std::vector<std::string> out;
        for (const Event& e : events) {
            out.push_back(e.payload.at("from").get<std::string>() + "->" +
                          e.payload.at("to").get<std::string>() + ":" +
                          e.payload.at("reason").get<std::string>());
        }
        return out;
    }
};

ProviderConfig push_config(std::string id) {
    ProviderConfig config;
    config.id = std::move(id);
    config.mode = ProviderMode::Push;
    return config;
}

TEST(ProviderFsm, LegalTransitionMatrixIsExactlyTable73) {
    // AVUI-DAT-006: exactly the Table 7.3 edges, nothing more.
    const ProviderState all[] = {
        ProviderState::CREATED,  ProviderState::STARTING, ProviderState::READY,
        ProviderState::STALE,    ProviderState::DEGRADED, ProviderState::FAILED,
        ProviderState::STOPPING, ProviderState::STOPPED,
    };
    const std::pair<ProviderState, ProviderState> legal[] = {
        {ProviderState::CREATED, ProviderState::STARTING},
        {ProviderState::STARTING, ProviderState::READY},
        {ProviderState::STARTING, ProviderState::FAILED},
        {ProviderState::READY, ProviderState::STALE},
        {ProviderState::READY, ProviderState::DEGRADED},
        {ProviderState::STALE, ProviderState::READY},
        {ProviderState::STALE, ProviderState::DEGRADED},
        {ProviderState::DEGRADED, ProviderState::READY},
        {ProviderState::DEGRADED, ProviderState::FAILED},
        {ProviderState::FAILED, ProviderState::DEGRADED},
        {ProviderState::FAILED, ProviderState::READY},
        {ProviderState::STOPPING, ProviderState::STOPPED},
        {ProviderState::STOPPED, ProviderState::STARTING},
        // any non-terminal → STOPPING:
        {ProviderState::CREATED, ProviderState::STOPPING},
        {ProviderState::STARTING, ProviderState::STOPPING},
        {ProviderState::READY, ProviderState::STOPPING},
        {ProviderState::STALE, ProviderState::STOPPING},
        {ProviderState::DEGRADED, ProviderState::STOPPING},
        {ProviderState::FAILED, ProviderState::STOPPING},
    };
    for (const ProviderState from : all) {
        for (const ProviderState to : all) {
            bool expected = false;
            for (const auto& [f, t] : legal) {
                if (f == from && t == to) {
                    expected = true;
                    break;
                }
            }
            EXPECT_EQ(legal_provider_transition(from, to), expected)
                << to_string(from) << " -> " << to_string(to);
        }
    }
}

TEST_F(FsmFixture, IllegalTransitionsThrowWithDiagnostics) {
    // AVUI-DAT-006: rejected with the current state and attempted operation.
    auto p = std::make_unique<ManualPush>(push_config("p"));
    auto* raw = p.get();
    manager.add(std::move(p));

    try {
        raw->mark_ready(); // CREATED → READY is not an edge
        FAIL() << "expected ProviderError";
    } catch (const ProviderError& e) {
        EXPECT_EQ(e.current_state(), "CREATED");
        EXPECT_EQ(e.provider_id(), "p");
        EXPECT_NE(std::string(e.what()).find("READY"), std::string::npos);
    }

    manager.start("p");
    pump();
    ASSERT_EQ(raw->state(), ProviderState::READY);
    EXPECT_THROW(raw->mark_ready(), ProviderError); // READY → READY
    EXPECT_NO_THROW(raw->stop());
    EXPECT_THROW(raw->mark_ready(), ProviderError); // STOPPED → READY
}

TEST_F(FsmFixture, EveryTransitionPublishesSequenceNumberedEvent) {
    // AVUI-DAT-007: provider.state.changed carries the provider address,
    // previous/current state, reason, error digest; bindable + seq-stamped.
    ProviderConfig config;
    config.id = "s";
    manager.add(std::make_unique<StaticProvider>(std::move(config), 7));
    manager.start("s");

    ASSERT_EQ(events.size(), 2u);
    for (const Event& e : events) {
        EXPECT_EQ(e.type, "provider.state.changed");
        ASSERT_TRUE(e.target.has_value());
        EXPECT_EQ(*e.target, "avui://app/fsm/provider/s");
        EXPECT_EQ(e.payload.at("provider"), "avui://app/fsm/provider/s");
        EXPECT_EQ(e.payload.at("provider_id"), "s");
        EXPECT_TRUE(e.payload.at("error").is_null());
    }
    EXPECT_EQ(events[0].payload.at("from"), "created");
    EXPECT_EQ(events[0].payload.at("to"), "starting");
    EXPECT_EQ(events[0].payload.at("reason"), "start");
    EXPECT_EQ(events[1].payload.at("to"), "ready");
    // Application sequence domain: strictly increasing, ts from the clock.
    EXPECT_LT(events[0].seq, events[1].seq);
    EXPECT_EQ(events[0].ts_ms, 0);

    clock.advance_ms(1234);
    manager.stop("s");
    ASSERT_EQ(events.size(), 4u);
    EXPECT_EQ(events[2].payload.at("reason"), "stop-request");
    EXPECT_EQ(events[3].payload.at("reason"), "teardown-complete");
    EXPECT_EQ(events[3].payload.at("to"), "stopped");
    EXPECT_EQ(events[2].ts_ms, 1234);
    EXPECT_LT(events[1].seq, events[2].seq);
    EXPECT_LT(events[2].seq, events[3].seq);
}

TEST(ProviderFsm, StateObserverMayRemoveItselfDuringDelivery) {
    VirtualClock clock;
    Application app{"observer", clock};
    ProviderManager manager{app};
    ProviderConfig config;
    config.id = "fixed";
    manager.add(std::make_unique<StaticProvider>(std::move(config), 7));

    std::size_t calls = 0;
    auto lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_lifetime = lifetime;
    manager.set_state_observer(
        [&manager, &calls, held = lifetime,
         weak_lifetime](const Event&) {
            ++calls;
            manager.set_state_observer({});
            EXPECT_FALSE(weak_lifetime.expired());
            EXPECT_EQ(*held, 1);
        });
    lifetime.reset();

    manager.start("fixed");
    EXPECT_EQ(calls, 1u);
    EXPECT_TRUE(weak_lifetime.expired());
}

TEST_F(FsmFixture, StaleAfterCrossingAndRecovery) {
    // Table 7.3 READY → STALE (guard: last-good exists) and STALE → READY
    // on a new good sample; monotonic evaluation only (AVUI-DAT-039).
    ProviderConfig config;
    config.id = "met";
    config.interval_ms = 10000;
    config.jitter = 0.0;
    config.stale_after_ms = 5000;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config), [] { return PollResult::good(1); }));
    manager.start("met");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] { return manager.lookup("met")->has_good_sample(); }));
    ASSERT_EQ(manager.lookup("met")->state(), ProviderState::READY);

    advance_to(4999);
    EXPECT_EQ(manager.lookup("met")->state(), ProviderState::READY);
    advance_to(5000); // equality is still within the freshness window
    EXPECT_EQ(manager.lookup("met")->state(), ProviderState::READY);
    advance_to(5001); // last-good(0) + stale_after(5000) exceeded
    EXPECT_EQ(manager.lookup("met")->state(), ProviderState::STALE);

    // Next scheduled poll at 10000 (from completion) delivers a good sample.
    advance_to(10001);
    ASSERT_TRUE(test_support::wait_until(
        app, [&] {
            return manager.lookup("met")->state() == ProviderState::READY;
        }));
    EXPECT_EQ(manager.lookup("met")->state(), ProviderState::READY);

    const auto t = transitions();
    ASSERT_EQ(t.size(), 4u);
    EXPECT_EQ(t[2], "ready->stale:stale-after");
    EXPECT_EQ(t[3], "stale->ready:good-sample");
}

TEST_F(FsmFixture, ManualRefreshStartsRestartsAndReportsPullOutcome) {
    ProviderConfig config;
    config.id = "manual";
    config.run_on_start = false;
    config.initial_delay_ms = 60000;
    config.jitter = 0.0;
    int polls = 0;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config), [&polls] {
            ++polls;
            return polls == 2 ? PollResult::failure("manual failure")
                              : PollResult::good(polls);
        }));

    ProviderRefreshResult first = manager.request_refresh("manual");
    EXPECT_EQ(first.status, ProviderRefreshStatus::Accepted);
    ASSERT_TRUE(test_support::wait_until(
        app, [&] { return manager.lookup("manual")->has_good_sample(); }));
    EXPECT_EQ(polls, 1);
    EXPECT_EQ(manager.lookup("manual")->state(), ProviderState::READY);

    manager.stop("manual");
    ProviderRefreshResult second = manager.request_refresh("manual");
    EXPECT_EQ(second.status, ProviderRefreshStatus::Accepted);
    EXPECT_EQ(second.message, "provider 'manual' refresh accepted");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] {
            return manager.lookup("manual")->state() ==
                   ProviderState::DEGRADED;
        }));
    EXPECT_EQ(polls, 2);
    EXPECT_EQ(manager.lookup("manual")->state(), ProviderState::DEGRADED);
    EXPECT_EQ(manager.lookup("manual")->counters().restarts, 1u);

    ProviderConfig push = push_config("push");
    manager.add(std::make_unique<ManualPush>(std::move(push)));
    ProviderRefreshResult unsupported = manager.request_refresh("push");
    EXPECT_EQ(unsupported.status, ProviderRefreshStatus::Failed);
    EXPECT_EQ(manager.lookup("push")->state(), ProviderState::CREATED);
}

TEST_F(FsmFixture, RetryBackoffFailureAndSelfHealingProbe) {
    // Table 7.9 + AVUI-DAT-008: exponential backoff, FAILED at retry.max,
    // then the slow probe at retry.cap until recovery.
    ProviderConfig config;
    config.id = "flaky";
    config.jitter = 0.0;
    config.retry.max = 3;
    config.retry.base_ms = 1000;
    config.retry.cap_ms = 30000;
    auto p = std::make_unique<ScriptedPoll>(std::move(config));
    p->script = {PollResult::failure("boom-1"), PollResult::failure("boom-2"),
                 PollResult::failure("boom-3"), PollResult::good("recovered")};
    auto* raw = p.get();
    manager.add(std::move(p));
    manager.start("flaky");

    pump(); // t=0: run-on-start poll fails once
    EXPECT_EQ(raw->state(), ProviderState::DEGRADED);
    EXPECT_EQ(raw->counters().consecutive_failures, 1u);

    advance_to(1000); // retry at base × 2⁰
    EXPECT_EQ(raw->state(), ProviderState::DEGRADED);
    advance_to(3000); // retry at base × 2¹
    EXPECT_EQ(raw->state(), ProviderState::FAILED);
    EXPECT_EQ(raw->counters().failures, 3u);

    // Slow probe at retry.cap (t=33000): attempt enters DEGRADED, the good
    // poll recovers to READY and resets failure state (Table 7.3).
    advance_to(32999);
    EXPECT_EQ(raw->state(), ProviderState::FAILED);
    advance_to(33000);
    EXPECT_EQ(raw->state(), ProviderState::READY);
    EXPECT_EQ(raw->counters().probes, 1u);
    EXPECT_EQ(raw->counters().consecutive_failures, 0u);

    const auto t = transitions();
    ASSERT_EQ(t.size(), 6u);
    EXPECT_EQ(t[2], "ready->degraded:recoverable-failure");
    EXPECT_EQ(t[3], "degraded->failed:max-failures");
    EXPECT_EQ(t[4], "failed->degraded:probe");
    EXPECT_EQ(t[5], "degraded->ready:recovery");
    // Event timestamps pin the schedule under virtual time (AVUI-DAT-017).
    EXPECT_EQ(events[3].ts_ms, 3000);
    EXPECT_EQ(events[4].ts_ms, 33000);
    // Error digests ride the failure events (Table 7.3).
    EXPECT_EQ(events[2].payload.at("error"), "boom-1");
    EXPECT_EQ(events[3].payload.at("error"), "boom-3");
}

TEST_F(FsmFixture, FailedKeepsProbingAtCapUntilSuccess) {
    // AVUI-DAT-008: FAILED is not absorbing and never gives up on its own.
    ProviderConfig config;
    config.id = "down";
    config.jitter = 0.0;
    config.retry.max = 1; // first failure exhausts the budget
    config.retry.base_ms = 100;
    config.retry.cap_ms = 5000;
    auto p = std::make_unique<ScriptedPoll>(std::move(config));
    p->script = {PollResult::failure("x"), PollResult::failure("x"),
                 PollResult::failure("x"), PollResult::good("back")};
    auto* raw = p.get();
    manager.add(std::move(p));
    manager.start("down");
    pump(); // t=0 failure → DEGRADED → FAILED (max=1)
    ASSERT_EQ(raw->state(), ProviderState::FAILED);

    advance_to(5000); // probe 1 fails → back to FAILED
    EXPECT_EQ(raw->state(), ProviderState::FAILED);
    advance_to(10000); // probe 2 fails
    EXPECT_EQ(raw->state(), ProviderState::FAILED);
    EXPECT_EQ(raw->counters().probes, 2u);
    advance_to(15000); // probe 3 succeeds
    EXPECT_EQ(raw->state(), ProviderState::READY);
    // FAILED never discarded last-good-free state on its own; it never
    // transitioned without events either.
    EXPECT_EQ(events.back().payload.at("reason"), "recovery");
}

TEST_F(FsmFixture, StopRejectsFurtherPostsAndCountsDrops) {
    // Table 7.3 STOPPING cleanup: queue posts from the provider's context
    // are rejected after stop (counted, never delivered).
    auto p = std::make_unique<ManualPush>(push_config("m"));
    auto* raw = p.get();
    manager.add(std::move(p));
    std::vector<nlohmann::json> received;
    manager.subscribe("m", [&received](const Sample& s) {
        received.push_back(s.value);
    });
    manager.start("m");
    raw->emit(PollResult::good("first"));
    pump();
    ASSERT_EQ(received.size(), 1u);

    manager.stop("m");
    ASSERT_EQ(raw->state(), ProviderState::STOPPED);
    raw->emit(PollResult::good("late"));
    pump();
    EXPECT_EQ(received.size(), 1u); // dropped, not delivered
    EXPECT_EQ(raw->counters().dropped, 1u);
}

TEST_F(FsmFixture, RestartFromStoppedIsAFreshAcquisitionCycle) {
    // Table 7.3 STOPPED → STARTING: explicit re-start, restart counter
    // incremented, provider still registered.
    ProviderConfig config;
    config.id = "s";
    manager.add(std::make_unique<StaticProvider>(std::move(config), 1));
    std::vector<Sample> samples;
    manager.subscribe("s", [&samples](const Sample& s) {
        samples.push_back(s);
    });
    manager.start("s");
    pump();
    manager.stop("s");
    ASSERT_EQ(manager.lookup("s")->state(), ProviderState::STOPPED);
    ASSERT_EQ(samples.size(), 1u);

    manager.start("s");
    pump();
    const Provider* p = manager.lookup("s");
    EXPECT_EQ(p->state(), ProviderState::READY);
    EXPECT_EQ(p->counters().restarts, 1u);
    ASSERT_EQ(samples.size(), 2u);
    // The envelope sequence domain is per provider instance and strictly
    // monotonic across restarts (Table 7.5).
    EXPECT_LT(samples[0].sequence, samples[1].sequence);
    const auto t = transitions();
    EXPECT_EQ(t[4], "stopped->starting:restart");
}

TEST_F(FsmFixture, ScopeCancellationStopsProvidersDistinctlyFromFailure) {
    // AVUI-DAT-003: provider-scope teardown stops the provider;
    // cancellation is reported distinctly from failure (reason, no error).
    ProviderConfig config;
    config.id = "scoped";
    manager.add(std::make_unique<StaticProvider>(std::move(config), 1));
    manager.start("scoped");
    pump();

    app.root_scope().teardown(); // application shutdown tears down the tree
    EXPECT_EQ(manager.lookup("scoped")->state(), ProviderState::STOPPED);
    const auto t = transitions();
    ASSERT_GE(t.size(), 4u);
    EXPECT_EQ(t[2], "ready->stopping:scope-cancelled");
    EXPECT_EQ(t[3], "stopping->stopped:teardown-complete");
    EXPECT_TRUE(events[2].payload.at("error").is_null());
}

} // namespace
} // namespace avui::data::test

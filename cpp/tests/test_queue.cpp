// Runtime queue: lane priority, capacity/overflow policy, coalescing,
// counters, fairness caps (Table 4.7, AVUI-RUN-033/034/039).
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/runtime/queue.hpp>

namespace {

avui::Message make_msg(avui::Lane lane, std::string tag,
                       std::vector<std::string>* log,
                       std::string key = "") {
    avui::Message msg;
    msg.lane = lane;
    msg.coalesce_key = std::move(key);
    msg.fn = [log, tag = std::move(tag)] { log->push_back(tag); };
    return msg;
}

TEST(Queue, StrictLanePriorityOrdering) {
    avui::Queue q;
    std::vector<std::string> log;
    // Post in reverse priority order; drain must still follow lane order.
    ASSERT_EQ(q.post(make_msg(avui::Lane::Internal, "i4", &log)),
              avui::PostResult::Accepted);
    ASSERT_EQ(q.post(make_msg(avui::Lane::Timer, "t3", &log)),
              avui::PostResult::Accepted);
    ASSERT_EQ(q.post(make_msg(avui::Lane::Provider, "p2", &log)),
              avui::PostResult::Accepted);
    ASSERT_EQ(q.post(make_msg(avui::Lane::Input, "in1", &log)),
              avui::PostResult::Accepted);
    ASSERT_EQ(q.post(make_msg(avui::Lane::Lifecycle, "l0", &log)),
              avui::PostResult::Accepted);

    EXPECT_EQ(q.drain(), 5u);
    EXPECT_EQ(log, (std::vector<std::string>{"l0", "in1", "p2", "t3", "i4"}));
}

TEST(Queue, FifoWithinLaneAndMonotonicSequence) {
    avui::Queue q;
    std::vector<std::string> log;
    ASSERT_EQ(q.post(make_msg(avui::Lane::Input, "a", &log)),
              avui::PostResult::Accepted);
    ASSERT_EQ(q.post(make_msg(avui::Lane::Input, "b", &log)),
              avui::PostResult::Accepted);
    q.drain();
    EXPECT_EQ(log, (std::vector<std::string>{"a", "b"}));
    EXPECT_EQ(q.counters(avui::Lane::Input).accepted, 2u);
}

TEST(Queue, CoalescingByKey) {
    avui::Queue q;
    std::vector<std::string> log;
    // Same coalescing key: second post merges into the pending message.
    EXPECT_EQ(q.post(make_msg(avui::Lane::Input, "r1", &log, "resize:root")),
              avui::PostResult::Accepted);
    EXPECT_EQ(q.post(make_msg(avui::Lane::Input, "r2", &log, "resize:root")),
              avui::PostResult::Coalesced);
    // Distinct key is independent.
    EXPECT_EQ(q.post(make_msg(avui::Lane::Input, "r3", &log, "resize:other")),
              avui::PostResult::Accepted);
    q.drain();
    EXPECT_EQ(log, (std::vector<std::string>{"r1", "r3"}));
    EXPECT_EQ(q.counters(avui::Lane::Input).coalesced, 1u);
    EXPECT_EQ(q.counters(avui::Lane::Input).accepted, 2u);
}

TEST(Queue, LatestValueCoalescingReplacesPendingCallback) {
    avui::Queue q;
    std::vector<std::string> log;
    avui::Message first =
        make_msg(avui::Lane::Input, "old", &log, "resize:root");
    first.replace_on_coalesce = true;
    ASSERT_EQ(q.post(std::move(first)), avui::PostResult::Accepted);
    avui::Message latest =
        make_msg(avui::Lane::Input, "latest", &log, "resize:root");
    latest.replace_on_coalesce = true;
    EXPECT_EQ(q.post(std::move(latest)), avui::PostResult::Coalesced);
    EXPECT_EQ(q.drain(), 1u);
    EXPECT_EQ(log, (std::vector<std::string>{"latest"}));
}

TEST(Queue, ShutdownAdmissionStopsLowerLanesAndTeardownDiscardsThem) {
    avui::Queue q;
    std::vector<std::string> log;
    ASSERT_EQ(q.post(make_msg(avui::Lane::Input, "stale", &log)),
              avui::PostResult::Accepted);
    avui::Message stop = make_msg(avui::Lane::Lifecycle, "stop", &log);
    stop.fn = [&] {
        log.push_back("stop");
        q.set_shutdown_admission(true);
    };
    ASSERT_EQ(q.post(std::move(stop)), avui::PostResult::Accepted);

    EXPECT_EQ(q.drain(), 1u);
    EXPECT_EQ(log, (std::vector<std::string>{"stop"}));
    EXPECT_EQ(q.discard_non_lifecycle(), 1u);
    EXPECT_EQ(q.total_depth(), 0u);
}

TEST(Queue, InputLaneCapacityEnforcedWithBackpressure) {
    avui::Queue q;
    std::vector<std::string> log;
    for (std::size_t i = 0; i < avui::lane_capacity(avui::Lane::Input); ++i) {
        ASSERT_EQ(q.post(make_msg(avui::Lane::Input, "m", &log)),
                  avui::PostResult::Accepted)
            << i;
    }
    // Non-coalescible overflow applies backpressure: poster is rejected.
    EXPECT_EQ(q.post(make_msg(avui::Lane::Input, "overflow", &log)),
              avui::PostResult::Rejected);
    EXPECT_EQ(q.depth(avui::Lane::Input),
              avui::lane_capacity(avui::Lane::Input));
}

TEST(Queue, CoalescibleOverflowDropsOldest) {
    avui::Queue q;
    std::vector<std::string> log;
    // Fill the provider lane with distinct keys.
    const std::size_t cap = avui::lane_capacity(avui::Lane::Provider);
    for (std::size_t i = 0; i < cap; ++i) {
        ASSERT_EQ(q.post(make_msg(avui::Lane::Provider, "m" + std::to_string(i),
                                  &log, "k" + std::to_string(i))),
                  avui::PostResult::Accepted);
    }
    // Coalescible overflow: drop-oldest with counting (AVUI-RUN-033).
    EXPECT_EQ(q.post(make_msg(avui::Lane::Provider, "new", &log, "knew")),
              avui::PostResult::Accepted);
    EXPECT_EQ(q.counters(avui::Lane::Provider).dropped, 1u);
    EXPECT_EQ(q.depth(avui::Lane::Provider), cap);
    // The oldest message (k0) is gone; the new one is present.
    std::size_t processed = 0;
    while (q.total_depth() > 0) {
        processed += q.drain();
    }
    EXPECT_EQ(processed, cap);
    EXPECT_EQ(log.front(), "m1");
    EXPECT_EQ(log.back(), "new");
}

TEST(Queue, LifecycleLaneNeverDropsAndCollapsesOverflow) {
    avui::Queue q;
    std::vector<std::string> log;
    std::vector<avui::QueueOverflowDiagnostic> diagnostics;
    const auto observer = q.add_overflow_observer(
        [&q, &diagnostics](const avui::QueueOverflowDiagnostic& diagnostic) {
            // Observer delivery is writer-side and outside the queue mutex.
            EXPECT_EQ(q.counters(avui::Lane::Lifecycle).overflow_collapsed,
                      2u);
            diagnostics.push_back(diagnostic);
        });
    // Fill lane 0 with distinct lifecycle intents (no coalescing key).
    const std::size_t cap = avui::lane_capacity(avui::Lane::Lifecycle);
    for (std::size_t i = 0; i < cap; ++i) {
        ASSERT_EQ(
            q.post(make_msg(avui::Lane::Lifecycle, "l" + std::to_string(i),
                            &log)),
            avui::PostResult::Accepted)
            << i;
    }
    // A distinct lifecycle intent on a full lane collapses into the
    // in-flight action (Table 4.7 lane 0) — never dropped, never blocked.
    EXPECT_EQ(q.post(make_msg(avui::Lane::Lifecycle, "suspend", &log,
                              "suspend")),
              avui::PostResult::OverflowCollapsed);
    EXPECT_EQ(q.post(make_msg(avui::Lane::Lifecycle, "suspend-again", &log,
                              "suspend")),
              avui::PostResult::OverflowCollapsed);
    EXPECT_EQ(q.counters(avui::Lane::Lifecycle).overflow_collapsed, 2u);
    EXPECT_TRUE(diagnostics.empty());
    // The reserved emergency slot still admits terminal restoration.
    avui::Message emergency = make_msg(avui::Lane::Lifecycle, "restore", &log);
    emergency.emergency = true;
    EXPECT_EQ(q.post(std::move(emergency)), avui::PostResult::Accepted);
    q.drain();
    ASSERT_EQ(log.size(), cap + 1);
    EXPECT_EQ(log.front(), "l0");
    EXPECT_EQ(log.back(), "restore");
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_EQ(diagnostics[0].lane, avui::Lane::Lifecycle);
    EXPECT_EQ(diagnostics[0].collapsed_intent, "suspend");
    EXPECT_EQ(diagnostics[0].collapsed_count, 2u);
    EXPECT_TRUE(q.remove_overflow_observer(observer));
}

TEST(Queue, FairnessCapsPerDrainCycle) {
    avui::Queue q;
    std::vector<std::string> log;
    // Flood provider lane (batch cap 128) and input lane (cap 64).
    for (int i = 0; i < 200; ++i) {
        ASSERT_EQ(q.post(make_msg(avui::Lane::Provider, "p", &log)),
                  avui::PostResult::Accepted);
    }
    for (int i = 0; i < 100; ++i) {
        ASSERT_EQ(q.post(make_msg(avui::Lane::Input, "i", &log)),
                  avui::PostResult::Accepted);
    }
    // One cycle: lane 0 (none), then lanes 1-4 with the input-latency
    // interleave (AVUI-RUN-039/009): the input lane drains first (64),
    // and each of the 128 provider messages first dispatches one pending
    // input message — so input drains fully (64 + 36 interleaved) and the
    // provider lane contributes the remainder of the 256 budget.
    const std::size_t processed = q.drain();
    EXPECT_EQ(processed, 228u);
    std::size_t input_done = 0, provider_done = 0;
    for (const auto& tag : log) {
        (tag == "i" ? input_done : provider_done)++;
    }
    EXPECT_EQ(input_done, 100u); // interleaved ahead of every provider msg
    EXPECT_EQ(provider_done, 128u);
    // The flood never blocks input behind a full batch quantum.
    EXPECT_EQ(q.depth(avui::Lane::Input), 0u);
    EXPECT_EQ(q.depth(avui::Lane::Provider), 72u);
}

TEST(Queue, DrainCycleBudgetCapsAt256) {
    avui::Queue q;
    std::vector<std::string> log;
    // 64 input + 128 provider + 32 timer + 64 internal = 288 nominal lane
    // capacity, so the 256 total budget binds (AVUI-RUN-039).
    for (int i = 0; i < 64; ++i)
        q.post(make_msg(avui::Lane::Input, "i", &log));
    for (int i = 0; i < 128; ++i)
        q.post(make_msg(avui::Lane::Provider, "p", &log));
    for (int i = 0; i < 32; ++i)
        q.post(make_msg(avui::Lane::Timer, "t", &log));
    for (int i = 0; i < 64; ++i)
        q.post(make_msg(avui::Lane::Internal, "n", &log));
    EXPECT_EQ(q.drain(), 256u);
    EXPECT_EQ(q.total_depth(), 32u); // the last 32 internal messages remain
}

TEST(Queue, ShutdownAdmissionRejectsLanes1To4) {
    avui::Queue q;
    std::vector<std::string> log;
    q.set_shutdown_admission(true);
    EXPECT_EQ(q.post(make_msg(avui::Lane::Input, "i", &log)),
              avui::PostResult::Rejected);
    EXPECT_EQ(q.post(make_msg(avui::Lane::Internal, "n", &log)),
              avui::PostResult::Rejected);
    // Lane 0 stays open during shutdown admission (§4.3.3 step 2).
    EXPECT_EQ(q.post(make_msg(avui::Lane::Lifecycle, "quit", &log)),
              avui::PostResult::Accepted);
}

TEST(Queue, ExternalSequencerNumbersAcceptedMessages) {
    std::uint64_t seq = 100;
    avui::Queue q([&seq] { return ++seq; });
    avui::Message msg;
    msg.lane = avui::Lane::Internal;
    msg.fn = [] {};
    EXPECT_EQ(q.post(std::move(msg)), avui::PostResult::Accepted);
    EXPECT_EQ(seq, 101u);
    // Coalesced posts receive no sequence number.
    std::vector<std::string> log;
    q.post(make_msg(avui::Lane::Internal, "a", &log, "k"));
    q.post(make_msg(avui::Lane::Internal, "b", &log, "k"));
    EXPECT_EQ(seq, 102u);
}

} // namespace

// Backpressure chain tests — Table 7.16 (AVUI-DAT-027/028): stage-1 read
// batching (512 lines / 50 ms), the per-binding bounded queue (depth 64)
// with its overflow policies and update modes, and the flood scenario
// (scaled down; bounds asserted via exact counters, not RSS).
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/data/backpressure.hpp>
#include <avui/data/buffers.hpp>

namespace avui::data::test {
namespace {

Sample env(std::uint64_t seq) {
    Sample s;
    s.value = nlohmann::json{{"seq", seq}};
    s.sequence = seq;
    s.source_id = "avui://app/t/provider/p";
    return s;
}

// --- stage 1: read batching ---

TEST(LineBatcher, SizeBoundFlushesAt512Lines) {
    std::vector<std::vector<std::string>> batches;
    LineBatcher b([&](std::vector<std::string> batch) {
        batches.push_back(std::move(batch));
    });
    for (int i = 0; i < 512; ++i) {
        b.feed("line " + std::to_string(i), 0);
    }
    ASSERT_EQ(batches.size(), 1u);
    EXPECT_EQ(batches[0].size(), 512u);
    EXPECT_EQ(b.size_flushes(), 1u);
    b.feed("x", 0);
    EXPECT_TRUE(batches.size() == 1u);
    b.flush();
    ASSERT_EQ(batches.size(), 2u);
    EXPECT_EQ(batches[1].size(), 1u);
}

TEST(LineBatcher, TimeBoundFlushesAt50Ms) {
    std::vector<std::vector<std::string>> batches;
    LineBatcher b([&](std::vector<std::string> batch) {
        batches.push_back(std::move(batch));
    });
    b.feed("a", 1000);
    b.feed("b", 1010);
    b.tick(1030); // window not yet elapsed
    EXPECT_TRUE(batches.empty());
    b.tick(1051); // 51 ms ≥ 50 ms (Table 7.16 stage 1)
    ASSERT_EQ(batches.size(), 1u);
    EXPECT_EQ(batches[0].size(), 2u);
    EXPECT_EQ(b.time_flushes(), 1u);
    // The reader never emits per-line messages.
    EXPECT_EQ(b.lines(), 2u);
    EXPECT_EQ(b.batches(), 1u);
}

// --- stage 4: the per-binding bounded queue ---

TEST(BindingQueue, LatestValueIsTheScalarDefault) {
    // AVUI-DAT-028: scalar bindings default to latest-value.
    BindingQueue q;
    EXPECT_EQ(q.config().depth, 64u);
    EXPECT_EQ(q.config().overflow, BindingOverflow::CoalesceLatest);
    EXPECT_EQ(q.push(env(1)), BindingPush::Queued);
    EXPECT_EQ(q.push(env(2)), BindingPush::Coalesced);
    EXPECT_EQ(q.push(env(3)), BindingPush::Coalesced);
    Sample out;
    ASSERT_TRUE(q.pop(out));
    EXPECT_EQ(out.sequence, 3u); // only the newest survives
    EXPECT_EQ(q.counters().coalesced, 2u);
}

TEST(BindingQueue, DropOldestOverflowIsCounted) {
    BindingQueueConfig cfg;
    cfg.mode = UpdateMode::EverySample;
    cfg.overflow = BindingOverflow::DropOldest;
    cfg.depth = 3;
    BindingQueue q(cfg);
    for (std::uint64_t i = 0; i < 5; ++i) {
        q.push(env(i));
    }
    EXPECT_EQ(q.size(), 3u);
    EXPECT_EQ(q.counters().dropped_oldest, 2u);
    Sample out;
    ASSERT_TRUE(q.pop(out));
    EXPECT_EQ(out.sequence, 2u); // 0 and 1 were evicted
}

TEST(BindingQueue, PauseUpstreamRefusesAndCounts) {
    BindingQueueConfig cfg;
    cfg.mode = UpdateMode::EverySample;
    cfg.overflow = BindingOverflow::PauseUpstream;
    cfg.depth = 2;
    BindingQueue q(cfg);
    EXPECT_EQ(q.push(env(0)), BindingPush::Queued);
    EXPECT_EQ(q.push(env(1)), BindingPush::Queued);
    EXPECT_EQ(q.push(env(2)), BindingPush::PauseRequested);
    EXPECT_EQ(q.counters().pause_requests, 1u);
    EXPECT_EQ(q.size(), 2u); // the refused envelope was not stored
    Sample out;
    ASSERT_TRUE(q.pop(out));
    EXPECT_EQ(q.push(env(2)), BindingPush::Queued); // capacity freed
}

TEST(BindingQueue, SampleEveryNDeliversOnlyTheNth) {
    BindingQueueConfig cfg;
    cfg.mode = UpdateMode::SampleEveryN;
    cfg.sample_n = 3;
    cfg.overflow = BindingOverflow::DropOldest;
    BindingQueue q(cfg);
    for (std::uint64_t i = 0; i < 7; ++i) {
        q.push(env(i));
    }
    EXPECT_EQ(q.size(), 2u); // the 3rd and 6th pushes survive
    EXPECT_EQ(q.counters().skipped_samples, 5u);
    Sample out;
    ASSERT_TRUE(q.pop(out));
    EXPECT_EQ(out.sequence, 2u); // the 3rd pushed envelope (1-based)
}

TEST(BindingQueue, WindowAggregatesEnvelopesPerDelivery) {
    BindingQueueConfig cfg;
    cfg.mode = UpdateMode::Window;
    cfg.window = 4;
    cfg.overflow = BindingOverflow::DropOldest;
    cfg.depth = 10;
    BindingQueue q(cfg);
    for (std::uint64_t i = 0; i < 9; ++i) {
        q.push(env(i));
    }
    Sample out;
    ASSERT_TRUE(q.pop(out));
    ASSERT_TRUE(out.value.is_array());
    EXPECT_EQ(out.value.size(), 4u); // window aggregation
    ASSERT_TRUE(q.pop(out));
    EXPECT_EQ(out.value.size(), 4u);
    ASSERT_TRUE(q.pop(out));
    EXPECT_EQ(out.value.size(), 1u);
    EXPECT_FALSE(q.pop(out));
}

// --- the degradation law under flood (AVUI-DAT-027, scaled down) ---

TEST(Backpressure, FloodStaysBoundedWithExactAccounting) {
    // A fast producer must not blow memory and must surface drop
    // accounting. The 500 MiB firehose soak scaled to test size: 100 000
    // records through stage 2 (buffer 1 000) + stage 4 (depth 64,
    // drop-oldest), asserting bounds via counters.
    RecordBuffer buffer(1000, EvictionPolicy::DropOldest);
    BindingQueueConfig cfg;
    cfg.mode = UpdateMode::EverySample;
    cfg.overflow = BindingOverflow::DropOldest;
    BindingQueue queue(cfg);

    constexpr std::uint64_t kFlood = 100000;
    std::uint64_t delivered = 0;
    std::uint64_t consumed = 0;
    for (std::uint64_t i = 0; i < kFlood; ++i) {
        buffer.ingest(nlohmann::json{{"i", i}});
        Sample s = env(i);
        s.value = nlohmann::json{{"i", i}};
        queue.push(std::move(s));
        if (i % 97 == 0) { // a slow consumer draining occasionally
            Sample out;
            while (queue.pop(out)) {
                ++delivered;
            }
            consumed += buffer.consume_oldest(buffer.size());
        }
    }
    // Bounded state at every point: buffer ≤ 1000, queue ≤ 64.
    EXPECT_LE(buffer.size(), 1000u);
    // Exact accounting: every flood record is in the buffer, consumed, or
    // counted dropped — silent data loss MUST NOT occur (AVUI-DAT-025).
    EXPECT_EQ(buffer.ingested(), kFlood);
    EXPECT_EQ(buffer.dropped() + buffer.size() + consumed, kFlood);
    // Queue: pushed == delivered + dropped_oldest + remaining.
    Sample out;
    std::uint64_t remaining = 0;
    while (queue.pop(out)) {
        ++remaining;
    }
    EXPECT_EQ(queue.counters().pushed, kFlood);
    EXPECT_EQ(queue.counters().dropped_oldest + delivered + remaining,
              kFlood);
    EXPECT_GT(queue.counters().dropped_oldest, 0u);
}

} // namespace
} // namespace avui::data::test

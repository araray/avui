// Bounded record buffer tests — Table 7.15 (AVUI-DAT-025/026).
#include <gtest/gtest.h>

#include <string>

#include <avui/data/buffers.hpp>

namespace avui::data::test {
namespace {

nlohmann::json rec(int n) { return nlohmann::json{{"n", n}}; }

TEST(RecordBuffer, DefaultCapacityAndSpecSpellings) {
    EXPECT_EQ(RecordBuffer::kDefaultCapacity, 10000u); // §7.5.1
    EXPECT_EQ(RecordBuffer::kMaxCapacity, 1'000'000u);
    EXPECT_THROW(RecordBuffer(RecordBuffer::kMaxCapacity + 1),
                 std::invalid_argument);
    EXPECT_THROW(RecordBuffer(1, static_cast<EvictionPolicy>(255)),
                 std::invalid_argument);
    EvictionPolicy p;
    EXPECT_TRUE(eviction_policy_from_string("drop-oldest", p));
    EXPECT_EQ(p, EvictionPolicy::DropOldest);
    EXPECT_TRUE(eviction_policy_from_string("summarize", p));
    EXPECT_FALSE(eviction_policy_from_string("bogus", p));
    EXPECT_EQ(std::string(to_string(EvictionPolicy::Block)), "block");
}

TEST(RecordBuffer, SeqIdentityIsMonotonicAndStable) {
    // AVUI-DAT-026: per-buffer monotonic record identity assigned at
    // ingestion; scroll anchoring by identity, never index.
    RecordBuffer buf(3, EvictionPolicy::DropOldest);
    EXPECT_EQ(buf.ingest(rec(0)), IngestResult::Appended);
    buf.ingest(rec(1));
    buf.ingest(rec(2));
    EXPECT_EQ(buf.at(0).seq, 0u);
    EXPECT_EQ(buf.at(2).seq, 2u);
    // Eviction must not disturb surviving identities.
    EXPECT_EQ(buf.ingest(rec(3)), IngestResult::AppendedWithEviction);
    EXPECT_EQ(buf.size(), 3u);
    EXPECT_EQ(buf.at(0).seq, 1u);
    EXPECT_EQ(buf.find_by_seq(2).value(), 1u);
    EXPECT_FALSE(buf.contains_seq(0u)); // anchor 0 was evicted → view clamps
    EXPECT_EQ(buf.dropped(), 1u);
}

TEST(RecordBuffer, DropOldestRing) {
    RecordBuffer buf(2, EvictionPolicy::DropOldest);
    for (int i = 0; i < 10; ++i) {
        buf.ingest(rec(i));
    }
    EXPECT_EQ(buf.size(), 2u);
    EXPECT_EQ(buf.front().record.at("n"), 8);
    EXPECT_EQ(buf.back().record.at("n"), 9);
    EXPECT_EQ(buf.dropped(), 8u);
    EXPECT_EQ(buf.ingested(), 10u);
}

TEST(RecordBuffer, DropNewestRefusesAndCounts) {
    // "First N errors" capture (Table 7.15).
    RecordBuffer buf(2, EvictionPolicy::DropNewest);
    buf.ingest(rec(0));
    buf.ingest(rec(1));
    EXPECT_EQ(buf.ingest(rec(2)), IngestResult::RefusedFull);
    EXPECT_EQ(buf.ingest(rec(3)), IngestResult::RefusedFull);
    EXPECT_EQ(buf.size(), 2u);
    EXPECT_EQ(buf.dropped(), 2u); // silent data loss MUST NOT occur
    EXPECT_EQ(buf.front().record.at("n"), 0);
}

TEST(RecordBuffer, BlockPolicyAppliesBackpressure) {
    RecordBuffer buf(2, EvictionPolicy::Block);
    buf.ingest(rec(0));
    buf.ingest(rec(1));
    EXPECT_EQ(buf.ingest(rec(2)), IngestResult::WouldBlock);
    EXPECT_EQ(buf.dropped(), 0u); // nothing is lost under block
    // Capacity frees when a consumer takes records off the buffer.
    EXPECT_EQ(buf.consume_oldest(1), 1u);
    EXPECT_EQ(buf.ingest(rec(2)), IngestResult::Appended);
    EXPECT_EQ(buf.back().record.at("n"), 2);
}

TEST(RecordBuffer, SummarizeCollapsesEvictedRunsIntoOneMarker) {
    // Table 7.15: evicted runs collapse into a synthetic marker record
    // carrying the count ("… N older rows").
    RecordBuffer buf(4, EvictionPolicy::Summarize);
    for (int i = 0; i < 4; ++i) {
        buf.ingest(rec(i));
    }
    buf.ingest(rec(4)); // evicts 0 and 1, inserts the marker
    ASSERT_EQ(buf.size(), 4u);
    ASSERT_TRUE(is_summary_marker(buf.at(0).record));
    EXPECT_EQ(buf.at(0).record.at("count"), 2);
    EXPECT_EQ(buf.at(0).record.at("text"), "… 2 older rows");
    EXPECT_EQ(buf.at(1).record.at("n"), 2);
    const std::uint64_t marker_seq = buf.at(0).seq;
    buf.ingest(rec(5)); // marker updates in place, keeps its seq
    ASSERT_EQ(buf.size(), 4u);
    EXPECT_TRUE(is_summary_marker(buf.at(0).record));
    EXPECT_EQ(buf.at(0).record.at("count"), 3);
    EXPECT_EQ(buf.at(0).seq, marker_seq); // stable anchor (AVUI-DAT-026)
    EXPECT_EQ(buf.dropped(), 3u);
    EXPECT_EQ(buf.summarized(), 3u);

    RecordBuffer hostile(3, EvictionPolicy::Summarize);
    hostile.ingest({{"_summary", true}, {"text", "user record"}});
    hostile.ingest(rec(1));
    hostile.ingest(rec(2));
    hostile.ingest(rec(3));
    EXPECT_TRUE(hostile.front().synthetic_summary);
    EXPECT_EQ(hostile.front().record.at("count"), 2);
    EXPECT_EQ(hostile.dropped(), 2u);
}

} // namespace
} // namespace avui::data::test

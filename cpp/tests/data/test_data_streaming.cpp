// Streaming primitive tests — §7.5.3 (AVUI-DAT-029): token/line/event
// adapters behind bounded buffers, sequence-gap detection with synthetic
// markers, and the three late-data policies.
#include <gtest/gtest.h>

#include <string>

#include <avui/data/streaming.hpp>

namespace avui::data::test {
namespace {

RecordBuffer big_buffer() { return RecordBuffer(100); }

// --- line adapter ---

TEST(LineAdapter, IncrementalUtf8AcrossChunkBoundaries) {
    // §7.5.3: incremental UTF-8 decoding across chunk boundaries.
    LineStreamAdapter a(big_buffer());
    const std::string euro = "\xE2\x82\xAC"; // €
    a.feed("first\npartial-");
    a.feed(euro.substr(0, 2));  // split inside a 3-byte sequence
    a.feed(euro.substr(2) + "\n");
    a.finish();
    ASSERT_EQ(a.buffer().size(), 2u);
    EXPECT_EQ(a.buffer().at(0).record.at("line"), "first");
    EXPECT_EQ(a.buffer().at(1).record.at("line"), "partial-€");
}

TEST(LineAdapter, SanitizesAndBuffers) {
    // AVUI-DAT-023 + §7.5.1: OSC stripped before records land; the buffer
    // bound applies to adapters too.
    LineStreamAdapter a(RecordBuffer(2, EvictionPolicy::DropOldest));
    a.feed("\x1b]8;;http://evil\x07link\x1b]8;;\x07\nb\nc\n");
    a.finish();
    ASSERT_EQ(a.buffer().size(), 2u);
    EXPECT_EQ(a.buffer().at(0).record.at("line"), "b"); // drop-oldest
    EXPECT_EQ(a.buffer().dropped(), 1u);
}

TEST(LineAdapter, SplitControlStringsNeverExposeTheirPayload) {
    LineStreamAdapter a(big_buffer());
    a.feed("before\x1b");
    a.feed("]52;c;hidden\nclipboard\x1b");
    a.feed("\\after\n");
    a.finish();
    ASSERT_EQ(a.buffer().size(), 1u);
    EXPECT_EQ(a.buffer().front().record.at("line"), "beforeafter");
}

// --- token adapter ---

TEST(TokenAdapter, CoalescesToFrameCadence) {
    TokenStreamAdapter a(big_buffer(), 33);
    a.feed("hel", 1000);
    a.feed("lo ", 1005);
    a.feed("wor", 1010);
    EXPECT_EQ(a.buffer().size(), 0u); // within the 33 ms frame budget
    a.feed("ld", 1040);               // 40 ms since the first pending token
    ASSERT_EQ(a.buffer().size(), 1u);
    EXPECT_EQ(a.buffer().at(0).record.at("text"), "hello world");
    EXPECT_EQ(a.batches(), 1u);
    a.feed("!", 2000);
    a.finish(2001);
    EXPECT_EQ(a.buffer().size(), 2u);
}

TEST(TokenAdapter, ByteCapFlushesEarly) {
    TokenStreamAdapter a(big_buffer(), 10000);
    a.feed(std::string(TokenStreamAdapter::kBatchBytes, 'x'), 0);
    EXPECT_EQ(a.buffer().size(), 1u);
}

TEST(TokenAdapter, FlushesDueBatchWithoutAnotherProducerChunk) {
    EXPECT_THROW(TokenStreamAdapter(big_buffer(), 0), std::invalid_argument);
    TokenStreamAdapter a(big_buffer(), 33);
    a.feed("pending", 100);
    EXPECT_FALSE(a.flush_due(132));
    EXPECT_TRUE(a.flush_due(133));
    EXPECT_FALSE(a.flush_due(200));
    ASSERT_EQ(a.buffer().size(), 1u);
    EXPECT_EQ(a.buffer().front().record.at("text"), "pending");
}

// --- event adapter + sequencing ---

TEST(EventAdapter, GapDetectionInsertsSyntheticMarker) {
    // §7.5.3: a gap increments sequence_gaps and inserts a synthetic
    // gap-marker record carrying the missing range.
    EventStreamAdapter a(big_buffer(), "seq", StreamSequencer::Config{});
    a.feed_event({{"seq", 1}, {"msg", "a"}});
    a.feed_event({{"seq", 2}, {"msg", "b"}});
    a.feed_event({{"seq", 5}, {"msg", "f"}}); // gap: 3, 4 lost
    a.finish();
    ASSERT_EQ(a.buffer().size(), 4u);
    EXPECT_TRUE(is_gap_marker(a.buffer().at(2).record));
    EXPECT_EQ(a.buffer().at(2).record.at("from"), 3);
    EXPECT_EQ(a.buffer().at(2).record.at("to"), 4);
    EXPECT_EQ(a.buffer().at(2).record.at("missing"), 2);
    EXPECT_EQ(a.sequencer().gaps(), 1u);
    EXPECT_EQ(a.sequencer().missing(), 2u);
}

TEST(EventAdapter, GapMarkersAreOptional) {
    StreamSequencer::Config cfg;
    cfg.gap_markers = false;
    EventStreamAdapter a(big_buffer(), "seq", cfg);
    a.feed_event({{"seq", 1}});
    a.feed_event({{"seq", 4}});
    EXPECT_EQ(a.buffer().size(), 2u); // counted, not marked
    EXPECT_EQ(a.sequencer().gaps(), 1u);
}

TEST(EventAdapter, AcceptIfNewerAppendsLateData) {
    StreamSequencer::Config cfg;
    cfg.policy = LatePolicy::AcceptIfNewer;
    EventStreamAdapter a(big_buffer(), "seq", cfg);
    a.feed_event({{"seq", 1}});
    a.feed_event({{"seq", 3}}); // gap marker for 2, then 3
    a.feed_event({{"seq", 2}}); // late: order is advisory → appended+counted
    ASSERT_EQ(a.buffer().size(), 4u); // 1, gap(2), 3, late 2
    EXPECT_TRUE(is_gap_marker(a.buffer().at(1).record));
    EXPECT_EQ(a.buffer().at(3).record.at("seq"), 2);
    EXPECT_EQ(a.sequencer().late(), 1u);
    EXPECT_EQ(a.sequencer().late_dropped(), 0u);
}

TEST(EventAdapter, DropLateDiscardsAndCounts) {
    StreamSequencer::Config cfg;
    cfg.policy = LatePolicy::DropLate;
    EventStreamAdapter a(big_buffer(), "seq", cfg);
    a.feed_event({{"seq", 1}});
    a.feed_event({{"seq", 3}});
    a.feed_event({{"seq", 2}}); // dropped
    ASSERT_EQ(a.buffer().size(), 3u); // 1, gap-marker(2), 3
    EXPECT_TRUE(is_gap_marker(a.buffer().at(1).record));
    EXPECT_EQ(a.sequencer().late_dropped(), 1u);
}

TEST(EventAdapter, ReorderWindowFlushesInSequenceOrder) {
    StreamSequencer::Config cfg;
    cfg.policy = LatePolicy::ReorderWindow;
    cfg.reorder_window = 4;
    EventStreamAdapter a(big_buffer(), "seq", cfg);
    a.feed_event({{"seq", 1}, {"m", "a"}});
    a.feed_event({{"seq", 3}, {"m", "c"}}); // held in the window
    EXPECT_EQ(a.buffer().size(), 1u);
    a.feed_event({{"seq", 2}, {"m", "b"}}); // completes the run 1..3
    a.finish();
    const RecordBuffer& buf = a.buffer();
    // 1, then drained in order: 2, 3. Only seq 3 came through the window
    // (seq 2 arrived in order), so reordered counts it once.
    ASSERT_GE(buf.size(), 3u);
    EXPECT_EQ(buf.at(1).record.at("seq"), 2);
    EXPECT_EQ(buf.at(2).record.at("seq"), 3);
    EXPECT_EQ(a.sequencer().reordered(), 1u);
    EXPECT_EQ(a.sequencer().gaps(), 0u);
}

TEST(EventAdapter, ReorderWindowFullFlushesWithGapMarkers) {
    StreamSequencer::Config cfg;
    cfg.policy = LatePolicy::ReorderWindow;
    cfg.reorder_window = 2;
    EventStreamAdapter a(big_buffer(), "seq", cfg);
    a.feed_event({{"seq", 1}});
    a.feed_event({{"seq", 3}});
    a.feed_event({{"seq", 4}}); // window full → flush in sequence order
    const RecordBuffer& buf = a.buffer();
    ASSERT_EQ(buf.size(), 4u); // 1, gap(2), 3, 4
    EXPECT_TRUE(is_gap_marker(buf.at(1).record));
    EXPECT_EQ(buf.at(1).record.at("from"), 2);
    EXPECT_EQ(a.sequencer().gaps(), 1u);
}

TEST(EventAdapter, MalformedEventsAreCounted) {
    EventStreamAdapter a(big_buffer(), "seq", StreamSequencer::Config{});
    a.feed_event(42);                         // not an object
    a.feed_event({{"msg", "no seq field"}});  // missing sequence
    a.feed_event({{"seq", 1}, {"msg", "ok"}});
    EXPECT_EQ(a.malformed(), 2u);
    EXPECT_EQ(a.buffer().size(), 1u);
}

} // namespace
} // namespace avui::data::test

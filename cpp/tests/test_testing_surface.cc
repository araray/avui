// AVUI-TEST-041: the public C++ testing surface mirrors Python's
// avui.testing — symbol re-exports, side-effect-free harness
// construction, bounded recorded state (frame history ring, journal
// ring), the typed harness failure records, settle/wait_until driving,
// argument validation, the VtScreen VT projection, and the golden
// assertions (plain text, display lists, frame sequences) with
// difflib-shaped unified-diff failure payloads.
#include <gtest/gtest.h>

#include <cstdint>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <vector>

#include <avui/testing/testing.hpp>

namespace {

static_assert(std::is_same<avui::testing::TestStepKind,
                           avui::data::TestStep::Kind>::value,
              "TestStepKind must re-export data::TestStep::Kind");
static_assert(sizeof(avui::Event) > 0, "Event must be re-exported");
static_assert(sizeof(avui::VirtualClock) > 0, "VirtualClock must be re-exported");
static_assert(sizeof(avui::backend::HeadlessBackend) > 0,
              "HeadlessBackend must be re-exported");
static_assert(sizeof(avui::testing::HeadlessConfig) > 0,
              "HeadlessConfig must be re-exported");
static_assert(sizeof(avui::testing::HeadlessHarness) > 0,
              "HeadlessHarness must be addressable");
static_assert(sizeof(avui::data::TestProvider) > 0,
              "TestProvider must be re-exported");
static_assert(sizeof(avui::data::TestStep) > 0, "TestStep must be re-exported");
static_assert(sizeof(avui::testing::TrailingSpacePolicy) > 0,
              "TrailingSpacePolicy must be re-exported");
static_assert(sizeof(avui::testing::VtScreen) > 0, "VtScreen must be addressable");
static_assert(std::is_same<decltype(avui::testing::to_string(
                                          avui::testing::PointerVerb::Click)),
                           const char*>::value,
              "to_string(PointerVerb) must stay addressable");

avui::WidgetConfig widget_config(const std::string& id) {
    avui::WidgetConfig config;
    config.id = id;
    config.type_name = "View";
    return config;
}

std::unique_ptr<avui::Widget> make_root() {
    return std::make_unique<avui::Widget>(widget_config("root"));
}

// --- TestingSurface: harness surface (AVUI-TEST-041) ---

TEST(TestingSurface, SymbolsAddressable) {
    [[maybe_unused]] avui::VirtualClock clock_value;
    [[maybe_unused]] avui::Event event_value;
    [[maybe_unused]] avui::data::TestStep step_value{};
    [[maybe_unused]] avui::testing::HeadlessConfig config_value;
    [[maybe_unused]] avui::testing::PointerReport report_value;
    EXPECT_EQ(avui::testing::to_string(avui::testing::PointerVerb::Click),
              std::string("click"));
    EXPECT_EQ(avui::testing::to_string(avui::testing::PointerVerb::Hover),
              std::string("hover"));
    EXPECT_EQ(avui::testing::to_string(avui::testing::PointerVerb::Down),
              std::string("down"));
    EXPECT_EQ(avui::testing::to_string(avui::testing::PointerVerb::Up),
              std::string("up"));
}

TEST(TestingSurface, ConstructionIsSideEffectFree) {
    avui::testing::HeadlessHarness harness(make_root());
    EXPECT_FALSE(harness.backend().initialized());
    EXPECT_EQ(harness.application().state(), avui::AppState::CREATED);
    EXPECT_FALSE(harness.running());
    EXPECT_EQ(harness.exit_code(), -1);
    EXPECT_EQ(harness.clock().now_ms(), 0);
    EXPECT_TRUE(harness.journal().empty());
    EXPECT_EQ(harness.journal_overflow(), 0u);
    EXPECT_TRUE(harness.frames().empty());
    EXPECT_EQ(harness.recorded_frames_dropped(), 0u);
}

TEST(TestingSurface, BoundedFrameHistoryDropsOldest) {
    avui::testing::HeadlessHarness::Config config;
    config.size = avui::Size{40, 6};
    config.max_recorded_frames = 4;
    avui::testing::HeadlessHarness harness(make_root(), config);
    harness.start();
    for (int i = 0; i < 8; ++i) {
        harness.inject_resize(avui::Size{40, 6 + i});
    }
    EXPECT_LE(harness.frames().size(), 4u);
    EXPECT_GT(harness.recorded_frames_dropped(), 0u);
}

TEST(TestingSurface, JournalBoundAndOverflow) {
    avui::testing::HeadlessHarness::Config config;
    config.journal_capacity = 8;
    avui::testing::HeadlessHarness harness(make_root(), config);
    harness.start();
    for (int i = 0; i < 40; ++i) {
        harness.inject_key("Enter");
    }
    harness.settle();
    EXPECT_EQ(harness.journal().size(), 8u);
    EXPECT_GT(harness.journal_overflow(), 0u);
}

TEST(TestingSurface, StartTwiceRaisesAlreadyStarted) {
    avui::testing::HeadlessHarness harness(make_root());
    harness.start();
    try {
        harness.start();
        FAIL() << "second start() succeeded";
    } catch (const avui::Error& error) {
        EXPECT_STREQ(error.code().c_str(), "runtime.harness_already_started");
        EXPECT_STREQ(error.context().at("application_id").get<std::string>().c_str(),
                     "test-app");
        EXPECT_STREQ(error.context().at("operation").get<std::string>().c_str(),
                     "start");
        EXPECT_FALSE(error.remediation().empty());
    }
}

TEST(TestingSurface, SettleTimeoutRaisesTypedRecord) {
    avui::testing::HeadlessHarness harness(make_root());
    harness.start();
    avui::Queue& queue = harness.application().queue();
    std::function<void()> step = [&queue, &step] {
        avui::Message message;
        message.lane = avui::Lane::Internal;
        message.fn = step;
        (void)queue.post(std::move(message));
    };
    step();
    try {
        harness.settle(500);
        FAIL() << "settle() returned while the internal lane never drains";
    } catch (const avui::testing::HarnessSettleTimeoutError& error) {
        EXPECT_STREQ(error.code().c_str(), "testing.harness_settle_timeout");
        EXPECT_STREQ(error.context().at("stage").get<std::string>().c_str(),
                     "drain");
        EXPECT_GE(error.context().at("pending").at("internal").get<std::size_t>(),
                 1u);
        EXPECT_STREQ(error.context().at("application_id").get<std::string>().c_str(),
                     "test-app");
        EXPECT_FALSE(error.remediation().empty());
    }
}

TEST(TestingSurface, WakeRejectedOnFullInternalLaneIsTyped) {
    avui::testing::HeadlessHarness harness(make_root());
    harness.start();
    harness.settle();
    avui::Queue& queue = harness.application().queue();
    for (int i = 0; i < 600; ++i) {
        avui::Message message;
        message.lane = avui::Lane::Internal;
        message.coalesce_key = "fill-" + std::to_string(i);
        message.fn = [] {};
        if (queue.post(std::move(message)) != avui::PostResult::Accepted) {
            break;
        }
    }
    EXPECT_EQ(queue.depth(avui::Lane::Internal), 512u);
    try {
        (void)harness.advance(1);
        FAIL() << "advance(1) succeeded with a full internal lane";
    } catch (const avui::Error& error) {
        EXPECT_STREQ(error.code().c_str(), "runtime.harness_queue_rejected");
        EXPECT_TRUE(error.retry_safe());
        EXPECT_STREQ(error.context().at("lane").get<std::string>().c_str(),
                     "internal");
        EXPECT_STREQ(error.context().at("application_id").get<std::string>().c_str(),
                     "test-app");
    }
}

TEST(TestingSurface, SettleReturnsWhenNeverStartedOrAfterStop) {
    avui::testing::HeadlessHarness harness(make_root());
    std::int64_t before = harness.clock().now_ms();
    harness.settle();
    EXPECT_EQ(harness.clock().now_ms(), before);
    harness.start();
    EXPECT_EQ(harness.stop(7), 7);
    EXPECT_EQ(harness.exit_code(), 7);
    before = harness.clock().now_ms();
    harness.settle();
    EXPECT_EQ(harness.clock().now_ms(), before);
    EXPECT_FALSE(harness.running());
}

TEST(TestingSurface, SettleDrainsCommitsAndTicks) {
    avui::testing::HeadlessHarness::Config config;
    config.size = avui::Size{60, 20};
    avui::testing::HeadlessHarness harness(make_root(), config);
    harness.start();
    const std::uint64_t base = harness.backend().commits_succeeded();
    EXPECT_GE(base, 1u);
    harness.inject_resize(avui::Size{60, 12});
    harness.settle();
    EXPECT_GT(harness.backend().commits_succeeded(), base);
    EXPECT_EQ(harness.pipeline().viewport().width, 60);
    EXPECT_EQ(harness.pipeline().viewport().height, 12);
    EXPECT_EQ(harness.backend().pending_events(), 0u);
    for (int lane = 0; lane < 5; ++lane) {
        EXPECT_EQ(harness.application().queue().depth(static_cast<avui::Lane>(lane)),
                 0u);
    }
    EXPECT_GT(harness.clock().now_ms(), 0);
}

TEST(TestingSurface, WaitUntilAdvancesPumpsAndValidates) {
    avui::testing::HeadlessHarness harness(make_root());
    harness.start();
    const std::uint64_t base = harness.backend().commits_succeeded();
    harness.pipeline().request_full_repair();
    EXPECT_TRUE(harness.wait_until(
        [&harness, base] { return harness.backend().commits_succeeded() > base; },
        1000, 5, "commit after repair"));
    EXPECT_FALSE(harness.wait_until([] { return false; }, 20, 1, "never"));
    EXPECT_THROW(harness.wait_until(nullptr, 100), std::invalid_argument);
    EXPECT_THROW(harness.wait_until([] { return true; }, 0), std::invalid_argument);
    EXPECT_THROW(harness.wait_until([] { return true; }, 10, -1),
                 std::invalid_argument);
    EXPECT_THROW(harness.wait_until([] { return true; }, 10, 1, ""),
                 std::invalid_argument);
}

TEST(TestingSurface, InvalidArgumentsAreRejected) {
    avui::testing::HeadlessHarness harness(make_root());
    EXPECT_THROW(harness.advance(-1), std::invalid_argument);
    EXPECT_THROW(harness.settle(0), std::invalid_argument);
    EXPECT_THROW(harness.inject_key("NoSuchKey"), std::invalid_argument);
    EXPECT_THROW(avui::testing::HeadlessHarness(nullptr), std::invalid_argument);
    avui::testing::HeadlessHarness::Config zero_journal;
    zero_journal.journal_capacity = 0;
    EXPECT_THROW((avui::testing::HeadlessHarness(make_root(), zero_journal)),
                 std::invalid_argument);
    avui::testing::HeadlessHarness::Config zero_timeout;
    zero_timeout.settle_timeout_ms = 0;
    EXPECT_THROW((avui::testing::HeadlessHarness(make_root(), zero_timeout)),
                 std::invalid_argument);
    harness.start();
    EXPECT_THROW((harness.inject_pointer(avui::testing::PointerVerb::Click,
                                         harness.root(), avui::Point{0, 0}, 0)),
                 std::invalid_argument);
    EXPECT_THROW((harness.inject_pointer(avui::testing::PointerVerb::Click,
                                         harness.root(), avui::Point{0, 0}, 4)),
                 std::invalid_argument);
}

// --- VtScreen: the VT projection (AVUI-TEST-041) ---

TEST(VtScreen, PrimaryScreenTextIsDropped) {
    avui::testing::VtScreen screen(avui::Size{10, 2});
    EXPECT_FALSE(screen.alternate());
    EXPECT_TRUE(screen.cursor_visible());
    screen.feed("primary text");
    EXPECT_EQ(screen.plain_text(), "\n");
    screen.feed("\x1b[?1049h");
    EXPECT_TRUE(screen.alternate());
    screen.feed("alt\r");
    EXPECT_EQ(screen.plain_text(), "alt\n");
    screen.feed("\x1b[?1049l");
    EXPECT_FALSE(screen.alternate());
    screen.feed("dropped");
    EXPECT_EQ(screen.plain_text(), "alt\n");
}

TEST(VtScreen, AlternateScreenClearsAndHomes) {
    avui::testing::VtScreen screen(avui::Size{10, 3});
    screen.feed("\x1b[?1049h");
    EXPECT_TRUE(screen.alternate());
    EXPECT_EQ(screen.cursor(), (avui::Point{0, 0}));
    EXPECT_EQ(screen.plain_text(), "\n\n");
    screen.feed("hello\n");
    EXPECT_EQ(screen.plain_text(), "hello\n\n");
}

TEST(VtScreen, CursorAddressingAndVisibility) {
    avui::testing::VtScreen screen(avui::Size{10, 3});
    screen.feed("\x1b[?1049h");
    screen.feed("hello\r");
    EXPECT_EQ(screen.plain_text(), "hello\n\n");
    screen.feed("\x1b[2;5H");
    EXPECT_EQ(screen.cursor(), (avui::Point{4, 1}));
    screen.feed("\x1b[?25l");
    EXPECT_FALSE(screen.cursor_visible());
    screen.feed("\x1b[?25h");
    EXPECT_TRUE(screen.cursor_visible());
}

TEST(VtScreen, CursorHomeDefaultsAndValidation) {
    avui::testing::VtScreen screen(avui::Size{10, 3});
    screen.feed("\x1b[?1049h");
    screen.feed("\x1b[5H");
    EXPECT_EQ(screen.cursor(), (avui::Point{0, 4}));
    screen.feed("\x1b[;7H");
    EXPECT_EQ(screen.cursor(), (avui::Point{6, 0}));
    screen.feed("\x1b[H");
    EXPECT_EQ(screen.cursor(), (avui::Point{0, 0}));
    // Complete H tokens with non-numeric fields fail validation: the token
    // is consumed (H is a valid final byte) but the cursor stays put and
    // nothing is written. Letters cannot reach this path — a non-param,
    // non-intermediate byte is a final, so "\x1b[a;5H" is a no-op CSI
    // whose ";5H" tail lands as text.
    screen.feed("\x1b[?5H");
    EXPECT_EQ(screen.cursor(), (avui::Point{0, 0}));
    screen.feed("\x1b[2;?5H");
    EXPECT_EQ(screen.cursor(), (avui::Point{0, 0}));
    screen.feed("row\r");
    EXPECT_EQ(screen.plain_text(), "row\n\n");
    screen.feed("\x1b[2J");
    EXPECT_EQ(screen.plain_text(), "\n\n");
}

TEST(VtScreen, IncompleteTokensAreRetainedUntilComplete) {
    avui::testing::VtScreen screen(avui::Size{5, 2});
    screen.feed("\x1b[?1049h");
    screen.feed("hel");
    EXPECT_EQ(screen.plain_text(), "\n");
    screen.feed("lo\x1b[?25l");
    EXPECT_EQ(screen.plain_text(), "hello\n");
    EXPECT_FALSE(screen.cursor_visible());
}

TEST(VtScreen, MalformedTokensAreRetainedForever) {
    avui::testing::VtScreen screen(avui::Size{5, 2});
    screen.feed("\x1b[?1049h");
    screen.feed("\x1b[ ?5h");
    screen.feed("ignored");
    screen.feed("\x1b[?25l");
    EXPECT_EQ(screen.plain_text(), "\n");
    EXPECT_TRUE(screen.cursor_visible());
}

TEST(VtScreen, OscFormsAreConsumed) {
    avui::testing::VtScreen screen(avui::Size{8, 1});
    screen.feed("\x1b[?1049h");
    screen.feed("\x1b]0;bel-form\x07");
    screen.feed("\x1b]0;esc-form\x1b\\");
    screen.feed("tail\r");
    EXPECT_EQ(screen.plain_text(), "tail");
}

TEST(VtScreen, TwoByteEscapesAreConsumed) {
    avui::testing::VtScreen screen(avui::Size{8, 1});
    screen.feed("\x1b[?1049h");
    screen.feed("\x1bM");
    screen.feed("ok\r");
    EXPECT_EQ(screen.plain_text(), "ok");
}

TEST(VtScreen, SgrStyleIsTrackedAndStamped) {
    avui::testing::VtScreen screen(avui::Size{10, 4});
    screen.feed("\x1b[?1049h");
    screen.feed("\x1b[1;31mHi");
    EXPECT_EQ(screen.style().attrs.bits, 1u); // bold
    ASSERT_TRUE(screen.style().fg.has_value());
    EXPECT_EQ(*screen.style().fg, avui::Color::named(1));
    screen.feed("\x1b[0;38;5;196mYo");
    screen.feed("\x1b[4mZ");
    screen.feed("\x1b[48;2;10;20;30mW\r");
    EXPECT_EQ(screen.plain_text(), "HiYoZW\n\n\n");

    const avui::Rect row{avui::Point{0, 0}, avui::Size{10, 1}};
    EXPECT_EQ(screen.region_foreground_codes(row), "1 1 ic4 ic4 ic4 ic4");
    EXPECT_EQ(screen.region_background_codes(row), ". . . . . r0a141e");
    EXPECT_EQ(screen.region_attribute_codes(row), "001 001 000 000 008 008");

    // A sub-rect band projects only its own cells.
    const avui::Rect sub{avui::Point{2, 0}, avui::Size{2, 1}};
    EXPECT_EQ(screen.region_text(sub), "Yo");
    EXPECT_EQ(screen.region_foreground_codes(sub), "ic4 ic4");
    EXPECT_EQ(screen.region_background_codes(sub), "");
    EXPECT_EQ(screen.region_attribute_codes(sub), "");

    // The full-screen text band equals plain_text().
    EXPECT_EQ(screen.region_text(avui::Rect{avui::Point{0, 0},
                                   avui::Size{10, 4}}),
              screen.plain_text());
}

TEST(VtScreen, SgrStylePersistsAcrossClear) {
    avui::testing::VtScreen screen(avui::Size{10, 4});
    screen.feed("\x1b[?1049h");
    screen.feed("\x1b[0;38;5;196;48;2;10;20;30mW\r");
    const avui::Style before = screen.style();
    screen.feed("\x1b[2J"); // clear resets cells, never the style
    EXPECT_EQ(screen.style(), before);
    screen.feed("\x1b[H");
    screen.feed("Q\r");
    EXPECT_EQ(screen.plain_text(), "Q\n\n\n");
    const avui::Rect row{avui::Point{0, 0}, avui::Size{10, 1}};
    EXPECT_EQ(screen.region_foreground_codes(row), "ic4");
    EXPECT_EQ(screen.region_background_codes(row), "r0a141e");
    EXPECT_EQ(screen.region_attribute_codes(row), "");
}

TEST(VtScreen, SgrTrackedOutsideAlternateAndBareReset) {
    avui::testing::VtScreen screen(avui::Size{10, 2});
    screen.feed("\x1b[31m"); // tracked even before the alternate screen
    ASSERT_TRUE(screen.style().fg.has_value());
    EXPECT_EQ(*screen.style().fg, avui::Color::named(1));
    screen.feed("\x1b[?1049h");
    screen.feed("\x1b[?1049l");
    screen.feed("\x1b[92m"); // bright green fg, still tracked
    ASSERT_TRUE(screen.style().fg.has_value());
    EXPECT_EQ(*screen.style().fg, avui::Color::named(10));
    screen.feed("\x1b[101m"); // bright red bg
    ASSERT_TRUE(screen.style().bg.has_value());
    EXPECT_EQ(*screen.style().bg, avui::Color::named(9));
    screen.feed("\x1b[m"); // bare SGR: reset to terminal default
    EXPECT_EQ(screen.style(), avui::Style{});
}

TEST(VtScreen, WideGraphemeBandsCountLeadCellsOnly) {
    avui::testing::VtScreen screen(avui::Size{10, 2});
    screen.feed("\x1b[?1049h\x1b[38;5;196m\xE6\x97\xA5\r"); // 日
    EXPECT_EQ(screen.plain_text(), "\xE6\x97\xA5\n");
    const avui::Rect row{avui::Point{0, 0}, avui::Size{10, 1}};
    // One foreground token for the two-column footprint; the continuation
    // cell contributes none, so the default-only tail trims to nothing.
    EXPECT_EQ(screen.region_foreground_codes(row), "ic4");
    EXPECT_EQ(screen.region_attribute_codes(row), "");
    EXPECT_EQ(screen.region_background_codes(row), "");
}

TEST(VtScreen, RegionBandsClipAndTrim) {
    avui::testing::VtScreen screen(avui::Size{10, 2});
    screen.feed("\x1b[?1049h\x1b[38;5;196m\xE6\x97\xA5\r");
    // Fully outside: empty.
    EXPECT_EQ(screen.region_text(avui::Rect{20, 20, 2, 2}), "");
    EXPECT_EQ(screen.region_foreground_codes(avui::Rect{20, 20, 2, 2}), "");
    // Negative origin clips to the screen; the wide lead cell lands inside.
    EXPECT_EQ(screen.region_text(avui::Rect{-3, -2, 5, 5}),
              "\xE6\x97\xA5\n");
    // Overhang past the right edge clips to the two blank columns.
    EXPECT_EQ(screen.region_text(avui::Rect{8, 0, 5, 1}), "");
    EXPECT_EQ(screen.region_foreground_codes(avui::Rect{8, 0, 5, 1}), "");
    // Zero-sized rects are empty.
    EXPECT_EQ(screen.region_text(avui::Rect{2, 0, 0, 3}), "");
}

// --- GoldenAsserts: the golden assertions (AVUI-TEST-041) ---

TEST(GoldenAsserts, PlainTextMatchAndMismatch) {
    avui::testing::VtScreen screen(avui::Size{6, 1});
    screen.feed("\x1b[?1049hab\r");
    EXPECT_EQ(screen.plain_text(), "ab");
    avui::testing::assert_plain_text(screen.plain_text(), "ab");
    try {
        avui::testing::assert_plain_text(screen.plain_text(), "ax");
        FAIL() << "mismatched plain text passed";
    } catch (const avui::testing::GoldenDiffError& error) {
        const std::string what = error.what();
        EXPECT_NE(what.find("plain-text differs:"), std::string::npos);
        EXPECT_NE(what.find("--- expected-plain-text"), std::string::npos);
        EXPECT_NE(what.find("+++ actual-plain-text"), std::string::npos);
        // '-' lines carry the expected text, '+' the actual (difflib order).
        EXPECT_NE(what.find("-ax"), std::string::npos);
        EXPECT_NE(what.find("+ab"), std::string::npos);
    }
}

TEST(GoldenAsserts, DisplayListIgnoresSequence) {
    avui::DisplayList expected;
    expected.size = avui::Size{4, 1};
    avui::RunOp run;
    run.at = avui::Point{0, 0};
    avui::Cell cell;
    cell.grapheme = "x";
    run.cells.push_back(cell);
    expected.ops.push_back(run);
    expected.title = "frame";
    avui::DisplayList actual = expected;
    actual.seq = 99;
    avui::testing::assert_display_list(actual, expected, true);
    avui::testing::assert_display_list(actual, expected.serialize(), true);
    try {
        avui::testing::assert_display_list(actual, expected);
        FAIL() << "unflagged sequence mismatch passed";
    } catch (const avui::testing::GoldenDiffError& error) {
        EXPECT_NE(std::string(error.what()).find("display-list differs:"),
                 std::string::npos);
    }
}

TEST(GoldenAsserts, FrameSequenceCountAndPerFramePrefix) {
    avui::DisplayList frame;
    frame.size = avui::Size{4, 1};
    avui::DisplayList other;
    other.size = avui::Size{6, 2};
    const std::vector<avui::DisplayList> actual{frame, other};
    const std::vector<avui::DisplayList> too_many{frame, other, other};
    try {
        avui::testing::assert_frame_sequence(actual, too_many);
        FAIL() << "frame count mismatch passed";
    } catch (const avui::testing::GoldenDiffError& error) {
        EXPECT_STREQ(error.what(), "frame count differs: expected 3, got 2");
    }
    avui::DisplayList retitled = frame;
    retitled.title = "x";
    const std::vector<avui::DisplayList> mismatched{frame, retitled};
    try {
        avui::testing::assert_frame_sequence(actual, mismatched);
        FAIL() << "per-frame mismatch passed";
    } catch (const avui::testing::GoldenDiffError& error) {
        EXPECT_NE(std::string(error.what()).find("frame 1: display-list differs:"),
                 std::string::npos);
    }
    const std::vector<std::string> serialized{frame.serialize(), other.serialize()};
    avui::testing::assert_frame_sequence(actual, serialized);
}

TEST(GoldenAsserts, BackendShortcutsProjectCommittedFrame) {
    avui::testing::HeadlessHarness harness(make_root());
    harness.start();
    harness.assert_text(std::string(23, '\n'));
    const avui::DisplayList snapshot = harness.snapshot();
    harness.assert_display(snapshot);
    harness.assert_display(snapshot, true);
    avui::testing::assert_plain_text(harness.backend(), std::string(23, '\n'));
}

} // namespace

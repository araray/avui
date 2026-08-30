// Headless backend (AVUI-BCK-004/008/013, AVUI-REN-012): transaction
// recording, committed-frame inspection forms, scripted input, scripted
// resize, failure injection.
#include <gtest/gtest.h>

#include <avui/backend/headless.hpp>

namespace {

using avui::Cell;
using avui::Event;
using avui::Point;
using avui::Rect;
using avui::Size;
using avui::Style;
using avui::backend::BackendError;
using avui::backend::BackendErrorKind;
using avui::backend::CapabilityProfile;
using avui::backend::HeadlessBackend;
using avui::backend::InputModes;
using avui::backend::MouseMode;

std::vector<Cell> text_cells(const std::string& s) {
    std::vector<Cell> cells;
    for (const char c : s) {
        Cell cell;
        cell.grapheme = std::string(1, c);
        cells.push_back(std::move(cell));
    }
    return cells;
}

TEST(BackendHeadless, LifecycleContract) {
    HeadlessBackend b(HeadlessBackend::Config{Size{10, 3}});
    const CapabilityProfile& p = b.initialize();
    EXPECT_EQ(p.backend.name, "headless");
    EXPECT_EQ(b.size(), (Size{10, 3}));
    EXPECT_EQ(b.capabilities().size, (Size{10, 3}));

    b.shutdown();
    b.shutdown(); // idempotent (AVUI-BCK-002)
    EXPECT_TRUE(b.shutdown_called());
    EXPECT_THROW(b.begin_transaction(), BackendError);

    // shutdown() releases terminal ownership; it does not permanently consume
    // a backend object. Reacquisition drops stale lifecycle/input intent.
    Event stale;
    stale.type = "input.text";
    b.push_event(std::move(stale));
    b.request_shutdown();
    EXPECT_EQ(b.initialize().size, (Size{10, 3}));
    EXPECT_FALSE(b.shutdown_called());
    EXPECT_FALSE(b.poll_event().has_value());
    EXPECT_FALSE(b.take_shutdown_request());
    b.begin_transaction();
    EXPECT_TRUE(b.commit());
    b.shutdown();
}

TEST(BackendHeadless, CommitRecordingAndInspection) {
    HeadlessBackend b(HeadlessBackend::Config{Size{10, 3}});
    b.initialize();

    b.begin_transaction();
    Style red{avui::Color::named(1), std::nullopt, {}};
    b.write_run(Point{1, 1}, red, text_cells("hi"));
    b.clear_region(Rect{5, 2, 2, 1}, Style{});
    b.hide_cursor();
    ASSERT_TRUE(b.commit());

    EXPECT_EQ(b.commits_attempted(), 1u);
    EXPECT_EQ(b.commits_succeeded(), 1u);
    EXPECT_EQ(b.committed_canvas().cell(Point{1, 1}).grapheme, "h");
    EXPECT_EQ(b.committed_canvas().cell(Point{2, 1}).grapheme, "i");
    EXPECT_EQ(b.committed_canvas().cell(Point{1, 1}).style, red);

    // Plain text with trailing-space policies (AVUI-BCK-008).
    EXPECT_EQ(b.plain_text(HeadlessBackend::TrailingSpacePolicy::Trim),
              "\n hi\n");
    const std::string preserved =
        b.plain_text(HeadlessBackend::TrailingSpacePolicy::Preserve);
    EXPECT_EQ(preserved.size(), 10u + 1u + 10u + 1u + 10u);

    // Styled runs + canonical snapshot.
    ASSERT_EQ(b.styled_runs().size(), 1u);
    EXPECT_EQ(b.styled_runs().front().at, (Point{1, 1}));
    const std::string snap = b.snapshot().serialize();
    EXPECT_EQ(snap, b.snapshot().serialize()); // deterministic
    EXPECT_NE(snap.find("\"schema\":\"avui.display/v1\""), std::string::npos);

    // Committed frames recorded as DisplayLists.
    ASSERT_EQ(b.recorded_frames().size(), 1u);
    EXPECT_EQ(b.recorded_frames().front().seq, 1u);
}

TEST(BackendHeadless, ScriptedInput) {
    HeadlessBackend b;
    b.initialize();
    Event e1;
    e1.type = "input.text";
    Event e2;
    e2.type = "input.key.pressed";
    b.push_event(e1);
    b.push_event(e2);
    EXPECT_EQ(b.pending_events(), 2u);

    const auto first = b.poll_event();
    ASSERT_TRUE(first.has_value());
    EXPECT_EQ(first->type, "input.text");
    const auto second = b.poll_event();
    ASSERT_TRUE(second.has_value());
    EXPECT_EQ(second->type, "input.key.pressed");
    EXPECT_FALSE(b.poll_event().has_value());
}

TEST(BackendHeadless, ScriptedEndOfInputUsesLifecycleIntent) {
    HeadlessBackend b;
    b.initialize();
    EXPECT_FALSE(b.take_shutdown_request());
    b.request_shutdown();
    EXPECT_TRUE(b.take_shutdown_request());
    EXPECT_FALSE(b.take_shutdown_request());
}

TEST(BackendHeadless, FailureInjection) {
    HeadlessBackend b(HeadlessBackend::Config{Size{10, 3}});
    b.initialize();
    b.begin_transaction();
    b.write_run(Point{0, 0}, Style{}, text_cells("a"));
    ASSERT_TRUE(b.commit());

    b.fail_next_commits(2);
    for (int i = 0; i < 2; ++i) {
        b.begin_transaction();
        b.write_run(Point{0, 0}, Style{}, text_cells("b"));
        // Recoverable failure: commit reports false and the committed canvas
        // does not advance (AVUI-BCK-013, AVUI-REN-012).
        EXPECT_FALSE(b.commit());
        EXPECT_EQ(b.committed_canvas().cell(Point{0, 0}).grapheme, "a");
    }
    b.begin_transaction();
    b.write_run(Point{0, 0}, Style{}, text_cells("b"));
    ASSERT_TRUE(b.commit());
    EXPECT_EQ(b.committed_canvas().cell(Point{0, 0}).grapheme, "b");
    EXPECT_EQ(b.commits_attempted(), 4u);
    EXPECT_EQ(b.commits_succeeded(), 2u);

    // Fatal injection: typed error, kind Fatal.
    b.fail_next_commit_fatal();
    b.begin_transaction();
    try {
        (void)b.commit();
        FAIL() << "expected BackendError";
    } catch (const BackendError& err) {
        EXPECT_EQ(err.kind(), BackendErrorKind::Fatal);
        EXPECT_EQ(err.operation(), "commit");
    }
}

TEST(BackendHeadless, ScriptedResizeRefreshesProfileSize) {
    HeadlessBackend b(HeadlessBackend::Config{Size{10, 3}});
    b.initialize();
    b.resize(Size{40, 12});
    EXPECT_EQ(b.size(), (Size{40, 12}));
    // Only the size fields of the profile may refresh at resize-settle
    // (AVUI-BCK-006); the rest of the profile is untouched.
    EXPECT_EQ(b.capabilities().size, (Size{40, 12}));
    EXPECT_EQ(b.capabilities().backend.name, "headless");
}

TEST(BackendHeadless, InputModesNegotiation) {
    HeadlessBackend b;
    b.initialize();
    InputModes requested;
    requested.bracketed_paste = true;
    requested.focus_events = true;
    requested.mouse = MouseMode::Sgr1006;
    requested.keyboard_enhancement = true;
    // The default headless profile advertises none of these.
    const InputModes effective = b.set_input_modes(requested);
    EXPECT_EQ(effective, InputModes{});
}

TEST(BackendHeadless, TitleGating) {
    CapabilityProfile profile;
    profile.output.title = false;
    HeadlessBackend b(HeadlessBackend::Config{}, profile);
    b.initialize();
    b.set_title("nope"); // silently dropped, counted (Table 5.1)
    EXPECT_EQ(b.titles_dropped(), 1u);
    EXPECT_FALSE(b.current_title().has_value());

    HeadlessBackend with_title;
    with_title.initialize();
    with_title.set_title("yes");
    ASSERT_TRUE(with_title.current_title().has_value());
    EXPECT_EQ(*with_title.current_title(), "yes");
}

TEST(BackendHeadless, RecordedFramesBounded) {
    HeadlessBackend::Config config;
    config.size = Size{4, 1};
    config.max_recorded_frames = 2;
    HeadlessBackend b(config);
    b.initialize();
    for (int i = 0; i < 4; ++i) {
        b.begin_transaction();
        b.write_run(Point{0, 0}, Style{}, text_cells(std::to_string(i)));
        ASSERT_TRUE(b.commit());
    }
    EXPECT_EQ(b.recorded_frames().size(), 2u);
    EXPECT_EQ(b.recorded_frames_dropped(), 2u);
    EXPECT_EQ(b.recorded_frames().back().seq, 4u);
}

TEST(BackendHeadless, TransactionDiscipline) {
    HeadlessBackend b;
    b.initialize();
    EXPECT_THROW(b.write_run(Point{0, 0}, Style{}, text_cells("x")),
                 BackendError); // outside a transaction
    b.begin_transaction();
    EXPECT_THROW(b.begin_transaction(), BackendError); // nested
    ASSERT_TRUE(b.commit());
}

TEST(BackendHeadless, ScriptedInputRejectsMutatedEventPayloads) {
    HeadlessBackend b;
    b.initialize();
    Event event;
    event.type = "timer.fired";
    event.payload = nlohmann::json::array();
    event.payload.push_back(nlohmann::json::binary({std::uint8_t{1}}));
    EXPECT_THROW(b.push_event(std::move(event)), avui::EventError);
    EXPECT_EQ(b.pending_events(), 0u);
}

} // namespace

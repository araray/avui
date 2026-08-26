// Golden display-list scenarios (AVUI-REN-003/005/007, AVUI-BCK-008):
// deterministic end-to-end pipeline runs on VirtualClock + headless backend,
// compared byte-for-byte against committed DisplayList JSON streams.
#include <gtest/gtest.h>

#include <memory>

#include "golden_harness.hpp"

namespace {

using avui::Cursor;
using avui::CursorShape;
using avui::Point;
using avui::Rect;
using avui::Size;
using avui::Style;
using avui::golden::Harness;
using avui::golden::Label;

// Scenario 1: mount a styled label with a cursor and title request, commit
// one frame, then edit the text and commit a second (damaged) frame.
TEST(GoldenScenario, BasicMountAndEdit) {
    Harness h{Size{20, 5}};
    auto* label = new Label("hello", Point{0, 0}, avui::Style{avui::Color::named(2), std::nullopt, {}});
    label->set_cursor_request(Cursor{Point{5, 0}, CursorShape::Block, true, false});
    label->set_title_request("golden-demo");
    h.mount("main/label", std::unique_ptr<avui::render::Paintable>(label));
    ASSERT_TRUE(h.render());

    h.advance_ms(50); // past the 30 fps frame interval
    label->set_text("world");
    h.pipeline().invalidate(Rect{0, 0, 5, 1});
    ASSERT_TRUE(h.render());

    ASSERT_EQ(h.frames().size(), 2u);
    h.expect_golden("basic_mount_and_edit");
}

// Scenario 2: a ticking counter driven by scripted timer.fired input events
// under virtual time; idle renders produce no frames (AVUI-REN-008).
TEST(GoldenScenario, IdleAndTicks) {
    Harness h{Size{10, 3}};
    auto* label = new Label("tick 0");
    h.mount("main/counter", std::unique_ptr<avui::render::Paintable>(label));
    ASSERT_TRUE(h.render());

    for (int i = 1; i <= 3; ++i) {
        h.advance_ms(1000);
        h.backend().push_event(h.emitter().emit(
            "timer.fired", nlohmann::json::object({{"timer", 1}, {"tick", i}}),
            std::nullopt, avui::EventPhase::Direct));
        int tick = 0;
        h.pump_input([&](const avui::Event& e) {
            ASSERT_EQ(e.type, "timer.fired");
            tick = e.payload.at("tick").get<int>();
            label->set_text("tick " + std::to_string(tick));
            h.pipeline().invalidate(Rect{0, 0, 10, 1});
        });
        ASSERT_TRUE(h.render());
    }

    // Idle: no damage, no new frame even well past the frame interval.
    h.advance_ms(500);
    ASSERT_FALSE(h.render());
    ASSERT_EQ(h.frames().size(), 4u);
    h.expect_golden("idle_and_ticks");
}

// Scenario 3: scripted resize settles into a geometry-epoch bump, full-frame
// damage, and one full correct frame at the new size (AVUI-BCK-011).
TEST(GoldenScenario, ResizeSettle) {
    Harness h{Size{20, 5}};
    h.mount("main/label", std::make_unique<Label>("resize me", Point{1, 1}));
    ASSERT_TRUE(h.render());
    ASSERT_EQ(h.pipeline().epoch(), 0u);

    h.advance_ms(50);
    h.backend().resize(Size{10, 3});
    // No explicit invalidation: the pipeline observes the new size at the
    // frame boundary, bumps the epoch, and promotes full damage.
    ASSERT_TRUE(h.render());
    ASSERT_EQ(h.pipeline().epoch(), 1u);

    ASSERT_EQ(h.frames().size(), 2u);
    h.expect_golden("resize_settle");
}

} // namespace

// AVUI-TEST-042: the normalized pointer/resize injection lanes ride the
// backend event path — fully-specified pointer events at a mounted target
// through the same Backend::push_event -> session pump -> queue input lane
// -> Router::dispatch_input route real terminals feed, and view.resized
// through the backend's resize-then-notify order. Landed reporting
// hit-tests the composed frame (children-last-first, HIDDEN skipped,
// zero-sized never hit), hidden and obscured targets report false, and
// out-of-screen offsets fail with the typed record before anything is
// injected.
#include <gtest/gtest.h>

#include <cstdint>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/render/canvas.hpp>
#include <avui/testing/testing.hpp>

namespace {

avui::WidgetConfig widget_config(const std::string& id) {
    avui::WidgetConfig config;
    config.id = id;
    config.type_name = "View";
    return config;
}

std::unique_ptr<avui::Widget> make_root() {
    return std::make_unique<avui::Widget>(widget_config("root"));
}

// Focusable, activatable leaf with a fixed 6x3 intrinsic size.
class LeafWidget final : public avui::Widget {
  public:
    explicit LeafWidget(const std::string& id)
        : avui::Widget(config_for(id)) {}

  private:
    static avui::WidgetConfig config_for(const std::string& id) {
        avui::WidgetConfig config;
        config.id = id;
        config.type_name = "View";
        config.focusable = true;
        config.activation_command = "test.activate";
        return config;
    }

    avui::Size on_measure(avui::layout::LayoutContext& ctx,
                          avui::Size available) override {
        (void)ctx;
        (void)available;
        return avui::Size{6, 3};
    }

    void on_paint(avui::Painter& painter) const override {
        painter.write_text(avui::Point{0, 0}, "leaf", resolved_style());
    }
};

// 20x3 panel that arranges every child at the same 10x3 content-origin
// rect, so later siblings obscure earlier ones (children-last-first hit
// testing).
class PanelWidget final : public avui::Widget {
  public:
    explicit PanelWidget(const std::string& id)
        : avui::Widget(widget_config(id)) {}

  private:
    avui::Size on_measure(avui::layout::LayoutContext& ctx,
                          avui::Size available) override {
        (void)ctx;
        (void)available;
        return avui::Size{20, 3};
    }

    void on_arrange(avui::layout::LayoutContext& ctx,
                   avui::Rect content) override {
        for (std::size_t i = 0; i < child_count(); ++i) {
            avui::layout::LayoutNode* child_node = child(i);
            child_node->measure(ctx, avui::Size{10, 3});
            child_node->arrange(
                ctx, avui::Rect{content.origin.x, content.origin.y, 10, 3});
        }
    }
};

// Panel root with one hit-testable leaf child, on a started+settled harness.
// Children are added before the harness mounts the root (add_child throws
// on a mounted widget).
class PointerRig {
  public:
    PointerRig() {
        auto panel = std::make_unique<PanelWidget>("panel");
        leaf_ = &static_cast<LeafWidget&>(
            panel->add_child(std::make_unique<LeafWidget>("leaf")));
        avui::testing::HeadlessHarness::Config config;
        config.size = avui::Size{40, 8};
        harness_ = std::make_unique<avui::testing::HeadlessHarness>(
            std::move(panel), config);
        harness_->start();
        harness_->settle();
    }

    avui::testing::HeadlessHarness& harness() { return *harness_; }
    LeafWidget& leaf() { return *leaf_; }

  private:
    std::unique_ptr<avui::testing::HeadlessHarness> harness_;
    LeafWidget* leaf_ = nullptr;
};

// --- PointerInjection: the pointer lane (AVUI-TEST-042) ---

TEST(PointerInjection, ClickLandsRoutesAndActivates) {
    PointerRig rig;
    avui::testing::HeadlessHarness& harness = rig.harness();
    LeafWidget& leaf = rig.leaf();
    int handled = 0;
    int activated = 0;
    harness.router().add_handler(
        leaf, "input.mouse.*",
        [&handled](avui::events::EventContext& context) {
            ++handled;
            context.mark_handled();
        });
    (void)harness.commands().register_command("test.activate",
                                             "Test Activate");
    harness.commands().add_handler(
        "test.activate", avui::commands::HandlerTier::Application, "",
        nullptr,
        [&activated](const avui::commands::CommandContext&) {
            ++activated;
            return avui::commands::CommandResult::completed();
        });
    const avui::testing::PointerReport report = harness.inject_pointer(
        avui::testing::PointerVerb::Click, leaf, avui::Point{1, 1});
    EXPECT_TRUE(report.landed);
    EXPECT_EQ(report.target_address, leaf.address());
    EXPECT_EQ(report.hit_address, leaf.address());
    EXPECT_EQ(report.events_injected, 2u);
    EXPECT_EQ(report.x, 1);
    EXPECT_EQ(report.y, 1);
    EXPECT_GT(handled, 0);
    EXPECT_GT(activated, 0);
    int presses = 0;
    int releases = 0;
    for (const avui::Event& event : harness.journal()) {
        if (event.type == "input.mouse.pressed") {
            ++presses;
            EXPECT_EQ(event.payload.at("x").get<std::int32_t>(), 1);
            EXPECT_EQ(event.payload.at("y").get<std::int32_t>(), 1);
            EXPECT_EQ(event.payload.at("button").get<std::string>(), "left");
        } else if (event.type == "input.mouse.released") {
            ++releases;
        }
    }
    EXPECT_EQ(presses, 1);
    EXPECT_EQ(releases, 1);
}

TEST(PointerInjection, HoverMovesAndUpdatesRouterHover) {
    PointerRig rig;
    avui::testing::HeadlessHarness& harness = rig.harness();
    const avui::testing::PointerReport report = harness.inject_pointer(
        avui::testing::PointerVerb::Hover, rig.leaf(),
        avui::Point{2, 1});
    EXPECT_TRUE(report.landed);
    EXPECT_EQ(report.events_injected, 1u);
    EXPECT_EQ(harness.router().pointer_hover(),
              static_cast<const avui::events::Node*>(&rig.leaf()));
}

TEST(PointerInjection, HiddenTargetReportsNotLanded) {
    PointerRig rig;
    avui::testing::HeadlessHarness& harness = rig.harness();
    rig.leaf().set_visibility(avui::Visibility::HIDDEN);
    harness.settle();
    const avui::testing::PointerReport report = harness.inject_pointer(
        avui::testing::PointerVerb::Click, rig.leaf(), avui::Point{1, 1});
    EXPECT_FALSE(report.landed);
    EXPECT_EQ(report.hit_address, harness.root().address());
}

TEST(PointerInjection, ObscuredTargetReportsNotLanded) {
    auto panel = std::make_unique<PanelWidget>("panel");
    avui::Widget& leaf =
        panel->add_child(std::make_unique<LeafWidget>("leaf"));
    avui::Widget& cover = panel->add_child(
        std::make_unique<avui::Widget>(widget_config("cover")));
    avui::testing::HeadlessHarness::Config config;
    config.size = avui::Size{40, 8};
    avui::testing::HeadlessHarness harness(std::move(panel), config);
    harness.start();
    harness.settle();
    const avui::testing::PointerReport report = harness.inject_pointer(
        avui::testing::PointerVerb::Click, leaf, avui::Point{1, 1});
    EXPECT_FALSE(report.landed);
    EXPECT_EQ(report.hit_address, cover.address());
}

TEST(PointerInjection, OutOfBoundsFailsTypedBeforeInjection) {
    PointerRig rig;
    avui::testing::HeadlessHarness& harness = rig.harness();
    const avui::Rect frame = rig.leaf().frame_rect();
    const std::vector<avui::Point> offsets{
        avui::Point{-100, 0}, avui::Point{200, 0},
        avui::Point{0, -5}, avui::Point{0, 100}};
    for (const avui::Point& offset : offsets) {
        try {
            (void)harness.inject_pointer(avui::testing::PointerVerb::Click,
                                         rig.leaf(), offset);
            FAIL() << "out-of-bounds injection at (" << offset.x << ", "
                   << offset.y << ") succeeded";
        } catch (const avui::testing::HarnessPointerOutOfBoundsError& error) {
            EXPECT_STREQ(error.code().c_str(),
                         "testing.harness_pointer_out_of_bounds");
            EXPECT_STREQ(
                error.context().at("application_id").get<std::string>()
                    .c_str(),
                "test-app");
            EXPECT_EQ(error.context().at("x").get<std::int32_t>(),
                     frame.origin.x + offset.x);
            EXPECT_EQ(error.context().at("y").get<std::int32_t>(),
                     frame.origin.y + offset.y);
            EXPECT_EQ(error.context().at("screen")
                          .at("width")
                          .get<std::int32_t>(),
                     40);
            EXPECT_EQ(error.context().at("screen")
                          .at("height")
                          .get<std::int32_t>(),
                     8);
            EXPECT_FALSE(error.remediation().empty());
        }
    }
    EXPECT_EQ(harness.backend().pending_events(), 0u);
}

TEST(PointerInjection, AddressOverloadResolvesMountedTarget) {
    PointerRig rig;
    avui::testing::HeadlessHarness& harness = rig.harness();
    const avui::testing::PointerReport by_node = harness.inject_pointer(
        avui::testing::PointerVerb::Click, rig.leaf(), avui::Point{1, 1});
    const avui::testing::PointerReport by_address = harness.inject_pointer(
        avui::testing::PointerVerb::Click, rig.leaf().address(),
        avui::Point{1, 1});
    EXPECT_EQ(by_address.landed, by_node.landed);
    EXPECT_EQ(by_address.target_address, by_node.target_address);
    EXPECT_EQ(by_address.hit_address, by_node.hit_address);
    EXPECT_THROW((harness.inject_pointer(avui::testing::PointerVerb::Click,
                                         std::string(
                                             "avui://test-app/widget/nope"),
                                         avui::Point{0, 0})),
                 std::invalid_argument);
    EXPECT_THROW((harness.inject_pointer(avui::testing::PointerVerb::Click,
                                         std::string("not-an-address"),
                                         avui::Point{0, 0})),
                 std::invalid_argument);
    EXPECT_THROW((harness.inject_pointer(avui::testing::PointerVerb::Click,
                                         rig.leaf().address() + "/extra",
                                         avui::Point{0, 0})),
                 std::invalid_argument);
}

TEST(PointerInjection, TimesCapAndValidation) {
    PointerRig rig;
    avui::testing::HeadlessHarness& harness = rig.harness();
    const avui::testing::PointerReport report = harness.inject_pointer(
        avui::testing::PointerVerb::Click, rig.leaf(), avui::Point{1, 1},
        3);
    EXPECT_EQ(report.events_injected, 6u);
    int presses = 0;
    int releases = 0;
    for (const avui::Event& event : harness.journal()) {
        if (event.type == "input.mouse.pressed") {
            ++presses;
        } else if (event.type == "input.mouse.released") {
            ++releases;
        }
    }
    EXPECT_EQ(presses, 3);
    EXPECT_EQ(releases, 3);
    EXPECT_THROW((harness.inject_pointer(avui::testing::PointerVerb::Click,
                                        rig.leaf(), avui::Point{1, 1}, 0)),
                 std::invalid_argument);
    EXPECT_THROW((harness.inject_pointer(avui::testing::PointerVerb::Click,
                                        rig.leaf(), avui::Point{1, 1}, 4)),
                 std::invalid_argument);
}

TEST(PointerInjection, InjectionSettlesBeforeReturning) {
    PointerRig rig;
    avui::testing::HeadlessHarness& harness = rig.harness();
    (void)harness.inject_pointer(avui::testing::PointerVerb::Down,
                                 rig.leaf(), avui::Point{1, 1});
    EXPECT_EQ(harness.backend().pending_events(), 0u);
    for (int lane = 0; lane < 5; ++lane) {
        EXPECT_EQ(harness.application().queue().depth(
                      static_cast<avui::Lane>(lane)),
                 0u);
    }
}

// --- ResizeInjection: the resize lane (AVUI-TEST-042) ---

TEST(ResizeInjection, NotifiesAndSettles) {
    avui::testing::HeadlessHarness::Config config;
    config.size = avui::Size{50, 12};
    avui::testing::HeadlessHarness harness(make_root(), config);
    harness.start();
    harness.inject_resize(avui::Size{50, 10});
    EXPECT_EQ(harness.backend().size().width, 50);
    EXPECT_EQ(harness.backend().size().height, 10);
    EXPECT_EQ(harness.pipeline().viewport().width, 50);
    EXPECT_EQ(harness.pipeline().viewport().height, 10);
    EXPECT_EQ(harness.backend().pending_events(), 0u);
    bool saw_resize = false;
    for (const avui::Event& event : harness.journal()) {
        if (event.type == "view.resized") {
            saw_resize = true;
            EXPECT_EQ(event.phase, avui::EventPhase::Direct);
            EXPECT_EQ(event.payload.at("old").at("width").get<std::int32_t>(),
                     50);
            EXPECT_EQ(
                event.payload.at("old").at("height").get<std::int32_t>(), 12);
            EXPECT_EQ(event.payload.at("new").at("width").get<std::int32_t>(),
                     50);
            EXPECT_EQ(
                event.payload.at("new").at("height").get<std::int32_t>(), 10);
        }
    }
    EXPECT_TRUE(saw_resize);
}

} // namespace

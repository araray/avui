// Canvas/custom renderer conformance — AVUI-WID-026/032/034/035.
#include <gtest/gtest.h>

#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/render/canvas.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/canvas_widget.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

CanvasRendererRegistration renderer(std::string name, std::string origin) {
    CanvasRendererRegistration value;
    value.name = std::move(name);
    value.origin = std::move(origin);
    value.paint = [](Painter& painter, const CanvasRenderContext& context) {
        painter.fill(Rect{0, 0, context.size.width, context.size.height},
                     context.style);
        painter.put(Point{0, 0}, "x", 1, context.style);
    };
    value.measure = [](Size available) {
        return Size{std::min<std::int32_t>(3, available.width),
                    std::min<std::int32_t>(2, available.height)};
    };
    value.metadata.style_parts = {"plot", "axis"};
    value.metadata.semantic_role = "chart";
    value.metadata.accessible_name = "Request rate";
    value.metadata.accessible_value = "42 per second";
    return value;
}

struct CanvasFixture : ::testing::Test {
    Queue queue;
    CanvasRendererRegistry renderers;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;

    void SetUp() override {
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.canvas_renderers = &renderers;
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    CanvasWidget& mount(std::unique_ptr<CanvasWidget> owner) {
        auto& canvas =
            static_cast<CanvasWidget&>(tree->mount_root(std::move(owner)));
        queue.drain();
        return canvas;
    }
};

TEST(CanvasRendererRegistry, ValidatesMetadataAndConflictOrigins) {
    CanvasRendererRegistry registry;
    CanvasRendererRegistration first = renderer("request-rate", "app:first");
    ASSERT_TRUE(registry.add(std::move(first)).ok);
    EXPECT_EQ(registry.names(),
              (std::vector<std::string>{"request-rate"}));

    const auto duplicate =
        registry.add(renderer("request-rate", "plugin:charts"));
    EXPECT_FALSE(duplicate.ok);
    EXPECT_NE(duplicate.diagnostic.find("app:first"), std::string::npos);
    EXPECT_NE(duplicate.diagnostic.find("plugin:charts"), std::string::npos);

    CanvasRendererRegistration replacement =
        renderer("request-rate", "plugin:charts");
    replacement.override_existing = true;
    const auto replaced = registry.add(std::move(replacement));
    EXPECT_TRUE(replaced.ok);
    EXPECT_NE(replaced.diagnostic.find("app:first"), std::string::npos);
    EXPECT_NE(replaced.diagnostic.find("plugin:charts"), std::string::npos);
    EXPECT_EQ(registry.lookup("request-rate")->origin, "plugin:charts");

    CanvasRendererRegistration missing_paint;
    missing_paint.name = "missing-paint";
    missing_paint.origin = "test";
    EXPECT_FALSE(registry.add(std::move(missing_paint)).ok);

    CanvasRendererRegistration bad_part = renderer("bad-part", "test");
    bad_part.metadata.style_parts = {"not_valid"};
    EXPECT_FALSE(registry.add(std::move(bad_part)).ok);

    CanvasRendererRegistration huge_name = renderer("huge-name", "test");
    huge_name.metadata.accessible_name.assign(4097, 'x');
    EXPECT_FALSE(registry.add(std::move(huge_name)).ok);

    CanvasRendererRegistration many_parts = renderer("many-parts", "test");
    many_parts.metadata.style_parts.assign(kMaxCanvasStyleParts + 1, "plot");
    EXPECT_FALSE(registry.add(std::move(many_parts)).ok);

    CanvasRendererRegistration huge_origin = renderer("huge-origin", "test");
    huge_origin.origin.assign(kMaxCanvasOriginBytes + 1, 'x');
    EXPECT_FALSE(registry.add(std::move(huge_origin)).ok);
}

TEST(CanvasRendererRegistry, CapacityIsBoundedAndSanitizesMetadata) {
    CanvasRendererRegistry registry;
    for (std::size_t index = 0; index < kMaxCanvasRenderers; ++index) {
        CanvasRendererRegistration value =
            renderer("renderer-" + std::to_string(index), "test");
        ASSERT_TRUE(registry.add(std::move(value)).ok);
    }
    EXPECT_FALSE(registry.add(renderer("one-too-many", "test")).ok);
    EXPECT_EQ(registry.size(), kMaxCanvasRenderers);

    CanvasRendererRegistry sanitized;
    CanvasRendererRegistration value = renderer("sanitized", "test");
    value.metadata.accessible_name = "safe\x1b]52;c;secret\x07 name";
    ASSERT_TRUE(sanitized.add(std::move(value)).ok);
    ASSERT_NE(sanitized.lookup("sanitized"), nullptr);
    EXPECT_EQ(sanitized.lookup("sanitized")->metadata.accessible_name,
              "safe name");
}

TEST_F(CanvasFixture, ResolvesNamedRendererAndPaintsInLocalCoordinates) {
    ASSERT_TRUE(renderers.add(renderer("request-rate", "app:dashboard")).ok);
    auto owner = std::make_unique<CanvasWidget>(config("chart"));
    owner->set_renderer("request-rate");
    CanvasWidget& widget = mount(std::move(owner));

    layout::LayoutContext layout;
    EXPECT_EQ(widget.measure(layout, Size{8, 4}), (Size{3, 2}));
    widget.arrange(layout, Rect{2, 1, 3, 2});
    Canvas output{Size{8, 4}};
    Painter painter{output, Rect{0, 0, 8, 4}, PainterMode::Strict};
    EXPECT_NO_THROW(widget.paint(painter));
    EXPECT_EQ(output.cell(Point{2, 1}).grapheme, "x");
    EXPECT_EQ(output.cell(Point{1, 1}), Cell::blank());
    EXPECT_EQ(painter.dropped_writes(), 0u);
    EXPECT_EQ(widget.presentation_state(), PresentationState::Normal);
    EXPECT_FALSE(widget.focusable());
    EXPECT_EQ(widget.style_parts(),
              (std::vector<std::string>{"plot", "axis"}));

    const nlohmann::json inspected = widget.inspect();
    EXPECT_EQ(inspected["renderer"], "request-rate");
    EXPECT_EQ(inspected["renderer_source"], "registered");
    EXPECT_EQ(inspected["renderer_origin"], "app:dashboard");
    EXPECT_EQ(inspected["accessibility"]["role"], "chart");
    EXPECT_EQ(inspected["accessibility"]["name"], "Request rate");
    EXPECT_EQ(inspected["accessibility"]["value"], "42 per second");
}

TEST_F(CanvasFixture, BuiltinChartsClipNormalizeAndRespectApplicationOverrides) {
    auto owner = std::make_unique<CanvasWidget>(config("chart"));
    owner->set_renderer("sparkline");
    CanvasWidget& widget = mount(std::move(owner));
    ASSERT_TRUE(widget.properties().assign_config("series", {99, -1e308, 0, 1e308}));
    layout::LayoutContext layout;
    widget.arrange(layout, Rect{1, 0, 3, 2});
    Canvas output{Size{5, 2}};
    Painter painter{output, Rect{0, 0, 5, 2}, PainterMode::Strict};
    widget.paint(painter);
    EXPECT_EQ(output.cell(Point{1, 0}).grapheme, "▁");
    EXPECT_EQ(output.cell(Point{2, 0}).grapheme, "▅");
    EXPECT_EQ(output.cell(Point{3, 0}).grapheme, "█");
    EXPECT_EQ(output.cell(Point{4, 0}), Cell::blank());
    EXPECT_EQ(widget.inspect()["renderer_origin"], "core");

    widget.set_renderer("bar-chart-ascii");
    widget.paint(painter);
    EXPECT_EQ(output.cell(Point{1, 1}).grapheme, "#");
    EXPECT_EQ(output.cell(Point{3, 0}).grapheme, "#");
    EXPECT_EQ(painter.dropped_writes(), 0u);
    EXPECT_THROW(widget.properties().assign_config("series", {true, 3}), PropertyError);
    ASSERT_TRUE(renderers.add(renderer("sparkline", "app:custom")).ok);
    widget.set_renderer("sparkline");
    EXPECT_EQ(widget.inspect()["renderer_origin"], "app:custom");
}

TEST_F(CanvasFixture, MissingRendererIsVisibleDiagnosedAndNeverImported) {
    auto owner = std::make_unique<CanvasWidget>(config("missing"));
    owner->set_renderer("not-registered");
    CanvasWidget& widget = mount(std::move(owner));
    EXPECT_EQ(widget.presentation_state(), PresentationState::Error);
    EXPECT_EQ(widget.inspect()["renderer_error"],
              "unknown renderer 'not-registered'");
    EXPECT_EQ(widget.inspect()["renderer_source"], "unresolved");
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics.front().find("not-registered"), std::string::npos);
}

TEST_F(CanvasFixture, StrictPainterAuditsRendererAndProductionCounts) {
    CanvasRendererRegistration bad = renderer("bad-bounds", "test");
    bad.paint = [](Painter& painter, const CanvasRenderContext& context) {
        painter.put(Point{context.size.width, 0}, "x", 1, Style{});
    };
    ASSERT_TRUE(renderers.add(std::move(bad)).ok);
    auto owner = std::make_unique<CanvasWidget>(config("bad"));
    owner->set_renderer("bad-bounds");
    CanvasWidget& widget = mount(std::move(owner));
    layout::LayoutContext layout;
    widget.measure(layout, Size{3, 2});
    widget.arrange(layout, Rect{0, 0, 3, 2});

    Canvas strict_output{Size{3, 2}};
    Painter strict{strict_output, Rect{0, 0, 3, 2}, PainterMode::Strict};
    EXPECT_THROW(widget.paint(strict), PaintError);

    Canvas production_output{Size{3, 2}};
    Painter production{production_output, Rect{0, 0, 3, 2}};
    EXPECT_NO_THROW(widget.paint(production));
    EXPECT_EQ(production.dropped_writes(), 1u);
}

TEST(CanvasWidget, InCodeCallbackIsNotSerializedAndPaintIsIdempotent) {
    WidgetConfig widget_config = config("code-canvas");
    widget_config.focusable = true;
    CanvasWidget widget(std::move(widget_config));
    CanvasRendererMetadata metadata;
    metadata.semantic_role = "diagram";
    metadata.accessible_name = "Dependency graph";
    widget.set_paint_callback(
        [](Painter& painter, const CanvasRenderContext&) {
            painter.write_text(Point{0, 0}, "same", Style{});
        },
        [](Size available) {
            return Size{std::min<std::int32_t>(4, available.width), 1};
        },
        std::move(metadata));

    ASSERT_EQ(widget.properties().property_names(),
              (std::vector<std::string>{"animated_loading", "renderer",
                                         "series", "spinner"}));
    const PropertyBase* property = widget.properties().find("renderer");
    ASSERT_NE(property, nullptr);
    EXPECT_TRUE(property->config_eligible());
    EXPECT_FALSE(property->serializable());
    EXPECT_TRUE(widget.persistence_fields().empty());
    EXPECT_TRUE(widget.focusable()); // opt-in survives Canvas construction

    layout::LayoutContext layout;
    widget.measure(layout, Size{4, 1});
    widget.arrange(layout, Rect{0, 0, 4, 1});
    const nlohmann::json before = widget.inspect();
    Canvas first{Size{4, 1}};
    Painter first_painter{first, Rect{0, 0, 4, 1}, PainterMode::Strict};
    widget.paint(first_painter);
    Canvas second{Size{4, 1}};
    Painter second_painter{second, Rect{0, 0, 4, 1}, PainterMode::Strict};
    widget.paint(second_painter);
    EXPECT_EQ(first, second);
    EXPECT_EQ(widget.inspect(), before);
    EXPECT_EQ(widget.inspect()["renderer_source"], "code");
}

TEST(CanvasWidget, InCodeCallbacksMayClearThemselvesDuringDelivery) {
    CanvasWidget widget(config("self-clearing"));
    auto measure_lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_measure = measure_lifetime;
    widget.set_paint_callback(
        [](Painter&, const CanvasRenderContext&) {},
        [&widget, held = measure_lifetime, weak_measure](Size) {
            widget.clear_paint_callback();
            EXPECT_FALSE(weak_measure.expired());
            EXPECT_EQ(*held, 1);
            return Size{2, 1};
        });
    measure_lifetime.reset();

    layout::LayoutContext layout;
    EXPECT_EQ(widget.measure(layout, Size{4, 2}), (Size{2, 1}));
    EXPECT_TRUE(weak_measure.expired());

    auto paint_lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_paint = paint_lifetime;
    widget.set_paint_callback(
        [&widget, held = paint_lifetime,
         weak_paint](Painter& painter, const CanvasRenderContext&) {
            widget.clear_paint_callback();
            EXPECT_FALSE(weak_paint.expired());
            EXPECT_EQ(*held, 1);
            painter.put(Point{0, 0}, "x", 1, Style{});
        });
    paint_lifetime.reset();
    widget.measure(layout, Size{2, 1});
    widget.arrange(layout, Rect{0, 0, 2, 1});
    Canvas output{Size{2, 1}};
    Painter painter{output, Rect{0, 0, 2, 1}, PainterMode::Strict};
    widget.paint(painter);
    EXPECT_EQ(output.cell(Point{0, 0}).grapheme, "x");
    EXPECT_TRUE(weak_paint.expired());
}

TEST(CanvasWidget, InCodeCallbackMetadataUsesTheSameValidationContract) {
    CanvasWidget widget(config("invalid-code"));
    CanvasRendererMetadata metadata;
    metadata.style_parts = {"bad_part"};
    EXPECT_THROW(widget.set_paint_callback(
                     [](Painter&, const CanvasRenderContext&) {}, {}, metadata),
                 WidgetError);
    EXPECT_EQ(widget.inspect()["renderer_source"], "none");

    EXPECT_THROW(widget.set_paint_callback(
                     {}, [](Size available) { return available; }),
                 std::invalid_argument);
    CanvasRendererMetadata orphan_metadata;
    orphan_metadata.accessible_name = "orphan";
    EXPECT_THROW(widget.set_paint_callback({}, {}, orphan_metadata),
                 std::invalid_argument);
    EXPECT_EQ(widget.inspect()["renderer_source"], "none");
}

TEST_F(CanvasFixture, PaintExceptionsPropagateToTheFutureErrorBoundary) {
    CanvasRendererRegistration throwing = renderer("throwing", "test");
    throwing.paint = [](Painter&, const CanvasRenderContext&) {
        throw std::runtime_error("paint failed");
    };
    ASSERT_TRUE(renderers.add(std::move(throwing)).ok);
    auto owner = std::make_unique<CanvasWidget>(config("thrower"));
    owner->set_renderer("throwing");
    CanvasWidget& widget = mount(std::move(owner));
    layout::LayoutContext layout;
    widget.measure(layout, Size{3, 2});
    widget.arrange(layout, Rect{0, 0, 3, 2});
    Canvas output{Size{3, 2}};
    Painter painter{output, Rect{0, 0, 3, 2}};
    EXPECT_THROW(widget.paint(painter), std::runtime_error);
}

} // namespace
} // namespace avui::widgets::test

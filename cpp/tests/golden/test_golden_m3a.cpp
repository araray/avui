// Golden E2E (M3a): a real Widget tree over the full pipeline — mount a
// stack with a label and a data widget in the Empty presentation state,
// commit a frame, transition to Loading, commit again. The golden
// DisplayList stream pins the Table 6.4 placeholder strings `(empty)` /
// `loading…` (AVUI-WID-007 golden determinism).
#include <gtest/gtest.h>

#include <memory>
#include <utility>
#include <vector>

#include <avui/layout/engine.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget_tree.hpp>

#include "../widget/test_widgets.hpp"
#include "golden_harness.hpp"

namespace avui::golden {
namespace {

backend::CapabilityProfile m3a_caps() {
    backend::CapabilityProfile p;
    p.color.level = ColorLevel::TrueColor;
    p.unicode.utf8 = true;
    return p;
}

TEST(GoldenM3a, WidgetTreeLifecycleAndPresentationStates) {
    Harness h({40, 4});

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "m3a-golden";
    theme.version = "1.0.0";
    theme.defaults.fg = style::ColorRef{Color::rgb(1, 2, 3), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    types.register_type("Label");
    types.register_type("ListView");
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3a_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    std::vector<std::string> log;
    WidgetTree::Config tree_config;
    tree_config.queue = &h.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &h.pipeline();
    tree_config.emitter = &h.emitter();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    auto root = std::make_unique<widget::test::TestStack>("root");
    root->add_child(std::make_unique<widget::test::TestLabel>("title", "M3A",
                                                              log));
    auto data_holder = std::make_unique<widget::test::TestData>("data", "42");
    widget::test::TestData& data = *data_holder;
    root->add_child(std::move(data_holder));
    data.set_presentation_state(PresentationState::Empty);

    Widget& root_ref = tree.mount_root(std::move(root));
    h.pipeline().set_style_engine(&styles);
    h.pipeline().set_layout_root(&root_ref, &layout);
    h.app().drain(64); // mount/show hooks

    // Frame 1: label + the exact `(empty)` placeholder.
    ASSERT_TRUE(h.render());
    tree.note_frame_committed();
    h.app().drain(64); // ready hooks

    // Frame 2: transition to Loading — the exact `loading…` marker.
    data.set_presentation_state(PresentationState::Loading);
    h.advance_ms(40);
    ASSERT_TRUE(h.render());

    // Frame 3: back to Normal content.
    data.set_presentation_state(PresentationState::Normal);
    h.advance_ms(40);
    ASSERT_TRUE(h.render());

    h.expect_golden("m3a_widget_tree");
}

} // namespace
} // namespace avui::golden

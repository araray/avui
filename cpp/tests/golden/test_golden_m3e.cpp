// Golden E2E (M3e): construct every baseline widget through the core
// registry, mount the resulting real widget tree, run layout and the full
// headless frame pipeline, and pin their representative rendering in one
// compact display-list fixture (AVUI-ARCH-003 headless display-list pin).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>

#include <avui/data/transforms.hpp>
#include <avui/layout/engine.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/agent_tool_inspector.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/agent_graph.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>

#include "golden_harness.hpp"

namespace avui::golden {
namespace {

backend::CapabilityProfile m3e_caps() {
    backend::CapabilityProfile profile;
    profile.color.level = ColorLevel::TrueColor;
    profile.unicode.utf8 = true;
    return profile;
}

std::unique_ptr<Widget> create_widget(WidgetRegistry& registry,
                                      std::string_view name, std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    std::unique_ptr<Widget> widget = registry.create(name, std::move(config));
    if (widget == nullptr) {
        throw WidgetError("missing golden widget factory: " +
                          std::string(name));
    }
    return widget;
}

TEST(GoldenM3e, BuiltinRegistryBaselineWidgetsReachHeadlessPipeline) {
    Harness harness({48, 8});

    WidgetRegistry registry;
    const RegistrationResult registered =
        widgets::register_builtin_widgets(registry);
    ASSERT_TRUE(registered.ok) << registered.diagnostic;

    auto root_owner = create_widget(registry, "stack", "baseline-root");
    auto* root = dynamic_cast<widgets::Stack*>(root_owner.get());
    ASSERT_NE(root, nullptr);
    root->set_axis(layout::Axis::Vertical);

    auto label_owner = create_widget(registry, "label", "baseline-label");
    auto* label = dynamic_cast<widgets::Label*>(label_owner.get());
    ASSERT_NE(label, nullptr);
    label->set_text("Avui baseline");
    root->add_child(std::move(label_owner));

    auto button_owner = create_widget(registry, "button", "baseline-button");
    auto* button = dynamic_cast<widgets::Button*>(button_owner.get());
    ASSERT_NE(button, nullptr);
    button->set_text("&Run");
    root->add_child(std::move(button_owner));

    auto input_owner = create_widget(registry, "text-input", "baseline-input");
    auto* input = dynamic_cast<widgets::TextInput*>(input_owner.get());
    ASSERT_NE(input, nullptr);
    input->set_value("query");
    root->add_child(std::move(input_owner));

    auto area_owner = create_widget(registry, "text-area", "baseline-area");
    auto* area = dynamic_cast<widgets::TextArea*>(area_owner.get());
    ASSERT_NE(area, nullptr);
    area->set_text("edit me");
    root->add_child(std::move(area_owner));

    auto view_owner = create_widget(registry, "text-view", "baseline-view");
    auto* view = dynamic_cast<widgets::TextView*>(view_owner.get());
    ASSERT_NE(view, nullptr);
    view->set_text("stream ready");
    root->add_child(std::move(view_owner));

    auto progress_owner =
        create_widget(registry, "progress-bar", "baseline-progress");
    auto* progress = dynamic_cast<widgets::ProgressBar*>(progress_owner.get());
    ASSERT_NE(progress, nullptr);
    progress->set_value(65.0);
    progress->set_formatter("percent");
    root->add_child(std::move(progress_owner));

    auto list_owner = create_widget(registry, "list-view", "baseline-list");
    auto* list = dynamic_cast<widgets::ListView*>(list_owner.get());
    ASSERT_NE(list, nullptr);
    ASSERT_TRUE(
        list->model().upsert({{"id", "alpha"}, {"text", "Alpha item"}}));
    root->add_child(std::move(list_owner));

    auto table_owner = create_widget(registry, "table", "baseline-table");
    auto* table = dynamic_cast<widgets::Table*>(table_owner.get());
    ASSERT_NE(table, nullptr);
    table->header_property().set(false);
    const data::MergeOutcome merged = table->model().apply_merge(
        nlohmann::json::array({{{"id", "row-1"}}}), data::MergePolicy::Replace);
    ASSERT_TRUE(merged.ok());
    ASSERT_EQ(merged.applied, 1u);
    root->add_child(std::move(table_owner));

    for (std::size_t index = 0; index < root->child_count(); ++index) {
        root->set_track(index, layout::Length::cells(1));
    }

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "m3e-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    for (const std::string& name : widgets::builtin_widget_names()) {
        types.register_type(registry.lookup(name)->type_name);
    }
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.transforms = transforms.get();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root_ref = tree.mount_root(std::move(root_owner));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root_ref, &layout);
    harness.app().drain(128);

    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);

    harness.expect_golden("m3e_baseline_widgets");
}

TEST(GoldenM3e, FlexAndGridReachHeadlessDisplayList) {
    Harness harness({20, 4});

    WidgetRegistry registry;
    const RegistrationResult registered =
        widgets::register_builtin_widgets(registry);
    ASSERT_TRUE(registered.ok) << registered.diagnostic;

    auto root_owner = create_widget(registry, "grid", "matrix");
    auto* root = dynamic_cast<widgets::Grid*>(root_owner.get());
    ASSERT_NE(root, nullptr);
    root->set_rows({layout::Length::cells(2), layout::Length::cells(2)});
    root->set_columns({layout::Length::cells(6), layout::Length::fill()});
    root->set_placement(0, layout::GridPlacement{0, 0, 1, 2});
    root->set_placement(1, layout::GridPlacement{1, 1, 1, 1});

    auto flex_owner = create_widget(registry, "flex", "row");
    auto* flex = dynamic_cast<widgets::Flex*>(flex_owner.get());
    ASSERT_NE(flex, nullptr);
    flex->set_justify(layout::FlexJustify::SpaceBetween);
    auto left = create_widget(registry, "label", "left");
    auto* left_label = dynamic_cast<widgets::Label*>(left.get());
    ASSERT_NE(left_label, nullptr);
    left_label->set_text("A");
    flex->add_child(std::move(left));
    auto right = create_widget(registry, "label", "right");
    auto* right_label = dynamic_cast<widgets::Label*>(right.get());
    ASSERT_NE(right_label, nullptr);
    right_label->set_text("B");
    flex->add_child(std::move(right));
    root->add_child(std::move(flex_owner));

    auto grid_label = create_widget(registry, "label", "grid-label");
    auto* cell_label = dynamic_cast<widgets::Label*>(grid_label.get());
    ASSERT_NE(cell_label, nullptr);
    cell_label->set_text("GRID");
    root->add_child(std::move(grid_label));

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "m5-flex-grid-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    for (const std::string& name : widgets::builtin_widget_names()) {
        types.register_type(registry.lookup(name)->type_name);
    }
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.transforms = transforms.get();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root_ref = tree.mount_root(std::move(root_owner));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root_ref, &layout);
    harness.app().drain(128);

    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m5_flex_grid_containers");
}

TEST(GoldenM3e, FrameReachesHeadlessDisplayList) {
    Harness harness({18, 5});

    WidgetRegistry registry;
    const RegistrationResult registered =
        widgets::register_builtin_widgets(registry);
    ASSERT_TRUE(registered.ok) << registered.diagnostic;

    auto root_owner = create_widget(registry, "frame", "panel");
    auto* root = dynamic_cast<widgets::Frame*>(root_owner.get());
    ASSERT_NE(root, nullptr);
    root->set_title("Status");
    root->set_footer("ready");
    root->set_padding(1);
    auto label_owner = create_widget(registry, "label", "message");
    auto* label = dynamic_cast<widgets::Label*>(label_owner.get());
    ASSERT_NE(label, nullptr);
    label->set_text("AVUI");
    root->add_child(std::move(label_owner));

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "m5-frame-golden";
    theme.version = "1.0.0";
    theme.glyph_sets.push_back(style::GlyphSet::light());
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    for (const std::string& name : widgets::builtin_widget_names()) {
        types.register_type(registry.lookup(name)->type_name);
    }
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.transforms = transforms.get();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root_ref = tree.mount_root(std::move(root_owner));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root_ref, &layout);
    harness.app().drain(128);

    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m5_frame_container");
}

TEST(GoldenM3e, TabsSwitchesTheHeadlessDisplayListAtomically) {
    Harness harness({12, 2});

    WidgetRegistry registry;
    const RegistrationResult registered =
        widgets::register_builtin_widgets(registry);
    ASSERT_TRUE(registered.ok) << registered.diagnostic;

    auto root_owner = create_widget(registry, "tabs", "pages");
    auto* root = dynamic_cast<widgets::Tabs*>(root_owner.get());
    ASSERT_NE(root, nullptr);
    auto first_owner = create_widget(registry, "label", "first-page");
    auto* first = dynamic_cast<widgets::Label*>(first_owner.get());
    ASSERT_NE(first, nullptr);
    first->set_text("FIRST");
    root->add_child(std::move(first_owner));
    auto second_owner = create_widget(registry, "label", "second-page");
    auto* second = dynamic_cast<widgets::Label*>(second_owner.get());
    ASSERT_NE(second, nullptr);
    second->set_text("SECOND");
    root->add_child(std::move(second_owner));
    root->set_active_index(1);

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "m5-tabs-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    for (const std::string& name : widgets::builtin_widget_names()) {
        types.register_type(registry.lookup(name)->type_name);
    }
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.transforms = transforms.get();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root_ref = tree.mount_root(std::move(root_owner));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root_ref, &layout);
    harness.app().drain(128);

    ASSERT_TRUE(harness.render());
    root->set_active_index(0);
    harness.advance_ms(34);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m5_tabs_view_stack");
}

TEST(GoldenM3e, SplitPaneDragPersistsInTheHeadlessDisplayList) {
    Harness harness({17, 3});

    WidgetRegistry registry;
    const RegistrationResult registered =
        widgets::register_builtin_widgets(registry);
    ASSERT_TRUE(registered.ok) << registered.diagnostic;

    auto root_owner = create_widget(registry, "split", "panes");
    auto* root = dynamic_cast<widgets::SplitPane*>(root_owner.get());
    ASSERT_NE(root, nullptr);
    root->set_minima({2, 2});
    auto left_owner = create_widget(registry, "label", "left-pane");
    auto* left = dynamic_cast<widgets::Label*>(left_owner.get());
    ASSERT_NE(left, nullptr);
    left->set_text("LEFT");
    root->add_child(std::move(left_owner));
    auto right_owner = create_widget(registry, "label", "right-pane");
    auto* right = dynamic_cast<widgets::Label*>(right_owner.get());
    ASSERT_NE(right, nullptr);
    right->set_text("RIGHT");
    root->add_child(std::move(right_owner));

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "m5-split-golden";
    theme.version = "1.0.0";
    theme.glyph_sets.push_back(style::GlyphSet::light());
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    for (const std::string& name : widgets::builtin_widget_names()) {
        types.register_type(registry.lookup(name)->type_name);
    }
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.transforms = transforms.get();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root_ref = tree.mount_root(std::move(root_owner));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root_ref, &layout);
    harness.app().drain(128);

    ASSERT_TRUE(harness.render());
    ASSERT_TRUE(root->resize_divider(0, 3));
    harness.advance_ms(34);
    ASSERT_TRUE(harness.render());
    EXPECT_EQ(root->weights(), (std::vector<std::int32_t>{11, 5}));
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m5_split_pane");
}

TEST(GoldenM3e, AgentTranscriptStatusCorpusReachesHeadlessDisplayList) {
    Harness harness({96, 12});
    WidgetConfig transcript_config;
    transcript_config.id = "agent-transcript";
    auto transcript = std::make_unique<widgets::AgentTranscript>(
        std::move(transcript_config));
    transcript->model().append_block(widgets::TranscriptRole::User, "waiting",
                                     1000,
                                     widgets::TranscriptStatus::Pending);
    transcript->model().append_block(
        widgets::TranscriptRole::Assistant, "partial", 1100,
        widgets::TranscriptStatus::Streaming);
    transcript->model().append_block(widgets::TranscriptRole::System, "ready",
                                     1200,
                                     widgets::TranscriptStatus::Complete);
    transcript->model().append_block(
        widgets::TranscriptRole::Tool, "exit 1", 1300,
        widgets::TranscriptStatus::Failed, "shell", "call-7",
        "permission denied");
    transcript->model().append_block(
        widgets::TranscriptRole::Assistant, "stopped", 1400,
        widgets::TranscriptStatus::Cancelled);
    transcript->model().append_gap(42, 43, 1500);

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "agent-transcript-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    types.register_type("AgentTranscript");
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root = tree.mount_root(std::move(transcript));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root, &layout);
    harness.app().drain(128);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m4_agent_transcript_statuses");
}

TEST(GoldenM3e, AgentToolInspectorStatusesAndDetailReachHeadlessDisplayList) {
    Harness harness({140, 18});
    WidgetConfig inspector_config;
    inspector_config.id = "agent-tool-inspector";
    auto inspector = std::make_unique<widgets::AgentToolInspector>(
        std::move(inspector_config));
    auto& model = inspector->model();
    model.begin_call("call-running", "shell", "tool.run",
                     {{"token", "hidden"}, {"path", "/workspace"}},
                     "trace-running", 0);
    model.append_stdout("call-running", "checking files");
    model.begin_call("call-ok", "search", "tool.search", {}, "trace-ok", 5);
    model.set_result("call-ok", {{"matches", 7}});
    model.finish_call("call-ok", widgets::ToolCallStatus::Succeeded, 19);
    model.begin_call("call-failed", "write", "tool.write",
                     {{"path", "/readonly"}}, "trace-failed", 20);
    model.append_stderr("call-failed", "authorization=hidden");
    model.finish_call("call-failed", widgets::ToolCallStatus::Failed, 42,
                      "permission denied");
    model.begin_call("call-cancel", "fetch", "tool.fetch", {},
                     "trace-cancel", 50);
    model.finish_call("call-cancel", widgets::ToolCallStatus::Cancelled, 51);
    inspector->set_detail_open(true);

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "agent-tool-inspector-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    types.register_type("AgentToolInspector");
    types.register_type("Table");
    types.register_type("TextView");
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    tree_config.queue = &harness.app().queue();
    tree_config.scheduler = &harness.app().scheduler();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root = tree.mount_root(std::move(inspector));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root, &layout);
    harness.app().drain(128);
    harness.advance_ms(75);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m4_agent_tool_inspector");
}

TEST(GoldenM3e, AgentDiffInlineAndSideBySideReachHeadlessDisplayList) {
    Harness harness({100, 12});
    WidgetConfig diff_config;
    diff_config.id = "agent-diff-view";
    auto diff =
        std::make_unique<widgets::AgentDiffView>(std::move(diff_config));
    ASSERT_TRUE(diff->model().load_unified(
        "--- a/src/main.cpp\n"
        "+++ b/src/main.cpp\n"
        "@@ -1,5 +1,5 @@ startup\n"
        " int main() {\n"
        "-  return old_value;\n"
        "+  return new_value;\n"
        " }\n"
        " tail\n",
        "golden-diff", "golden-trace"));
    auto* selected = diff.get();

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "agent-diff-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    for (const std::string role : {"agent-diff-inline", "agent-diff-old",
                                   "agent-diff-new"}) {
        style::ClassRule rule;
        rule.class_name = role;
        style::StylePatch added;
        added.bg = style::ColorRef{Color::rgb(15, 55, 32), std::nullopt};
        style::StylePatch removed;
        removed.bg = style::ColorRef{Color::rgb(65, 25, 30), std::nullopt};
        style::StylePatch changed;
        changed.attrs = Attrs{}.with(Attr::Underline).with(Attr::Bold);
        style::StylePatch hunk;
        hunk.fg = style::ColorRef{Color::rgb(120, 170, 255), std::nullopt};
        rule.parts.emplace_back("line-added", added);
        rule.parts.emplace_back("line-removed", removed);
        rule.parts.emplace_back("span-changed", changed);
        rule.parts.emplace_back("line-hunk-current", hunk);
        theme.class_rules.push_back(std::move(rule));
    }
    tags::TypeRegistry types;
    types.register_type("View");
    types.register_type("AgentDiffView");
    types.register_type("TextView");
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root = tree.mount_root(std::move(diff));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root, &layout);
    harness.app().drain(128);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    selected->set_mode(widgets::DiffViewMode::SideBySide);
    harness.advance_ms(34);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m4_agent_diff_view");
}

TEST(GoldenM3e, AgentTaskGraphStatesEdgesAndDetailReachHeadlessDisplayList) {
    Harness harness({108, 14});
    WidgetConfig graph_config;
    graph_config.id = "agent-graph";
    auto graph = std::make_unique<widgets::AgentGraph>(std::move(graph_config));
    auto* selected = graph.get();
    const auto add = [&graph](widgets::AgentGraphNode node) {
        std::string error;
        EXPECT_TRUE(graph->model().add_node(std::move(node), error)) << error;
    };
    widgets::AgentGraphNode coordinator;
    coordinator.task_id = "coordinator";
    coordinator.label = "Coordinate release";
    coordinator.kind = widgets::AgentGraphNodeKind::Agent;
    coordinator.state = widgets::AgentTaskState::Running;
    coordinator.origin = "session:local";
    coordinator.log_link = "transcript:coordinator";
    coordinator.started_ms = 0;
    add(std::move(coordinator));

    const auto child = [&add](std::string id, std::string label,
                              widgets::AgentTaskState state,
                              std::vector<std::string> dependencies = {}) {
        widgets::AgentGraphNode node;
        node.task_id = std::move(id);
        node.label = std::move(label);
        node.state = state;
        node.delegated_by = "coordinator";
        node.dependencies = std::move(dependencies);
        node.origin = "agent:planner";
        node.log_link = "transcript:" + node.task_id;
        node.started_ms = 20;
        node.detail = "Retained task detail with dependency and log routing.";
        if (state == widgets::AgentTaskState::WaitingApproval)
            node.approval_id = "approval:filesystem-write";
        if (state == widgets::AgentTaskState::Succeeded)
            node.finished_ms = 60;
        if (state == widgets::AgentTaskState::Failed)
            node.finished_ms = 90;
        if (state == widgets::AgentTaskState::Cancelled)
            node.finished_ms = 75;
        add(std::move(node));
    };
    child("queued", "Queue integration tests", widgets::AgentTaskState::Pending);
    child("approval", "Approve fixture update",
          widgets::AgentTaskState::WaitingApproval, {"queued"});
    child("compiled", "Compile native runtime",
          widgets::AgentTaskState::Succeeded, {"queued"});
    child("failed", "Repair Windows lane", widgets::AgentTaskState::Failed,
          {"compiled"});
    child("cancelled", "Discard obsolete probe",
          widgets::AgentTaskState::Cancelled, {"compiled"});

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "agent-graph-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(215, 225, 235), std::nullopt};
    tags::TypeRegistry types;
    for (const std::string type : {"View", "AgentGraph", "TreeView",
                                   "TextView", "AgentTaskTarget"})
        types.register_type(type);
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), m3e_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};
    commands::CommandRegistry commands{harness.emitter()};

    WidgetTree::Config tree_config;
    tree_config.queue = &harness.app().queue();
    tree_config.commands = &commands;
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    Widget& root = tree.mount_root(std::move(graph));
    harness.app().drain(128);
    commands::CommandContext context;
    context.target = selected;
    ASSERT_EQ(commands.invoke("task.branch.toggle", nlohmann::json::object(),
                              context)
                  .status,
              commands::CommandStatus::Completed);
    ASSERT_EQ(commands.invoke("task.cursor.move", {{"delta", 4}}, context)
                  .status,
              commands::CommandStatus::Completed);
    ASSERT_TRUE(selected->tree_view().scroll_rows(-100));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root, &layout);
    harness.app().drain(128);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    ASSERT_EQ(commands.invoke("task.cursor.move", {{"delta", -2}}, context)
                  .status,
              commands::CommandStatus::Completed);
    harness.advance_ms(34);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);
    harness.expect_golden("m4_agent_graph");
}

} // namespace
} // namespace avui::golden

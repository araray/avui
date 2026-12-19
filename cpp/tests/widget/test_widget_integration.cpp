// M3a integration test: a REAL Widget tree over the frame pipeline — style
// engine (stage 2), layout engine (stages 3/4), tag index, focus manager,
// and event router all operate on the tree through the unified Widget
// interfaces (TaggableNode + LayoutNode + events::Node + Paintable), and
// unmount cleans every index and relocates focus (AVUI-FOC-004).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/testing/harness.hpp>
#include <avui/testing/observe.hpp>
#include <avui/widget/widget_tree.hpp>

#include "test_widgets.hpp"

namespace avui::widget::test {
namespace {

class DerivedTagWidget final : public Widget {
  public:
    explicit DerivedTagWidget(std::string id)
        : Widget(make_config(std::move(id))),
          load_(&properties(), "load", integer_declaration()),
          unrelated_(&properties(), "unrelated", integer_declaration()) {
        register_derived_tag(
            "health:hot", tags::Provenance::Code, {"load"},
            [](const nlohmann::json& values) {
                const auto load = values.at("load").get<std::int64_t>();
                if (load == 99) {
                    throw std::runtime_error("derivation failed");
                }
                return load >= 80;
            });
    }

    Property<std::int64_t>& load() { return load_; }
    Property<std::int64_t>& unrelated() { return unrelated_; }

  private:
    static WidgetConfig make_config(std::string id) {
        WidgetConfig config;
        config.id = std::move(id);
        config.type_name = "View";
        config.style_role = "view";
        return config;
    }

    static PropertyDeclaration<std::int64_t> integer_declaration() {
        PropertyDeclaration<std::int64_t> declaration;
        declaration.initial = 0;
        return declaration;
    }

    Property<std::int64_t> load_;
    Property<std::int64_t> unrelated_;
};

struct WidgetIntegrationFixture : ::testing::Test {
    VirtualClock clock;
    backend::HeadlessBackend backend{backend::HeadlessBackend::Config{{40, 6}}};
    Application app{"itest", clock};
    render::FramePipeline pipeline{backend, clock};
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};
    tags::TagIndex tag_index;
    style::StyleEngine styles{make_theme(), make_caps()};
    EventEmitter emitter{[this] { return app.next_sequence(); }, clock,
                         "itest"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    std::vector<std::string> log;
    std::vector<Event> journaled;

    std::unique_ptr<WidgetTree> tree; // built in SetUp (needs this)

    // A second tree over the same fixture services, opted into the automatic
    // layout-root sync (Config::layout_engine — Python parity with
    // avui.widget.tree's _sync_layout_root). The fixture's own tree stays
    // manual (no engine configured), so its existing tests are unaffected.
    std::unique_ptr<WidgetTree> synced_tree;

    WidgetTree& make_synced_tree() {
        WidgetTree::Config c;
        c.queue = &app.queue();
        c.tag_index = &tag_index;
        c.style_engine = &styles;
        c.focus = &focus;
        c.pipeline = &pipeline;
        c.scheduler = &app.scheduler();
        c.router = &router;
        c.emitter = &emitter;
        c.parent_scope = &app.root_scope();
        c.address_prefix = "avui://app/itest/view/main/widget/";
        c.layout_engine = &layout;
        synced_tree = std::make_unique<WidgetTree>(std::move(c));
        return *synced_tree;
    }

    WidgetIntegrationFixture() { backend.initialize(); }

    void SetUp() override {
        WidgetTree::Config c;
        c.queue = &app.queue();
        c.tag_index = &tag_index;
        c.style_engine = &styles;
        c.focus = &focus;
        c.pipeline = &pipeline;
        c.scheduler = &app.scheduler();
        c.router = &router;
        c.emitter = &emitter;
        c.parent_scope = &app.root_scope();
        c.address_prefix = "avui://app/itest/view/main/widget/";
        tree = std::make_unique<WidgetTree>(std::move(c));

        pipeline.set_sequence_source([this] { return app.next_sequence(); });
        pipeline.set_style_engine(&styles);
        router.set_focus_manager(&focus);
        router.set_journal(
            [this](const Event& e) { journaled.push_back(e); });
    }

    static backend::CapabilityProfile make_caps() {
        backend::CapabilityProfile p;
        p.color.level = ColorLevel::TrueColor;
        p.unicode.utf8 = true;
        return p;
    }
    static style::CompiledTheme make_theme() {
        style::Theme theme;
        theme.name = "m3a";
        theme.version = "1.0.0";
        theme.defaults.fg = style::ColorRef{Color::rgb(9, 8, 7), std::nullopt};
        tags::TypeRegistry types;
        types.register_type("Label");
        types.register_type("View");
        style::ThemeCompileResult r = style::compile_theme(theme, &types);
        if (!r.ok()) {
            throw std::runtime_error("test theme failed to compile");
        }
        return std::move(*r.theme);
    }

    // Mount the canonical tree: root stack with two focusable labels.
    // Returns (root, first, second).
    std::tuple<TestStack*, TestLabel*, TestLabel*> mount_canonical() {
        auto root = std::make_unique<TestStack>("root");
        TestLabel& first = static_cast<TestLabel&>(
            root->add_child(std::make_unique<TestLabel>("first", "AAA", log,
                                                        true)));
        TestLabel& second = static_cast<TestLabel&>(
            root->add_child(std::make_unique<TestLabel>("second", "BBB", log,
                                                        true)));
        TestStack& root_ref =
            static_cast<TestStack&>(tree->mount_root(std::move(root)));
        pipeline.set_layout_root(&root_ref, &layout);
        return {&root_ref, &first, &second};
    }

    bool render() {
        const auto m = pipeline.render_frame();
        return m.has_value() && m->commit_succeeded;
    }
};

TEST_F(WidgetIntegrationFixture, EnginesOperateOnRealWidgetTree) {
    auto [root, first, second] = mount_canonical();
    app.drain(64); // lifecycle hooks

    // Mount hooks fired on the runtime queue, parent before children (the
    // TestStack root is not a RecordingWidget — only the labels log).
    EXPECT_EQ(log, (std::vector<std::string>{"create:first", "create:second",
                                             "mount:first", "mount:second",
                                             "show:first", "show:second"}));

    // ID index (file 02 §3.3.1).
    // The ID index is the O(1) lookup primitive (AVUI-PERF-003).
    EXPECT_EQ(tree->find("first"), first);
    EXPECT_EQ(tree->mounted_count(), 3u);

    // Tag index (AVUI-TAG-013): mounted subtree queryable; the style-role
    // tag matches.
    EXPECT_EQ(tag_index.mounted_count(), 3u);
    const tags::CompileResult qr = tags::compile_query("label");
    ASSERT_TRUE(qr.ok());
    EXPECT_EQ(tag_index.query(*qr.matcher).ids(),
              (std::vector<std::string>{"first", "second"}));

    // Layout engine arranged the stack (stages 3/4, AVUI-LAY-009).
    ASSERT_TRUE(render());
    EXPECT_EQ(first->arranged_rect(), (Rect{0, 0, 40, 1}));
    EXPECT_EQ(second->arranged_rect(), (Rect{0, 1, 40, 1}));

    // Paint carried the theme-resolved style (stage 2, AVUI-STY-003).
    const Canvas& committed = backend.committed_canvas();
    EXPECT_EQ(committed.cell(Point{0, 0}).grapheme, "A");
    EXPECT_EQ(committed.cell(Point{0, 1}).grapheme, "B");
    ASSERT_TRUE(committed.cell(Point{0, 0}).style.fg.has_value());
    EXPECT_EQ(*committed.cell(Point{0, 0}).style.fg, Color::rgb(9, 8, 7));

    // on_ready after the first committed frame (Table 6.1).
    tree->note_frame_committed();
    app.drain(64);
    EXPECT_EQ(std::count(log.begin(), log.end(), "ready:first"), 1);
}

TEST_F(WidgetIntegrationFixture,
       DerivedTagsTrackOnlyDeclaredDependenciesAndStayReadOnly) {
    auto widget = std::make_unique<DerivedTagWidget>("health");
    DerivedTagWidget& mounted = static_cast<DerivedTagWidget&>(
        tree->mount_root(std::move(widget)));
    const tags::Tag hot = tags::Tag::parse("health:hot");

    EXPECT_TRUE(mounted.is_derived_tag(hot));
    EXPECT_EQ(tag_index.tag_cardinality(hot.text()), 0u);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 1);
    EXPECT_FALSE(mounted.inspect()["derived_tags"][0]["active"]);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["failures"], 0);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["last_error"], "");

    EXPECT_THROW(
        mounted.register_derived_tag(
            "health:hot", tags::Provenance::Code, {"load"},
            [](const nlohmann::json&) { return false; }),
        WidgetError);
    EXPECT_THROW(
        mounted.register_derived_tag(
            "health:missing", tags::Provenance::Code, {"missing"},
            [](const nlohmann::json&) { return false; }),
        WidgetError);
    EXPECT_THROW(
        mounted.register_derived_tag(
            "health:empty", tags::Provenance::Code, {},
            [](const nlohmann::json&) { return false; }),
        WidgetError);

    const std::uint64_t initial_generation = tag_index.generation();
    EXPECT_TRUE(mounted.unrelated().set(1));
    EXPECT_FALSE(mounted.load().set(0));
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 1);
    EXPECT_EQ(tag_index.generation(), initial_generation);

    const auto failing_observer = mounted.load().add_observer(
        [](const std::int64_t&, const std::int64_t&) {
            throw std::runtime_error("downstream observer failed");
        });
    EXPECT_THROW(mounted.load().set(90), std::runtime_error);
    EXPECT_EQ(mounted.load().get(), 0);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 1);
    EXPECT_EQ(tag_index.generation(), initial_generation);
    EXPECT_TRUE(mounted.load().remove_observer(failing_observer));

    EXPECT_TRUE(mounted.load().set(90));
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 2);
    EXPECT_TRUE(mounted.inspect()["derived_tags"][0]["active"]);
    EXPECT_EQ(tag_index.tag_cardinality(hot.text()), 1u);
    const std::uint64_t active_generation = tag_index.generation();

    EXPECT_TRUE(mounted.load().set(95));
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 3);
    EXPECT_EQ(tag_index.generation(), active_generation);

    EXPECT_TRUE(mounted.load().set(99));
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 4);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["failures"], 1);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["last_error"],
              "derived-tag.derivation-failed");
    EXPECT_FALSE(mounted.inspect()["derived_tags"][0]["active"]);
    EXPECT_EQ(tag_index.tag_cardinality(hot.text()), 0u);

    EXPECT_TRUE(mounted.load().set(90));
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 5);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["failures"], 1);
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["last_error"], "");
    EXPECT_TRUE(mounted.inspect()["derived_tags"][0]["active"]);
    EXPECT_EQ(tag_index.tag_cardinality(hot.text()), 1u);

    try {
        mounted.assign_tag(hot, tags::Provenance::Plugin);
        FAIL() << "direct derived-tag assignment must be rejected";
    } catch (const tags::TagError& error) {
        EXPECT_EQ(error.reason(), tags::TagError::Reason::DerivedTagReadOnly);
    }
    try {
        (void)mounted.unassign_tag(hot, tags::Provenance::Code);
        FAIL() << "direct derived-tag removal must be rejected";
    } catch (const tags::TagError& error) {
        EXPECT_EQ(error.reason(), tags::TagError::Reason::DerivedTagReadOnly);
    }

    EXPECT_TRUE(mounted.load().set(10));
    EXPECT_EQ(mounted.inspect()["derived_tags"][0]["evaluations"], 6);
    EXPECT_FALSE(mounted.inspect()["derived_tags"][0]["active"]);
    EXPECT_EQ(tag_index.tag_cardinality(hot.text()), 0u);
}

TEST_F(WidgetIntegrationFixture, ReducedMotionPreferencePropagatesAndDetaches) {
    EXPECT_FALSE(styles.reduced_motion());
    EXPECT_FALSE(pipeline.reduced_motion());

    app.scheduler().set_reduced_motion(true);
    EXPECT_TRUE(styles.reduced_motion());
    EXPECT_TRUE(pipeline.reduced_motion());
    EXPECT_TRUE(pipeline.damage_pending());

    tree.reset();
    app.scheduler().set_reduced_motion(false);
    // The destroyed tree removed its observer; owned services are untouched.
    EXPECT_TRUE(styles.reduced_motion());
    EXPECT_TRUE(pipeline.reduced_motion());
}

TEST_F(WidgetIntegrationFixture, PropertyAssignmentRepaintsThroughRuntime) {
    auto [root, first, second] = mount_canonical();
    app.drain(64);
    ASSERT_TRUE(render());
    (void)root;
    (void)second;

    // Reactive assignment: marks PAINT invalidation; nothing draws until the
    // runtime schedules a frame (AVUI-STA-003).
    EXPECT_FALSE(pipeline.damage_pending());
    first->text().set("ZZZ");
    EXPECT_TRUE(pipeline.damage_pending()); // marked, not drawn
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 0}).grapheme, "A");

    clock.advance_ms(40); // target_fps frame interval
    ASSERT_TRUE(render());
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 0}).grapheme, "Z");
}

TEST_F(WidgetIntegrationFixture, FocusAndRoutingSeeRealTree) {
    auto [root, first, second] = mount_canonical();
    app.drain(64);
    ASSERT_TRUE(render());

    focus::ScopeConfig scope;
    scope.id = "main";
    scope.root = root;
    focus.push_scope(scope);
    ASSERT_TRUE(focus.request_focus(*second, "test"));
    EXPECT_EQ(focus.focused(), second);
    // Pseudo-state projection through the FocusManager (AVUI-FOC-001).
    EXPECT_TRUE(second->pseudo_state("focus"));
    EXPECT_TRUE(root->pseudo_state("focus-within"));
    EXPECT_FALSE(first->pseudo_state("focus"));

    // The router dispatches into the real tree (AVUI-EVT-006).
    router.set_roots({root});
    bool handler_ran = false;
    router.add_handler(*second, "input.key.pressed",
                       [&handler_ran](events::EventContext& ctx) {
                           handler_ran = true;
                           ctx.mark_handled();
                       });
    Event key = emitter.emit("input.key.pressed", {{"key", "Enter"}});
    router.dispatch(key, *second);
    EXPECT_TRUE(handler_ran);

    // Typed widget events emit through the tree's emitter (Schema 5.3).
    EXPECT_TRUE(second->emit_event("widget.error",
                                   {{"message", "integration"}}));
}

TEST_F(WidgetIntegrationFixture, UnmountCleansIndexesAndRelocatesFocus) {
    auto [root, first, second] = mount_canonical();
    app.drain(64);
    ASSERT_TRUE(render());
    tree->note_frame_committed();
    app.drain(64);

    focus::ScopeConfig scope;
    scope.id = "main";
    scope.root = root;
    focus.push_scope(scope);
    ASSERT_TRUE(focus.request_focus(*second, "test"));
    ASSERT_EQ(focus.focused(), second);

    // Unmount the focused widget: indexes clean up, focus relocates
    // (AVUI-FOC-004: next → previous → … — "first" is the previous
    // eligible), the scope cancels, and the pipeline drops the cells.
    auto owned = tree->unmount("second");
    ASSERT_TRUE(owned != nullptr);
    EXPECT_EQ(owned->lifecycle(), Lifecycle::DISPOSING);
    EXPECT_EQ(tree->find("second"), nullptr);
    EXPECT_EQ(tree->mounted_count(), 2u);
    EXPECT_EQ(tag_index.mounted_count(), 2u);
    EXPECT_EQ(focus.focused(), first); // relocated per the M2d rules

    app.drain(64); // on_unmount
    EXPECT_EQ(std::count(log.begin(), log.end(), "unmount:second"), 1);

    clock.advance_ms(40);
    ASSERT_TRUE(render());
    // The unmounted label's row no longer paints.
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 1}).grapheme, " ");
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 0}).grapheme, "A");

    // Events from an unmounted widget drop and count.
    EXPECT_FALSE(owned->emit_event("widget.error", nullptr));
    EXPECT_EQ(owned->dropped_events(), 1u);

    tree->dispose(*owned);
    EXPECT_EQ(owned->lifecycle(), Lifecycle::DISPOSED);
}

TEST_F(WidgetIntegrationFixture, HiddenSubtreeIsNotPaintedNorFocusable) {
    auto [root, first, second] = mount_canonical();
    app.drain(64);
    ASSERT_TRUE(render());

    focus::ScopeConfig scope;
    scope.id = "main";
    scope.root = root;
    focus.push_scope(scope);
    ASSERT_TRUE(focus.request_focus(*second, "test"));

    // HIDDEN participates in layout but is not painted or focusable
    // (Table 3.7); hiding the focused widget relocates focus.
    second->set_visibility(Visibility::HIDDEN);
    app.drain(64);
    EXPECT_EQ(std::count(log.begin(), log.end(), "hide:second"), 1);
    EXPECT_EQ(focus.focused(), first);

    clock.advance_ms(40);
    ASSERT_TRUE(render());
    // Layout still claims the row (HIDDEN), but nothing paints there.
    EXPECT_EQ(second->arranged_rect(), (Rect{0, 1, 40, 1}));
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 1}).grapheme, " ");

    second->set_visibility(Visibility::VISIBLE);
    app.drain(64);
    EXPECT_EQ(std::count(log.begin(), log.end(), "show:second"), 2);
}

TEST_F(WidgetIntegrationFixture, OverlayRootUsesLifecycleAndPipelineStack) {
    auto [root, first, second] = mount_canonical();
    (void)first;
    (void)second;
    app.drain(64);

    render::OverlayOptions options;
    options.modal = true;
    Widget& overlay = tree->mount_overlay_root(
        std::make_unique<TestLabel>("dialog", "OVR", log), options);
    app.drain(64);
    ASSERT_TRUE(render());
    EXPECT_EQ(pipeline.overlay_count(), 1u);
    EXPECT_EQ(tree->find("dialog"), &overlay);
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 0}).grapheme, "O");
    EXPECT_FALSE(backend.committed_canvas()
                     .cell(Point{0, 0})
                     .style.attrs.has(Attr::Dim));
    EXPECT_TRUE(backend.committed_canvas()
                    .cell(Point{4, 0})
                    .style.attrs.has(Attr::Dim));

    // WidgetTree keeps Router roots in the same order as composition: the
    // topmost overlay receives pointer input without separate application
    // wiring (AVUI-EVT-010).
    bool overlay_pressed = false;
    bool base_pressed = false;
    router.add_handler(overlay, "input.mouse.pressed",
                       [&overlay_pressed](events::EventContext&) {
                           overlay_pressed = true;
                       });
    router.add_handler(*root, "input.mouse.pressed",
                       [&base_pressed](events::EventContext&) {
                           base_pressed = true;
                       });
    router.dispatch_input(emitter.emit(
        "input.mouse.pressed",
        {{"x", 5}, {"y", 2}, {"button", "left"}, {"capture", false}}));
    EXPECT_TRUE(overlay_pressed);
    EXPECT_FALSE(base_pressed);
    router.dispatch_input(emitter.emit(
        "input.mouse.released",
        {{"x", 5}, {"y", 2}, {"button", "left"}, {"capture", false}}));

    clock.advance_ms(40);
    std::unique_ptr<Widget> owned = tree->unmount("dialog");
    ASSERT_NE(owned, nullptr);
    ASSERT_TRUE(render());
    EXPECT_EQ(pipeline.overlay_count(), 0u);
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 0}).grapheme, "A");
    EXPECT_EQ(root->child_count(), 2u);

    router.dispatch_input(emitter.emit(
        "input.mouse.pressed",
        {{"x", 5}, {"y", 2}, {"button", "left"}, {"capture", false}}));
    EXPECT_TRUE(base_pressed);

    // Destruction drops non-owning pipeline and router roots before their
    // Widget owners disappear; a later frame/input pass sees an empty view.
    base_pressed = false;
    tree.reset();
    clock.advance_ms(40);
    ASSERT_TRUE(render());
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 0}), Cell::blank());
    router.dispatch_input(emitter.emit(
        "input.mouse.pressed",
        {{"x", 5}, {"y", 2}, {"button", "left"}, {"capture", false}}));
    EXPECT_FALSE(base_pressed);
}

TEST_F(WidgetIntegrationFixture, TreeSyncsPipelineLayoutRootWithoutManualWiring) {
    WidgetTree& sync_tree = make_synced_tree();
    auto root = std::make_unique<TestStack>("sync-root");
    TestLabel& one = static_cast<TestLabel&>(
        root->add_child(std::make_unique<TestLabel>("one", "AAA", log)));
    (void)static_cast<TestStack&>(sync_tree.mount_root(std::move(root)));
    app.drain(64); // lifecycle hooks

    // No manual set_layout_root anywhere: the mount-time sync already
    // pointed the pipeline at the first base root with the fixture's
    // engine, so the frame ran the LayoutEngine settle loop (AVUI-LAY-009).
    ASSERT_TRUE(render());
    ASSERT_TRUE(pipeline.last_metrics().has_value());
    EXPECT_GT(pipeline.last_metrics()->layout_passes, 0u);
    EXPECT_EQ(one.arranged_rect(), (Rect{0, 0, 40, 1}));

    // Unmounting the last base root: the sync clears the pipeline's layout
    // root and the next frame takes the legacy no-engine path.
    auto owned = sync_tree.unmount("sync-root");
    app.drain(64); // on_unmount
    clock.advance_ms(40);
    ASSERT_TRUE(render());
    ASSERT_TRUE(pipeline.last_metrics().has_value());
    EXPECT_EQ(pipeline.last_metrics()->layout_passes, 0u);

    // A fresh mount restores the engine path with no manual wiring.
    auto fresh = std::make_unique<TestStack>("fresh-root");
    TestLabel& two = static_cast<TestLabel&>(
        fresh->add_child(std::make_unique<TestLabel>("two", "BBB", log)));
    (void)static_cast<TestStack&>(sync_tree.mount_root(std::move(fresh)));
    app.drain(64);
    clock.advance_ms(40);
    ASSERT_TRUE(render());
    ASSERT_TRUE(pipeline.last_metrics().has_value());
    EXPECT_GT(pipeline.last_metrics()->layout_passes, 0u);
    EXPECT_EQ(two.arranged_rect(), (Rect{0, 0, 40, 1}));
}

TEST_F(WidgetIntegrationFixture, TreeLayoutSyncFollowsFirstBaseRootAcrossUnmount) {
    WidgetTree& sync_tree = make_synced_tree();
    auto a = std::make_unique<TestStack>("root-a");
    TestLabel& a1 = static_cast<TestLabel&>(
        a->add_child(std::make_unique<TestLabel>("a1", "AAA", log)));
    TestLabel& a2 = static_cast<TestLabel&>(
        a->add_child(std::make_unique<TestLabel>("a2", "BBB", log)));
    (void)static_cast<TestStack&>(sync_tree.mount_root(std::move(a)));
    auto b = std::make_unique<TestStack>("root-b");
    TestLabel& b1 = static_cast<TestLabel&>(
        b->add_child(std::make_unique<TestLabel>("b1", "CCC", log)));
    (void)static_cast<TestStack&>(sync_tree.mount_root(std::move(b)));
    app.drain(64);

    // The sync pointed the pipeline's layout root at the FIRST base root
    // only. root-b is not under that root, so it rides the legacy
    // full-viewport path the Python pipeline also gives non-layout-root
    // entries (render/pipeline.py measures+arranges every entry whose
    // layout node is not the layout root) — b1 IS arranged, just not by
    // the settle engine.
    ASSERT_TRUE(render());
    EXPECT_EQ(a1.arranged_rect(), (Rect{0, 0, 40, 1}));
    EXPECT_EQ(a2.arranged_rect(), (Rect{0, 1, 40, 1}));
    EXPECT_EQ(b1.arranged_rect(), (Rect{0, 0, 40, 1}));

    // Unmounting the arranged root: the pipeline drops it, and the sync
    // re-points the layout root at the next base root — the focus_timer
    // view swap without its manual set_layout_root.
    auto owned = sync_tree.unmount("root-a");
    app.drain(64); // on_unmount for the subtree
    clock.advance_ms(40);
    ASSERT_TRUE(render());
    ASSERT_TRUE(pipeline.last_metrics().has_value());
    EXPECT_GT(pipeline.last_metrics()->layout_passes, 0u);
    EXPECT_EQ(b1.arranged_rect(), (Rect{0, 0, 40, 1}));
}

TEST_F(WidgetIntegrationFixture, MarkInvalidatedIsPublicWriterSurface) {
    auto [root, first, second] = mount_canonical();
    app.drain(64);
    ASSERT_TRUE(render());
    (void)root;
    (void)second;
    EXPECT_FALSE(pipeline.damage_pending());

    // mark_invalidated is public (Python parity: avui.widget.Widget.
    // mark_invalidated): this call from outside avui only compiles because
    // the declaration left the `protected` section.
    first->mark_invalidated(InvalidationClass::Paint);
    EXPECT_TRUE(pipeline.damage_pending()); // marked, not drawn
    EXPECT_EQ(backend.committed_canvas().cell(Point{0, 0}).grapheme, "A");
}

TEST_F(WidgetIntegrationFixture, HarnessSessionAccessorFeedsTheEventTap) {
    auto root = std::make_unique<TestStack>("harness-root");
    TestLabel& echo = static_cast<TestLabel&>(
        root->add_child(std::make_unique<TestLabel>("echo", "", log, true)));
    avui::testing::HeadlessHarness harness(std::move(root));
    harness.start();
    harness.settle(); // startup events drain before the tap opens
    ASSERT_TRUE(harness.focus().request_focus(echo, "test"));

    int count = 0;
    harness.router().add_handler(
        echo, "input.text",
        [&count, &echo](events::EventContext&) {
            ++count;
            echo.text().set("counted " + std::to_string(count));
        },
        /*capture=*/false);

    // The public session() accessor feeds the event tap (AVUI-TEST-044):
    // observation wraps the harness's delivered-event handler while the
    // harness keeps behaving exactly as before.
    avui::testing::EventTap tap =
        avui::testing::observe_events(harness.session());
    harness.inject_text("hi");
    harness.settle();
    ASSERT_EQ(tap.events().size(), 1u);
    EXPECT_STREQ(tap.events().front().at("type").get<std::string>().c_str(),
                 "input.text");
    EXPECT_EQ(echo.text().get(), "counted 1"); // forwarded, behavior unchanged

    // close() restores the harness's own handler; the closed tap captures
    // nothing but keeps the records it took.
    tap.close();
    EXPECT_FALSE(tap.open());
    harness.inject_text("yo");
    harness.settle();
    ASSERT_EQ(tap.events().size(), 1u);
    EXPECT_EQ(echo.text().get(), "counted 2"); // handler restored
}

} // namespace
} // namespace avui::widget::test

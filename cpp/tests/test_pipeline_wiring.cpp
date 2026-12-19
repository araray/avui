// Pipeline engine wiring tests (M2d): StyleEngine in stage 2
// (AVUI-STY-003) and LayoutEngine in stages 3/4 (AVUI-LAY-009), replacing
// the legacy per-node full-viewport path when a layout root is attached.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>

namespace avui::render::test {
namespace {

// Combined mock node: Paintable + layout::LayoutNode + tags::TaggableNode —
// the M2d wiring shape the M3 Widget will adopt directly.
class WiredLabel : public Paintable,
                   public layout::LayoutNode,
                   public tags::TaggableNode {
  public:
    WiredLabel(std::string id, std::string text, style::StyleEngine* styles)
        : id_(std::move(id)), text_(std::move(text)), styles_(styles) {}

    void set_text(std::string t) { text_ = std::move(t); }
    void set_marquee_overflow(bool enabled) { marquee_overflow_ = enabled; }

    // Paintable
    Size measure(Size available) override {
        const auto w = static_cast<std::int32_t>(text_.size());
        return Size{w < available.width ? w : available.width, 1};
    }
    void arrange(Rect final_rect) override { frame_ = final_rect; }
    void paint(Painter& painter) const override {
        // Nodes pull their resolved style from the engine (stage 2 fills the
        // cache; lazy resolve here covers non-mounted tree members, M3 owns
        // the full-tree walk).
        const Style& s =
            styles_ != nullptr ? styles_->resolve(*this) : fallback_;
        painter.write_text(frame_.origin, text_, s);
    }
    tags::TaggableNode* taggable_node() override { return this; }
    layout::LayoutNode* layout_node() override { return this; }

    // layout::LayoutNode
    std::string_view id() const override { return id_; }
    Visibility visibility() const override { return Visibility::VISIBLE; }
    Size measure(layout::LayoutContext&, Size available) override {
        if (marquee_overflow_) {
            measured_ = Size{available.width + 5, 1};
            return measured_;
        }
        measured_ = measure(available);
        return measured_;
    }
    void arrange(layout::LayoutContext&, Rect frame) override {
        frame_ = frame;
    }
    Size measured_size() const override { return measured_; }
    Rect arranged_rect() const override { return frame_; }
    std::size_t child_count() const override { return 0; }
    layout::LayoutNode* child(std::size_t) override { return nullptr; }
    layout::OverflowPolicy overflow_policy(layout::Axis axis) const override {
        return marquee_overflow_ && axis == layout::Axis::Horizontal
                   ? layout::OverflowPolicy::Marquee
                   : layout::OverflowPolicy::Clip;
    }

    // tags::TaggableNode
    std::string_view type_name() const override { return "Label"; }
    const std::vector<tags::TagAssignment>& tag_assignments() const override {
        return tags_;
    }
    bool pseudo_state(std::string_view) const override { return false; }
    const tags::TaggableNode* parent() const override { return nullptr; }
    const tags::TaggableNode* child(std::size_t) const override {
        return nullptr;
    }

  private:
    std::string id_;
    std::string text_;
    style::StyleEngine* styles_;
    Style fallback_{};
    Rect frame_{};
    Size measured_{};
    std::vector<tags::TagAssignment> tags_;
    bool marquee_overflow_ = false;
};

// Container: Paintable + LayoutNode with the StackLayout policy; paint walks
// the label children (the pipeline paints mounted roots only in M2d).
class WiredStack : public Paintable, public layout::LayoutNode {
  public:
    explicit WiredStack(std::string id) : id_(std::move(id)) {}

    WiredLabel& add_label(std::string id, std::string text,
                          style::StyleEngine* styles) {
        children_.push_back(std::make_unique<WiredLabel>(
            std::move(id), std::move(text), styles));
        return static_cast<WiredLabel&>(*children_.back());
    }

    // Paintable
    Size measure(Size available) override { return available; }
    void arrange(Rect) override {}
    void paint(Painter& painter) const override {
        for (const auto& c : children_) {
            c->paint(painter);
        }
    }
    layout::LayoutNode* layout_node() override { return this; }

    // layout::LayoutNode (vertical stack, one row per child)
    std::string_view id() const override { return id_; }
    Visibility visibility() const override { return Visibility::VISIBLE; }
    Size measure(layout::LayoutContext& ctx, Size available) override {
        measured_ = stack_.measure(ctx, *this, available);
        return measured_;
    }
    void arrange(layout::LayoutContext& ctx, Rect frame) override {
        frame_ = frame;
        stack_.arrange(ctx, *this, frame);
    }
    Size measured_size() const override { return measured_; }
    Rect arranged_rect() const override { return frame_; }
    std::size_t child_count() const override { return children_.size(); }
    layout::LayoutNode* child(std::size_t i) override {
        return children_[i].get();
    }

  private:
    std::string id_;
    layout::StackLayout stack_{};
    std::vector<std::unique_ptr<WiredLabel>> children_;
    Rect frame_{};
    Size measured_{};
};

struct WiringFixture : ::testing::Test {
    VirtualClock clock;
    backend::HeadlessBackend backend{backend::HeadlessBackend::Config{{20, 6}}};
    FramePipeline pipeline{backend, clock};
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    tags::TypeRegistry types;
    style::StyleEngine styles{make_theme(), make_caps()};

    WiringFixture() { backend.initialize(); }

    static backend::CapabilityProfile make_caps() {
        backend::CapabilityProfile p;
        p.color.level = ColorLevel::TrueColor;
        p.unicode.utf8 = true;
        return p;
    }
    static style::CompiledTheme make_theme() {
        style::Theme theme;
        theme.name = "wiring";
        theme.version = "1.0.0";
        theme.defaults.fg = style::ColorRef{Color::rgb(1, 2, 3), std::nullopt};
        tags::TypeRegistry types;
        types.register_type("Label");
        style::ThemeCompileResult r = style::compile_theme(theme, &types);
        if (!r.ok()) {
            throw std::runtime_error("test theme failed to compile");
        }
        return std::move(*r.theme);
    }
};

TEST_F(WiringFixture, StyleAndLayoutFlowEndToEnd) {
    auto root_owner = std::make_unique<WiredStack>("root");
    WiredStack& root = *root_owner;
    WiredLabel& top = root.add_label("top", "hello", &styles);
    WiredLabel& bottom = root.add_label("bottom", "world", &styles);

    pipeline.set_style_engine(&styles);
    pipeline.set_layout_root(&root, &layout);
    pipeline.mount("root", std::move(root_owner));
    pipeline.invalidate_all();

    const auto metrics = pipeline.render_frame();
    ASSERT_TRUE(metrics.has_value());
    EXPECT_TRUE(metrics->commit_succeeded);
    EXPECT_GE(metrics->layout_passes, 1u);
    ASSERT_FALSE(pipeline.layout_recorder().records().empty());
    EXPECT_EQ(pipeline.layout_recorder().records().front().node_id, "root");
    EXPECT_FALSE(metrics->layout_oscillated);

    // Layout arranged the stack children: one row each, top to bottom
    // (StackLayout vertical, auto tracks, AVUI-LAY-003).
    EXPECT_EQ(top.arranged_rect(), (Rect{0, 0, 20, 1}));
    EXPECT_EQ(bottom.arranged_rect(), (Rect{0, 1, 20, 1}));

    // Committed canvas carries the themed style (stage 2, AVUI-STY-003) and
    // the arranged positions (stages 3/4).
    const Canvas& committed = backend.committed_canvas();
    EXPECT_EQ(committed.cell(Point{0, 0}).grapheme, "h");
    EXPECT_EQ(committed.cell(Point{0, 1}).grapheme, "w");
    const Style& painted = committed.cell(Point{0, 0}).style;
    ASSERT_TRUE(painted.fg.has_value());
    EXPECT_EQ(*painted.fg, Color::rgb(1, 2, 3));

    // The style engine cache served the labels (stage 2 + paint-time pulls).
    EXPECT_GT(styles.stats().misses + styles.stats().hits, 0u);
}

TEST_F(WiringFixture, LegacyPathUnchangedWithoutWiring) {
    // No engines wired: the M1b per-node path still applies (compat).
    auto root = std::make_unique<WiredStack>("root");
    root->add_label("top", "hello", nullptr);
    pipeline.mount("root", std::move(root));
    pipeline.invalidate_all();
    const auto metrics = pipeline.render_frame();
    ASSERT_TRUE(metrics.has_value());
    EXPECT_TRUE(metrics->commit_succeeded);
    EXPECT_EQ(metrics->layout_passes, 0u); // legacy path ran instead
}

TEST_F(WiringFixture, ReducedMotionFlowsIntoLayoutContext_TXT007) {
    auto root_owner =
        std::make_unique<WiredLabel>("motion", "marquee", nullptr);
    WiredLabel& root = *root_owner;
    root.set_marquee_overflow(true);
    pipeline.set_layout_root(&root, &layout);
    pipeline.mount("motion", std::move(root_owner));

    ASSERT_TRUE(pipeline.render_frame().has_value());
    ASSERT_EQ(pipeline.layout_recorder().records().size(), 1u);
    EXPECT_FALSE(
        pipeline.layout_recorder().records().front().overflow.marquee_static);

    pipeline.set_reduced_motion(true);
    EXPECT_TRUE(pipeline.reduced_motion());
    EXPECT_TRUE(pipeline.damage_pending());
    clock.advance_ms(34);
    ASSERT_TRUE(pipeline.render_frame().has_value());
    const auto& overflow =
        pipeline.layout_recorder().records().front().overflow;
    EXPECT_TRUE(overflow.marquee_static);
    EXPECT_TRUE(overflow.ellipsis_x);
}

TEST_F(WiringFixture, SetLayoutRootRejectsUnpairedArguments) {
    auto root_owner = std::make_unique<WiredLabel>("root", "text", nullptr);
    WiredLabel& root = *root_owner;
    pipeline.set_layout_root(&root, &layout);
    pipeline.mount("root", std::move(root_owner));
    ASSERT_TRUE(pipeline.render_frame().has_value());
    ASSERT_FALSE(pipeline.damage_pending());

    // One-null-one-not is rejected before any state changes.
    EXPECT_THROW(pipeline.set_layout_root(&root, nullptr),
                 std::invalid_argument);
    EXPECT_THROW(pipeline.set_layout_root(nullptr, &layout),
                 std::invalid_argument);
    EXPECT_EQ(pipeline.layout_root(), &root);
    EXPECT_EQ(pipeline.layout_engine(), &layout);
    EXPECT_FALSE(pipeline.damage_pending());

    // Detach is the one paired-null form.
    pipeline.set_layout_root(nullptr, nullptr);
    EXPECT_EQ(pipeline.layout_root(), nullptr);
    EXPECT_EQ(pipeline.layout_engine(), nullptr);

    // The matcher validates its expected pair with the same rule.
    EXPECT_THROW(pipeline.replace_layout_root_if(&root, nullptr, nullptr,
                                                 nullptr),
                 std::invalid_argument);
    EXPECT_THROW(pipeline.replace_layout_root_if(nullptr, &layout, &root,
                                                 &layout),
                 std::invalid_argument);
}

TEST_F(WiringFixture, SetLayoutRootSamePairIsNoOp) {
    auto root_owner = std::make_unique<WiredLabel>("root", "text", nullptr);
    WiredLabel& root = *root_owner;
    pipeline.set_layout_root(&root, &layout);
    pipeline.mount("root", std::move(root_owner));
    ASSERT_TRUE(pipeline.render_frame().has_value());
    ASSERT_FALSE(pipeline.damage_pending());
    ASSERT_EQ(pipeline.layout_recorder().records().size(), 1u);

    // Re-asserting the attached pair touches nothing: no fresh damage, the
    // frame's inspection record survives, and the pipeline stays idle.
    pipeline.set_layout_root(&root, &layout);
    EXPECT_EQ(pipeline.layout_root(), &root);
    EXPECT_EQ(pipeline.layout_engine(), &layout);
    EXPECT_FALSE(pipeline.damage_pending());
    ASSERT_EQ(pipeline.layout_recorder().records().size(), 1u);

    clock.advance_ms(34);
    EXPECT_FALSE(pipeline.render_frame().has_value());
}

TEST_F(WiringFixture, FreshAttachResetsSettleStateAndPromotesFullDamage) {
    auto first_owner = std::make_unique<WiredLabel>("first", "one", nullptr);
    WiredLabel& first = *first_owner;
    auto second_owner = std::make_unique<WiredLabel>("second", "two", nullptr);
    WiredLabel& second = *second_owner;

    pipeline.set_layout_root(&first, &layout);
    pipeline.mount("first", std::move(first_owner));
    ASSERT_TRUE(pipeline.render_frame().has_value());
    ASSERT_FALSE(pipeline.damage_pending());
    ASSERT_EQ(pipeline.layout_recorder().records().size(), 1u);
    EXPECT_EQ(pipeline.layout_recorder().records().front().node_id, "first");
    EXPECT_EQ(pipeline.layout_recorder().records().front().cause,
              layout::InvalidationCause::Initial);

    // Wiring a different pair resets the settle bookkeeping and promotes a
    // full frame: the swapped tree must measure/arrange/paint from scratch.
    clock.advance_ms(34);
    pipeline.set_layout_root(&second, &layout);
    EXPECT_EQ(pipeline.layout_root(), &second);
    EXPECT_EQ(pipeline.layout_engine(), &layout);
    EXPECT_TRUE(pipeline.damage_pending());
    EXPECT_TRUE(pipeline.layout_recorder().records().empty());

    ASSERT_TRUE(pipeline.render_frame().has_value());
    ASSERT_EQ(pipeline.layout_recorder().records().size(), 1u);
    EXPECT_EQ(pipeline.layout_recorder().records().front().node_id, "second");
    // ran-once was reset: the swapped frame re-runs layout with the Initial
    // cause instead of ContentChange.
    EXPECT_EQ(pipeline.layout_recorder().records().front().cause,
              layout::InvalidationCause::Initial);
}

TEST_F(WiringFixture, ReplaceLayoutRootIfSwapsOnlyMatchingPair) {
    auto first_owner = std::make_unique<WiredLabel>("first", "one", nullptr);
    WiredLabel& first = *first_owner;
    auto second_owner = std::make_unique<WiredLabel>("second", "two", nullptr);
    WiredLabel& second = *second_owner;

    pipeline.set_layout_root(&first, &layout);
    pipeline.mount("first", std::move(first_owner));
    ASSERT_TRUE(pipeline.render_frame().has_value());
    ASSERT_FALSE(pipeline.damage_pending());
    ASSERT_EQ(pipeline.layout_recorder().records().size(), 1u);

    // Expected pair does not match the attached one: no swap, no reset.
    EXPECT_FALSE(pipeline.replace_layout_root_if(&second, &layout, &second,
                                                 &layout));
    EXPECT_EQ(pipeline.layout_root(), &first);
    EXPECT_FALSE(pipeline.damage_pending());
    ASSERT_EQ(pipeline.layout_recorder().records().size(), 1u);

    // Matching expected pair: the swap goes through set_layout_root, so it
    // promotes full damage for the replacement tree.
    clock.advance_ms(34);
    EXPECT_TRUE(pipeline.replace_layout_root_if(&first, &layout, &second,
                                                &layout));
    EXPECT_EQ(pipeline.layout_root(), &second);
    EXPECT_EQ(pipeline.layout_engine(), &layout);
    EXPECT_TRUE(pipeline.damage_pending());
    EXPECT_TRUE(pipeline.layout_recorder().records().empty());
    ASSERT_TRUE(pipeline.render_frame().has_value());

    // A matcher hit whose replacement equals the current pair is a no-op
    // swap that still reports success.
    EXPECT_FALSE(pipeline.damage_pending());
    EXPECT_TRUE(pipeline.replace_layout_root_if(&second, &layout, &second,
                                                 &layout));
    EXPECT_FALSE(pipeline.damage_pending());
}

} // namespace
} // namespace avui::render::test

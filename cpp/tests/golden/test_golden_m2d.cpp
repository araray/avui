// Golden end-to-end scenarios for the M2d wiring (§5.6): raw bytes flow
// through InputNormalizer → Router (keymap/commands/focus) → FocusManager →
// the StyleEngine/LayoutEngine-wired pipeline, and the committed DisplayList
// stream is compared byte-for-byte against committed goldens.
//
// Coverage: AVUI-FOC-003/006 (traversal + ordered focus events), AVUI-FOC-007
// (non-color focus indication — brackets in the golden cells), AVUI-EVT-006
// (routing), AVUI-EVT-012 (keyboard/pointer activation convergence on the
// same semantic command), AVUI-CMD-001 (command dispatch), AVUI-STY-003 /
// AVUI-LAY-009 (engine wiring stages).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/commands/keymap.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/input/keys.hpp>
#include <avui/input/normalizer.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/engine.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>

#include "golden_harness.hpp"

namespace {

using namespace avui;
using avui::golden::Harness;

// One class implementing the full M2d wiring surface the M3 Widget will
// adopt: Paintable + LayoutNode + TaggableNode + events::Node.
class E2eWidget : public render::Paintable,
                  public layout::LayoutNode,
                  public tags::TaggableNode,
                  public events::Node {
  public:
    E2eWidget(std::string id, std::string type, std::string text = "",
              bool focusable = false)
        : id_(std::move(id)),
          type_(std::move(type)),
          text_(std::move(text)),
          focusable_(focusable) {}

    E2eWidget& add_child(std::unique_ptr<E2eWidget> child) {
        child->parent_ = this;
        children_.push_back(std::move(child));
        return *children_.back();
    }
    E2eWidget* find(std::string_view id) {
        if (id_ == id) {
            return this;
        }
        for (auto& c : children_) {
            if (E2eWidget* hit = c->find(id)) {
                return hit;
            }
        }
        return nullptr;
    }
    void set_text(std::string text) { text_ = std::move(text); }
    void set_focus_manager(const focus::FocusManager* fm) { fm_ = fm; }
    void set_style_engine(style::StyleEngine* styles) { styles_ = styles; }
    void set_activation_command(std::string cmd) {
        activation_ = std::move(cmd);
    }

    // --- Paintable ---
    Size measure(Size available) override {
        const auto w = static_cast<std::int32_t>(painted_text().size());
        return Size{w < available.width ? w : available.width, 1};
    }
    void arrange(Rect) override {} // geometry arrives via LayoutEngine
    void paint(Painter& painter) const override {
        if (children_.empty()) {
            // Stage-2 style resolution (AVUI-STY-003): pull the resolved
            // style from the engine so the golden cells carry the theme.
            const Style s =
                styles_ != nullptr ? styles_->resolve(*this) : Style{};
            painter.write_text(frame_.origin, painted_text(), s);
        }
        for (const auto& c : children_) {
            c->paint(painter);
        }
    }
    tags::TaggableNode* taggable_node() override { return this; }
    layout::LayoutNode* layout_node() override { return this; }

    // --- layout::LayoutNode (vertical stack; leaves are one text row) ---
    std::string_view id() const override { return id_; }
    Visibility visibility() const override { return Visibility::VISIBLE; }
    Size measure(layout::LayoutContext& ctx, Size available) override {
        if (children_.empty()) {
            measured_ = measure(available);
        } else {
            measured_ = stack_.measure(ctx, *this, available);
        }
        return measured_;
    }
    void arrange(layout::LayoutContext& ctx, Rect frame) override {
        frame_ = frame;
        if (!children_.empty()) {
            stack_.arrange(ctx, *this, frame);
        }
    }
    Size measured_size() const override { return measured_; }
    Rect arranged_rect() const override { return frame_; }
    std::size_t child_count() const override { return children_.size(); }
    layout::LayoutNode* child(std::size_t i) override {
        return children_[i].get();
    }

    // --- tags::TaggableNode ---
    std::string_view type_name() const override { return type_; }
    const std::vector<tags::TagAssignment>& tag_assignments() const override {
        return tags_;
    }
    bool pseudo_state(std::string_view) const override { return false; }
    const tags::TaggableNode* parent() const override { return parent_; }
    const tags::TaggableNode* child(std::size_t i) const override {
        return children_[i].get();
    }

    // --- events::Node ---
    const events::Node* parent_node() const override { return parent_; }
    const events::Node* child_node(std::size_t i) const override {
        return children_[i].get();
    }
    bool mounted() const override { return true; }
    Enablement enablement() const override { return Enablement::ENABLED; }
    Availability availability() const override {
        return Availability::AVAILABLE;
    }
    bool focusable() const override { return focusable_; }
    Rect frame_rect() const override { return frame_; }
    std::string address() const override {
        return "avui://app/golden/view/main/widget/" + id_;
    }
    std::string_view activation_command() const override { return activation_; }

  private:
    // AVUI-FOC-007: focus is shown by a non-color means (brackets), readable
    // directly from the golden cells on any terminal.
    std::string painted_text() const {
        const bool focused =
            fm_ != nullptr && fm_->focus_state(*this) == Focus::FOCUSED;
        return focused ? "[" + text_ + "]" : text_;
    }

    std::string id_;
    std::string type_;
    std::string text_;
    bool focusable_ = false;
    std::string activation_;
    E2eWidget* parent_ = nullptr;
    std::vector<std::unique_ptr<E2eWidget>> children_;
    layout::StackLayout stack_{};
    const focus::FocusManager* fm_ = nullptr;
    style::StyleEngine* styles_ = nullptr;
    Rect frame_{};
    Size measured_{};
    std::vector<tags::TagAssignment> tags_;
};

// Owns the M2d service stack over the golden Harness.
struct M2dStack {
    Harness h{Size{24, 6}};
    tags::TypeRegistry types;
    style::StyleEngine styles;
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};
    focus::FocusManager fm;
    commands::CommandRegistry commands;
    events::Router router;
    input::InputNormalizer norm;
    int activations = 0;

    static backend::CapabilityProfile make_caps() {
        backend::CapabilityProfile p;
        p.color.level = ColorLevel::TrueColor;
        p.unicode.utf8 = true;
        return p;
    }
    static style::CompiledTheme make_theme() {
        style::Theme theme;
        theme.name = "golden-m2d";
        theme.version = "1.0.0";
        theme.defaults.fg = style::ColorRef{Color::rgb(1, 2, 3), std::nullopt};
        tags::TypeRegistry types;
        types.register_type("View");
        types.register_type("Button");
        types.register_type("Label");
        style::ThemeCompileResult r = style::compile_theme(theme, &types);
        if (!r.ok()) {
            throw std::runtime_error("golden theme failed to compile");
        }
        return std::move(*r.theme);
    }
    EventEmitter make_emitter(const std::string& source) {
        return EventEmitter([this] { return h.app().next_sequence(); },
                            h.clock(), source);
    }

    M2dStack()
        : styles(make_theme(), make_caps()),
          fm(make_emitter("focus-manager")),
          commands(make_emitter("command-router")),
          router(make_emitter("event-router"), commands),
          norm(h.clock(), make_emitter("input"), {}) {
        types.register_type("View");
        types.register_type("Button");
        types.register_type("Label");

        fm.set_delivery([](const Event&, const events::Node*) { return true; });
        router.set_focus_manager(&fm);

        // Application keymap (Table 5.10): Tab/Shift+Tab traversal.
        router.keymap().add_binding(commands::KeyBinding{
            commands::KeymapLayer::Application, input::parse_key_chord("Tab"),
            "", "focus.next", nullptr, nullptr, "golden"});
        router.keymap().add_binding(
            commands::KeyBinding{commands::KeymapLayer::Application,
                                 input::parse_key_chord("Shift+Tab"), "",
                                 "focus.previous", nullptr, nullptr, "golden"});

        commands.register_command("focus.next", "Focus next");
        commands.register_command("focus.previous", "Focus previous");
        commands.register_command("demo.activate", "Activate");
        commands.add_handler("focus.next", commands::HandlerTier::Application,
                             "", nullptr,
                             [this](const commands::CommandContext&) {
                                 fm.focus_next();
                                 return commands::CommandResult::completed();
                             });
        commands.add_handler("focus.previous",
                             commands::HandlerTier::Application, "", nullptr,
                             [this](const commands::CommandContext&) {
                                 fm.focus_previous();
                                 return commands::CommandResult::completed();
                             });
    }

    // Builds the scripted tree: ok / cancel buttons over a status label.
    E2eWidget& build_tree() {
        auto root = std::make_unique<E2eWidget>("root", "View");
        root_ = root.get();
        auto& ok = root->add_child(
            std::make_unique<E2eWidget>("ok", "Button", "ok", true));
        ok.set_activation_command("demo.activate");
        auto& cancel = root->add_child(
            std::make_unique<E2eWidget>("cancel", "Button", "cancel", true));
        cancel.set_activation_command("demo.activate");
        root->add_child(std::make_unique<E2eWidget>("status", "Label", "idle"));
        root->find("status")->set_focus_manager(&fm);
        ok.set_focus_manager(&fm);
        cancel.set_focus_manager(&fm);
        ok.set_style_engine(&styles);
        cancel.set_style_engine(&styles);
        root->find("status")->set_style_engine(&styles);

        commands.add_handler(
            "demo.activate", commands::HandlerTier::Application, "", nullptr,
            [this](const commands::CommandContext& ctx) {
                ++activations;
                root_->find("status")->set_text(
                    "pressed:" + std::string(ctx.target != nullptr
                                                 ? ctx.target->id()
                                                 : "?"));
                h.pipeline().invalidate_all();
                return commands::CommandResult::completed();
            });

        h.pipeline().set_style_engine(&styles);
        h.pipeline().set_layout_root(root_, &layout);
        h.mount("root", std::move(root));
        router.set_roots({root_});
        fm.push_scope(focus::ScopeConfig{"main", root_});
        h.pipeline().invalidate_all();
        return *root_;
    }

    // Bytes → normalized events → routed input; then commit one frame.
    void feed_and_render(std::string_view bytes) {
        for (const Event& e : norm.feed(bytes).events) {
            router.dispatch_input(e);
        }
        h.pipeline().invalidate_all();
        h.advance_ms(50);
        ASSERT_TRUE(h.render());
    }

    E2eWidget* root_ = nullptr;
};

// Keyboard path: Tab moves focus (bracket indication moves), Enter fires the
// focused button's activation command, which updates the status label.
TEST(GoldenM2d, FocusTraversalAndKeyboardActivation) {
    M2dStack s;
    s.build_tree();
    ASSERT_TRUE(s.h.render()); // frame 1: [ok]

    s.feed_and_render("\t"); // frame 2: [cancel]
    EXPECT_EQ(s.fm.focused()->id(), "cancel");

    s.feed_and_render("\r"); // frame 3: pressed:cancel
    EXPECT_EQ(s.activations, 1);

    ASSERT_EQ(s.h.frames().size(), 3u);
    s.h.expect_golden("m2d_focus_activation");
}

// Pointer path: SGR-1006 press focuses and captures; release on the same
// widget activates exactly once (AVUI-EVT-011/012) — the same command the
// keyboard path uses.
TEST(GoldenM2d, MouseClickActivationConverges) {
    M2dStack s;
    s.build_tree();
    ASSERT_TRUE(s.h.render()); // frame 1: [ok]

    // Press at (0,1) — the "cancel" row (SGR coords are 1-based).
    s.feed_and_render("\x1b[<0;1;2M"); // frame 2: focus moves to [cancel]
    EXPECT_EQ(s.fm.focused()->id(), "cancel");
    EXPECT_EQ(s.activations, 0); // no activation on press

    s.feed_and_render("\x1b[<0;1;2m"); // frame 3: release activates once
    EXPECT_EQ(s.activations, 1);

    ASSERT_EQ(s.h.frames().size(), 3u);
    s.h.expect_golden("m2d_mouse_activation");
}

} // namespace

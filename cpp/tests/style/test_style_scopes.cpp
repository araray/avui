// AVUI-STY-012 conformance: theme scopes — the bounded registry,
// nearest-root resolution with visible overflow, the queue-bound and
// widget seams, and the cross-runtime golden frame replay (the
// byte-parity twin of python/tests/test_style_scopes.py).
//
// Scope identity is the shared CompiledTheme pointer, mirroring Python's
// object-identity semantics ("engine.theme_scope(node) is theme").
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

#include <gtest/gtest.h>

#include <avui/backend/capabilities.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/cell.hpp>
#include <avui/render/damage.hpp>
#include <avui/render/display_list.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/label.hpp>

#include "mock_widget.hpp"

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../tests/golden/display-lists"
#endif

namespace avui::style {
namespace {

using test::MockWidget;
using avui::Canvas;
using avui::Cell;
using avui::Color;
using avui::ColorLevel;
using avui::DisplayList;
using avui::Point;
using avui::Queue;
using avui::Size;
using avui::Style;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::widgets::Label;

backend::CapabilityProfile caps() {
    backend::CapabilityProfile p;
    p.color.level = ColorLevel::TrueColor;
    p.unicode.utf8 = true;
    return p;
}

std::shared_ptr<const CompiledTheme> compiled_builtin(const char* name) {
    return std::make_shared<const CompiledTheme>(load_builtin_theme(name));
}

// The python StyledNode fixture: root → pane → leaf, plus chrome under root.
struct ScopedTree {
    std::unique_ptr<MockWidget> root =
        std::make_unique<MockWidget>("root", "Root");
    MockWidget& pane =
        root->add_child(std::make_unique<MockWidget>("pane", "Pane"));
    MockWidget& leaf =
        pane.add_child(std::make_unique<MockWidget>("leaf", "Leaf"));
    MockWidget& chrome =
        root->add_child(std::make_unique<MockWidget>("chrome", "Chrome"));
};

WidgetConfig widget_config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

std::string read_file(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    EXPECT_TRUE(in.good()) << "cannot read " << path;
    std::ostringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
}

void expect_golden_stream(const std::string& name,
                         const std::vector<std::string>& frames) {
    std::string actual;
    for (const std::string& frame : frames) {
        actual += frame;
        actual += '\n';
    }
    const std::string path =
        std::string(AVUI_GOLDEN_DIR) + "/" + name + ".jsonl";
    const char* update = std::getenv("AVUI_UPDATE_GOLDEN");
    if (update != nullptr && std::string(update) == "1") {
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(out.good()) << "cannot write golden file " << path;
        out << actual;
        return;
    }
    const std::string expected = read_file(path);
    EXPECT_EQ(actual, expected)
        << "DisplayList stream diverged from " << path
        << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
}

TEST(StyleScopes, ScopeResolutionSelectsNearestScopeRoot) {
    StyleEngine e(load_builtin_theme("avui-default"), caps());
    ScopedTree t;
    const auto nord = compiled_builtin("nord");
    const auto dracula = compiled_builtin("dracula");

    // Unscoped: everything resolves from the global (default) theme.
    EXPECT_EQ(e.resolve(t.pane), Style());
    EXPECT_EQ(e.resolve(t.leaf), Style());

    e.set_theme_scope(t.pane, nord);
    ASSERT_TRUE(e.resolve(t.pane).fg.has_value());
    EXPECT_EQ(e.resolve(t.pane).fg, Color::rgb(236, 239, 244));
    ASSERT_TRUE(e.resolve(t.leaf).fg.has_value());
    EXPECT_EQ(e.resolve(t.leaf).fg, Color::rgb(236, 239, 244));
    EXPECT_EQ(e.resolve(t.chrome), Style());
    EXPECT_EQ(e.theme_scope(t.pane), nord);
    EXPECT_EQ(e.theme_scope(t.leaf), nullptr);

    // A scope closer to the leaf wins on the ancestor walk.
    e.set_theme_scope(*t.root, dracula);
    ASSERT_TRUE(e.resolve(*t.root).fg.has_value());
    EXPECT_EQ(e.resolve(*t.root).fg, dracula->defaults.fg);
    ASSERT_TRUE(e.resolve(t.chrome).fg.has_value());
    EXPECT_EQ(e.resolve(t.chrome).fg, dracula->defaults.fg);
    ASSERT_TRUE(e.resolve(t.leaf).fg.has_value());
    EXPECT_EQ(e.resolve(t.leaf).fg, Color::rgb(236, 239, 244));
    ASSERT_TRUE(e.resolve(t.pane).fg.has_value());
    EXPECT_EQ(e.resolve(t.pane).fg, Color::rgb(236, 239, 244));

    // Releasing the nearest scope falls back to the next one up the walk.
    e.set_theme_scope(t.pane, nullptr);
    ASSERT_TRUE(e.resolve(t.leaf).fg.has_value());
    EXPECT_EQ(e.resolve(t.leaf).fg, dracula->defaults.fg);

    // Releasing the outer scope falls back to the global theme.
    e.set_theme_scope(*t.root, nullptr);
    EXPECT_EQ(e.resolve(t.chrome), Style());
    EXPECT_EQ(e.theme_scope(*t.root), nullptr);
}

TEST(StyleScopes, ScopeRegistryOverflowIsVisible) {
    StyleEngine e(load_builtin_theme("avui-default"), caps());
    const auto nord = compiled_builtin("nord");
    std::vector<std::unique_ptr<MockWidget>> holders;
    for (int i = 0; i < static_cast<int>(kMaxThemeScopes); ++i) {
        holders.push_back(
            std::make_unique<MockWidget>("n" + std::to_string(i), "N"));
        e.set_theme_scope(*holders.back(), nord);
    }
    EXPECT_EQ(e.theme_scope(*holders[0]), nord);
    const StyleEngine::CacheStats baseline = e.stats();

    auto extra = std::make_unique<MockWidget>("extra", "Extra");
    e.set_theme_scope(*extra, nord);
    // Drop-newest: the refused scope never registers; overflow is visible.
    EXPECT_EQ(e.theme_scope(*extra), nullptr);
    EXPECT_EQ(e.theme_scope_count(), kMaxThemeScopes);
    const StyleEngine::CacheStats after = e.stats();
    EXPECT_EQ(after.scope_overflows, baseline.scope_overflows + 1);
    EXPECT_EQ(after.subtree_invalidations, baseline.subtree_invalidations);
    ASSERT_EQ(e.scope_overflow_diagnostics().size(), 1u);
    EXPECT_EQ(e.scope_overflow_diagnostics()[0].code, "style.scope_overflow");
    EXPECT_EQ(e.scope_overflow_diagnostics()[0].severity,
              DiagSeverity::Warning);
    EXPECT_NE(e.scope_overflow_diagnostics()[0].context.find("extra"),
              std::string::npos);

    // Re-scoping an already-registered node is not growth: no overflow.
    const auto dracula = compiled_builtin("dracula");
    e.set_theme_scope(*holders[0], dracula);
    EXPECT_EQ(e.stats().scope_overflows, after.scope_overflows);
    ASSERT_TRUE(e.resolve(*holders[0]).fg.has_value());
    EXPECT_EQ(e.resolve(*holders[0]).fg, dracula->defaults.fg);

    // The retention cap keeps the most recent overflow diagnostics.
    for (int i = 0; i < static_cast<int>(kMaxThemeScopes) + 10; ++i) {
        e.set_theme_scope(MockWidget("x" + std::to_string(i), "X"), nord);
    }
    EXPECT_EQ(e.stats().scope_overflows,
              after.scope_overflows + kMaxThemeScopes + 10);
    EXPECT_EQ(e.scope_overflow_diagnostics().size(),
              kMaxScopeOverflowDiagnostics);
}

TEST(StyleScopes, GlobalThemeChangeInvalidatesScopedEntriesSamePass) {
    StyleEngine e(load_builtin_theme("avui-default"), caps());
    ScopedTree t;
    const auto nord = compiled_builtin("nord");
    e.set_theme_scope(t.pane, nord);
    ASSERT_TRUE(e.resolve(t.leaf).fg.has_value());
    EXPECT_EQ(e.resolve(t.leaf).fg, Color::rgb(236, 239, 244));
    EXPECT_GT(e.cached_nodes(), 0u);

    e.apply_theme_change(load_builtin_theme("gruvbox-dark"), nullptr);
    EXPECT_EQ(e.theme_epoch(), 1u);
    EXPECT_EQ(e.cached_nodes(), 0u);
    // The scope itself survives; only its cached resolutions dropped.
    EXPECT_EQ(e.theme_scope(t.pane), nord);
    ASSERT_TRUE(e.resolve(t.leaf).fg.has_value());
    EXPECT_EQ(e.resolve(t.leaf).fg, Color::rgb(236, 239, 244));
}

TEST(StyleScopes, ScopeChangeIsQueueBound) {
    StyleEngine e(load_builtin_theme("avui-default"), caps());
    ScopedTree t;
    const auto nord = compiled_builtin("nord");
    Queue q;
    DamageSet damage(Size{80, 24});

    EXPECT_EQ(e.post_theme_scope_change(q, t.pane, nord, &damage),
              PostResult::Accepted);
    EXPECT_EQ(e.theme_scope(t.pane),
              nullptr); // nothing applied before the drain
    q.drain();
    EXPECT_EQ(e.theme_scope(t.pane), nord);
    ASSERT_TRUE(e.resolve(t.leaf).fg.has_value());
    EXPECT_EQ(e.resolve(t.leaf).fg, Color::rgb(236, 239, 244));
    EXPECT_TRUE(damage.full());

    EXPECT_EQ(e.post_theme_scope_change(q, t.pane, nullptr, &damage),
              PostResult::Accepted);
    q.drain();
    EXPECT_EQ(e.theme_scope(t.pane), nullptr);
    EXPECT_EQ(e.resolve(t.pane), Style());

    // The Python ArgumentError queue-type guard is compile-time here: the
    // entry point takes Queue& and a shared-const-CompiledTheme theme.
}

TEST(StyleScopes, ReleaseOnUnscopedNodeIsInert) {
    StyleEngine e(load_builtin_theme("avui-default"), caps());
    ScopedTree t;
    const StyleEngine::CacheStats baseline = e.stats();
    e.set_theme_scope(t.pane, nullptr);
    EXPECT_EQ(e.stats().scope_overflows, baseline.scope_overflows);
    EXPECT_EQ(e.stats().subtree_invalidations, baseline.subtree_invalidations);
    EXPECT_EQ(e.stats().full_invalidations, baseline.full_invalidations);
    EXPECT_EQ(e.stats().hits, baseline.hits);
    EXPECT_EQ(e.stats().misses, baseline.misses);
    EXPECT_EQ(e.theme_scope(t.pane), nullptr);
    e.release_theme_scope(t.pane);
    EXPECT_EQ(e.stats().scope_overflows, baseline.scope_overflows);
    EXPECT_EQ(e.stats().subtree_invalidations, baseline.subtree_invalidations);
}

TEST(StyleScopes, WidgetSeamMaterializesAndReleasesScopes) {
    Queue queue;
    StyleEngine engine(load_builtin_theme("avui-default"), caps());
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.style_engine = &engine;
    WidgetTree tree(tree_config);
    const auto nord = compiled_builtin("nord");

    auto root_up = std::make_unique<Label>(widget_config("root"));
    auto pane_up = std::make_unique<Label>(widget_config("pane"));
    auto chrome_up = std::make_unique<Label>(widget_config("chrome"));
    Label& pane = static_cast<Label&>(root_up->add_child(std::move(pane_up)));
    Label& chrome =
        static_cast<Label&>(root_up->add_child(std::move(chrome_up)));
    tree.mount_root(std::move(root_up));

    EXPECT_TRUE(pane.set_theme_scope(nord));
    EXPECT_EQ(engine.theme_scope(pane), nord);
    ASSERT_TRUE(pane.resolved_style().fg.has_value());
    EXPECT_EQ(pane.resolved_style().fg, Color::rgb(236, 239, 244));
    ASSERT_TRUE(pane.resolved_style().bg.has_value());
    EXPECT_EQ(pane.resolved_style().bg, Color::rgb(46, 52, 64));
    EXPECT_FALSE(chrome.resolved_style().fg.has_value());
    EXPECT_FALSE(pane.set_theme_scope(nord)); // idempotent
    EXPECT_TRUE(pane.set_theme_scope(nullptr));
    EXPECT_EQ(engine.theme_scope(pane), nullptr);
    EXPECT_FALSE(pane.resolved_style().fg.has_value());

    // A scope chosen before mounting materializes at mount time.
    auto late_up = std::make_unique<Label>(widget_config("late"));
    Label& late = *late_up;
    EXPECT_TRUE(late.set_theme_scope(nord));
    EXPECT_EQ(late.theme_scope(), nord);
    tree.mount_root(std::move(late_up));
    EXPECT_EQ(engine.theme_scope(late), nord);
    ASSERT_TRUE(late.resolved_style().fg.has_value());
    EXPECT_EQ(late.resolved_style().fg, Color::rgb(236, 239, 244));

    // Destruction clears the registration idempotently.
    auto back = tree.unmount("late");
    ASSERT_NE(back, nullptr);
    EXPECT_EQ(engine.theme_scope(*back), nullptr);
    EXPECT_EQ(tree.unmount("late"), nullptr); // already gone: no error
    EXPECT_EQ(engine.theme_scope(*back), nullptr);
}

std::vector<std::string> scope_frames() {
    StyleEngine e(load_builtin_theme("avui-default"), caps());
    ScopedTree t;
    const auto nord = compiled_builtin("nord");
    e.set_theme_scope(t.pane, nord);
    Style pane_style = e.resolve(t.pane);
    Style leaf_style = e.resolve(t.leaf);
    Style chrome_style = e.resolve(t.chrome);

    std::vector<std::string> lines;
    for (const std::uint64_t seq : {std::uint64_t{1}, std::uint64_t{2}}) {
        if (seq == 2) {
            e.set_theme_scope(t.pane, nullptr);
            pane_style = e.resolve(t.pane);
            leaf_style = e.resolve(t.leaf);
            chrome_style = e.resolve(t.chrome);
        }
        Canvas canvas(Size{20, 3});
        const struct RowSpec {
            char left;
            char right;
            const Style* left_style;
            const Style* right_style;
        } rows[] = {
            {'n', 'g', &pane_style, &chrome_style},
            {'d', 'D', &leaf_style, &chrome_style},
            {'s', 'S', &pane_style, &chrome_style},
        };
        for (int y = 0; y < 3; ++y) {
            for (int i = 0; i < 10; ++i) {
                Cell cell;
                cell.grapheme = std::string(1, rows[y].left);
                cell.style = *rows[y].left_style;
                canvas.set_cell(Point{i, y}, cell);
            }
            for (int i = 0; i < 10; ++i) {
                Cell cell;
                cell.grapheme = std::string(1, rows[y].right);
                cell.style = *rows[y].right_style;
                canvas.set_cell(Point{i + 10, y}, cell);
            }
        }
        DisplayList frame = display_list_from_canvas(canvas);
        frame.seq = seq;
        frame.epoch = 0;
        lines.push_back(frame.serialize());
    }
    return lines;
}

TEST(StyleScopes, GoldenFramesMatchPython) {
    expect_golden_stream("sty_theme_scope", scope_frames());
}

} // namespace
} // namespace avui::style

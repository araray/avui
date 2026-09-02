// TextView follow/search/wrap/selection/SGR contract (AVUI-WID-015).
#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <memory>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <avui/backend/capabilities.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/style/engine.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

std::vector<std::string> paint_rows(TextView& view, std::int32_t width,
                                    std::int32_t height) {
    layout::LayoutContext layout;
    view.measure(layout, Size{width, height});
    view.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    view.paint(painter);
    std::vector<std::string> out;
    for (std::int32_t y = 0; y < height; ++y) {
        std::string row;
        for (std::int32_t x = 0; x < width; ++x) {
            row += canvas.cell(Point{x, y}).grapheme;
        }
        out.push_back(std::move(row));
    }
    return out;
}

std::filesystem::path export_path(std::string_view name) {
    return std::filesystem::temp_directory_path() /
           ("avui-text-view-export-" + std::string(name) + "-" +
            std::to_string(
                std::chrono::steady_clock::now().time_since_epoch().count()));
}

std::string read_file(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(input),
            std::istreambuf_iterator<char>()};
}

template <typename Predicate>
bool drain_until(Queue& queue, Predicate predicate) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    do {
        queue.drain();
        if (predicate()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    } while (std::chrono::steady_clock::now() < deadline);
    queue.drain();
    return predicate();
}

class ClipboardFake final : public ClipboardService {
  public:
    bool write(std::string_view text) override {
        value = std::string(text);
        ++writes;
        return write_ok;
    }

    std::optional<std::string> read() override { return value; }

    std::string value;
    bool write_ok = true;
    int writes = 0;
};

struct TextViewFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock,
                         "text-view-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    ClipboardFake clipboard;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;
    TextView* view = nullptr;

    void SetUp() override {
        router.set_focus_manager(&focus);
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.clipboard = &clipboard;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink = [this](const Event& event) {
            widget_events.push_back(event);
        };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    TextView& mount(const std::function<void(TextView&)>& configure = nullptr,
                    std::int32_t width = 8, std::int32_t height = 3) {
        auto owner = std::make_unique<TextView>(config("view"));
        if (configure) {
            configure(*owner);
        }
        view = static_cast<TextView*>(&tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        view->measure(layout, Size{width, height});
        view->arrange(layout, Rect{0, 0, width, height});
        router.set_roots({view});
        focus.push_scope(focus::ScopeConfig{"main", view});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*view, "test"));
        return *view;
    }

    Event key(std::string value) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(value)}, {"repeat", false}});
    }

    Event mouse(std::string type, std::int32_t x, std::int32_t y,
                std::int32_t delta_y = 0) {
        return emitter.emit(std::move(type), {{"x", x},
                                              {"y", y},
                                              {"button", "left"},
                                              {"delta_x", 0},
                                              {"delta_y", delta_y},
                                              {"capture", false}});
    }
};

TEST(TextViewGolden, WordWrapLineNumbersAndAlignmentAreDeterministic) {
    TextView view(config("golden"));
    view.set_line_numbers(true);
    view.set_text("alpha beta\ngamma");
    EXPECT_EQ(paint_rows(view, 8, 3),
              (std::vector<std::string>{"1 alpha ", "  beta  ", "2 gamma "}));

    view.set_line_numbers(false);
    view.set_wrap(TextWrap::None);
    view.set_align(TextAlign::Right);
    view.set_text("xy");
    EXPECT_EQ(paint_rows(view, 6, 1)[0], "    xy");
    const auto anchor = view.capture_persistence_field("scroll_anchor");
    view.restore_persistence_field("scroll_anchor", anchor);
    EXPECT_EQ(view.capture_persistence_field("scroll_anchor"), anchor);
    view.restore_persistence_field("follow", true);
    EXPECT_TRUE(view.following());
}

TEST_F(TextViewFixture, FollowPausesOnScrollAndResumesAtBottom) {
    TextView& mounted = mount(
        [](TextView& value) {
            value.set_text("one\ntwo\nthree");
            value.set_follow(true);
        },
        8, 2);
    EXPECT_TRUE(mounted.following());
    EXPECT_EQ(paint_rows(mounted, 8, 2),
              (std::vector<std::string>{"two     ", "three   "}));

    router.dispatch_input(mouse("input.mouse.wheel", 0, 0, 1));
    EXPECT_FALSE(mounted.following());
    ASSERT_FALSE(widget_events.empty());
    EXPECT_EQ(widget_events.back().type, "view.follow_paused");
    const std::uint64_t paused_line = mounted.scroll_line_id();

    mounted.append_bytes("\nfour");
    EXPECT_EQ(mounted.scroll_line_id(), paused_line);
    router.dispatch_input(key("End"));
    EXPECT_TRUE(mounted.following());
    EXPECT_EQ(widget_events.back().type, "view.follow_resumed");
    EXPECT_EQ(paint_rows(mounted, 8, 2),
              (std::vector<std::string>{"three   ", "four    "}));
}

TEST_F(TextViewFixture, SearchCommandsWrapAndExposeAccessibleCounts) {
    TextView& mounted = mount(
        [](TextView& value) { value.set_text("alpha\nbeta alpha\nALPHA"); });
    commands::CommandContext context;
    context.target = &mounted;
    const commands::CommandResult result =
        commands.invoke("view.search", {{"query", "alpha"}}, context);
    ASSERT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(result.value["match_count"], 3);
    EXPECT_EQ(mounted.current_match_index(), 0u);
    EXPECT_EQ(mounted.search_match_count(), 3u);

    router.dispatch_input(key("F3"));
    EXPECT_EQ(mounted.current_match_index(), 1u);
    router.dispatch_input(key("Shift+F3"));
    EXPECT_EQ(mounted.current_match_index(), 0u);
    const nlohmann::json inspected = mounted.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "log");
    EXPECT_EQ(inspected["accessibility"]["description"], "3 matches for alpha");
    EXPECT_EQ(widget_events.back().type, "view.searched");
}

TEST(TextViewGolden, SgrOptInStylesSafeTextAndOscNeverSurvives) {
    TextView view(config("ansi"));
    view.set_parse_ansi(true);
    view.set_text("a\x1b[31mb\x1b[0mc\x1b]52;c;secret\x07");
    layout::LayoutContext layout;
    view.measure(layout, Size{3, 1});
    view.arrange(layout, Rect{0, 0, 3, 1});
    Canvas canvas(Size{3, 1});
    Painter painter(canvas, Rect{0, 0, 3, 1});
    view.paint(painter);
    EXPECT_EQ(canvas.cell(Point{0, 0}).grapheme, "a");
    EXPECT_EQ(canvas.cell(Point{1, 0}).grapheme, "b");
    EXPECT_EQ(canvas.cell(Point{2, 0}).grapheme, "c");
    EXPECT_FALSE(canvas.cell(Point{0, 0}).style.fg.has_value());
    EXPECT_EQ(canvas.cell(Point{1, 0}).style.fg, Color::named(1));
    EXPECT_FALSE(canvas.cell(Point{2, 0}).style.fg.has_value());
    EXPECT_EQ(view.export_text(), "abc");
}

TEST(TextView, OrderedHighlightsUseLaterRuleOnOverlap) {
    tags::TypeRegistry types;
    types.register_type("TextView");
    style::Theme theme;
    theme.name = "text-view-test";
    theme.version = "1";
    style::ClassRule rule;
    rule.class_name = "text-view";
    style::StylePatch red;
    red.fg = style::ColorRef{Color::named(1), std::nullopt};
    style::StylePatch blue;
    blue.fg = style::ColorRef{Color::named(4), std::nullopt};
    rule.parts.emplace_back("highlight-first", red);
    rule.parts.emplace_back("highlight-second", blue);
    theme.class_rules.push_back(std::move(rule));
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    backend::CapabilityProfile caps;
    caps.color.level = ColorLevel::Colors16;
    style::StyleEngine engine(std::move(*compiled.theme), caps);

    Queue queue;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.style_engine = &engine;
    WidgetTree tree(tree_config);
    auto owner = std::make_unique<TextView>(config("highlighted"));
    ASSERT_TRUE(
        owner->set_highlights({{"first", "bc", true}, {"second", "c", true}}));
    owner->set_text("abc");
    TextView& view = static_cast<TextView&>(tree.mount_root(std::move(owner)));
    queue.drain();

    layout::LayoutContext layout;
    view.measure(layout, Size{3, 1});
    view.arrange(layout, Rect{0, 0, 3, 1});
    Canvas canvas(Size{3, 1});
    Painter painter(canvas, Rect{0, 0, 3, 1});
    view.paint(painter);
    EXPECT_EQ(canvas.cell(Point{1, 0}).style.fg, Color::named(1));
    EXPECT_EQ(canvas.cell(Point{2, 0}).style.fg, Color::named(4));
}

TEST_F(TextViewFixture, PointerDragSelectsAcrossLinesAndCopies) {
    TextView& mounted = mount(
        [](TextView& value) {
            value.set_wrap(TextWrap::None);
            value.set_text("abc\ndef");
        },
        3, 2);
    int interrupts = 0;
    ASSERT_TRUE(commands.register_command("app.interrupt", "Interrupt"));
    commands.add_handler("app.interrupt", commands::HandlerTier::Application,
                         "", nullptr,
                         [&interrupts](const commands::CommandContext&) {
                             ++interrupts;
                             return commands::CommandResult::completed();
                         });
    router.dispatch_input(mouse("input.mouse.pressed", 0, 0));
    router.dispatch_input(mouse("input.mouse.moved", 2, 1));
    router.dispatch_input(mouse("input.mouse.released", 2, 1));
    ASSERT_TRUE(mounted.has_selection());
    EXPECT_EQ(mounted.selected_text(), "abc\nde");
    router.dispatch_input(key("Ctrl+C"));
    EXPECT_EQ(clipboard.value, "abc\nde");
    EXPECT_EQ(clipboard.writes, 1);
    EXPECT_FALSE(mounted.has_selection());
    router.dispatch_input(key("Ctrl+C"));
    EXPECT_EQ(interrupts, 1);
}

TEST_F(TextViewFixture, CommandsExportCycleWrapAndDetachCleanly) {
    TextView& mounted =
        mount([](TextView& value) { value.set_text("hello\nworld"); });
    commands::CommandContext context;
    context.target = &mounted;
    const std::filesystem::path destination = export_path("view.txt");
    commands::CommandResult result = commands.invoke(
        "model.export",
        {{"format", "text"},
         {"destination", destination.string()},
         {"scope", "export-all"}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Pending);
    ASSERT_TRUE(
        drain_until(queue, [this] { return commands.pending_count() == 0; }));
    EXPECT_EQ(read_file(destination), "value\nhello world\n");
    std::error_code ignored;
    std::filesystem::remove(destination, ignored);
    EXPECT_EQ(mounted.wrap(), TextWrap::Word);
    result =
        commands.invoke("view.toggle_wrap", nlohmann::json::object(), context);
    EXPECT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(mounted.wrap(), TextWrap::None);

    std::unique_ptr<Widget> detached = tree->unmount("view");
    queue.drain();
    EXPECT_FALSE(commands.is_enabled("view.toggle_wrap", context));
    detached.reset();
}

TEST_F(TextViewFixture, ScrollToCommandEnforcesPositionContract) {
    TextView& mounted = mount(
        [](TextView& value) {
            value.set_wrap(TextWrap::None);
            value.set_text("first-long\nsecond-long\nthird-long");
        },
        5, 1);
    commands::CommandContext context;
    context.target = &mounted;
    ASSERT_TRUE(commands.is_enabled("view.scroll_to", context));

    commands::CommandResult result = commands.invoke(
        "view.scroll_to", {{"offset", {{"row", 1}, {"column", 3}}}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(mounted.scroll_line(), 1u);
    EXPECT_EQ(mounted.horizontal_scroll(), 3u);
    EXPECT_EQ(result.value["offset"]["row"], 1);

    const nlohmann::json first_anchor = {
        {"lineId", mounted.buffer().line(0).id}, {"wrapRow", 0}};
    result = commands.invoke(
        "view.scroll_to", {{"anchor", first_anchor}, {"column", 2}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(mounted.scroll_line(), 0u);
    EXPECT_EQ(mounted.horizontal_scroll(), 2u);

    result = commands.invoke(
        "view.scroll_to",
        {{"offset", {{"row", 0}, {"column", 1000001}}}}, context);
    EXPECT_EQ(result.status, commands::CommandStatus::Failed);
    result = commands.invoke(
        "view.scroll_to", {{"offset", {{"row", 0}}}, {"anchor", first_anchor}},
        context);
    EXPECT_EQ(result.status, commands::CommandStatus::Failed);

    mounted.set_text("");
    EXPECT_FALSE(commands.is_enabled("view.scroll_to", context));
}

TEST(TextViewGolden, PresentationStatesRemainDistinct) {
    TextView view(config("loading"));
    view.set_text("last good");
    view.set_presentation_state(PresentationState::Loading);
    EXPECT_EQ(paint_rows(view, 10, 1)[0], "loading…  ");
    view.set_presentation_state(PresentationState::PermissionDenied);
    EXPECT_EQ(paint_rows(view, 10, 1)[0], "(denied)  ");
}

TEST(TextView, WrapCacheInvalidatesOnlyMutatedLineOrLayout) {
    TextView view(config("cache"));
    view.set_text("alpha beta\ngamma delta");
    paint_rows(view, 6, 4);
    const nlohmann::json before = view.inspect()["text_view"]["wrap_cache"];
    paint_rows(view, 6, 4);
    const nlohmann::json hit = view.inspect()["text_view"]["wrap_cache"];
    EXPECT_GT(hit["hits"].get<std::uint64_t>(),
              before["hits"].get<std::uint64_t>());

    view.append_bytes("!");
    paint_rows(view, 6, 4);
    const nlohmann::json mutation = view.inspect()["text_view"]["wrap_cache"];
    EXPECT_EQ(mutation["layout_invalidations"], hit["layout_invalidations"]);
    EXPECT_GT(mutation["line_invalidations"].get<std::uint64_t>(),
              hit["line_invalidations"].get<std::uint64_t>());

    paint_rows(view, 7, 4);
    const nlohmann::json resized = view.inspect()["text_view"]["wrap_cache"];
    EXPECT_GT(resized["layout_invalidations"].get<std::uint64_t>(),
              mutation["layout_invalidations"].get<std::uint64_t>());
}

TEST(TextView, SearchAndDynamicHighlightInputsAreStrictlyBounded) {
    TextView view(config("bounded-public-input"));
    std::string error;
    ASSERT_TRUE(view.set_highlights({{"valid", "needle", true}}, &error));
    EXPECT_FALSE(view.set_highlights(
        {{std::string(257, 'x'), "needle", true}}, &error));
    const std::string non_ascii_name = std::string("non-ascii-") + "\xc3\xa9";
    EXPECT_FALSE(
        view.set_highlights({{non_ascii_name, "needle", true}}, &error));
    ASSERT_EQ(view.highlights().size(), 1u);
    EXPECT_EQ(view.highlights().front().name, "valid");

    view.search(std::string(10'000, 'x'));
    EXPECT_EQ(view.search_query().size(), 1024u);
}

} // namespace
} // namespace avui::widgets::test

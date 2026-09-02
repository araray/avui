// TextArea multiline grapheme editing and viewport contract (AVUI-WID-015).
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

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_area.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

std::vector<std::string> paint_rows(TextArea& area, std::int32_t width,
                                    std::int32_t height) {
    layout::LayoutContext layout;
    area.measure(layout, Size{width, height});
    area.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    area.paint(painter);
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
           ("avui-text-area-export-" + std::string(name) + "-" +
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
        if (!write_ok) {
            return false;
        }
        value = std::string(text);
        ++writes;
        return true;
    }

    std::optional<std::string> read() override {
        ++reads;
        return read_ok ? std::optional<std::string>(value) : std::nullopt;
    }

    std::string value;
    bool write_ok = true;
    bool read_ok = true;
    int writes = 0;
    int reads = 0;
};

struct TextAreaFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock,
                         "text-area-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    ClipboardFake clipboard;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;
    TextArea* area = nullptr;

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

    TextArea& mount(const std::function<void(TextArea&)>& configure = nullptr,
                    std::int32_t width = 8, std::int32_t height = 3) {
        auto owner = std::make_unique<TextArea>(config("area"));
        if (configure) {
            configure(*owner);
        }
        area = static_cast<TextArea*>(&tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        area->measure(layout, Size{width, height});
        area->arrange(layout, Rect{0, 0, width, height});
        router.set_roots({area});
        focus.push_scope(focus::ScopeConfig{"main", area});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*area, "test"));
        return *area;
    }

    Event key(std::string value) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(value)}, {"repeat", false}});
    }

    Event text(std::string value) {
        return emitter.emit("input.text", {{"text", std::move(value)}});
    }

    Event paste(std::string value) {
        const std::size_t size = value.size();
        return emitter.emit(
            "input.paste",
            {{"text", std::move(value)}, {"size", size}, {"truncated", false}});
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

TEST(TextArea, EditsMultilineTextInTheGraphemeDomain) {
    TextArea area(config("unicode"));
    area.set_text(u8"áb\n🙂c\nlast");
    const std::uint64_t last_id = area.buffer().line(2).id;
    area.set_cursor(TextLocation{area.buffer().line(0).id, 1});
    EXPECT_TRUE(area.insert(u8"界\nX"));
    EXPECT_EQ(area.value(), u8"á界\nXb\n🙂c\nlast");
    EXPECT_EQ(area.cursor().grapheme, 1u);
    EXPECT_EQ(area.buffer().back().id, last_id);

    EXPECT_TRUE(area.erase_backward());
    EXPECT_EQ(area.value(), u8"á界\nb\n🙂c\nlast");
    EXPECT_TRUE(area.erase_backward());
    EXPECT_EQ(area.value(), u8"á界b\n🙂c\nlast");
    EXPECT_EQ(area.cursor().line_id, area.buffer().line(0).id);
    EXPECT_EQ(area.cursor().grapheme, 2u);
    const auto anchor = area.capture_persistence_field("scroll_anchor");
    area.restore_persistence_field("scroll_anchor", anchor);
    EXPECT_EQ(area.capture_persistence_field("scroll_anchor"), anchor);
}

TEST_F(TextAreaFixture, KeyboardInputCommandsAndChangedEventsConverge) {
    TextArea& mounted = mount();
    router.dispatch_input(text(u8"á🙂"));
    router.dispatch_input(key("Enter"));
    router.dispatch_input(text("next"));
    EXPECT_EQ(mounted.value(), u8"á🙂\nnext");
    EXPECT_TRUE(mounted.pseudo_state("editing"));
    ASSERT_EQ(widget_events.size(), 3u);
    EXPECT_EQ(widget_events.back().type, "text.changed");
    EXPECT_EQ(widget_events.back().payload["value"], u8"á🙂\nnext");

    router.dispatch_input(key("Home"));
    router.dispatch_input(key("Backspace"));
    EXPECT_EQ(mounted.value(), u8"á🙂next");
    EXPECT_TRUE(commands.is_registered("text.move_line"));
    EXPECT_TRUE(commands.is_registered("view.toggle_wrap"));
}

TEST_F(TextAreaFixture, VisualLineAndPageMovementKeepPreferredCell) {
    TextArea& mounted = mount(
        [](TextArea& value) {
            value.set_wrap(TextWrap::Char);
            value.set_text("abcdef\nxy\n123456");
        },
        3, 3);
    mounted.move_document_edge(false);
    mounted.move_horizontal(2);
    EXPECT_EQ(mounted.cursor().grapheme, 2u);
    EXPECT_TRUE(mounted.move_vertical(1));
    EXPECT_EQ(mounted.cursor().line_id, mounted.buffer().line(0).id);
    EXPECT_EQ(mounted.cursor().grapheme, 5u);
    EXPECT_TRUE(mounted.move_vertical(1));
    EXPECT_EQ(mounted.cursor().line_id, mounted.buffer().line(1).id);
    EXPECT_EQ(mounted.cursor().grapheme, 2u);
    EXPECT_TRUE(mounted.move_vertical(1));
    EXPECT_EQ(mounted.cursor().line_id, mounted.buffer().line(2).id);
    EXPECT_EQ(mounted.cursor().grapheme, 2u);

    EXPECT_TRUE(mounted.move_page(-1));
    EXPECT_EQ(mounted.cursor().line_id, mounted.buffer().line(0).id);
}

TEST_F(TextAreaFixture, SelectionClipboardCutAndMultilinePasteAreExact) {
    TextArea& mounted = mount(
        [](TextArea& value) {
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
    EXPECT_FALSE(mounted.has_selection());
    router.dispatch_input(key("Ctrl+C"));
    EXPECT_EQ(interrupts, 1);
    router.dispatch_input(mouse("input.mouse.pressed", 0, 0));
    router.dispatch_input(mouse("input.mouse.moved", 2, 1));
    router.dispatch_input(mouse("input.mouse.released", 2, 1));
    router.dispatch_input(key("Ctrl+X"));
    EXPECT_EQ(clipboard.value, "abc\nde");
    EXPECT_EQ(mounted.value(), "f");
    clipboard.value = u8"一\n二";
    router.dispatch_input(key("Ctrl+V"));
    EXPECT_EQ(mounted.value(), u8"一\n二f");
}

TEST(TextAreaGolden, WrapLineNumbersAlignmentAndSelectionPaintExactly) {
    TextArea area(config("golden"));
    area.set_line_numbers(true);
    area.set_text("alpha beta\ngamma");
    EXPECT_EQ(paint_rows(area, 8, 3),
              (std::vector<std::string>{"1 alpha ", "  beta  ", "2 gamma "}));

    area.set_line_numbers(false);
    area.set_wrap(TextWrap::None);
    area.set_align(TextAlign::Right);
    area.set_text("xy");
    area.select_all();
    layout::LayoutContext layout;
    area.measure(layout, Size{6, 1});
    area.arrange(layout, Rect{0, 0, 6, 1});
    Canvas canvas(Size{6, 1});
    Painter painter(canvas, Rect{0, 0, 6, 1});
    area.paint(painter);
    EXPECT_EQ(paint_rows(area, 6, 1)[0], "    xy");
    EXPECT_TRUE(canvas.cell(Point{4, 0}).style.attrs.has(Attr::Reverse));
    EXPECT_TRUE(canvas.cell(Point{5, 0}).style.attrs.has(Attr::Reverse));
}

TEST_F(TextAreaFixture, SearchSelectsMatchesAndExportReturnsCurrentText) {
    TextArea& mounted = mount(
        [](TextArea& value) { value.set_text("alpha\nbeta alpha\nALPHA"); });
    commands::CommandContext context;
    context.target = &mounted;
    commands::CommandResult result =
        commands.invoke("view.search", {{"query", "alpha"}}, context);
    ASSERT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(result.value["match_count"], 3);
    EXPECT_EQ(mounted.selected_text(), "alpha");
    router.dispatch_input(key("F3"));
    EXPECT_EQ(mounted.cursor().line_id, mounted.buffer().line(1).id);

    const std::filesystem::path destination = export_path("area.json");
    result = commands.invoke("model.export",
                             {{"format", "json"},
                              {"destination", destination.string()},
                              {"scope", "export-all"}},
                             context);
    ASSERT_EQ(result.status, commands::CommandStatus::Pending);
    ASSERT_TRUE(
        drain_until(queue, [this] { return commands.pending_count() == 0; }));
    EXPECT_EQ(read_file(destination), "[\"alpha\\nbeta alpha\\nALPHA\"]\n");
    std::error_code ignored;
    std::filesystem::remove(destination, ignored);
    EXPECT_EQ(mounted.inspect()["accessibility"]["description"],
              "3 matches for alpha");
    EXPECT_EQ(widget_events.back().type, "view.searched");
}

TEST_F(TextAreaFixture, FocusedCursorTracksNestedVisualPosition) {
    TextArea& mounted = mount(
        [](TextArea& value) {
            value.set_wrap(TextWrap::Char);
            value.set_text("abcdef");
        },
        3, 2);
    mounted.set_cursor(TextLocation{mounted.buffer().line(0).id, 5});
    const std::optional<Cursor> cursor = mounted.cursor_request();
    ASSERT_TRUE(cursor.has_value());
    EXPECT_EQ(cursor->at, (Point{2, 1}));
    EXPECT_EQ(cursor->shape, CursorShape::Bar);
    mounted.set_enablement(Enablement::DISABLED);
    EXPECT_FALSE(mounted.cursor_request().has_value());
}

TEST(TextArea, EditingInvalidatesOnlyTouchedLineWrapEntry) {
    TextArea area(config("cache"));
    area.set_text("alpha beta\ngamma delta");
    paint_rows(area, 6, 4);
    const nlohmann::json before = area.inspect()["text_area"]["wrap_cache"];
    area.set_cursor(TextLocation{area.buffer().line(0).id, 1});
    ASSERT_TRUE(area.insert("!"));
    paint_rows(area, 6, 4);
    const nlohmann::json after = area.inspect()["text_area"]["wrap_cache"];
    EXPECT_EQ(after["layout_invalidations"], before["layout_invalidations"]);
    EXPECT_GT(after["line_invalidations"].get<std::uint64_t>(),
              before["line_invalidations"].get<std::uint64_t>());
    EXPECT_EQ(area.buffer().line(1).bytes, "gamma delta");
}

TEST_F(TextAreaFixture, DisabledEditsFailAndHandlersDetach) {
    TextArea& mounted = mount([](TextArea& value) { value.set_text("safe"); });
    mounted.set_enablement(Enablement::DISABLED);
    EXPECT_FALSE(mounted.insert("x"));
    EXPECT_EQ(mounted.value(), "safe");
    ASSERT_FALSE(diagnostics.empty());

    commands::CommandContext context;
    context.target = &mounted;
    std::unique_ptr<Widget> detached = tree->unmount("area");
    queue.drain();
    EXPECT_FALSE(commands.is_enabled("text.insert", context));
    detached.reset();
}

TEST_F(TextAreaFixture, ScrollToCommandEnforcesPositionContract) {
    TextArea& mounted = mount(
        [](TextArea& value) {
            value.set_wrap(TextWrap::None);
            value.set_text("first-long\nsecond-long\nthird-long");
        },
        5, 1);
    commands::CommandContext context;
    context.target = &mounted;
    ASSERT_TRUE(commands.is_enabled("view.scroll_to", context));

    commands::CommandResult result = commands.invoke(
        "view.scroll_to", {{"offset", {{"row", 2}, {"column", 4}}}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(mounted.scroll_line(), 2u);
    EXPECT_EQ(mounted.horizontal_scroll(), 4u);

    const nlohmann::json second_anchor = {
        {"lineId", mounted.buffer().line(1).id}, {"wrapRow", 0}};
    result = commands.invoke(
        "view.scroll_to", {{"anchor", second_anchor}, {"column", 1}},
        context);
    ASSERT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(mounted.scroll_line(), 1u);
    EXPECT_EQ(mounted.horizontal_scroll(), 1u);
    EXPECT_EQ(result.value["anchor"], second_anchor);

    result = commands.invoke(
        "view.scroll_to", {{"offset", {{"row", -1}}}}, context);
    EXPECT_EQ(result.status, commands::CommandStatus::Failed);
    result = commands.invoke("view.scroll_to", {{"anchor", nullptr}}, context);
    EXPECT_EQ(result.status, commands::CommandStatus::Failed);

    mounted.set_text("");
    EXPECT_FALSE(commands.is_enabled("view.scroll_to", context));
}

TEST(TextArea, HostileAndOverlongPasteUsesBoundedBufferPolicy) {
    TextBuffer::Config buffer_config;
    buffer_config.max_line_bytes = 32;
    auto buffer = std::make_shared<TextBuffer>(buffer_config);
    TextArea area(config("bounded"), buffer);
    area.insert("safe\x1b]52;c;secret\x07" + std::string(100, 'x'));
    EXPECT_EQ(area.value().find("secret"), std::string::npos);
    EXPECT_NE(area.value().find("[line truncated]"), std::string::npos);
    EXPECT_EQ(area.buffer().truncated_lines(), 1u);
}

TEST(TextArea, SearchAndDynamicHighlightInputsAreStrictlyBounded) {
    TextArea area(config("bounded-public-input"));
    std::string error;
    ASSERT_TRUE(area.set_highlights({{"valid", "needle", true}}, &error));
    EXPECT_FALSE(area.set_highlights(
        {{std::string(257, 'x'), "needle", true}}, &error));
    const std::string non_ascii_name = std::string("non-ascii-") + "\xc3\xa9";
    EXPECT_FALSE(
        area.set_highlights({{non_ascii_name, "needle", true}}, &error));
    ASSERT_EQ(area.highlights().size(), 1u);
    EXPECT_EQ(area.highlights().front().name, "valid");

    area.search(std::string(10'000, 'x'));
    EXPECT_EQ(area.search_query().size(), 1024u);
}

} // namespace
} // namespace avui::widgets::test

// TextInput grapheme editing, command, validation, privacy, and rendering
// contract (file 05 §6.2.3; Widget-Spec Template AVUI-WID-011).
#include <gtest/gtest.h>

#include <algorithm>
#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/text_input.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

std::string canvas_row(const Canvas& canvas) {
    std::string out;
    for (std::int32_t x = 0; x < canvas.size().width; ++x) {
        out += canvas.cell(Point{x, 0}).grapheme;
    }
    return out;
}

Canvas paint(TextInput& input, std::int32_t width) {
    layout::LayoutContext layout;
    input.measure(layout, Size{width, 1});
    input.arrange(layout, Rect{0, 0, width, 1});
    Canvas canvas(Size{width, 1});
    Painter painter(canvas, Rect{0, 0, width, 1});
    input.paint(painter);
    return canvas;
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

struct TextInputFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock,
                         "text-input-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    TextValidatorRegistry validators;
    ClipboardFake clipboard;
    std::vector<Event> command_events;
    std::vector<Event> widget_events;
    std::vector<Event> journal;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;
    TextInput* input = nullptr;

    void SetUp() override {
        commands.set_event_sink(
            [this](const Event& event) { command_events.push_back(event); });
        router.set_focus_manager(&focus);
        router.set_journal(
            [this](const Event& event) { journal.push_back(event); });
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.text_validators = &validators;
        tree_config.clipboard = &clipboard;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink = [this](const Event& event) {
            widget_events.push_back(event);
        };
        tree_config.diagnostic_sink = [this](std::string diagnostic) {
            diagnostics.push_back(std::move(diagnostic));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    TextInput& mount(const std::function<void(TextInput&)>& configure = nullptr,
                     std::int32_t width = 8) {
        auto owner = std::make_unique<TextInput>(config("input"));
        if (configure) {
            configure(*owner);
        }
        input = static_cast<TextInput*>(&tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        input->measure(layout, Size{width, 1});
        input->arrange(layout, Rect{0, 0, width, 1});
        router.set_roots({input});
        focus.push_scope(focus::ScopeConfig{"main", input});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*input, "test"));
        return *input;
    }

    Event text(std::string value) {
        return emitter.emit("input.text", {{"text", std::move(value)}});
    }

    Event paste_event(std::string value) {
        const std::size_t size = value.size();
        return emitter.emit(
            "input.paste",
            {{"text", std::move(value)}, {"size", size}, {"truncated", false}});
    }

    Event key(std::string value) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(value)}, {"repeat", false}});
    }

    Event mouse(std::string type, std::int32_t x) {
        return emitter.emit(std::move(type), {{"x", x},
                                              {"y", 0},
                                              {"button", "left"},
                                              {"delta_x", 0},
                                              {"delta_y", 0},
                                              {"capture", false}});
    }
};

TEST(TextInput, EditsAndBoundsInTheGraphemeDomain) {
    TextInput input(config("unicode"));
    input.set_value(u8"a\u0301🙂b");
    EXPECT_EQ(input.inspect()["text_input"]["grapheme_length"], 3);
    input.move_end();
    EXPECT_TRUE(input.erase_backward());
    EXPECT_EQ(input.value(), u8"a\u0301🙂");
    EXPECT_TRUE(input.erase_backward());
    EXPECT_EQ(input.value(), u8"a\u0301");

    input.set_value("");
    input.set_max_length(3);
    EXPECT_TRUE(input.insert(u8"a\u0301🙂bZ"));
    EXPECT_EQ(input.value(), u8"a\u0301🙂b");
    EXPECT_EQ(input.cursor().value(), 3u);

    input.set_max_length(2);
    EXPECT_EQ(input.value(), u8"a\u0301🙂");
    input.set_max_length(0); // zero is the unbounded/default policy
    input.set_value("one\r\ntwo\nthree");
    EXPECT_EQ(input.value(), "one two three");

    input.set_value("one  two");
    input.move_end();
    EXPECT_TRUE(input.move_word_backward());
    EXPECT_EQ(input.cursor().value(), 5u);
    EXPECT_TRUE(input.move_word_backward());
    EXPECT_EQ(input.cursor().value(), 0u);
    EXPECT_TRUE(input.move_word_forward());
    EXPECT_EQ(input.cursor().value(), 5u);
}

TEST_F(TextInputFixture, KeyboardCommandsSelectionClipboardAndSubmitConverge) {
    TextInput& mounted = mount();
    int interrupts = 0;
    ASSERT_TRUE(commands.register_command("app.interrupt", "Interrupt"));
    commands.add_handler(
        "app.interrupt", commands::HandlerTier::Application, "", nullptr,
        [&interrupts](const commands::CommandContext&) {
            ++interrupts;
            return commands::CommandResult::completed();
        });
    router.dispatch_input(text(u8"a\u0301🙂b"));
    EXPECT_EQ(mounted.value(), u8"a\u0301🙂b");
    EXPECT_TRUE(mounted.pseudo_state("editing"));

    router.dispatch_input(key("Left"));
    router.dispatch_input(key("Backspace"));
    EXPECT_EQ(mounted.value(), u8"a\u0301b");
    EXPECT_EQ(mounted.cursor().value(), 1u);

    router.dispatch_input(key("End"));
    router.dispatch_input(key("Shift+Home"));
    EXPECT_TRUE(mounted.has_selection());
    router.dispatch_input(key("Ctrl+C"));
    EXPECT_EQ(clipboard.value, u8"a\u0301b");
    EXPECT_FALSE(mounted.has_selection());
    router.dispatch_input(key("Ctrl+C"));
    EXPECT_EQ(interrupts, 1);
    router.dispatch_input(key("Ctrl+A"));
    router.dispatch_input(key("Ctrl+X"));
    EXPECT_TRUE(mounted.value().empty());
    router.dispatch_input(key("Ctrl+V"));
    EXPECT_EQ(mounted.value(), u8"a\u0301b");
    router.dispatch_input(key("Home"));
    router.dispatch_input(key("Ctrl+Right"));
    EXPECT_EQ(mounted.cursor().value(), 2u);
    router.dispatch_input(key("Enter"));

    ASSERT_FALSE(widget_events.empty());
    EXPECT_EQ(widget_events.back().type, "text.submitted");
    EXPECT_EQ(widget_events.back().payload["value"], u8"a\u0301b");
    EXPECT_TRUE(commands.is_registered("text.insert"));
    EXPECT_TRUE(commands.is_registered("text.submit"));
}

TEST_F(TextInputFixture, ControlledModeEmitsCandidateWithoutMutatingModel) {
    TextInput& mounted = mount([](TextInput& value) {
        value.set_value("a");
        value.move_end();
        value.set_mode(TextInputMode::Controlled);
    });
    router.dispatch_input(text(u8"🙂"));

    EXPECT_EQ(mounted.value(), "a");
    ASSERT_FALSE(widget_events.empty());
    const Event& changed = widget_events.back();
    EXPECT_EQ(changed.type, "text.changed");
    EXPECT_EQ(changed.payload["value"], u8"a🙂");
    EXPECT_TRUE(changed.payload["controlled"]);

    mounted.set_value(u8"a🙂"); // model authority accepts the candidate
    EXPECT_EQ(mounted.value(), u8"a🙂");
}

TEST_F(TextInputFixture, PasteEventsAreSanitizedAndBoundedByMaxLength) {
    TextInput& mounted =
        mount([](TextInput& value) { value.set_max_length(3); });
    router.dispatch_input(paste_event(u8"a\u0301🙂bZ\r\nignored"));
    EXPECT_EQ(mounted.value(), u8"a\u0301🙂b");
    EXPECT_EQ(mounted.inspect()["text_input"]["grapheme_length"], 3);
    ASSERT_FALSE(journal.empty());
    EXPECT_EQ(journal.back().payload["truncated"], false);
}

TEST_F(TextInputFixture, PointerSelectionAndHorizontalScrollKeepCursorVisible) {
    TextInput& mounted = mount(
        [](TextInput& value) {
            value.set_value(u8"ab🙂cd");
            value.move_end();
        },
        3);
    EXPECT_EQ(mounted.scroll_cell(), 4u);
    const std::optional<Cursor> cursor = mounted.cursor_request();
    ASSERT_TRUE(cursor.has_value());
    EXPECT_EQ(cursor->at, (Point{2, 0}));
    EXPECT_EQ(cursor->shape, CursorShape::Bar);

    router.dispatch_input(mouse("input.mouse.pressed", 0));
    EXPECT_EQ(mounted.cursor().value(), 3u); // before `c`
    router.dispatch_input(mouse("input.mouse.moved", 2));
    router.dispatch_input(mouse("input.mouse.released", 2));
    EXPECT_EQ(mounted.selection().first.value(), 3u);
    EXPECT_EQ(mounted.selection().second.value(), 5u);
}

TEST_F(TextInputFixture, ValidationFailuresAreSafeCountedAndAccessible) {
    ASSERT_TRUE(validators.add(
        "app.throwing",
        [](std::string_view candidate) -> std::optional<std::string> {
            throw std::runtime_error("unsafe\nvalidator detail: " +
                                     std::string(candidate));
        }));
    TextInput& mounted =
        mount([](TextInput& value) { value.set_validator("app.throwing"); });
    EXPECT_TRUE(mounted.invalid());
    EXPECT_EQ(mounted.validation_failures(), 1u);
    EXPECT_EQ(mounted.validation_message(),
              "validator 'app.throwing' failed: unsafe validator detail: ");

    router.dispatch_input(text("bad"));
    EXPECT_TRUE(mounted.invalid());
    EXPECT_EQ(mounted.validation_failures(), 2u);
    EXPECT_EQ(mounted.inspect()["accessibility"]["description"],
              "validator 'app.throwing' failed: unsafe validator detail: bad");
    EXPECT_NE(std::find_if(widget_events.begin(), widget_events.end(),
                           [](const Event& event) {
                               return event.type == "text.validation_failed";
                           }),
              widget_events.end());
}

TEST_F(TextInputFixture, ValidatorRetainsItsActiveCallbackAcrossOverride) {
    auto lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> weak = lifetime;
    ASSERT_TRUE(validators.add(
        "app.replace",
        [this, held = lifetime,
         &weak](std::string_view) -> std::optional<std::string> {
            EXPECT_TRUE(validators.add(
                "app.replace",
                [](std::string_view) -> std::optional<std::string> {
                    return "replacement";
                },
                true));
            EXPECT_FALSE(weak.expired());
            return std::nullopt;
        }));
    lifetime.reset();
    TextInput& mounted =
        mount([](TextInput& value) { value.set_validator("app.replace"); });
    EXPECT_TRUE(weak.expired());
    EXPECT_FALSE(mounted.invalid());
    EXPECT_TRUE(mounted.insert("x"));
    EXPECT_TRUE(mounted.invalid());
    EXPECT_EQ(mounted.validation_message(), "replacement");
}

TEST_F(TextInputFixture, MissingValidatorIsAnInvalidStateNotCodeExecution) {
    TextInput& mounted =
        mount([](TextInput& value) { value.set_validator("app.missing"); });
    EXPECT_TRUE(mounted.invalid());
    EXPECT_EQ(mounted.validation_failures(), 1u);
    EXPECT_NE(mounted.validation_message().find("not registered"),
              std::string::npos);
}

TEST_F(TextInputFixture, PasswordNeverLeaksToRecordsInspectionOrClipboard) {
    const std::string secret = "swordfish";
    // Application registration order cannot weaken the widget's privacy
    // policy, even if compatible metadata omitted the sensitivity marker.
    ASSERT_TRUE(commands.register_command(
        "text.insert", "Insert text",
        {{"text", commands::ArgKind::String, true, false}}));
    ASSERT_TRUE(validators.add(
        "app.secret_check",
        [](std::string_view candidate) -> std::optional<std::string> {
            return "rejected value " + std::string(candidate);
        }));
    TextInput& mounted = mount([](TextInput& value) {
        value.set_password(true);
        value.set_validator("app.secret_check");
    });
    widget_events.clear();
    command_events.clear();
    journal.clear();

    router.dispatch_input(text(secret));
    EXPECT_EQ(mounted.value(), secret); // local model may hold it transiently
    EXPECT_EQ(mounted.validation_message(), "value did not pass validation");
    EXPECT_EQ(canvas_row(paint(mounted, 12)), "*********   ");
    EXPECT_EQ(mounted.inspect()["accessibility"]["value"], nullptr);
    EXPECT_EQ(mounted.inspect()["text_input"]["value"], nullptr);

    mounted.select_all();
    EXPECT_FALSE(mounted.copy_selection());
    EXPECT_EQ(clipboard.writes, 0);
    EXPECT_THROW(mounted.declare_value_persistence(Sensitivity::Sensitive),
                 WidgetError);

    ASSERT_FALSE(journal.empty());
    EXPECT_EQ(journal.back().payload["text"], "[REDACTED]");
    bool saw_redacted_command = false;
    for (const Event& event : command_events) {
        if (event.type == "command.invoked" &&
            event.payload.value("command", "") == "text.insert") {
            saw_redacted_command =
                event.payload["args"]["text"] == "[REDACTED]";
        }
    }
    EXPECT_TRUE(saw_redacted_command);

    std::string all_records = mounted.inspect().dump();
    for (const Event& event : command_events) {
        all_records += event.serialize();
    }
    for (const Event& event : widget_events) {
        all_records += event.serialize();
    }
    for (const Event& event : journal) {
        all_records += event.serialize();
    }
    EXPECT_EQ(all_records.find(secret), std::string::npos);
}

TEST(TextInputGolden, PlaceholderSelectionPasswordAndReadOnlyAreDistinct) {
    TextInput placeholder(config("placeholder"));
    placeholder.set_placeholder("hint");
    Canvas placeholder_canvas = paint(placeholder, 6);
    EXPECT_EQ(canvas_row(placeholder_canvas), "hint  ");
    EXPECT_TRUE(
        placeholder_canvas.cell(Point{0, 0}).style.attrs.has(Attr::Dim));

    TextInput selected(config("selected"));
    selected.set_value("abc");
    selected.set_cursor(text::GraphemeIndex{1});
    selected.set_cursor(text::GraphemeIndex{3}, true);
    Canvas selection_canvas = paint(selected, 5);
    EXPECT_EQ(canvas_row(selection_canvas), "abc  ");
    EXPECT_FALSE(
        selection_canvas.cell(Point{0, 0}).style.attrs.has(Attr::Reverse));
    EXPECT_TRUE(
        selection_canvas.cell(Point{1, 0}).style.attrs.has(Attr::Reverse));
    EXPECT_TRUE(
        selection_canvas.cell(Point{2, 0}).style.attrs.has(Attr::Reverse));

    TextInput password(config("password"));
    password.set_value(u8"a\u0301🙂");
    password.set_password(true);
    EXPECT_EQ(canvas_row(paint(password, 4)), "**  ");

    TextInput read_only(config("read-only"));
    read_only.set_value("fixed");
    read_only.set_read_only(true);
    Canvas read_only_canvas = paint(read_only, 5);
    EXPECT_TRUE(read_only_canvas.cell(Point{0, 0}).style.attrs.has(Attr::Dim));
}

TEST_F(TextInputFixture, ReadOnlyAndDisabledRejectEditingAndSuppressCursor) {
    TextInput& mounted = mount([](TextInput& value) {
        value.set_value("fixed");
        value.move_end();
        value.set_read_only(true);
    });
    EXPECT_FALSE(mounted.cursor_request().has_value());
    router.dispatch_input(text("!"));
    EXPECT_EQ(mounted.value(), "fixed");

    mounted.set_read_only(false);
    EXPECT_TRUE(mounted.cursor_request().has_value());
    mounted.set_enablement(Enablement::DISABLED);
    EXPECT_FALSE(mounted.insert("!"));
    EXPECT_EQ(mounted.value(), "fixed");
    EXPECT_FALSE(mounted.cursor_request().has_value());
    ASSERT_FALSE(diagnostics.empty());
}

TEST_F(TextInputFixture, MountedRootResolvesFocusedDescendantCursor) {
    auto root_owner = std::make_unique<Stack>(config("root"));
    auto child_owner = std::make_unique<TextInput>(config("child"));
    TextInput* child = child_owner.get();
    child->set_value("ab");
    child->move_end();
    root_owner->add_child(std::move(child_owner));
    Stack* root = static_cast<Stack*>(&tree->mount_root(std::move(root_owner)));
    layout::LayoutContext layout;
    root->measure(layout, Size{5, 1});
    root->arrange(layout, Rect{0, 0, 5, 1});
    router.set_roots({root});
    focus.push_scope(focus::ScopeConfig{"nested", root});
    queue.drain();
    ASSERT_TRUE(focus.request_focus(*child, "test-nested"));

    const std::optional<Cursor> cursor = root->cursor_request();
    ASSERT_TRUE(cursor.has_value());
    EXPECT_EQ(cursor->at, (Point{2, 0}));
}

TEST_F(TextInputFixture, UnmountDetachesCommandAndRouterHandlers) {
    TextInput& mounted = mount();
    commands::CommandContext context;
    context.target = &mounted;
    context.scope_id = "main";
    EXPECT_TRUE(commands.is_enabled("text.insert", context));

    std::unique_ptr<Widget> detached = tree->unmount("input");
    queue.drain();
    EXPECT_FALSE(commands.is_enabled("text.insert", context));
    detached.reset();
}

} // namespace
} // namespace avui::widgets::test

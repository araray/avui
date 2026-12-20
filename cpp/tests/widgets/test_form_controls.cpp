// Checkbox, RadioGroup, and Toggle conformance — AVUI-WID-023.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/form_controls.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

std::string canvas_row(const Canvas& canvas, std::int32_t y = 0) {
    std::string out;
    for (std::int32_t x = 0; x < canvas.size().width; ++x) {
        out += canvas.cell(Point{x, y}).grapheme;
    }
    return out;
}

Canvas paint(Widget& widget, Size size) {
    layout::LayoutContext context;
    widget.measure(context, size);
    widget.arrange(context, Rect{Point{0, 0}, size});
    Canvas canvas(size);
    Painter painter(canvas, Rect{Point{0, 0}, size});
    widget.paint(painter);
    return canvas;
}

struct FormFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "form-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;

    void SetUp() override {
        router.set_focus_manager(&focus);
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink = [this](const Event& event) {
            widget_events.push_back(event);
        };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    template <typename T> T& mount(std::unique_ptr<T> owner, Size size) {
        T* control = owner.get();
        tree->mount_root(std::move(owner));
        layout::LayoutContext context;
        control->measure(context, size);
        control->arrange(context, Rect{Point{0, 0}, size});
        router.set_roots({control});
        focus.push_scope(focus::ScopeConfig{"main", control});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*control, "test"));
        return *control;
    }

    Event key(std::string name, bool repeat = false) {
        return emitter.emit(
            "input.key.pressed",
            {{"key", std::move(name)}, {"text", nullptr}, {"repeat", repeat}});
    }

    Event mouse(std::string type, int x, int y) {
        return emitter.emit(std::move(type), {{"x", x},
                                              {"y", y},
                                              {"button", "left"},
                                              {"delta_x", 0},
                                              {"delta_y", 0},
                                              {"capture", false}});
    }
};

TEST(FormControls, BooleanControlsExposeSemanticAndMonochromeStates) {
    Checkbox checkbox(config("terms"));
    checkbox.set_label("Accept terms");
    EXPECT_EQ(canvas_row(paint(checkbox, Size{20, 1})), "[ ] Accept terms    ");

    checkbox.set_checked(true);
    checkbox.set_invalid(true);
    EXPECT_TRUE(checkbox.pseudo_state("checked"));
    EXPECT_TRUE(checkbox.pseudo_state("invalid"));
    EXPECT_EQ(canvas_row(paint(checkbox, Size{20, 1})), "![x] Accept terms   ");

    checkbox.set_disabled(true);
    EXPECT_EQ(checkbox.enablement(), Enablement::DISABLED);
    EXPECT_EQ(canvas_row(paint(checkbox, Size{20, 1})), "!-[x] Accept terms  ");
    const nlohmann::json checkbox_inspect = checkbox.inspect();
    EXPECT_EQ(checkbox_inspect["accessibility"]["role"], "checkbox");
    EXPECT_TRUE(checkbox_inspect["accessibility"]["checked"]);
    EXPECT_TRUE(checkbox_inspect["accessibility"]["invalid"]);
    EXPECT_FALSE(checkbox_inspect["accessibility"]["enabled"]);
    EXPECT_TRUE(checkbox.checked_property().serializable());
    ASSERT_EQ(checkbox.persistence_fields().size(), 1u);
    EXPECT_EQ(checkbox.persistence_fields()[0].key, "checked");
    EXPECT_EQ(checkbox.capture_persistence_field("checked"), true);
    checkbox.restore_persistence_field("checked", false);
    EXPECT_FALSE(checkbox.checked());

    Toggle toggle(config("power"));
    toggle.set_label("Power");
    toggle.set_checked(true);
    EXPECT_EQ(canvas_row(paint(toggle, Size{14, 1})), "<ON> Power    ");
    EXPECT_EQ(toggle.inspect()["accessibility"]["role"], "switch");
    EXPECT_EQ(toggle.style_role(), "switch");
}

TEST_F(FormFixture, VtSpaceActivatesAControlButPasteDoesNot) {
    auto& checkbox = mount(std::make_unique<Checkbox>(config("choice")), Size{16, 1});
    router.dispatch_input(emitter.emit("input.text", {{"text", " "}}));
    EXPECT_TRUE(checkbox.checked());
    router.dispatch_input(emitter.emit("input.paste", {{"text", " "}}));
    EXPECT_TRUE(checkbox.checked());
    router.dispatch_input(key("Space"));
    EXPECT_FALSE(checkbox.checked());
}

TEST_F(FormFixture, BooleanActivationCommitsOnlyAfterBoundDispatchAccepts) {
    ASSERT_TRUE(commands.register_command(
        "app.checked", "Checked",
        {{"checked", commands::ArgKind::Boolean, true}}));
    bool accept = false;
    int calls = 0;
    commands.add_handler(
        "app.checked", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext& context) {
            ++calls;
            EXPECT_TRUE(context.args.at("checked").is_boolean());
            return accept ? commands::CommandResult::completed()
                          : commands::CommandResult::failed("rejected");
        });

    auto owner = std::make_unique<Checkbox>(config("choice"));
    owner->set_label("Choice");
    owner->set_command("app.checked");
    Checkbox& checkbox = mount(std::move(owner), Size{16, 1});

    router.dispatch_input(key("Space"));
    EXPECT_FALSE(checkbox.checked());
    EXPECT_EQ(calls, 1);
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics[0].find("retained"), std::string::npos);
    EXPECT_TRUE(widget_events.empty());

    accept = true;
    router.dispatch_input(key("Space"));
    EXPECT_TRUE(checkbox.checked());
    EXPECT_EQ(calls, 2);
    ASSERT_EQ(widget_events.size(), 1u);
    EXPECT_EQ(widget_events[0].type, "form.value_changed");
    EXPECT_EQ(widget_events[0].payload["control"], "checkbox");
    EXPECT_FALSE(widget_events[0].payload["previous"]);
    EXPECT_TRUE(widget_events[0].payload["value"]);

    router.dispatch_input(key("Space", true));
    EXPECT_TRUE(checkbox.checked());
    EXPECT_EQ(calls, 2); // one physical interaction, no repeat activation

    router.dispatch_input(mouse("input.mouse.pressed", 2, 0));
    router.dispatch_input(mouse("input.mouse.released", 2, 0));
    EXPECT_FALSE(checkbox.checked());
    EXPECT_EQ(calls, 3);
    ASSERT_EQ(widget_events.size(), 2u);
}

TEST(FormControls, RadioGroupsOwnIndependentBoundedSelectionModels) {
    const std::vector<RadioOption> options = {{"a", "Alpha", false},
                                              {"b", "Beta", false}};
    RadioGroup first(config("first"));
    RadioGroup second(config("second"));
    first.set_options(options);
    second.set_options(options);
    first.set_value("a");
    second.set_value("b");

    EXPECT_NE(&first.selection_model(), &second.selection_model());
    EXPECT_EQ(first.selection_model().value(), "a");
    EXPECT_EQ(second.selection_model().value(), "b");
    first.set_value("b");
    EXPECT_EQ(first.selection_model().cursor(), 1u);
    EXPECT_EQ(second.value(), "b"); // same option names, no global lookup
    EXPECT_EQ(second.selection_model().cursor(), 1u);

    EXPECT_THROW(
        first.set_options({{"dup", "One", false}, {"dup", "Two", false}}),
        PropertyError);
    EXPECT_EQ(first.radio_options(), options); // rejected assignment is atomic

    std::vector<RadioOption> oversized(kMaxRadioOptions + 1);
    for (std::size_t index = 0; index < oversized.size(); ++index) {
        oversized[index] = {"v" + std::to_string(index), "value", false};
    }
    EXPECT_THROW(first.set_options(std::move(oversized)), PropertyError);
    EXPECT_TRUE(first.value_property().serializable());
    ASSERT_EQ(first.persistence_fields().size(), 1u);
    EXPECT_EQ(first.persistence_fields()[0].key, "value");
}

TEST_F(FormFixture, RadioKeyboardPointerAndRollbackShareOneSelection) {
    ASSERT_TRUE(commands.register_command(
        "app.choose", "Choose", {{"value", commands::ArgKind::String, true}}));
    bool accept = false;
    std::vector<std::string> requested;
    commands.add_handler(
        "app.choose", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext& context) {
            requested.push_back(context.args.at("value").get<std::string>());
            return accept ? commands::CommandResult::completed()
                          : commands::CommandResult::failed("not now");
        });

    auto owner = std::make_unique<RadioGroup>(config("mode"));
    owner->set_label("Mode");
    owner->set_options({{"a", "Alpha", false},
                        {"b", "Beta", false},
                        {"c", "Unavailable", true}});
    owner->set_value("a");
    owner->set_command("app.choose");
    RadioGroup& radio = mount(std::move(owner), Size{24, 4});

    ASSERT_EQ(radio.selection_model().cursor(), 0u);
    router.dispatch_input(key("Down"));
    EXPECT_EQ(radio.selection_model().cursor(), 1u);
    EXPECT_EQ(radio.value(), "a");

    router.dispatch_input(key("Space"));
    EXPECT_EQ(radio.value(), "a");
    EXPECT_EQ(requested, (std::vector<std::string>{"b"}));
    ASSERT_EQ(diagnostics.size(), 1u);

    accept = true;
    router.dispatch_input(key("Space"));
    EXPECT_EQ(radio.value(), "b");
    EXPECT_TRUE(radio.pseudo_state("checked"));
    ASSERT_EQ(widget_events.size(), 1u);
    EXPECT_EQ(widget_events[0].type, "form.value_changed");
    EXPECT_EQ(widget_events[0].payload["option_index"], 1);

    router.dispatch_input(key("Down"));
    EXPECT_EQ(radio.selection_model().cursor(), 1u); // disabled c skipped
    router.dispatch_input(key("Up"));
    EXPECT_EQ(radio.selection_model().cursor(), 0u);

    // Label occupies row 0; Alpha is row 1. Pointer activation converges on
    // the same form.select_option command as Space.
    router.dispatch_input(mouse("input.mouse.pressed", 2, 1));
    router.dispatch_input(mouse("input.mouse.released", 2, 1));
    EXPECT_EQ(radio.value(), "a");
    ASSERT_EQ(widget_events.size(), 2u);

    const nlohmann::json inspected = radio.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "radiogroup");
    ASSERT_EQ(inspected["accessibility"]["children"].size(), 3u);
    EXPECT_TRUE(inspected["accessibility"]["children"][0]["checked"]);
    EXPECT_TRUE(inspected["accessibility"]["children"][2]["disabled"]);

    const Canvas canvas = paint(radio, Size{24, 4});
    EXPECT_EQ(canvas_row(canvas, 0), "Mode                    ");
    EXPECT_EQ(canvas_row(canvas, 1), " >(*) Alpha             ");
    EXPECT_EQ(canvas_row(canvas, 3), "- ( ) Unavailable       ");

    radio.set_invalid(true);
    radio.set_disabled(true);
    const Canvas unavailable = paint(radio, Size{24, 4});
    EXPECT_EQ(canvas_row(unavailable, 1), "!- (*) Alpha            ");
    EXPECT_TRUE(radio.inspect()["accessibility"]["children"][0]["disabled"]
                    .get<bool>());
}

} // namespace
} // namespace avui::widgets::test

// Button command/confirmation/rendering contract (AVUI-WID-013, AVUI-WID-014).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/button.hpp>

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

class ConfirmationFake final : public ModalConfirmationService {
  public:
    bool request(ConfirmationRequest value, Resolution callback) override {
        if (!accept_requests) {
            return false;
        }
        request_value = std::move(value);
        resolution = std::move(callback);
        return true;
    }
    bool cancel(std::string_view owner_id) override {
        if (!resolution || !request_value.has_value() ||
            request_value->owner_id != owner_id) {
            return false;
        }
        ++cancellations;
        resolution = nullptr;
        request_value.reset();
        return true;
    }
    void resolve(bool confirmed) {
        Resolution callback = std::move(resolution);
        request_value.reset();
        ASSERT_TRUE(static_cast<bool>(callback));
        callback(confirmed);
    }

    bool accept_requests = true;
    int cancellations = 0;
    std::optional<ConfirmationRequest> request_value;
    Resolution resolution;
};

struct ButtonFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "button-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    ConfirmationFake confirmations;
    std::vector<Event> command_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;
    Button* button = nullptr;

    void SetUp() override {
        commands.set_event_sink(
            [this](const Event& event) { command_events.push_back(event); });
        router.set_focus_manager(&focus);
        WidgetTree::Config tc;
        tc.queue = &queue;
        tc.scheduler = &scheduler;
        tc.commands = &commands;
        tc.router = &router;
        tc.confirmations = &confirmations;
        tc.emitter = &emitter;
        tc.command_warning_ms = 250;
        tc.diagnostic_sink =
            [this](std::string message) {
                diagnostics.push_back(std::move(message));
            };
        tree = std::make_unique<WidgetTree>(std::move(tc));
    }

    Button& mount_button(std::string command = "app.run") {
        auto owner = std::make_unique<Button>(config("go"));
        owner->set_text("&Go");
        owner->set_command(std::move(command), {{"count", 3}});
        button = static_cast<Button*>(&tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        button->measure(layout, Size{12, 1});
        button->arrange(layout, Rect{0, 0, 12, 1});
        router.set_roots({button});
        focus.push_scope(focus::ScopeConfig{"main", button});
        queue.drain(); // on_mount registers the command/event handlers
        EXPECT_TRUE(focus.request_focus(*button, "test"));
        return *button;
    }

    Event key(std::string name, bool repeat = false) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(name)},
                             {"text", nullptr},
                             {"repeat", repeat}});
    }
    Event mouse(std::string type, int x) {
        return emitter.emit(std::move(type),
                            {{"x", x},
                             {"y", 0},
                             {"button", "left"},
                             {"delta_x", 0},
                             {"delta_y", 0},
                             {"capture", false}});
    }
};

TEST(Button, DerivesMnemonicPaintsPartsAndExposesAccessibility) {
    Button button(config("save"));
    button.set_text("&Save && close");
    EXPECT_EQ(button.display_text(), "Save & close");
    EXPECT_EQ(button.accessible_name(), "Save & close");
    EXPECT_EQ(button.style_parts(),
              (std::vector<std::string>{"label", "mnemonic"}));

    layout::LayoutContext layout;
    button.measure(layout, Size{20, 1});
    button.arrange(layout, Rect{0, 0, 20, 1});
    Canvas canvas(Size{20, 1});
    Painter painter(canvas, Rect{0, 0, 20, 1});
    button.paint(painter);
    EXPECT_EQ(canvas_row(canvas), "[Save & close]      ");
    EXPECT_TRUE(canvas.cell(Point{1, 0}).style.attrs.has(Attr::Underline));

    button.set_variant(ButtonVariant::Danger);
    button.set_disabled(true);
    EXPECT_TRUE(button.pseudo_state("disabled"));
    const nlohmann::json inspected = button.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "button");
    EXPECT_EQ(inspected["accessibility"]["name"], "Save & close");
    EXPECT_FALSE(inspected["accessibility"]["enabled"]);
    EXPECT_EQ(inspected["button"]["variant"], "danger");
}

TEST_F(ButtonFixture, KeyboardAndPointerConvergeExactlyOnce) {
    ASSERT_TRUE(commands.register_command(
        "app.run", "Run", {{"count", commands::ArgKind::Integer, true}}));
    int calls = 0;
    nlohmann::json last_args;
    commands.add_handler(
        "app.run", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext& context) {
            ++calls;
            last_args = context.args;
            return commands::CommandResult::completed();
        });
    Button& mounted = mount_button();

    router.dispatch_input(key("Enter"));
    EXPECT_EQ(calls, 1);
    EXPECT_EQ(last_args["count"], 3);
    router.dispatch_input(key("Space", true));
    EXPECT_EQ(calls, 1); // protocol key repeat is consumed, not activated

    router.dispatch_input(mouse("input.mouse.pressed", 2));
    EXPECT_TRUE(mounted.pseudo_state("pressed"));
    router.dispatch_input(mouse("input.mouse.released", 2));
    EXPECT_FALSE(mounted.pseudo_state("pressed"));
    EXPECT_EQ(calls, 2);

    router.dispatch_input(mouse("input.mouse.pressed", 2));
    router.dispatch_input(mouse("input.mouse.released", 20));
    EXPECT_EQ(calls, 2); // captured release outside is not a click

    mounted.set_disabled(true);
    router.dispatch_input(key("Enter"));
    EXPECT_EQ(calls, 2);
    ASSERT_FALSE(command_events.empty());
    EXPECT_EQ(command_events.back().type, "command.failed");
    EXPECT_NE(command_events.back().payload.value("error", "").find("disabled"),
              std::string::npos);
}

TEST_F(ButtonFixture, AsyncCommandOwnsBusyUntilCorrelatedCompletionAndWarns) {
    ASSERT_TRUE(commands.register_command(
        "app.run", "Run", {{"count", commands::ArgKind::Integer, true}}));
    commands.add_handler(
        "app.run", commands::HandlerTier::Application, "", nullptr,
        [](const commands::CommandContext&) {
            return commands::CommandResult::pending();
        });
    Button& mounted = mount_button();
    router.dispatch_input(key("Enter"));

    EXPECT_TRUE(mounted.busy());
    EXPECT_TRUE(mounted.pseudo_state("busy"));
    EXPECT_EQ(mounted.enablement(), Enablement::DISABLED);
    EXPECT_EQ(commands.pending_count(), 1u);
    std::string correlation;
    for (const Event& event : command_events) {
        if (event.type == "command.invoked" &&
            event.payload.value("command", "") == "app.run") {
            correlation = event.payload.value("correlation", "");
        }
    }
    ASSERT_FALSE(correlation.empty());

    clock.advance_ms(250);
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain();
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics[0].find("app.run"), std::string::npos);

    EXPECT_TRUE(commands.complete(correlation,
                                  commands::CommandResult::completed()));
    EXPECT_FALSE(mounted.busy());
    EXPECT_EQ(mounted.enablement(), Enablement::ENABLED);
}

TEST_F(ButtonFixture, ConfirmationCancelHasNoSideEffectAndAcceptDispatches) {
    ASSERT_TRUE(commands.register_command(
        "app.run", "Run", {{"count", commands::ArgKind::Integer, true}}));
    int calls = 0;
    commands.add_handler(
        "app.run", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext&) {
            ++calls;
            return commands::CommandResult::completed();
        });
    Button& mounted = mount_button();
    mounted.set_confirm("Really run?");

    router.dispatch_input(key("Enter"));
    ASSERT_TRUE(confirmations.request_value.has_value());
    EXPECT_EQ(confirmations.request_value->prompt, "Really run?");
    EXPECT_EQ(calls, 0);
    EXPECT_TRUE(mounted.busy());
    confirmations.resolve(false);
    queue.drain();
    EXPECT_EQ(calls, 0);
    EXPECT_FALSE(mounted.busy());

    router.dispatch_input(key("Space"));
    confirmations.resolve(true);
    queue.drain();
    EXPECT_EQ(calls, 1);
    EXPECT_FALSE(mounted.busy());
}

TEST_F(ButtonFixture, EvictedConfirmationResolutionRecoversWithoutTimingOutDecision) {
    ASSERT_TRUE(commands.register_command(
        "app.run", "Run", {{"count", commands::ArgKind::Integer, true}}));
    int calls = 0;
    commands.add_handler(
        "app.run", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext&) {
            ++calls;
            return commands::CommandResult::completed();
        });
    Button& mounted = mount_button();
    mounted.set_confirm("Really run?");

    ASSERT_EQ(mounted.activate().status,
              commands::CommandStatus::Completed);
    confirmations.resolve(true);
    for (std::size_t index = 0; index < lane_capacity(Lane::Input); ++index) {
        Message filler;
        filler.lane = Lane::Input;
        filler.coalesce_key =
            "evict-button-confirmation:" + std::to_string(index);
        filler.fn = [] {};
        EXPECT_NE(queue.post(std::move(filler)), PostResult::Rejected);
    }

    clock.advance_ms(kButtonConfirmationDeliveryPollMs);
    scheduler.run_due();
    queue.drain();

    EXPECT_EQ(calls, 1);
    EXPECT_FALSE(mounted.busy());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    const nlohmann::json state = mounted.inspect().at("button");
    EXPECT_EQ(state.at("confirmation_resolution_rejected"), 0);
    EXPECT_EQ(state.at("confirmation_resolution_recovered"), 1);
}

TEST_F(ButtonFixture, UnmountDetachesHandlersAndCancelsConfirmation) {
    ASSERT_TRUE(commands.register_command(
        "app.run", "Run", {{"count", commands::ArgKind::Integer, true}}));
    commands.add_handler(
        "app.run", commands::HandlerTier::Application, "", nullptr,
        [](const commands::CommandContext&) {
            return commands::CommandResult::completed();
        });
    Button& mounted = mount_button();
    mounted.set_confirm("Confirm");
    router.dispatch_input(key("Enter"));
    ASSERT_TRUE(confirmations.resolution);

    std::unique_ptr<Widget> detached = tree->unmount("go");
    queue.drain();
    EXPECT_EQ(confirmations.cancellations, 1);
    commands::CommandContext context;
    context.target = detached.get();
    EXPECT_EQ(commands.invoke("widget.activate", nullptr, context).status,
              commands::CommandStatus::Disabled);
}

} // namespace
} // namespace avui::widgets::test

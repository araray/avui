// StatusBar and NotificationCenter conformance — AVUI-WID-007, AVUI-WID-027.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/status_surfaces.hpp>

#include "../test_async.hpp"

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

TEST(StatusBar, NormalizesFieldsAtomicallyAndProjectsPresentationStates) {
    StatusBar status(config("status"));
    status.set_fields(nlohmann::json::array(
        {{{"id", "mode"},
          {"text", "Ready"},
          {"width", 8},
          {"align", "right"}},
         {{"id", "feed"},
          {"text", "cached"},
          {"width", "flex"},
          {"state", "stale"}},
         {{"id", "job"},
          {"text", "last value"},
          {"state", "error"}}}));

    ASSERT_EQ(status.field_specs().size(), 3u);
    EXPECT_EQ(status.field_specs()[0].width_policy, StatusFieldWidth::Fixed);
    EXPECT_EQ(status.field_specs()[1].width_policy, StatusFieldWidth::Flex);
    const nlohmann::json inspected = status.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "status");
    EXPECT_EQ(inspected["status_bar"]["fields"][1]["display"],
              "(stale) cached");
    EXPECT_EQ(inspected["status_bar"]["fields"][2]["display"],
              "(error) last value");

    const nlohmann::json before = status.fields_json();
    EXPECT_THROW(status.set_fields(nlohmann::json::array(
                     {{{"id", "duplicate"}}, {{"id", "duplicate"}}})),
                 PropertyError);
    EXPECT_EQ(status.fields_json(), before);

    EXPECT_TRUE(status.set_field_text("mode", "Running"));
    EXPECT_TRUE(status.set_field_presentation(
        "mode", PresentationState::Degraded, "partial"));
    EXPECT_FALSE(status.set_field_text("missing", "ignored"));
    EXPECT_EQ(status.inspect()["status_bar"]["fields"][0]["display"],
              "(degraded) Running partial");

    layout::LayoutContext layout;
    EXPECT_EQ(status.measure(layout, Size{40, 5}).height, 1);
    EXPECT_FALSE(status.focusable());
}

struct NotificationFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock,
                         "notification-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;
    Stack* root = nullptr;
    Button* button = nullptr;
    NotificationCenter* center = nullptr;
    Size viewport{60, 12};

    void SetUp() override {
        router.set_focus_manager(&focus);
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink =
            [this](const Event& event) { widget_events.push_back(event); };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));

        auto root_owner = std::make_unique<Stack>(config("root"));
        root = root_owner.get();
        auto button_owner = std::make_unique<Button>(config("work"));
        button_owner->set_text("Work");
        button = button_owner.get();
        root_owner->add_child(std::move(button_owner));
        auto center_owner =
            std::make_unique<NotificationCenter>(config("notices"));
        center = center_owner.get();
        center->set_max_visible(2);
        center->set_duration_seconds(1.0);
        root_owner->add_child(std::move(center_owner));
        tree->mount_root(std::move(root_owner));
        drain();

        focus::ScopeConfig scope;
        scope.id = "main";
        scope.root = root;
        scope.default_target = button;
        focus.push_scope(std::move(scope), "test-view");
        ASSERT_TRUE(focus.request_focus(*button, "baseline"));
        tree->note_frame_committed();
        drain();
    }

    void arrange() {
        layout::LayoutContext context;
        for (const auto& mounted_root : tree->roots()) {
            mounted_root->measure(context, viewport);
            mounted_root->arrange(context, Rect{Point{0, 0}, viewport});
        }
    }

    void drain() {
        for (int pass = 0; pass < 6; ++pass) {
            queue.drain();
        }
        arrange();
    }

    std::size_t event_count(std::string_view type) const {
        return static_cast<std::size_t>(std::count_if(
            widget_events.begin(), widget_events.end(),
            [type](const Event& event) { return event.type == type; }));
    }
};

TEST_F(NotificationFixture,
       BoundedOverlayExpiresWithoutFocusStealOrBaseLayoutMutation) {
    const Rect base_frame = root->arranged_rect();
    const events::Node* focused = focus.focused();

    const NotificationPostResult first = center->post(
        {"Connected", NotificationSeverity::Success, false, false});
    const NotificationPostResult second = center->post(
        {"High load", NotificationSeverity::Warning, true, false});
    const NotificationPostResult third = center->post(
        {"Queued", NotificationSeverity::Info, false, false});

    EXPECT_EQ(first.status, NotificationPostStatus::Visible);
    EXPECT_EQ(second.status, NotificationPostStatus::Visible);
    EXPECT_EQ(third.status, NotificationPostStatus::Overflowed);
    EXPECT_EQ(center->active_count(), 2u);
    EXPECT_EQ(center->overflow_count(), 1u);
    EXPECT_EQ(center->history_count(), 3u);
    EXPECT_EQ(focus.focused(), focused);
    EXPECT_EQ(root->arranged_rect(), base_frame);
    EXPECT_EQ(event_count("notification.posted"), 3u);

    drain();
    Widget* layer = tree->find(center->overlay_root_id());
    ASSERT_NE(layer, nullptr);
    EXPECT_EQ(layer->pointer_policy(), events::PointerPolicy::ChildrenOnly);
    EXPECT_FALSE(layer->focusable());
    ASSERT_EQ(layer->child_count(), 3u); // two cards plus `+1 more`
    for (std::size_t index = 0; index < layer->child_count(); ++index) {
        EXPECT_FALSE(layer->child_widget(index)->focusable());
    }
    const nlohmann::json accessibility = center->inspect()["accessibility"];
    ASSERT_EQ(accessibility["notifications"].size(), 2u);
    EXPECT_EQ(accessibility["notifications"][0]["role"], "status");
    EXPECT_EQ(accessibility["notifications"][1]["role"], "alert");

    clock.advance_ms(1000);
    EXPECT_EQ(scheduler.run_due(), 2u);
    drain();
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(center->overflow_count(), 1u);
    EXPECT_EQ(event_count("notification.expired"), 2u);
    EXPECT_EQ(focus.focused(), focused);
    EXPECT_EQ(root->arranged_rect(), base_frame);

    EXPECT_EQ(center->dismiss_all(), 0u);
    drain();
    EXPECT_EQ(center->overflow_count(), 0u);
    EXPECT_EQ(tree->find(center->overlay_root_id()), nullptr);
}

TEST_F(NotificationFixture,
       PolicyDecisionGuardCommandsAndExplicitHistoryFocusScope) {
    center->set_duration_seconds(0.0);
    center->set_muted_severities(nlohmann::json::array({"warning"}));
    const events::Node* focused = focus.focused();

    const NotificationPostResult muted = center->post(
        {"Expected warning", NotificationSeverity::Warning, false, false});
    EXPECT_EQ(muted.status, NotificationPostStatus::Muted);
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(focus.focused(), focused);

    const NotificationPostResult rejected = center->post(
        {"Choose an action", NotificationSeverity::Critical, true, true});
    EXPECT_EQ(rejected.status, NotificationPostStatus::RequiresDialog);
    EXPECT_EQ(center->history_count(), 1u);
    ASSERT_FALSE(diagnostics.empty());
    EXPECT_NE(diagnostics.back().find("use Dialog"), std::string::npos);

    const NotificationPostResult visible = center->post(
        {"Persistent", NotificationSeverity::Info, false, false});
    ASSERT_EQ(visible.status, NotificationPostStatus::Visible);
    drain();
    EXPECT_EQ(focus.focused(), focused);

    commands::CommandContext context;
    context.target = center;
    const commands::CommandResult dismissed = commands.invoke(
        "notifications.dismiss", {{"id", visible.id}}, context);
    EXPECT_EQ(dismissed.status, commands::CommandStatus::Completed);
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(event_count("notification.acknowledged"), 1u);

    const commands::CommandResult history = commands.invoke(
        "notifications.open_history", nlohmann::json::object(), context);
    EXPECT_EQ(history.status, commands::CommandStatus::Completed);
    drain();
    auto* dialog =
        dynamic_cast<Dialog*>(tree->find(center->history_dialog_id()));
    ASSERT_NE(dialog, nullptr);
    EXPECT_TRUE(dialog->is_open());
    EXPECT_TRUE(center->history_open());
    EXPECT_NE(focus.focused(), focused);
    ASSERT_NE(focus.active_scope(), nullptr);
    EXPECT_EQ(focus.active_scope()->id, dialog->overlay_root_id());

    EXPECT_TRUE(dialog->cancel("test-close"));
    drain();
    EXPECT_FALSE(center->history_open());
    EXPECT_EQ(tree->find(center->history_dialog_id()), nullptr);
    EXPECT_EQ(focus.focused(), focused);
}

TEST_F(NotificationFixture, TitledNotificationsPrefixCardsAndPersist) {
    const NotificationPostResult plain = center->post(
        {"Connected", NotificationSeverity::Success, false, false});
    ASSERT_EQ(plain.status, NotificationPostStatus::Visible);
    const NotificationPostResult titled = center->post(
        {"Build finished", NotificationSeverity::Success, false, false,
         "ci", std::optional<std::int64_t>(250)});
    ASSERT_EQ(titled.status, NotificationPostStatus::Visible);

    drain();
    Widget* layer = tree->find(center->overlay_root_id());
    ASSERT_NE(layer, nullptr);
    ASSERT_EQ(layer->child_count(), 2u);
    const nlohmann::json plain_card =
        layer->child_widget(0)->inspect()["notification"];
    EXPECT_TRUE(plain_card["title"].is_null());
    EXPECT_EQ(plain_card["message"], "Connected");
    const nlohmann::json titled_card =
        layer->child_widget(1)->inspect()["notification"];
    EXPECT_EQ(titled_card["title"], "ci");
    EXPECT_EQ(titled_card["message"], "Build finished");
    EXPECT_EQ(center->inspect()["accessibility"]["notifications"][1]["title"],
              "ci");

    ASSERT_EQ(center->history_count(), 2u);
    EXPECT_EQ(center->history_json()[0]["title"], "");
    EXPECT_EQ(center->history_json()[1]["title"], "ci");
    EXPECT_EQ(center->history_json()[1]["status"], "visible");
    EXPECT_NE(center->history_text().find("ci: Build finished [visible]"),
              std::string::npos);

    ASSERT_TRUE(center->open_history());
    drain();
    auto* history =
        dynamic_cast<Dialog*>(tree->find(center->history_dialog_id()));
    ASSERT_NE(history, nullptr);
    EXPECT_NE(history->body().find("ci: Build finished"), std::string::npos);
    EXPECT_TRUE(history->cancel("test-close"));
    drain();
    EXPECT_FALSE(center->history_open());

    const NotificationPostResult clamped = center->post(
        {"clamped", NotificationSeverity::Info, false, false,
         std::string(300, 'x'), std::nullopt});
    EXPECT_EQ(clamped.status, NotificationPostStatus::Overflowed);
    EXPECT_EQ(center->history_json()[2]["title"].get<std::string>().size(),
              kMaxNotificationTitleBytes);

    center->set_muted_severities(nlohmann::json::array({"warning"}));
    const NotificationPostResult muted = center->post(
        {"quiet ops", NotificationSeverity::Warning, false, false, "ops",
         std::nullopt});
    EXPECT_EQ(muted.status, NotificationPostStatus::Muted);
    EXPECT_EQ(center->active_count(), 2u);
    EXPECT_EQ(center->history_json()[3]["title"], "ops");
    EXPECT_EQ(center->history_json()[3]["status"], "muted");

    clock.advance_ms(250);
    EXPECT_EQ(scheduler.run_due(), 1u);
    drain();
    EXPECT_EQ(center->active_count(), 1u);
    EXPECT_EQ(center->active_ids().front(), plain.id);
    EXPECT_EQ(center->history_json()[1]["status"], "expired");
    EXPECT_EQ(center->history_json()[1]["title"], "ci");

    clock.advance_ms(1000);
    EXPECT_EQ(scheduler.run_due(), 1u);
    drain();
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(center->history_json()[0]["status"], "expired");
}

TEST_F(NotificationFixture, PerRecordDurationOverridesCenterAndZeroPersists) {
    center->set_max_visible(4);
    const NotificationPostResult quick = center->post(
        {"flash", NotificationSeverity::Info, false, false, "",
         std::optional<std::int64_t>(250)});
    ASSERT_EQ(quick.status, NotificationPostStatus::Visible);
    const NotificationPostResult persistent = center->post(
        {"stay", NotificationSeverity::Info, false, false, "",
         std::optional<std::int64_t>(0)});
    ASSERT_EQ(persistent.status, NotificationPostStatus::Visible);
    EXPECT_EQ(center->active_count(), 2u);

    clock.advance_ms(250);
    EXPECT_EQ(scheduler.run_due(), 1u);
    drain();
    EXPECT_EQ(center->active_count(), 1u);
    ASSERT_EQ(center->active_ids().size(), 1u);
    EXPECT_EQ(center->active_ids().front(), persistent.id);

    // The center-level 1.0 s duration never reaches the persistent record.
    clock.advance_ms(1000);
    EXPECT_EQ(scheduler.run_due(), 0u);
    drain();
    EXPECT_EQ(center->active_count(), 1u);

    // A request without an override still follows the center property.
    const NotificationPostResult inherited = center->post(
        {"inherited", NotificationSeverity::Info, false, false});
    ASSERT_EQ(inherited.status, NotificationPostStatus::Visible);
    clock.advance_ms(1000);
    EXPECT_EQ(scheduler.run_due(), 1u);
    drain();
    EXPECT_EQ(center->active_count(), 1u);
    EXPECT_EQ(center->active_ids().front(), persistent.id);

    EXPECT_TRUE(center->acknowledge(persistent.id, "test"));
    drain();
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(center->history_json()[1]["status"], "acknowledged");
}

TEST(StatusBar, RefreshCommandTraversesBindingGraphIntoProviderManager) {
    VirtualClock clock;
    Application application{"status-refresh", clock};
    data::ProviderManager providers{application};
    data::ModelRegistry models{application};
    data::WidgetBindingRegistry widgets;
    auto transforms = data::TransformRegistry::with_builtins();
    data::BindingEngine bindings{
        application, data::BindingContext{&providers, &models, &widgets},
        transforms};
    int polls = 0;
    data::ProviderConfig provider_config;
    provider_config.id = "status-feed";
    provider_config.run_on_start = false;
    provider_config.initial_delay_ms = 60000;
    provider_config.jitter = 0.0;
    providers.add(std::make_unique<data::CallableProvider>(
        std::move(provider_config), [&polls] {
            ++polls;
            return data::PollResult::good(nlohmann::json::array(
                {{{"id", "health"}, {"text", "ready"}}}));
        }));

    EventEmitter emitter{[&application] { return application.next_sequence(); },
                         clock, "status-test"};
    commands::CommandRegistry commands{emitter};
    WidgetTree::Config tree_config;
    tree_config.queue = &application.queue();
    tree_config.scheduler = &application.scheduler();
    tree_config.commands = &commands;
    tree_config.bindings = &bindings;
    tree_config.providers = &providers;
    WidgetTree tree{std::move(tree_config)};

    auto owner = std::make_unique<StatusBar>(config("status"));
    StatusBar* status = owner.get();
    widgets.register_widget("status", status);
    widgets.expose("status", "fields",
                   data::make_property_adapter(status->fields_property()));
    data::BindingDeclaration declaration;
    declaration.id = "status-binding";
    declaration.source = "provider:status-feed";
    declaration.target = "widget:status.fields";
    bindings.add(std::move(declaration));
    tree.mount_root(std::move(owner));
    application.drain(4096);

    commands::CommandContext context;
    context.target = status;
    const commands::CommandResult result = commands.invoke(
        "status.refresh", nlohmann::json::object(), context);
    EXPECT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_EQ(result.value["accepted"], 1);
    EXPECT_EQ(result.value["failed"], 0);
    EXPECT_EQ(result.value["providers"][0]["id"], "status-feed");
    ASSERT_TRUE(test_support::wait_until(
        application, [&] { return polls == 1; }));
    ASSERT_TRUE(test_support::wait_until(
        application, [&] { return status->field_specs().size() == 1; }));
    ASSERT_EQ(status->field_specs().size(), 1u);
    EXPECT_EQ(status->field_specs()[0].text, "ready");
}

} // namespace
} // namespace avui::widgets::test

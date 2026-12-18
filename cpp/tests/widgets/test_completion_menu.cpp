// Completion menu (AVUI-WID-061): ChoiceSurface popup with bounded height and
// scrolling, consuming the shared completion service (WID-060).
#include <gtest/gtest.h>

#include <algorithm>
#include <cstdio>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/completion_menu.hpp>

namespace avui::widgets::test {
namespace {

using input::CompletionCandidate;
using input::CompletionOutcome;
using input::CompletionRequest;
using input::CompletionResult;
using input::CompletionService;
using Sink = input::CompletionRegistry::Sink;
using Cancel = input::CompletionRegistry::Cancel;
using Adapter = input::CompletionRegistry::Adapter;

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

// Adapter that captures (request, sink) for later scripted delivery.
struct Capture {
    std::vector<std::pair<CompletionRequest, Sink>> calls;

    Cancel operator()(const CompletionRequest& request, Sink sink) {
        calls.emplace_back(request, std::move(sink));
        return {};
    }
};

Capture* capture_of(Capture& capture) { return &capture; }

Adapter capture_adapter(Capture* capture) {
    return [capture](const CompletionRequest& request, Sink sink) {
        return (*capture)(request, std::move(sink));
    };
}

Adapter constant_adapter(std::vector<std::string> texts) {
    return [texts = std::move(texts)](const CompletionRequest&,
                                      Sink sink) {
        std::vector<CompletionCandidate> candidates;
        for (const std::string& text : texts) {
            candidates.emplace_back(text);
        }
        sink(CompletionResult::success(std::move(candidates)));
        return Cancel{};
    };
}

Adapter hang_adapter() {
    return [](const CompletionRequest&, Sink) { return Cancel{}; };
}

Adapter raise_adapter() {
    return [](const CompletionRequest&,
               Sink) -> Cancel { throw std::runtime_error("menu provider exploded"); };
}

template <typename Fn>
std::optional<std::string> thrown_message(Fn fn) {
    try {
        fn();
    } catch (const std::exception& error) {
        return std::string(error.what());
    }
    return std::nullopt;
}

struct MenuHarness {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "completion-menu-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    std::optional<CompletionService> service;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<Capture> owned_capture;
    Capture* capture = nullptr;
    std::unique_ptr<WidgetTree> tree;
    CompletionMenu* menu = nullptr;

    Event key(const std::string& name) {
        return emitter.emit("input.key.pressed", {{"key", name},
                                                  {"repeat", false}});
    }

    void drain() {
        queue.drain();
        queue.drain();
    }

    std::pair<std::size_t, std::vector<std::string>> accessible_keys() const {
        const nlohmann::json report = menu->inspect();
        std::vector<std::string> keys;
        for (const nlohmann::json& item :
             report.at("accessibility").at("items")) {
            keys.push_back(item.at("key").get<std::string>());
        }
        return {report.at("choice").at("visible_items").get<std::size_t>(),
                keys};
    }
};

std::unique_ptr<MenuHarness>
menu_harness(Adapter adapter = nullptr, Capture* capture = nullptr,
            std::optional<CompletionMenuConfig> menu_config = std::nullopt,
            std::optional<CompletionService> service = std::nullopt,
            const std::string& adapter_name = "corpus.menu") {
    auto harness = std::make_unique<MenuHarness>();
    harness->capture = capture;
    harness->router.set_focus_manager(&harness->focus);
    if (!service.has_value()) {
        input::CompletionRegistry registry;
        bool capture_is_adapter = false;
        if (!adapter && capture == nullptr) {
            harness->owned_capture = std::make_unique<Capture>();
            harness->capture = capture = harness->owned_capture.get();
        }
        if (!adapter && capture != nullptr) {
            adapter = capture_adapter(capture);
            capture_is_adapter = true;
        }
        if (adapter) {
            registry.add({adapter_name, "menu.provider", adapter});
        }
        if (capture != nullptr && !capture_is_adapter) {
            registry.add({adapter_name + "-capture", "menu.provider",
                          capture_adapter(capture)});
        }
        harness->service.emplace(std::move(registry));
    } else {
        harness->service = std::move(service);
    }
    WidgetTree::Config tree_config;
    tree_config.queue = &harness->queue;
    tree_config.scheduler = &harness->scheduler;
    tree_config.commands = &harness->commands;
    tree_config.router = &harness->router;
    tree_config.focus = &harness->focus;
    tree_config.emitter = &harness->emitter;
    tree_config.widget_event_sink = [&events = harness->widget_events](
                                       const Event& event) {
        events.push_back(event);
    };
    tree_config.diagnostic_sink = [&messages = harness->diagnostics](
                                     std::string message) {
        messages.push_back(std::move(message));
    };
    tree_config.completion_service = &*harness->service;
    harness->tree = std::make_unique<WidgetTree>(std::move(tree_config));
    const CompletionMenuConfig selected =
        menu_config.value_or(CompletionMenuConfig{adapter_name});
    auto owner = std::make_unique<CompletionMenu>(config("menu"), selected);
    harness->menu = owner.get();
    harness->tree->mount_root(std::move(owner));
    layout::LayoutContext context;
    harness->menu->measure(context, Size{20, 1});
    harness->menu->arrange(context, Rect{1, 1, 20, 1});
    harness->queue.drain();
    harness->focus.push_scope(focus::ScopeConfig{"main", harness->menu});
    EXPECT_TRUE(harness->focus.request_focus(*harness->menu, "test"));
    return harness;
}

std::vector<Event> events_of_type(const std::vector<Event>& events,
                                 const std::string& name) {
    std::vector<Event> selected;
    for (const Event& event : events) {
        if (event.type == name) {
            selected.push_back(event);
        }
    }
    return selected;
}

bool any_diagnostic(const std::vector<std::string>& diagnostics,
                    const std::string& needle) {
    return std::any_of(diagnostics.begin(), diagnostics.end(),
                       [&needle](const std::string& message) {
                           return message.find(needle) !=
                                  std::string::npos;
                       });
}

TEST(CompletionMenu, ConfigAndPropertiesAreBounded) {
    const auto adapter_error = thrown_message([] {
        CompletionMenuConfig bad;
        bad.completion_adapter = "bad name";
        CompletionMenu(config("menu"), bad);
    });
    ASSERT_TRUE(adapter_error.has_value());
    EXPECT_NE(adapter_error->find("stable name"), std::string::npos);
    const auto budget_error = thrown_message([] {
        CompletionMenuConfig bad;
        bad.completion_budget_ms = 0;
        CompletionMenu(config("menu"), bad);
    });
    ASSERT_TRUE(budget_error.has_value());
    EXPECT_NE(budget_error->find("completion_budget_ms"), std::string::npos);
    const auto candidate_error = thrown_message([] {
        CompletionMenuConfig bad;
        bad.completion_candidates = 1001;
        CompletionMenu(config("menu"), bad);
    });
    ASSERT_TRUE(candidate_error.has_value());
    EXPECT_NE(candidate_error->find("completion_candidates"),
              std::string::npos);

    auto harness = menu_harness(constant_adapter({"a"}));
    EXPECT_EQ(harness->menu->completion_budget_ms(), 200);
    EXPECT_EQ(harness->menu->completion_candidates(), 200u);
    EXPECT_EQ(harness->menu->completion_adapter(), "corpus.menu");
    // Config-eligible properties mirror the composer's declarative seam.
    EXPECT_TRUE(harness->menu->properties().assign_config(
        "completion_budget_ms", 5000));
    EXPECT_EQ(harness->menu->completion_budget_ms(), 5000);
    const auto over_budget = thrown_message([&harness] {
        harness->menu->properties().assign_config("completion_budget_ms",
                                                  5001);
    });
    ASSERT_TRUE(over_budget.has_value());
    EXPECT_NE(over_budget->find("completion_budget_ms"), std::string::npos);
    const auto zero_candidates = thrown_message([&harness] {
        harness->menu->set_completion_candidates(0);
    });
    ASSERT_TRUE(zero_candidates.has_value());
    EXPECT_NE(zero_candidates->find("completion_candidates"),
              std::string::npos);
    EXPECT_EQ(harness->menu->completion_adapter(), "corpus.menu");
    // Setting the same value is an unchanged no-op; a new name lands.
    EXPECT_FALSE(harness->menu->set_completion_adapter("corpus.menu"));
    EXPECT_TRUE(harness->menu->set_completion_adapter("other.name"));
    EXPECT_EQ(harness->menu->completion_adapter(), "other.name");
}

TEST(CompletionMenu, OpensWithCandidatesBoundedHeightAndScrolling) {
    std::vector<std::string> labels;
    for (int index = 0; index < 20; ++index) {
        char buffer[16];
        std::snprintf(buffer, sizeof(buffer), "item-%02d", index);
        labels.emplace_back(buffer);
    }
    auto harness = menu_harness(constant_adapter(labels));
    CompletionMenu& menu = *harness->menu;
    EXPECT_TRUE(menu.request_completion("ite"));
    harness->drain();
    EXPECT_TRUE(menu.popup_open());
    EXPECT_EQ(harness->focus.trap_state(), focus::TrapState::TRAPPED);
    // The model holds every candidate, but the popup paints a bounded window.
    auto [visible, accessible] = harness->accessible_keys();
    EXPECT_EQ(visible, 20u);
    EXPECT_EQ(accessible.size(), static_cast<std::size_t>(kMaxPopupRows));
    EXPECT_EQ(accessible[0], "0");
    // Scrolling: driving the cursor past the bounded window advances it.
    for (int step = 0; step < 15; ++step) {
        harness->router.dispatch_input(harness->key("Down"));
        harness->drain();
    }
    std::tie(visible, accessible) = harness->accessible_keys();
    EXPECT_EQ(visible, 20u);
    EXPECT_EQ(accessible.size(), static_cast<std::size_t>(kMaxPopupRows));
    EXPECT_EQ(accessible[0], "4") << "popup window did not scroll with cursor";
    const nlohmann::json report = menu.inspect().at("choice");
    EXPECT_TRUE(report.at("open").get<bool>());
    EXPECT_EQ(report.at("visible_items").get<std::size_t>(), 20u);
    EXPECT_TRUE(menu.dismiss_popup());
    EXPECT_FALSE(menu.popup_open());
}

TEST(CompletionMenu, AcceptEmitsInvokedAndAcceptedEvents) {
    auto harness =
        menu_harness(constant_adapter({"alpha", "beta", "gamma"}));
    CompletionMenu& menu = *harness->menu;
    EXPECT_TRUE(menu.request_completion("a"));
    harness->drain();
    EXPECT_TRUE(menu.popup_open());
    harness->router.dispatch_input(harness->key("Down"));
    harness->drain();
    harness->router.dispatch_input(harness->key("Enter"));
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    const auto invoked =
        events_of_type(harness->widget_events, "menu.invoked");
    const auto accepted =
        events_of_type(harness->widget_events, "completion.accepted");
    ASSERT_EQ(invoked.size(), 1u);
    EXPECT_EQ(invoked[0].payload.at("key"), "1");
    ASSERT_EQ(accepted.size(), 1u);
    EXPECT_EQ(accepted[0].payload,
              (nlohmann::json{{"key", "1"},
                               {"text", "beta"},
                               {"detail", ""},
                               {"index", 1}}));
}

TEST(CompletionMenu, CarriesCandidateDetailRecords) {
    Adapter adapter = [](const CompletionRequest&, Sink sink) {
        sink(CompletionResult::success(
            {CompletionCandidate("alpha", "first choice"),
             CompletionCandidate("beta", "second choice")}));
        return Cancel{};
    };
    auto harness = menu_harness(adapter);
    CompletionMenu& menu = *harness->menu;
    EXPECT_TRUE(menu.request_completion("a"));
    harness->drain();
    EXPECT_TRUE(menu.popup_open());
    ASSERT_EQ(menu.model().size(), 2u);
    EXPECT_EQ(menu.model().at(0).at("detail"), "first choice");
    EXPECT_EQ(menu.model().at(1).at("detail"), "second choice");
    harness->router.dispatch_input(harness->key("Enter"));
    harness->drain();
    const auto accepted =
        events_of_type(harness->widget_events, "completion.accepted");
    ASSERT_EQ(accepted.size(), 1u);
    EXPECT_EQ(accepted[0].payload.at("text"), "alpha");
    EXPECT_EQ(accepted[0].payload.at("detail"), "first choice");
}

TEST(CompletionMenu, StaysClosedOnDeadlineFailure) {
    auto harness = menu_harness(hang_adapter(), nullptr,
                                CompletionMenuConfig{"corpus.menu", 50});
    CompletionMenu& menu = *harness->menu;
    EXPECT_TRUE(menu.request_completion("slow"));
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    harness->clock.advance_ms(60);
    harness->scheduler.run_due();
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    const std::optional<Error>& failure = menu.completion_failure();
    ASSERT_TRUE(failure.has_value());
    EXPECT_EQ(failure->code(), input::kCompletionDeadlineCode);
    EXPECT_EQ(failure->context().at("provider_id"), "menu.provider");
    EXPECT_EQ(failure->context().at("budget_ms"), 50);
    EXPECT_TRUE(
        events_of_type(harness->widget_events, "completion.accepted").empty());
    EXPECT_NE(failure->serialize().find("completion-deadline"),
              std::string::npos);
}

TEST(CompletionMenu, StaysClosedOnProviderFailure) {
    auto harness = menu_harness(raise_adapter());
    CompletionMenu& menu = *harness->menu;
    EXPECT_FALSE(menu.request_completion("boom"));
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    const std::optional<Error>& failure = menu.completion_failure();
    ASSERT_TRUE(failure.has_value());
    EXPECT_EQ(failure->code(), input::kCompletionProviderFailedCode);
    EXPECT_TRUE(
        events_of_type(harness->widget_events, "completion.accepted").empty());
}

TEST(CompletionMenu, StaysClosedWithoutCandidates) {
    auto harness = menu_harness(constant_adapter({}));
    CompletionMenu& menu = *harness->menu;
    EXPECT_TRUE(menu.request_completion("zzz"));
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    EXPECT_EQ(menu.model().size(), 0u);
}

TEST(CompletionMenu, RequiresServiceAndRegisteredAdapter) {
    // An empty service mounts cleanly but accepts no requests.
    auto harness = menu_harness(nullptr, nullptr, std::nullopt,
                                CompletionService());
    CompletionMenu& menu = *harness->menu;
    EXPECT_NE(menu.completion_session(), nullptr);
    EXPECT_FALSE(menu.request_completion("q"));
    harness->drain();
    EXPECT_TRUE(
        any_diagnostic(harness->diagnostics, "did not accept the request"));
    // A tree without any completion service diagnoses on mount.
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t seq = 0;
    EventEmitter emitter{[&seq] { return ++seq; }, clock, "menu-no-service"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    router.set_focus_manager(&focus);
    std::vector<std::string> diagnostics;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.focus = &focus;
    tree_config.diagnostic_sink = [&diagnostics](std::string message) {
        diagnostics.push_back(std::move(message));
    };
    WidgetTree tree(std::move(tree_config));
    auto owner = std::make_unique<CompletionMenu>(config("menu"));
    CompletionMenu* serviceless = owner.get();
    tree.mount_root(std::move(owner));
    queue.drain();
    EXPECT_EQ(serviceless->completion_session(), nullptr);
    EXPECT_FALSE(serviceless->request_completion("q"));
    EXPECT_TRUE(any_diagnostic(diagnostics, "completion service"));
}

TEST(CompletionMenu, SupersededRequestDropsStaleResult) {
    Capture capture;
    auto harness = menu_harness(nullptr, capture_of(capture));
    CompletionMenu& menu = *harness->menu;
    EXPECT_TRUE(menu.request_completion("first"));
    EXPECT_TRUE(menu.request_completion("second"));
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    ASSERT_EQ(capture.calls.size(), 2u);
    Sink first_sink = capture.calls[0].second;
    Sink second_sink = capture.calls[1].second;
    first_sink(CompletionResult::success({CompletionCandidate("stale")}));
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    second_sink(CompletionResult::success({CompletionCandidate("fresh")}));
    harness->drain();
    EXPECT_TRUE(menu.popup_open());
    ASSERT_EQ(menu.model().size(), 1u);
    EXPECT_EQ(menu.model().at(0).at("label"), "fresh");
}

TEST(CompletionMenu, OpenPopupDismissedWhenNewRequestIssued) {
    Capture capture;
    auto harness =
        menu_harness(constant_adapter({"alpha", "beta"}),
                      capture_of(capture));
    CompletionMenu& menu = *harness->menu;
    EXPECT_TRUE(menu.request_completion("a"));
    harness->drain();
    EXPECT_TRUE(menu.popup_open());
    // A new request supersedes: the popup closes and stays closed until a
    // fresh result arrives.
    EXPECT_TRUE(menu.set_completion_adapter("corpus.menu-capture"));
    EXPECT_TRUE(menu.request_completion("al"));
    harness->drain();
    EXPECT_FALSE(menu.popup_open());
    Sink sink = capture.calls.back().second;
    sink(CompletionResult::success({CompletionCandidate("alpha")}));
    harness->drain();
    EXPECT_TRUE(menu.popup_open());
}

TEST(CompletionMenu, UnmountAndDisposeCloseTheSession) {
    Capture capture;
    auto harness = menu_harness(nullptr, capture_of(capture));
    CompletionMenu& menu = *harness->menu;
    std::shared_ptr<const input::CompletionSession> session =
        menu.completion_session();
    ASSERT_NE(session, nullptr);
    EXPECT_TRUE(menu.request_completion("q"));
    EXPECT_TRUE(session->pending_request_id().has_value());
    std::unique_ptr<Widget> removed = harness->tree->unmount("menu");
    ASSERT_NE(removed, nullptr);
    harness->drain();
    EXPECT_FALSE(session->pending_request_id().has_value());
    EXPECT_FALSE(session->closed());
    menu.on_dispose();
    EXPECT_TRUE(session->closed());
}

} // namespace
} // namespace avui::widgets::test

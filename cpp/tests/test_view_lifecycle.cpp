// View lifecycle registry — AVUI-RUN-027/028/043.
#include <gtest/gtest.h>

#include <array>
#include <map>
#include <limits>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/runtime/application.hpp>

namespace {

using avui::ViewLifecycleMode;
using avui::ViewState;

void reach(avui::ViewRegistry& views, ViewState state) {
    switch (state) {
    case ViewState::INACTIVE:
        return;
    case ViewState::AVAILABLE:
        views.transition("view", ViewState::AVAILABLE, "warm");
        return;
    case ViewState::ACTIVE:
        views.transition("view", ViewState::AVAILABLE, "warm");
        views.activate("view", "show");
        return;
    case ViewState::UNAVAILABLE:
        views.transition("view", ViewState::UNAVAILABLE, "failed");
        return;
    case ViewState::WIP:
        views.begin_wip("view", "loading");
        return;
    case ViewState::TERMINATED:
        views.terminate("view", "done");
        return;
    }
}

TEST(ViewLifecycle, FullModeImplementsTheExactSixStateMatrix) {
    const std::array<ViewState, 6> states = {
        ViewState::ACTIVE,      ViewState::AVAILABLE,
        ViewState::UNAVAILABLE, ViewState::INACTIVE,
        ViewState::WIP,         ViewState::TERMINATED};
    const std::map<ViewState, std::set<ViewState>> expected = {
        {ViewState::ACTIVE,
         {ViewState::AVAILABLE, ViewState::UNAVAILABLE,
          ViewState::INACTIVE, ViewState::WIP, ViewState::TERMINATED}},
        {ViewState::AVAILABLE,
         {ViewState::ACTIVE, ViewState::UNAVAILABLE, ViewState::INACTIVE,
          ViewState::WIP, ViewState::TERMINATED}},
        {ViewState::UNAVAILABLE,
         {ViewState::AVAILABLE, ViewState::INACTIVE, ViewState::WIP,
          ViewState::TERMINATED}},
        {ViewState::INACTIVE,
         {ViewState::AVAILABLE, ViewState::UNAVAILABLE, ViewState::WIP,
          ViewState::TERMINATED}},
        {ViewState::WIP,
         {ViewState::AVAILABLE, ViewState::UNAVAILABLE,
          ViewState::TERMINATED}},
        {ViewState::TERMINATED, {}},
    };

    for (const ViewState source : states) {
        avui::VirtualClock clock;
        avui::Application app("matrix", clock);
        auto& views = app.views();
        views.set_mode(ViewLifecycleMode::IsolationWarmth);
        views.add("view");
        reach(views, source);
        ASSERT_EQ(views.state("view"), source);
        for (const ViewState target : states) {
            EXPECT_EQ(views.can_transition("view", target),
                      expected.at(source).count(target) != 0)
                << "from " << avui::to_string(source) << " to "
                << avui::to_string(target);
        }
    }

    avui::VirtualClock clock;
    avui::Application app("guard", clock);
    app.views().set_mode(ViewLifecycleMode::IsolationWarmth);
    app.views().add("cold");
    try {
        app.views().activate("cold", "illegal direct activation");
        FAIL() << "expected typed two-step activation failure";
    } catch (const avui::ViewLifecycleError& error) {
        EXPECT_EQ(error.view_id(), "cold");
        EXPECT_EQ(error.current_state(), ViewState::INACTIVE);
        EXPECT_EQ(error.target_state(), ViewState::ACTIVE);
        EXPECT_EQ(error.mode(), ViewLifecycleMode::IsolationWarmth);
    }
}

TEST(ViewLifecycle, AtomicSwitchPublishesAfterBothStatesAndDamagesOnce) {
    avui::VirtualClock clock;
    avui::Application app("switch", clock);
    auto& views = app.views();
    views.set_mode(ViewLifecycleMode::IsolationWarmth);
    views.add("alpha", {{"focus", "search"},
                        {"scroll", {{"results", 17}}},
                        {"selection", {"row-4"}},
                        {"filters", {{"status", "open"}}}});
    views.add("beta", {{"focus", "log-search"},
                       {"scroll", {{"lines", 320}}},
                       {"selection", nlohmann::json::array({"line-319"})},
                       {"filters", {{"worker", "indexer"}}}});
    views.transition("alpha", ViewState::AVAILABLE, "warm alpha");
    views.transition("beta", ViewState::AVAILABLE, "warm beta");

    int damage = 0;
    views.set_full_damage_sink([&] { ++damage; });
    ASSERT_TRUE(views.activate("alpha", "initial view"));
    EXPECT_EQ(damage, 1);

    bool observers_saw_atomic_state = true;
    std::vector<std::string> observed;
    views.add_event_observer([&](const avui::Event& event) {
        observed.push_back(event.type);
        observers_saw_atomic_state = observers_saw_atomic_state &&
                                     views.state("alpha") ==
                                         ViewState::AVAILABLE &&
                                     views.state("beta") == ViewState::ACTIVE;
    });
    views.add_event_observer(
        [](const avui::Event&) { throw std::runtime_error("hostile observer"); });

    ASSERT_TRUE(views.activate("beta", "switch tabs"));
    EXPECT_EQ(damage, 2); // exactly one additional full-damage request
    EXPECT_TRUE(observers_saw_atomic_state);
    EXPECT_EQ(views.active_view(), std::optional<std::string>("beta"));
    EXPECT_EQ(views.state("alpha"), ViewState::AVAILABLE);
    EXPECT_EQ(views.state("beta"), ViewState::ACTIVE);
    EXPECT_EQ(observed,
              (std::vector<std::string>{"view.state.changed",
                                        "view.deactivated",
                                        "view.state.changed",
                                        "view.activated"}));
    EXPECT_EQ(views.observer_failures(), 4u);

    const auto& events = views.event_history();
    ASSERT_GE(events.size(), 8u);
    for (std::size_t index = events.size() - 4; index + 1 < events.size();
         ++index) {
        EXPECT_LT(events[index].seq, events[index + 1].seq);
    }
    const avui::Event& activated = events.back();
    EXPECT_EQ(activated.target, "avui://app/switch/view/beta");
    EXPECT_EQ(activated.payload.at("state"), "ACTIVE");
    EXPECT_EQ(activated.payload.at("sequence"), activated.seq);

    views.mark_worker_died("beta", "worker exited");
    EXPECT_EQ(views.state("beta"), ViewState::UNAVAILABLE);
    EXPECT_EQ(views.availability("beta"), avui::Availability::UNAVAILABLE);
    EXPECT_TRUE(views.stale("beta"));
    EXPECT_EQ(views.retained_state("beta").at("focus"), "log-search");
    EXPECT_EQ(views.event_history().back().type, "view.worker.died");
    views.transition("beta", ViewState::INACTIVE, "reap failed worker");
    EXPECT_FALSE(views.stale("beta"));
    EXPECT_EQ(views.retained_state("beta")["scroll"]["lines"], 320);
}

TEST(ViewLifecycle, FullDamageSinkMayRemoveItselfDuringDelivery) {
    avui::VirtualClock clock;
    avui::Application app("damage", clock);
    auto& views = app.views();
    views.set_mode(ViewLifecycleMode::IsolationWarmth);
    views.add("alpha");
    views.transition("alpha", ViewState::AVAILABLE, "warm");

    std::size_t calls = 0;
    auto lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_lifetime = lifetime;
    views.set_full_damage_sink(
        [&views, &calls, held = lifetime, weak_lifetime] {
            ++calls;
            views.set_full_damage_sink({});
            EXPECT_FALSE(weak_lifetime.expired());
            EXPECT_EQ(*held, 1);
        });
    lifetime.reset();

    EXPECT_TRUE(views.activate("alpha", "show"));
    EXPECT_EQ(calls, 1u);
    EXPECT_TRUE(weak_lifetime.expired());
}

TEST(ViewLifecycle, WipDeadlineIsMonotonicAndFailsRetainedStateClosed) {
    avui::VirtualClock clock;
    avui::Application app("wip", clock);
    auto& views = app.views();
    views.set_mode(ViewLifecycleMode::IsolationWarmth);
    views.set_wip_timeout_ms(100);
    views.add("report", {{"last_model", {{"rows", 42}}}});
    views.begin_wip("report", "refreshing model");

    EXPECT_EQ(views.state("report"), ViewState::WIP);
    EXPECT_EQ(views.availability("report"), avui::Availability::LOADING);
    EXPECT_EQ(views.inspect()["views"][0]["wip_deadline_ms"], 100);
    clock.advance_ms(99);
    EXPECT_EQ(app.drain_once(), 0u);
    EXPECT_EQ(views.state("report"), ViewState::WIP);
    clock.advance_ms(1);
    EXPECT_EQ(app.drain_once(), 1u);

    EXPECT_EQ(views.state("report"), ViewState::UNAVAILABLE);
    EXPECT_TRUE(views.stale("report"));
    EXPECT_EQ(views.retained_state("report")["last_model"]["rows"], 42);
    EXPECT_EQ(views.event_history().back().type, "view.wip.timeout");
    EXPECT_EQ(views.inspect()["views"][0]["wip_deadline_ms"], nullptr);
    EXPECT_THROW(views.complete_wip("report", "too late"),
                 avui::ViewLifecycleError);
    EXPECT_THROW(views.fail_wip("report", "also too late"),
                 avui::ViewLifecycleError);
}

TEST(ViewLifecycle, PresentationScopeSuppressesAndRemovesOwnedTimers) {
    avui::VirtualClock clock;
    avui::Application app("view-scope", clock);
    auto& views = app.views();
    views.add("report");
    avui::Scope& scope = views.lifecycle_scope("report");
    int fired = 0;
    (void)app.scheduler().call_later(50, [&] { ++fired; }, &scope);
    (void)app.scheduler().call_later(100, [&] { ++fired; }, &scope);

    views.terminate("report", "closed");
    EXPECT_TRUE(scope.cancel_requested());
    clock.advance_ms(50);
    (void)app.drain(64);
    EXPECT_EQ(fired, 0);
    EXPECT_EQ(app.scheduler().pending_count(), 1u);

    views.end_frame();
    EXPECT_TRUE(scope.torn_down());
    EXPECT_EQ(app.scheduler().pending_count(), 0u);
    EXPECT_FALSE(views.contains("report"));
}

TEST(ViewLifecycle, InProcessProfileUsesOnlyThreeStatesAndFrameBoundRemoval) {
    avui::VirtualClock clock;
    avui::Application app("local", clock);
    auto& views = app.views();
    views.add("main");
    views.add("other");

    EXPECT_TRUE(views.activate("main", "startup"));
    EXPECT_TRUE(views.activate("other", "navigate"));
    EXPECT_EQ(views.state("main"), ViewState::INACTIVE);
    EXPECT_EQ(views.state("other"), ViewState::ACTIVE);
    EXPECT_FALSE(views.can_transition("main", ViewState::AVAILABLE));

    views.mark_unavailable("main", "data source failed", true);
    EXPECT_EQ(views.state("main"), ViewState::INACTIVE);
    EXPECT_EQ(views.availability("main"), avui::Availability::ERROR);
    EXPECT_TRUE(views.stale("main"));
    views.begin_wip("main", "retrying");
    EXPECT_EQ(views.state("main"), ViewState::INACTIVE);
    EXPECT_EQ(views.availability("main"), avui::Availability::LOADING);
    views.complete_wip("main", "ready");
    EXPECT_EQ(views.availability("main"), avui::Availability::AVAILABLE);

    views.terminate("main", "closed");
    EXPECT_TRUE(views.contains("main"));
    EXPECT_EQ(views.state("main"), ViewState::TERMINATED);
    views.end_frame();
    EXPECT_FALSE(views.contains("main"));
    EXPECT_TRUE(views.contains("other"));
}

TEST(ViewLifecycle, RetainedStateIsExactBoundedJsonAndShutdownOwnsViews) {
    avui::VirtualClock clock;
    avui::Application app("bounds", clock);
    EXPECT_THROW(app.views().add(
                     "nan", {{"number", std::numeric_limits<double>::quiet_NaN()}}),
                 avui::ViewRegistryError);

    nlohmann::json nested = nlohmann::json::array();
    for (std::size_t depth = 0;
         depth <= avui::ViewRegistry::kMaxRetainedDepth; ++depth) {
        nested = nlohmann::json::array({std::move(nested)});
    }
    EXPECT_THROW(app.views().add("deep", {{"value", std::move(nested)}}),
                 avui::ViewRegistryError);

    app.views().add("main");
    app.views().activate("main", "startup");
    app.run_shutdown("never started");
    EXPECT_EQ(app.views().size(), 0u);
}

} // namespace

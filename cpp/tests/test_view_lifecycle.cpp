// View lifecycle registry — AVUI-RUN-027/028/043, DOM-010/011, RUN-047.
#include <gtest/gtest.h>

#include <algorithm>
#include <array>
#include <cstdint>
#include <fstream>
#include <map>
#include <limits>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>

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

nlohmann::json conformance_corpus() {
    std::ifstream input(std::string(AVUI_EVENT_DATA_DIR) +
                         "/event_conformance.json");
    return nlohmann::json::parse(input);
}

void assert_typed_mode_error(const avui::ViewModeError& error) {
    const nlohmann::json record = error.to_error_record();
    avui::Error::validate_error_record(record);
    EXPECT_EQ(record.at("code"), "runtime.view_mode_error");
    EXPECT_EQ(record.at("category"), "view");
}

template <typename Call>
void expect_view_mode_error(Call call, const std::string& fragment,
                           const nlohmann::json* expected_context = nullptr) {
    try {
        call();
    } catch (const avui::ViewModeError& error) {
        EXPECT_NE(std::string(error.what()).find(fragment), std::string::npos)
            << "message: " << error.what();
        assert_typed_mode_error(error);
        if (expected_context != nullptr) {
            EXPECT_EQ(error.context(), *expected_context)
                << error.context().dump();
        }
        return;
    } catch (const std::exception& error) {
        ADD_FAILURE() << "expected ViewModeError, got: " << error.what();
        return;
    }
    ADD_FAILURE() << "expected ViewModeError containing: " << fragment;
}

template <typename Call>
void expect_invalid_argument(Call call, const std::string& fragment) {
    try {
        call();
    } catch (const std::invalid_argument& error) {
        EXPECT_NE(std::string(error.what()).find(fragment), std::string::npos)
            << "message: " << error.what();
        return;
    } catch (const std::exception& error) {
        ADD_FAILURE() << "expected std::invalid_argument, got: "
                      << error.what();
        return;
    }
    ADD_FAILURE() << "expected std::invalid_argument containing: "
                  << fragment;
}

bool only_corpus_types(const std::vector<std::string>& seen,
                       const std::set<std::string>& valid_types) {
    const std::set<std::string> observed(seen.begin(), seen.end());
    return std::includes(valid_types.begin(), valid_types.end(),
                         observed.begin(), observed.end());
}

TEST(ViewLifecycle, NamedModesRegisterEnumerateAndRejectBadDeclarations) {
    avui::VirtualClock clock;
    avui::Application app("modes", clock);
    auto& views = app.views();
    views.set_mode(ViewLifecycleMode::IsolationWarmth);
    for (const std::string name : {"alpha", "beta"}) {
        views.add(name);
        views.transition(name, ViewState::AVAILABLE, "warm " + name);
    }

    views.add_mode("main", {"alpha", "beta"}, "alpha");
    EXPECT_TRUE(views.contains_mode("main"));
    EXPECT_FALSE(views.contains_mode("missing"));
    EXPECT_EQ(views.mode_views("main"),
              (std::vector<std::string>{"alpha", "beta"}));
    EXPECT_EQ(views.mode_default("main"), "alpha");
    EXPECT_EQ(views.active_mode(), std::optional<std::string>());
    EXPECT_EQ(views.mode_overflow(), 0u);
    const nlohmann::json inspected = views.inspect();
    EXPECT_EQ(inspected["active_mode"], nullptr);
    EXPECT_EQ(inspected["mode_overflow"], 0);
    EXPECT_EQ(inspected["modes"],
              (nlohmann::json::array({nlohmann::json{
                  {"name", "main"},
                  {"views", nlohmann::json::array({"alpha", "beta"})},
                  {"default", "alpha"}}})));

    views.declare_modes(nlohmann::json{
        {"aux", nlohmann::json{{"views", nlohmann::json::array({"beta"})},
                                {"default", "beta"}}},
        {"solo", nlohmann::json{{"views", nlohmann::json::array({"alpha"})},
                                {"default", "alpha"}}}});
    const std::vector<std::string> names = views.mode_names();
    EXPECT_EQ((std::set<std::string>(names.begin(), names.end())),
              (std::set<std::string>{"main", "aux", "solo"}));
    EXPECT_EQ(views.mode_views("aux"), (std::vector<std::string>{"beta"}));
    EXPECT_EQ(views.mode_default("solo"), "alpha");

    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"bad", nlohmann::json::array({"alpha"})}});
        },
        "declaration must be a mapping");
    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"bad", nlohmann::json{
                    {"views", nlohmann::json::array({"alpha"})}}}});
        },
        "requires exactly 'views' and 'default'");
    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"bad", nlohmann::json{{"views", nlohmann::json::array({"alpha"})},
                                        {"default", "alpha"},
                                        {"extra", true}}}});
        },
        "requires exactly 'views' and 'default'");
    expect_invalid_argument(
        [&] { views.declare_modes(nlohmann::json::array({"main"})); },
        "must be a mapping of mode declarations");
    const std::vector<std::string> unchanged = views.mode_names();
    EXPECT_EQ((std::set<std::string>(unchanged.begin(), unchanged.end())),
              (std::set<std::string>{"main", "aux", "solo"}));

    const nlohmann::json bad_context{{"view_mode", "bad"}};
    expect_view_mode_error(
        [&] {
            views.declare_modes(nlohmann::json{
                {"good", nlohmann::json{
                    {"views", nlohmann::json::array({"alpha"})},
                    {"default", "alpha"}}},
                {"bad", nlohmann::json{
                    {"views", nlohmann::json::array({"ghost"})},
                    {"default", "ghost"}}}});
        },
        "references unknown View", &bad_context);
    EXPECT_FALSE(views.contains_mode("good"));
}

TEST(ViewLifecycle, ModeRegistrationFailuresAreTypedErrorRecords) {
    avui::VirtualClock clock;
    avui::Application app("mode-errors", clock);
    auto& views = app.views();
    views.add("alpha");
    views.add("beta");

    expect_view_mode_error(
        [&] { views.add_mode("", {"alpha"}, "alpha"); },
        "name must contain 1..128");
    expect_view_mode_error(
        [&] {
            views.add_mode(std::string("a\0b", 3), {"alpha"}, "alpha");
        },
        "name must contain 1..128");
    expect_view_mode_error(
        [&] { views.add_mode(std::string(129, 'x'), {"alpha"}, "alpha"); },
        "name must contain 1..128");

    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"m", nlohmann::json{
                    {"views", nlohmann::json::array({"alpha"})},
                    {"default", 42}}}});
        },
        "default must be a string");
    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"m", nlohmann::json{{"views", 42},
                                      {"default", "alpha"}}}});
        },
        "group must be an iterable");
    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"m", nlohmann::json{{"views", "alpha"},
                                      {"default", "alpha"}}}});
        },
        "group must be an iterable");
    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"m", nlohmann::json{{"views", nlohmann::json{
                                                {"nested", true}}},
                                      {"default", "alpha"}}}});
        },
        "group must be an iterable");
    expect_invalid_argument(
        [&] {
            views.declare_modes(nlohmann::json{
                {"m", nlohmann::json{
                    {"views", nlohmann::json::array({"alpha", 5})},
                    {"default", "alpha"}}}});
        },
        "group must be an iterable");

    expect_view_mode_error(
        [&] { views.add_mode("m", {}, "alpha"); },
        "requires at least one View");
    expect_view_mode_error(
        [&] { views.add_mode("m", {"alpha", "alpha"}, "alpha"); },
        "contains duplicate View IDs");
    const nlohmann::json member_context{{"view_mode", "m"}};
    expect_view_mode_error(
        [&] { views.add_mode("m", {"alpha", "ghost"}, "alpha"); },
        "references unknown View 'ghost'", &member_context);
    expect_view_mode_error(
        [&] { views.add_mode("m", {"alpha"}, "beta"); },
        "is not a member");

    views.add_mode("dup", {"alpha"}, "alpha");
    expect_view_mode_error(
        [&] { views.add_mode("dup", {"beta"}, "beta"); },
        "duplicate view mode 'dup'");
    EXPECT_EQ(views.mode_views("dup"), (std::vector<std::string>{"alpha"}));

    expect_view_mode_error([&] { views.mode_views("nope"); },
                          "unknown view mode 'nope'");
    expect_view_mode_error([&] { views.mode_default("nope"); },
                          "unknown view mode 'nope'");
    EXPECT_EQ(views.mode_names(), (std::vector<std::string>{"dup"}));
}

TEST(ViewLifecycle, ModeBoundsAreVisibleInTheOverflowCounter) {
    avui::VirtualClock clock;
    avui::Application app("mode-bounds", clock);
    auto& views = app.views();
    views.add("alpha");
    std::vector<std::string> wide;
    for (std::size_t index = 0;
         index <= avui::ViewRegistry::kMaxViewsPerMode; ++index) {
        const std::string view_id = "v" + std::to_string(index);
        views.add(view_id);
        wide.push_back(view_id);
    }

    const nlohmann::json wide_context{
        {"view_mode", "wide"},
        {"group_size", wide.size()},
        {"bound", avui::ViewRegistry::kMaxViewsPerMode}};
    expect_view_mode_error([&] { views.add_mode("wide", wide, "v0"); },
                          "exceeds the 32-View group bound", &wide_context);
    EXPECT_EQ(views.mode_overflow(), 1u);
    EXPECT_EQ(views.inspect()["mode_overflow"], 1);

    for (std::size_t index = 0; index < avui::ViewRegistry::kMaxModes;
         ++index) {
        std::string mode_name = "m";
        if (index < 10) {
            mode_name += "0";
        }
        mode_name += std::to_string(index);
        views.add_mode(mode_name, {"alpha"}, "alpha");
    }
    const nlohmann::json table_context{
        {"view_mode", "m16"},
        {"mode_count", avui::ViewRegistry::kMaxModes},
        {"bound", avui::ViewRegistry::kMaxModes}};
    expect_view_mode_error([&] { views.add_mode("m16", {"alpha"}, "alpha"); },
                          "table is full", &table_context);
    EXPECT_EQ(views.mode_overflow(), 2u);
    const nlohmann::json inspected = views.inspect();
    EXPECT_EQ(inspected["mode_overflow"], 2);
    EXPECT_EQ(inspected["modes"].size(), avui::ViewRegistry::kMaxModes);
}

TEST(ViewLifecycle, UnknownModeActivationIsTypedAndInert) {
    avui::VirtualClock clock;
    avui::Application app("unknown-mode", clock);
    auto& views = app.views();
    views.add("solo");
    views.add_mode("only", {"solo"}, "solo");

    int damage = 0;
    views.set_full_damage_sink([&] { ++damage; });
    std::vector<std::string> seen;
    views.add_event_observer([&](const avui::Event& event) {
        seen.push_back(event.type);
    });

    const nlohmann::json nope_context{{"view_mode", "nope"}};
    expect_view_mode_error([&] { views.activate_mode("nope", "navigate"); },
                          "unknown view mode", &nope_context);
    EXPECT_EQ(damage, 0);
    EXPECT_TRUE(seen.empty());
    EXPECT_EQ(views.active_view(), std::optional<std::string>());
    EXPECT_EQ(views.active_mode(), std::optional<std::string>());
    EXPECT_EQ(views.state("solo"), ViewState::INACTIVE);
}

TEST(ViewLifecycle, ModeActivationRejectsRemovedDefaultView) {
    avui::VirtualClock clock;
    avui::Application app("removed-default", clock);
    auto& views = app.views();
    views.add("gone");
    views.add_mode("stale", {"gone"}, "gone");
    EXPECT_TRUE(views.activate_mode("stale", "first look"));
    views.terminate("gone", "closed");
    views.end_frame();
    EXPECT_FALSE(views.contains("gone"));
    expect_view_mode_error(
        [&] { views.activate_mode("stale", "second look"); },
        "references unknown View 'gone'");
}

TEST(ViewLifecycle, ModeActivationIsOneTransactionUnderFakeClock) {
    avui::VirtualClock clock;
    avui::Application app("golden", clock);
    auto& views = app.views();
    views.set_mode(ViewLifecycleMode::IsolationWarmth);
    for (const std::string name : {"alpha", "beta", "gamma", "delta"}) {
        views.add(name);
        views.transition(name, ViewState::AVAILABLE, "warm " + name);
    }
    views.declare_modes(nlohmann::json{
        {"main", nlohmann::json{
            {"views", nlohmann::json::array({"alpha", "beta"})},
            {"default", "alpha"}}},
        {"aux", nlohmann::json{{"views", nlohmann::json::array({"gamma"})},
                                {"default", "gamma"}}},
        {"broken", nlohmann::json{
            {"views", nlohmann::json::array({"delta"})},
            {"default", "delta"}}}});
    views.mark_unavailable("delta", "worker died");

    int damage = 0;
    views.set_full_damage_sink([&] { ++damage; });

    std::vector<std::string> log;
    views.set_focus_suspension(
        [&log]() -> std::shared_ptr<const void> {
            log.push_back("suspend");
            return std::make_shared<int>(1);
        },
        [&log](std::shared_ptr<const void>) { log.push_back("restore"); });
    views.add_event_observer([&log](const avui::Event& event) {
        log.push_back("event:" + event.type);
    });

    EXPECT_TRUE(views.activate_mode("main", "show main"));
    EXPECT_EQ(damage, 1);
    EXPECT_EQ(views.active_view(), std::optional<std::string>("alpha"));
    EXPECT_EQ(views.active_mode(), std::optional<std::string>("main"));
    EXPECT_EQ(views.state("alpha"), ViewState::ACTIVE);
    EXPECT_EQ(log, (std::vector<std::string>{
                        "suspend", "event:view.state.changed",
                        "event:view.activated", "restore"}));

    log.clear();
    EXPECT_TRUE(views.activate_mode("aux", "switch to aux"));
    EXPECT_EQ(damage, 2);
    EXPECT_EQ(log, (std::vector<std::string>{
                        "suspend", "event:view.state.changed",
                        "event:view.deactivated", "event:view.state.changed",
                        "event:view.activated", "restore"}));
    EXPECT_EQ(views.active_view(), std::optional<std::string>("gamma"));
    EXPECT_EQ(views.active_mode(), std::optional<std::string>("aux"));
    int active_count = 0;
    for (const std::string name : {"alpha", "beta", "gamma", "delta"}) {
        if (views.state(name) == ViewState::ACTIVE) {
            ++active_count;
        }
    }
    EXPECT_EQ(active_count, 1);
    const auto& events = views.event_history();
    ASSERT_GE(events.size(), 4u);
    const std::int64_t stamp = events[events.size() - 4].ts_ms;
    for (std::size_t index = events.size() - 4; index < events.size();
         ++index) {
        EXPECT_EQ(events[index].ts_ms, stamp);
    }
    for (std::size_t index = events.size() - 4; index + 1 < events.size();
         ++index) {
        EXPECT_LT(events[index].seq, events[index + 1].seq);
    }

    EXPECT_FALSE(views.activate_mode("aux", "already there"));
    EXPECT_EQ(damage, 2);
    EXPECT_EQ(log.size(), 6u);
    EXPECT_EQ(std::count(log.begin(), log.end(), "suspend"), 1);
    EXPECT_EQ(std::count(log.begin(), log.end(), "restore"), 1);
    EXPECT_EQ(views.active_view(), std::optional<std::string>("gamma"));
    EXPECT_EQ(views.active_mode(), std::optional<std::string>("aux"));

    try {
        views.activate_mode("broken", "try the broken mode");
        ADD_FAILURE() << "expected typed lifecycle failure";
    } catch (const avui::ViewLifecycleError& error) {
        EXPECT_EQ(error.current_state(), ViewState::UNAVAILABLE);
        EXPECT_EQ(error.target_state(), ViewState::ACTIVE);
    }
    EXPECT_EQ(damage, 2);
    EXPECT_EQ(views.active_mode(), std::optional<std::string>("aux"));
    EXPECT_EQ(views.active_view(), std::optional<std::string>("gamma"));
    EXPECT_EQ(log.size(), 6u);
    EXPECT_EQ(std::count(log.begin(), log.end(), "suspend"), 1);
}

TEST(ViewLifecycle, InProcessModeSwitchEmitsCanonicalEventsOnly) {
    avui::VirtualClock clock;
    avui::Application app("inproc-modes", clock);
    auto& views = app.views();
    for (const std::string name : {"one", "two", "three"}) {
        views.add(name);
    }
    views.declare_modes(nlohmann::json{
        {"first", nlohmann::json{
            {"views", nlohmann::json::array({"one", "two"})},
            {"default", "one"}}},
        {"second", nlohmann::json{
            {"views", nlohmann::json::array({"three"})},
            {"default", "three"}}}});

    int damage = 0;
    views.set_full_damage_sink([&] { ++damage; });
    std::vector<std::string> observed;
    views.add_event_observer([&](const avui::Event& event) {
        observed.push_back("event:" + event.type);
    });

    EXPECT_TRUE(views.activate_mode("first", "start"));
    EXPECT_EQ(damage, 1);
    EXPECT_EQ(views.state("one"), ViewState::ACTIVE);
    EXPECT_EQ(views.active_mode(), std::optional<std::string>("first"));
    EXPECT_EQ(observed, (std::vector<std::string>{
                             "event:view.state.changed",
                             "event:view.activated"}));

    observed.clear();
    EXPECT_TRUE(views.activate_mode("second", "switch"));
    EXPECT_EQ(damage, 2);
    EXPECT_EQ(observed, (std::vector<std::string>{
                             "event:view.state.changed",
                             "event:view.state.changed",
                             "event:view.activated"}));
    EXPECT_EQ(views.state("one"), ViewState::INACTIVE);
    EXPECT_EQ(views.state("three"), ViewState::ACTIVE);
    int active_count = 0;
    for (const std::string name : {"one", "two", "three"}) {
        if (views.state(name) == ViewState::ACTIVE) {
            ++active_count;
        }
    }
    EXPECT_EQ(active_count, 1);
}

TEST(ViewLifecycle, FocusScopeStackSurvivesModeSwitches) {
    avui::VirtualClock clock;
    avui::Application app("focus-seam", clock);
    auto& views = app.views();
    views.set_mode(ViewLifecycleMode::IsolationWarmth);
    for (const std::string name : {"left", "right", "other"}) {
        views.add(name);
        views.transition(name, ViewState::AVAILABLE, "warm " + name);
    }
    views.declare_modes(nlohmann::json{
        {"home", nlohmann::json{
            {"views", nlohmann::json::array({"left", "right"})},
            {"default", "left"}}},
        {"away", nlohmann::json{{"views", nlohmann::json::array({"other"})},
                                {"default", "other"}}}});
    avui::EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                              "test:focus"};
    avui::focus::FocusManager focus(emitter);
    focus.push_scope(avui::focus::ScopeConfig{"base", nullptr}, "boot");
    focus.push_scope(avui::focus::ScopeConfig{"sheet", nullptr}, "overlay");
    EXPECT_EQ(focus.scope_depth(), 2u);

    views.set_focus_suspension(
        [&focus]() -> std::shared_ptr<const void> {
            return std::make_shared<avui::focus::FocusManager::SuspendedStack>(
                focus.suspend_scopes());
        },
        [&focus](std::shared_ptr<const void> token) {
            focus.restore_scopes(
                *std::static_pointer_cast<
                    const avui::focus::FocusManager::SuspendedStack>(
                    token));
        });
    std::vector<std::size_t> depths;
    views.add_event_observer([&focus, &depths](const avui::Event&) {
        depths.push_back(focus.scope_depth());
    });

    EXPECT_TRUE(views.activate_mode("home", "show home"));
    EXPECT_EQ(depths, (std::vector<std::size_t>{0, 0}));
    EXPECT_EQ(focus.scope_depth(), 2u);

    depths.clear();
    EXPECT_TRUE(views.activate_mode("away", "switch away"));
    EXPECT_EQ(depths, (std::vector<std::size_t>{0, 0, 0, 0}));
    EXPECT_EQ(focus.scope_depth(), 2u);

    depths.clear();
    EXPECT_TRUE(views.activate_mode("home", "switch back"));
    EXPECT_EQ(depths, (std::vector<std::size_t>{0, 0, 0, 0}));
    EXPECT_EQ(focus.scope_depth(), 2u);
    EXPECT_EQ(views.active_view(), std::optional<std::string>("left"));
    EXPECT_EQ(views.active_mode(), std::optional<std::string>("home"));
}

TEST(ViewLifecycle, EveryLegalEdgeEmitsOnlyCorpusEventTypes) {
    const nlohmann::json corpus = conformance_corpus();
    std::set<std::string> valid_types;
    for (const auto& type : corpus.at("valid_types")) {
        valid_types.insert(type.get<std::string>());
    }

    const std::map<std::pair<ViewState, ViewState>, std::vector<std::string>>
        warm_edges = {
            {{ViewState::ACTIVE, ViewState::AVAILABLE},
             {"view.state.changed", "view.deactivated"}},
            {{ViewState::ACTIVE, ViewState::UNAVAILABLE},
             {"view.state.changed", "view.unavailable"}},
            {{ViewState::ACTIVE, ViewState::INACTIVE},
             {"view.state.changed"}},
            {{ViewState::ACTIVE, ViewState::WIP},
             {"view.state.changed"}},
            {{ViewState::ACTIVE, ViewState::TERMINATED},
             {"view.state.changed", "view.terminated"}},
            {{ViewState::AVAILABLE, ViewState::ACTIVE},
             {"view.state.changed", "view.activated"}},
            {{ViewState::AVAILABLE, ViewState::UNAVAILABLE},
             {"view.state.changed", "view.unavailable"}},
            {{ViewState::AVAILABLE, ViewState::INACTIVE},
             {"view.state.changed"}},
            {{ViewState::AVAILABLE, ViewState::WIP},
             {"view.state.changed"}},
            {{ViewState::AVAILABLE, ViewState::TERMINATED},
             {"view.state.changed", "view.terminated"}},
            {{ViewState::UNAVAILABLE, ViewState::AVAILABLE},
             {"view.state.changed", "view.available"}},
            {{ViewState::UNAVAILABLE, ViewState::INACTIVE},
             {"view.state.changed"}},
            {{ViewState::UNAVAILABLE, ViewState::WIP},
             {"view.state.changed"}},
            {{ViewState::UNAVAILABLE, ViewState::TERMINATED},
             {"view.state.changed", "view.terminated"}},
            {{ViewState::INACTIVE, ViewState::AVAILABLE},
             {"view.state.changed", "view.revived"}},
            {{ViewState::INACTIVE, ViewState::UNAVAILABLE},
             {"view.state.changed", "view.unavailable"}},
            {{ViewState::INACTIVE, ViewState::WIP},
             {"view.state.changed"}},
            {{ViewState::INACTIVE, ViewState::TERMINATED},
             {"view.state.changed", "view.terminated"}},
            {{ViewState::WIP, ViewState::AVAILABLE},
             {"view.state.changed", "view.available"}},
            {{ViewState::WIP, ViewState::UNAVAILABLE},
             {"view.state.changed", "view.unavailable"}},
            {{ViewState::WIP, ViewState::TERMINATED},
             {"view.state.changed", "view.terminated"}},
    };
    for (const auto& [edge, expected] : warm_edges) {
        SCOPED_TRACE(std::string(avui::to_string(edge.first)) + " -> " +
                    avui::to_string(edge.second));
        avui::VirtualClock clock;
        avui::Application app("warm-edge", clock);
        auto& views = app.views();
        views.set_mode(ViewLifecycleMode::IsolationWarmth);
        views.add("view");
        reach(views, edge.first);
        ASSERT_EQ(views.state("view"), edge.first);
        std::vector<std::string> seen;
        views.add_event_observer([&](const avui::Event& event) {
            seen.push_back(event.type);
        });
        views.transition("view", edge.second, "edge");
        EXPECT_EQ(seen, expected);
        EXPECT_TRUE(only_corpus_types(seen, valid_types));
    }

    const std::map<std::pair<ViewState, ViewState>, std::vector<std::string>>
        in_process_edges = {
            {{ViewState::ACTIVE, ViewState::INACTIVE},
             {"view.state.changed"}},
            {{ViewState::ACTIVE, ViewState::TERMINATED},
             {"view.state.changed", "view.terminated"}},
            {{ViewState::INACTIVE, ViewState::ACTIVE},
             {"view.state.changed", "view.activated"}},
            {{ViewState::INACTIVE, ViewState::TERMINATED},
             {"view.state.changed", "view.terminated"}},
    };
    for (const auto& [edge, expected] : in_process_edges) {
        SCOPED_TRACE(std::string(avui::to_string(edge.first)) + " -> " +
                    avui::to_string(edge.second));
        avui::VirtualClock clock;
        avui::Application app("in-process-edge", clock);
        auto& views = app.views();
        views.add("view");
        if (edge.first == ViewState::ACTIVE) {
            views.activate("view", "show");
        }
        ASSERT_EQ(views.state("view"), edge.first);
        std::vector<std::string> seen;
        views.add_event_observer([&](const avui::Event& event) {
            seen.push_back(event.type);
        });
        views.transition("view", edge.second, "edge");
        EXPECT_EQ(seen, expected);
        EXPECT_TRUE(only_corpus_types(seen, valid_types));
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

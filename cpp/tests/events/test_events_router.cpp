// Event router tests (§5.6.6, AVUI-EVT-006…012).
#include <gtest/gtest.h>

#include <string>
#include <utility>
#include <vector>

#include <avui/events/router.hpp>
#include <avui/input/normalizer.hpp>
#include <avui/runtime/scheduler.hpp>

#include "mock_widget.hpp"

namespace avui::events::test {
namespace {

struct RouterFixture : ::testing::Test {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "runtime",
                         EventEmitterOrigin::Application};
    commands::CommandRegistry commands{emitter};
    Router router{emitter, commands};
    focus::FocusManager fm{emitter};
    std::vector<Event> journal;
    std::vector<std::string> diagnostics;

    // root(0,0,40,10) ── panel(0,0,20,10) ── editor(2,2,10,3, focusable)
    std::unique_ptr<MockWidget> root;

    RouterFixture() {
        commands.set_event_sink(
            [this](const Event& e) { journal.push_back(e); });
        router.set_journal([this](const Event& e) { journal.push_back(e); });
        router.set_diagnostic_sink(
            [this](std::string m) { diagnostics.push_back(std::move(m)); });
        router.set_focus_manager(&fm);
        router.set_view_id_provider([] { return "main"; });

        root = std::make_unique<MockWidget>("root", "View");
        root->set_frame(Rect{0, 0, 40, 10});
        auto panel = std::make_unique<MockWidget>("panel", "View");
        panel->set_frame(Rect{0, 0, 20, 10});
        auto editor = std::make_unique<MockWidget>("editor", "TextInput", true);
        editor->set_frame(Rect{2, 2, 10, 3});
        panel->add_child(std::move(editor));
        root->add_child(std::move(panel));

        router.set_roots({root.get()});
        fm.push_scope(focus::ScopeConfig{"main", root.get()});
        journal.clear();
    }

    MockWidget& w(std::string_view id) { return *root->find(id); }

    Event key(std::string chord) {
        Event e = emitter.emit(
            "input.key.pressed",
            {{"key", std::move(chord)}, {"text", nullptr}, {"repeat", false}});
        return e;
    }
};

TEST_F(RouterFixture, CaptureTargetBubbleOrder) {
    std::vector<std::string> order;
    auto rec = [&order](const std::string& tag) {
        return [&order, tag](EventContext& ctx) {
            order.push_back(tag + "/" +
                            std::string(avui::to_string(ctx.phase())));
        };
    };
    router.add_handler(w("root"), "user.ping", rec("root"), /*capture=*/true);
    router.add_handler(w("panel"), "user.ping", rec("panel-cap"), true);
    router.add_handler(w("panel"), "user.ping", rec("panel-bub"));
    router.add_handler(w("editor"), "user.ping", rec("editor"));

    Event e = emitter.emit("user.ping", nullptr, w("editor").address());
    router.dispatch(e, w("editor"));

    EXPECT_EQ(order,
              (std::vector<std::string>{"root/capture", "panel-cap/capture",
                                        "editor/target", "panel-bub/bubble"}));
    // Final state: immutable after dispatch; seen via the journal.
    ASSERT_FALSE(journal.empty());
    EXPECT_EQ(journal.back().type, "user.ping");
    EXPECT_FALSE(journal.back().handled);
}

TEST_F(RouterFixture, HandlerMutationUsesAStablePhaseSnapshot) {
    EXPECT_THROW(router.add_handler(w("editor"), "", [](EventContext&) {}),
                 std::invalid_argument);
    EXPECT_THROW(router.add_handler(w("editor"), "user.ping", {}),
                 std::invalid_argument);

    std::vector<std::string> seen;
    std::uint64_t second = 0;
    bool mutated = false;
    router.add_handler(w("editor"), "user.ping", [&](EventContext&) {
        seen.push_back("first");
        if (!mutated) {
            mutated = true;
            EXPECT_TRUE(router.remove_handler(second));
            router.add_handler(w("editor"), "user.ping",
                               [&](EventContext&) { seen.push_back("late"); });
        }
    });
    second = router.add_handler(w("editor"), "user.ping",
                                [&](EventContext&) { seen.push_back("second"); });

    router.dispatch(emitter.emit("user.ping"), w("editor"));
    EXPECT_EQ(seen, (std::vector<std::string>{"first", "second"}));
    seen.clear();
    router.dispatch(emitter.emit("user.ping"), w("editor"));
    EXPECT_EQ(seen, (std::vector<std::string>{"first", "late"}));
}

TEST_F(RouterFixture, StopPropagationHaltsTheWalk) {
    std::vector<std::string> order;
    router.add_handler(
        w("panel"), "user.ping",
        [&order](EventContext& ctx) {
            order.push_back("panel-cap");
            ctx.stop_propagation();
        },
        true);
    router.add_handler(w("editor"), "user.ping",
                       [&order](EventContext&) { order.push_back("editor"); });
    router.add_handler(w("root"), "user.ping",
                       [&order](EventContext&) { order.push_back("root"); });

    Event e = emitter.emit("user.ping");
    router.dispatch(e, w("editor"));
    EXPECT_EQ(order, (std::vector<std::string>{"panel-cap"}));
}

TEST_F(RouterFixture, HandledAndDefaultPreventedSemantics) {
    router.add_handler(w("editor"), "user.ping", [](EventContext& ctx) {
        ctx.mark_handled();
        ctx.prevent_default();
    });
    Event e = emitter.emit("user.ping");
    router.dispatch(e, w("editor"));
    ASSERT_FALSE(journal.empty());
    EXPECT_TRUE(journal.back().handled);
    EXPECT_TRUE(journal.back().default_prevented);
}

TEST_F(RouterFixture, InPlaceDispatchExposesFinalRoutingState) {
    router.add_handler(w("editor"), "focus.request", [](EventContext& ctx) {
        ctx.mark_handled();
        ctx.prevent_default();
    });

    Event routed = emitter.emit("focus.request", nullptr,
                                w("editor").address());
    router.dispatch_in_place(routed, w("editor"));

    EXPECT_TRUE(routed.handled);
    EXPECT_TRUE(routed.default_prevented);

    Event direct = emitter.emit("widget.error");
    router.dispatch_direct_in_place(direct);
    EXPECT_EQ(direct.phase, EventPhase::Direct);
}

// --- two-phase key resolution (§5.6.6) ---

TEST_F(RouterFixture, KeyBindingFiresCommandThroughRouter) {
    commands.register_command("view.next", "Next view");
    int calls = 0;
    commands.add_handler("view.next", commands::HandlerTier::Application, "",
                         nullptr, [&calls](const commands::CommandContext&) {
                             ++calls;
                             return commands::CommandResult::completed();
                         });
    router.keymap().add_binding([] {
        commands::KeyBinding b;
        b.layer = commands::KeymapLayer::Application;
        b.chord = input::parse_key_chord("Ctrl+N");
        b.command = "view.next";
        b.provenance = "test";
        return b;
    }());

    fm.request_focus(w("editor"), "test");
    router.dispatch_input(key("Ctrl+N"));
    EXPECT_EQ(calls, 1);
    // The routed key event is marked handled; command.invoked/completed
    // events follow it in the journal.
    bool saw_key = false;
    for (const Event& e : journal) {
        if (e.type == "input.key.pressed") {
            saw_key = true;
            EXPECT_TRUE(e.handled);
        }
    }
    EXPECT_TRUE(saw_key);
}

TEST_F(RouterFixture, WidgetLayerBindingShadowsApplicationBinding) {
    commands.register_command("file.save", "Save");
    commands.register_command("text.save_snippet", "Save snippet");
    std::vector<std::string> invoked;
    for (const char* id : {"file.save", "text.save_snippet"}) {
        commands.add_handler(id, commands::HandlerTier::Application, "",
                             nullptr,
                             [&invoked, id](const commands::CommandContext&) {
                                 invoked.push_back(id);
                                 return commands::CommandResult::completed();
                             });
    }
    auto bind = [](commands::KeymapLayer layer, std::string scope,
                   std::string command) {
        commands::KeyBinding b;
        b.layer = layer;
        b.chord = input::parse_key_chord("Ctrl+S");
        b.scope = std::move(scope);
        b.command = std::move(command);
        b.provenance = "test";
        return b;
    };
    router.keymap().add_binding(
        bind(commands::KeymapLayer::Application, "", "file.save"));
    router.keymap().add_binding(
        bind(commands::KeymapLayer::Widget, "editor", "text.save_snippet"));

    fm.request_focus(w("editor"), "test");
    router.dispatch_input(key("Ctrl+S"));
    // The shadowed application binding is absent from the effective set
    // before routing begins (§5.6.6 phase 1).
    EXPECT_EQ(invoked, (std::vector<std::string>{"text.save_snippet"}));
}

TEST_F(RouterFixture, UnhandledKeyEmitsInputKeyUnhandled) {
    fm.request_focus(w("editor"), "test");
    journal.clear();
    router.dispatch_input(key("F9"));
    bool saw_unhandled = false;
    for (const Event& e : journal) {
        if (e.type == "input.key.unhandled") {
            saw_unhandled = true;
            EXPECT_EQ(e.payload["key"], "F9");
        }
    }
    EXPECT_TRUE(saw_unhandled);
}

TEST_F(RouterFixture, WidgetTypeDefaultAction) {
    router.set_default_key_handler("TextInput", [](EventContext& ctx) {
        if (ctx.event().payload.value("key", "") == "Home") {
            ctx.mark_handled();
            return true;
        }
        return false;
    });
    fm.request_focus(w("editor"), "test");
    router.dispatch_input(key("Home"));
    bool key_handled = false, saw_unhandled = false;
    for (const Event& e : journal) {
        if (e.type == "input.key.pressed")
            key_handled = e.handled;
        if (e.type == "input.key.unhandled")
            saw_unhandled = true;
    }
    EXPECT_TRUE(key_handled);
    EXPECT_FALSE(saw_unhandled);
}

TEST_F(RouterFixture, SingleCallbackSlotsCanDetachThemselvesSafely) {
    EXPECT_THROW(router.set_default_key_handler("", [](EventContext&) {
                     return true;
                 }),
                 std::invalid_argument);

    int default_calls = 0;
    router.set_default_key_handler("TextInput", [&](EventContext&) {
        router.set_default_key_handler("TextInput", {});
        ++default_calls;
        return true;
    });
    Event first = key("F2");
    router.dispatch_in_place(first, w("editor"));
    EXPECT_TRUE(first.handled);
    Event second = key("F2");
    router.dispatch_in_place(second, w("editor"));
    EXPECT_FALSE(second.handled);
    EXPECT_EQ(default_calls, 1);

    int journal_calls = 0;
    router.set_journal([&](const Event&) {
        router.set_journal({});
        ++journal_calls;
    });
    router.dispatch_direct(emitter.emit("user.ping"));
    router.dispatch_direct(emitter.emit("user.ping"));
    EXPECT_EQ(journal_calls, 1);

    int diagnostic_calls = 0;
    router.set_diagnostic_sink([&](std::string) {
        router.set_diagnostic_sink({});
        ++diagnostic_calls;
    });
    router.add_handler(w("editor"), "user.boom", [](EventContext&) {
        throw std::runtime_error("boom");
    });
    router.dispatch(emitter.emit("user.boom"), w("editor"));
    EXPECT_EQ(diagnostic_calls, 1);

    commands.register_command("view.capture", "Capture view");
    std::vector<std::string> view_ids;
    commands.add_handler(
        "view.capture", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext& context) {
            view_ids.push_back(context.view_id);
            return commands::CommandResult::completed();
        });
    commands::KeyBinding binding;
    binding.layer = commands::KeymapLayer::Application;
    binding.chord = input::parse_key_chord("F3");
    binding.command = "view.capture";
    binding.provenance = "test";
    router.keymap().add_binding(std::move(binding));
    router.set_view_id_provider([&] {
        router.set_view_id_provider({});
        return std::string("main");
    });
    router.dispatch_input(key("F3"));
    router.dispatch_input(key("F3"));
    EXPECT_EQ(view_ids, (std::vector<std::string>{"main", ""}));
}

// --- AVUI-EVT-007: exception isolation ---

TEST_F(RouterFixture, HandlerExceptionSurfacesWidgetErrorAndDoesNotPropagate) {
    bool second_ran = false;
    router.add_handler(w("editor"), "user.boom", [](EventContext&) {
        throw std::runtime_error("kaboom");
    });
    router.add_handler(w("editor"), "user.boom",
                       [&second_ran](EventContext&) { second_ran = true; });

    Event e = emitter.emit("user.boom");
    router.dispatch(e, w("editor")); // must not throw
    EXPECT_TRUE(second_ran);

    bool saw_error = false;
    for (const Event& ev : journal) {
        if (ev.type == "widget.error") {
            saw_error = true;
            EXPECT_EQ(ev.payload["event_type"], "user.boom");
            EXPECT_EQ(ev.payload["node"], "editor");
            EXPECT_EQ(ev.payload["error"], "kaboom");
        }
    }
    EXPECT_TRUE(saw_error);
    EXPECT_FALSE(diagnostics.empty()); // logged with the event identity
}

// --- AVUI-EVT-008: dispatch depth cap ---

TEST_F(RouterFixture, DispatchDepthCapDropsAndLogsOncePerCycle) {
    // Pathological: every user.spin handler dispatches another user.spin.
    router.add_handler(w("editor"), "user.spin", [this](EventContext&) {
        Event again = emitter.emit("user.spin");
        router.dispatch(std::move(again), w("editor"));
    });
    Event e = emitter.emit("user.spin");
    router.dispatch(std::move(e), w("editor")); // terminates via the cap
    EXPECT_EQ(router.dispatch_depth(), 0u);
    ASSERT_EQ(diagnostics.size(), 1u); // logged once per cycle
    EXPECT_NE(diagnostics[0].find("16"), std::string::npos);
}

// --- AVUI-EVT-009: emergency bindings before widget handlers ---

TEST_F(RouterFixture, EmergencyBindingRunsBeforeMisbehavingWidget) {
    commands.register_command("app.quit", "Quit");
    int quits = 0;
    commands.add_handler("app.quit", commands::HandlerTier::Application, "",
                         nullptr, [&quits](const commands::CommandContext&) {
                             ++quits;
                             return commands::CommandResult::completed();
                         });
    // A misbehaving widget that throws on everything and swallows nothing.
    router.add_handler(w("editor"), "*", [](EventContext&) {
        throw std::runtime_error("misbehaving");
    });
    fm.request_focus(w("editor"), "test");
    router.dispatch_input(key("F10"));
    EXPECT_EQ(quits, 1); // evaluated before any widget handler
}

TEST_F(RouterFixture, EmergencyBindingWorksWithoutAFocusedWidget) {
    ASSERT_TRUE(fm.pop_scope("test-no-focus"));
    journal.clear();
    commands.register_command("app.quit", "Quit");
    int quits = 0;
    const events::Node* target = &w("editor");
    commands.add_handler(
        "app.quit", commands::HandlerTier::Application, "", nullptr,
        [&quits, &target](const commands::CommandContext& context) {
            ++quits;
            target = context.target;
            return commands::CommandResult::completed();
        });

    router.dispatch_input(key("F10"));

    EXPECT_EQ(quits, 1);
    EXPECT_EQ(target, nullptr);
    ASSERT_FALSE(journal.empty());
    EXPECT_TRUE(journal.back().handled);
}

// --- hit testing (AVUI-EVT-010) ---

TEST_F(RouterFixture, HitTestFrontToBackPoliciesAndZeroSize) {
    // Deepest widget at the point wins.
    HitResult hit = hit_test({root.get()}, Point{3, 3});
    ASSERT_NE(hit.target, nullptr);
    EXPECT_EQ(hit.target->id(), "editor");
    ASSERT_EQ(hit.chain.size(), 3u); // root → panel → editor (full path)
    EXPECT_EQ(hit.chain[0]->id(), "root");
    EXPECT_EQ(hit.chain[2]->id(), "editor");

    // Panel area outside the editor.
    hit = hit_test({root.get()}, Point{15, 8});
    EXPECT_EQ(hit.target->id(), "panel");

    // Zero-sized widgets are never hit (AVUI-DOM-003).
    w("editor").set_frame(Rect{2, 2, 0, 0});
    hit = hit_test({root.get()}, Point{3, 3});
    EXPECT_EQ(hit.target->id(), "panel");
    w("editor").set_frame(Rect{2, 2, 10, 3});

    // PointerPolicy::None makes the whole subtree transparent.
    w("panel").set_pointer_policy(PointerPolicy::None);
    hit = hit_test({root.get()}, Point{3, 3});
    EXPECT_EQ(hit.target->id(), "root");
    w("panel").set_pointer_policy(PointerPolicy::Auto);

    // ChildrenOnly: the panel itself is skipped, children still hit.
    w("panel").set_pointer_policy(PointerPolicy::ChildrenOnly);
    EXPECT_EQ(hit_test({root.get()}, Point{3, 3}).target->id(), "editor");
    EXPECT_EQ(hit_test({root.get()}, Point{15, 8}).target->id(), "root");
    w("panel").set_pointer_policy(PointerPolicy::Auto);

    // Hidden subtrees are skipped.
    w("panel").set_visibility(Visibility::HIDDEN);
    EXPECT_EQ(hit_test({root.get()}, Point{3, 3}).target->id(), "root");
    w("panel").set_visibility(Visibility::VISIBLE);

    // Overlay ordering: the LAST root is topmost.
    MockWidget overlay("overlay", "Dialog");
    overlay.set_frame(Rect{0, 0, 5, 5});
    hit = hit_test({root.get(), &overlay}, Point{3, 3});
    EXPECT_EQ(hit.target->id(), "overlay");
}

// --- pointer capture (AVUI-EVT-011) ---

Event make_mouse(const EventEmitter& emitter, std::string type, int x, int y,
                 std::string button = "left") {
    return emitter.emit(std::move(type), {{"x", x},
                                          {"y", y},
                                          {"button", std::move(button)},
                                          {"delta_x", 0},
                                          {"delta_y", 0},
                                          {"capture", false}});
}

TEST_F(RouterFixture, PointerCaptureHoldsUntilRelease) {
    std::vector<std::string> seen;
    router.add_handler(
        w("editor"), "input.mouse.*",
        [&seen](EventContext& ctx) { seen.push_back(ctx.event().type); });

    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    EXPECT_EQ(router.pointer_capture(), &w("editor"));
    // Motion far outside the editor still routes to the capturer.
    router.dispatch_input(make_mouse(emitter, "input.mouse.moved", 35, 9));
    EXPECT_EQ(seen, (std::vector<std::string>{"input.mouse.pressed",
                                              "input.mouse.moved"}));
    EXPECT_FALSE(w("editor").pointer_hovered());
    EXPECT_TRUE(w("root").pointer_hovered());
    router.dispatch_input(make_mouse(emitter, "input.mouse.released", 35, 9));
    EXPECT_EQ(router.pointer_capture(), nullptr); // released
    EXPECT_EQ(seen.size(), 3u);
}

TEST_F(RouterFixture, CaptureRevokedWithCancelEventWhenIneligible) {
    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    ASSERT_EQ(router.pointer_capture(), &w("editor"));

    std::vector<std::string> seen;
    router.add_handler(
        w("editor"), "input.mouse.released", [&seen](EventContext& ctx) {
            if (ctx.event().payload.value("capture_cancelled", false)) {
                seen.push_back("cancelled");
            }
        });
    w("editor").set_visibility(Visibility::HIDDEN); // becomes ineligible
    router.dispatch_input(make_mouse(emitter, "input.mouse.moved", 5, 5));
    EXPECT_EQ(router.pointer_capture(), nullptr);
    EXPECT_EQ(seen, (std::vector<std::string>{"cancelled"}));
}

// --- activation convergence (AVUI-EVT-012) ---

TEST_F(RouterFixture, ClickFocusesThenActivatesExactlyOnce) {
    commands.register_command("button.press", "Press");
    int activations = 0;
    std::string last_trace;
    commands.add_handler(
        "button.press", commands::HandlerTier::Application, "", nullptr,
        [&activations, &last_trace](const commands::CommandContext& ctx) {
            ++activations;
            last_trace = ctx.trace_id;
            return commands::CommandResult::completed();
        });
    w("editor").set_activation_command("button.press");

    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    EXPECT_EQ(fm.focused()->id(), "editor"); // focus before activation
    router.dispatch_input(make_mouse(emitter, "input.mouse.released", 3, 3));
    EXPECT_EQ(activations, 1); // one activation per physical interaction

    // Release without a matching press target: no activation.
    router.dispatch_input(make_mouse(emitter, "input.mouse.released", 30, 9));
    EXPECT_EQ(activations, 1);

    // Capture still routes the release to the pressed widget, but a release
    // outside its physical hit region must not activate it (EVT-011/012).
    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    router.dispatch_input(make_mouse(emitter, "input.mouse.released", 30, 9));
    EXPECT_EQ(activations, 1);
}

TEST_F(RouterFixture, KeyboardActivationUsesTheSameCommand) {
    commands.register_command("button.press", "Press");
    int activations = 0;
    commands.add_handler("button.press", commands::HandlerTier::Application, "",
                         nullptr,
                         [&activations](const commands::CommandContext&) {
                             ++activations;
                             return commands::CommandResult::completed();
                         });
    w("editor").set_activation_command("button.press");
    fm.request_focus(w("editor"), "test");
    router.dispatch_input(key("Enter"));
    EXPECT_EQ(activations, 1);

    Event repeated = key("Space");
    repeated.payload["repeat"] = true;
    router.dispatch_input(std::move(repeated));
    EXPECT_EQ(activations, 1);
}

// --- modal trap pointer rule (§5.6.2 guard 3) ---

TEST_F(RouterFixture, TrappedModalRejectsOutsidePointerPress) {
    MockWidget dialog("dialog", "Dialog");
    dialog.set_frame(Rect{10, 2, 10, 5});
    auto ok = std::make_unique<MockWidget>("ok", "Button", true);
    ok->set_frame(Rect{11, 3, 4, 1});
    dialog.add_child(std::move(ok));
    focus::ScopeConfig cfg{"dialog", &dialog, nullptr, true};
    fm.push_scope(cfg);
    ASSERT_EQ(fm.trap_state(), focus::TrapState::TRAPPED);

    // Press on the base view (outside the trap) is consumed and counted.
    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    EXPECT_EQ(fm.trap_violations(), 1u);
    EXPECT_EQ(fm.focused()->id(), "ok"); // focus never left the dialog
}

TEST_F(RouterFixture, DispatchRevalidatesMutatedEventPayloads) {
    Event event = emitter.emit("timer.fired", nlohmann::json::array());
    event.payload.push_back(nlohmann::json::binary({std::uint8_t{1}}));
    EXPECT_THROW(router.dispatch(event, w("editor")), EventError);
}

// --- slow-handler development-mode reporting (AVUI-PERF-004) ---

TEST_F(RouterFixture, SlowHandlerReportedAboveThresholdUnderVirtualTime) {
    Router::Config slow_config;
    slow_config.slow_handler_threshold_ms = 100;
    Router slow_router{emitter, commands, slow_config};
    std::vector<std::string> slow_diagnostics;
    slow_router.set_diagnostic_sink(
        [&](std::string m) { slow_diagnostics.push_back(std::move(m)); });
    slow_router.add_handler(w("panel"), "timer.fired",
                            [this](EventContext&) { clock.advance_ms(150); });
    slow_router.set_roots({root.get()});

    Event event = emitter.emit("timer.fired");
    slow_router.dispatch(event, w("panel"));

    ASSERT_EQ(slow_diagnostics.size(), 1u);
    EXPECT_NE(slow_diagnostics[0].find("slow handler: dispatching timer.fired"),
              std::string::npos);
    EXPECT_NE(slow_diagnostics[0].find("took 150 ms"), std::string::npos);
    EXPECT_NE(slow_diagnostics[0].find("threshold 100 ms"), std::string::npos);
    EXPECT_NE(slow_diagnostics[0].find("AVUI-PERF-004"), std::string::npos);
}

TEST_F(RouterFixture, FastHandlerWithinThresholdIsSilent) {
    Router::Config slow_config;
    slow_config.slow_handler_threshold_ms = 100;
    Router slow_router{emitter, commands, slow_config};
    std::vector<std::string> slow_diagnostics;
    slow_router.set_diagnostic_sink(
        [&](std::string m) { slow_diagnostics.push_back(std::move(m)); });
    slow_router.add_handler(w("panel"), "timer.fired",
                            [this](EventContext&) { clock.advance_ms(100); });
    slow_router.set_roots({root.get()});

    Event event = emitter.emit("timer.fired");
    slow_router.dispatch(event, w("panel"));

    EXPECT_TRUE(slow_diagnostics.empty());
}

TEST_F(RouterFixture, SlowHandlerReportingDisabledWithoutThreshold) {
    Event event = emitter.emit("timer.fired");
    router.add_handler(w("panel"), "timer.fired",
                       [this](EventContext&) { clock.advance_ms(10'000); });
    router.dispatch(event, w("panel"));

    EXPECT_TRUE(diagnostics.empty());
}

TEST_F(RouterFixture, DefaultKeyHandlerReportedAndDispatchUnaffected) {
    Router::Config slow_config;
    slow_config.slow_handler_threshold_ms = 50;
    Router slow_router{emitter, commands, slow_config};
    std::vector<std::string> slow_diagnostics;
    slow_router.set_diagnostic_sink(
        [&](std::string m) { slow_diagnostics.push_back(std::move(m)); });
    slow_router.set_roots({root.get()});
    slow_router.set_default_key_handler(
        "View", [this](EventContext&) {
            clock.advance_ms(80);
            return true;
        });
    std::vector<Event> slow_journal;
    slow_router.set_journal(
        [&](const Event& e) { slow_journal.push_back(e); });
    Event event = key("ctrl+a");
    slow_router.dispatch(event, w("panel"));

    ASSERT_FALSE(slow_journal.empty());
    EXPECT_TRUE(slow_journal.back().handled);
    ASSERT_EQ(slow_diagnostics.size(), 1u);
    EXPECT_NE(slow_diagnostics[0].find("slow handler"), std::string::npos);
    EXPECT_NE(slow_diagnostics[0].find("took 80 ms"), std::string::npos);
}

TEST_F(RouterFixture, HandlerExceptionPathStillMeasures) {
    Router::Config slow_config;
    slow_config.slow_handler_threshold_ms = 10;
    Router slow_router{emitter, commands, slow_config};
    std::vector<std::string> slow_diagnostics;
    slow_router.set_diagnostic_sink(
        [&](std::string m) { slow_diagnostics.push_back(std::move(m)); });
    slow_router.set_roots({root.get()});
    slow_router.add_handler(w("panel"), "timer.fired", [this](EventContext&) {
        clock.advance_ms(500);
        throw std::runtime_error("boom");
    });

    Event event = emitter.emit("timer.fired");
    slow_router.dispatch(event, w("panel"));

    bool slow_reported = false;
    bool exception_reported = false;
    for (const std::string& message : slow_diagnostics) {
        slow_reported =
            slow_reported ||
            message.find("slow handler") != std::string::npos;
        exception_reported =
            exception_reported ||
            message.find("handler exception") != std::string::npos;
    }
    EXPECT_TRUE(slow_reported);
    EXPECT_TRUE(exception_reported);
}

} // namespace
} // namespace avui::events::test

// Modal focus-trap semantics (AVUI-FOC-009, DESIGN 15:407/15:427).
//
// While a modal scope is topmost: key events are consumed by the scope's
// subtree with no fall-through below MODAL_SCOPE; outside pointer presses
// follow the scope's OutsidePressPolicy; focus auto-enters the scope on
// push; trap violations are counted and diagnosable; EVT-009 emergency
// chords still fire; no binding may bypass the trap.
#include <gtest/gtest.h>

#include <map>
#include <string>
#include <utility>
#include <vector>

#include <avui/events/router.hpp>
#include <avui/input/keys.hpp>
#include <avui/runtime/scheduler.hpp>

#include "../events/mock_widget.hpp"

namespace avui::focus::test {
namespace {

using events::test::MockWidget;

Event make_mouse(const EventEmitter& emitter, std::string type, int x, int y) {
    return emitter.emit(std::move(type), {{"x", x},
                                          {"y", y},
                                          {"button", "left"},
                                          {"delta_x", 0},
                                          {"delta_y", 0},
                                          {"capture", false}});
}

commands::KeyBinding make_binding(commands::KeymapLayer layer,
                                 std::string scope, std::string command,
                                 const std::string& chord) {
    commands::KeyBinding b;
    b.layer = layer;
    b.chord = input::parse_key_chord(chord);
    b.scope = std::move(scope);
    b.command = std::move(command);
    b.provenance = "test";
    return b;
}

struct RecordedEvent {
    std::string type;
    nlohmann::json payload;
};

struct TrapFixture : ::testing::Test {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "runtime",
                         EventEmitterOrigin::Application};
    commands::CommandRegistry commands{emitter};
    FocusManager fm{emitter};
    events::Router router{emitter, commands};
    std::vector<Event> journal;
    std::vector<std::string> diagnostics;
    std::vector<RecordedEvent> focus_events;

    // root ── panel ── editor(f)   ── dialog ── ok(f), cancel(f)
    std::unique_ptr<MockWidget> root;

    TrapFixture() {
        commands.set_event_sink(
            [this](const Event& e) { journal.push_back(e); });
        router.set_journal([this](const Event& e) { journal.push_back(e); });
        router.set_diagnostic_sink(
            [this](std::string m) { diagnostics.push_back(std::move(m)); });
        fm.set_diagnostic_sink(
            [this](std::string m) { diagnostics.push_back(std::move(m)); });
        fm.set_delivery([this](const Event& e, const events::Node*) {
            focus_events.push_back(RecordedEvent{e.type, e.payload});
            return true;
        });
        router.set_focus_manager(&fm);
        router.set_view_id_provider([] { return "main"; });

        root = std::make_unique<MockWidget>("root", "View");
        auto panel = std::make_unique<MockWidget>("panel", "View");
        panel->set_frame(Rect{0, 0, 20, 10});
        auto editor = std::make_unique<MockWidget>("editor", "TextInput", true);
        editor->set_frame(Rect{2, 2, 10, 3});
        panel->add_child(std::move(editor));
        auto dialog = std::make_unique<MockWidget>("dialog", "Dialog");
        dialog->set_frame(Rect{10, 2, 10, 5});
        auto ok = std::make_unique<MockWidget>("ok", "Button", true);
        ok->set_frame(Rect{11, 3, 4, 1});
        auto cancel = std::make_unique<MockWidget>("cancel", "Button", true);
        cancel->set_frame(Rect{11, 4, 4, 1});
        dialog->add_child(std::move(ok));
        dialog->add_child(std::move(cancel));
        root->add_child(std::move(panel));
        root->add_child(std::move(dialog));

        router.set_roots({root.get()});
        fm.push_scope(ScopeConfig{"main", root.get()});
        journal.clear();
        focus_events.clear();
    }

    MockWidget& w(std::string_view id) { return *root->find(id); }

    Event key(std::string chord) {
        return emitter.emit(
            "input.key.pressed",
            {{"key", std::move(chord)}, {"text", nullptr}, {"repeat", false}});
    }

    // Registers each command; every invocation appends its scope_id to
    // `calls[id]`. The map must outlive the handlers, so it stays test-owned.
    void register_commands(
        std::map<std::string, std::vector<std::string>>& calls,
        const std::vector<std::string>& ids) {
        for (const std::string& id : ids) {
            commands.register_command(id, "Test");
            calls.emplace(id, std::vector<std::string>{});
            commands.add_handler(
                id, commands::HandlerTier::Application, "", nullptr,
                [&calls, id](const commands::CommandContext& ctx) {
                    calls[id].push_back(ctx.scope_id);
                    return commands::CommandResult::completed();
                });
        }
    }

    void push_modal(OutsidePressPolicy policy = OutsidePressPolicy::Reject,
                   const events::Node* default_target = nullptr) {
        fm.push_scope(
            ScopeConfig{"dialog", &w("dialog"), default_target, true, policy},
            "dialog-opened");
    }

    // The final routed state of the most recent key/mouse press, via the
    // post-dispatch journal (dispatch_input returns the event by value).
    bool last_key_handled() const {
        for (auto it = journal.rbegin(); it != journal.rend(); ++it) {
            if (it->type == "input.key.pressed") {
                return it->handled;
            }
        }
        return false;
    }

    bool last_mouse_handled() const {
        for (auto it = journal.rbegin(); it != journal.rend(); ++it) {
            if (it->type == "input.mouse.pressed") {
                return it->handled;
            }
        }
        return false;
    }

    std::vector<nlohmann::json> trap_violation_payloads() const {
        std::vector<nlohmann::json> out;
        for (const RecordedEvent& e : focus_events) {
            if (e.type == "focus.trap.violation") {
                out.push_back(e.payload);
            }
        }
        return out;
    }
};

TEST_F(TrapFixture, PushAutoEntersFocusAndEngagesTheTrap) {
    push_modal(OutsidePressPolicy::Reject, &w("cancel"));
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    EXPECT_EQ(fm.focused()->id(), "cancel"); // declared default
    ASSERT_NE(fm.trapping_scope(), nullptr);
    EXPECT_EQ(fm.trapping_scope()->id, "dialog");
    EXPECT_EQ(fm.trapping_scope()->root, &w("dialog"));
    ASSERT_EQ(fm.transitions().size(), 2u);
    EXPECT_EQ(fm.transitions()[0].from, TrapState::UNTRAPPED);
    EXPECT_EQ(fm.transitions()[0].to, TrapState::TRAPPING);
    EXPECT_EQ(fm.transitions()[1].to, TrapState::TRAPPED);
    bool saw_pushed = false;
    for (const RecordedEvent& e : focus_events) {
        if (e.type == "focus.scope.pushed") {
            saw_pushed = e.payload["scope"] == "dialog" &&
                        e.payload["modal"].get<bool>();
        }
    }
    EXPECT_TRUE(saw_pushed);
    // Auto-entry lands inside the scope's subtree (first eligible without a
    // declared default).
    fm.pop_scope();
    push_modal();
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    EXPECT_EQ(fm.focused()->id(), "ok");
}

TEST_F(TrapFixture, TrappedKeysStayInsideTheSubtree) {
    std::vector<std::string> seen;
    router.add_handler(w("root"), "input.key.pressed",
                      [&seen](events::EventContext&) { seen.push_back("root"); });
    router.add_handler(w("dialog"), "input.key.pressed",
                      [&seen](events::EventContext&) { seen.push_back("dialog"); });
    // Untrapped, focus inside the dialog subtree: the walk over
    // [root, dialog, ok] reaches both outside and inside handlers.
    EXPECT_TRUE(fm.request_focus(w("ok"), "test"));
    router.dispatch_input(key("F9"));
    EXPECT_EQ(seen, (std::vector<std::string>{"dialog", "root"}));
    EXPECT_FALSE(last_key_handled());

    seen.clear();
    push_modal();
    EXPECT_EQ(fm.focused()->id(), "ok");
    router.dispatch_input(key("F9"));
    // Trapped: the chain is clipped at the dialog root — root never sees the
    // key, and the trap consumes what the subtree declines.
    EXPECT_EQ(seen, (std::vector<std::string>{"dialog"}));
    EXPECT_TRUE(last_key_handled());
    bool saw_unhandled = false;
    for (const Event& e : journal) {
        saw_unhandled = saw_unhandled || e.type == "input.key.unhandled";
    }
    EXPECT_TRUE(saw_unhandled);
    EXPECT_TRUE(journal.back().handled);

    seen.clear();
    EXPECT_TRUE(fm.pop_scope());
    EXPECT_EQ(fm.focused()->id(), "ok"); // remembered target restored
    router.dispatch_input(key("F9"));
    EXPECT_EQ(seen, (std::vector<std::string>{"dialog", "root"}));
    EXPECT_FALSE(last_key_handled());
}

TEST_F(TrapFixture, NestedTrapsClipAtTheTopmostModalRoot) {
    auto inner = std::make_unique<MockWidget>("inner", "Dialog");
    inner->add_child(std::make_unique<MockWidget>("inner-ok", "Button", true));
    w("dialog").add_child(std::move(inner));

    std::vector<std::string> seen;
    router.add_handler(w("dialog"), "input.key.pressed",
                      [&seen](events::EventContext&) { seen.push_back("dialog"); });
    push_modal();
    fm.push_scope(ScopeConfig{"inner", &w("inner"), nullptr, true},
                  "inner-opened");
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    EXPECT_EQ(fm.focused()->id(), "inner-ok");
    ASSERT_NE(fm.trapping_scope(), nullptr);
    EXPECT_EQ(fm.trapping_scope()->id, "inner");

    router.dispatch_input(key("F9"));
    EXPECT_TRUE(seen.empty()); // clipped at the inner root: dialog never sees it

    EXPECT_TRUE(fm.pop_scope());
    ASSERT_NE(fm.trapping_scope(), nullptr);
    EXPECT_EQ(fm.trapping_scope()->id, "dialog");
    seen.clear();
    router.dispatch_input(key("F9"));
    EXPECT_EQ(seen, (std::vector<std::string>{"dialog"}));
}

TEST_F(TrapFixture, NoFallThroughBelowModalScopeLayer) {
    std::map<std::string, std::vector<std::string>> calls;
    register_commands(calls, {"view.save", "app.save", "fw.save",
                             "modal.act"});
    router.keymap().add_binding(make_binding(
        commands::KeymapLayer::View, "main", "view.save", "F5"));
    router.keymap().add_binding(make_binding(
        commands::KeymapLayer::Application, "", "app.save", "F5"));
    router.keymap().add_binding(make_binding(
        commands::KeymapLayer::Framework, "", "fw.save", "F5"));
    push_modal();

    // Trapped: every below-MODAL_SCOPE layer is dead; the trap consumes.
    router.dispatch_input(key("F5"));
    EXPECT_TRUE(last_key_handled());
    for (const auto& entry : calls) {
        EXPECT_TRUE(entry.second.empty()) << entry.first;
    }

    // The scope's own MODAL_SCOPE binding is the one lane that still fires.
    router.keymap().add_binding(make_binding(
        commands::KeymapLayer::ModalScope, "dialog", "modal.act", "F6"));
    router.dispatch_input(key("F6"));
    EXPECT_TRUE(last_key_handled());
    EXPECT_EQ(calls["modal.act"], (std::vector<std::string>{"dialog"}));

    fm.pop_scope();
    fm.request_focus(w("editor"), "test");
    router.dispatch_input(key("F5"));
    EXPECT_TRUE(last_key_handled());
    EXPECT_EQ(calls["view.save"], (std::vector<std::string>{"main"}));
}

TEST_F(TrapFixture, KeymapEffectiveGatesOnTheTrappedFlag) {
    commands::Keymap keymap;
    keymap.add_binding(make_binding(commands::KeymapLayer::View, "main",
                                  "view.save", "F5"));
    keymap.add_binding(make_binding(commands::KeymapLayer::ModalScope, "dialog",
                                  "modal.act", "F5"));
    const commands::KeyContext untrapped{"main", "dialog", nullptr, false};
    const commands::KeyContext trapped{"main", "dialog", nullptr, true};
    const input::KeyChord f5 = input::parse_key_chord("F5");
    EXPECT_EQ(keymap.effective(f5, untrapped)->command, "modal.act");
    EXPECT_EQ(keymap.effective(f5, trapped)->command, "modal.act");

    commands::Keymap no_modal;
    no_modal.add_binding(make_binding(commands::KeymapLayer::View, "main",
                                    "view.save", "F7"));
    const input::KeyChord f7 = input::parse_key_chord("F7");
    EXPECT_EQ(no_modal.effective(f7, untrapped)->command, "view.save");
    // No layer at or above MODAL_SCOPE matches: the trap consumes (nullptr).
    EXPECT_EQ(no_modal.effective(f7, trapped), nullptr);

    // Layers above MODAL_SCOPE stay live under the trap (USER_OVERRIDE).
    keymap.add_binding(make_binding(commands::KeymapLayer::UserOverride, "",
                                  "user.act", "F8"));
    EXPECT_EQ(keymap.effective(input::parse_key_chord("F8"), trapped)->command,
              "user.act");

    // Emergency chords stay effective regardless of the trap (AVUI-EVT-009).
    EXPECT_EQ(keymap.effective(input::parse_key_chord("F10"), trapped)->command,
              "app.quit");
}

TEST_F(TrapFixture, EmergencyChordsStillFireUnderTheTrap) {
    std::map<std::string, std::vector<std::string>> calls;
    register_commands(calls, {"app.quit", "app.diagnostics_dump"});
    // A misbehaving widget that throws on everything.
    router.add_handler(w("ok"), "*", [](events::EventContext&) {
        throw std::runtime_error("misbehaving");
    });
    push_modal();

    router.dispatch_input(key("F10"));
    EXPECT_TRUE(last_key_handled());
    EXPECT_EQ(calls["app.quit"], (std::vector<std::string>{"dialog"}));

    router.dispatch_input(key("F12"));
    EXPECT_TRUE(last_key_handled());
    EXPECT_EQ(calls["app.diagnostics_dump"],
              (std::vector<std::string>{"dialog"}));
    for (const std::string& line : diagnostics) {
        EXPECT_EQ(line.find("misbehaving"), std::string::npos);
    }
}

TEST_F(TrapFixture, OutsidePressFollowsTheDeclaredPolicy) {
    push_modal(OutsidePressPolicy::Reject);
    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    EXPECT_TRUE(last_mouse_handled());
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    EXPECT_EQ(fm.trap_violations(), 1u);
    EXPECT_EQ(fm.focused()->id(), "ok"); // focus never left the dialog

    std::vector<TrapState> notified;
    fm.pop_scope();
    push_modal(OutsidePressPolicy::Dismiss);
    fm.set_outside_dismiss_handler("dialog",
                                  [&] { notified.push_back(fm.trap_state()); });
    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    EXPECT_TRUE(last_mouse_handled());
    EXPECT_EQ(notified, (std::vector<TrapState>{TrapState::UNTRAPPED}));
    EXPECT_EQ(fm.trap_state(), TrapState::UNTRAPPED);
    EXPECT_EQ(fm.scope_depth(), 1u);
}

TEST_F(TrapFixture, TrapViolationsAreCountedAndDiagnosable) {
    push_modal();
    diagnostics.clear();

    // Focus request outside the trap: counted, rejected, event + diagnostic.
    EXPECT_FALSE(fm.request_focus(w("editor"), "escape-attempt"));
    EXPECT_EQ(fm.trap_violations(), 1u);
    EXPECT_EQ(fm.focused()->id(), "ok");
    auto violations = trap_violation_payloads();
    ASSERT_EQ(violations.size(), 1u);
    EXPECT_EQ(violations[0]["scope"], "dialog");
    EXPECT_EQ(violations[0]["cause"], "focus-request-outside-trap");
    EXPECT_EQ(violations[0]["reason"], "escape-attempt");
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics[0].find("AVUI-FOC-009"), std::string::npos);
    EXPECT_NE(diagnostics[0].find("focus-request-outside-trap"),
             std::string::npos);

    // A key event aimed outside the trapping subtree is consumed and
    // reported with its own cause — no lane bypasses the trap.
    router.dispatch(key("F9"), w("editor"));
    EXPECT_TRUE(last_key_handled());
    EXPECT_EQ(fm.trap_violations(), 2u);
    violations = trap_violation_payloads();
    ASSERT_EQ(violations.size(), 2u);
    EXPECT_EQ(violations[1]["cause"], "key-dispatch-outside-trap");
    EXPECT_EQ(violations[1]["target"], w("editor").address());
    ASSERT_EQ(diagnostics.size(), 2u);
    EXPECT_NE(diagnostics[1].find("key-dispatch-outside-trap"),
             std::string::npos);

    // Pointer-press rejections carry their own cause and diagnostic too.
    router.dispatch_input(make_mouse(emitter, "input.mouse.pressed", 3, 3));
    EXPECT_EQ(fm.trap_violations(), 3u);
    violations = trap_violation_payloads();
    ASSERT_EQ(violations.size(), 3u);
    EXPECT_EQ(violations[2]["cause"], "pointer-press-outside-trap");
    EXPECT_NE(diagnostics[2].find("pointer-press-outside-trap"),
             std::string::npos);
}

TEST_F(TrapFixture, NoBindingBypassLaneExists) {
    // textual's priority bindings are the counter-example (DESIGN 15 row
    // 27b): no binding field may carve a lane around the modal trap, and
    // the reserved emergency chords can never be shadowed into one. There
    // is no bypass field to name-check in C++ — the compile is that
    // check — so the proof is behavioral: the emergency chord stays
    // reserved and unbindable even at the UserOverride layer.
    commands::KeyBinding shadow;
    shadow.layer = commands::KeymapLayer::UserOverride;
    shadow.chord = input::parse_key_chord("F10");
    shadow.command = "user.quit";
    shadow.provenance = "test";
    EXPECT_FALSE(
        router.keymap().add_binding_tracked(std::move(shadow)).has_value());
    EXPECT_TRUE(router.keymap().conflicts().empty());
    EXPECT_TRUE(commands::Keymap::is_emergency(input::parse_key_chord("F10")));
}

} // namespace
} // namespace avui::focus::test

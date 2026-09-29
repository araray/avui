// FocusManager tests (§5.6.1/5.6.2, AVUI-FOC-001…008).
#include <gtest/gtest.h>

#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/scheduler.hpp>

#include "../events/mock_widget.hpp"

namespace avui::focus::test {
namespace {

using events::test::MockWidget;

struct RecordedEvent {
    std::string type;
    std::string node; // "" for scope/trap diagnostics
    nlohmann::json payload;
};

struct FocusFixture : ::testing::Test {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "focus-manager"};
    FocusManager fm{emitter};
    std::vector<RecordedEvent> events;
    std::vector<std::string> diagnostics;
    bool veto_next_request = false;

    // root ── a(f) ── b(f,tab 2) ── c(f,tab 1) ── group ── d(f)
    std::unique_ptr<MockWidget> root;

    FocusFixture() {
        fm.set_delivery([this](const Event& e, const events::Node* node) {
            events.push_back(RecordedEvent{
                e.type, node != nullptr ? std::string(node->id()) : "",
                e.payload});
            if (e.type == "focus.request" && veto_next_request) {
                veto_next_request = false;
                return false;
            }
            return true;
        });
        fm.set_diagnostic_sink(
            [this](std::string msg) { diagnostics.push_back(std::move(msg)); });

        root = std::make_unique<MockWidget>("root", "View");
        root->add_child(std::make_unique<MockWidget>("a", "Button", true));
        root->add_child(std::make_unique<MockWidget>("b", "Button", true))
            .set_tab_index(2);
        root->add_child(std::make_unique<MockWidget>("c", "Button", true))
            .set_tab_index(1);
        auto group = std::make_unique<MockWidget>("group", "View");
        group->add_child(std::make_unique<MockWidget>("d", "Button", true));
        root->add_child(std::move(group));
    }

    MockWidget& w(std::string_view id) { return *root->find(id); }

    void push_view_scope() {
        fm.push_scope(ScopeConfig{"main", root.get()});
        events.clear(); // ignore the auto-focus sequence
    }

    std::vector<std::string> types() const {
        std::vector<std::string> out;
        for (const auto& e : events) {
            out.push_back(e.node.empty() ? e.type : e.type + "@" + e.node);
        }
        return out;
    }
};

// --- AVUI-FOC-002: eligibility 6-tuple ---

TEST_F(FocusFixture, EligibilityTuple) {
    push_view_scope();
    EXPECT_TRUE(fm.eligible(w("a")));

    w("a").set_mounted(false);
    EXPECT_FALSE(fm.eligible(w("a")));
    w("a").set_mounted(true);

    w("a").set_visibility(Visibility::HIDDEN);
    EXPECT_FALSE(fm.eligible(w("a")));
    w("a").set_visibility(Visibility::VISIBLE);
    w("group").set_visibility(Visibility::COLLAPSED); // hidden ancestor
    EXPECT_FALSE(fm.eligible(w("d")));
    w("group").set_visibility(Visibility::VISIBLE);

    w("a").set_enablement(Enablement::DISABLED);
    EXPECT_FALSE(fm.eligible(w("a")));
    w("a").set_enablement(Enablement::ENABLED);

    w("a").set_availability(Availability::UNAVAILABLE);
    EXPECT_FALSE(fm.eligible(w("a")));
    w("a").set_availability(Availability::AVAILABLE);

    w("a").set_focusable(false); // widget-type policy
    EXPECT_FALSE(fm.eligible(w("a")));
    w("a").set_focusable(true);

    // In-active-scope: a node under a different root is not eligible.
    MockWidget other("other", "Button", true);
    EXPECT_FALSE(fm.eligible(other));
}

TEST_F(FocusFixture, DeliveryAndDiagnosticCanDetachThemselvesSafely) {
    int delivery_calls = 0;
    fm.set_delivery([&](const Event&, const events::Node*) {
        fm.set_delivery({});
        ++delivery_calls;
        return true;
    });
    fm.push_scope(ScopeConfig{"main", root.get()});
    EXPECT_EQ(delivery_calls, 1);
    ASSERT_NE(fm.focused(), nullptr);

    for (const char* id : {"a", "b", "c", "d"}) {
        w(id).set_enablement(Enablement::DISABLED);
    }
    int diagnostic_calls = 0;
    fm.set_diagnostic_sink([&](std::string) {
        fm.set_diagnostic_sink({});
        ++diagnostic_calls;
    });
    fm.reevaluate("all-disabled");
    fm.reevaluate("still-disabled");
    EXPECT_EQ(diagnostic_calls, 1);
    EXPECT_EQ(fm.focused(), nullptr);
}

// --- AVUI-FOC-003: deterministic traversal ---

TEST_F(FocusFixture, TraversalOrderAndWrap) {
    push_view_scope();
    // tab_index ascending first (c:1, b:2), then tree order (a, d).
    const auto order = fm.traversal_order();
    ASSERT_EQ(order.size(), 4u);
    EXPECT_EQ(order[0]->id(), "c");
    EXPECT_EQ(order[1]->id(), "b");
    EXPECT_EQ(order[2]->id(), "a");
    EXPECT_EQ(order[3]->id(), "d");

    EXPECT_EQ(fm.focused()->id(), "c"); // push auto-focused the first
    EXPECT_TRUE(fm.focus_next());
    EXPECT_EQ(fm.focused()->id(), "b");
    fm.focus_next();
    fm.focus_next();
    EXPECT_EQ(fm.focused()->id(), "d");
    EXPECT_TRUE(fm.focus_next()); // wraps at the scope boundary
    EXPECT_EQ(fm.focused()->id(), "c");
    EXPECT_TRUE(fm.focus_previous());
    EXPECT_EQ(fm.focused()->id(), "d"); // backward wrap
}

// --- AVUI-FOC-006: ordered event sequence + cancellable request ---

TEST_F(FocusFixture, OrderedFocusEventSequence) {
    push_view_scope();
    fm.request_focus(w("a"), "test");
    events.clear();

    // a → b (siblings under root): request → out → in (no within changes:
    // root is the common ancestor and stays focus-within).
    fm.request_focus(w("b"), "test");
    EXPECT_EQ(types(), (std::vector<std::string>{"focus.request@b",
                                                 "focus.out@a", "focus.in@b"}));
    EXPECT_EQ(events[0].payload["reason"], "test");
    EXPECT_EQ(events[1].payload["old"], w("a").address());
    EXPECT_EQ(events[1].payload["new"], w("b").address());
}

TEST_F(FocusFixture, FocusWithinChangesAlongAncestorPath) {
    push_view_scope();
    fm.request_focus(w("a"), "test");
    events.clear();

    // a → d: group gains focus-within (entering, before focus.in).
    fm.request_focus(w("d"), "test");
    EXPECT_EQ(types(),
              (std::vector<std::string>{"focus.request@d", "focus.out@a",
                                        "focus.within@group", "focus.in@d"}));
    EXPECT_TRUE(events[2].payload["entering"].get<bool>());

    events.clear();
    // d → a: group loses focus-within (leaving).
    fm.request_focus(w("a"), "test");
    EXPECT_EQ(types(),
              (std::vector<std::string>{"focus.request@a", "focus.out@d",
                                        "focus.within@group", "focus.in@a"}));
    EXPECT_FALSE(events[2].payload["entering"].get<bool>());
}

TEST_F(FocusFixture, FocusRequestIsCancellable) {
    push_view_scope();
    fm.request_focus(w("a"), "test");
    events.clear();
    veto_next_request = true;
    EXPECT_FALSE(fm.request_focus(w("b"), "test"));
    EXPECT_EQ(fm.focused()->id(), "a"); // unchanged
    // Only the vetoed request was delivered — no out/in.
    EXPECT_EQ(types(), (std::vector<std::string>{"focus.request@b"}));
}

// --- AVUI-FOC-001: derived Focus state dimension ---

TEST_F(FocusFixture, FocusStateDerivation) {
    push_view_scope();
    fm.request_focus(w("d"), "test");
    EXPECT_EQ(fm.focus_state(w("d")), Focus::FOCUSED);
    EXPECT_EQ(fm.focus_state(w("group")), Focus::FOCUS_WITHIN);
    EXPECT_EQ(fm.focus_state(w("root")), Focus::FOCUS_WITHIN);
    EXPECT_EQ(fm.focus_state(w("a")), Focus::UNFOCUSED);
}

// --- AVUI-FOC-004: deterministic relocation ---

TEST_F(FocusFixture, RelocationNextPreviousDefaultNone) {
    push_view_scope();
    fm.request_focus(w("b"), "test");

    w("b").set_enablement(Enablement::DISABLED);
    fm.reevaluate();
    // Owner decision 2026-09-28 ("traversal"): next eligible in the
    // tab-index traversal order (c=1, b=2, then zeros in preorder
    // a, group, d). After b comes a.
    EXPECT_EQ(fm.focused()->id(), "a");

    w("a").set_visibility(Visibility::HIDDEN);
    fm.reevaluate();
    EXPECT_EQ(fm.focused()->id(), "d"); // next after a is d (group not
                                        // focusable)

    // d loses eligibility; wrap to the first eligible in traversal
    // order (c).
    w("group").set_visibility(Visibility::HIDDEN);
    fm.reevaluate();
    EXPECT_EQ(fm.focused()->id(), "c");

    // Nothing eligible at all → no focus + diagnostic (AVUI-FOC-004).
    w("c").set_visibility(Visibility::HIDDEN);
    fm.reevaluate();
    EXPECT_EQ(fm.focused(), nullptr);
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics[0].find("no eligible widget"), std::string::npos);
}

TEST_F(FocusFixture, RelocationToDeclaredDefault) {
    push_view_scope();
    fm.request_focus(w("d"), "test");
    // Removing the subtree never leaves dangling focus (D01:FOC-006/007).
    root->remove_child("group"); // d is gone from the tree
    fm.reevaluate();
    // No next/previous anchor → scope default (none declared) → root not
    // focusable → first eligible in traversal order.
    EXPECT_EQ(fm.focused()->id(), "c");
}

// --- AVUI-FOC-005: scope stack with history ---

TEST_F(FocusFixture, ScopePushPopRestoresHistory) {
    push_view_scope();
    fm.request_focus(w("a"), "test");

    MockWidget menu("menu", "View");
    menu.add_child(std::make_unique<MockWidget>("m1", "Button", true));
    menu.add_child(std::make_unique<MockWidget>("m2", "Button", true));

    fm.push_scope(ScopeConfig{"menu", &menu});
    EXPECT_EQ(fm.focused()->id(), "m1"); // entered: initial target
    fm.request_focus(*menu.find("m2"), "test");
    EXPECT_EQ(fm.focused()->id(), "m2");

    EXPECT_TRUE(fm.pop_scope());
    EXPECT_EQ(fm.focused()->id(), "a"); // remembered target restored
    EXPECT_EQ(fm.scope_depth(), 1u);
}

// --- §5.6.2 modal trapping FSM ---

struct ModalFixture : FocusFixture {
    std::unique_ptr<MockWidget> dialog;
    ModalFixture() {
        push_view_scope();
        fm.request_focus(w("a"), "test");
        dialog = std::make_unique<MockWidget>("dialog", "Dialog");
        dialog->add_child(std::make_unique<MockWidget>("ok", "Button", true));
        dialog->add_child(
            std::make_unique<MockWidget>("cancel", "Button", true));
        events.clear();
    }
    void push_modal(OutsidePressPolicy policy = OutsidePressPolicy::Reject) {
        ScopeConfig cfg;
        cfg.id = "dialog";
        cfg.root = dialog.get();
        cfg.modal = true;
        cfg.outside_press = policy;
        fm.push_scope(cfg);
    }
};

TEST_F(ModalFixture, ModalTrapTransitionsAndViolation) {
    push_modal();
    ASSERT_EQ(fm.transitions().size(), 2u);
    EXPECT_EQ(fm.transitions()[0].from, TrapState::UNTRAPPED);
    EXPECT_EQ(fm.transitions()[0].to, TrapState::TRAPPING);
    EXPECT_EQ(fm.transitions()[1].to, TrapState::TRAPPED);
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    EXPECT_EQ(fm.focused()->id(), "ok"); // declared initial/first eligible
    // focus.scope.pushed emitted with the scope identity (guard 1).
    EXPECT_EQ(events.front().type, "focus.scope.pushed");

    // Guard 3: focus request outside the trapping scope is rejected.
    const std::size_t n_events = events.size();
    EXPECT_FALSE(fm.request_focus(w("a"), "escape-attempt"));
    EXPECT_EQ(fm.trap_violations(), 1u);
    ASSERT_EQ(events.size(), n_events + 1);
    EXPECT_EQ(events.back().type, "focus.trap.violation");
    EXPECT_EQ(fm.focused()->id(), "ok"); // unchanged

    // Dismiss: RESTORING → UNTRAPPED, remembered target restored.
    EXPECT_TRUE(fm.pop_scope("dismissed"));
    EXPECT_EQ(fm.trap_state(), TrapState::UNTRAPPED);
    EXPECT_EQ(fm.focused()->id(), "a");
    // focus.scope.restored emitted (guard 5).
    bool saw_restored = false;
    for (const auto& e : events) {
        saw_restored = saw_restored || e.type == "focus.scope.restored";
    }
    EXPECT_TRUE(saw_restored);
}

TEST_F(ModalFixture, NestedModalStacksAndUnwindsInReverse) {
    push_modal();
    auto dialog2 = std::make_unique<MockWidget>("dialog2", "Dialog");
    dialog2->add_child(std::make_unique<MockWidget>("yes", "Button", true));

    ScopeConfig cfg{"dialog2", dialog2.get(), nullptr, true};
    fm.push_scope(cfg); // TRAPPED → TRAPPING → TRAPPED (guard 4)
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    EXPECT_EQ(fm.focused()->id(), "yes");

    fm.pop_scope(); // unwind one level: back to dialog's trap
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    EXPECT_EQ(fm.focused()->id(), "ok"); // restored within dialog
    fm.pop_scope();
    EXPECT_EQ(fm.trap_state(), TrapState::UNTRAPPED);
    EXPECT_EQ(fm.focused()->id(), "a");
}

TEST_F(FocusFixture, DestroyedScopeDefaultRelocatesWhenModalRestores) {
    ScopeConfig view{"main", root.get(), &w("a")};
    fm.push_scope(view);
    ASSERT_EQ(fm.focused()->id(), "a");

    auto modal = std::make_unique<MockWidget>("modal", "Dialog");
    modal->add_child(std::make_unique<MockWidget>("ok", "Button", true));
    fm.push_scope(ScopeConfig{"modal", modal.get(), nullptr, true});
    ASSERT_EQ(fm.focused()->id(), "ok");

    root->remove_child("a");
    EXPECT_TRUE(fm.pop_scope("restore-after-destroy"));
    ASSERT_NE(fm.focused(), nullptr);
    EXPECT_EQ(fm.focused()->id(), "c");
}

TEST_F(ModalFixture, EmptyModalFailsToRestoringWithDiagnostic) {
    auto empty_dialog = std::make_unique<MockWidget>("empty", "Dialog");
    // No focusable content and the root itself is not focusable (guard 2).
    ScopeConfig cfg{"empty", empty_dialog.get(), nullptr, true};
    fm.push_scope(cfg);
    EXPECT_EQ(fm.trap_state(), TrapState::UNTRAPPED);
    EXPECT_EQ(fm.scope_depth(), 1u); // unwound
    bool saw_empty = false;
    for (const auto& e : events) {
        saw_empty = saw_empty || e.type == "focus.trap.empty";
    }
    EXPECT_TRUE(saw_empty);
    // FSM passed through RESTORING.
    bool saw_restoring = false;
    for (const auto& t : fm.transitions()) {
        saw_restoring = saw_restoring || t.to == TrapState::RESTORING;
    }
    EXPECT_TRUE(saw_restoring);
    EXPECT_EQ(fm.focused()->id(), "a"); // prior focus untouched
}

TEST_F(ModalFixture, OutsidePressPolicies) {
    push_modal(OutsidePressPolicy::Reject);
    EXPECT_TRUE(fm.outside_pointer_press());
    EXPECT_EQ(fm.trap_violations(), 1u);
    EXPECT_EQ(fm.trap_state(), TrapState::TRAPPED);
    fm.pop_scope();

    push_modal(OutsidePressPolicy::Dismiss);
    bool notified = false;
    fm.set_outside_dismiss_handler("dialog", [&] {
        notified = true;
        EXPECT_EQ(fm.trap_state(), TrapState::UNTRAPPED);
        ASSERT_NE(fm.active_scope(), nullptr);
        EXPECT_EQ(fm.active_scope()->id, "main");
    });
    EXPECT_TRUE(fm.outside_pointer_press()); // dismisses the modal
    EXPECT_TRUE(notified);
    EXPECT_EQ(fm.trap_state(), TrapState::UNTRAPPED);
    EXPECT_EQ(fm.scope_depth(), 1u);
}

// --- AVUI-FOC-008: spatial navigation (opt-in per scope) ---

TEST_F(FocusFixture, SpatialNavigation) {
    // Layout: a at (0,0,5,1), b at (10,0,5,1), c at (0,5,5,1).
    w("a").set_frame(Rect{0, 0, 5, 1});
    w("b").set_frame(Rect{10, 0, 5, 1});
    w("c").set_frame(Rect{0, 5, 5, 1});
    w("d").set_frame(Rect{10, 5, 5, 1});

    ScopeConfig cfg{"main", root.get()};
    cfg.spatial_nav = true;
    fm.push_scope(cfg);

    fm.request_focus(w("a"), "test");
    EXPECT_TRUE(fm.focus_spatial(Direction::Right));
    EXPECT_EQ(fm.focused()->id(), "b");
    EXPECT_TRUE(fm.focus_spatial(Direction::Down));
    EXPECT_EQ(fm.focused()->id(), "d");
    EXPECT_TRUE(fm.focus_spatial(Direction::Left));
    EXPECT_EQ(fm.focused()->id(), "c");
    EXPECT_TRUE(fm.focus_spatial(Direction::Up));
    EXPECT_EQ(fm.focused()->id(), "a");
    EXPECT_FALSE(fm.focus_spatial(Direction::Up)); // nothing above
}

TEST_F(FocusFixture, SpatialNavigationRequiresOptIn) {
    fm.push_scope(ScopeConfig{"main", root.get()}); // spatial_nav off
    EXPECT_FALSE(fm.focus_spatial(Direction::Right));
}

// --- §5.6.2 guard 6: atomic scope-stack suspend/restore on view switch ---

TEST_F(FocusFixture, SuspendRestoreScopeStack) {
    push_view_scope();
    fm.request_focus(w("b"), "test");
    auto suspended = fm.suspend_scopes();
    EXPECT_EQ(fm.scope_depth(), 0u);
    EXPECT_EQ(fm.focused(), nullptr);
    fm.restore_scopes(std::move(suspended));
    EXPECT_EQ(fm.scope_depth(), 1u);
    EXPECT_EQ(fm.focused()->id(), "b"); // history survived the view switch
}

TEST_F(FocusFixture, SuspendRestoreDropsDestroyedTargetsAndRelocates) {
    ScopeConfig scope{"main", root.get(), &w("a")};
    fm.push_scope(scope);
    ASSERT_EQ(fm.focused()->id(), "a");

    auto suspended = fm.suspend_scopes();
    root->remove_child("a");
    fm.restore_scopes(std::move(suspended));

    ASSERT_NE(fm.active_scope(), nullptr);
    EXPECT_EQ(fm.active_scope()->default_target, nullptr);
    ASSERT_NE(fm.focused(), nullptr);
    EXPECT_EQ(fm.focused()->id(), "c");
}

TEST_F(FocusFixture, SuspendRestoreDropsDestroyedScopeRoot) {
    push_view_scope();
    auto suspended = fm.suspend_scopes();
    root.reset();

    fm.restore_scopes(std::move(suspended));

    ASSERT_NE(fm.active_scope(), nullptr);
    EXPECT_EQ(fm.active_scope()->root, nullptr);
    EXPECT_EQ(fm.focused(), nullptr);
}

// --- AVUI-FOC-006: oscillation bounded by the dispatch depth limit ---

TEST_F(FocusFixture, FocusOscillationBounded) {
    push_view_scope();
    int toggle = 0;
    fm.set_delivery([this, &toggle](const Event& e, const events::Node*) {
        if (e.type == "focus.in") {
            // Pathological handler: every focus change requests another.
            fm.request_focus(toggle++ % 2 == 0 ? w("a") : w("b"), "loop");
        }
        return true;
    });
    fm.request_focus(w("a"), "start");
    EXPECT_FALSE(diagnostics.empty());
    EXPECT_NE(diagnostics.front().find("oscillation"), std::string::npos);
    EXPECT_NE(diagnostics.front().find("16"), std::string::npos);
}

} // namespace
} // namespace avui::focus::test

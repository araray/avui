// AVUI central FocusManager (§5.6.1/5.6.2, AVUI-FOC-001…009) — one per
// Application. Widgets never set focus directly; every focus change is a
// request to the FocusManager (§5.6.1). The Focus state dimension
// (UNFOCUSED/FOCUSED/FOCUS_WITHIN, core/state.hpp) is derived solely from
// this service (AVUI-FOC-001) — there is no focus storage on nodes.
//
//   - Eligibility 6-tuple (AVUI-FOC-002): mounted, effectively visible,
//     enabled, available, inside the active scope, focusable by widget-type
//     policy — evaluated against the orthogonal state dimensions of file 02
//     §3.4.1 via events::Node.
//   - Deterministic traversal (AVUI-FOC-003): explicit tab_index ascending
//     first, then tree/declaration order; Tab/Shift-Tab wrap at the scope
//     boundary; optional spatial navigation per scope (AVUI-FOC-008).
//   - Deterministic relocation on eligibility loss (AVUI-FOC-004): next
//     eligible → previous → scope root or declared default → no focus with
//     a diagnostic.
//   - Scope stack with per-scope history (AVUI-FOC-005) and the modal
//     focus-trapping FSM UNTRAPPED/TRAPPING/TRAPPED/RESTORING of §5.6.2;
//     trap violations are counted and diagnosable (AVUI-FOC-009).
//   - Ordered focus event sequence (AVUI-FOC-006): focus.request
//     (cancellable) → focus.out → focus.within changes → focus.in.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/core/state.hpp>
#include <avui/events/node.hpp>
#include <avui/runtime/event.hpp>

namespace avui::focus {

// Modal focus-trapping FSM states (§5.6.2).
enum class TrapState : std::uint8_t {
    UNTRAPPED, // no trapping scope; focus roams the active view scope
    TRAPPING,  // modal pushed; ordered focus delivery into it in progress
    TRAPPED,   // focus confined to the modal scope
    RESTORING, // modal popped; restoring focus from scope history
};

const char* to_string(TrapState state) noexcept;

// What an outside pointer press does while TRAPPED (§5.6.2 guard 3; the
// dialog contract of file 05 declares this per overlay).
enum class OutsidePressPolicy : std::uint8_t { Reject, Dismiss };

// Arrow-key directions for optional spatial navigation (AVUI-FOC-008).
enum class Direction : std::uint8_t { Up, Down, Left, Right };

// One focus scope (view, dialog, or menu; §5.6.2).
struct ScopeConfig {
    std::string id;
    const events::Node* root = nullptr; // subtree the scope covers
    // Declared initial/default target (TRAPPING guard 2, relocation step 3).
    const events::Node* default_target = nullptr;
    bool modal = false; // modal scopes drive the trapping FSM
    OutsidePressPolicy outside_press = OutsidePressPolicy::Reject;
    bool spatial_nav = false; // AVUI-FOC-008 opt-in
};

// One FSM transition record (for diagnostics and the FSM transition corpus).
struct TrapTransition {
    TrapState from;
    TrapState to;
    std::string scope_id;
    std::string reason;
};

class FocusManager : private events::Node::DestroyListener {
  public:
    struct Config {
        // Focus-change recursion bound: the feedback-loop depth limit of
        // §5.6.6 applied to focus oscillation (AVUI-FOC-006, AVUI-EVT-008;
        // events.max_depth, default 16).
        std::size_t max_depth = 16;
    };

    // The emitter stamps focus events into the Application sequence domain.
    explicit FocusManager(EventEmitter emitter)
        : FocusManager(std::move(emitter), Config{}) {}
    FocusManager(EventEmitter emitter, Config config);
    ~FocusManager() override; // unregisters destroy watchers

    FocusManager(const FocusManager&) = delete;
    FocusManager& operator=(const FocusManager&) = delete;

    // Delivery hook for the ordered focus event sequence (AVUI-FOC-006).
    // Receives (event, node it concerns — nullptr for scope/trap
    // diagnostics). Only focus.request consumes the return value: returning
    // false cancels the change (the cancellable request of §5.6.2).
    using Delivery = std::function<bool(const Event&, const events::Node*)>;
    void set_delivery(Delivery delivery) { delivery_ = std::move(delivery); }

    // Diagnostic sink for the no-eligible-target case of AVUI-FOC-004 (not
    // a Table 5.9 event; a logged diagnostic with the request chain).
    void set_diagnostic_sink(std::function<void(std::string)> sink) {
        diagnostic_ = std::move(sink);
    }

    // --- eligibility (AVUI-FOC-002) ---
    // The 6-tuple, evaluated against the orthogonal state dimensions. With
    // `respect_scope` false, the in-active-scope term is skipped (used for
    // relocation probing inside a named scope).
    bool eligible(const events::Node& node) const;
    bool eligible_in(const events::Node& node,
                     const events::Node& scope_root) const;

    // --- traversal (AVUI-FOC-003) ---
    // Eligible nodes of the active scope in traversal order: tab_index > 0
    // ascending first, then tree/declaration (preorder) order.
    std::vector<const events::Node*> traversal_order() const;

    // --- focus changes (the ONLY path; widgets never set focus directly) ---
    // Returns true when focus moved. Emits the ordered AVUI-FOC-006
    // sequence; focus.request may cancel. Rejected (and counted as
    // focus.trap.violation) when TRAPPED and the target is outside the
    // trapping scope (§5.6.2 guard 3).
    bool request_focus(const events::Node& node, std::string reason);
    bool focus_next(std::string reason = "traverse-next");     // Tab, wraps
    bool focus_previous(std::string reason = "traverse-prev"); // Shift-Tab
    // Spatial navigation (AVUI-FOC-008): nearest eligible node in `dir` by
    // frame geometry; deterministic tie-break by traversal order. No-op
    // (false) unless the active scope opts in.
    bool focus_spatial(Direction dir, std::string reason = "spatial");

    const events::Node* focused() const;
    // The derived Focus state dimension (AVUI-FOC-001): FOCUSED for the
    // focused widget, FOCUS_WITHIN for its ancestors within the active
    // scope, UNFOCUSED otherwise.
    Focus focus_state(const events::Node& node) const;

    // --- scope stack (AVUI-FOC-005) ---
    void push_scope(ScopeConfig scope, std::string reason = "scope-pushed");
    // Pops the active scope, restoring the remembered target of the scope
    // beneath (RESTORING for modals). Returns false with no scope to pop.
    bool pop_scope(std::string reason = "scope-popped");
    std::size_t scope_depth() const { return scopes_.size(); }
    const ScopeConfig* active_scope() const;
    // AVUI-FOC-009: the topmost MODAL scope while TRAPPED (nullptr
    // otherwise). The active scope may be a non-modal scope pushed above
    // the modal one; key routing clips at the trapping modal's root, not
    // the topmost scope's.
    const ScopeConfig* trapping_scope() const;
    // Runtime-only notification for a Dismiss outside press. The manager
    // restores focus first, then calls the handler so the visual overlay can
    // be removed outside the trap transition. Scope pop drops the handler.
    void set_outside_dismiss_handler(std::string scope_id,
                                     std::function<void()> handler);

    // View switches (§5.6.2 guard 6): suspend and restore the whole scope
    // stack atomically with the view; a scope never outlives its view.
    struct SuspendedStack; // opaque snapshot (below)
    SuspendedStack suspend_scopes();
    void restore_scopes(SuspendedStack stack);

    // --- relocation (AVUI-FOC-004) ---
    // Re-evaluate the focused widget's eligibility (after a hide/disable/
    // unmount/scope change) and relocate deterministically when lost.
    // Removing a subtree never leaves dangling focus: a destroyed focused
    // node is detected automatically via its Node destroy listener and the
    // pointer cleared; call reevaluate() after unmounts to run relocation.
    void reevaluate(std::string reason = "eligibility-lost");

    // --- modal trapping FSM (§5.6.2) ---
    TrapState trap_state() const { return trap_; }
    std::uint64_t trap_violations() const { return trap_violations_; }
    const std::vector<TrapTransition>& transitions() const {
        return transitions_;
    }
    // Outside pointer press while TRAPPED: Reject counts a violation and
    // swallows; Dismiss pops the modal (§5.6.2 guard 3). Returns true when
    // the press was consumed by the trap.
    bool outside_pointer_press();
    // AVUI-FOC-009: count a key event the router found aimed outside the
    // trapping scope (the router consumes the key itself). No-op unless
    // the trap is currently engaged.
    void record_key_trap_violation(const events::Node* target,
                                   std::string reason);

  private:
    struct ScopeState {
        ScopeConfig config;
        // Current focus while the scope is active; per-scope history (the
        // remembered target of AVUI-FOC-005) while it is suspended beneath
        // another scope.
        const events::Node* focused = nullptr;
    };

    bool deliver(const Event& e, const events::Node* node);
    void diagnose(const std::string& message);
    void transition_to(TrapState to, std::string scope_id, std::string reason);
    // AVUI-FOC-009: count one trap violation, emit focus.trap.violation
    // with `cause`, and log a diagnostic-sink line.
    void record_trap_violation(std::string scope_id,
                               const events::Node* target, std::string cause,
                               std::string reason);

    // The ordered AVUI-FOC-006 sequence for old → new.
    bool change_focus(ScopeState& scope, const events::Node* old_node,
                      const events::Node* new_node, const std::string& reason);

    // AVUI-FOC-004 relocation inside a scope: next eligible → previous →
    // scope root or declared default → none + diagnostic.
    const events::Node* relocate(const ScopeState& scope,
                                 const events::Node* from) const;
    std::vector<const events::Node*>
    traversal_order(const ScopeState& scope) const;

    EventEmitter emitter_;
    Config config_;
    Delivery delivery_;
    std::function<void(std::string)> diagnostic_;

    // Dangling-scope protection (AVUI-FOC-004, D01:FOC-006/007): every node
    // referenced as a scope root, default target, or focused target is
    // watched for destruction. on_node_destroyed clears the pointer (never
    // dereferences it); the next reevaluate/pop relocates from a null anchor.
    void watch(const events::Node* node);
    void unwatch(const events::Node* node);
    bool watched(const events::Node* node) const;
    void on_node_destroyed(const events::Node* node) override;
    std::vector<const events::Node*> watched_;

    std::vector<ScopeState> scopes_;
    TrapState trap_ = TrapState::UNTRAPPED;
    std::uint64_t trap_violations_ = 0;
    std::vector<TrapTransition> transitions_;
    std::map<std::string, std::function<void()>> outside_dismiss_handlers_;

    // Oscillation guard (AVUI-FOC-006, D01:FOC-010): active change depth and
    // the request chain for diagnosis.
    std::size_t change_depth_ = 0;
    std::vector<std::string> request_chain_;
    bool depth_diagnosed_ = false; // logged once per cycle (AVUI-EVT-008)
};

// Opaque scope-stack snapshot for guard-6 view switches.
struct FocusManager::SuspendedStack {
    std::vector<ScopeState> scopes;
    TrapState trap = TrapState::UNTRAPPED;
};

} // namespace avui::focus

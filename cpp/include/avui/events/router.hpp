// AVUI event router (§5.6.6, AVUI-EVT-006…012) — capture → target → bubble
// routing over the node tree with handled/default-prevented semantics, the
// two-phase key resolution rule (phase one is commands::Keymap::effective,
// Table 5.10), handler exception isolation surfacing widget.error
// (AVUI-EVT-007), the dispatch depth cap (events.max_depth, default 16,
// AVUI-EVT-008), reserved emergency bindings evaluated before any widget
// handler (AVUI-EVT-009), hit testing + pointer capture (AVUI-EVT-010/011),
// keyboard/pointer activation convergence on the same semantic command
// (AVUI-EVT-012), and the modal key trap clipping key walks to the
// trapping scope (AVUI-FOC-009).
//
// Safe mutation policy (AVUI-EVT-006): handlers request mutations (focus
// changes, commands, invalidation); nothing here mutates the tree
// structurally mid-dispatch — structural changes ride the queue and apply
// at frame boundaries (AVUI-REN-009).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/commands/keymap.hpp>
#include <avui/events/node.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/event.hpp>
#include <avui/tags/predicate.hpp>

#include <map>

namespace avui::events {

class Router;

// The mutable per-dispatch context handed to handlers (§5.6.6): the event
// record is mutated ONLY through these APIs and is immutable once dispatch
// completes (Schema 5.3 field rules).
class EventContext {
  public:
    const Event& event() const { return event_; }
    EventPhase phase() const { return phase_; }
    // The node whose handler is currently invoked (nullptr for direct).
    const Node* current() const { return current_; }

    void mark_handled() { event_.handled = true; }
    void prevent_default() { event_.default_prevented = true; }
    void stop_propagation() { stopped_ = true; }

    bool handled() const { return event_.handled; }
    bool propagation_stopped() const { return stopped_; }

    // Dispatch a semantic command from a handler (§5.6.6: handlers may
    // dispatch commands); inherits the event's trace ID (correlation).
    commands::CommandResult dispatch_command(std::string_view id,
                                             nlohmann::json args = nullptr);

  private:
    friend class Router;
    EventContext(Router& router, Event& event, EventPhase phase,
                 const Node* current)
        : router_(&router), event_(event), phase_(phase), current_(current) {}

    Router* router_;
    Event& event_;
    EventPhase phase_;
    const Node* current_;
    bool stopped_ = false;
};

class Router : private Node::DestroyListener {
  public:
    struct Config {
        // Dispatch depth cap (events.max_depth, AVUI-EVT-008): beyond it the
        // dispatch is dropped and logged once per cycle.
        std::size_t max_depth = 16;
        // Slow-handler reporting threshold (AVUI-PERF-004, development
        // mode): handlers measuring longer, on the emitter's clock, are
        // reported through the diagnostic sink. 0 disables reporting.
        std::int64_t slow_handler_threshold_ms = 0;
    };

    Router(EventEmitter emitter, commands::CommandRegistry& commands,
           Config config);
    Router(EventEmitter emitter, commands::CommandRegistry& commands)
        : Router(std::move(emitter), commands, Config{}) {}
    ~Router() override; // unregisters destroy watchers

    Router(const Router&) = delete;
    Router& operator=(const Router&) = delete;

    using Handler = std::function<void(EventContext&)>;

    // Register a node handler for an event type pattern (exact dotted name,
    // trailing glob `input.mouse.*`, or `*`; the shared EventPattern of
    // file 08). capture=true runs during the capture walk (root→leaf),
    // capture=false at target/bubble. Returns a registration ID.
    std::uint64_t add_handler(const Node& node, std::string type_pattern,
                              Handler handler, bool capture = false);
    bool remove_handler(std::uint64_t registration);

    // Widget-type default action (the §5.6.6 lookup-order step before
    // input.key.unhandled), keyed by registered type name.
    void set_default_key_handler(std::string type_name,
                                 std::function<bool(EventContext&)> handler);

    // --- wiring ---
    commands::Keymap& keymap() { return keymap_; }
    commands::CommandRegistry& commands() { return commands_; }
    void set_focus_manager(focus::FocusManager* fm) { focus_ = fm; }
    // Active view ID provider for KeyContext (file 03 view switching).
    void set_view_id_provider(std::function<std::string()> provider) {
        view_id_ = std::move(provider);
    }
    // Composed-frame roots for hit testing, in stacking order (base view
    // first, topmost overlay last).
    void set_roots(std::vector<const Node*> roots) {
        roots_ = std::move(roots);
    }
    const std::vector<const Node *> &roots() const { return roots_; }

    // Post-dispatch journal: receives every event once dispatch completes,
    // with its final handled/default_prevented state (Schema 5.3 immutability
    // boundary). widget.error and other direct events also land here.
    void set_journal(std::function<void(const Event&)> journal) {
        journal_ = std::move(journal);
    }
    // Diagnostics sink (depth-cap drops, handler exception log lines; the
    // widget.error event itself is emitted separately).
    void set_diagnostic_sink(std::function<void(std::string)> sink) {
        diagnostic_ = std::move(sink);
    }

    // --- dispatch ---
    // Route `event` at `target` through capture → target → bubble
    // (AVUI-EVT-006). Key events consult the effective keymap set at the
    // target phase, then the widget-type default action, then — unhandled —
    // emit input.key.unhandled.
    void dispatch(Event event, const Node& target);
    // Mutable counterpart used by runtime coordinators that must observe the
    // final handled/default_prevented state (for example cancellable
    // focus.request delivery).
    void dispatch_in_place(Event& event, const Node& target);
    // Direct phase (Table 5.9): no tree walk; journal + sink only.
    void dispatch_direct(Event event);
    void dispatch_direct_in_place(Event& event);
    // Normalized input entry point (lane 1): key events route at the
    // focused widget; mouse events hit-test (respecting pointer capture and
    // the modal trap) and drive activation convergence (AVUI-EVT-012).
    void dispatch_input(Event event);

    // --- pointer capture (AVUI-EVT-011) ---
    const Node* pointer_capture() const { return capture_; }
    const Node* pointer_hover() const { return hover_; }
    void release_pointer_capture(); // explicit release (no cancel event)

    std::size_t dispatch_depth() const { return depth_; }

  private:
    friend class EventContext;

    struct HandlerEntry {
        std::uint64_t id;
        const Node* node;
        tags::EventPattern pattern;
        Handler handler;
        bool capture;
    };

    // Depth guard; returns false when the dispatch must be dropped
    // (AVUI-EVT-008) after logging once per cycle.
    bool enter_dispatch(const Event& event);
    void leave_dispatch();
    void journal_event(const Event& event);

    // Returns true when the handler stopped propagation.
    bool invoke_handler(HandlerEntry& entry, Event& event, EventPhase phase,
                        const Node& current);
    void emit_widget_error(const Event& event, const Node& node,
                           const std::string& error);
    void diagnose(const std::string& message);
    // AVUI-PERF-004 development-mode reporting; no-op when the threshold is
    // disabled or the measured duration is within it.
    void note_slow_handler(const Event& event, const Node& node,
                           std::int64_t elapsed_ms) const;

    commands::KeyContext key_context() const;
    commands::CommandResult invoke_from_context(const EventContext& ctx,
                                                std::string_view id,
                                                nlohmann::json args);
    // Fires the effective binding / default action / activation for a key
    // event at its target; returns true when the key was handled.
    bool resolve_key(Event& event, const Node& target);
    bool dispatch_emergency(Event& event, const Node* target);
    void dispatch_key_unhandled(const Event& key_event, const Node& target);
    // AVUI-FOC-009: a modal scope is topmost and focus is trapped.
    bool key_trap_engaged() const;
    // AVUI-FOC-009: while trapped, key events (input.key.pressed and its
    // input.key.unhandled echo) stay inside the trapping scope's subtree.
    // Returns true when the event was aimed outside the trap (the caller
    // consumes it and a violation is counted); otherwise rewrites `chain`
    // to the suffix rooted at the trapping scope's root and returns false.
    bool trap_key_chain(const Event& event, const Node& target,
                        std::vector<const Node*>& chain) const;

    void dispatch_mouse(Event& event);
    void cancel_capture_ineligible();
    void update_pointer_hover(const Node* target);

    EventEmitter emitter_;
    commands::CommandRegistry& commands_;
    Config config_;
    commands::Keymap keymap_;
    focus::FocusManager* focus_ = nullptr;
    std::function<std::string()> view_id_;
    std::vector<const Node*> roots_;
    // Buffers backing KeyContext string_views (key_context() is const).
    mutable std::string view_id_buffer_;
    mutable std::string scope_id_buffer_;

    std::vector<HandlerEntry> handlers_;
    std::uint64_t next_handler_id_ = 1;
    std::map<std::string, std::function<bool(EventContext&)>> default_keys_;

    std::function<void(const Event&)> journal_;
    std::function<void(std::string)> diagnostic_;

    std::size_t depth_ = 0;
    bool depth_diagnosed_ = false;

    // Pointer capture + activation pairing (AVUI-EVT-011/012). Both are
    // destroy-watched (AVUI-EVT-011: capture revoked on unmount) — a dying
    // node clears the pointer without a cancel event (there is no live
    // capturer left to receive it).
    void on_node_destroyed(const Node* node) override;
    const Node* capture_ = nullptr;
    const Node* press_target_ = nullptr;
    const Node* hover_ = nullptr;
};

} // namespace avui::events

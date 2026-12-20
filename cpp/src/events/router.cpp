// events/router.hpp implementation (§5.6.6, AVUI-EVT-006…012).
#include <avui/events/router.hpp>

#include <avui/input/keys.hpp>

#include <stdexcept>

namespace avui::events {

commands::CommandResult EventContext::dispatch_command(std::string_view id,
                                                       nlohmann::json args) {
    return router_->invoke_from_context(*this, id, std::move(args));
}

Router::Router(EventEmitter emitter, commands::CommandRegistry& commands,
               Config config)
    : emitter_(std::move(emitter)), commands_(commands), config_(config) {}

Router::~Router() {
    if (hover_ != nullptr) {
        hover_->set_pointer_hovered(false);
        hover_->remove_destroy_listener(this);
    }
    if (capture_ != nullptr && capture_ != hover_) {
        capture_->remove_destroy_listener(this);
    }
    if (press_target_ != nullptr && press_target_ != capture_ &&
        press_target_ != hover_) {
        press_target_->remove_destroy_listener(this);
    }
}

void Router::on_node_destroyed(const Node* node) {
    // Called from ~Node: compare pointers only, never dereference.
    if (capture_ == node) {
        capture_ = nullptr; // unmount revokes capture (AVUI-EVT-011)
    }
    if (press_target_ == node) {
        press_target_ = nullptr;
    }
    if (hover_ == node) {
        hover_ = nullptr;
    }
    // Purge the dead node's handler registrations (pointer compare only).
    for (auto it = handlers_.begin(); it != handlers_.end();) {
        it = it->node == node ? handlers_.erase(it) : std::next(it);
    }
}

std::uint64_t Router::add_handler(const Node& node, std::string type_pattern,
                                  Handler handler, bool capture) {
    if (type_pattern.empty()) {
        throw std::invalid_argument(
            "event handler pattern must be non-empty");
    }
    if (!handler) {
        throw std::invalid_argument("event handler must be callable");
    }
    tags::EventPattern pattern;
    if (type_pattern == "*") {
        pattern.kind = tags::EventPattern::Kind::Any;
    } else if (type_pattern.size() > 2 &&
               type_pattern.compare(type_pattern.size() - 2, 2, ".*") == 0) {
        pattern.kind = tags::EventPattern::Kind::PrefixGlob;
        pattern.value = type_pattern.substr(0, type_pattern.size() - 2);
    } else {
        pattern.kind = tags::EventPattern::Kind::Exact;
        pattern.value = std::move(type_pattern);
    }
    const std::uint64_t id = next_handler_id_++;
    handlers_.push_back(HandlerEntry{id, &node, std::move(pattern),
                                     std::move(handler), capture});
    return id;
}

bool Router::remove_handler(std::uint64_t registration) {
    for (auto it = handlers_.begin(); it != handlers_.end(); ++it) {
        if (it->id == registration) {
            handlers_.erase(it);
            return true;
        }
    }
    return false;
}

void Router::set_default_key_handler(
    std::string type_name, std::function<bool(EventContext&)> handler) {
    if (type_name.empty()) {
        throw std::invalid_argument(
            "default key handler type name must be non-empty");
    }
    if (!handler) {
        default_keys_.erase(type_name);
        return;
    }
    default_keys_[std::move(type_name)] = std::move(handler);
}

void Router::diagnose(const std::string& message) {
    const auto diagnostic = diagnostic_;
    if (diagnostic) {
        diagnostic(message);
    }
}

void Router::journal_event(const Event& event) {
    const auto journal = journal_;
    if (journal) {
        journal(event);
    }
}

bool Router::enter_dispatch(const Event& event) {
    if (depth_ >= config_.max_depth) {
        // AVUI-EVT-008: drop and log once per cycle with the event identity.
        if (!depth_diagnosed_) {
            depth_diagnosed_ = true;
            diagnose("event dispatch dropped: depth exceeds events.max_depth " +
                     std::to_string(config_.max_depth) + " (AVUI-EVT-008): " +
                     event.type + " seq=" + std::to_string(event.seq));
        }
        return false;
    }
    ++depth_;
    return true;
}

void Router::leave_dispatch() {
    --depth_;
    if (depth_ == 0) {
        depth_diagnosed_ = false;
    }
}

void Router::emit_widget_error(const Event& event, const Node& node,
                               const std::string& error) {
    // AVUI-EVT-007 [DS:EVT-021]: logged with the event identity, surfaced as
    // widget.error, never propagated into the dispatcher.
    diagnose("handler exception dispatching " + event.type +
             " seq=" + std::to_string(event.seq) + " at widget '" +
             std::string(node.id()) + "': " + error);
    Event err = emitter_.emit("widget.error",
                              {{"event_type", event.type},
                               {"event_seq", event.seq},
                               {"node", std::string(node.id())},
                               {"error", error}},
                              node.address(), EventPhase::Direct, {},
                              event.trace_id);
    dispatch_direct(std::move(err));
}

bool Router::invoke_handler(HandlerEntry& entry, Event& event, EventPhase phase,
                            const Node& current) {
    EventContext ctx(*this, event, phase, &current);
    const std::int64_t threshold = config_.slow_handler_threshold_ms;
    const std::int64_t start_ms =
        threshold > 0 ? emitter_.clock().now_ms() : 0;
    try {
        entry.handler(ctx);
    } catch (const std::exception& ex) {
        emit_widget_error(event, current, ex.what());
    } catch (...) {
        emit_widget_error(event, current, "unknown handler exception");
    }
    if (threshold > 0) {
        note_slow_handler(event, current, emitter_.clock().now_ms() - start_ms);
    }
    return ctx.propagation_stopped();
}

void Router::note_slow_handler(const Event& event, const Node& node,
                               std::int64_t elapsed_ms) const {
    const std::int64_t threshold = config_.slow_handler_threshold_ms;
    if (threshold <= 0 || elapsed_ms <= threshold || !diagnostic_) {
        return;
    }
    diagnostic_("slow handler: dispatching " + event.type + " seq=" +
                std::to_string(event.seq) + " at widget '" +
                std::string(node.id()) + "' took " +
                std::to_string(elapsed_ms) +
                " ms (threshold " + std::to_string(threshold) +
                " ms; AVUI-PERF-004)");
}

commands::KeyContext Router::key_context() const {
    commands::KeyContext ctx;
    const auto view_id = view_id_;
    view_id_buffer_ = view_id ? view_id() : "";
    ctx.view_id = view_id_buffer_;
    ctx.focused = focus_ != nullptr ? focus_->focused() : nullptr;
    const focus::ScopeConfig* scope =
        focus_ != nullptr ? focus_->active_scope() : nullptr;
    scope_id_buffer_ = scope != nullptr ? scope->id : "";
    ctx.scope_id = scope_id_buffer_;
    // AVUI-FOC-009: layers below ModalScope stop contributing while a
    // modal scope is topmost and focus is trapped.
    ctx.trapped = focus_ != nullptr &&
                  focus_->trap_state() == focus::TrapState::TRAPPED;
    return ctx;
}

commands::CommandResult Router::invoke_from_context(const EventContext& ctx,
                                                    std::string_view id,
                                                    nlohmann::json args) {
    commands::CommandContext cctx;
    cctx.args = nullptr;
    cctx.target = ctx.current();
    const commands::KeyContext kctx = key_context();
    cctx.view_id = kctx.view_id;
    cctx.scope_id = kctx.scope_id;
    cctx.trace_id = ctx.event().trace_id; // correlation (AVUI-CMD-001)
    return commands_.invoke(id, std::move(args), std::move(cctx));
}

bool Router::resolve_key(Event& event, const Node& target) {
    const std::string key_text = event.payload.value("key", "");
    if (key_text.empty()) {
        return false;
    }
    input::KeyChord chord;
    try {
        chord = input::parse_key_chord(key_text);
    } catch (const input::KeyError&) {
        return false;
    }
    const commands::KeyContext ctx = key_context();
    if (const commands::KeyBinding* binding = keymap_.effective(chord, ctx)) {
        // Phase two of §5.6.6: the effective set computed in phase one
        // already removed shadowed lower-layer bindings.
        bool fired = false;
        if (!binding->command.empty()) {
            commands::CommandContext cctx;
            cctx.target = &target;
            cctx.view_id = ctx.view_id;
            cctx.scope_id = ctx.scope_id;
            cctx.trace_id = event.trace_id;
            const commands::CommandResult r =
                commands_.invoke(binding->command, nullptr, std::move(cctx));
            fired = r.status != commands::CommandStatus::Disabled &&
                    r.status != commands::CommandStatus::Unknown;
        } else if (binding->action) {
            fired = binding->action(ctx);
        }
        if (fired) {
            event.handled = true;
            return true;
        }
    }
    // Widget-type default action (§5.6.6 lookup order), then keyboard
    // activation convergence (AVUI-EVT-012): Enter/Space dispatch the
    // widget's activation command — the same command a pointer click sends.
    const auto it = default_keys_.find(std::string(target.type_name()));
    if (it != default_keys_.end()) {
        const auto handler = it->second;
        EventContext ctx2(*this, event, EventPhase::Target, &target);
        const std::int64_t threshold = config_.slow_handler_threshold_ms;
        const std::int64_t start_ms =
            threshold > 0 ? emitter_.clock().now_ms() : 0;
        bool fired = false;
        try {
            fired = handler(ctx2);
        } catch (const std::exception& ex) {
            emit_widget_error(event, target, ex.what());
        }
        if (threshold > 0) {
            note_slow_handler(event, target, emitter_.clock().now_ms() - start_ms);
        }
        if (fired) {
            event.handled = true;
            return true;
        }
    }
    // Progressive keyboard protocols can identify repeated key presses.
    // An activation key's repeat is consumed but never invokes again: one
    // physical interaction means one semantic activation (AVUI-WID-013).
    const bool activation_key = chord == input::make_chord("Enter") ||
                                chord == input::make_chord("Space");
    if (activation_key && event.payload.value("repeat", false)) {
        event.handled = true;
        return true;
    }
    if ((chord == input::make_chord("Enter") ||
         chord == input::make_chord("Space")) &&
        !target.activation_command().empty()) {
        commands::CommandContext cctx;
        cctx.target = &target;
        cctx.view_id = ctx.view_id;
        cctx.scope_id = ctx.scope_id;
        cctx.trace_id = event.trace_id;
        const commands::CommandResult r = commands_.invoke(
            std::string(target.activation_command()), nullptr, std::move(cctx));
        if (r.status != commands::CommandStatus::Disabled &&
            r.status != commands::CommandStatus::Unknown) {
            event.handled = true;
            return true;
        }
    }
    return false;
}

void Router::dispatch_key_unhandled(const Event& key_event,
                                    const Node& target) {
    // Final step of the §5.6.6 lookup order.
    Event unhandled = emitter_.emit(
        "input.key.unhandled", {{"key", key_event.payload.value("key", "")}},
        target.address(), EventPhase::Target, {}, key_event.trace_id);
    dispatch(std::move(unhandled), target);
}

bool Router::dispatch_emergency(Event& event, const Node* target) {
    if (event.type != "input.key.pressed") {
        return false;
    }
    const std::string key_text = event.payload.value("key", "");
    if (key_text.empty()) {
        return false;
    }
    try {
        const input::KeyChord chord = input::parse_key_chord(key_text);
        for (const commands::KeyBinding& binding :
             commands::Keymap::emergency_bindings()) {
            if (!(binding.chord == chord)) {
                continue;
            }
            commands::CommandContext context;
            context.target = target;
            const commands::KeyContext key = key_context();
            context.view_id = key.view_id;
            context.scope_id = key.scope_id;
            context.trace_id = event.trace_id;
            commands_.invoke(binding.command, nullptr, std::move(context));
            event.handled = true;
            journal_event(event);
            return true;
        }
    } catch (const input::KeyError&) {
        // Malformed key name: normal routing owns the resulting behavior.
    }
    return false;
}

bool Router::key_trap_engaged() const {
    // AVUI-FOC-009: a modal scope is topmost and focus is trapped.
    return focus_ != nullptr &&
           focus_->trap_state() == focus::TrapState::TRAPPED;
}

bool Router::trap_key_chain(const Event& event, const Node& target,
                           std::vector<const Node*>& chain) const {
    // AVUI-FOC-009 modal-trap key routing: while TRAPPED, key events
    // (input.key.pressed and its input.key.unhandled echo) stay inside the
    // trapping scope's subtree — the capture/target/bubble chain is
    // clipped at the trapping scope's root, and a key aimed outside the
    // trap is consumed as a counted violation.
    if (!key_trap_engaged() ||
        (event.type != "input.key.pressed" &&
         event.type != "input.key.unhandled")) {
        return false;
    }
    const focus::ScopeConfig* scope = focus_->trapping_scope();
    if (scope == nullptr || scope->root == nullptr) {
        return false;
    }
    const Node& scope_root = *scope->root;
    if (!within_subtree(target, scope_root)) {
        focus_->record_key_trap_violation(&target, event.type);
        return true;
    }
    for (std::size_t i = 0; i < chain.size(); ++i) {
        if (chain[i] == &scope_root) {
            chain.erase(chain.begin(),
                        chain.begin() + static_cast<std::ptrdiff_t>(i));
            break;
        }
    }
    return false;
}

void Router::dispatch(Event event, const Node& target) {
    dispatch_in_place(event, target);
}

void Router::dispatch_in_place(Event& event, const Node& target) {
    event.validate();
    // Reserved emergency bindings run before any widget handler
    // (AVUI-EVT-009 [DS:EVT-030]).
    if (dispatch_emergency(event, &target)) {
        return;
    }

    if (!enter_dispatch(event)) {
        return; // dropped at the depth cap (AVUI-EVT-008)
    }
    std::vector<const Node*> chain = chain_to(target);
    const bool is_key = event.type == "input.key.pressed";
    // AVUI-FOC-009: while a modal trap is engaged, key events stay inside
    // the trapping scope's subtree — the walk chain is clipped at the
    // trapping scope's root, and a key aimed outside the trap is consumed
    // as a counted violation.
    if (trap_key_chain(event, target, chain)) {
        event.handled = true;
        journal_event(event);
        leave_dispatch();
        return;
    }
    bool stopped = false;

    // Capture walk: root→leaf, excluding the target (AVUI-EVT-006).
    for (std::size_t i = 0; i + 1 < chain.size() && !stopped; ++i) {
        auto handlers = handlers_;
        for (HandlerEntry& h : handlers) {
            if (h.node != chain[i] || !h.capture ||
                !h.pattern.matches(event.type)) {
                continue;
            }
            if (invoke_handler(h, event, EventPhase::Capture, *chain[i])) {
                stopped = true;
                break;
            }
        }
    }

    // Target phase: all handlers registered at the target.
    if (!stopped) {
        auto handlers = handlers_;
        for (HandlerEntry& h : handlers) {
            if (h.node != &target || !h.pattern.matches(event.type)) {
                continue;
            }
            if (invoke_handler(h, event, EventPhase::Target, target)) {
                stopped = true;
                break;
            }
        }
    }

    // Two-phase key resolution at the target phase (§5.6.6).
    if (is_key && !stopped && !event.handled) {
        resolve_key(event, target);
    }

    // Bubble walk: leaf→root, excluding the target.
    if (!stopped) {
        for (std::size_t i = chain.size() - 1; i-- > 0;) {
            auto handlers = handlers_;
            for (HandlerEntry& h : handlers) {
                if (h.node != chain[i] || h.capture ||
                    !h.pattern.matches(event.type)) {
                    continue;
                }
                if (invoke_handler(h, event, EventPhase::Bubble, *chain[i])) {
                    stopped = true;
                    break;
                }
            }
            if (stopped) {
                break;
            }
        }
    }

    if (is_key && !event.handled) {
        dispatch_key_unhandled(event, target); // depth-capped recursion
    }

    if (is_key && !event.handled && key_trap_engaged()) {
        // AVUI-FOC-009: the subtree declined the key, so the trap consumes
        // it — no key ever falls through below MODAL_SCOPE.
        event.handled = true;
    }

    if (journal_) {
        if (target.redacts_text_input() &&
            (event.type == "input.text" || event.type == "input.paste") &&
            event.payload.is_object() && event.payload.contains("text")) {
            Event recorded = event;
            recorded.payload["text"] = "[REDACTED]";
            journal_event(recorded);
        } else {
            journal_event(event);
        }
    }
    leave_dispatch();
}

void Router::dispatch_direct(Event event) {
    dispatch_direct_in_place(event);
}

void Router::dispatch_direct_in_place(Event& event) {
    event.validate();
    event.phase = EventPhase::Direct;
    journal_event(event);
}

void Router::dispatch_input(Event event) {
    event.validate();
    if (event.type == "input.key.pressed" || event.type == "input.text" ||
        event.type == "input.paste") {
        // Broadcast is never the path for focused keyboard input
        // (D01:EVT-022): keyboard/text/paste route at the focused widget.
        const Node* target = focus_ != nullptr ? focus_->focused() : nullptr;
        if (target == nullptr) {
            if (dispatch_emergency(event, nullptr)) {
                return;
            }
            if (event.type == "input.key.pressed" && key_trap_engaged()) {
                // AVUI-FOC-009: a trapped modal with no focused widget
                // still consumes the key — nothing falls through.
                event.handled = true;
                journal_event(event);
                return;
            }
            dispatch_direct(std::move(event));
            return;
        }
        // Legacy VT emits an ordinary printable space as text. Only
        // activation targets translate it, so editors keep literal spaces
        // and bracketed paste never triggers a command.
        if (event.type == "input.text" && !target->activation_command().empty() &&
            event.payload.is_object() && event.payload.contains("text") &&
            event.payload.at("text") == " ") {
            event.type = "input.key.pressed";
            event.payload = {{"key", "Space"}, {"text", nullptr}, {"repeat", false}};
        }
        dispatch(std::move(event), *target);
        return;
    }
    if (event.type.rfind("input.mouse.", 0) == 0) {
        dispatch_mouse(event);
        return;
    }
    dispatch_direct(std::move(event));
}

void Router::cancel_capture_ineligible() {
    // AVUI-EVT-011: capture is revoked safely with a cancel event when the
    // capturing widget becomes ineligible.
    if (capture_ == nullptr) {
        return;
    }
    const bool ok = capture_->mounted() && effectively_visible(*capture_) &&
                    capture_->enablement() == Enablement::ENABLED;
    if (ok) {
        return;
    }
    const Node* revoked = capture_;
    if (revoked != hover_) {
        revoked->remove_destroy_listener(this);
    }
    if (press_target_ != nullptr && press_target_ != revoked &&
        press_target_ != hover_) {
        press_target_->remove_destroy_listener(this);
    }
    capture_ = nullptr;
    press_target_ = nullptr;
    Event cancel = emitter_.emit(
        "input.mouse.released",
        {{"x", 0}, {"y", 0}, {"button", "none"}, {"capture_cancelled", true}},
        revoked->address());
    dispatch(std::move(cancel), *revoked);
}

void Router::release_pointer_capture() {
    if (capture_ != nullptr && capture_ != hover_) {
        capture_->remove_destroy_listener(this);
    }
    if (press_target_ != nullptr && press_target_ != capture_ &&
        press_target_ != hover_) {
        press_target_->remove_destroy_listener(this);
    }
    capture_ = nullptr;
    press_target_ = nullptr;
}

void Router::update_pointer_hover(const Node* target) {
    if (target == hover_) {
        return;
    }
    const Node* old = hover_;
    if (old != nullptr) {
        old->set_pointer_hovered(false);
        if (old != capture_ && old != press_target_) {
            old->remove_destroy_listener(this);
        }
    }
    hover_ = target;
    if (hover_ != nullptr) {
        hover_->add_destroy_listener(this);
        hover_->set_pointer_hovered(true);
    }
}

void Router::dispatch_mouse(Event& event) {
    cancel_capture_ineligible(); // capture eligibility gate (AVUI-EVT-011)

    const Point p{event.payload.value("x", 0), event.payload.value("y", 0)};
    const bool pressed = event.type == "input.mouse.pressed";
    const bool released = event.type == "input.mouse.released";

    // Hover follows the physical pointer, independently of capture. Captured
    // events still route to the capturer for drag robustness (AVUI-EVT-011).
    const HitResult physical_hit = hit_test(roots_, p);
    update_pointer_hover(physical_hit.target);
    const Node* target = capture_;
    if (target == nullptr) {
        target = physical_hit.target;
    }

    // Modal trap (§5.6.2 guard 3): outside presses are rejected (counted) or
    // dismiss the modal per the overlay's declared policy.
    if (pressed && focus_ != nullptr &&
        focus_->trap_state() == focus::TrapState::TRAPPED) {
        const focus::ScopeConfig* scope = focus_->active_scope();
        const bool outside = scope == nullptr || scope->root == nullptr ||
                             target == nullptr ||
                             !within_subtree(*target, *scope->root);
        if (outside && focus_->outside_pointer_press()) {
            event.handled = true;
            journal_event(event);
            return;
        }
    }

    if (target == nullptr) {
        journal_event(event);
        return;
    }

    if (pressed) {
        // AVUI-EVT-012: a click focuses its target before activation.
        if (focus_ != nullptr && target->focusable()) {
            focus_->request_focus(*target, "pointer-press");
        }
        capture_ = target; // pointer capture taken on press (AVUI-EVT-011)
        press_target_ = target;
        target->add_destroy_listener(this); // unmount revokes (EVT-011)
    }

    dispatch(event, *target);

    if (released) {
        // Activation convergence (AVUI-EVT-012): exactly one activation per
        // physical interaction — press and release on the same widget.
        if (press_target_ != nullptr &&
            press_target_ == physical_hit.target &&
            !target->activation_command().empty()) {
            commands::CommandContext cctx;
            cctx.target = target;
            const commands::KeyContext kctx = key_context();
            cctx.view_id = kctx.view_id;
            cctx.scope_id = kctx.scope_id;
            cctx.trace_id = event.trace_id;
            commands_.invoke(std::string(target->activation_command()), nullptr,
                             std::move(cctx));
        }
        release_pointer_capture(); // release ends the capture
    }
}

} // namespace avui::events

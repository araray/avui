// focus/focus_manager.hpp implementation (§5.6.1/5.6.2, AVUI-FOC-001…008).
#include <avui/focus/focus_manager.hpp>

#include <algorithm>

namespace avui::focus {

FocusManager::FocusManager(EventEmitter emitter, Config config)
    : emitter_(std::move(emitter)), config_(config) {}

FocusManager::~FocusManager() {
    for (const events::Node* node : watched_) {
        node->remove_destroy_listener(this);
    }
}

void FocusManager::watch(const events::Node* node) {
    if (node != nullptr && !watched(node)) {
        node->add_destroy_listener(this);
        watched_.push_back(node);
    }
}

void FocusManager::unwatch(const events::Node* node) {
    if (node == nullptr) {
        return;
    }
    for (const ScopeState& scope : scopes_) {
        if (scope.focused == node || scope.config.root == node ||
            scope.config.default_target == node) {
            return;
        }
    }
    const auto it = std::find(watched_.begin(), watched_.end(), node);
    if (it != watched_.end()) {
        watched_.erase(it);
        node->remove_destroy_listener(this);
    }
}

bool FocusManager::watched(const events::Node* node) const {
    return std::find(watched_.begin(), watched_.end(), node) != watched_.end();
}

void FocusManager::on_node_destroyed(const events::Node* node) {
    // Called from ~Node: the node's derived state is gone — compare pointers
    // only. Clear every reference and drop the watcher registration (the
    // dying node's listener list is being destroyed with it).
    const auto it = std::find(watched_.begin(), watched_.end(), node);
    if (it != watched_.end()) {
        watched_.erase(it);
    }
    for (ScopeState& scope : scopes_) {
        if (scope.focused == node) {
            scope.focused = nullptr; // relocation runs on reevaluate()
        }
        if (scope.config.default_target == node) {
            scope.config.default_target = nullptr;
        }
        if (scope.config.root == node) {
            scope.config.root = nullptr;
        }
    }
}

const char* to_string(TrapState state) noexcept {
    switch (state) {
    case TrapState::UNTRAPPED: return "UNTRAPPED";
    case TrapState::TRAPPING: return "TRAPPING";
    case TrapState::TRAPPED: return "TRAPPED";
    case TrapState::RESTORING: return "RESTORING";
    }
    return "UNTRAPPED";
}

namespace {

// RAII guard for the focus-change recursion bound (AVUI-FOC-006).
struct DepthGuard {
    std::size_t& depth;
    bool& diagnosed;
    explicit DepthGuard(std::size_t& d, bool& diag)
        : depth(d), diagnosed(diag) {
        ++depth;
    }
    ~DepthGuard() {
        --depth;
        if (depth == 0) {
            diagnosed = false; // next cycle logs again (AVUI-EVT-008)
        }
    }
};

nlohmann::json addr_or_null(const events::Node* node) {
    if (node == nullptr) {
        return nullptr;
    }
    return node->address();
}

// Ancestor chain of `node` up to and including `scope_root`, leaf-first.
std::vector<const events::Node*> chain_in_scope(const events::Node& node,
                                                const events::Node& root) {
    std::vector<const events::Node*> chain;
    for (const events::Node* n = &node; n != nullptr; n = n->parent_node()) {
        chain.push_back(n);
        if (n == &root) {
            break;
        }
    }
    return chain;
}

} // namespace

// --- eligibility (AVUI-FOC-002) ---

bool FocusManager::eligible_in(const events::Node& node,
                               const events::Node& scope_root) const {
    // The 6-tuple against the orthogonal state dimensions (Table 3.7):
    // mounted, effectively visible, enabled, available, in scope, focusable.
    return node.mounted() && events::effectively_visible(node) &&
           node.enablement() == Enablement::ENABLED &&
           node.availability() == Availability::AVAILABLE &&
           events::within_subtree(node, scope_root) && node.focusable();
}

bool FocusManager::eligible(const events::Node& node) const {
    const ScopeConfig* scope = active_scope();
    if (scope == nullptr || scope->root == nullptr) {
        return false;
    }
    return eligible_in(node, *scope->root);
}

// --- traversal (AVUI-FOC-003) ---

std::vector<const events::Node*>
FocusManager::traversal_order(const ScopeState& scope) const {
    std::vector<const events::Node*> out;
    if (scope.config.root == nullptr) {
        return out;
    }
    for (const events::Node* n : events::preorder(*scope.config.root)) {
        if (eligible_in(*n, *scope.config.root)) {
            out.push_back(n);
        }
    }
    // tab_index ascending first, then tree/declaration order (stable_sort
    // preserves the preorder rank within each tab_index group).
    std::stable_sort(out.begin(), out.end(),
                     [](const events::Node* a, const events::Node* b) {
                         const bool ea = a->tab_index() > 0;
                         const bool eb = b->tab_index() > 0;
                         if (ea != eb) {
                             return ea; // explicit tab_index group first
                         }
                         return a->tab_index() < b->tab_index();
                     });
    return out;
}

std::vector<const events::Node*> FocusManager::traversal_order() const {
    if (scopes_.empty()) {
        return {};
    }
    return traversal_order(scopes_.back());
}

// --- internals ---

bool FocusManager::deliver(const Event& e, const events::Node* node) {
    const auto delivery = delivery_;
    if (delivery) {
        return delivery(e, node);
    }
    return true;
}

void FocusManager::diagnose(const std::string& message) {
    const auto diagnostic = diagnostic_;
    if (diagnostic) {
        diagnostic(message);
    }
}

void FocusManager::transition_to(TrapState to, std::string scope_id,
                                 std::string reason) {
    if (trap_ == to) {
        return;
    }
    transitions_.push_back(
        TrapTransition{trap_, to, std::move(scope_id), std::move(reason)});
    trap_ = to;
}

void FocusManager::record_trap_violation(std::string scope_id,
                                        const events::Node* target,
                                        std::string cause,
                                        std::string reason) {
    // AVUI-FOC-009: every trap violation — the counter, the
    // focus.trap.violation event, and a diagnostic-sink line — so none is
    // silent.
    ++trap_violations_;
    Event v = emitter_.emit("focus.trap.violation",
                            {{"scope", scope_id},
                             {"target", addr_or_null(target)},
                             {"cause", cause},
                             {"reason", reason}},
                            target != nullptr
                                ? std::optional<std::string>(target->address())
                                : std::nullopt,
                            EventPhase::Direct);
    deliver(v, nullptr);
    diagnose("focus trap violation (AVUI-FOC-009): " + cause +
             " in modal scope '" + scope_id + "' targeting '" +
             (target != nullptr ? target->address() : std::string("null")) +
             "' (" + reason + ")");
}

bool FocusManager::change_focus(ScopeState& scope, const events::Node* old_node,
                                const events::Node* new_node,
                                const std::string& reason) {
    if (old_node == new_node) {
        return true; // already focused: no event traffic
    }
    DepthGuard guard(change_depth_, depth_diagnosed_);
    if (change_depth_ > config_.max_depth) {
        // Oscillation bound (AVUI-FOC-006, D01:FOC-010): drop and diagnose
        // once per cycle with the request chain.
        if (!depth_diagnosed_) {
            depth_diagnosed_ = true;
            std::string chain;
            for (const std::string& r : request_chain_) {
                chain += chain.empty() ? "" : " -> ";
                chain += r;
            }
            diagnose(
                "focus oscillation: change depth exceeds " +
                std::to_string(config_.max_depth) +
                " (events.max_depth, AVUI-EVT-008); request chain: " + chain);
        }
        return false;
    }
    request_chain_.push_back(reason);
    if (change_depth_ == 1) {
        request_chain_.clear();
        request_chain_.push_back(reason);
    }

    // 1. Cancellable focus.request (direct; §5.6.2, AVUI-FOC-006).
    Event request = emitter_.emit(
        "focus.request",
        {{"old", addr_or_null(old_node)},
         {"new", addr_or_null(new_node)},
         {"reason", reason}},
        new_node != nullptr ? std::optional<std::string>(new_node->address())
                            : std::nullopt,
        EventPhase::Direct);
    if (!deliver(request, new_node)) {
        return false; // vetoed: no focus change happened
    }

    // 2. focus.out on the old chain.
    if (old_node != nullptr) {
        Event out = emitter_.emit("focus.out",
                                  {{"old", old_node->address()},
                                   {"new", addr_or_null(new_node)},
                                   {"reason", reason}},
                                  old_node->address());
        deliver(out, old_node);
    }

    // 3. focus.within changes along the ancestor path: leaving ancestors
    // leaf→root, then entering ancestors root→leaf.
    if (scope.config.root != nullptr) {
        std::vector<const events::Node*> old_chain;
        std::vector<const events::Node*> new_chain;
        if (old_node != nullptr) {
            old_chain = chain_in_scope(*old_node, *scope.config.root);
        }
        if (new_node != nullptr) {
            new_chain = chain_in_scope(*new_node, *scope.config.root);
        }
        const auto in_new = [&](const events::Node* n) {
            return std::find(new_chain.begin(), new_chain.end(), n) !=
                   new_chain.end();
        };
        const auto in_old = [&](const events::Node* n) {
            return std::find(old_chain.begin(), old_chain.end(), n) !=
                   old_chain.end();
        };
        for (const events::Node* n : old_chain) { // leaf→root
            if (n == old_node || in_new(n)) {
                continue;
            }
            Event within = emitter_.emit("focus.within",
                                         {{"entering", false},
                                          {"old", addr_or_null(old_node)},
                                          {"new", addr_or_null(new_node)},
                                          {"reason", reason}},
                                         n->address());
            deliver(within, n);
        }
        for (auto it = new_chain.rbegin(); it != new_chain.rend(); ++it) {
            const events::Node* n = *it; // root→leaf
            if (n == new_node || in_old(n)) {
                continue;
            }
            Event within = emitter_.emit("focus.within",
                                         {{"entering", true},
                                          {"old", addr_or_null(old_node)},
                                          {"new", addr_or_null(new_node)},
                                          {"reason", reason}},
                                         n->address());
            deliver(within, n);
        }
    }

    // 4. focus.in on the new target.
    if (new_node != nullptr) {
        Event in = emitter_.emit("focus.in",
                                 {{"old", addr_or_null(old_node)},
                                  {"new", new_node->address()},
                                  {"reason", reason}},
                                 new_node->address());
        deliver(in, new_node);
    }

    scope.focused = new_node;
    watch(new_node);
    // Drop the watcher on the old node only when no scope still references
    // it (nested scopes may cover the same subtree).
    bool still_used = false;
    for (const ScopeState& s : scopes_) {
        if (s.focused == old_node) {
            still_used = true;
            break;
        }
    }
    if (!still_used) {
        unwatch(old_node);
    }
    return true;
}

// --- focus changes ---

bool FocusManager::request_focus(const events::Node& node, std::string reason) {
    if (scopes_.empty()) {
        return false;
    }
    ScopeState& scope = scopes_.back();
    // §5.6.2 guard 3: while TRAPPED, requests outside the trapping scope are
    // rejected and counted (AVUI-FOC-009).
    if (trap_ == TrapState::TRAPPED && scope.config.root != nullptr &&
        !events::within_subtree(node, *scope.config.root)) {
        record_trap_violation(scope.config.id, &node,
                              "focus-request-outside-trap",
                              std::move(reason));
        return false;
    }
    if (!eligible(node)) {
        return false;
    }
    return change_focus(scope, scope.focused, &node, reason);
}

bool FocusManager::focus_next(std::string reason) {
    const std::vector<const events::Node*> order = traversal_order();
    if (order.empty() || scopes_.empty()) {
        return false;
    }
    const events::Node* current = focused();
    std::size_t index = 0;
    if (current != nullptr) {
        const auto it = std::find(order.begin(), order.end(), current);
        // Wraps at the scope boundary (AVUI-FOC-003); a focused widget that
        // fell out of the order restarts at the first eligible.
        index = it == order.end()
                    ? 0
                    : (static_cast<std::size_t>(it - order.begin()) + 1) %
                          order.size();
    }
    return request_focus(*order[index], std::move(reason));
}

bool FocusManager::focus_previous(std::string reason) {
    const std::vector<const events::Node*> order = traversal_order();
    if (order.empty() || scopes_.empty()) {
        return false;
    }
    const events::Node* current = focused();
    std::size_t index = order.size() - 1;
    if (current != nullptr) {
        const auto it = std::find(order.begin(), order.end(), current);
        index = it == order.end()
                    ? order.size() - 1
                    : (static_cast<std::size_t>(it - order.begin()) +
                       order.size() - 1) %
                          order.size();
    }
    return request_focus(*order[index], std::move(reason));
}

bool FocusManager::focus_spatial(Direction dir, std::string reason) {
    if (scopes_.empty() || !scopes_.back().config.spatial_nav) {
        return false; // AVUI-FOC-008: opt-in per scope
    }
    const events::Node* current = focused();
    if (current == nullptr) {
        return focus_next(std::move(reason));
    }
    const Rect cur = current->frame_rect();
    const std::int64_t cx = cur.origin.x + cur.size.width / 2;
    const std::int64_t cy = cur.origin.y + cur.size.height / 2;

    const std::vector<const events::Node*> order = traversal_order();
    const events::Node* best = nullptr;
    std::int64_t best_primary = 0, best_secondary = 0;
    std::size_t best_rank = 0;
    for (std::size_t rank = 0; rank < order.size(); ++rank) {
        const events::Node* cand = order[rank];
        if (cand == current) {
            continue;
        }
        const Rect r = cand->frame_rect();
        const std::int64_t x = r.origin.x + r.size.width / 2;
        const std::int64_t y = r.origin.y + r.size.height / 2;
        const std::int64_t dx = x - cx, dy = y - cy;
        std::int64_t primary = 0, secondary = 0;
        switch (dir) {
        case Direction::Right:
            primary = dx;
            secondary = dy < 0 ? -dy : dy;
            break;
        case Direction::Left:
            primary = -dx;
            secondary = dy < 0 ? -dy : dy;
            break;
        case Direction::Down:
            primary = dy;
            secondary = dx < 0 ? -dx : dx;
            break;
        case Direction::Up:
            primary = -dy;
            secondary = dx < 0 ? -dx : dx;
            break;
        }
        if (primary <= 0) {
            continue; // strictly in the requested direction
        }
        // Deterministic: smallest primary, then smallest perpendicular
        // offset, then traversal order (AVUI-FOC-008 composes with, never
        // replaces, the AVUI-FOC-003 order).
        if (best == nullptr || primary < best_primary ||
            (primary == best_primary &&
             (secondary < best_secondary ||
              (secondary == best_secondary && rank < best_rank)))) {
            best = cand;
            best_primary = primary;
            best_secondary = secondary;
            best_rank = rank;
        }
    }
    if (best == nullptr) {
        return false;
    }
    return request_focus(*best, std::move(reason));
}

const events::Node* FocusManager::focused() const {
    if (scopes_.empty()) {
        return nullptr;
    }
    return scopes_.back().focused;
}

Focus FocusManager::focus_state(const events::Node& node) const {
    // Derived solely from the FocusManager (AVUI-FOC-001); never stored.
    const events::Node* f = focused();
    if (f == nullptr || scopes_.empty()) {
        return Focus::UNFOCUSED;
    }
    if (&node == f) {
        return Focus::FOCUSED;
    }
    for (const events::Node* n = f->parent_node(); n != nullptr;
         n = n->parent_node()) {
        if (n == &node) {
            return Focus::FOCUS_WITHIN;
        }
    }
    return Focus::UNFOCUSED;
}

// --- scope stack (AVUI-FOC-005) ---

const ScopeConfig* FocusManager::active_scope() const {
    if (scopes_.empty()) {
        return nullptr;
    }
    return &scopes_.back().config;
}

const ScopeConfig* FocusManager::trapping_scope() const {
    // AVUI-FOC-009: the trapping modal, NOT the topmost scope — a
    // non-modal scope may sit above the modal one.
    if (trap_ != TrapState::TRAPPED) {
        return nullptr;
    }
    for (auto it = scopes_.rbegin(); it != scopes_.rend(); ++it) {
        if (it->config.modal) {
            return &it->config;
        }
    }
    return nullptr;
}

void FocusManager::set_outside_dismiss_handler(
    std::string scope_id, std::function<void()> handler) {
    if (handler) {
        outside_dismiss_handlers_[std::move(scope_id)] = std::move(handler);
    } else {
        outside_dismiss_handlers_.erase(scope_id);
    }
}

void FocusManager::push_scope(ScopeConfig config, std::string reason) {
    const bool was_trapped = trap_ == TrapState::TRAPPED;
    ScopeState state;
    state.config = std::move(config);
    scopes_.push_back(state);
    ScopeState& scope = scopes_.back();
    watch(scope.config.root);
    watch(scope.config.default_target);

    if (scope.config.modal) {
        // Guard 1/4: modal entry (possibly nested) goes through TRAPPING and
        // emits focus.scope.pushed with the scope identity.
        transition_to(TrapState::TRAPPING, scope.config.id, reason);
        Event pushed = emitter_.emit(
            "focus.scope.pushed",
            {{"scope", scope.config.id}, {"modal", true}, {"reason", reason}},
            std::nullopt, EventPhase::Direct);
        deliver(pushed, nullptr);

        // Guard 2: declared initial target if eligible, else first eligible
        // in traversal order, else the scope root itself if focusable.
        const events::Node* target = nullptr;
        if (scope.config.default_target != nullptr &&
            scope.config.root != nullptr &&
            eligible_in(*scope.config.default_target, *scope.config.root)) {
            target = scope.config.default_target;
        } else {
            const std::vector<const events::Node*> order =
                traversal_order(scope);
            if (!order.empty()) {
                target = order.front();
            } else if (scope.config.root != nullptr &&
                       scope.config.root->focusable() &&
                       eligible_in(*scope.config.root, *scope.config.root)) {
                target = scope.config.root;
            }
        }
        if (target == nullptr) {
            // Empty modal: never strand keyboard users (guard 2) — fail to
            // RESTORING with focus.trap.empty and unwind the push.
            Event empty =
                emitter_.emit("focus.trap.empty",
                              {{"scope", scope.config.id}, {"reason", reason}},
                              std::nullopt, EventPhase::Direct);
            deliver(empty, nullptr);
            const std::string empty_scope_id = scope.config.id;
            const events::Node* empty_root = scope.config.root;
            const events::Node* empty_default = scope.config.default_target;
            transition_to(TrapState::RESTORING, empty_scope_id, "trap-empty");
            scopes_.pop_back();
            unwatch(empty_default);
            unwatch(empty_root);
            // A nested failure restores the enclosing modal's trap.
            transition_to(was_trapped ? TrapState::TRAPPED
                                      : TrapState::UNTRAPPED,
                          empty_scope_id, "trap-unwound");
            return;
        }
        change_focus(scope, nullptr, target, reason);
        transition_to(TrapState::TRAPPED, scope.config.id, "trap-engaged");
        return;
    }

    // Non-modal scope (view, menu): remember nothing yet; move focus to the
    // initial target when one exists, else keep focus history empty.
    Event pushed = emitter_.emit(
        "focus.scope.pushed",
        {{"scope", scope.config.id}, {"modal", false}, {"reason", reason}},
        std::nullopt, EventPhase::Direct);
    deliver(pushed, nullptr);
    const events::Node* target = nullptr;
    if (scope.config.default_target != nullptr &&
        scope.config.root != nullptr &&
        eligible_in(*scope.config.default_target, *scope.config.root)) {
        target = scope.config.default_target;
    } else {
        const std::vector<const events::Node*> order = traversal_order(scope);
        if (!order.empty()) {
            target = order.front();
        }
    }
    if (target != nullptr) {
        change_focus(scope, nullptr, target, reason);
    }
}

bool FocusManager::pop_scope(std::string reason) {
    if (scopes_.empty()) {
        return false;
    }
    ScopeState popped = scopes_.back();
    scopes_.pop_back();
    outside_dismiss_handlers_.erase(popped.config.id);
    unwatch(popped.focused);
    unwatch(popped.config.default_target);
    unwatch(popped.config.root);

    if (popped.config.modal) {
        // Guard 5: TRAPPED → RESTORING on dismiss/complete/cancel.
        transition_to(TrapState::RESTORING, popped.config.id, reason);
    }

    if (!scopes_.empty()) {
        ScopeState& restored_scope = scopes_.back();
        // Restore the remembered target when still eligible, else run the
        // AVUI-FOC-004 relocation inside the restored scope (guard 5).
        const events::Node* target = restored_scope.focused;
        if (restored_scope.config.root != nullptr &&
            (target == nullptr ||
             !eligible_in(*target, *restored_scope.config.root))) {
            target = relocate(restored_scope, target);
        }
        change_focus(restored_scope, nullptr, target, reason);
    }

    Event restored =
        emitter_.emit("focus.scope.restored",
                      {{"scope", popped.config.id}, {"reason", reason}},
                      std::nullopt, EventPhase::Direct);
    deliver(restored, nullptr);

    if (popped.config.modal) {
        const bool nested_modal_below =
            !scopes_.empty() && scopes_.back().config.modal;
        transition_to(nested_modal_below ? TrapState::TRAPPED
                                         : TrapState::UNTRAPPED,
                      popped.config.id, reason);
    }
    return true;
}

FocusManager::SuspendedStack FocusManager::suspend_scopes() {
    // Guard 6: the whole stack suspends atomically with its view.
    SuspendedStack snapshot;
    snapshot.scopes = std::move(scopes_);
    snapshot.trap = trap_;
    scopes_.clear();
    trap_ = TrapState::UNTRAPPED;
    return snapshot;
}

void FocusManager::restore_scopes(SuspendedStack stack) {
    scopes_ = std::move(stack.scopes);
    trap_ = stack.trap;
    // Widgets may have been destroyed while the stack was suspended; their
    // watcher registration is gone, so every unwatched pointer is stale —
    // clear it before any dereference.
    for (ScopeState& scope : scopes_) {
        if (scope.config.root != nullptr && !watched(scope.config.root)) {
            scope.config.root = nullptr;
        }
        if (scope.config.default_target != nullptr &&
            !watched(scope.config.default_target)) {
            scope.config.default_target = nullptr;
        }
        if (scope.focused != nullptr && !watched(scope.focused)) {
            scope.focused = nullptr;
        }
    }
    // The restored top scope re-evaluates: the view's widgets may have
    // changed eligibility while suspended.
    if (!scopes_.empty()) {
        ScopeState& scope = scopes_.back();
        if (scope.config.root != nullptr &&
            (scope.focused == nullptr ||
             !eligible_in(*scope.focused, *scope.config.root))) {
            const events::Node* target = relocate(scope, scope.focused);
            change_focus(scope, nullptr, target, "scope-restored");
        }
    }
}

// --- relocation (AVUI-FOC-004) ---

const events::Node* FocusManager::relocate(const ScopeState& scope,
                                           const events::Node* from) const {
    if (scope.config.root == nullptr) {
        return nullptr;
    }
    // Owner decision 2026-09-28 ("traversal"): relocation follows the
    // traversal order (tab_index aware, with wrap), matching the Python
    // realization. The departing node keeps its traversal position as the
    // anchor but is skipped (it lost eligibility).
    std::vector<const events::Node*> all =
        events::preorder(*scope.config.root);
    std::stable_sort(all.begin(), all.end(),
                     [](const events::Node* a, const events::Node* b) {
                         const bool ea = a->tab_index() > 0;
                         const bool eb = b->tab_index() > 0;
                         if (ea != eb) {
                             return ea; // explicit tab_index group first
                         }
                         return a->tab_index() < b->tab_index();
                     });
    const auto still_in_tree =
        std::find(all.begin(), all.end(), from) != all.end();
    if (from != nullptr && still_in_tree) {
        const std::size_t pos = static_cast<std::size_t>(
            std::find(all.begin(), all.end(), from) - all.begin());
        for (std::size_t i = pos + 1; i < all.size(); ++i) {
            if (eligible_in(*all[i], *scope.config.root)) {
                return all[i];
            }
        }
        // Wrap to the first eligible in traversal order, not the
        // previous one (owner decision: traversal semantics).
        for (std::size_t i = 0; i < pos; ++i) {
            if (eligible_in(*all[i], *scope.config.root)) {
                return all[i];
            }
        }
    }
    // Scope root or its declared default.
    if (scope.config.default_target != nullptr &&
        eligible_in(*scope.config.default_target, *scope.config.root)) {
        return scope.config.default_target;
    }
    if (scope.config.root->focusable() &&
        eligible_in(*scope.config.root, *scope.config.root)) {
        return scope.config.root;
    }
    const std::vector<const events::Node*> order = traversal_order(scope);
    if (!order.empty()) {
        return order.front();
    }
    return nullptr; // caller diagnoses "no focus"
}

void FocusManager::reevaluate(std::string reason) {
    if (scopes_.empty()) {
        return;
    }
    ScopeState& scope = scopes_.back();
    const events::Node* current = scope.focused;
    if (current != nullptr && scope.config.root != nullptr &&
        eligible_in(*current, *scope.config.root)) {
        return; // still eligible: nothing to do
    }
    const events::Node* target =
        scope.config.root != nullptr ? relocate(scope, current) : nullptr;
    if (target == nullptr) {
        // No focus with a diagnostic (AVUI-FOC-004 final step).
        change_focus(scope, current, nullptr, reason);
        diagnose("focus relocation exhausted in scope '" + scope.config.id +
                 "': no eligible widget (" + reason + ")");
        if (trap_ == TrapState::TRAPPED) {
            // A trapped scope that lost all focusable content would strand
            // keyboard users — unwind it like the empty-modal entry rule.
            Event empty =
                emitter_.emit("focus.trap.empty",
                              {{"scope", scope.config.id}, {"reason", reason}},
                              std::nullopt, EventPhase::Direct);
            deliver(empty, nullptr);
            pop_scope("trap-emptied");
        }
        return;
    }
    change_focus(scope, current, target, reason);
}

bool FocusManager::outside_pointer_press() {
    if (trap_ != TrapState::TRAPPED || scopes_.empty()) {
        return false;
    }
    const ScopeState& scope = scopes_.back();
    if (scope.config.outside_press == OutsidePressPolicy::Dismiss) {
        const auto found = outside_dismiss_handlers_.find(scope.config.id);
        const std::function<void()> dismissed =
            found == outside_dismiss_handlers_.end()
                ? std::function<void()>{}
                : found->second;
        pop_scope("outside-press-dismiss");
        if (dismissed) {
            dismissed();
        }
        return true;
    }
    // Reject (guard 3): counted as a trap violation.
    ++trap_violations_;
    Event v = emitter_.emit("focus.trap.violation",
                            {{"scope", scope.config.id},
                             {"cause", "pointer-press-outside-trap"},
                             {"policy", "reject"}},
                            std::nullopt, EventPhase::Direct);
    deliver(v, nullptr);
    diagnose("focus trap violation (AVUI-FOC-009): pointer-press-outside-trap "
             "in modal scope '" + scope.config.id + "' (policy reject)");
    return true;
}

void FocusManager::record_key_trap_violation(const events::Node* target,
                                            std::string reason) {
    // AVUI-FOC-009: key events never fall through a modal trap — the
    // router consumes them and reports the anomaly here so it stays
    // diagnosable.
    if (trap_ != TrapState::TRAPPED) {
        return;
    }
    const ScopeConfig* scope = trapping_scope();
    record_trap_violation(scope != nullptr ? scope->id : std::string(),
                          target, "key-dispatch-outside-trap",
                          std::move(reason));
}

} // namespace avui::focus

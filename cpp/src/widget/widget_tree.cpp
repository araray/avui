// WidgetTree implementation — mount/unmount/reparent integration of a real
// Widget tree with the runtime queue, ID index, tag index, style engine,
// focus manager, and pipeline (see header for the design decisions).
#include <avui/widget/widget_tree.hpp>

#include <algorithm>
#include <exception>
#include <utility>

#include <avui/control/audit.hpp>
#include <avui/events/node.hpp> // within_subtree
#include <avui/persistence/export.hpp>
#include <avui/widget/registry.hpp>

namespace avui {

namespace {
// Bound of hook deliveries per queue message (one continuation message
// keeps a bounded slice resident). Namespace-scope so the continuation
// lambda needs no capture: MSVC flags the function-local constexpr form.
constexpr std::size_t kHookDeliveriesPerMessage = 64;
} // namespace

WidgetTree::WidgetTree(Config config)
    : config_(std::move(config)),
      owned_view_scope_(ScopeKind::View, "widget-tree"),
      active_address_prefix_(config_.address_prefix) {
    if (config_.queue == nullptr) {
        throw WidgetError(
            "widget.tree: a runtime queue is required (Table 6.1 hooks "
            "dispatch on the runtime queue, AVUI-WID-003)");
    }
    const std::string_view prefix(config_.address_prefix);
    if (prefix.rfind("avui://app/", 0) != 0 ||
        prefix.find("/view/") == std::string_view::npos ||
        prefix.size() < std::string_view("/widget/").size() ||
        prefix.substr(prefix.size() - std::string_view("/widget/").size()) !=
            "/widget/") {
        throw WidgetError(
            "widget.tree: address prefix must be a canonical "
            "avui://app/{app}/view/{view}/widget/ prefix");
    }
    if (config_.parent_scope == nullptr) {
        config_.parent_scope = &owned_view_scope_;
    }
    active_parent_scope_ = config_.parent_scope;
    if (config_.exports == nullptr) {
        owned_exports_ = std::make_unique<persistence::ExportService>();
        config_.exports = owned_exports_.get();
    }
    if (config_.operator_audit == nullptr) {
        owned_operator_audit_ = std::make_unique<control::AuditLog>();
        config_.operator_audit = owned_operator_audit_.get();
    }
    if (config_.scheduler != nullptr) {
        apply_reduced_motion(config_.scheduler->reduced_motion());
        std::weak_ptr<int> guard = alive_;
        reduced_motion_observer_ =
            config_.scheduler->add_reduced_motion_observer(
                [this, guard](bool on) {
                    if (!guard.expired()) {
                        apply_reduced_motion(on);
                    }
                });
    }
}

std::string WidgetTree::widget_address(const Widget& widget) const {
    if (widget.tree_ != this) {
        throw WidgetError(
            "widget.tree: cannot address a widget owned by another tree");
    }
    const std::string encoded_id = encode_segment(widget.id());
    const std::string& prefix = widget.address_scope_prefix_.empty()
                                    ? active_address_prefix_
                                    : widget.address_scope_prefix_;
    return prefix + encoded_id;
}

void WidgetTree::apply_reduced_motion(bool on) {
    if (config_.style_engine != nullptr) {
        config_.style_engine->set_reduced_motion(on);
    }
    if (config_.pipeline != nullptr) {
        config_.pipeline->set_reduced_motion(on);
    }
    for (Widget* widget : preorder()) {
        widget->on_reduced_motion_changed(on);
    }
}

bool WidgetTree::defer_internal(std::function<void()> callback,
                                std::string coalesce_key) {
    if (!callback) {
        return false;
    }
    std::weak_ptr<int> guard = alive_;
    Message message;
    message.lane = Lane::Internal;
    message.coalesce_key = std::move(coalesce_key);
    message.fn = [guard, callback = std::move(callback)] {
        if (!guard.expired()) {
            callback();
        }
    };
    return config_.queue->post(std::move(message)) != PostResult::Rejected;
}

void WidgetTree::attach_approval_services(
    control::ApprovalRegistry* registry,
    widgets::ApprovalPreviewService* previews) {
    approval_registry_ = registry;
    approval_preview_service_ = previews;
}

WidgetTree::~WidgetTree() {
    // Do not invoke user lifecycle hooks from the destructor: callbacks may
    // refer to objects that were declared after the tree and have therefore
    // already been destroyed. Managed Application shutdown explicitly calls
    // shutdown_unmount_all() while the runtime graph is still alive.
    if (config_.scheduler != nullptr && reduced_motion_observer_ != 0) {
        config_.scheduler->remove_reduced_motion_observer(
            reduced_motion_observer_);
        reduced_motion_observer_ = 0;
    }
    if (config_.scheduler != nullptr && hook_recovery_timer_ != 0) {
        config_.scheduler->cancel(hook_recovery_timer_);
        hook_recovery_timer_ = 0;
    }
    // Retired dependent-overlay roots must be disposed HERE, not when the
    // last shared_ptr copy (held by a queued continuation) dies at queue
    // destruction. In the managed owners AND the common fixture order the
    // tree is declared after the router/focus services and is destroyed
    // first, so disposing now runs widget destructors and their detach()
    // cleanup while those services are still alive; at queue-destruction
    // time they are already freed (the order-dependent palette heap
    // corruption). on_unmount deliveries stay dropped (never invoked from
    // the destructor); on_dispose is the synchronous bounded contract.
    // finalize_hook_batch untracks from active_hook_batches_, so iterate a
    // copy; the vector itself is cleared once below.
    const std::vector<std::shared_ptr<HookBatch>> batches = active_hook_batches_;
    for (const auto& batch : batches) {
        if (!batch->delivering) {
            std::vector<std::exception_ptr> cleanup_errors;
            finalize_hook_batch(batch, cleanup_errors);
        } else {
            drop_hook_batch(batch, false);
        }
    }
    pending_hook_batches_.clear();
    active_hook_batches_.clear();
    alive_.reset();
    // Drop every external observer before destroying the roots. Non-owning
    // pipeline entries disappear synchronously; their queued damage records
    // compare pointer identity only and never dereference the dead widgets.
    if (config_.router != nullptr) {
        config_.router->set_roots({});
    }
    if (config_.pipeline != nullptr) {
        for (const auto& root : roots_) {
            (void)config_.pipeline->unmount(std::string(root->id()));
        }
    }
    // Detach before destroying the roots so ~Widget never purges indexes of
    // a tree that is itself mid-destruction.
    for (const auto& root : roots_) {
        detach_recursive(*root);
    }
    roots_.clear();
    id_index_.clear();
    if (owned_exports_ != nullptr) {
        owned_exports_->close();
    }
    if (owned_operator_audit_ != nullptr) {
        owned_operator_audit_->close();
    }
}

Scope& WidgetTree::create_widget_scope(const std::string& id) {
    return active_parent_scope_->create_child(ScopeKind::Widget, id);
}

void WidgetTree::collect_subtree(Widget& root, std::vector<Widget*>& out) {
    out.push_back(&root);
    for (std::size_t i = 0; i < root.child_count(); ++i) {
        collect_subtree(*root.child_widget(i), out);
    }
}

void WidgetTree::attach_recursive(Widget& widget, Widget* parent,
                                  std::string_view address_prefix,
                                  Scope& parent_scope) {
    (void)parent;
    widget.tree_ = this;
    widget.address_scope_prefix_ = std::string(address_prefix);
    widget.scope_ =
        &parent_scope.create_child(ScopeKind::Widget, std::string(widget.id()));
    for (std::size_t i = 0; i < widget.child_count(); ++i) {
        attach_recursive(*widget.child_widget(i), &widget, address_prefix,
                         parent_scope);
    }
}

void WidgetTree::detach_recursive(Widget& widget) {
    widget.tree_ = nullptr;
    for (std::size_t i = 0; i < widget.child_count(); ++i) {
        detach_recursive(*widget.child_widget(i));
    }
}

void WidgetTree::register_subtree(Widget& root) {
    std::vector<Widget*> all;
    collect_subtree(root, all);
    for (Widget* w : all) {
        w->lifecycle_ = Lifecycle::MOUNTED;
        id_index_.emplace(std::string(w->id()), IdClaim{w, w->id_provenance()});
    }
    if (config_.tag_index != nullptr) {
        // Registered type names resolve type atoms (file 05 ↔ file 08).
        for (Widget* w : all) {
            config_.tag_index->types().register_type(
                std::string(w->type_name()));
        }
        // Transactional index update (AVUI-TAG-013): the mount and the
        // index update apply in this same UI-thread step.
        config_.tag_index->notify_mounted(root);
    }
    if (config_.style_engine != nullptr) {
        // Materialize any scope chosen before mounting (STY-012): the
        // engine registry is the resolution authority once mounted.
        for (Widget* w : all) {
            if (w->theme_scope() != nullptr) {
                config_.style_engine->set_theme_scope(*w, w->theme_scope());
            }
        }
        config_.style_engine->invalidate_tree(); // ancestor chains changed
    }
}

std::shared_ptr<WidgetTree::HookBatch>
WidgetTree::unregister_subtree(Widget& root, bool hooks_now,
                               std::vector<std::exception_ptr>* errors) {
    std::vector<Widget*> all;
    collect_subtree(root, all);
    std::vector<std::pair<Widget*, Widget::HookKind>> hooks;
    hooks.reserve(all.size());
    for (Widget* w : all) {
        w->lifecycle_ = Lifecycle::DISPOSING;
        hooks.emplace_back(w, Widget::HookKind::Unmount);
    }
    std::shared_ptr<HookBatch> batch;
    if (hooks_now) {
        for (const auto& [widget, kind] : hooks) {
            try {
                widget->run_hook(kind);
            } catch (...) {
                if (errors != nullptr) {
                    errors->push_back(std::current_exception());
                }
            }
        }
    } else {
        // Prepare while the widgets are still attached. Posting is deferred
        // until unmount_impl has transferred any framework-owned dependent
        // overlay into the batch that must keep it alive through delivery.
        batch = prepare_hook_batch(hooks);
    }
    for (Widget* w : all) {
        id_index_.erase(std::string(w->id()));
    }
    if (config_.tag_index != nullptr) {
        config_.tag_index->notify_unmounted(root);
    }
    if (config_.style_engine != nullptr) {
        // Destruction clears scope registrations idempotently (STY-012);
        // the wholesale cache drop below covers resolution.
        for (Widget* w : all) {
            config_.style_engine->release_theme_scope(*w);
        }
        config_.style_engine->invalidate_tree();
    }
    return batch;
}

Widget& WidgetTree::mount_root(std::unique_ptr<Widget> widget) {
    return mount_at(nullptr, std::move(widget), std::nullopt);
}

Widget& WidgetTree::mount_view_root(std::unique_ptr<Widget> widget,
                                   Scope& view_scope,
                                   std::string address_prefix, bool active) {
    if (widget == nullptr) {
        throw WidgetError("widget.tree.mount-view: null widget");
    }
    const std::string_view prefix(address_prefix);
    if (view_scope.kind() != ScopeKind::View || view_scope.torn_down() ||
        view_scope.cancel_requested() || prefix.rfind("avui://app/", 0) != 0 ||
        prefix.find("/view/") == std::string_view::npos ||
        prefix.size() < std::string_view("/widget/").size() ||
        prefix.substr(prefix.size() - std::string_view("/widget/").size()) !=
            "/widget/") {
        throw WidgetError(
            "widget.tree.mount-view: requires a live View scope and canonical prefix");
    }
    const std::string root_id(widget->id());
    if (presentation_mode_ && active && !active_base_root_.empty() &&
        active_base_root_ != root_id) {
        throw WidgetError(
            "widget.tree.mount-view: an active presentation root already exists");
    }
    const bool previous_mode = presentation_mode_;
    const std::string previous_root = active_base_root_;
    Scope* const previous_scope = active_parent_scope_;
    const std::string previous_prefix = active_address_prefix_;
    presentation_mode_ = true;
    if (active) {
        active_base_root_ = root_id;
        active_parent_scope_ = &view_scope;
        active_address_prefix_ = address_prefix;
    }
    try {
        return mount_at(nullptr, std::move(widget), std::nullopt, &view_scope,
                        std::move(address_prefix), root_id);
    } catch (...) {
        presentation_mode_ = previous_mode;
        active_base_root_ = previous_root;
        active_parent_scope_ = previous_scope;
        active_address_prefix_ = previous_prefix;
        throw;
    }
}

Widget& WidgetTree::mount_overlay_root(std::unique_ptr<Widget> widget,
                                       render::OverlayOptions options) {
    return mount_at(nullptr, std::move(widget), std::move(options), nullptr,
                    std::nullopt,
                    active_base_root_.empty()
                        ? std::optional<std::string>{}
                        : std::optional<std::string>{active_base_root_});
}

Widget& WidgetTree::mount_owned_overlay_root(const Widget& owner,
                                             std::unique_ptr<Widget> widget,
                                             render::OverlayOptions options) {
    if (owner.tree_ != this || owner.lifecycle_ != Lifecycle::MOUNTED) {
        throw WidgetError("widget.tree.mount-overlay: owner '" +
                          std::string(owner.id()) +
                          "' is not mounted in this tree");
    }
    const std::string presentation = presentation_root_for(owner);
    Widget& mounted = mount_at(nullptr, std::move(widget), std::move(options),
                               nullptr, std::nullopt,
                               presentation.empty()
                                   ? std::optional<std::string>{}
                                   : std::optional<std::string>{presentation});
    overlay_owners_.emplace(std::string(mounted.id()), std::string(owner.id()));
    return mounted;
}

Widget& WidgetTree::mount(Widget& parent, std::unique_ptr<Widget> widget) {
    if (parent.tree_ != this || parent.lifecycle_ != Lifecycle::MOUNTED) {
        throw WidgetError("widget.tree.mount: parent '" +
                          std::string(parent.id()) +
                          "' is not mounted in this tree (AVUI-WID-003)");
    }
    return mount_at(&parent, std::move(widget), std::nullopt);
}

Widget& WidgetTree::mount_at(Widget* parent, std::unique_ptr<Widget> widget,
                             std::optional<render::OverlayOptions> overlay,
                             Scope* root_scope,
                             std::optional<std::string> root_address_prefix,
                             std::optional<std::string> presentation_root) {
    if (widget == nullptr) {
        throw WidgetError("widget.tree.mount: null widget");
    }
    // Construction-failure teardown (file 05 §6.1.1): if on_create fails,
    // the instance never enters MOUNTED, transitions directly
    // UNMOUNTED → DISPOSED, on_unmount does not fire, and on_dispose fires
    // only when construction completed (it did not, here). on_create runs
    // for the whole subtree, preorder, before insertion.
    std::vector<Widget*> incoming;
    collect_subtree(*widget, incoming);
    for (Widget* w : incoming) {
        try {
            w->ensure_created();
        } catch (const std::exception& e) {
            w->lifecycle_ = Lifecycle::DISPOSED;
            throw WidgetError("widget.construction: on_create of type '" +
                              std::string(w->type_name()) +
                              "' failed: " + e.what() + " (source: " +
                              (w->source_location().empty()
                                   ? std::string("<code>")
                                   : std::string(w->source_location())) +
                              ")");
        }
    }
    // Multi-mount is forbidden; a DISPOSED widget is never remounted
    // (AVUI-WID-003).
    if (widget->lifecycle_ != Lifecycle::UNMOUNTED ||
        widget->tree_ != nullptr || widget->parent_widget() != nullptr) {
        throw WidgetError("widget.tree.mount: widget '" +
                          std::string(widget->id()) + "' in lifecycle " +
                          to_string(widget->lifecycle_) +
                          " cannot be mounted (multi-mount forbidden, "
                          "AVUI-WID-003)");
    }
    if (parent != nullptr) {
        for (const Widget* a = parent; a != nullptr; a = a->parent_widget()) {
            if (a == widget.get()) {
                throw WidgetError("widget.tree.mount: cycle through '" +
                                  std::string(widget->id()) + "'");
            }
        }
    }
    // Duplicate-ID precheck over the whole subtree (AVUI-DOM-006).
    {
        for (std::size_t i = 0; i < incoming.size(); ++i) {
            const std::string id(incoming[i]->id());
            const auto claimed = id_index_.find(id);
            if (claimed != id_index_.end()) {
                throw DuplicateIdError(
                    id, tags::to_string(claimed->second.provenance),
                    tags::to_string(incoming[i]->id_provenance()));
            }
            for (std::size_t j = i + 1; j < incoming.size(); ++j) {
                if (incoming[j]->id() == incoming[i]->id()) {
                    throw DuplicateIdError(
                        id, tags::to_string(incoming[i]->id_provenance()),
                        tags::to_string(incoming[j]->id_provenance()));
                }
            }
        }
    }

    // Link, attach, register (structural mutation on the UI thread; the
    // hooks dispatch through the queue — Table 6.1).
    Widget& ref = *widget;
    Scope* parent_scope = root_scope;
    if (parent_scope == nullptr && parent != nullptr) {
        const std::string root_id = presentation_root_for(*parent);
        const auto found = root_scopes_.find(root_id);
        parent_scope = found == root_scopes_.end() ? active_parent_scope_
                                                   : found->second;
    }
    if (parent_scope == nullptr && presentation_root.has_value()) {
        const auto found = root_scopes_.find(*presentation_root);
        parent_scope = found == root_scopes_.end() ? active_parent_scope_
                                                   : found->second;
    }
    if (parent_scope == nullptr) {
        parent_scope = active_parent_scope_;
    }
    std::string address_scope_prefix;
    if (parent != nullptr) {
        address_scope_prefix = parent->address_scope_prefix_;
    } else if (overlay.has_value()) {
        const std::size_t view = active_address_prefix_.find("/view/");
        address_scope_prefix =
            active_address_prefix_.substr(0, view) + "/overlay/" +
            encode_segment(widget->id()) + "/widget/";
    } else if (root_address_prefix.has_value()) {
        address_scope_prefix = *root_address_prefix;
    } else {
        address_scope_prefix = active_address_prefix_;
    }
    attach_recursive(*widget, parent, address_scope_prefix, *parent_scope);
    if (parent != nullptr) {
        widget->parent_ = parent;
        parent->children_.push_back(std::move(widget));
    } else {
        roots_.push_back(std::move(widget));
        const std::string root_id(ref.id());
        root_scopes_.insert_or_assign(root_id, parent_scope);
        const std::string presentation =
            presentation_root.value_or(overlay.has_value()
                                           ? active_base_root_
                                           : root_id);
        root_presentations_.insert_or_assign(root_id, presentation);
        if (overlay.has_value()) {
            overlay_roots_.emplace(root_id);
            overlay_options_.insert_or_assign(root_id, *overlay);
        }
    }
    register_subtree(ref);

    // Hook dispatch (preorder = parent before children): on_mount, then
    // on_show for effectively visible widgets (mount of a visible subtree
    // is an effective-visibility edge — recorded interpretation).
    std::vector<Widget*> all;
    collect_subtree(ref, all);
    std::vector<std::pair<Widget*, Widget::HookKind>> hooks;
    hooks.reserve(all.size() * 2);
    for (Widget* w : all) {
        hooks.emplace_back(w, Widget::HookKind::Mount);
    }
    for (Widget* w : all) {
        if (events::effectively_visible(*w) &&
            (!presentation_mode_ ||
             presentation_active(presentation_root_for(*w)))) {
            hooks.emplace_back(w, Widget::HookKind::Show);
        }
    }
    post_hooks(hooks);

    // Pipeline integration: roots mount non-owningly. Child insertion may
    // change sibling geometry, so it conservatively promotes bounded damage
    // to a full frame at the next structural boundary (AVUI-REN-009/010).
    if (config_.pipeline != nullptr) {
        if (parent == nullptr &&
            (!presentation_mode_ ||
             presentation_active(presentation_root_for(ref)))) {
            if (overlay.has_value()) {
                config_.pipeline->mount_overlay_ref(std::string(ref.id()), &ref,
                                                    *overlay);
            } else {
                config_.pipeline->mount_ref(std::string(ref.id()), &ref);
            }
        } else {
            config_.pipeline->invalidate_all();
        }
    }
    sync_layout_root();
    if (parent == nullptr) {
        sync_router_roots();
    }
    return ref;
}

std::unique_ptr<Widget> WidgetTree::unmount(std::string_view id) {
    return unmount_impl(id, false, nullptr, false);
}

std::unique_ptr<Widget>
WidgetTree::unmount_impl(std::string_view id, bool hooks_now,
                         std::vector<std::exception_ptr>* errors,
                         bool dispose_owned) {
    const auto it = id_index_.find(std::string(id));
    if (it == id_index_.end()) {
        return nullptr;
    }
    Widget* widget = it->second.widget;

    // Dependent overlays close first. Focus restoration can therefore land
    // on the still-mounted invoker before its own relocation is evaluated.
    std::vector<std::string> dependents;
    for (auto root = roots_.rbegin(); root != roots_.rend(); ++root) {
        const std::string overlay_id((*root)->id());
        const auto owner = overlay_owners_.find(overlay_id);
        if (owner != overlay_owners_.end() && owner->second == id) {
            // Reverse root order is topmost-to-lowest overlay stack order.
            dependents.push_back(std::move(overlay_id));
        }
    }
    for (const std::string& overlay_id : dependents) {
        (void)unmount_impl(overlay_id, hooks_now, errors, true);
    }

    // Focus relocation (AVUI-FOC-004): remember whether the removed subtree
    // held focus before the indexes drop it.
    const focus::FocusManager* fm = config_.focus;
    const bool held_focus = fm != nullptr && fm->focused() != nullptr &&
                            events::within_subtree(*fm->focused(), *widget);

    std::shared_ptr<HookBatch> hook_batch =
        unregister_subtree(*widget, hooks_now, errors);

    std::unique_ptr<Widget> owned;
    if (widget->parent_ != nullptr) {
        auto& siblings = widget->parent_->children_;
        const auto pos =
            std::find_if(siblings.begin(), siblings.end(),
                         [widget](const auto& p) { return p.get() == widget; });
        if (pos != siblings.end()) {
            owned = std::move(*pos);
            siblings.erase(pos);
        }
        widget->parent_ = nullptr;
        if (config_.pipeline != nullptr) {
            // The removed child's cells belong to the root's paint output.
            config_.pipeline->invalidate_all();
        }
    } else {
        const auto pos =
            std::find_if(roots_.begin(), roots_.end(),
                         [widget](const auto& p) { return p.get() == widget; });
        if (pos != roots_.end()) {
            owned = std::move(*pos);
            roots_.erase(pos);
        }
        if (config_.pipeline != nullptr) {
            // Non-owning entries drop synchronously (the pipeline never
            // retains a dangling pointer); structural damage still applies
            // at the next frame boundary (AVUI-REN-009).
            config_.pipeline->unmount(std::string(id));
        }
        overlay_roots_.erase(std::string(id));
        overlay_owners_.erase(std::string(id));
        overlay_options_.erase(std::string(id));
        root_scopes_.erase(std::string(id));
        root_presentations_.erase(std::string(id));
        if (active_base_root_ == id) {
            active_base_root_.clear();
        }
        sync_router_roots();
    }
    detach_recursive(*widget);

    sync_layout_root();

    if (held_focus && config_.focus != nullptr) {
        config_.focus->reevaluate("widget-unmounted");
    }
    if (dispose_owned && owned != nullptr) {
        if (hooks_now) {
            std::vector<std::exception_ptr> local_errors;
            dispose_subtree(*owned, errors != nullptr ? *errors : local_errors);
            if (!local_errors.empty()) {
                try {
                    diagnose(
                        "widget.tree: " + std::to_string(local_errors.size()) +
                        " dependent-overlay cleanup callback(s) failed");
                } catch (...) {
                    // Internal callers without an aggregate sink still must
                    // complete structural cleanup.
                }
            }
            owned.reset();
        } else if (hook_batch != nullptr) {
            hook_batch->retired_roots.push_back(std::move(owned));
        }
    }
    if (hook_batch != nullptr) {
        if (hook_batch->deliveries.empty()) {
            std::vector<std::exception_ptr> cleanup_errors;
            finalize_hook_batch(hook_batch, cleanup_errors);
            if (!cleanup_errors.empty()) {
                try {
                    diagnose("widget.tree: " +
                             std::to_string(cleanup_errors.size()) +
                             " dependent-overlay cleanup callback(s) failed");
                } catch (...) {
                    // Diagnostic delivery cannot strand structural cleanup.
                }
            }
        } else {
            post_hook_batch(hook_batch);
        }
    }
    return owned;
}

void WidgetTree::dispose_subtree(Widget& root,
                                 std::vector<std::exception_ptr>& errors) {
    std::vector<Widget*> subtree;
    collect_subtree(root, subtree);
    for (auto it = subtree.rbegin(); it != subtree.rend(); ++it) {
        Widget& widget = **it;
        if (widget.lifecycle_ == Lifecycle::DISPOSED) {
            continue;
        }
        try {
            if (widget.created_) {
                widget.on_dispose();
            }
        } catch (...) {
            errors.push_back(std::current_exception());
        }
        Scope* scope = widget.scope_;
        widget.scope_ = nullptr;
        if (scope != nullptr) {
            try {
                scope->cancel();
                scope->teardown();
            } catch (const ScopeCleanupError& error) {
                errors.insert(errors.end(), error.errors().begin(),
                              error.errors().end());
            } catch (...) {
                errors.push_back(std::current_exception());
            }
        }
        widget.lifecycle_ = Lifecycle::DISPOSED;
    }
}

void WidgetTree::shutdown_unmount_all() {
    std::vector<std::exception_ptr> errors;
    if (config_.scheduler != nullptr && hook_recovery_timer_ != 0) {
        config_.scheduler->cancel(hook_recovery_timer_);
        hook_recovery_timer_ = 0;
    }

    // Internal-lane messages may already have been discarded by the
    // Application shutdown boundary. The tree retains every accepted or
    // recovery-pending batch, so finish detached unmount lifecycles here
    // while their scopes and callbacks are still valid. Other queued hooks
    // are obsolete once shutdown starts and are counted as dropped.
    const auto active_batches = active_hook_batches_;
    pending_hook_batches_.clear();
    for (const auto& batch : active_batches) {
        if (batch->finalized) {
            continue;
        }
        for (std::size_t index = batch->next; index < batch->deliveries.size();
             ++index) {
            HookDelivery& delivery = batch->deliveries[index];
            if (!delivery.alive.lock()) {
                continue;
            }
            if (delivery.kind != Widget::HookKind::Unmount) {
                ++delivery.widget->dropped_hooks_;
                continue;
            }
            try {
                delivery.widget->run_hook(delivery.kind);
            } catch (...) {
                errors.push_back(std::current_exception());
            }
        }
        batch->next = batch->deliveries.size();
        finalize_hook_batch(batch, errors);
    }

    while (!roots_.empty()) {
        const std::string id(roots_.back()->id());
        std::unique_ptr<Widget> owned = unmount_impl(id, true, &errors, false);
        if (owned != nullptr) {
            dispose_subtree(*owned, errors);
        }
    }
    if (!errors.empty()) {
        throw ScopeCleanupError(std::move(errors));
    }
}

void WidgetTree::reparent(Widget& widget, Widget* new_parent) {
    if (widget.tree_ != this || widget.lifecycle_ != Lifecycle::MOUNTED) {
        throw WidgetError("widget.tree.reparent: widget '" +
                          std::string(widget.id()) +
                          "' is not mounted in this tree (AVUI-WID-003)");
    }
    if (new_parent != nullptr &&
        (new_parent->tree_ != this ||
         new_parent->lifecycle_ != Lifecycle::MOUNTED)) {
        throw WidgetError("widget.tree.reparent: new parent is not mounted "
                          "in this tree (AVUI-WID-003)");
    }
    if (new_parent == &widget ||
        (new_parent != nullptr &&
         events::within_subtree(*new_parent, widget))) {
        throw WidgetError("widget.tree.reparent: cycle through '" +
                          std::string(widget.id()) + "'");
    }
    if (widget.parent_ == new_parent ||
        (widget.parent_ == nullptr && new_parent == nullptr)) {
        return; // already in place
    }

    const std::string& target_prefix =
        new_parent == nullptr ? active_address_prefix_
                              : new_parent->address_scope_prefix_;
    if (widget.address_scope_prefix_ != active_address_prefix_ &&
        widget.address_scope_prefix_ != target_prefix) {
        throw WidgetError(
            "widget.tree.reparent: an overlay-owned subtree cannot escape "
            "its address lifetime (AVUI-CTL-005)");
    }

    const auto before = effective_visibility(widget);
    const bool was_root = widget.parent_ == nullptr;
    const bool becomes_root = new_parent == nullptr;
    // Same-scope reparenting preserves the widget's control-plane address.
    overlay_roots_.erase(std::string(widget.id()));
    overlay_owners_.erase(std::string(widget.id()));

    std::unique_ptr<Widget> owned;
    if (widget.parent_ != nullptr) {
        auto& siblings = widget.parent_->children_;
        const auto pos = std::find_if(
            siblings.begin(), siblings.end(),
            [&widget](const auto& p) { return p.get() == &widget; });
        owned = std::move(*pos);
        siblings.erase(pos);
    } else {
        const auto pos = std::find_if(
            roots_.begin(), roots_.end(),
            [&widget](const auto& p) { return p.get() == &widget; });
        owned = std::move(*pos);
        roots_.erase(pos);
    }
    widget.parent_ = new_parent;
    if (new_parent != nullptr) {
        new_parent->children_.push_back(std::move(owned));
    } else {
        roots_.push_back(std::move(owned));
    }

    // The widget stays MOUNTED — no lifecycle re-entry (recorded
    // interpretation of the "explicit reparent operation").
    if (config_.tag_index != nullptr) {
        // Structure changed: document-order ranks derive from the tree.
        config_.tag_index->notify_unmounted(widget);
        config_.tag_index->notify_mounted(widget);
    }
    if (config_.style_engine != nullptr) {
        config_.style_engine->invalidate_tree();
    }
    if (config_.pipeline != nullptr) {
        if (was_root && !becomes_root) {
            // Stop painting the former root separately; its new parent now
            // owns its paint traversal.
            (void)config_.pipeline->unmount(std::string(widget.id()));
            config_.pipeline->invalidate_all();
        } else if (!was_root && becomes_root) {
            config_.pipeline->mount_ref(std::string(widget.id()), &widget);
        } else {
            config_.pipeline->invalidate_all();
        }
    }
    sync_layout_root();
    sync_router_roots();
    post_visibility_edges(widget, before);
}

void WidgetTree::dispose(Widget& widget) {
    std::vector<Widget*> subtree;
    collect_subtree(widget, subtree);
    const auto mounted = std::find_if(
        subtree.begin(), subtree.end(), [](const Widget* candidate) {
            return candidate->lifecycle_ == Lifecycle::MOUNTED;
        });
    if (mounted != subtree.end()) {
        throw WidgetError("widget.tree.dispose: widget '" +
                          std::string((*mounted)->id()) +
                          "' is mounted; unmount first (AVUI-WID-003)");
    }
    std::vector<std::exception_ptr> errors;
    dispose_subtree(widget, errors);
    if (!errors.empty()) {
        throw ScopeCleanupError(std::move(errors));
    }
}

Widget* WidgetTree::find(std::string_view id) const {
    const auto it = id_index_.find(std::string(id));
    return it == id_index_.end() ? nullptr : it->second.widget;
}

std::vector<Widget*> WidgetTree::preorder() const {
    std::vector<Widget*> out;
    for (const auto& root : roots_) {
        std::vector<Widget*> subtree;
        collect_subtree(*root, subtree);
        out.insert(out.end(), subtree.begin(), subtree.end());
    }
    return out;
}

std::vector<Widget*> WidgetTree::base_roots() const {
    std::vector<Widget*> result;
    for (const auto& root : roots_) {
        if (overlay_roots_.find(std::string(root->id())) ==
                overlay_roots_.end() &&
            (!presentation_mode_ || root->id() == active_base_root_)) {
            result.push_back(root.get());
        }
    }
    return result;
}

std::vector<Widget*> WidgetTree::overlay_roots() const {
    std::vector<Widget*> result;
    for (const auto& root : roots_) {
        if (overlay_roots_.find(std::string(root->id())) !=
                overlay_roots_.end() &&
            (!presentation_mode_ ||
             presentation_active(std::string(root->id())))) {
            result.push_back(root.get());
        }
    }
    return result;
}

// Python parity (avui.widget.tree _sync_layout_root): after every structural
// change, keep the pipeline's layout root pointed at the first base root,
// arranged with the configured engine — embedders that opt in via
// Config::layout_engine never wire set_layout_root by hand. Dormant unless
// BOTH the pipeline and the engine are configured, so every existing manual
// wiring keeps today's behavior exactly.
//
// The pipeline exposes layout_root()/layout_engine() and the
// replace_layout_root_if matcher, but the remembered-pair sync below is
// the better fit for the tree's role: it rewrites only on change (the
// matcher's same-pair semantics now hold inside set_layout_root itself),
// so an embedder's manual set_layout_root override survives until the
// first base root actually changes. The pipeline's own unmount clears its
// layout root whenever the unmounted root WAS that layout root, so a sync
// write never resurrects a dangling node.
void WidgetTree::sync_layout_root() {
    if (config_.pipeline == nullptr || config_.layout_engine == nullptr) {
        return;
    }
    const std::vector<Widget*> base = base_roots();
    layout::LayoutNode* const desired_root =
        base.empty() ? nullptr : base.front()->layout_node();
    layout::LayoutEngine* const desired_engine =
        base.empty() ? nullptr : config_.layout_engine;
    if (layout_root_set_ == desired_root &&
        layout_engine_set_ == desired_engine) {
        return;
    }
    config_.pipeline->set_layout_root(desired_root, desired_engine);
    layout_root_set_ = desired_root;
    layout_engine_set_ = desired_engine;
}

void WidgetTree::sync_router_roots() {
    if (config_.router == nullptr) {
        return;
    }
    std::vector<const events::Node*> ordered;
    ordered.reserve(roots_.size());
    // Render composition always paints every base root before overlays,
    // regardless of their interleaved mount history. Mirror that exact order
    // for AVUI-EVT-010 hit testing (Router searches this vector in reverse).
    for (Widget* root : base_roots()) {
        ordered.push_back(root);
    }
    for (Widget* root : overlay_roots()) {
        ordered.push_back(root);
    }
    config_.router->set_roots(std::move(ordered));
}

bool WidgetTree::presentation_active(std::string_view root_id) const {
    if (!presentation_mode_) {
        return true;
    }
    const auto found = root_presentations_.find(std::string(root_id));
    return found != root_presentations_.end() &&
           found->second == active_base_root_;
}

std::string WidgetTree::presentation_root_for(const Widget& widget) const {
    const Widget* root = &widget;
    while (root->parent_widget() != nullptr) {
        root = root->parent_widget();
    }
    const auto found = root_presentations_.find(std::string(root->id()));
    return found == root_presentations_.end() ? std::string(root->id())
                                               : found->second;
}

std::vector<Widget*> WidgetTree::presented_preorder() const {
    std::vector<Widget*> output;
    for (Widget* root : base_roots()) {
        collect_subtree(*root, output);
    }
    for (Widget* root : overlay_roots()) {
        collect_subtree(*root, output);
    }
    return output;
}

void WidgetTree::post_presentation_edge(Widget& root, Widget::HookKind kind) {
    std::vector<Widget*> subtree;
    collect_subtree(root, subtree);
    std::vector<std::pair<Widget*, Widget::HookKind>> hooks;
    for (Widget* widget : subtree) {
        if (events::effectively_visible(*widget)) {
            hooks.emplace_back(widget, kind);
        }
    }
    post_hooks(hooks);
}

bool WidgetTree::activate_view_root(std::string_view id, Scope& view_scope,
                                    std::string address_prefix) {
    if (!presentation_mode_) {
        throw WidgetError(
            "widget.tree.activate-view: tree has no presentation roots");
    }
    const std::string_view prefix(address_prefix);
    if (view_scope.kind() != ScopeKind::View || view_scope.torn_down() ||
        view_scope.cancel_requested() || prefix.rfind("avui://app/", 0) != 0 ||
        prefix.find("/view/") == std::string_view::npos ||
        prefix.size() < std::string_view("/widget/").size() ||
        prefix.substr(prefix.size() - std::string_view("/widget/").size()) !=
            "/widget/") {
        throw WidgetError(
            "widget.tree.activate-view: requires a live View scope and canonical prefix");
    }
    Widget* next = find(id);
    const auto presentation = root_presentations_.find(std::string(id));
    if (next == nullptr || next->parent_widget() != nullptr ||
        overlay_roots_.count(std::string(id)) != 0 ||
        presentation == root_presentations_.end() ||
        presentation->second != id) {
        throw WidgetError("widget.tree.activate-view: unknown View root '" +
                          std::string(id) + "'");
    }
    if (active_base_root_ == id) {
        active_parent_scope_ = &view_scope;
        active_address_prefix_ = std::move(address_prefix);
        return false;
    }
    const std::vector<Widget*> old_base = base_roots();
    const std::vector<Widget*> old_overlays = overlay_roots();
    if (config_.pipeline != nullptr) {
        for (Widget* root : old_overlays) {
            (void)config_.pipeline->unmount(std::string(root->id()));
        }
        for (Widget* root : old_base) {
            (void)config_.pipeline->unmount(std::string(root->id()));
        }
    }
    for (Widget* root : old_overlays) {
        post_presentation_edge(*root, Widget::HookKind::Hide);
    }
    for (Widget* root : old_base) {
        post_presentation_edge(*root, Widget::HookKind::Hide);
    }
    active_base_root_ = std::string(id);
    active_parent_scope_ = &view_scope;
    active_address_prefix_ = std::move(address_prefix);
    if (config_.pipeline != nullptr) {
        for (Widget* root : base_roots()) {
            config_.pipeline->mount_ref(std::string(root->id()), root);
        }
        for (Widget* root : overlay_roots()) {
            config_.pipeline->mount_overlay_ref(
                std::string(root->id()), root,
                overlay_options_.at(std::string(root->id())));
        }
        config_.pipeline->invalidate_all();
    }
    sync_layout_root();
    sync_router_roots();
    for (Widget* root : base_roots()) {
        post_presentation_edge(*root, Widget::HookKind::Show);
    }
    for (Widget* root : overlay_roots()) {
        post_presentation_edge(*root, Widget::HookKind::Show);
    }
    return true;
}

std::shared_ptr<WidgetTree::HookBatch> WidgetTree::prepare_hook_batch(
    const std::vector<std::pair<Widget*, Widget::HookKind>>& hooks) {
    auto batch = std::make_shared<HookBatch>();
    batch->deliveries.reserve(hooks.size());
    for (const auto& [widget, kind] : hooks) {
        const bool disposing = widget->lifecycle_ == Lifecycle::DISPOSING ||
                               widget->lifecycle_ == Lifecycle::DISPOSED;
        if ((disposing && kind != Widget::HookKind::Unmount) ||
            widget->tree_ == nullptr) {
            ++widget->dropped_hooks_;
            continue;
        }
        batch->deliveries.push_back({widget, widget->alive_, kind});
    }
    return batch;
}

void WidgetTree::post_hooks(
    const std::vector<std::pair<Widget*, Widget::HookKind>>& hooks) {
    const auto batch = prepare_hook_batch(hooks);
    if (!batch->deliveries.empty()) {
        post_hook_batch(batch);
    }
}

void WidgetTree::track_hook_batch(const std::shared_ptr<HookBatch>& batch) {
    if (batch->tracked || batch->finalized) {
        return;
    }
    batch->tracked = true;
    active_hook_batches_.push_back(batch);
}

void WidgetTree::untrack_hook_batch(const std::shared_ptr<HookBatch>& batch) {
    if (!batch->tracked) {
        return;
    }
    batch->tracked = false;
    active_hook_batches_.erase(std::remove(active_hook_batches_.begin(),
                                           active_hook_batches_.end(), batch),
                               active_hook_batches_.end());
}

void WidgetTree::post_hook_batch(const std::shared_ptr<HookBatch>& batch) {
    track_hook_batch(batch);
    if (try_post_hook_batch(batch)) {
        return;
    }
    ++hook_queue_rejected_;
    if (config_.queue->shutdown_admission()) {
        // Shutdown has permanently closed the internal lane. Unmount hooks
        // cannot be recovered after that boundary, and attempting to arm a
        // retry would schedule into the already torn-down application scope.
        drop_hook_batch(batch);
        return;
    }
    if (config_.scheduler != nullptr) {
        queue_hook_batch_recovery(batch);
        return;
    }
    drop_hook_batch(batch);
}

bool WidgetTree::try_post_hook_batch(const std::shared_ptr<HookBatch>& batch) {
    // Each queue message remains bounded while the continuation keeps only
    // one lifecycle message resident. Posting the continuation before
    // invoking hooks preserves the old ordering relative to work enqueued by
    // on_mount/on_show callbacks.
    std::weak_ptr<int> tree_alive = alive_;
    Message message;
    message.lane = Lane::Internal;
    message.fn = [this, tree_alive, batch] {
        if (!tree_alive.lock()) {
            return;
        }
        const std::size_t begin = batch->next;
        const std::size_t end =
            std::min(begin + kHookDeliveriesPerMessage,
                 batch->deliveries.size());
        batch->next = end;
        batch->delivering = true;
        if (end < batch->deliveries.size()) {
            post_hook_batch(batch);
        }
        std::vector<std::exception_ptr> errors;
        for (std::size_t index = begin; index < end; ++index) {
            HookDelivery& delivery = batch->deliveries[index];
            if (delivery.alive.lock()) {
                try {
                    delivery.widget->run_hook(delivery.kind);
                } catch (...) {
                    errors.push_back(std::current_exception());
                }
            }
        }
        batch->delivering = false;
        if (batch->next >= batch->deliveries.size()) {
            finalize_hook_batch(batch, errors);
        }
        if (errors.size() == 1) {
            std::rethrow_exception(errors.front());
        }
        if (!errors.empty()) {
            throw ScopeCleanupError(std::move(errors));
        }
    };
    const PostResult result = config_.queue->post(std::move(message));
    return result == PostResult::Accepted || result == PostResult::Coalesced;
}

void WidgetTree::queue_hook_batch_recovery(
    const std::shared_ptr<HookBatch>& batch) {
    if (pending_hook_batches_.size() >= kWidgetHookRecoveryBacklog) {
        drop_hook_batch(batch);
        return;
    }
    pending_hook_batches_.push_back(batch);
    arm_hook_recovery();
}

void WidgetTree::arm_hook_recovery() {
    if (config_.scheduler == nullptr || hook_recovery_timer_ != 0 ||
        pending_hook_batches_.empty()) {
        return;
    }
    std::weak_ptr<int> guard = alive_;
    hook_recovery_timer_ = config_.scheduler->call_later(
        kWidgetHookRecoveryMs,
        [this, guard] {
            if (!guard.expired()) {
                recover_hook_batch();
            }
        },
        active_parent_scope_);
}

void WidgetTree::recover_hook_batch() {
    hook_recovery_timer_ = 0;
    if (pending_hook_batches_.empty()) {
        return;
    }
    const auto batch = pending_hook_batches_.front();
    pending_hook_batches_.pop_front();
    if (try_post_hook_batch(batch)) {
        ++hook_batches_recovered_;
    } else {
        ++hook_queue_rejected_;
        if (config_.queue->shutdown_admission()) {
            drop_hook_batch(batch);
        } else {
            pending_hook_batches_.push_front(batch);
        }
    }
    arm_hook_recovery();
}

void WidgetTree::finalize_hook_batch(const std::shared_ptr<HookBatch>& batch,
                                     std::vector<std::exception_ptr>& errors) {
    if (batch->finalized) {
        return;
    }
    batch->finalized = true;
    for (const auto& root : batch->retired_roots) {
        dispose_subtree(*root, errors);
    }
    batch->retired_roots.clear();
    untrack_hook_batch(batch);
}

void WidgetTree::drop_hook_batch(const std::shared_ptr<HookBatch>& batch,
                                 bool finalize_retired) {
    for (std::size_t index = batch->next; index < batch->deliveries.size();
         ++index) {
        HookDelivery& delivery = batch->deliveries[index];
        if (delivery.alive.lock()) {
            ++delivery.widget->dropped_hooks_;
        }
    }
    batch->next = batch->deliveries.size();
    if (finalize_retired && !batch->delivering) {
        std::vector<std::exception_ptr> errors;
        finalize_hook_batch(batch, errors);
        if (!errors.empty()) {
            try {
                diagnose("widget.tree: " + std::to_string(errors.size()) +
                         " dependent-overlay cleanup callback(s) failed");
            } catch (...) {
                // Queue rejection/drop must not turn a diagnostic sink into
                // an exception from the structural unmount path.
            }
        }
    }
}

void WidgetTree::note_frame_committed() {
    // Table 6.1: on_ready fires at most once per mount, on the first frame
    // in which the widget was laid out and painted.
    std::vector<std::pair<Widget*, Widget::HookKind>> hooks;
    for (Widget* w : presented_preorder()) {
        if (w->lifecycle_ == Lifecycle::MOUNTED && !w->ready_fired_) {
            w->ready_fired_ = true;
            hooks.emplace_back(w, Widget::HookKind::Ready);
        }
    }
    post_hooks(hooks);
}

void WidgetTree::suspend_all() {
    std::vector<std::pair<Widget*, Widget::HookKind>> hooks;
    for (Widget* w : preorder()) {
        hooks.emplace_back(w, Widget::HookKind::Suspend);
    }
    post_hooks(hooks);
}

void WidgetTree::resume_all() {
    std::vector<std::pair<Widget*, Widget::HookKind>> hooks;
    for (Widget* w : preorder()) {
        hooks.emplace_back(w, Widget::HookKind::Resume);
    }
    post_hooks(hooks);
}

void WidgetTree::run_hooks_now(Widget::HookKind kind) {
    std::exception_ptr first_error;
    for (Widget* widget : preorder()) {
        try {
            widget->run_hook(kind);
        } catch (...) {
            if (!first_error) {
                first_error = std::current_exception();
            }
        }
    }
    if (first_error) {
        std::rethrow_exception(first_error);
    }
}

void WidgetTree::suspend_all_now() { run_hooks_now(Widget::HookKind::Suspend); }

void WidgetTree::resume_all_now() { run_hooks_now(Widget::HookKind::Resume); }

void WidgetTree::mark_invalidated(Widget& widget, InvalidationClass ic) {
    // Marking only — the runtime schedules the affected work (AVUI-STA-003).
    if (config_.state_change_sink) {
        config_.state_change_sink();
    }
    if (config_.invalidation_sink) {
        config_.invalidation_sink(to_string(ic), widget);
    }
    switch (ic) {
    case InvalidationClass::Semantics:
        break; // the inspector pulls; nothing visual
    case InvalidationClass::Paint:
        if (config_.pipeline != nullptr) {
            config_.pipeline->invalidate(widget.frame_rect());
        }
        break;
    case InvalidationClass::Style:
        if (config_.style_engine != nullptr) {
            config_.style_engine->invalidate_state(widget);
        }
        if (config_.pipeline != nullptr) {
            config_.pipeline->invalidate(widget.frame_rect());
        }
        break;
    case InvalidationClass::Arrange:
    case InvalidationClass::Measure:
    case InvalidationClass::Tree:
    case InvalidationClass::Full:
        if (config_.pipeline != nullptr) {
            config_.pipeline->invalidate_all();
        }
        break;
    }
}

void WidgetTree::mark_paint_invalidated(Widget& widget, Rect rect) {
    // Content-rect-only damage for scheduler-driven animation ticks
    // (AVUI-WID-012, C-11): marks, never draws (AVUI-STA-003).
    if (config_.invalidation_sink) {
        config_.invalidation_sink("paint", widget);
    }
    if (config_.pipeline != nullptr && widget.mounted()) {
        config_.pipeline->invalidate(rect);
    }
}

Focus WidgetTree::focus_state(const Widget& widget) const {
    if (config_.focus == nullptr) {
        return Focus::UNFOCUSED;
    }
    return config_.focus->focus_state(widget);
}

bool WidgetTree::emit_widget_event(Widget& widget, std::string type,
                                   nlohmann::json payload) {
    if (config_.emitter == nullptr) {
        return false;
    }
    const Event e = config_.emitter->emit(std::move(type), std::move(payload),
                                          widget.address());
    if (config_.widget_event_sink) {
        config_.widget_event_sink(e);
    }
    return true;
}

std::vector<std::pair<Widget*, bool>>
WidgetTree::effective_visibility(Widget& root) {
    std::vector<Widget*> all;
    collect_subtree(root, all);
    std::vector<std::pair<Widget*, bool>> out;
    out.reserve(all.size());
    for (Widget* w : all) {
        out.emplace_back(w, events::effectively_visible(*w));
    }
    return out;
}

void WidgetTree::post_visibility_edges(
    Widget& subtree_root, const std::vector<std::pair<Widget*, bool>>& before) {
    std::vector<std::pair<Widget*, Widget::HookKind>> hooks;
    for (const auto& [w, was_visible] : before) {
        const bool now_visible = events::effectively_visible(*w);
        if (now_visible == was_visible) {
            continue;
        }
        hooks.emplace_back(w, now_visible ? Widget::HookKind::Show
                                          : Widget::HookKind::Hide);
    }
    post_hooks(hooks);
    (void)subtree_root;
}

void WidgetTree::notify_widget_destroyed(Widget& widget) {
    // Defensive purge (destroyed while mounted — a contract violation):
    // drop the subtree from the ID index and detach back-pointers. The
    // roots_/children_ ownership entries are deliberately NOT touched: the
    // owning unique_ptr may be mid-destruction, and erasing it here would
    // double-destroy. ~WidgetTree detaches first, so the normal tree-
    // teardown path never reaches this function.
    std::vector<Widget*> all;
    collect_subtree(widget, all);
    for (Widget* w : all) {
        id_index_.erase(std::string(w->id()));
        w->tree_ = nullptr;
    }
}

} // namespace avui

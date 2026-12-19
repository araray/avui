// AVUI widget tree — the mount/unmount/reparent service that integrates a
// real Widget tree with the runtime queue (Table 6.1 hook dispatch), the
// Application ID index (file 02 §3.3.1, AVUI-DOM-006), the tag index
// (AVUI-TAG-013 transactional updates), the style engine (AVUI-STY-003
// invalidation), the focus manager (AVUI-FOC-004 relocation), and the frame
// pipeline (non-owning mount, AVUI-REN-009 structural boundaries).
//
// Design decision (recorded in AGENTS_CONTEXT.md): a dedicated WidgetTree
// helper keeps Application simple — Application stays the runtime skeleton
// (queue/scope/scheduler/lifecycle) and the tree owns widget-facing
// integration. Structural mutations apply immediately on the UI thread
// (single-writer discipline, P-1); lifecycle HOOKS are dispatched through
// the runtime queue (Table 6.1, AVUI-WID-003).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <deque>
#include <exception>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/core/state.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/style/engine.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/tag.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/widget.hpp>

namespace avui {
namespace control {
class ApprovalRegistry;
class AuditLog;
} // namespace control
namespace persistence {
class ExportService;
}

inline constexpr std::int64_t kWidgetHookRecoveryMs = 50;
inline constexpr std::size_t kWidgetHookRecoveryBacklog = 512;

class WidgetRegistry; // registry.hpp
class WidgetWorkerFacility;
namespace data {
class BindingEngine;
class ProviderManager;
class TransformRegistry;
} // namespace data
namespace input {
class CompletionService;
} // namespace input

namespace widgets {
class ApprovalPreviewService;
class ModalConfirmationService;
class AgentCompletionRegistry;
class PromptTemplateRegistry;
class ComposerExternalEditorService;
class ToolActionService;
class DiffReviewActionService;
class AgentTaskActionService;
class TextValidatorRegistry;
class ClipboardService;
class CanvasRendererRegistry;
class ItemRendererRegistry;
} // namespace widgets

class WidgetTree {
  public:
    struct Config {
        // Required: lifecycle hooks dispatch here (Table 6.1; hooks run on
        // the runtime queue, AVUI-WID-003). Lane::Internal is used.
        Queue* queue = nullptr;
        tags::TagIndex* tag_index = nullptr;        // AVUI-TAG-013 updates
        style::StyleEngine* style_engine = nullptr; // invalidate on mutation
        focus::FocusManager* focus = nullptr;       // FOC-002/004 integration
        // When set, mounted roots are attached to the pipeline non-owningly
        // (mount_ref) and unmounted roots are dropped from it.
        render::FramePipeline* pipeline = nullptr;
        // Python parity (avui.widget.tree WidgetTreeConfig.layout_engine):
        // when set together with `pipeline`, the tree keeps the pipeline's
        // layout root pointed at the first base root with this engine after
        // every mount/unmount/reparent/view activation — embedders never
        // wire set_layout_root by hand (the Python tree's _sync_layout_root).
        // Null (the default) keeps today's fully manual behavior. Non-owning;
        // must outlive the tree.
        layout::LayoutEngine* layout_engine = nullptr;
        // Scheduler for widget-driven animations (M3e: label marquee,
        // progress-bar indeterminate; AVUI-WID-012/016, C-11) and the
        // reduced-motion preference projection (AVUI-TXT-007).
        Scheduler* scheduler = nullptr;
        // Command registry for widget-local activation handlers (M3e button:
        // the `widget.activate` generic activation path, file 05 §6.2.2).
        commands::CommandRegistry* commands = nullptr;
        // Event router for widget pointer/key handlers (M3e: the button's
        // PRESSED interaction dimension tracks pointer press/release). Root
        // stacking is synchronized after structural changes so hit testing
        // sees base roots first and overlay roots low-to-high (AVUI-EVT-010).
        events::Router* router = nullptr;
        // Modal confirmation presenter used by Button `confirm`. The service
        // owns the visual Dialog/focus trap and resolves on the runtime queue;
        // declarative state contains only prompt text (AVUI-WID-014).
        widgets::ModalConfirmationService* confirmations = nullptr;
        // Registered-only validation and platform clipboard seams used by
        // text editors (file 05 §6.2.3).
        widgets::TextValidatorRegistry* text_validators = nullptr;
        widgets::ClipboardService* clipboard = nullptr;
        // Registered-only record-to-text renderers for ListView/Table. A
        // declarative renderer name never resolves to ad-hoc executable code.
        widgets::ItemRendererRegistry* item_renderers = nullptr;
        // Registered-only bounded renderers for Canvas. The registry is
        // non-owning and must outlive the tree.
        widgets::CanvasRendererRegistry* canvas_renderers = nullptr;
        // Application-owned qualified-name worker delegation for custom
        // widgets. Results return through this tree's runtime queue.
        WidgetWorkerFacility* widget_workers = nullptr;
        // Safe registered transforms used by value-formatting widgets such as
        // ProgressBar (AVUI-WID-016/AVUI-DAT-035).
        const data::TransformRegistry* transforms = nullptr;
        // Data graph services used by Table 9.8 provider refresh. Both are
        // non-owning and must outlive the tree.
        data::BindingEngine* bindings = nullptr;
        data::ProviderManager* providers = nullptr;
        // One worker-backed export service and one operator audit log are
        // shared by widget-local commands and the control plane. A standalone
        // tree owns bounded in-memory defaults when either pointer is null.
        persistence::ExportService* exports = nullptr;
        control::AuditLog* operator_audit = nullptr;
        // Agent-composer registered-only extension seams (AVUI-AGT-006…008).
        // All are non-owning and must outlive the tree.
        const widgets::AgentCompletionRegistry* agent_completions = nullptr;
        const widgets::PromptTemplateRegistry* prompt_templates = nullptr;
        widgets::ComposerExternalEditorService* composer_editor = nullptr;
        // Capability/approval-owning tool-call action seam (AVUI-AGT-013).
        widgets::ToolActionService* tool_actions = nullptr;
        // Capability/approval-owning diff apply/reject route (AVUI-AGT-014).
        // The service owns the approval overlay and any eventual mutation.
        widgets::DiffReviewActionService* diff_review_actions = nullptr;
        // Scope/capability/log/approval route for agent-graph task actions
        // (AVUI-AGT-015). Logical task targets remain ordinary mounted
        // tag-query members; this service owns external effects.
        widgets::AgentTaskActionService* agent_task_actions = nullptr;
        // Shared completion service consumed by completion-capable widgets
        // (AVUI-WID-060). Non-owning; must outlive the tree.
        const input::CompletionService* completion_service = nullptr;

        // Widget diagnostics (long-running commands, missing runtime
        // services, formatting failures). Messages are display-safe digests.
        std::function<void(std::string)> diagnostic_sink;
        std::int64_t command_warning_ms = 5000;
        // Registered type names are mirrored into the tag index's
        // TypeRegistry at mount (file 05 ↔ file 08 stand-in wiring).
        const WidgetRegistry* registry = nullptr;
        // Widget event emission (Schema 5.3); null → emit_event drops.
        const EventEmitter* emitter = nullptr;
        // Application-facing delivery for stamped widget semantic events.
        std::function<void(const Event&)> widget_event_sink;
        // Host-facing notification that mounted widget state changed. The
        // callback is intentionally value-free: persistence re-captures only
        // its declared fields and compares them against the previous snapshot.
        std::function<void()> state_change_sink;
        // Runtime diagnostics seam (AVUI-OBS-010): invoked on the writer with
        // the lowercase invalidation class and the mounted widget identifier.
        // Diagnostic-only; the callback must never mutate widget state.
        std::function<void(const char*, const Widget&)> invalidation_sink;
        // Widget scopes (file 03 §4.4.2) hang off this scope; when null the
        // tree's own view scope is the parent.
        Scope* parent_scope = nullptr;
        // avui:// address prefix for widget event targets (Schema 3.1,
        // Table 3.10 chain app/view/widget).
        std::string address_prefix = "avui://app/avui/view/main/widget/";
    };

    explicit WidgetTree(Config config);
    ~WidgetTree(); // detaches widgets before the root owners are destroyed

    WidgetTree(const WidgetTree&) = delete;
    WidgetTree& operator=(const WidgetTree&) = delete;

    Queue& queue() { return *config_.queue; }
    const std::string& address_prefix() const { return active_address_prefix_; }
    std::string widget_address(const Widget& widget) const;
    tags::TagIndex* tag_index() const { return config_.tag_index; }
    style::StyleEngine* style_engine() const { return config_.style_engine; }
    focus::FocusManager* focus_manager() const { return config_.focus; }
    Scheduler* scheduler() const { return config_.scheduler; }
    commands::CommandRegistry* command_registry() const {
        return config_.commands;
    }
    events::Router* router() const { return config_.router; }
    widgets::ModalConfirmationService* confirmation_service() const {
        return config_.confirmations;
    }
    widgets::TextValidatorRegistry* text_validator_registry() const {
        return config_.text_validators;
    }
    widgets::ClipboardService* clipboard_service() const {
        return config_.clipboard;
    }
    widgets::ItemRendererRegistry* item_renderer_registry() const {
        return config_.item_renderers;
    }
    widgets::CanvasRendererRegistry* canvas_renderer_registry() const {
        return config_.canvas_renderers;
    }
    WidgetWorkerFacility* widget_worker_facility() const {
        return config_.widget_workers;
    }
    const data::TransformRegistry* transform_registry() const {
        return config_.transforms;
    }
    data::BindingEngine* binding_engine() const { return config_.bindings; }
    data::ProviderManager* provider_manager() const {
        return config_.providers;
    }
    persistence::ExportService* export_service() const {
        return config_.exports;
    }
    control::AuditLog* operator_audit_log() const {
        return config_.operator_audit;
    }
    const widgets::AgentCompletionRegistry* agent_completion_registry() const {
        return config_.agent_completions;
    }
    const widgets::PromptTemplateRegistry* prompt_template_registry() const {
        return config_.prompt_templates;
    }
    widgets::ComposerExternalEditorService* composer_external_editor() const {
        return config_.composer_editor;
    }
    widgets::ToolActionService* tool_action_service() const {
        return config_.tool_actions;
    }
    widgets::DiffReviewActionService* diff_review_action_service() const {
        return config_.diff_review_actions;
    }
    widgets::AgentTaskActionService* agent_task_action_service() const {
        return config_.agent_task_actions;
    }
    const input::CompletionService* completion_service() const {
        return config_.completion_service;
    }

    control::ApprovalRegistry* approval_registry() const {
        return approval_registry_;
    }
    widgets::ApprovalPreviewService* approval_preview_service() const {
        return approval_preview_service_;
    }
    // Runtime hosts construct control registries after the inert widget
    // forest. They attach these non-owning services before mount hooks drain.
    void attach_approval_services(
        control::ApprovalRegistry* registry,
        widgets::ApprovalPreviewService* previews = nullptr);
    std::int64_t command_warning_ms() const {
        return config_.command_warning_ms;
    }
    void diagnose(std::string message) const {
        if (config_.diagnostic_sink) {
            config_.diagnostic_sink(std::move(message));
        }
    }
    // Queue a runtime-internal mutation after the current event dispatch.
    // The tree liveness token suppresses the callback if teardown wins.
    bool defer_internal(std::function<void()> callback,
                        std::string coalesce_key = {});

    std::uint64_t hook_queue_rejected() const noexcept {
        return hook_queue_rejected_;
    }
    std::uint64_t hook_batches_recovered() const noexcept {
        return hook_batches_recovered_;
    }

    // --- mounting (UNMOUNTED → MOUNTED, AVUI-WID-003) ---
    // Runs on_create (once, synchronously, before insertion), rejects
    // multi-mount and duplicate IDs (AVUI-DOM-006 — the diagnostic names
    // both claimants and their provenance), links the tree, registers the
    // ID/tag/type indexes, and posts on_mount (+ on_show for visible
    // widgets) to the runtime queue. Returns the mounted widget.
    Widget& mount_root(std::unique_ptr<Widget> widget);
    // Declarative presentation scopes keep every View subtree mounted while
    // exposing only the active View to paint, hit testing, and inspection.
    Widget& mount_view_root(std::unique_ptr<Widget> widget, Scope& view_scope,
                            std::string address_prefix, bool active);
    bool activate_view_root(std::string_view id, Scope& view_scope,
                            std::string address_prefix);
    // A root hosted above the base view in the render overlay stack. Widget
    // lifecycle/indexing is identical to an ordinary root; composition and
    // optional modal dimming are owned by FramePipeline (AVUI-REN-013).
    Widget& mount_overlay_root(
        std::unique_ptr<Widget> widget,
        render::OverlayOptions options = render::OverlayOptions{});
    // Overlay whose lifetime is bounded by an already-mounted invoker.
    // Unmounting the owner first removes every dependent overlay, allowing
    // focus restoration while the invoker is still a valid target.
    Widget& mount_owned_overlay_root(
        const Widget& owner, std::unique_ptr<Widget> widget,
        render::OverlayOptions options = render::OverlayOptions{});
    Widget& mount(Widget& parent, std::unique_ptr<Widget> widget);

    // --- unmounting (MOUNTED → DISPOSING) ---
    // Posts on_unmount (which cancels the widget scope), removes the widget
    // from the ID index, tag index, and pipeline, invalidates the style
    // tree, and relocates focus when the removed subtree held it
    // (AVUI-FOC-004). Ownership of the requested widget returns to the
    // caller. Framework-owned dependent overlays remain owned by their
    // unmount batch until queued unmount and child-first disposal complete;
    // other queued hooks are token-guarded, so early caller destruction is
    // safe.
    std::unique_ptr<Widget> unmount(std::string_view id);

    // Writer-side shutdown path. Once ordinary queue admission is closed,
    // every mounted root/overlay is synchronously unmounted and disposed
    // while its View/widget scopes are still alive. All hook/disposal errors
    // are collected and reported only after the tree is structurally empty.
    void shutdown_unmount_all();

    // --- explicit reparent (the only sanctioned move) ---
    // `new_parent` nullptr re-roots. The widget stays MOUNTED (no lifecycle
    // re-entry — documented interpretation); style tree and pipeline damage
    // are invalidated; effective-visibility edges fire on_show/on_hide.
    void reparent(Widget& widget, Widget* new_parent);

    // --- disposal (UNMOUNTED|DISPOSING → DISPOSED) ---
    // on_dispose is synchronous and bounded (Table 6.1) and fires only when
    // construction completed (on_create ran). A DISPOSED widget is never
    // remounted.
    void dispose(Widget& widget);

    // --- inspection / lookup ---
    // The Application ID index (file 02 §3.3.1); unmounting invalidates it.
    Widget* find(std::string_view id) const;
    std::size_t mounted_count() const { return id_index_.size(); }
    // Document order (preorder, roots in mount order — AVUI-DOM-008).
    std::vector<Widget*> preorder() const;
    std::vector<Widget*> base_roots() const;
    std::vector<Widget*> overlay_roots() const;
    const std::vector<std::unique_ptr<Widget>>& roots() const { return roots_; }

    // --- frame/lifecycle seams ---
    // on_ready dispatch: call after a frame was committed in which widgets
    // were laid out and painted (Table 6.1: at most once per mount,
    // cancellable on unmount via the token guard).
    void note_frame_committed();
    // Managed suspension (file 03 §4.1.6): posts on_suspend/on_resume to
    // every mounted widget.
    void suspend_all();
    void resume_all();
    // Managed RuntimeSession suspension runs only after terminal release and
    // therefore may deliver hooks synchronously without delaying terminal
    // restoration. Every mounted widget is attempted even if one throws.
    void suspend_all_now();
    void resume_all_now();

    // --- services used by Widget ---
    // Invalidation routing (AVUI-STA-003): marks damage, never draws.
    void mark_invalidated(Widget& widget, InvalidationClass ic);
    // Content-rect paint damage (AVUI-WID-012: scheduler-driven animations
    // damage only the widget's content rect, never the whole frame).
    void mark_paint_invalidated(Widget& widget, Rect rect);
    // Focus state projection (AVUI-FOC-001; UNFOCUSED without a manager).
    Focus focus_state(const Widget& widget) const;
    // Widget event emission through the configured emitter (Schema 5.3).
    bool emit_widget_event(Widget& widget, std::string type,
                           nlohmann::json payload);
    // Widget scope creation (file 03 §4.4.2).
    Scope& create_widget_scope(const std::string& id);

    // Defensive purge when a widget is destroyed while still mounted (a
    // contract violation, but it must not corrupt the indexes).
    void notify_widget_destroyed(Widget& widget);

  private:
    friend class Widget; // visibility-edge helpers serve Widget::set_*

    struct IdClaim {
        Widget* widget;
        tags::Provenance provenance; // of the ID assignment (AVUI-TAG-002)
    };
    struct HookDelivery {
        Widget* widget = nullptr;
        std::weak_ptr<Widget::AliveToken> alive;
        Widget::HookKind kind = Widget::HookKind::Mount;
    };
    struct HookBatch {
        std::vector<HookDelivery> deliveries;
        std::vector<std::unique_ptr<Widget>> retired_roots;
        std::size_t next = 0;
        bool delivering = false;
        bool finalized = false;
        bool tracked = false;
    };

    Widget& mount_at(Widget* parent, std::unique_ptr<Widget> widget,
                     std::optional<render::OverlayOptions> overlay,
                     Scope* root_scope = nullptr,
                     std::optional<std::string> root_address_prefix =
                         std::nullopt,
                     std::optional<std::string> presentation_root =
                         std::nullopt);
    void attach_recursive(Widget& widget, Widget* parent,
                          std::string_view address_prefix,
                          Scope& parent_scope);
    void detach_recursive(Widget& widget);
    static void collect_subtree(Widget& root, std::vector<Widget*>& out);
    void register_subtree(Widget& root);
    std::shared_ptr<HookBatch>
    unregister_subtree(Widget& root, bool hooks_now = false,
                       std::vector<std::exception_ptr>* errors = nullptr);
    std::unique_ptr<Widget>
    unmount_impl(std::string_view id, bool hooks_now,
                 std::vector<std::exception_ptr>* errors,
                 bool dispose_owned = false);
    static void dispose_subtree(Widget& root,
                                std::vector<std::exception_ptr>& errors);
    void sync_router_roots();
    void sync_layout_root();
    bool presentation_active(std::string_view root_id) const;
    std::string presentation_root_for(const Widget& widget) const;
    std::vector<Widget*> presented_preorder() const;
    void post_presentation_edge(Widget& root, Widget::HookKind kind);
    void apply_reduced_motion(bool on);
    std::shared_ptr<HookBatch> prepare_hook_batch(
        const std::vector<std::pair<Widget*, Widget::HookKind>>& hooks);
    void
    post_hooks(const std::vector<std::pair<Widget*, Widget::HookKind>>& hooks);
    void track_hook_batch(const std::shared_ptr<HookBatch>& batch);
    void untrack_hook_batch(const std::shared_ptr<HookBatch>& batch);
    void post_hook_batch(const std::shared_ptr<HookBatch>& batch);
    bool try_post_hook_batch(const std::shared_ptr<HookBatch>& batch);
    void queue_hook_batch_recovery(const std::shared_ptr<HookBatch>& batch);
    void arm_hook_recovery();
    void recover_hook_batch();
    void finalize_hook_batch(const std::shared_ptr<HookBatch>& batch,
                             std::vector<std::exception_ptr>& errors);
    void drop_hook_batch(const std::shared_ptr<HookBatch>& batch,
                         bool finalize_retired = true);
    void run_hooks_now(Widget::HookKind kind);
    void
    post_visibility_edges(Widget& subtree_root,
                          const std::vector<std::pair<Widget*, bool>>& before);
    std::vector<std::pair<Widget*, bool>> effective_visibility(Widget& root);

    Config config_;
    Scope owned_view_scope_; // parent for widget scopes when none configured
    Scope* active_parent_scope_ = nullptr;
    std::string active_address_prefix_;
    bool presentation_mode_ = false;
    std::string active_base_root_;
    // The layout-root/engine pair sync_layout_root() last pushed into the
    // pipeline. The pipeline exposes no layout-root getters, so this shadow
    // copy is what lets the sync leave an embedder's manual set_layout_root
    // override alone until the first base root actually changes.
    layout::LayoutNode* layout_root_set_ = nullptr;
    layout::LayoutEngine* layout_engine_set_ = nullptr;
    std::vector<std::unique_ptr<Widget>> roots_; // mount order = doc order
    std::unordered_set<std::string> overlay_roots_;
    std::unordered_map<std::string, std::string> overlay_owners_;
    std::unordered_map<std::string, Scope*> root_scopes_;
    std::unordered_map<std::string, std::string> root_presentations_;
    std::unordered_map<std::string, render::OverlayOptions> overlay_options_;
    std::unordered_map<std::string, IdClaim> id_index_; // file 02 §3.3.1
    // Guards chained lifecycle-batch callbacks when the tree is destroyed
    // before the runtime queue drains.
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
    Scheduler::ReducedMotionObserverId reduced_motion_observer_ = 0;
    std::vector<std::shared_ptr<HookBatch>> active_hook_batches_;
    std::deque<std::shared_ptr<HookBatch>> pending_hook_batches_;
    Scheduler::TimerId hook_recovery_timer_ = 0;
    std::uint64_t hook_queue_rejected_ = 0;
    std::uint64_t hook_batches_recovered_ = 0;
    std::unique_ptr<persistence::ExportService> owned_exports_;
    std::unique_ptr<control::AuditLog> owned_operator_audit_;
    control::ApprovalRegistry* approval_registry_ = nullptr;
    widgets::ApprovalPreviewService* approval_preview_service_ = nullptr;
};

} // namespace avui

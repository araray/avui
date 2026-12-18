// Backend-neutral host for a fully validated declarative ConstructionPlan.
//
// The host owns the application services and live graph, attaches them to
// the normative Application/RuntimeSession startup ordering, and leaves
// terminal acquisition to the injected Backend. Construction is therefore
// terminal-inert; start()/run() is the first point at which the backend may
// be touched.
#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <future>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/config/provider_runtime.hpp>
#include <avui/config/theme_runtime.hpp>
#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/persistence/capture.hpp>
#include <avui/runtime/interrupt.hpp>
#include <avui/runtime/session.hpp>
#include <avui/style/theme.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/status_surfaces.hpp>

namespace avui {
class WidgetRegistry;
class WidgetTree;
namespace control {
class ApprovalRegistry;
class SessionRegistry;
class ControlDispatcher;
class AuditLog;
}
namespace commands {
class CommandRegistry;
}
namespace data {
class ModelRegistry;
}
namespace focus {
class FocusManager;
}
namespace render {
class FramePipeline;
}
namespace style {
class StyleEngine;
}
namespace tags {
class SelectionManager;
}
namespace widgets {
class AgentCompletionRegistry;
class ClipboardService;
class CanvasRendererRegistry;
class ComposerExternalEditorService;
class ItemRendererRegistry;
class ModalConfirmationService;
class PromptTemplateRegistry;
class TextValidatorRegistry;
class ToolActionService;
class DiffReviewActionService;
class AgentTaskActionService;
class ApprovalPreviewService;
} // namespace widgets
} // namespace avui

namespace avui::config {

class RuntimeBindingGraph;
class RuntimeCommandGraph;
class RuntimeModelGraph;
class RuntimeProviderGraph;
class RuntimeTransformGraph;
class RuntimeWidgetForest;

class RuntimeHostError : public Error {
  public:
    RuntimeHostError(std::string object_path, std::string detail,
                     bool environment_error = false);

    const std::string& object_path() const noexcept { return object_path_; }
    bool environment_error() const noexcept { return environment_error_; }

  private:
    std::string object_path_;
    bool environment_error_ = false;
};

struct RuntimeHostConfig {
    // Empty selects the first view in the deterministic construction plan.
    std::string view_id;
    // Empty uses effective_settings.target_fps from the plan.
    std::optional<std::uint32_t> target_fps;
    RuntimeSessionConfig session;
    // Nullopt derives the policy from settings.interrupt in the validated
    // construction plan. An explicit value is the embedding override.
    std::optional<InterruptPolicyConfig> interrupt_policy;

    // Snapshot persistence overrides. Null enablement derives from
    // settings.persist (defaulting to enabled when fields are declared); an
    // explicit state path overrides persistence.path and the platform default.
    std::optional<bool> persistence_enabled;
    std::optional<std::filesystem::path> state_path;
    // Empty generates a process-unique identity used by the advisory lock and
    // per-instance fallback filename.
    std::string persistence_instance_id;
    // Sensitive fields pass through this callback before capture. When empty,
    // the host uses the safe default of excluding every sensitive value.
    persistence::Redactor persistence_redactor;
    // Application-level persistence.widget_state switch (ADR-0004 §3).
    // Nullopt derives from persistence.widget_state (default off). Capture
    // writes registration-declared widget state into the `widget-state`
    // section (AVUI-WID-033).
    std::optional<bool> persistence_widget_state;
    // Per-entry widget-state byte ceiling (persistence.max_widget_state_bytes;
    // default 65536, minimum 1024).
    std::optional<std::uint64_t> persistence_max_widget_state_bytes;
    // Optional deterministic seam for tests/embedders. The returned value
    // must be non-empty UTF-8 text bounded to 256 characters.
    std::function<std::string()> agent_session_id_factory;

    // Tooling such as explain-layout mounts and renders the validated graph
    // but must never execute a declared provider (AVUI-CFG-025/028). Bindings
    // and inert model/widget construction remain available for layout.
    bool activate_providers = true;
    // Development/conformance audit: out-of-bounds widget paint raises a
    // typed PaintError instead of using production clip-and-count behavior.
    bool strict_paint = false;

    // Activity performed while AVUI has released terminal ownership. The
    // default suspends the process with SIGTSTP on POSIX and opens the native
    // command interpreter on Windows. Tests and embedders may inject a
    // deterministic editor/pager/job callback instead.
    std::function<void()> suspension_activity;

    // A supplied registry must outlive the host. Null creates and owns the
    // complete core widget registry.
    const WidgetRegistry* widget_registry = nullptr;
    RuntimeProviderServices providers;

    // Null selects AVUI's minimal built-in theme. An injected Theme and a
    // theme_path are mutually exclusive. File loading/initial compilation
    // remains off-terminal; an external file is watched after startup unless
    // watch_theme is disabled (AVUI-CFG-022).
    std::optional<style::Theme> theme;
    std::optional<std::filesystem::path> theme_path;
    bool watch_theme = true;
    std::int64_t theme_poll_interval_ms = 250;
    SourceLimits theme_source_limits;
    std::shared_ptr<ThreadExecutor> theme_executor;
    // Used by --ascii without replacing a selected/injected theme, and
    // preserved across every file reload.
    bool force_ascii = false;

    widgets::ModalConfirmationService* confirmations = nullptr;
    widgets::TextValidatorRegistry* text_validators = nullptr;
    widgets::ClipboardService* clipboard = nullptr;
    widgets::ItemRendererRegistry* item_renderers = nullptr;
    widgets::CanvasRendererRegistry* canvas_renderers = nullptr;

    // Agent-composer executable hooks remain runtime-only registrations.
    // Registries must outlive the host. External editor activity is always
    // invoked inside RuntimeSession's managed suspension and full repair.
    const widgets::AgentCompletionRegistry* agent_completions = nullptr;
    const widgets::PromptTemplateRegistry* prompt_templates = nullptr;
    widgets::ToolActionService* tool_actions = nullptr;
    widgets::DiffReviewActionService* diff_review_actions = nullptr;
    widgets::AgentTaskActionService* agent_task_actions = nullptr;
    // Consent authority is explicit runtime policy, never inferred from the
    // selected widget profile. Persisted scopes require both flags.
    bool approval_trusted = false;
    bool approval_remembered_allowed = false;
    // Optional trusted resolver for proposal/diff references. When null the
    // host projects ordinary readable control-object state.
    widgets::ApprovalPreviewService* approval_previews = nullptr;
    std::function<std::optional<std::string>(std::string)>
        composer_editor_activity;

    // Agent-profile status-line projection. When absent, the exact hint is
    // retained in runtime diagnostics; applications with a StatusBar should
    // supply the field update here.
    std::function<void(std::string)> interrupt_status_hint;

    std::function<void(std::string)> diagnostic_sink;
    std::size_t max_recorded_diagnostics = 256;
};

// Complete single-view declarative runtime composition. A view must expose
// exactly one root; configurations with several roots must wrap them in a
// stack/dock/overlay so layout, focus, and base-view semantics stay explicit.
class DeclarativeRuntimeHost {
  public:
    // Application-level pending-dialog ceiling (AVUI-WID-059, DP-05). The
    // overflowing open is refused with a typed record and counted.
    static constexpr std::size_t kMaxPendingDialogs = 8;

    DeclarativeRuntimeHost(ConstructionPlan plan, backend::Backend& backend,
                           Clock& clock, RuntimeHostConfig config = {});
    ~DeclarativeRuntimeHost();

    DeclarativeRuntimeHost(const DeclarativeRuntimeHost&) = delete;
    DeclarativeRuntimeHost& operator=(const DeclarativeRuntimeHost&) = delete;

    // start()+run_cycle() is the embedding path. run() performs both startup
    // and the blocking backend-driven loop and therefore must be called only
    // on a newly constructed host.
    void start();
    RuntimeCycle run_cycle();
    void run();
    PostResult request_shutdown(std::string reason);

    // One-call notification post through the mounted NotificationCenter
    // (AVUI-WID-058). On the UI writer thread the center's
    // NotificationPostResult resolves the returned future at once and a
    // missing center throws its typed record synchronously; any other
    // thread routes the post through the runtime queue and the future
    // resolves when the writer drains it. duration_ms: nullopt keeps the
    // notification visible until acknowledged; the engaged default mirrors
    // the 5000 ms toast.
    std::future<widgets::NotificationPostResult>
    notify(std::string message, std::string title = {},
            widgets::NotificationSeverity severity =
                widgets::NotificationSeverity::Info,
            std::optional<std::int64_t> duration_ms =
                std::optional<std::int64_t>(5000));

    // Non-blocking dialog presentation on the UI writer thread
    // (AVUI-WID-059). The returned handle carries the single-shot
    // DialogCloseResult; an on_close callback (when given) consumes the
    // result at close.
    std::shared_ptr<widgets::DialogShowHandle>
    show_dialog(std::string title, std::string body = {},
                std::vector<widgets::DialogAction> actions = {},
                std::string dismiss_policy = "reject", std::string id = {},
                widgets::Dialog::CloseCallback on_close = nullptr);

    // Awaitable dialog presentation from any thread: the returned future
    // resolves with the DialogCloseResult at close, or with the typed
    // failure when the dialog could not be presented.
    std::future<widgets::DialogCloseResult>
    show_dialog_async(std::string title, std::string body = {},
                      std::vector<widgets::DialogAction> actions = {},
                      std::string dismiss_policy = "reject",
                      std::string id = {});

    std::size_t pending_dialog_count() const noexcept;
    std::uint64_t pending_dialog_overflow() const noexcept;

    const std::string& selected_view_id() const noexcept;
    // Empty outside the agent-repl profile.
    const std::string& agent_session_id() const noexcept;
    // Null provider represents an agent profile with no configured model
    // provider. Parameters are validated against settings.agent_model.
    const nlohmann::json& agent_model_settings() const noexcept;
    bool set_agent_model_settings(
        std::optional<std::string> provider,
        nlohmann::json parameters = nlohmann::json::object());
    const std::vector<std::string>& diagnostics() const noexcept;
    // Read-only policy/restore report. It contains no persisted field values.
    nlohmann::json persistence_inspection() const;
    // Read-only live/durable audit metadata. It contains no retained payloads.
    nlohmann::json audit_inspection() const;

    Application& application() noexcept;
    const Application& application() const noexcept;
    RuntimeSession& session() noexcept;
    render::FramePipeline& pipeline() noexcept;
    style::StyleEngine& styles() noexcept;
    WidgetTree& tree() noexcept;
    control::ControlDispatcher& control() noexcept;
    control::ApprovalRegistry& approvals() noexcept;
    control::SessionRegistry& control_sessions() noexcept;
    control::AuditLog& control_audit() noexcept;
    focus::FocusManager& focus() noexcept;
    commands::CommandRegistry& commands() noexcept;
    tags::SelectionManager& selections() noexcept;
    InterruptController& interrupts() noexcept;
    RuntimeWidgetForest& widgets() noexcept;
    RuntimeModelGraph& models() noexcept;
    RuntimeProviderGraph& providers() noexcept;
    RuntimeBindingGraph& bindings() noexcept;
    RuntimeTransformGraph& transforms() noexcept;

  private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace avui::config

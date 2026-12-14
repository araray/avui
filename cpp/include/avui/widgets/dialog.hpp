// Dialog (`dialog`) — file 05 §6.3.2 (AVUI-WID-025).
//
// A Dialog is a hidden, mounted owner for a real overlay root.  The overlay
// participates in the shared focus-scope FSM, so modal trapping, outside
// press policy, restoration, and nested overlays use the same machinery as
// every other AVUI surface.  The body accepts either bounded text or one
// widget subtree; actions are registered command references and never
// serialized callables.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/core/error.hpp>
#include <avui/events/router.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widgets/button.hpp>

namespace avui::widgets {

class DialogLayer;
class DialogPanel;
class DialogBodyViewport;
class DialogActionWidget;

enum class DialogActionRole : std::uint8_t { Ordinary, Default, Cancel };
enum class DialogActionVariant : std::uint8_t { Default, Primary, Danger };

struct DialogAction {
    std::string label;
    std::string command;
    nlohmann::json args = nlohmann::json::object();
    DialogActionRole role = DialogActionRole::Ordinary;
    DialogActionVariant variant = DialogActionVariant::Default;
};

struct DialogCloseResult {
    std::string role;
    std::optional<std::size_t> action_index;
    std::string command;
    std::string correlation_id;
    std::string reason;
};

// Single-shot result carrier returned by the runtime host's application
// dialog facade (AVUI-WID-059). The handle never blocks: completed()
// flips when the dialog closes or fails to present, result() exposes the
// delivered close result, and consume() hands the result over exactly
// once. A result already consumed by another consumer (an on_close
// callback or an awaited future) yields nullopt; a dialog that failed
// to present throws its recorded avui::Error from the first consume().
class DialogShowHandle {
  public:
    explicit DialogShowHandle(std::string correlation_id);

    const std::string& correlation_id() const noexcept {
        return correlation_id_;
    }
    bool completed() const noexcept {
        return result_.has_value() || failure_.has_value();
    }
    const std::optional<DialogCloseResult>& result() const noexcept {
        return result_;
    }
    const std::optional<Error>& failure() const noexcept {
        return failure_;
    }

    std::optional<DialogCloseResult> consume();

    // Internal delivery surface for the runtime facade.
    void deliver(const DialogCloseResult& result);
    void mark_consumed() noexcept { consumed_ = true; }
    void fail(Error error);

  private:
    std::string correlation_id_;
    std::optional<DialogCloseResult> result_;
    std::optional<Error> failure_;
    bool consumed_ = false;
};

class Dialog : public Widget {
  public:
    using CloseCallback = std::function<void(const DialogCloseResult&)>;

    explicit Dialog(WidgetConfig config);
    ~Dialog() override;

    Property<std::string>& title_property() { return title_; }
    const std::string& title() const { return title_.get(); }
    void set_title(std::string value) { title_.set(std::move(value)); }

    Property<std::string>& body_property() { return body_; }
    const std::string& body() const { return body_.get(); }
    void set_body(std::string value) { body_.set(std::move(value)); }

    Property<nlohmann::json>& actions_property() { return actions_; }
    const nlohmann::json& actions_json() const { return actions_.get(); }
    void set_actions(nlohmann::json value) {
        actions_.set(std::move(value));
    }
    const std::vector<DialogAction>& action_specs() const { return specs_; }

    bool modal() const { return modal_.get(); }
    void set_modal(bool value) { modal_.set(value); }
    const std::string& dismiss_policy() const {
        return dismiss_policy_.get();
    }
    void set_dismiss_policy(std::string value) {
        dismiss_policy_.set(std::move(value));
    }

    // The widget-body form is a single owned subtree.  It is assembled
    // before mount, then reparented into and out of the live overlay without
    // lifecycle re-entry.  Text and widget bodies are mutually exclusive at
    // presentation time; a widget body wins when present.
    Widget& set_body_widget(std::unique_ptr<Widget> widget);
    Widget* body_widget() const noexcept { return body_widget_; }

    bool is_open() const noexcept { return open_; }
    bool auto_open() const noexcept { return auto_open_; }
    // Specialized modal owners (for example agent-approval) drive opening
    // from an external lifecycle and disable Dialog's ordinary mount-time
    // auto-open behavior before mounting.
    void set_auto_open(bool enabled) noexcept { auto_open_ = enabled; }
    bool open(std::string trace_id = {});
    bool accept(std::string trace_id = {});
    bool cancel(std::string trace_id = {});
    bool dismiss(std::string trace_id = {});
    std::string overlay_root_id() const;

    void set_close_callback(CloseCallback callback) {
        close_callback_ = std::move(callback);
    }

    std::size_t body_scroll_row() const noexcept { return body_scroll_; }
    std::size_t body_row_count() const noexcept { return body_extent_; }
    Rect panel_rect() const noexcept { return panel_rect_; }
    Rect body_viewport_rect() const noexcept { return body_rect_; }
    Rect action_row_rect() const noexcept { return action_row_rect_; }

    std::vector<std::string> style_parts() const override {
        return {"title",          "body",          "action-row",
                "action",         "action-default", "action-cancel",
                "action-primary", "action-danger"};
    }
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext&, Size) override {
        return Size{0, 0};
    }
    void on_mount() override;
    void on_ready() override;
    void on_unmount() override;

  protected:
    virtual std::string_view default_accept_command() const noexcept {
        return "dialog.accept";
    }
    virtual std::string_view default_cancel_command() const noexcept {
        return "dialog.cancel";
    }

  private:
    friend class DialogLayer;
    friend class DialogPanel;
    friend class DialogBodyViewport;
    friend class DialogActionWidget;

    static WidgetConfig dialog_config(WidgetConfig config);
    static nlohmann::json normalize_actions(const nlohmann::json& value);
    static std::vector<DialogAction>
    parse_actions(const nlohmann::json& value);

    bool present_visual(bool announce);
    void schedule_open();
    void schedule_rebuild();
    void rebuild_visual();
    void remove_visual(bool scope_already_popped = false);
    bool close_with_role(std::string role,
                         std::optional<std::size_t> action_index,
                         std::string command, std::string correlation,
                         std::string reason, bool scope_already_popped = false);
    void outside_dismissed();
    bool activate_action(std::size_t index,
                         const commands::CommandContext& context);
    bool action_enabled(std::size_t index,
                        const events::Node* target = nullptr) const;
    commands::CommandResult handle_control(
        std::string_view command,
        const commands::CommandContext& context);

    void register_commands();
    void detach_runtime_services();
    void rebuild_action_widgets(DialogPanel& panel);
    void arrange_panel(DialogPanel& panel, layout::LayoutContext& context,
                       Rect viewport);
    void arrange_body(DialogBodyViewport& viewport,
                      layout::LayoutContext& context, Rect content);
    void scroll_body(std::int64_t delta);
    void scroll_body_edge(bool end);
    void paint_text_body(Painter& painter, const Rect& content) const;
    void diagnose(std::string message) const;

    Property<std::string> title_;
    Property<std::string> body_;
    Property<nlohmann::json> actions_;
    Property<bool> modal_;
    Property<std::string> dismiss_policy_;
    std::vector<DialogAction> specs_;

    Widget* body_widget_ = nullptr;
    DialogPanel* panel_ = nullptr;
    DialogBodyViewport* body_viewport_ = nullptr;
    std::vector<DialogActionWidget*> action_widgets_;
    std::vector<std::string> body_rows_;
    std::size_t body_scroll_ = 0;
    std::size_t body_extent_ = 0;
    Rect panel_rect_{};
    Rect body_rect_{};
    Rect action_row_rect_{};

    bool open_ = false;
    bool auto_open_ = true;
    bool opening_pending_ = false;
    bool auto_open_pending_ = false;
    bool rebuild_pending_ = false;
    std::string invoker_view_id_;
    std::string invoker_scope_id_;
    std::string invoker_trace_id_;

    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    focus::FocusManager* focus_ = nullptr;
    WidgetTree* mounted_tree_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    CloseCallback close_callback_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

// Default runtime implementation for Button.confirm.  Requests are bounded,
// serialized, and owned by their Button IDs.  The service resolves true only
// for the Dialog's default action; cancel/dismiss resolve false, while
// cancel(owner) removes an unresolved request without calling user code.
class DialogConfirmationService final : public ModalConfirmationService {
  public:
    DialogConfirmationService() = default;
    ~DialogConfirmationService() override;

    void attach(WidgetTree& tree);
    void detach();
    bool request(ConfirmationRequest request,
                 Resolution resolution) override;
    bool cancel(std::string_view owner_id) override;
    std::size_t pending_count() const noexcept;

  private:
    struct Pending {
        ConfirmationRequest request;
        Resolution resolution;
    };
    struct Active {
        std::string owner_id;
        std::string host_id;
        Resolution resolution;
    };

    void schedule_present();
    void present_next();
    void finish_active(bool confirmed);
    bool owner_known(std::string_view owner_id) const;
    void diagnose(std::string message) const;

    WidgetTree* tree_ = nullptr;
    std::deque<Pending> pending_;
    std::optional<Active> active_;
    bool present_pending_ = false;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets

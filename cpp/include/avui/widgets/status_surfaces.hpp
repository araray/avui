// StatusBar and NotificationCenter — file 05 section 6.3.3
// (AVUI-WID-007/027).
//
// Status fields are a bounded ordered projection with per-field presentation
// states. Notifications are owner-bound non-modal overlays: they never enter
// the focus scope, never participate in the base layout, and retain only a
// bounded visible set plus bounded history. The explicit history command is
// the sole path that opens a focusable Dialog.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <deque>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget.hpp>

namespace avui::widgets {

inline constexpr std::size_t kMaxStatusFields = 32;
inline constexpr std::size_t kMaxNotificationsVisible = 32;
inline constexpr std::size_t kMaxNotificationHistory = 128;
inline constexpr std::size_t kMaxStatusTextBytes = 4096;
inline constexpr std::size_t kMaxNotificationMessageBytes = 4096;
inline constexpr std::size_t kMaxNotificationTitleBytes = 256;

enum class StatusFieldWidth : std::uint8_t { Auto, Fixed, Flex };

struct StatusField {
    std::string id;
    std::string text;
    std::string align = "left";
    StatusFieldWidth width_policy = StatusFieldWidth::Auto;
    std::int32_t width = 0;
    PresentationState state = PresentationState::Normal;
    std::string detail;
};

class StatusBar final : public Widget {
  public:
    explicit StatusBar(WidgetConfig config);
    ~StatusBar() override;

    Property<nlohmann::json>& fields_property() { return fields_; }
    const nlohmann::json& fields_json() const { return fields_.get(); }
    const std::vector<StatusField>& field_specs() const { return specs_; }
    void set_fields(nlohmann::json value) { fields_.set(std::move(value)); }

    bool set_field_text(std::string_view id, std::string text);
    bool set_field_presentation(std::string_view id, PresentationState state,
                                std::string detail = {});

    // Animated LOADING fields (OBS-023): `animated_loading` opts every
    // LOADING field of this bar into catalog spinner frames advanced by the
    // scoped scheduler; off (the default) keeps the static markers.
    bool animated_loading() const { return animated_loading_.get(); }
    bool set_animated_loading(bool value) {
        return animated_loading_.set(value);
    }
    const std::string& spinner() const { return spinner_.get(); }
    bool set_spinner(std::string value) {
        return spinner_.set(std::move(value));
    }
    std::int64_t loading_phase() const noexcept { return loading_phase_; }
    bool loading_armed() const noexcept { return loading_timer_ != 0; }

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;

    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_paint(Painter& painter) const override;
    void on_mount() override;
    void on_unmount() override;
    void on_suspend() override;
    void on_resume() override;
    void on_reduced_motion_changed(bool) override;

  private:
    static WidgetConfig status_config(WidgetConfig config);
    static nlohmann::json normalize_fields(const nlohmann::json& value);
    static std::vector<StatusField> parse_fields(const nlohmann::json& value);
    static std::string field_text(const StatusField& field);
    static std::string normalize_spinner(const std::string& value);
    std::vector<std::int32_t> resolved_widths(std::int32_t available) const;
    // The spinner frame for one LOADING field, rendered before the field
    // text; nullptr keeps the static placeholder (OBS-023).
    const char* field_frame(const StatusField& field) const;
    void register_commands();
    void detach_runtime_services();
    commands::CommandResult refresh_bound_providers();
    void sync_loading_timer();
    void update_loading_timer();
    void cancel_loading_timer();
    void loading_tick();

    Property<nlohmann::json> fields_;
    Property<bool> animated_loading_;
    Property<std::string> spinner_;
    std::vector<StatusField> specs_;
    commands::CommandRegistry* commands_ = nullptr;
    WidgetTree* mounted_tree_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
    bool loading_suspended_ = false;
    std::int64_t loading_phase_ = 0;
    Scheduler::TimerId loading_timer_ = 0;
    Scheduler* loading_scheduler_ = nullptr;
};

enum class NotificationSeverity : std::uint8_t {
    Info,
    Success,
    Warning,
    Error,
    Critical,
};

const char* to_string(NotificationSeverity severity) noexcept;
std::optional<NotificationSeverity>
notification_severity_from_string(std::string_view value) noexcept;

struct NotificationRequest {
    std::string message;
    NotificationSeverity severity = NotificationSeverity::Info;
    // Assertive accessibility is opt-in. Ordinary notifications use the
    // non-interrupting status role (file 14 section 15.3 gate).
    bool assertive = false;
    // A decision-bearing critical message is forbidden on this surface and
    // must be represented by an explicit Dialog (AVUI-WID-027).
    bool requires_decision = false;
    // Optional single-line title prefix rendered before the message body.
    std::string title;
    // Disengaged falls back to the center's duration property; 0 keeps the
    // notification until acknowledged; a positive value overrides the
    // center-level expiry in milliseconds.
    std::optional<std::int64_t> duration_ms;
};

enum class NotificationPostStatus : std::uint8_t {
    Visible,
    Overflowed,
    Muted,
    RequiresDialog,
    Unavailable,
};

const char* to_string(NotificationPostStatus status) noexcept;

struct NotificationPostResult {
    NotificationPostStatus status = NotificationPostStatus::Unavailable;
    std::string id;
    std::string message;

    bool accepted() const noexcept {
        return status == NotificationPostStatus::Visible ||
               status == NotificationPostStatus::Overflowed ||
               status == NotificationPostStatus::Muted;
    }
};

class NotificationLayer;
class NotificationCard;

class NotificationCenter final : public Widget {
  public:
    explicit NotificationCenter(WidgetConfig config);
    ~NotificationCenter() override;

    std::int64_t max_visible() const { return max_visible_.get(); }
    void set_max_visible(std::int64_t value) { max_visible_.set(value); }
    double duration_seconds() const { return duration_.get(); }
    void set_duration_seconds(double value) { duration_.set(value); }
    const nlohmann::json& severity_styles() const {
        return severity_styles_.get();
    }
    void set_severity_styles(nlohmann::json value) {
        severity_styles_.set(std::move(value));
    }
    const std::string& position() const { return position_.get(); }
    void set_position(std::string value) {
        position_.set(std::move(value));
    }
    const nlohmann::json& muted_severities() const {
        return muted_severities_.get();
    }
    void set_muted_severities(nlohmann::json value) {
        muted_severities_.set(std::move(value));
    }

    NotificationPostResult post(NotificationRequest request);
    bool acknowledge(std::string_view notification_id,
                     std::string reason = "acknowledged");
    bool dismiss(std::optional<std::string> notification_id = std::nullopt,
                 std::string reason = "command");
    std::size_t dismiss_all(std::string reason = "command");
    bool open_history();

    std::size_t active_count() const noexcept { return active_.size(); }
    std::uint64_t overflow_count() const noexcept { return overflow_count_; }
    std::size_t history_count() const noexcept { return history_.size(); }
    std::uint64_t history_evicted() const noexcept { return history_evicted_; }
    bool history_open() const noexcept { return history_open_; }
    std::vector<std::string> active_ids() const;
    nlohmann::json history_json() const;
    std::string history_text() const;
    std::string overlay_root_id() const;
    std::string history_dialog_id() const;

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;

    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_mount() override;
    void on_unmount() override;

  private:
    friend class NotificationLayer;
    friend class NotificationCard;

    struct Record {
        std::string id;
        std::string message;
        NotificationSeverity severity = NotificationSeverity::Info;
        bool assertive = false;
        std::int64_t posted_ms = 0;
        std::optional<std::int64_t> ended_ms;
        std::string status;
        std::string reason;
        std::string title;
        std::optional<std::int64_t> duration_ms;
    };

    struct Active {
        Record record;
        Scheduler::TimerId timer = 0;
    };

    static WidgetConfig center_config(WidgetConfig config);
    static nlohmann::json default_severity_styles();
    static nlohmann::json
    normalize_severity_styles(const nlohmann::json& value);
    static nlohmann::json
    normalize_muted_severities(const nlohmann::json& value);
    static std::string safe_message(std::string_view value);

    bool muted(NotificationSeverity severity) const;
    std::string severity_style(NotificationSeverity severity) const;
    void append_history(const Record& record);
    void update_history(std::string_view id, std::string status,
                        std::string reason, std::int64_t ended_ms);
    void emit_posted(const Record& record, NotificationPostStatus status);
    void emit_ended(const Record& record, std::string_view event,
                    std::string_view reason);
    void schedule_expiry(Active& entry);
    void cancel_expiry(Active& entry);
    void cancel_all_expiry();
    void expire(std::string id);
    void reconcile_capacity();
    void reconcile_muting();
    void reschedule_expiry();

    bool schedule_visual_rebuild();
    void rebuild_visual_now();
    void hide_stale_visuals();
    void arrange_layer(NotificationLayer& layer,
                       layout::LayoutContext& context, Rect viewport);
    void register_commands();
    void detach_runtime_services();
    commands::CommandResult handle_command(
        std::string_view command, const commands::CommandContext& context);
    void present_history_now();
    void close_history_host();
    void diagnose(std::string message) const;

    Property<std::int64_t> max_visible_;
    Property<double> duration_;
    Property<nlohmann::json> severity_styles_;
    Property<std::string> position_;
    Property<nlohmann::json> muted_severities_;

    std::deque<Active> active_;
    std::deque<Record> history_;
    std::vector<NotificationCard*> cards_;
    NotificationLayer* layer_ = nullptr;
    Scheduler* scheduler_ = nullptr;
    commands::CommandRegistry* commands_ = nullptr;
    WidgetTree* mounted_tree_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::uint64_t next_id_ = 0;
    std::uint64_t overflow_count_ = 0;
    std::uint64_t history_evicted_ = 0;
    std::uint64_t muted_count_ = 0;
    std::uint64_t decision_rejections_ = 0;
    std::uint64_t delivery_rejections_ = 0;
    bool rebuild_pending_ = false;
    bool history_present_pending_ = false;
    bool history_open_ = false;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets

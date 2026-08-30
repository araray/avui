// Label / Text (`label`) — file 05 §6.2.1 (AVUI-WID-012 for the marquee
// rules). Displays non-editable static or bound text; bound values arrive
// through the standard property machinery (expose the `text` property via
// data::WidgetBindingRegistry, as the golden scenarios do).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <string_view>

#include <avui/runtime/scheduler.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget.hpp>

namespace avui::widgets {

// `align` property values (§6.2.1).
enum class LabelAlign : std::uint8_t { Left, Center, Right };
// `marquee_mode` property values (§6.2.1).
enum class MarqueeMode : std::uint8_t { Loop, Bounce };

class Label final : public Widget {
  public:
    // Fills the registered-type defaults (type name "Label", style role
    // "label") when the config leaves them at the WidgetConfig default.
    explicit Label(WidgetConfig config);
    ~Label() override;

    // --- properties (Template 6.1 field 2) ---
    Property<std::string>& text_property() { return text_; }
    const std::string& text() const { return text_.get(); }
    void set_text(std::string text) { text_.set(std::move(text)); }

    LabelAlign align() const { return align_value_; }
    void set_align(LabelAlign a);
    layout::EllipsisPlacement ellipsis() const { return ellipsis_value_; }
    bool ellipsis_enabled() const { return ellipsis_enabled_; }
    void set_ellipsis(std::optional<layout::EllipsisPlacement> placement);
    // max_length in grapheme clusters; 0 = unbounded (the default).
    std::int64_t max_length() const { return max_length_.get(); }
    void set_max_length(std::int64_t n) { max_length_.set(n); }

    bool selectable() const { return selectable_.get(); }
    void set_selectable(bool v) { selectable_.set(v); }

    bool marquee() const { return marquee_.get(); }
    void set_marquee(bool v) { marquee_.set(v); }
    double marquee_speed() const { return marquee_speed_.get(); }
    void set_marquee_speed(double cells_per_second) {
        marquee_speed_.set(cells_per_second);
    }
    std::int64_t marquee_gap() const { return marquee_gap_.get(); }
    void set_marquee_gap(std::int64_t cells) { marquee_gap_.set(cells); }
    MarqueeMode marquee_mode() const { return marquee_mode_value_; }
    void set_marquee_mode(MarqueeMode mode);

    // Marquee scheduler state (AVUI-WID-012), exposed for tests: the timer
    // runs at exactly ceil(marquee_speed) invalidations per second.
    bool marquee_armed() const { return marquee_timer_ != 0; }
    std::int64_t marquee_interval_ms() const;
    std::uint32_t marquee_offset() const { return marquee_offset_; }

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    nlohmann::json inspect() const override;

    // Lifecycle (Table 6.1): the marquee timer is armed/disarmed on the
    // visibility/suspension edges and armed only while the reduced-motion
    // preference is off (AVUI-WID-012, AVUI-TXT-007).
    void on_mount() override;
    void on_unmount() override;
    void on_suspend() override;
    void on_resume() override;
    void on_reduced_motion_changed(bool) override;

  protected:
    void on_paint(Painter& painter) const override;

  private:
    static WidgetConfig label_config(WidgetConfig config);

    // The display string before placement/alignment: first line (§6.2.1
    // failure state: embedded newlines render the first line with a
    // truncation marker), then the max_length cluster bound.
    std::string display_text() const;
    bool overflows(std::uint32_t width) const; // display text vs content width

    void update_marquee_timer(); // arm/disarm per state
    void cancel_marquee_timer();
    void marquee_tick();

    Property<std::string> text_;
    Property<std::string> align_;    // "left"|"center"|"right"
    Property<std::string> ellipsis_; // "end"|"start"|"middle"|"none"
    Property<std::int64_t> max_length_;
    Property<bool> selectable_;
    Property<bool> marquee_;
    Property<double> marquee_speed_; // cells/s
    Property<std::int64_t> marquee_gap_;
    Property<std::string> marquee_mode_; // "loop"|"bounce"

    LabelAlign align_value_ = LabelAlign::Left;
    layout::EllipsisPlacement ellipsis_value_ = layout::EllipsisPlacement::End;
    bool ellipsis_enabled_ = true;
    MarqueeMode marquee_mode_value_ = MarqueeMode::Loop;

    Scheduler::TimerId marquee_timer_ = 0;
    // Retained while a timer is armed so queued on_unmount can cancel it
    // after WidgetTree has detached the widget (tree() is then null).
    Scheduler* marquee_scheduler_ = nullptr;
    std::uint32_t marquee_offset_ = 0;
    bool marquee_forward_ = true; // bounce direction
    bool suspended_ = false;
    // Liveness guard for queued timer firings (a tick posted to the timer
    // lane but not yet drained when the widget is destroyed is a no-op).
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets

// ProgressBar (`progress-bar`) — file 05 §6.2.5 (AVUI-WID-016).
// Scalar data widget with explicit range policy, registered formatting,
// accessible value text, and deterministic scheduler-driven indeterminate
// motion. Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/runtime/scheduler.hpp>
#include <avui/widget/presentation.hpp>

namespace avui::widgets {

enum class ProgressClampPolicy : std::uint8_t { Clamp, Error };
enum class ProgressOrientation : std::uint8_t { Horizontal };

class ProgressBar final : public DataWidget {
  public:
    explicit ProgressBar(WidgetConfig config);
    ~ProgressBar() override;

    Property<double>& min_property() { return min_; }
    Property<double>& max_property() { return max_; }
    Property<double>& value_property() { return value_; }
    Property<bool>& indeterminate_property() { return indeterminate_; }
    Property<std::string>& label_property() { return label_; }
    Property<std::string>& formatter_property() { return formatter_; }
    Property<nlohmann::json>& detail_fields_property() {
        return detail_fields_;
    }
    Property<std::string>& clamp_policy_property() { return clamp_policy_; }
    Property<std::string>& orientation_property() { return orientation_; }

    double min() const { return min_.get(); }
    double max() const { return max_.get(); }
    double value() const { return value_.get(); }
    void set_min(double value) { min_.set(value); }
    void set_max(double value) { max_.set(value); }
    void set_range(double min, double max);
    // Returns whether the assignment committed; committed values append a
    // (timestamp, value) sample to the bounded ring (OBS-025).
    bool set_value(double value);

    bool indeterminate() const { return indeterminate_.get(); }
    void set_indeterminate(bool value) { indeterminate_.set(value); }
    const std::string& label() const { return label_.get(); }
    void set_label(std::string value) { label_.set(std::move(value)); }
    const std::string& formatter() const { return formatter_.get(); }
    void set_formatter(std::string value) { formatter_.set(std::move(value)); }
    std::vector<std::string> detail_fields() const;
    bool set_detail_fields(std::vector<std::string> value);

    // The bounded progress record consumed by the progress.* transforms
    // (OBS-026/028): value/minimum/maximum/indeterminate/elapsed_ms/
    // speed/eta_ms, derived purely from committed samples and the
    // scheduler clock.
    nlohmann::json progress_record() const;

    ProgressClampPolicy clamp_policy() const { return clamp_policy_value_; }
    void set_clamp_policy(ProgressClampPolicy policy);
    ProgressOrientation orientation() const {
        return ProgressOrientation::Horizontal;
    }

    std::string formatted_value(std::string* error = nullptr) const;
    std::string accessible_value_text() const;
    std::uint32_t animation_phase() const { return animation_phase_; }
    bool animation_armed() const { return animation_timer_ != 0; }

    std::vector<std::string> style_parts() const override {
        return {"fill", "track", "label"};
    }
    nlohmann::json inspect() const override;

    Size on_measure(layout::LayoutContext& ctx, Size available) override;
    void on_mount() override;
    void on_unmount() override;
    void on_suspend() override;
    void on_resume() override;
    void on_reduced_motion_changed(bool) override;

  protected:
    void paint_content(Painter& painter) const override;
    void on_enter_presentation_state(PresentationState state) override;

  private:
    static WidgetConfig progress_config(WidgetConfig config);
    static std::string compact_number(double value);
    static nlohmann::json normalize_detail_fields(
        const nlohmann::json& value);
    double normalize_value(double value) const;
    void reconcile_value();
    void reconcile_after_range_change();
    void update_animation_timer();
    void cancel_animation_timer();
    void animation_tick();
    std::string visual_text(bool reduced_motion) const;
    std::optional<std::int64_t> clock_now_ms() const;
    void record_sample();
    void reset_progress_history();
    std::string detail_composition(nlohmann::json* errors) const;

    Property<double> min_;
    Property<double> max_;
    Property<std::string> clamp_policy_;
    Property<double> value_;
    Property<bool> indeterminate_;
    Property<std::string> label_;
    Property<std::string> formatter_;
    Property<nlohmann::json> detail_fields_;
    Property<std::string> orientation_;

    ProgressClampPolicy clamp_policy_value_ = ProgressClampPolicy::Clamp;
    bool suspended_ = false;
    std::uint32_t animation_phase_ = 0;
    Scheduler* animation_scheduler_ = nullptr;
    Scheduler::TimerId animation_timer_ = 0;
    std::vector<std::pair<std::int64_t, double>> sample_ring_;
    std::uint64_t samples_evicted_ = 0;
    std::optional<std::int64_t> progress_start_ms_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets

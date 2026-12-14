// ProgressBar implementation — file 05 §6.2.5 (AVUI-WID-016).
#include <avui/widgets/progress_bar.hpp>

#include <algorithm>
#include <cmath>
#include <iomanip>
#include <sstream>
#include <utility>

#include <avui/data/transforms.hpp>
#include <avui/style/engine.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kSampleRingSize = 64;
constexpr std::size_t kMaxDetailFields = 4;

void require_finite(double value, std::string_view property) {
    if (!std::isfinite(value)) {
        throw PropertyError("progress-bar." + std::string(property) +
                            ": expected a finite number");
    }
}

std::string json_display(const nlohmann::json& value) {
    if (value.is_string()) {
        return value.get<std::string>();
    }
    if (value.is_null()) {
        return "";
    }
    return value.dump();
}

// Pure speed derivation over the bounded sample ring (OBS-028): raw slope of
// the first/last committed samples, in value units per millisecond.
double speed_from_samples(
    const std::vector<std::pair<std::int64_t, double>>& samples) {
    if (samples.size() < 2) {
        return 0.0;
    }
    const auto& first = samples.front();
    const auto& last = samples.back();
    const double span_ms = static_cast<double>(last.first - first.first);
    if (span_ms <= 0.0) {
        return 0.0;
    }
    return (last.second - first.second) / span_ms;
}

// Pure ETA derivation (OBS-028): null when indeterminate, finished, or the
// speed carries no forward information.
std::optional<double> eta_ms_from(double value, double maximum, double speed,
                                  bool indeterminate) {
    if (indeterminate || value >= maximum || speed <= 0.0) {
        return std::nullopt;
    }
    return (maximum - value) / speed;
}

} // namespace

ProgressBar::ProgressBar(WidgetConfig config)
    : DataWidget(progress_config(std::move(config))),
      min_(&properties(), "min", [this] {
          PropertyDeclaration<double> d;
          d.initial = 0.0;
          d.invalidation = InvalidationClass::Paint;
          d.normalize = [this](const double& next) {
              require_finite(next, "min");
              if (next > max_.get()) {
                  throw PropertyError(
                      "progress-bar.min: min must not exceed max");
              }
              if (clamp_policy_value_ == ProgressClampPolicy::Error &&
                  value_.get() < next) {
                  throw PropertyError(
                      "progress-bar.min: current value would be out of range");
              }
              return next;
          };
          d.config_eligible = true;
          return d;
      }()),
      max_(&properties(), "max", [this] {
          PropertyDeclaration<double> d;
          d.initial = 100.0;
          d.invalidation = InvalidationClass::Paint;
          d.normalize = [this](const double& next) {
              require_finite(next, "max");
              if (next < min_.get()) {
                  throw PropertyError(
                      "progress-bar.max: max must not be below min");
              }
              if (clamp_policy_value_ == ProgressClampPolicy::Error &&
                  value_.get() > next) {
                  throw PropertyError(
                      "progress-bar.max: current value would be out of range");
              }
              return next;
          };
          d.config_eligible = true;
          return d;
      }()),
      clamp_policy_(&properties(), "clamp_policy", [] {
          PropertyDeclaration<std::string> d;
          d.initial = "clamp";
          d.invalidation = InvalidationClass::Semantics;
          d.normalize = [](const std::string& value) {
              if (value != "clamp" && value != "error") {
                  throw PropertyError(
                      "progress-bar.clamp_policy: expected clamp or error");
              }
              return value;
          };
          d.config_eligible = true;
          return d;
      }()),
      value_(&properties(), "value", [this] {
          PropertyDeclaration<double> d;
          d.initial = 0.0;
          d.invalidation = InvalidationClass::Paint;
          d.normalize = [this](const double& next) {
              return normalize_value(next);
          };
          d.config_eligible = true;
          return d;
      }()),
      indeterminate_(&properties(), "indeterminate", [] {
          PropertyDeclaration<bool> d;
          d.invalidation = InvalidationClass::Paint;
          d.config_eligible = true;
          return d;
      }()),
      label_(&properties(), "label", [] {
          PropertyDeclaration<std::string> d;
          d.invalidation = InvalidationClass::Measure;
          d.config_eligible = true;
          return d;
      }()),
      formatter_(&properties(), "formatter", [] {
          PropertyDeclaration<std::string> d;
          d.invalidation = InvalidationClass::Measure;
          d.config_eligible = true;
          return d;
      }()),
      detail_fields_(&properties(), "detail_fields", [] {
          PropertyDeclaration<nlohmann::json> d;
          d.initial = nlohmann::json::array();
          d.invalidation = InvalidationClass::Measure;
          d.normalize = [](const nlohmann::json& value) {
              return normalize_detail_fields(value);
          };
          d.config_eligible = true;
          return d;
      }()),
      orientation_(&properties(), "orientation", [] {
          PropertyDeclaration<std::string> d;
          d.initial = "horizontal";
          d.invalidation = InvalidationClass::Measure;
          d.normalize = [](const std::string& value) {
              if (value != "horizontal") {
                  throw PropertyError(
                      "progress-bar.orientation: only horizontal is "
                      "available in core-1.0");
              }
              return value;
          };
          d.config_eligible = true;
          return d;
      }()) {
    declare_interaction_dimension("indeterminate",
                                  {"determinate", "indeterminate"},
                                  "determinate");
    min_.add_observer([this](const double&, const double&) {
        reconcile_after_range_change();
    });
    max_.add_observer([this](const double&, const double&) {
        reconcile_after_range_change();
    });
    clamp_policy_.add_observer(
        [this](const std::string&, const std::string& next) {
            clamp_policy_value_ = next == "error"
                                      ? ProgressClampPolicy::Error
                                      : ProgressClampPolicy::Clamp;
            reconcile_value();
        });
    indeterminate_.add_observer([this](const bool&, const bool& next) {
        set_interaction("indeterminate",
                        next ? "indeterminate" : "determinate");
        animation_phase_ = 0;
        update_animation_timer();
    });
}

ProgressBar::~ProgressBar() {
    cancel_animation_timer();
    alive_.reset();
}

WidgetConfig ProgressBar::progress_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "ProgressBar";
    }
    if (config.style_role.empty()) {
        config.style_role = "progressbar";
    }
    config.focusable = false;
    config.activation_command.clear();
    return config;
}

double ProgressBar::normalize_value(double next) const {
    require_finite(next, "value");
    if (next >= min_.get() && next <= max_.get()) {
        return next;
    }
    if (clamp_policy_value_ == ProgressClampPolicy::Error) {
        throw PropertyError("progress-bar.value: value " +
                            compact_number(next) + " is outside [" +
                            compact_number(min_.get()) + ", " +
                            compact_number(max_.get()) + "]");
    }
    return std::clamp(next, min_.get(), max_.get());
}

void ProgressBar::reconcile_value() { value_.set(value_.get()); }

void ProgressBar::reconcile_after_range_change() {
    reset_progress_history();
    reconcile_value();
}

void ProgressBar::set_range(double next_min, double next_max) {
    require_finite(next_min, "min");
    require_finite(next_max, "max");
    if (next_min > next_max) {
        throw PropertyError("progress-bar.range: min must not exceed max");
    }
    if (clamp_policy_value_ == ProgressClampPolicy::Error &&
        (value_.get() < next_min || value_.get() > next_max)) {
        throw PropertyError(
            "progress-bar.range: current value would be out of range");
    }
    PropertyTransaction transaction(properties());
    if (next_min > max_.get()) {
        max_.set(next_max);
        min_.set(next_min);
    } else {
        min_.set(next_min);
        max_.set(next_max);
    }
}

void ProgressBar::set_clamp_policy(ProgressClampPolicy policy) {
    clamp_policy_.set(policy == ProgressClampPolicy::Error ? "error"
                                                            : "clamp");
}

std::string ProgressBar::compact_number(double value) {
    std::ostringstream out;
    out << std::setprecision(12) << value;
    return out.str();
}

nlohmann::json ProgressBar::normalize_detail_fields(
    const nlohmann::json& value) {
    if (!value.is_array()) {
        throw PropertyError(
            "progress-bar.detail_fields: expected a list of transform "
            "names");
    }
    if (value.size() > kMaxDetailFields) {
        throw PropertyError("progress-bar.detail_fields: at most " +
                            std::to_string(kMaxDetailFields) +
                            " fields are allowed");
    }
    for (const auto& item : value) {
        if (!item.is_string() || item.get_ref<const std::string&>().empty()) {
            throw PropertyError(
                "progress-bar.detail_fields: expected non-empty transform "
                "names");
        }
    }
    return value;
}

bool ProgressBar::set_value(double value) {
    const bool committed = value_.set(value);
    if (committed) {
        record_sample();
    }
    return committed;
}

std::vector<std::string> ProgressBar::detail_fields() const {
    std::vector<std::string> names;
    for (const auto& item : detail_fields_.get()) {
        names.push_back(item.get<std::string>());
    }
    return names;
}

bool ProgressBar::set_detail_fields(std::vector<std::string> value) {
    nlohmann::json items = nlohmann::json::array();
    for (auto& item : value) {
        items.push_back(std::move(item));
    }
    return detail_fields_.set(std::move(items));
}

std::optional<std::int64_t> ProgressBar::clock_now_ms() const {
    Scheduler* scheduler =
        tree() != nullptr ? tree()->scheduler() : nullptr;
    if (scheduler == nullptr) {
        return std::nullopt;
    }
    return scheduler->now_ms();
}

void ProgressBar::record_sample() {
    const std::optional<std::int64_t> stamp = clock_now_ms();
    if (!stamp.has_value()) {
        return;
    }
    sample_ring_.emplace_back(*stamp, value_.get());
    if (sample_ring_.size() > kSampleRingSize) {
        sample_ring_.erase(sample_ring_.begin());
        ++samples_evicted_;
    }
}

void ProgressBar::reset_progress_history() {
    sample_ring_.clear();
    progress_start_ms_ = clock_now_ms();
}

nlohmann::json ProgressBar::progress_record() const {
    const double speed = speed_from_samples(sample_ring_);
    const double current = value_.get();
    const double maximum = max_.get();
    const bool indeterminate = indeterminate_.get();
    const std::optional<std::int64_t> start = progress_start_ms_;
    const std::optional<std::int64_t> now = clock_now_ms();
    double elapsed_ms = 0.0;
    if (start.has_value() && now.has_value()) {
        elapsed_ms = std::max(0.0, static_cast<double>(*now - *start));
    }
    const std::optional<double> eta =
        eta_ms_from(current, maximum, speed, indeterminate);
    nlohmann::json record = nlohmann::json::object();
    record["value"] = current;
    record["minimum"] = min_.get();
    record["maximum"] = maximum;
    record["indeterminate"] = indeterminate;
    record["elapsed_ms"] = elapsed_ms;
    record["speed"] = speed;
    record["eta_ms"] = eta.has_value() ? nlohmann::json(*eta)
                                      : nlohmann::json(nullptr);
    return record;
}

std::string ProgressBar::detail_composition(nlohmann::json* errors) const {
    const nlohmann::json fields = detail_fields_.get();
    if (errors != nullptr) {
        *errors = nlohmann::json(nullptr);
    }
    if (fields.empty() || indeterminate_.get()) {
        return std::string();
    }
    const data::TransformRegistry* transforms =
        tree() != nullptr ? tree()->transform_registry() : nullptr;
    const nlohmann::json record = progress_record();
    std::vector<std::string> segments;
    nlohmann::json error_list = nlohmann::json::array();
    for (const auto& name : fields) {
        const std::string field = name.get<std::string>();
        if (transforms == nullptr) {
            segments.push_back("(format error)");
            error_list.push_back("detail field '" + field +
                                 "' has no transform registry");
            continue;
        }
        const data::TransformResult result = transforms->apply(field, record);
        if (!result.ok) {
            segments.push_back("(format error)");
            error_list.push_back(result.error);
            continue;
        }
        segments.push_back(json_display(result.value));
    }
    std::string line;
    for (std::size_t index = 0; index < segments.size(); ++index) {
        if (index != 0) {
            line += ' ';
        }
        line += segments[index];
    }
    if (errors != nullptr && !error_list.empty()) {
        *errors = error_list;
    }
    return line;
}

std::string ProgressBar::formatted_value(std::string* error) const {
    if (error != nullptr) {
        error->clear();
    }
    if (formatter_.get().empty()) {
        return compact_number(value_.get());
    }
    const data::TransformRegistry* transforms =
        tree() != nullptr ? tree()->transform_registry() : nullptr;
    if (transforms == nullptr) {
        if (error != nullptr) {
            *error = "formatter '" + formatter_.get() +
                     "' has no transform registry";
        }
        return "(format error)";
    }
    data::TransformResult result =
        transforms->apply(formatter_.get(), value_.get());
    if (!result.ok) {
        if (error != nullptr) {
            *error = result.error;
        }
        return "(format error)";
    }
    return json_display(result.value);
}

std::string ProgressBar::accessible_value_text() const {
    if (indeterminate_.get()) {
        return (label_.get().empty() ? std::string() : label_.get() + ": ") +
               "working";
    }
    const std::string prefix =
        label_.get().empty() ? std::string() : label_.get() + ": ";
    return prefix + formatted_value() + " (range " + compact_number(min_.get()) +
           " to " + compact_number(max_.get()) + ")";
}

std::string ProgressBar::visual_text(bool reduced_motion) const {
    if (indeterminate_.get()) {
        std::string text = label_.get();
        if (reduced_motion) {
            if (!text.empty()) {
                text += " ";
            }
            text += "working\xE2\x80\xA6"; // working… (AVUI-TXT-007)
        }
        return text;
    }
    const std::string detail = detail_composition(nullptr);
    const std::string value_text = detail.empty() ? formatted_value() : detail;
    return label_.get().empty() ? value_text
                                : label_.get() + " " + value_text;
}

Size ProgressBar::on_measure(layout::LayoutContext&, Size available) {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool reduced = scheduler != nullptr && scheduler->reduced_motion();
    const auto width = static_cast<std::int32_t>(
        text::text_width(visual_text(reduced)));
    return Size{std::min(width, available.width),
                available.height > 0 ? 1 : 0};
}

void ProgressBar::paint_content(Painter& painter) const {
    const Rect content = content_rect();
    if (content.size.width <= 0 || content.size.height <= 0) {
        return;
    }
    const style::GlyphSet* glyphs = nullptr;
    if (tree() != nullptr && tree()->style_engine() != nullptr) {
        glyphs = &tree()->style_engine()->glyphs();
    }
    const style::GlyphSet ascii = style::GlyphSet::ascii();
    if (glyphs == nullptr) {
        glyphs = &ascii;
    }
    const Style& track_style = resolved_part_style("track");
    const Style& fill_style = resolved_part_style("fill");
    for (std::int32_t x = 0; x < content.size.width; ++x) {
        painter.write_text(Point{content.origin.x + x, content.origin.y},
                           glyphs->progress_track, track_style);
    }

    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool reduced = scheduler != nullptr && scheduler->reduced_motion();
    if (indeterminate_.get()) {
        const std::int32_t at = reduced
                                    ? 0
                                    : static_cast<std::int32_t>(
                                          animation_phase_ %
                                          static_cast<std::uint32_t>(
                                              content.size.width));
        painter.write_text(Point{content.origin.x + at, content.origin.y},
                           glyphs->busy_mark, fill_style);
    } else if (max_.get() > min_.get()) {
        const double ratio =
            (value_.get() - min_.get()) / (max_.get() - min_.get());
        const std::int32_t filled = static_cast<std::int32_t>(
            std::floor(ratio * static_cast<double>(content.size.width)));
        for (std::int32_t x = 0; x < filled; ++x) {
            painter.write_text(Point{content.origin.x + x, content.origin.y},
                               glyphs->progress_fill, fill_style);
        }
    }

    const std::string display = ellipsize(
        visual_text(reduced), content.size.width,
        layout::EllipsisPlacement::End);
    const std::int32_t display_width =
        static_cast<std::int32_t>(text::text_width(display));
    const std::int32_t x =
        content.origin.x + std::max(0, (content.size.width - display_width) / 2);
    painter.write_text(Point{x, content.origin.y}, display,
                       resolved_part_style("label"));
}

void ProgressBar::update_animation_timer() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool want = mounted() && !suspended_ && indeterminate_.get() &&
                      presentation_state() == PresentationState::Normal &&
                      scheduler != nullptr && !scheduler->reduced_motion();
    if (want && animation_timer_ == 0) {
        animation_scheduler_ = scheduler;
        std::weak_ptr<int> guard = alive_;
        animation_timer_ = scheduler->call_every(100, [this, guard] {
            if (!guard.expired()) {
                animation_tick();
            }
        }, widget_scope());
    } else if (!want && animation_timer_ != 0) {
        cancel_animation_timer();
    }
}

void ProgressBar::cancel_animation_timer() {
    if (animation_timer_ != 0 && animation_scheduler_ != nullptr) {
        animation_scheduler_->cancel(animation_timer_);
    }
    animation_timer_ = 0;
    animation_scheduler_ = nullptr;
}

void ProgressBar::animation_tick() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (!mounted() || scheduler == nullptr) {
        return;
    }
    if (scheduler->reduced_motion()) {
        update_animation_timer();
        mark_content_paint_invalidated();
        return;
    }
    const std::uint32_t width = static_cast<std::uint32_t>(
        std::max<std::int32_t>(1, content_rect().size.width));
    animation_phase_ = (animation_phase_ + 1) % width;
    mark_content_paint_invalidated();
}

void ProgressBar::on_mount() {
    progress_start_ms_ = clock_now_ms();
    update_animation_timer();
}

void ProgressBar::on_unmount() { cancel_animation_timer(); }

void ProgressBar::on_suspend() {
    suspended_ = true;
    update_animation_timer();
}

void ProgressBar::on_resume() {
    suspended_ = false;
    update_animation_timer();
}

void ProgressBar::on_reduced_motion_changed(bool) {
    update_animation_timer();
}

void ProgressBar::on_enter_presentation_state(PresentationState) {
    update_animation_timer();
}

nlohmann::json ProgressBar::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    std::string format_error;
    const std::string formatted = formatted_value(&format_error);
    nlohmann::json detail_errors = nlohmann::json(nullptr);
    (void)detail_composition(&detail_errors);
    out["accessibility"] = {{"role", "progressbar"},
                            {"value_text", accessible_value_text()}};
    out["progress_bar"] = {
        {"min", min_.get()},
        {"max", max_.get()},
        {"value", value_.get()},
        {"indeterminate", indeterminate_.get()},
        {"label", label_.get()},
        {"formatter", formatter_.get()},
        {"formatted_value", formatted},
        {"formatter_error", format_error.empty()
                                ? nlohmann::json(nullptr)
                                : nlohmann::json(format_error)},
        {"detail_fields", detail_fields_.get()},
        {"detail_errors", detail_errors},
        {"sample_count", sample_ring_.size()},
        {"samples_evicted", samples_evicted_},
        {"clamp_policy", clamp_policy_.get()},
        {"orientation", orientation_.get()},
        {"animation_phase", animation_phase_},
    };
    return out;
}

} // namespace avui::widgets

// Label / Text (`label`) — file 05 §6.2.1. See the header for the contract.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#include <avui/widgets/label.hpp>

#include <algorithm>
#include <cmath>
#include <utility>

#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

// Property validation for the closed enum spellings (values outside the
// declared set are rejected at validation time, AVUI-WID-004 analogue).
std::string one_of(const std::string& value,
                   std::initializer_list<const char*> allowed,
                   const char* property_name) {
    for (const char* a : allowed) {
        if (value == a) {
            return value;
        }
    }
    throw PropertyError(std::string("label.") + property_name +
                        ": unknown value '" + value + "'");
}

// A cell window of `text` (clusters pre-measured in `spans`) starting at
// cell `start`, exactly `cells` wide: clusters whose footprint does not fit
// whole are replaced by spaces (never split, AVUI-TXT-005); positions past
// the text render as spaces (the marquee gap region).
std::string cell_window(std::string_view text,
                        const std::vector<ClusterSpan>& spans,
                        std::uint32_t start, std::uint32_t cells) {
    std::string out;
    std::uint32_t pos = 0;
    while (pos < cells) {
        const std::uint32_t cc = start + pos;
        // Cluster covering cell cc: the last span whose cell <= cc.
        std::size_t k = spans.size();
        for (std::size_t i = spans.size(); i-- > 0;) {
            if (spans[i].cell <= cc) {
                k = i;
                break;
            }
        }
        if (k == spans.size() || spans[k].cell + spans[k].width <= cc ||
            spans[k].cell != cc || spans[k].width > cells - pos) {
            out += ' '; // gap region or a cluster split at a window edge
            ++pos;
            continue;
        }
        const std::size_t byte_end =
            (k + 1 < spans.size()) ? spans[k + 1].byte : text.size();
        out.append(text, spans[k].byte, byte_end - spans[k].byte);
        pos += spans[k].width;
    }
    return out;
}

} // namespace

Label::Label(WidgetConfig config)
    : Widget(label_config(std::move(config))),
      text_(&properties(), "text", [] {
          PropertyDeclaration<std::string> d;
          // Text width feeds the intrinsic measure (AVUI-LAY-005).
          d.invalidation = InvalidationClass::Measure;
          d.config_eligible = true;
          return d;
      }()),
      align_(&properties(), "align", [] {
          PropertyDeclaration<std::string> d;
          d.initial = "left";
          d.normalize = [](const std::string& v) {
              return one_of(v, {"left", "center", "right"}, "align");
          };
          d.config_eligible = true;
          return d;
      }()),
      ellipsis_(&properties(), "ellipsis", [] {
          PropertyDeclaration<std::string> d;
          d.initial = "end";
          d.normalize = [](const std::string& v) {
              return one_of(v, {"end", "start", "middle", "none"}, "ellipsis");
          };
          d.config_eligible = true;
          return d;
      }()),
      max_length_(&properties(), "max_length", [] {
          PropertyDeclaration<std::int64_t> d;
          d.initial = 0;
          d.normalize = [](std::int64_t v) {
              if (v < 0) {
                  throw PropertyError("label.max_length: negative bound");
              }
              return v;
          };
          d.invalidation = InvalidationClass::Measure;
          d.config_eligible = true;
          return d;
      }()),
      selectable_(&properties(), "selectable", [] {
          PropertyDeclaration<bool> d;
          d.initial = false;
          d.invalidation = InvalidationClass::Semantics;
          d.config_eligible = true;
          return d;
      }()),
      marquee_(&properties(), "marquee", [] {
          PropertyDeclaration<bool> d;
          d.initial = false;
          d.config_eligible = true;
          return d;
      }()),
      marquee_speed_(&properties(), "marquee_speed", [] {
          PropertyDeclaration<double> d;
          d.initial = 5.0; // cells/s (spec pins no default)
          d.normalize = [](double v) {
              if (!(v > 0.0) || !std::isfinite(v)) {
                  throw PropertyError("label.marquee_speed: must be > 0");
              }
              return v;
          };
          d.config_eligible = true;
          return d;
      }()),
      marquee_gap_(&properties(), "marquee_gap", [] {
          PropertyDeclaration<std::int64_t> d;
          d.initial = 2; // cells between repetitions (spec pins no default)
          d.normalize = [](std::int64_t v) {
              if (v < 0) {
                  throw PropertyError("label.marquee_gap: negative gap");
              }
              return v;
          };
          d.config_eligible = true;
          return d;
      }()),
      marquee_mode_(&properties(), "marquee_mode", [] {
          PropertyDeclaration<std::string> d;
          d.initial = "loop";
          d.normalize = [](const std::string& v) {
              return one_of(v, {"loop", "bounce"}, "marquee_mode");
          };
          d.config_eligible = true;
          return d;
      }()) {
    // Cached enum views of the string properties (validation already
    // happened in the property normalizers).
    const auto sync_enums = [this] {
        const std::string& a = align_.get();
        align_value_ = a == "center" ? LabelAlign::Center
                       : a == "right" ? LabelAlign::Right
                                      : LabelAlign::Left;
        const std::string& e = ellipsis_.get();
        ellipsis_enabled_ = e != "none";
        ellipsis_value_ = e == "start" ? layout::EllipsisPlacement::Start
                          : e == "middle" ? layout::EllipsisPlacement::Middle
                                          : layout::EllipsisPlacement::End;
        const std::string& m = marquee_mode_.get();
        marquee_mode_value_ =
            m == "bounce" ? MarqueeMode::Bounce : MarqueeMode::Loop;
    };
    sync_enums();
    align_.add_observer([sync_enums](const std::string&,
                                     const std::string&) { sync_enums(); });
    ellipsis_.add_observer([sync_enums](const std::string&,
                                        const std::string&) { sync_enums(); });
    marquee_mode_.add_observer([sync_enums](const std::string&,
                                            const std::string&) { sync_enums(); });
    // Marquee reconfiguration re-arms the scheduler timer (AVUI-WID-012).
    const auto rearm = [this](const auto&, const auto&) {
        marquee_offset_ = 0;
        marquee_forward_ = true;
        update_marquee_timer();
    };
    marquee_.add_observer(rearm);
    marquee_speed_.add_observer(rearm);
    marquee_mode_.add_observer(rearm);
    // Selectable mirrors into the focus policy (§6.2.1: focusable only when
    // selectable).
    selectable_.add_observer(
        [this](const bool&, const bool& v) { set_focusable(v); });
}

Label::~Label() {
    cancel_marquee_timer();
    alive_.reset(); // queued marquee ticks become no-ops
}

WidgetConfig Label::label_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "Label"; // registered spelling (AVUI-WID-002)
    }
    return config;
}

void Label::set_align(LabelAlign a) {
    align_.set(a == LabelAlign::Center
                   ? "center"
                   : a == LabelAlign::Right ? "right" : "left");
}

void Label::set_ellipsis(std::optional<layout::EllipsisPlacement> placement) {
    if (!placement.has_value()) {
        ellipsis_.set("none");
        return;
    }
    switch (*placement) {
    case layout::EllipsisPlacement::End:
        ellipsis_.set("end");
        break;
    case layout::EllipsisPlacement::Start:
        ellipsis_.set("start");
        break;
    case layout::EllipsisPlacement::Middle:
        ellipsis_.set("middle");
        break;
    }
}

void Label::set_marquee_mode(MarqueeMode mode) {
    marquee_mode_.set(mode == MarqueeMode::Bounce ? "bounce" : "loop");
}

std::string Label::display_text() const {
    bool more_lines = false;
    std::string_view line = first_line(text_.get(), &more_lines);
    if (max_length_.get() > 0) {
        line = truncate_clusters(
            line, static_cast<std::size_t>(max_length_.get()));
    }
    std::string display(line);
    if (more_lines) {
        // §6.2.1 failure state: embedded newlines render the first line
        // with a truncation marker.
        display += kEllipsis;
    }
    return display;
}

bool Label::overflows(std::uint32_t width) const {
    return text::text_width(display_text()) > width;
}

Size Label::on_measure(layout::LayoutContext&, Size available) {
    // Same semantics as paint (AVUI-LAY-005): one visual row, as wide as the
    // display text (the marquee never changes the intrinsic size).
    const auto w = static_cast<std::int32_t>(text::text_width(display_text()));
    return Size{std::min(w, available.width), available.height > 0 ? 1 : 0};
}

std::int64_t Label::marquee_interval_ms() const {
    // Exactly ceil(marquee_speed) invalidations per second (AVUI-WID-012).
    const auto ticks = static_cast<std::int64_t>(
        std::ceil(marquee_speed_.get()));
    return std::max<std::int64_t>(1, 1000 / std::max<std::int64_t>(1, ticks));
}

void Label::update_marquee_timer() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool want = mounted() && !suspended_ && marquee_.get() &&
                      scheduler != nullptr && !scheduler->reduced_motion();
    if (want && marquee_timer_ == 0) {
        std::weak_ptr<int> guard = alive_;
        marquee_scheduler_ = scheduler;
        marquee_timer_ = scheduler->call_every(marquee_interval_ms(),
                                               [this, guard] {
            if (guard.expired()) {
                return; // widget destroyed before the tick drained
            }
            marquee_tick();
        }, widget_scope());
    } else if (!want && marquee_timer_ != 0) {
        cancel_marquee_timer();
    }
}

void Label::cancel_marquee_timer() {
    if (marquee_timer_ != 0 && marquee_scheduler_ != nullptr) {
        marquee_scheduler_->cancel(marquee_timer_);
    }
    marquee_timer_ = 0;
    marquee_scheduler_ = nullptr;
}

void Label::marquee_tick() {
    // C-11/AVUI-WID-012: animation state changes only via scheduler ticks.
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (!mounted() || scheduler == nullptr) {
        return;
    }
    if (scheduler->reduced_motion()) {
        // The preference flipped at runtime: stop, repaint statically.
        update_marquee_timer();
        mark_content_paint_invalidated();
        return;
    }
    const auto width = static_cast<std::uint32_t>(
        std::max<std::int32_t>(0, content_rect().size.width));
    const std::string display = display_text();
    const std::uint32_t text_cells = text::text_width(display);
    if (text_cells <= width) {
        return; // nothing to scroll: no invalidation, no damage
    }
    if (marquee_mode_value_ == MarqueeMode::Loop) {
        const std::uint32_t cycle =
            text_cells + static_cast<std::uint32_t>(marquee_gap_.get());
        marquee_offset_ = (marquee_offset_ + 1) % cycle;
    } else {
        const std::uint32_t max_offset = text_cells - width;
        if (marquee_forward_) {
            if (++marquee_offset_ >= max_offset) {
                marquee_offset_ = max_offset;
                marquee_forward_ = false;
            }
        } else {
            if (marquee_offset_ == 0) {
                marquee_forward_ = true;
            } else {
                --marquee_offset_;
            }
        }
    }
    // Damage only the label's content rect (AVUI-WID-012).
    mark_content_paint_invalidated();
}

void Label::on_mount() { update_marquee_timer(); }

void Label::on_unmount() {
    cancel_marquee_timer();
}

void Label::on_suspend() {
    // The marquee pauses automatically while the view is not ACTIVE
    // (AVUI-WID-012); the managed-suspension edge is the widget-level
    // signal (interpretation recorded in AGENTS_CONTEXT.md).
    suspended_ = true;
    update_marquee_timer();
}

void Label::on_resume() {
    suspended_ = false;
    update_marquee_timer();
}

void Label::on_reduced_motion_changed(bool) {
    update_marquee_timer();
}

void Label::on_paint(Painter& painter) const {
    const Rect content = content_rect();
    if (content.size.width <= 0 || content.size.height <= 0) {
        return; // a zero-width allocation paints nothing (§6.2.1)
    }
    const std::string display = display_text();
    if (display.empty()) {
        return; // empty text paints background only (§6.2.1)
    }
    const auto width = static_cast<std::uint32_t>(content.size.width);
    const std::vector<ClusterSpan> spans = cluster_spans(display, {});
    const std::uint32_t text_cells = spans_cells(spans);

    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool reduced = scheduler != nullptr && scheduler->reduced_motion();

    std::string rendered;
    if (marquee_.get() && !reduced && text_cells > width) {
        // Scheduler-driven window (the offset only ever moved in ticks).
        if (marquee_mode_value_ == MarqueeMode::Loop) {
            const std::uint32_t cycle =
                text_cells + static_cast<std::uint32_t>(marquee_gap_.get());
            const std::uint32_t offset = marquee_offset_ % cycle;
            const std::uint32_t head = std::min(width, cycle - offset);
            rendered = cell_window(display, spans, offset, head);
            if (head < width) {
                rendered += cell_window(display, spans, 0, width - head);
            }
        } else {
            const std::uint32_t max_offset = text_cells - width;
            rendered = cell_window(display, spans,
                                   std::min(marquee_offset_, max_offset),
                                   width);
        }
    } else {
        // Static rendering: grapheme-boundary truncation with the
        // configured ellipsis placement (file 04 §5.3.3). Under the
        // reduced-motion preference a marquee label falls back to static +
        // end ellipsis (AVUI-TXT-007 consumption, AVUI-WID-012).
        std::optional<layout::EllipsisPlacement> placement;
        if (marquee_.get() && reduced) {
            placement = layout::EllipsisPlacement::End;
        } else if (ellipsis_enabled_) {
            placement = ellipsis_value_;
        }
        rendered = ellipsize(display, content.size.width, placement);
    }

    // Alignment within the content row (§6.2.1 `align`).
    const std::uint32_t rendered_cells = text::text_width(rendered);
    std::int32_t x = content.origin.x;
    if (rendered_cells < width) {
        if (align_value_ == LabelAlign::Center) {
            x += static_cast<std::int32_t>((width - rendered_cells) / 2);
        } else if (align_value_ == LabelAlign::Right) {
            x += static_cast<std::int32_t>(width - rendered_cells);
        }
    }
    painter.write_text(Point{x, content.origin.y}, rendered,
                       resolved_style());
}

nlohmann::json Label::inspect() const {
    nlohmann::json j = Widget::inspect();
    // Accessibility (§6.2.1): the full untruncated string is the accessible
    // name even when the display is ellipsized.
    j["accessible_name"] = text_.get();
    j["label"] = {{"align", align_.get()},
                  {"ellipsis", ellipsis_.get()},
                  {"max_length", max_length_.get()},
                  {"selectable", selectable_.get()},
                  {"marquee", marquee_.get()},
                  {"marquee_speed", marquee_speed_.get()},
                  {"marquee_gap", marquee_gap_.get()},
                  {"marquee_mode", marquee_mode_.get()},
                  {"marquee_armed", marquee_armed()}};
    return j;
}

} // namespace avui::widgets

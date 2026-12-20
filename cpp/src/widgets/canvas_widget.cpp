// Canvas registered-renderer implementation — file 05 §6.3.1.
#include <avui/widgets/canvas_widget.hpp>

#include <algorithm>
#include <cmath>
#include <set>
#include <utility>

#include <avui/text/sanitize.hpp>
#include <avui/widget/registry.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kSeriesLimit = 1024;

void draw_series(Painter& surface, const CanvasRenderContext& context,
                 bool bars, bool ascii) {
    if (context.size.width <= 0 || context.size.height <= 0) {
        return;
    }
    const auto width = static_cast<std::size_t>(context.size.width);
    const auto& series = context.series;
    if (series.empty()) {
        surface.write_text(Point{}, std::string("(no data)").substr(0, width),
                           context.style);
        return;
    }
    // Scale only the visible window. Divide before subtracting to keep
    // opposite-sign, near-DBL_MAX endpoints finite.
    const auto count = std::min(width, series.size());
    const auto first = series.end() - static_cast<std::ptrdiff_t>(count);
    const auto range = std::minmax_element(first, series.end());
    const double scale = std::max(std::abs(*range.first), std::abs(*range.second));
    const double low = scale ? *range.first / scale : 0;
    const double high = scale ? *range.second / scale : 0;
    constexpr const char* blocks[] = {"▁", "▂", "▃", "▄", "▅", "▆", "▇", "█"};
    constexpr const char* plain[] = {".", ":", "-", "=", "+", "*", "#", "%"};
    const Style& plot = context.part_styles.at("plot");
    for (std::size_t i = 0; i < count; ++i) {
        const double level = high == low ? 0.5 :
            std::clamp((first[i] / scale - low) / (high - low), 0.0, 1.0);
        const auto x = static_cast<int>(i);
        if (bars) {
            const auto height = 1 + static_cast<int>(
                level * (context.size.height - 1) + 0.5);
            for (int y = context.size.height - height; y < context.size.height; ++y) {
                surface.put(Point{x, y}, ascii ? "#" : "█", 1, plot);
            }
        } else {
            const int step = static_cast<int>(level * 7 + 0.5);
            surface.put(Point{x, 0}, ascii ? plain[step] : blocks[step], 1, plot);
        }
    }
}

CanvasRendererRegistry& chart_renderers() {
    static CanvasRendererRegistry registry = [] {
        CanvasRendererRegistry result;
        for (const bool bars : {false, true}) {
            for (const bool ascii : {false, true}) {
                CanvasRendererRegistration entry;
                entry.name = bars ? "bar-chart" : "sparkline";
                if (ascii) {
                    entry.name += "-ascii";
                }
                entry.origin = "core";
                entry.metadata = {{"plot"}, "chart", bars ? "Bar chart" : "Sparkline", ""};
                entry.paint = [bars, ascii](Painter& surface,
                                            const CanvasRenderContext& context) {
                    draw_series(surface, context, bars, ascii);
                };
                if (!result.add(std::move(entry)).ok) {
                    throw std::logic_error("invalid built-in chart renderer");
                }
            }
        }
        return result;
    }();
    return registry;
}

bool valid_metadata_name(std::string_view value) {
    if (value.empty() || value.size() > kMaxCanvasRendererName) {
        return false;
    }
    return std::all_of(value.begin(), value.end(), [](char ch) {
        const unsigned char c = static_cast<unsigned char>(ch);
        return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
               ch == '-';
    });
}

std::optional<std::string>
validate_registration(const CanvasRendererRegistration& value) {
    if (value.name.size() > kMaxCanvasRendererName ||
        !valid_widget_name(value.name)) {
        return "canvas.renderer.name: '" + value.name +
               "' is not a stable lowercase-hyphenated name";
    }
    if (!value.paint) {
        return "canvas.renderer.paint: '" + value.name +
               "' registers no paint callback";
    }
    if (value.origin.empty() || value.origin.size() > kMaxCanvasOriginBytes) {
        return "canvas.renderer.origin: '" + value.name +
               "' must declare a bounded origin";
    }
    if (!valid_metadata_name(value.metadata.semantic_role)) {
        return "canvas.renderer.accessibility: '" + value.name +
               "' must declare a stable semantic role";
    }
    if (value.metadata.accessible_name.size() >
            kMaxCanvasAccessibilityBytes ||
        value.metadata.accessible_value.size() >
            kMaxCanvasAccessibilityBytes) {
        return "canvas.renderer.accessibility: '" + value.name +
               "' name/value metadata exceeds 4096 bytes";
    }
    if (value.metadata.style_parts.size() > kMaxCanvasStyleParts) {
        return "canvas.renderer.style-part: '" + value.name +
               "' declares too many style parts";
    }
    std::set<std::string> parts;
    for (const std::string& part : value.metadata.style_parts) {
        if (part.size() > kMaxCanvasRendererName ||
            !valid_widget_name(part)) {
            return "canvas.renderer.style-part: '" + value.name +
                   "' declares invalid part '" + part + "'";
        }
        if (!parts.insert(part).second) {
            return "canvas.renderer.style-part: '" + value.name +
                   "' declares duplicate part '" + part + "'";
        }
    }
    return std::nullopt;
}

} // namespace

CanvasRendererRegistrationResult
CanvasRendererRegistry::add(CanvasRendererRegistration value) {
    value.origin = text::sanitize(value.origin);
    value.metadata.accessible_name =
        text::sanitize(value.metadata.accessible_name);
    value.metadata.accessible_value =
        text::sanitize(value.metadata.accessible_value);
    if (const auto error = validate_registration(value)) {
        return {false, *error};
    }
    const auto found = renderers_.find(value.name);
    if (found == renderers_.end() &&
        renderers_.size() >= kMaxCanvasRenderers) {
        return {false, "canvas.renderer.capacity: registry is full at " +
                           std::to_string(kMaxCanvasRenderers) + " entries"};
    }
    if (found != renderers_.end()) {
        const std::string both = "existing origin '" + found->second.origin +
                                 "', incoming origin '" + value.origin + "'";
        if (!value.override_existing) {
            return {false, "canvas.renderer.duplicate: '" + value.name +
                               "' is already registered (" + both + ")"};
        }
        CanvasRendererRegistrationResult result{
            true, "canvas.renderer.override: '" + value.name +
                      "' registration replaced (" + both + ")"};
        found->second = std::move(value);
        return result;
    }
    renderers_.emplace(value.name, std::move(value));
    return {true, {}};
}

const CanvasRendererRegistration*
CanvasRendererRegistry::lookup(std::string_view name) const {
    if (name.size() > kMaxCanvasRendererName) {
        return nullptr;
    }
    const auto found = renderers_.find(std::string(name));
    return found == renderers_.end() ? nullptr : &found->second;
}

std::vector<std::string> CanvasRendererRegistry::names() const {
    std::vector<std::string> result;
    result.reserve(renderers_.size());
    for (const auto& [name, renderer] : renderers_) {
        (void)renderer;
        result.push_back(name);
    }
    return result;
}

WidgetConfig CanvasWidget::canvas_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "Canvas";
    }
    if (config.style_role.empty()) {
        config.style_role = "canvas";
    }
    // Focusability and activation remain exactly as explicitly declared by
    // code/config; Canvas has no implicit interaction policy.
    return config;
}

CanvasWidget::CanvasWidget(WidgetConfig config)
    : DataWidget(canvas_config(std::move(config))),
      renderer_(&properties(), "renderer", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const std::string& value) {
              if (!value.empty() &&
                  (value.size() > kMaxCanvasRendererName ||
                   !valid_widget_name(value))) {
                  throw PropertyError(
                      "canvas.renderer: expected a stable lowercase-"
                      "hyphenated registered name");
              }
              return value;
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      series_(&properties(), "series", [] {
          PropertyDeclaration<nlohmann::json> declaration;
          declaration.initial = nlohmann::json::array();
          declaration.config_eligible = true;
          declaration.invalidation = InvalidationClass::Paint;
          declaration.normalize = [](const nlohmann::json& value) {
              if (!value.is_array() || value.size() > kSeriesLimit ||
                  !std::all_of(value.begin(), value.end(), [](const nlohmann::json& n) {
                      return n.is_number() && std::isfinite(n.get<double>());
                  })) {
                  throw PropertyError("canvas.series: expected up to 1024 finite numbers");
              }
              return value;
          };
          return declaration;
      }()) {
    renderer_.add_observer(
        [this](const std::string&, const std::string& next) {
            if (!next.empty()) {
                code_paint_ = {};
                code_measure_ = {};
                code_metadata_ = {};
            }
            resolve_renderer();
        });
    set_presentation_state(PresentationState::Unavailable);
}

void CanvasWidget::set_paint_callback(CanvasPaintCallback paint,
                                      CanvasMeasureCallback measure,
                                      CanvasRendererMetadata metadata) {
    const bool metadata_present = !metadata.style_parts.empty() ||
                                  metadata.semantic_role != "img" ||
                                  !metadata.accessible_name.empty() ||
                                  !metadata.accessible_value.empty();
    if (!paint && measure) {
        throw std::invalid_argument(
            "canvas measure callback requires a paint callback");
    }
    if (!paint && metadata_present) {
        throw std::invalid_argument(
            "canvas callback metadata requires a paint callback");
    }
    if (paint) {
        CanvasRendererRegistration declaration;
        declaration.name = "in-code";
        declaration.paint = paint;
        declaration.measure = measure;
        declaration.metadata = metadata;
        declaration.origin = "code";
        if (const auto error = validate_registration(declaration)) {
            throw WidgetError(*error);
        }
    }
    code_paint_ = std::move(paint);
    code_measure_ = std::move(measure);
    code_metadata_ = std::move(metadata);
    registered_ = nullptr;
    resolution_error_.clear();
    renderer_.set("");
    set_presentation_state(code_paint_ ? PresentationState::Normal
                                      : PresentationState::Unavailable);
    mark_invalidated(InvalidationClass::Measure);
}

void CanvasWidget::clear_paint_callback() {
    code_paint_ = {};
    code_measure_ = {};
    code_metadata_ = {};
    resolve_renderer();
}

void CanvasWidget::resolve_renderer() {
    registered_ = nullptr;
    resolution_error_.clear();
    if (renderer_.get().empty()) {
        set_presentation_state(code_paint_ ? PresentationState::Normal
                                          : PresentationState::Unavailable);
        return;
    }
    registered_ = registry_ ? registry_->lookup(renderer_.get()) : nullptr;
    if (!registered_ && tree()) {
        registered_ = chart_renderers().lookup(renderer_.get());
    }
    if (!registered_ && registry_ == nullptr) {
        resolution_error_ = "renderer registry is unavailable";
        set_presentation_state(PresentationState::Unavailable);
        return;
    }
    if (registered_ == nullptr) {
        resolution_error_ = "unknown renderer '" + renderer_.get() + "'";
        set_presentation_state(PresentationState::Error,
                               {resolution_error_});
        diagnose("canvas '" + std::string(id()) + "': " + resolution_error_);
        return;
    }
    set_presentation_state(PresentationState::Normal);
}

const CanvasRendererMetadata* CanvasWidget::active_metadata() const {
    if (registered_ != nullptr) {
        return &registered_->metadata;
    }
    return code_paint_ ? &code_metadata_ : nullptr;
}

const CanvasPaintCallback* CanvasWidget::active_paint() const {
    if (registered_ != nullptr) {
        return &registered_->paint;
    }
    return code_paint_ ? &code_paint_ : nullptr;
}

const CanvasMeasureCallback* CanvasWidget::active_measure() const {
    if (registered_ != nullptr && registered_->measure) {
        return &registered_->measure;
    }
    return code_measure_ ? &code_measure_ : nullptr;
}

std::vector<std::string> CanvasWidget::style_parts() const {
    const CanvasRendererMetadata* metadata = active_metadata();
    return metadata == nullptr ? std::vector<std::string>{}
                               : metadata->style_parts;
}

Size CanvasWidget::on_measure(layout::LayoutContext&, Size available) {
    const CanvasMeasureCallback* measure = active_measure();
    if (measure == nullptr) {
        return available;
    }
    const CanvasMeasureCallback callback = *measure;
    return callback(available);
}

void CanvasWidget::paint_content(Painter& painter) const {
    const CanvasPaintCallback* paint = active_paint();
    if (paint == nullptr || content_rect().empty()) {
        return;
    }
    const CanvasPaintCallback callback = *paint;
    Painter surface = painter.local_painter(content_rect());
    CanvasRenderContext context;
    context.size = content_rect().size;
    context.style = resolved_style();
    context.series = series_.get().get<std::vector<double>>();
    if (const CanvasRendererMetadata* metadata = active_metadata()) {
        for (const std::string& part : metadata->style_parts) {
            context.part_styles.emplace(part, resolved_part_style(part));
        }
    }
    callback(surface, context);
    painter.absorb_dropped(surface.dropped_writes());
}

void CanvasWidget::on_mount() {
    registry_ = tree() == nullptr ? nullptr : tree()->canvas_renderer_registry();
    resolve_renderer();
}

void CanvasWidget::on_unmount() {
    registered_ = nullptr;
    registry_ = nullptr;
}

void CanvasWidget::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

nlohmann::json CanvasWidget::inspect() const {
    nlohmann::json result = DataWidget::inspect();
    result["renderer"] = renderer_.get();
    result["renderer_source"] =
        registered_ != nullptr
            ? "registered"
            : (code_paint_ ? "code"
                           : (renderer_.get().empty() ? "none" : "unresolved"));
    result["has_measure_callback"] = active_measure() != nullptr;
    if (registered_ != nullptr) {
        result["renderer_origin"] = registered_->origin;
    }
    if (!resolution_error_.empty()) {
        result["renderer_error"] = resolution_error_;
    }
    const CanvasRendererMetadata* metadata = active_metadata();
    result["accessibility"] = {
        {"role", metadata == nullptr ? "img" : metadata->semantic_role},
        {"name", metadata == nullptr || metadata->accessible_name.empty()
                     ? std::string(id())
                     : metadata->accessible_name},
        {"value", metadata == nullptr ? "" : metadata->accessible_value},
    };
    return result;
}

} // namespace avui::widgets

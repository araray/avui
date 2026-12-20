// Canvas (`canvas`) and its registered renderer surface — file 05 §6.3.1,
// AVUI-WID-026/032/034/035. Declarative instances resolve stable registered
// renderer names; in-code instances may install callbacks directly. Both
// receive only a bounded, local-coordinate Painter and immutable context.
#pragma once

#include <functional>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/widget/presentation.hpp>

namespace avui::widgets {

inline constexpr std::size_t kMaxCanvasRendererName = 128;
inline constexpr std::size_t kMaxCanvasAccessibilityBytes = 4096;
inline constexpr std::size_t kMaxCanvasStyleParts = 64;
inline constexpr std::size_t kMaxCanvasRenderers = 1024;
inline constexpr std::size_t kMaxCanvasOriginBytes = 256;

struct CanvasRenderContext {
    Size size;
    Style style;
    std::map<std::string, Style> part_styles;
    // Snapshot of the widget's bounded numeric input (oldest first).
    std::vector<double> series;
};

using CanvasPaintCallback =
    std::function<void(Painter&, const CanvasRenderContext&)>;
using CanvasMeasureCallback = std::function<Size(Size available)>;

struct CanvasRendererMetadata {
    std::vector<std::string> style_parts;
    std::string semantic_role = "img";
    std::string accessible_name;
    std::string accessible_value;
};

struct CanvasRendererRegistration {
    std::string name;
    CanvasPaintCallback paint;
    CanvasMeasureCallback measure;
    CanvasRendererMetadata metadata;
    std::string origin;
    bool override_existing = false;
};

struct CanvasRendererRegistrationResult {
    bool ok = false;
    std::string diagnostic;
};

class CanvasRendererRegistry {
  public:
    CanvasRendererRegistrationResult add(CanvasRendererRegistration value);
    const CanvasRendererRegistration* lookup(std::string_view name) const;
    std::vector<std::string> names() const;
    std::size_t size() const noexcept { return renderers_.size(); }

  private:
    std::map<std::string, CanvasRendererRegistration> renderers_;
};

class CanvasWidget final : public DataWidget {
  public:
    explicit CanvasWidget(WidgetConfig config);

    Property<std::string>& renderer_property() { return renderer_; }
    const std::string& renderer() const { return renderer_.get(); }
    void set_renderer(std::string name) { renderer_.set(std::move(name)); }

    // In-code-only path. Callbacks are runtime objects, never properties,
    // configuration values, or persistence fields (AVUI-WID-034).
    void set_paint_callback(CanvasPaintCallback paint,
                            CanvasMeasureCallback measure = {},
                            CanvasRendererMetadata metadata = {});
    void clear_paint_callback();

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    void paint_content(Painter& painter) const override;

  private:
    static WidgetConfig canvas_config(WidgetConfig config);
    void resolve_renderer();
    const CanvasRendererMetadata* active_metadata() const;
    const CanvasPaintCallback* active_paint() const;
    const CanvasMeasureCallback* active_measure() const;
    void diagnose(std::string message) const;

    Property<std::string> renderer_;
    Property<nlohmann::json> series_;
    CanvasPaintCallback code_paint_;
    CanvasMeasureCallback code_measure_;
    CanvasRendererMetadata code_metadata_;
    CanvasRendererRegistry* registry_ = nullptr;
    const CanvasRendererRegistration* registered_ = nullptr;
    std::string resolution_error_;
};

} // namespace avui::widgets

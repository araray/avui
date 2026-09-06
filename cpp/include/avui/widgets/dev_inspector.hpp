// Dev-inspector overlay widget (AVUI-OBS-011..014; AVUI-CTL-024).
//
// An ordinary widget rendering the nine-view dev-inspector projection plus
// the session oversight view from an injected, non-owning
// `control::DevInspectorModel`. The widget adds no control-plane authority:
// its view/filter/selection state are ordinary reactive properties settable
// through the closed `property.set` operation, and its full snapshot is
// served through the ordinary `get` on its widget address via `inspect()` —
// the in-app overlay, the semantic tree, and headless envelope reads all
// observe the same data with no privileged introspection channel.

#ifndef AVUI_WIDGETS_DEV_INSPECTOR_HPP_INCLUDED
#define AVUI_WIDGETS_DEV_INSPECTOR_HPP_INCLUDED

#include <avui/control/inspector.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/widget.hpp>

#include <string>

namespace avui::widgets {

class DevInspectorWidget final : public Widget {
public:
  explicit DevInspectorWidget(WidgetConfig config,
                              control::DevInspectorModel *model = nullptr);

  const control::DevInspectorModel *model() const noexcept { return model_; }
  bool set_model(control::DevInspectorModel *model);

  const std::string &view() const noexcept { return view_.get(); }
  const std::string &filter() const noexcept { return filter_.get(); }
  const std::string &selected() const noexcept { return selected_.get(); }
  bool set_view(std::string_view view);
  bool set_filter(std::string_view query);
  bool set_selected(std::string_view identifier);

  // Recompute the bounded snapshot from the model (writer-side). Returns
  // false when no model is wired.
  bool refresh();
  const control::InspectorSnapshot *snapshot() const noexcept {
    return snapshot_.get();
  }

  // Select the widget that would receive events at the given cell
  // (AVUI-OBS-012); false on a miss or without a model.
  bool select_at(const Point &point);

  nlohmann::json inspect() const override;

protected:
  void on_mount() override;
  void on_dispose() override;
  Size on_measure(layout::LayoutContext &ctx, Size available) override;
  void on_paint(Painter &painter) const override;

private:
  control::DevInspectorModel *model_;
  std::unique_ptr<const control::InspectorSnapshot> snapshot_;
  Property<std::string> view_;
  Property<std::string> filter_;
  Property<std::string> selected_;
  std::vector<std::uint64_t> observer_ids_;
};

} // namespace avui::widgets

#endif // AVUI_WIDGETS_DEV_INSPECTOR_HPP_INCLUDED

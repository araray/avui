// Live declarative widget construction — the side-effect-free stage-10
// ConstructionPlan to owned Widget forest seam (AVUI-CFG-027/028,
// AVUI-WID-001/002). This layer invokes registered widget factories and
// applies validated configuration, but does not mount a WidgetTree, start
// providers, acquire a terminal, or enter the runtime loop.
#pragma once

#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/widget/registry.hpp>

namespace avui::data {
class ModelRegistry;
}

namespace avui::config {

class RuntimeConstructionError : public Error {
  public:
    RuntimeConstructionError(std::string widget_id, std::string object_path,
                             std::string detail);

    const std::string& widget_id() const noexcept { return widget_id_; }
    const std::string& object_path() const noexcept { return object_path_; }

  private:
    std::string widget_id_;
    std::string object_path_;
};

struct RuntimeView {
    std::string id;
    std::optional<std::string> focus_entry;
    // Root order is exactly the declaration order from ConstructionPlan.
    std::vector<std::unique_ptr<Widget>> roots;
};

// Owns every unmounted widget produced from one complete plan. Raw lookup
// pointers remain valid while this object owns the roots; moving the forest
// preserves them because the Widget allocations themselves do not move.
class RuntimeWidgetForest {
  public:
    RuntimeWidgetForest() = default;
    RuntimeWidgetForest(RuntimeWidgetForest&&) noexcept = default;
    RuntimeWidgetForest& operator=(RuntimeWidgetForest&&) noexcept = default;
    RuntimeWidgetForest(const RuntimeWidgetForest&) = delete;
    RuntimeWidgetForest& operator=(const RuntimeWidgetForest&) = delete;

    const std::vector<RuntimeView>& views() const noexcept { return views_; }
    std::vector<RuntimeView>& views() noexcept { return views_; }
    Widget* find(std::string_view id) const;
    RuntimeView* find_view(std::string_view id);
    const RuntimeView* find_view(std::string_view id) const;
    std::vector<std::string> widget_ids() const;
    std::size_t widget_count() const noexcept { return widgets_.size(); }

  private:
    friend RuntimeWidgetForest
    instantiate_widget_forest(const ConstructionPlan&, const WidgetRegistry&,
                              struct RuntimeWidgetServices);

    std::vector<RuntimeView> views_;
    std::map<std::string, Widget*> widgets_;
};

struct RuntimeWidgetServices {
    // Optional application-owned model graph. Core ListView/Table factories
    // use it to select their injected-model constructors before any Widget is
    // created. The registry must outlive the resulting forest.
    data::ModelRegistry* models = nullptr;
    // Builder-phase snapshot values keyed by stable widget ID. Values are
    // applied after validated declarative configuration and before the widget
    // is attached to its parent or view root.
    const std::map<std::string, nlohmann::json>* builder_persistence = nullptr;
};

// Invokes only config-aware registered factories. Every non-structural,
// non-extension config member must be consumed by a reactive property or an
// explicitly implemented built-in adapter; unsupported live state is a typed
// construction failure, never a silently ignored default.
RuntimeWidgetForest
instantiate_widget_forest(const ConstructionPlan& plan,
                          const WidgetRegistry& registry,
                          RuntimeWidgetServices services = {});

} // namespace avui::config

// Declarative binding-graph construction — stage-10 binding declarations to
// the live BindingEngine (AVUI-CFG-027/028, AVUI-DAT-032/033/034/037).
#pragma once

#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>

#include <avui/config/runtime.hpp>
#include <avui/core/error.hpp>
#include <avui/data/binding.hpp>

namespace avui::data {
class ProviderManager;
}

namespace avui::config {

class BindingConstructionError : public Error {
  public:
    BindingConstructionError(std::string binding_id, std::string object_path,
                             std::string detail);

    const std::string& binding_id() const noexcept { return binding_id_; }
    const std::string& object_path() const noexcept { return object_path_; }

  private:
    std::string binding_id_;
    std::string object_path_;
};

class RuntimeBindingGraph {
  public:
    RuntimeBindingGraph(const RuntimeBindingGraph&) = delete;
    RuntimeBindingGraph& operator=(const RuntimeBindingGraph&) = delete;

    data::BindingEngine& engine() noexcept { return *engine_; }
    const data::BindingEngine& engine() const noexcept { return *engine_; }
    data::WidgetBindingRegistry& widgets() noexcept { return widgets_; }
    const data::WidgetBindingRegistry& widgets() const noexcept {
        return widgets_;
    }

  private:
    friend std::unique_ptr<RuntimeBindingGraph> instantiate_binding_graph(
        const ConstructionPlan&, Application&, data::ModelRegistry&,
        RuntimeWidgetForest&, data::ProviderManager*,
        std::shared_ptr<const data::TransformRegistry>);

    RuntimeBindingGraph(Application& application, data::ModelRegistry& models,
                        data::ProviderManager* providers,
                        std::shared_ptr<const data::TransformRegistry> transforms);

    // Destruction order is load-bearing: engine detaches observers before the
    // widget adapter registry is destroyed.
    data::WidgetBindingRegistry widgets_;
    std::unique_ptr<data::BindingEngine> engine_;
};

// Registers every config-eligible reactive property in the forest, validates
// exact binding_order coverage, instantiates explicit bindings plus the
// ProgressBar/TextView `model` shorthands, and explicitly queues initial
// model/widget source synchronization. Models and widgets must outlive the
// returned graph.
std::unique_ptr<RuntimeBindingGraph> instantiate_binding_graph(
    const ConstructionPlan& plan, Application& application,
    data::ModelRegistry& models, RuntimeWidgetForest& forest,
    data::ProviderManager* providers = nullptr,
    std::shared_ptr<const data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins());

} // namespace avui::config

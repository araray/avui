// Declarative model-graph construction — stage-10 declarations to the
// application-owned observable ModelRegistry (AVUI-CFG-027/028,
// AVUI-DAT-030/031). No provider is started and no terminal is touched.
#pragma once

#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>

#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/data/models.hpp>
#include <avui/runtime/application.hpp>

namespace avui::config {

class ModelConstructionError : public Error {
  public:
    ModelConstructionError(std::string model_id, std::string object_path,
                           std::string detail);

    const std::string& model_id() const noexcept { return model_id_; }
    const std::string& object_path() const noexcept { return object_path_; }

  private:
    std::string model_id_;
    std::string object_path_;
};

class RuntimeModelGraph {
  public:
    RuntimeModelGraph(const RuntimeModelGraph&) = delete;
    RuntimeModelGraph& operator=(const RuntimeModelGraph&) = delete;

    data::ModelRegistry& registry() noexcept { return registry_; }
    const data::ModelRegistry& registry() const noexcept { return registry_; }
    data::Model* find(std::string_view id) const { return registry_.lookup(id); }

  private:
    friend std::unique_ptr<RuntimeModelGraph>
    instantiate_model_graph(const ConstructionPlan&, Application&);
    explicit RuntimeModelGraph(Application& application)
        : registry_(application) {}

    data::ModelRegistry registry_;
};

// Constructs models in the plan's dependency order, applies declared initial
// values, and resolves selection/validation hosts only against models already
// owned by this graph. Every applicable declaration field is consumed;
// inapplicable fields are typed failures rather than ignored configuration.
std::unique_ptr<RuntimeModelGraph>
instantiate_model_graph(const ConstructionPlan& plan,
                        Application& application);

} // namespace avui::config

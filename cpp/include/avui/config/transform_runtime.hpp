// Declarative named transforms — stage-10 declarations compiled once into
// the application's trusted TransformRegistry (AVUI-CFG-027/028,
// AVUI-DAT-035/036).
#pragma once

#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/data/transforms.hpp>

namespace avui::config {

class TransformConstructionError : public Error {
  public:
    TransformConstructionError(std::string transform_id,
                               std::string object_path, std::string detail);

    const std::string& transform_id() const noexcept { return transform_id_; }
    const std::string& object_path() const noexcept { return object_path_; }

  private:
    std::string transform_id_;
    std::string object_path_;
};

class RuntimeTransformGraph {
  public:
    RuntimeTransformGraph(const RuntimeTransformGraph&) = delete;
    RuntimeTransformGraph& operator=(const RuntimeTransformGraph&) = delete;

    std::shared_ptr<data::TransformRegistry> registry() noexcept {
        return registry_;
    }
    std::shared_ptr<const data::TransformRegistry> registry() const noexcept {
        return registry_;
    }
    const std::vector<std::string>& transform_order() const noexcept {
        return transform_order_;
    }

  private:
    friend std::unique_ptr<RuntimeTransformGraph>
    instantiate_transform_graph(const ConstructionPlan&);

    RuntimeTransformGraph()
        : registry_(data::TransformRegistry::with_builtins()) {}

    std::shared_ptr<data::TransformRegistry> registry_;
    std::vector<std::string> transform_order_;
};

// Compiles every declared restricted expression once and registers it under
// its declaration name. Construction is deterministic and side-effect-free;
// built-in transform names cannot be shadowed.
std::unique_ptr<RuntimeTransformGraph>
instantiate_transform_graph(const ConstructionPlan& plan);

} // namespace avui::config

// Declarative named-transform construction (AVUI-CFG-027/028,
// AVUI-DAT-035/036).
#include <avui/config/transform_runtime.hpp>

#include <utility>

namespace avui::config {
namespace {

std::string error_message(std::string_view transform_id,
                          std::string_view object_path,
                          std::string_view detail) {
    std::string message = "config.transform-construction";
    if (!transform_id.empty()) {
        message += ": transform '" + std::string(transform_id) + "'";
    }
    if (!object_path.empty()) {
        message += " at " + std::string(object_path);
    }
    return message + ": " + std::string(detail);
}

[[noreturn]] void fail(std::string_view transform_id,
                       std::string_view object_path, std::string detail) {
    throw TransformConstructionError(std::string(transform_id),
                                     std::string(object_path),
                                     std::move(detail));
}

} // namespace

TransformConstructionError::TransformConstructionError(
    std::string transform_id, std::string object_path, std::string detail)
    : Error(
          error_message(transform_id, object_path, std::move(detail)), [&] {
        Error::Options options;
        options.code = "config.error";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      transform_id_(std::move(transform_id)),
      object_path_(std::move(object_path)) {}

std::unique_ptr<RuntimeTransformGraph>
instantiate_transform_graph(const ConstructionPlan& plan) {
    if (!plan.value.is_object()) {
        fail({}, {}, "construction plan must be an object");
    }
    const auto declarations = plan.value.find("declarations");
    if (declarations == plan.value.end() || !declarations->is_object()) {
        fail({}, "/declarations", "plan declarations must be an object");
    }
    const auto transforms = declarations->find("transforms");
    if (transforms == declarations->end() || !transforms->is_object()) {
        fail({}, "/declarations/transforms",
             "plan transform declarations must be an object");
    }

    auto graph = std::unique_ptr<RuntimeTransformGraph>(
        new RuntimeTransformGraph());
    graph->transform_order_.reserve(transforms->size());
    for (auto declaration = transforms->begin();
         declaration != transforms->end(); ++declaration) {
        const std::string id = declaration.key();
        const std::string path = "/declarations/transforms/" + id;
        if (!declaration->is_string() || declaration->empty()) {
            fail(id, path,
                 "transform declaration must be a non-empty expression string");
        }
        if (graph->registry_->contains(id)) {
            fail(id, path, "declaration cannot shadow a built-in transform");
        }

        auto expression = std::make_shared<data::TransformExpression>();
        data::TransformCompileError error;
        if (!data::compile_transform(declaration->get<std::string>(),
                                     *expression, error)) {
            fail(id, path,
                 "expression failed at byte " +
                     std::to_string(error.position) + ": " + error.message);
        }
        try {
            graph->registry_->add(
                id,
                [expression = std::move(expression)](
                    const nlohmann::json& input, const nlohmann::json&) {
                    return expression->eval(input);
                },
                "declarative restricted expression");
        } catch (const std::exception& failure) {
            fail(id, path, failure.what());
        }
        graph->transform_order_.push_back(id);
    }
    return graph;
}

} // namespace avui::config

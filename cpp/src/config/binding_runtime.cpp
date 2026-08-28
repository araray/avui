// Declarative binding-graph construction (AVUI-CFG-027/028,
// AVUI-DAT-032/033/034/037).
#include <avui/config/binding_runtime.hpp>

#include <map>
#include <set>
#include <utility>

#include <avui/data/manager.hpp>

namespace avui::config {
namespace {

using json = nlohmann::json;

std::string error_message(std::string_view binding_id,
                          std::string_view object_path,
                          std::string_view detail) {
    std::string message = "config.binding-construction";
    if (!binding_id.empty()) {
        message += ": binding '" + std::string(binding_id) + "'";
    }
    if (!object_path.empty()) {
        message += " at " + std::string(object_path);
    }
    return message + ": " + std::string(detail);
}

[[noreturn]] void fail(std::string_view binding_id,
                       std::string_view object_path, std::string detail) {
    throw BindingConstructionError(std::string(binding_id),
                                   std::string(object_path),
                                   std::move(detail));
}

} // namespace

BindingConstructionError::BindingConstructionError(std::string binding_id,
                                                   std::string object_path,
                                                   std::string detail)
    : std::runtime_error(
          error_message(binding_id, object_path, std::move(detail))),
      binding_id_(std::move(binding_id)),
      object_path_(std::move(object_path)) {}

RuntimeBindingGraph::RuntimeBindingGraph(Application& application,
                                         data::ModelRegistry& models,
                                         data::ProviderManager* providers) {
    data::BindingContext context;
    context.providers = providers;
    context.models = &models;
    context.widgets = &widgets_;
    engine_ =
        std::make_unique<data::BindingEngine>(application, std::move(context));
}

std::unique_ptr<RuntimeBindingGraph> instantiate_binding_graph(
    const ConstructionPlan& plan, Application& application,
    data::ModelRegistry& models, RuntimeWidgetForest& forest,
    data::ProviderManager* providers) {
    if (!plan.value.is_object()) {
        fail({}, {}, "construction plan must be an object");
    }
    const auto declarations = plan.value.find("declarations");
    if (declarations == plan.value.end() || !declarations->is_object()) {
        fail({}, "/declarations", "plan declarations must be an object");
    }
    const auto bindings = declarations->find("bindings");
    if (bindings == declarations->end() || !bindings->is_array()) {
        fail({}, "/declarations/bindings",
             "plan binding declarations must be an array");
    }
    const auto order = plan.value.find("binding_order");
    if (order == plan.value.end() || !order->is_array()) {
        fail({}, "/binding_order", "plan binding order must be an array");
    }

    auto graph = std::unique_ptr<RuntimeBindingGraph>(
        new RuntimeBindingGraph(application, models, providers));
    for (const std::string& id : forest.widget_ids()) {
        Widget* widget = forest.find(id);
        if (widget == nullptr) {
            fail({}, "/widgets", "forest lookup lost widget '" + id + "'");
        }
        graph->widgets().register_widget(id, widget);
        for (const std::string& property_name :
             widget->properties().property_names()) {
            PropertyBase* property =
                widget->properties().find(property_name);
            if (property != nullptr && property->config_eligible()) {
                graph->widgets().expose(
                    id, property_name,
                    data::make_property_adapter(*property));
            }
        }
    }

    struct PlannedBinding {
        const json* value = nullptr;
        std::size_t index = 0;
    };
    std::map<std::string, PlannedBinding> by_id;
    for (std::size_t index = 0; index < bindings->size(); ++index) {
        const json& declaration = (*bindings)[index];
        const std::string path =
            "/declarations/bindings/" + std::to_string(index);
        if (!declaration.is_object()) {
            fail({}, path, "binding declaration must be an object");
        }
        const auto id = declaration.find("id");
        if (id == declaration.end() || !id->is_string() || id->empty()) {
            fail({}, path + "/id", "binding id must be a non-empty string");
        }
        const std::string name = id->get<std::string>();
        if (!by_id.emplace(name, PlannedBinding{&declaration, index}).second) {
            fail(name, path, "duplicate binding declaration id");
        }
    }

    std::set<std::string> constructed;
    std::vector<data::Binding*> live_order;
    live_order.reserve(order->size());
    for (std::size_t index = 0; index < order->size(); ++index) {
        const std::string order_path =
            "/binding_order/" + std::to_string(index);
        if (!(*order)[index].is_string()) {
            fail({}, order_path, "binding order entry must be a string");
        }
        const std::string id = (*order)[index].get<std::string>();
        const auto planned = by_id.find(id);
        if (planned == by_id.end()) {
            fail(id, order_path, "binding order names no declaration");
        }
        if (!constructed.insert(id).second) {
            fail(id, order_path, "duplicate binding order entry");
        }
        const std::string declaration_path =
            "/declarations/bindings/" +
            std::to_string(planned->second.index);
        try {
            data::BindingDeclaration declaration =
                data::BindingDeclaration::from_json(*planned->second.value);
            live_order.push_back(&graph->engine().add(std::move(declaration)));
        } catch (const std::exception& error) {
            fail(id, declaration_path, error.what());
        }
    }
    if (constructed.size() != by_id.size()) {
        for (const auto& [id, planned] : by_id) {
            if (constructed.count(id) == 0) {
                fail(id,
                     "/declarations/bindings/" +
                         std::to_string(planned.index),
                     "binding declaration is absent from binding_order");
            }
        }
    }
    for (data::Binding* binding : live_order) {
        binding->synchronize();
    }
    return graph;
}

} // namespace avui::config

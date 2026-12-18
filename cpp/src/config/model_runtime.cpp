// Declarative model-graph construction (AVUI-CFG-027/028, AVUI-DAT-030).
#include <avui/config/model_runtime.hpp>

#include <cmath>
#include <cstdint>
#include <limits>
#include <map>
#include <set>
#include <utility>
#include <vector>

#include <avui/layout/units.hpp>

namespace avui::config {
namespace {

using json = nlohmann::json;
inline constexpr std::size_t kMaxInitialRecords = 1'000'000;

std::string error_message(std::string_view model_id,
                          std::string_view object_path,
                          std::string_view detail) {
    std::string message = "config.model-construction";
    if (!model_id.empty()) {
        message += ": model '" + std::string(model_id) + "'";
    }
    if (!object_path.empty()) {
        message += " at " + std::string(object_path);
    }
    return message + ": " + std::string(detail);
}

[[noreturn]] void fail(std::string_view model_id,
                       std::string_view object_path, std::string detail) {
    throw ModelConstructionError(std::string(model_id),
                                 std::string(object_path), std::move(detail));
}

std::string pointer_segment(std::string_view value) {
    std::string result;
    result.reserve(value.size());
    for (const char byte : value) {
        if (byte == '~') {
            result += "~0";
        } else if (byte == '/') {
            result += "~1";
        } else {
            result.push_back(byte);
        }
    }
    return result;
}

std::string child_path(std::string_view path, std::string_view member) {
    return std::string(path) + "/" + pointer_segment(member);
}

std::string required_string(const json& declaration, std::string_view member,
                            std::string_view model_id,
                            std::string_view object_path) {
    const auto found = declaration.find(std::string(member));
    if (found == declaration.end() || !found->is_string() || found->empty()) {
        fail(model_id, child_path(object_path, member),
             "expected a non-empty string");
    }
    return found->get<std::string>();
}

json initial_values(const json& declaration, json fallback,
                    std::string_view model_id, std::string_view object_path) {
    const auto values = declaration.find("values");
    if (values == declaration.end()) {
        return fallback;
    }
    if (values->is_array() && values->size() > kMaxInitialRecords) {
        fail(model_id, child_path(object_path, "values"),
             "initial record count exceeds 1000000");
    }
    return *values;
}

void reject_inapplicable(const json& declaration,
                         const std::set<std::string>& allowed,
                         std::string_view model_id,
                         std::string_view object_path) {
    for (auto member = declaration.begin(); member != declaration.end();
         ++member) {
        if (allowed.count(member.key()) == 0 &&
            member.key().rfind("x-", 0) != 0) {
            fail(model_id, child_path(object_path, member.key()),
                 "field is not applicable to this model type");
        }
    }
}

json scalar_default(std::string_view type) {
    if (type == "string") {
        return "";
    }
    if (type == "int") {
        return 0;
    }
    if (type == "float" || type == "number") {
        return 0.0;
    }
    if (type == "bool") {
        return false;
    }
    if (type == "object") {
        return json::object();
    }
    if (type == "array") {
        return json::array();
    }
    if (type == "null" || type == "any") {
        return nullptr;
    }
    return nullptr;
}

struct BufferConfig {
    std::size_t capacity = data::RecordBuffer::kDefaultCapacity;
    data::EvictionPolicy eviction = data::EvictionPolicy::DropOldest;
};

BufferConfig buffer_config(const json& declaration, std::string_view model_id,
                           std::string_view object_path) {
    BufferConfig result;
    const auto buffer = declaration.find("buffer");
    if (buffer == declaration.end()) {
        return result;
    }
    if (!buffer->is_object()) {
        fail(model_id, child_path(object_path, "buffer"),
             "buffer must be an object");
    }
    for (auto member = buffer->begin(); member != buffer->end(); ++member) {
        if (member.key() != "capacity" && member.key() != "eviction" &&
            member.key().rfind("x-", 0) != 0) {
            fail(model_id,
                 child_path(child_path(object_path, "buffer"), member.key()),
                 "unknown buffer field");
        }
    }
    const auto capacity = buffer->find("capacity");
    if (capacity != buffer->end()) {
        if (!capacity->is_number_unsigned() &&
            !capacity->is_number_integer()) {
            fail(model_id, child_path(child_path(object_path, "buffer"),
                                      "capacity"),
                 "capacity must be an integer");
        }
        std::uint64_t value = 0;
        try {
            value = capacity->get<std::uint64_t>();
        } catch (const json::exception& error) {
            fail(model_id, child_path(child_path(object_path, "buffer"),
                                      "capacity"),
                 error.what());
        }
        if (value == 0 || value > kMaxInitialRecords) {
            fail(model_id, child_path(child_path(object_path, "buffer"),
                                      "capacity"),
                 "capacity must be in [1,1000000]");
        }
        result.capacity = static_cast<std::size_t>(value);
    }
    const auto eviction = buffer->find("eviction");
    if (eviction != buffer->end()) {
        if (!eviction->is_string() ||
            !data::eviction_policy_from_string(eviction->get<std::string>(),
                                               result.eviction)) {
            fail(model_id, child_path(child_path(object_path, "buffer"),
                                      "eviction"),
                 "unknown eviction policy");
        }
    }
    return result;
}

layout::Length column_width(const json& value, std::string_view model_id,
                            std::string_view object_path) {
    try {
        if (value.is_number_integer()) {
            return layout::Length::cells(value.get<std::int32_t>());
        }
        if (value.is_number_float()) {
            const double number = value.get<double>();
            if (!std::isfinite(number) || number < 0.0 ||
                std::floor(number) != number ||
                number > layout::kMaxCellsValue) {
                fail(model_id, object_path,
                     "numeric column width must be a non-negative integer");
            }
            return layout::Length::cells(static_cast<std::int32_t>(number));
        }
        return layout::length_from_json(value);
    } catch (const ModelConstructionError&) {
        throw;
    } catch (const std::exception& error) {
        fail(model_id, object_path, error.what());
    }
}

std::vector<data::ColumnMeta>
table_columns(const json& declaration, std::string_view model_id,
              std::string_view object_path) {
    const auto columns = declaration.find("columns");
    if (columns == declaration.end() || !columns->is_array() ||
        columns->empty()) {
        fail(model_id, child_path(object_path, "columns"),
             "table models require at least one column");
    }
    if (columns->size() > 256) {
        fail(model_id, child_path(object_path, "columns"),
             "table models support at most 256 columns");
    }
    std::set<std::string> keys;
    std::vector<data::ColumnMeta> result;
    result.reserve(columns->size());
    for (std::size_t index = 0; index < columns->size(); ++index) {
        const json& value = (*columns)[index];
        const std::string path = child_path(object_path, "columns") + "/" +
                                 std::to_string(index);
        if (!value.is_object()) {
            fail(model_id, path, "column must be an object");
        }
        static const std::set<std::string> allowed = {
            "filterable", "hidden", "key", "name", "sortable", "type",
            "width"};
        reject_inapplicable(value, allowed, model_id, path);
        data::ColumnMeta column;
        column.name = required_string(value, "key", model_id, path);
        if (!keys.insert(column.name).second) {
            fail(model_id, child_path(path, "key"),
                 "column keys must be unique");
        }
        column.header = value.value("name", "");
        column.type = value.value("type", "any");
        if (!data::json_type_matches(scalar_default(column.type),
                                    column.type)) {
            fail(model_id, child_path(path, "type"),
                 "unknown model value type '" + column.type + "'");
        }
        column.sortable = value.value("sortable", true);
        column.filterable = value.value("filterable", true);
        column.hidden = value.value("hidden", false);
        const auto width = value.find("width");
        if (width != value.end()) {
            column.width_policy = layout::to_string(
                column_width(*width, model_id, child_path(path, "width")));
        }
        result.push_back(std::move(column));
    }
    return result;
}

data::Model& required_host(RuntimeModelGraph& graph, const json& declaration,
                           std::string_view model_id,
                           std::string_view object_path) {
    const std::string reference =
        required_string(declaration, "host", model_id, object_path);
    for (const std::string& candidate : graph.registry().model_ids()) {
        if (reference == "model:" + candidate) {
            return *graph.find(candidate);
        }
    }
    fail(model_id, child_path(object_path, "host"),
         "host must be an already constructed whole-model reference");
}

std::unique_ptr<data::Model>
make_scalar(const json& declaration, std::string_view model_id,
            std::string_view object_path) {
    reject_inapplicable(declaration, {"type", "value", "value_type"}, model_id,
                        object_path);
    const std::string value_type = declaration.value("value_type", "any");
    json value = declaration.contains("value") ? declaration.at("value")
                                                : scalar_default(value_type);
    return std::make_unique<data::ScalarModel>(std::string(model_id),
                                                value_type, std::move(value));
}

std::unique_ptr<data::Model>
make_object(const json& declaration, std::string_view model_id,
            std::string_view object_path) {
    reject_inapplicable(declaration, {"type", "values"}, model_id,
                        object_path);
    json values = initial_values(declaration, json::object(), model_id,
                                 object_path);
    return std::make_unique<data::ObjectModel>(std::string(model_id),
                                                std::move(values));
}

std::unique_ptr<data::Model>
make_keyed_list(const json& declaration, std::string_view model_id,
                std::string_view object_path) {
    reject_inapplicable(declaration, {"buffer", "key", "type", "values"},
                        model_id, object_path);
    const std::string key =
        required_string(declaration, "key", model_id, object_path);
    const BufferConfig buffer =
        buffer_config(declaration, model_id, object_path);
    json values = initial_values(declaration, json::array(), model_id,
                                 object_path);
    if (!values.is_array()) {
        fail(model_id, child_path(object_path, "values"),
             "keyed-list values must be an array");
    }
    if ((buffer.eviction == data::EvictionPolicy::Block ||
         buffer.eviction == data::EvictionPolicy::DropNewest) &&
        values.size() > buffer.capacity) {
        fail(model_id, child_path(object_path, "values"),
             "initial values exceed a non-evicting buffer capacity");
    }
    auto model = std::make_unique<data::KeyedListModel>(
        std::string(model_id), key, buffer.capacity, buffer.eviction);
    const data::MergeOutcome merged =
        model->apply_merge(values, data::MergePolicy::Replace);
    if (!merged.ok() || merged.malformed != 0) {
        fail(model_id, child_path(object_path, "values"),
             !merged.error.empty() ? merged.error
                                   : "initial records contain unusable keys");
    }
    return model;
}

std::unique_ptr<data::Model>
make_selection(RuntimeModelGraph& graph, const json& declaration,
               std::string_view model_id, std::string_view object_path) {
    reject_inapplicable(declaration, {"host", "keys", "type"}, model_id,
                        object_path);
    data::Model& host =
        required_host(graph, declaration, model_id, object_path);
    auto* keys = dynamic_cast<data::KeySource*>(&host);
    if (keys == nullptr) {
        fail(model_id, child_path(object_path, "host"),
             "selection host does not expose stable keys");
    }
    auto model = std::make_unique<data::SelectionModel>(
        std::string(model_id), host, *keys);
    const auto initial = declaration.find("keys");
    if (initial != declaration.end()) {
        if (!initial->is_array()) {
            fail(model_id, child_path(object_path, "keys"),
                 "selection keys must be an array");
        }
        for (std::size_t index = 0; index < initial->size(); ++index) {
            if (!model->select((*initial)[index])) {
                fail(model_id, child_path(object_path, "keys") + "/" +
                                   std::to_string(index),
                     "initial selection key is absent, duplicate, or exceeds "
                     "the selection bound");
            }
        }
    }
    return model;
}

std::unique_ptr<data::Model>
make_tree(const json& declaration, std::string_view model_id,
          std::string_view object_path) {
    reject_inapplicable(
        declaration, {"node_key", "parent_key", "type", "values"}, model_id,
        object_path);
    const std::string node_key =
        required_string(declaration, "node_key", model_id, object_path);
    const std::string parent_key = declaration.value("parent_key", "parent");
    json values = initial_values(declaration, json::array(), model_id,
                                 object_path);
    if (!values.is_array()) {
        fail(model_id, child_path(object_path, "values"),
             "tree values must be an array");
    }
    auto model =
        std::make_unique<data::TreeModel>(std::string(model_id), node_key);
    std::vector<std::size_t> pending;
    pending.reserve(values.size());
    for (std::size_t index = 0; index < values.size(); ++index) {
        pending.push_back(index);
    }
    while (!pending.empty()) {
        bool progressed = false;
        for (auto current = pending.begin(); current != pending.end();) {
            const json& node = values[*current];
            if (!node.is_object()) {
                fail(model_id, child_path(object_path, "values") + "/" +
                                   std::to_string(*current),
                     "tree node must be an object");
            }
            const json parent = node.value(parent_key, json());
            if (!parent.is_null() && !model->contains(parent)) {
                ++current;
                continue;
            }
            std::string error;
            if (!model->add_node(node, parent, error)) {
                fail(model_id, child_path(object_path, "values") + "/" +
                                   std::to_string(*current),
                     error);
            }
            current = pending.erase(current);
            progressed = true;
        }
        if (!progressed) {
            fail(model_id, child_path(object_path, "values") + "/" +
                               std::to_string(pending.front()),
                 "tree parent is missing or initial parentage is cyclic");
        }
    }
    return model;
}

std::unique_ptr<data::Model>
make_table(const json& declaration, std::string_view model_id,
           std::string_view object_path) {
    reject_inapplicable(
        declaration, {"buffer", "columns", "key", "type", "values"},
        model_id, object_path);
    const std::string key =
        required_string(declaration, "key", model_id, object_path);
    std::vector<data::ColumnMeta> columns =
        table_columns(declaration, model_id, object_path);
    const BufferConfig buffer =
        buffer_config(declaration, model_id, object_path);
    json values = initial_values(declaration, json::array(), model_id,
                                 object_path);
    if (!values.is_array()) {
        fail(model_id, child_path(object_path, "values"),
             "table values must be an array");
    }
    if ((buffer.eviction == data::EvictionPolicy::Block ||
         buffer.eviction == data::EvictionPolicy::DropNewest) &&
        values.size() > buffer.capacity) {
        fail(model_id, child_path(object_path, "values"),
             "initial values exceed a non-evicting buffer capacity");
    }
    auto model = std::make_unique<data::TableModel>(
        std::string(model_id), key, std::move(columns), buffer.capacity,
        buffer.eviction);
    const data::MergeOutcome merged =
        model->apply_merge(values, data::MergePolicy::Upsert);
    if (!merged.ok() || merged.malformed != 0) {
        fail(model_id, child_path(object_path, "values"),
             !merged.error.empty() ? merged.error
                                   : "initial rows contain unusable keys");
    }
    return model;
}

std::unique_ptr<data::Model>
make_validation(RuntimeModelGraph& graph, const json& declaration,
                std::string_view model_id, std::string_view object_path) {
    reject_inapplicable(declaration, {"host", "type"}, model_id, object_path);
    data::Model& host =
        required_host(graph, declaration, model_id, object_path);
    auto* object = dynamic_cast<data::ObjectModel*>(&host);
    if (object == nullptr) {
        fail(model_id, child_path(object_path, "host"),
             "validation host must be an object model");
    }
    return std::make_unique<data::ValidationModel>(std::string(model_id),
                                                   *object);
}

std::unique_ptr<data::Model>
make_stream(const json& declaration, std::string_view model_id,
            std::string_view object_path) {
    reject_inapplicable(declaration, {"buffer", "key", "type", "values"},
                        model_id, object_path);
    const std::string key = declaration.value("key", "");
    const BufferConfig buffer =
        buffer_config(declaration, model_id, object_path);
    json values = initial_values(declaration, json::array(), model_id,
                                 object_path);
    if (!values.is_array()) {
        fail(model_id, child_path(object_path, "values"),
             "stream values must be an array");
    }
    if ((buffer.eviction == data::EvictionPolicy::Block ||
         buffer.eviction == data::EvictionPolicy::DropNewest) &&
        values.size() > buffer.capacity) {
        fail(model_id, child_path(object_path, "values"),
             "initial values exceed a non-evicting buffer capacity");
    }
    auto model = std::make_unique<data::StreamModel>(
        std::string(model_id), key, buffer.capacity, buffer.eviction);
    for (std::size_t index = 0; index < values.size(); ++index) {
        const data::IngestResult result = model->append(values[index]);
        if (result == data::IngestResult::RefusedFull ||
            result == data::IngestResult::WouldBlock) {
            fail(model_id, child_path(object_path, "values") + "/" +
                               std::to_string(index),
                 "initial stream record was not retained");
        }
    }
    return model;
}

std::unique_ptr<data::Model>
make_model(RuntimeModelGraph& graph, const json& declaration,
           std::string_view model_id, std::string_view object_path) {
    if (!declaration.is_object()) {
        fail(model_id, object_path, "model declaration must be an object");
    }
    const std::string type =
        required_string(declaration, "type", model_id, object_path);
    try {
        if (type == "scalar") {
            return make_scalar(declaration, model_id, object_path);
        }
        if (type == "object") {
            return make_object(declaration, model_id, object_path);
        }
        if (type == "keyed-list") {
            return make_keyed_list(declaration, model_id, object_path);
        }
        if (type == "selection") {
            return make_selection(graph, declaration, model_id, object_path);
        }
        if (type == "tree") {
            return make_tree(declaration, model_id, object_path);
        }
        if (type == "table") {
            return make_table(declaration, model_id, object_path);
        }
        if (type == "validation") {
            return make_validation(graph, declaration, model_id, object_path);
        }
        if (type == "stream") {
            return make_stream(declaration, model_id, object_path);
        }
        fail(model_id, child_path(object_path, "type"),
             "unknown model type '" + type + "'");
    } catch (const ModelConstructionError&) {
        throw;
    } catch (const std::exception& error) {
        fail(model_id, object_path, error.what());
    }
}

} // namespace

ModelConstructionError::ModelConstructionError(std::string model_id,
                                               std::string object_path,
                                               std::string detail)
    : Error(
          error_message(model_id, object_path, std::move(detail)), [&] {
        Error::Options options;
        options.code = "config.error";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      model_id_(std::move(model_id)), object_path_(std::move(object_path)) {}

std::unique_ptr<RuntimeModelGraph>
instantiate_model_graph(const ConstructionPlan& plan,
                        Application& application) {
    if (!plan.value.is_object()) {
        fail({}, {}, "construction plan must be an object");
    }
    const auto declarations = plan.value.find("declarations");
    if (declarations == plan.value.end() || !declarations->is_object()) {
        fail({}, "/declarations", "plan declarations must be an object");
    }
    const auto models = declarations->find("models");
    if (models == declarations->end() || !models->is_object()) {
        fail({}, "/declarations/models",
             "plan model declarations must be an object");
    }
    const auto order = plan.value.find("model_order");
    if (order == plan.value.end() || !order->is_array()) {
        fail({}, "/model_order", "plan model order must be an array");
    }

    auto graph = std::unique_ptr<RuntimeModelGraph>(
        new RuntimeModelGraph(application));
    std::set<std::string> constructed;
    for (std::size_t index = 0; index < order->size(); ++index) {
        if (!(*order)[index].is_string()) {
            fail({}, "/model_order/" + std::to_string(index),
                 "model order entry must be a string");
        }
        const std::string id = (*order)[index].get<std::string>();
        const std::string path =
            "/declarations/models/" + pointer_segment(id);
        const auto declaration = models->find(id);
        if (declaration == models->end()) {
            fail(id, path, "model order names no declaration");
        }
        if (!constructed.insert(id).second) {
            fail(id, "/model_order/" + std::to_string(index),
                 "duplicate model order entry");
        }
        std::unique_ptr<data::Model> model =
            make_model(*graph, *declaration, id, path);
        try {
            graph->registry().add(std::move(model));
        } catch (const std::exception& error) {
            fail(id, path, error.what());
        }
    }
    if (constructed.size() != models->size()) {
        for (auto model = models->begin(); model != models->end(); ++model) {
            if (constructed.count(model.key()) == 0) {
                fail(model.key(),
                     "/declarations/models/" + pointer_segment(model.key()),
                     "model declaration is absent from model_order");
            }
        }
    }
    return graph;
}

} // namespace avui::config

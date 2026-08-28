// Declarative binding-graph construction (AVUI-CFG-027/028,
// AVUI-DAT-032/033/034/037).
#include <avui/config/binding_runtime.hpp>

#include <map>
#include <set>
#include <stdexcept>
#include <utility>
#include <vector>

#include <avui/data/manager.hpp>
#include <avui/layout/units.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/table.hpp>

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

data::PropertyAdapter write_adapter(
    std::string type, std::function<json()> current,
    std::function<void(const json&)> assign) {
    data::PropertyAdapter adapter;
    adapter.type = std::move(type);
    adapter.current = std::move(current);
    adapter.assign = [assign = std::move(assign)](const json& value,
                                                  std::string& error) {
        try {
            assign(value);
            return true;
        } catch (const std::exception& failure) {
            error = failure.what();
            return false;
        }
    };
    return adapter;
}

std::int32_t binding_int32(const json& value, std::string_view name) {
    if (!value.is_number_integer() && !value.is_number_unsigned()) {
        throw data::BindingError(std::string(name) +
                                 ": expected an integer");
    }
    try {
        return value.get<std::int32_t>();
    } catch (const json::exception& error) {
        throw data::BindingError(std::string(name) + ": " + error.what());
    }
}

bool binding_bool(const json& value, std::string_view name) {
    if (!value.is_boolean()) {
        throw data::BindingError(std::string(name) +
                                 ": expected a boolean");
    }
    return value.get<bool>();
}

std::string binding_string(const json& value, std::string_view name) {
    if (!value.is_string()) {
        throw data::BindingError(std::string(name) + ": expected a string");
    }
    return value.get<std::string>();
}

std::vector<layout::Length> binding_lengths(const json& value,
                                            std::string_view name) {
    if (!value.is_array()) {
        throw data::BindingError(std::string(name) + ": expected an array");
    }
    std::vector<layout::Length> result;
    result.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        try {
            result.push_back(layout::length_from_json(value[index]));
        } catch (const std::exception& error) {
            throw data::BindingError(std::string(name) + "/" +
                                     std::to_string(index) + ": " +
                                     error.what());
        }
    }
    return result;
}

json lengths_json(const std::vector<layout::Length>& values) {
    json result = json::array();
    for (const layout::Length& value : values) {
        result.push_back(layout::to_json(value));
    }
    return result;
}

widgets::TableColumnSpec binding_table_column(const json& value,
                                              std::size_t index) {
    const std::string prefix = "table.columns/" + std::to_string(index);
    if (!value.is_object()) {
        throw data::BindingError(prefix + ": expected an object");
    }
    static const std::set<std::string> members = {
        "cell_renderer", "filterable", "header",     "hidden",
        "key",           "max_width",  "min_width", "missing_text",
        "sortable",      "type",       "width"};
    for (auto member = value.begin(); member != value.end(); ++member) {
        if (members.count(member.key()) == 0) {
            throw data::BindingError(prefix + ": unknown member '" +
                                     member.key() + "'");
        }
    }
    const auto key = value.find("key");
    if (key == value.end()) {
        throw data::BindingError(prefix + ": key is required");
    }
    widgets::TableColumnSpec column;
    column.key = binding_string(*key, prefix + ".key");
    if (value.contains("header")) {
        column.header = binding_string(value.at("header"), prefix + ".header");
    }
    if (value.contains("type")) {
        column.type = binding_string(value.at("type"), prefix + ".type");
    }
    if (value.contains("width")) {
        try {
            column.width = layout::length_from_json(value.at("width"));
        } catch (const std::exception& error) {
            throw data::BindingError(prefix + ".width: " + error.what());
        }
    }
    if (value.contains("min_width")) {
        column.min_width =
            binding_int32(value.at("min_width"), prefix + ".min_width");
    }
    if (value.contains("max_width")) {
        column.max_width =
            binding_int32(value.at("max_width"), prefix + ".max_width");
    }
    if (value.contains("hidden")) {
        column.hidden =
            binding_bool(value.at("hidden"), prefix + ".hidden");
    }
    if (value.contains("sortable")) {
        column.sortable =
            binding_bool(value.at("sortable"), prefix + ".sortable");
    }
    if (value.contains("filterable")) {
        column.filterable =
            binding_bool(value.at("filterable"), prefix + ".filterable");
    }
    if (value.contains("missing_text")) {
        column.missing_text = binding_string(value.at("missing_text"),
                                             prefix + ".missing_text");
    }
    if (value.contains("cell_renderer")) {
        column.cell_renderer = binding_string(value.at("cell_renderer"),
                                              prefix + ".cell_renderer");
    }
    return column;
}

std::vector<widgets::TableColumnSpec>
binding_table_columns(const json& value, widgets::Table& table) {
    if (!value.is_array()) {
        throw data::BindingError("table.columns: expected an array");
    }
    std::vector<widgets::TableColumnSpec> columns;
    if (value.empty()) {
        columns.reserve(table.model().columns().size());
        for (const data::ColumnMeta& meta : table.model().columns()) {
            widgets::TableColumnSpec column;
            column.key = meta.name;
            column.header = meta.header.empty() ? meta.name : meta.header;
            column.type = meta.type;
            column.sortable = meta.sortable;
            column.filterable = meta.filterable;
            column.hidden = meta.hidden;
            try {
                column.width = layout::parse_length(meta.width_policy);
            } catch (const layout::UnitError&) {
                column.width = layout::Length::auto_();
            }
            columns.push_back(std::move(column));
        }
        return columns;
    }
    columns.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        columns.push_back(binding_table_column(value[index], index));
    }
    return columns;
}

json table_columns_json(const widgets::Table& table) {
    json result = json::array();
    for (const widgets::TableColumnSpec& column : table.columns()) {
        result.push_back({{"key", column.key},
                          {"header", column.header},
                          {"type", column.type},
                          {"width", layout::to_json(column.width)},
                          {"min_width", column.min_width},
                          {"max_width", column.max_width},
                          {"hidden", column.hidden},
                          {"sortable", column.sortable},
                          {"filterable", column.filterable},
                          {"missing_text", column.missing_text},
                          {"cell_renderer", column.cell_renderer}});
    }
    return result;
}

std::vector<widgets::TableSortDescriptor>
binding_table_sort(const json& value) {
    if (!value.is_array()) {
        throw data::BindingError("table.sort: expected an array");
    }
    std::vector<widgets::TableSortDescriptor> result;
    result.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        const json& item = value[index];
        const std::string prefix = "table.sort/" + std::to_string(index);
        if (!item.is_object()) {
            throw data::BindingError(prefix + ": expected an object");
        }
        static const std::set<std::string> members = {"column", "direction",
                                                       "nulls"};
        for (auto member = item.begin(); member != item.end(); ++member) {
            if (members.count(member.key()) == 0) {
                throw data::BindingError(prefix + ": unknown member '" +
                                         member.key() + "'");
            }
        }
        const auto column = item.find("column");
        if (column == item.end()) {
            throw data::BindingError(prefix + ": column is required");
        }
        widgets::TableSortDescriptor descriptor;
        descriptor.column = binding_string(*column, prefix + ".column");
        const std::string direction = item.value("direction", "asc");
        if (direction == "asc") {
            descriptor.direction = widgets::TableSortDirection::Asc;
        } else if (direction == "desc") {
            descriptor.direction = widgets::TableSortDirection::Desc;
        } else {
            throw data::BindingError(prefix +
                                     ".direction: expected asc or desc");
        }
        const std::string nulls = item.value("nulls", "last");
        if (nulls == "first") {
            descriptor.nulls = widgets::TableNulls::First;
        } else if (nulls == "last") {
            descriptor.nulls = widgets::TableNulls::Last;
        } else {
            throw data::BindingError(prefix +
                                     ".nulls: expected first or last");
        }
        result.push_back(std::move(descriptor));
    }
    return result;
}

json table_sort_json(const widgets::Table& table) {
    json result = json::array();
    for (const widgets::TableSortDescriptor& descriptor : table.sorting()) {
        result.push_back(
            {{"column", descriptor.column},
             {"direction",
              descriptor.direction == widgets::TableSortDirection::Asc
                  ? "asc"
                  : "desc"},
             {"nulls", descriptor.nulls == widgets::TableNulls::First
                           ? "first"
                           : "last"}});
    }
    return result;
}

void expose_builtin_write_adapters(data::WidgetBindingRegistry& registry,
                                   const std::string& id, Widget& widget) {
    if (auto* stack = dynamic_cast<widgets::Stack*>(&widget)) {
        registry.expose(
            id, "axis",
            write_adapter(
                "string",
                [stack] {
                    return stack->axis() == layout::Axis::Horizontal
                               ? json("horizontal")
                               : json("vertical");
                },
                [stack](const json& value) {
                    const std::string axis = binding_string(value, "stack.axis");
                    if (axis != "horizontal" && axis != "vertical") {
                        throw data::BindingError(
                            "stack.axis: expected horizontal or vertical");
                    }
                    stack->set_axis(axis == "horizontal"
                                        ? layout::Axis::Horizontal
                                        : layout::Axis::Vertical);
                }));
        registry.expose(
            id, "gap",
            write_adapter("int", [stack] { return json(stack->gap()); },
                          [stack](const json& value) {
                              const std::int32_t gap =
                                  binding_int32(value, "stack.gap");
                              if (gap < 0) {
                                  throw data::BindingError(
                                      "stack.gap: expected a non-negative integer");
                              }
                              stack->set_gap(gap);
                          }));
        registry.expose(
            id, "cross_fill",
            write_adapter("bool",
                          [stack] { return json(stack->cross_fill()); },
                          [stack](const json& value) {
                              stack->set_cross_fill(
                                  binding_bool(value, "stack.cross_fill"));
                          }));
        registry.expose(
            id, "tracks",
            write_adapter("array",
                          [stack] { return lengths_json(stack->tracks()); },
                          [stack](const json& value) {
                              stack->set_tracks(
                                  binding_lengths(value, "stack.tracks"));
                          }));
    } else if (auto* dock = dynamic_cast<widgets::Dock*>(&widget)) {
        registry.expose(
            id, "edges",
            write_adapter(
                "array",
                [dock] {
                    json result = json::array();
                    for (const layout::DockEdge edge : dock->edges()) {
                        result.push_back(layout::to_string(edge));
                    }
                    return result;
                },
                [dock](const json& value) {
                    if (!value.is_array()) {
                        throw data::BindingError(
                            "dock.edges: expected an array");
                    }
                    std::vector<layout::DockEdge> edges;
                    edges.reserve(value.size());
                    for (std::size_t index = 0; index < value.size(); ++index) {
                        const std::string edge = binding_string(
                            value[index],
                            "dock.edges/" + std::to_string(index));
                        if (edge == "top") {
                            edges.push_back(layout::DockEdge::Top);
                        } else if (edge == "bottom") {
                            edges.push_back(layout::DockEdge::Bottom);
                        } else if (edge == "left") {
                            edges.push_back(layout::DockEdge::Left);
                        } else if (edge == "right") {
                            edges.push_back(layout::DockEdge::Right);
                        } else if (edge == "fill") {
                            edges.push_back(layout::DockEdge::Fill);
                        } else {
                            throw data::BindingError(
                                "dock.edges: expected top, bottom, left, right, or fill");
                        }
                    }
                    dock->set_edges(std::move(edges));
                }));
        registry.expose(
            id, "extents",
            write_adapter("array",
                          [dock] { return lengths_json(dock->extents()); },
                          [dock](const json& value) {
                              dock->set_extents(
                                  binding_lengths(value, "dock.extents"));
                          }));
    } else if (auto* overlay = dynamic_cast<widgets::Overlay*>(&widget)) {
        registry.expose(
            id, "placements",
            write_adapter(
                "array",
                [overlay] {
                    json result = json::array();
                    for (const auto& placement : overlay->placements()) {
                        result.push_back({{"x", placement.origin.x},
                                          {"y", placement.origin.y},
                                          {"width", placement.size.width},
                                          {"height", placement.size.height}});
                    }
                    return result;
                },
                [overlay](const json& value) {
                    if (!value.is_array()) {
                        throw data::BindingError(
                            "overlay.placements: expected an array");
                    }
                    std::vector<layout::OverlayLayout::Placement> placements;
                    placements.reserve(value.size());
                    for (std::size_t index = 0; index < value.size(); ++index) {
                        const json& item = value[index];
                        const std::string prefix =
                            "overlay.placements/" + std::to_string(index);
                        if (!item.is_object()) {
                            throw data::BindingError(prefix +
                                                     ": expected an object");
                        }
                        static const std::set<std::string> members = {
                            "height", "width", "x", "y"};
                        for (auto member = item.begin(); member != item.end();
                             ++member) {
                            if (members.count(member.key()) == 0) {
                                throw data::BindingError(
                                    prefix + ": unknown member '" +
                                    member.key() + "'");
                            }
                        }
                        for (const std::string member :
                             {"x", "y", "width", "height"}) {
                            if (!item.contains(member)) {
                                throw data::BindingError(prefix + "." + member +
                                                         ": required");
                            }
                        }
                        const std::int32_t width = binding_int32(
                            item.at("width"), prefix + ".width");
                        const std::int32_t height = binding_int32(
                            item.at("height"), prefix + ".height");
                        if (width < 0 || height < 0) {
                            throw data::BindingError(
                                prefix + ": width and height must be non-negative");
                        }
                        placements.push_back({
                            Point{binding_int32(item.at("x"), prefix + ".x"),
                                  binding_int32(item.at("y"), prefix + ".y")},
                            Size{width, height}});
                    }
                    overlay->set_placements(std::move(placements));
                }));
    } else if (auto* scroll = dynamic_cast<widgets::ScrollView*>(&widget)) {
        registry.expose(
            id, "scroll_x",
            write_adapter("bool", [scroll] { return json(scroll->scroll_x()); },
                          [scroll](const json& value) {
                              scroll->set_scroll_axes(
                                  binding_bool(value, "scroll-view.scroll_x"),
                                  scroll->scroll_y());
                          }));
        registry.expose(
            id, "scroll_y",
            write_adapter("bool", [scroll] { return json(scroll->scroll_y()); },
                          [scroll](const json& value) {
                              scroll->set_scroll_axes(
                                  scroll->scroll_x(),
                                  binding_bool(value, "scroll-view.scroll_y"));
                          }));
        registry.expose(
            id, "offset_x",
            write_adapter(
                "int",
                [scroll] { return json(scroll->requested_offset_x()); },
                [scroll](const json& value) {
                    const std::int32_t offset =
                        binding_int32(value, "scroll-view.offset_x");
                    if (offset < 0) {
                        throw data::BindingError(
                            "scroll-view.offset_x: expected a non-negative integer");
                    }
                    scroll->scroll_to(offset, scroll->requested_offset_y());
                }));
        registry.expose(
            id, "offset_y",
            write_adapter(
                "int",
                [scroll] { return json(scroll->requested_offset_y()); },
                [scroll](const json& value) {
                    const std::int32_t offset =
                        binding_int32(value, "scroll-view.offset_y");
                    if (offset < 0) {
                        throw data::BindingError(
                            "scroll-view.offset_y: expected a non-negative integer");
                    }
                    scroll->scroll_to(scroll->requested_offset_x(), offset);
                }));
    }

    if (auto* table = dynamic_cast<widgets::Table*>(&widget)) {
        registry.expose(
            id, "columns",
            write_adapter("array", [table] { return table_columns_json(*table); },
                          [table](const json& value) {
                              table->set_columns(
                                  binding_table_columns(value, *table));
                          }));
        registry.expose(
            id, "sort",
            write_adapter("array", [table] { return table_sort_json(*table); },
                          [table](const json& value) {
                              if (!table->set_sort(binding_table_sort(value),
                                                   false)) {
                                  throw data::BindingError(
                                      "table.sort: table rejected descriptors");
                              }
                          }));
        data::PropertyAdapter filter;
        filter.type = "any";
        filter.current = [table] { return table->binding_filter_value(); };
        filter.assign = [table](const json& value, std::string& error) {
            try {
                return table->assign_binding_filter(value, error);
            } catch (const std::exception& failure) {
                error = failure.what();
                return false;
            }
        };
        filter.observe = [table](std::function<void()> observer) {
            return table->add_binding_filter_observer(std::move(observer));
        };
        filter.unobserve = [table](std::uint64_t observer) {
            table->remove_binding_filter_observer(observer);
        };
        registry.expose(id, "filter", std::move(filter));
    }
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
        expose_builtin_write_adapters(graph->widgets(), id, *widget);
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

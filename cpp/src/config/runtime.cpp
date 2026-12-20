// Live declarative widget construction (AVUI-CFG-027/028).
#include <avui/config/runtime.hpp>

#include <algorithm>
#include <cstdint>
#include <set>
#include <sstream>
#include <utility>

#include <avui/layout/units.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/widgets/choice_surfaces.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>
#include <avui/widgets/text_view.hpp>
#include <avui/widgets/tree_view.hpp>

namespace avui::config {
namespace {

using json = nlohmann::json;

std::string error_message(std::string_view widget_id,
                          std::string_view object_path,
                          std::string_view detail) {
    std::string message = "config.runtime-construction";
    if (!widget_id.empty()) {
        message += ": widget '" + std::string(widget_id) + "'";
    }
    if (!object_path.empty()) {
        message += " at " + std::string(object_path);
    }
    message += ": " + std::string(detail);
    return message;
}

[[noreturn]] void fail(std::string_view widget_id, std::string_view object_path,
                       std::string detail) {
    throw RuntimeConstructionError(std::string(widget_id),
                                   std::string(object_path), std::move(detail));
}

std::string child_path(std::string_view path, std::string_view member) {
    return std::string(path) + "/" + std::string(member);
}

std::string required_string(const json& value, std::string_view member,
                            std::string_view widget_id,
                            std::string_view object_path) {
    const auto found = value.find(std::string(member));
    if (found == value.end() || !found->is_string()) {
        fail(widget_id, child_path(object_path, member), "expected a string");
    }
    return found->get<std::string>();
}

std::int32_t required_int32(const json& value, std::string_view member,
                            std::string_view widget_id,
                            std::string_view object_path) {
    const auto found = value.find(std::string(member));
    if (found == value.end() || !found->is_number_integer()) {
        fail(widget_id, child_path(object_path, member), "expected an integer");
    }
    try {
        return found->get<std::int32_t>();
    } catch (const json::exception& error) {
        fail(widget_id, child_path(object_path, member), error.what());
    }
}

bool required_bool(const json& value, std::string_view member,
                   std::string_view widget_id, std::string_view object_path) {
    const auto found = value.find(std::string(member));
    if (found == value.end() || !found->is_boolean()) {
        fail(widget_id, child_path(object_path, member), "expected a boolean");
    }
    return found->get<bool>();
}

std::string source_location(const json& source) {
    if (!source.is_object()) {
        return {};
    }
    const std::string file = source.value("file", "");
    if (file.empty()) {
        return {};
    }
    std::ostringstream out;
    out << file;
    if (source.contains("line") && source["line"].is_number_unsigned()) {
        out << ':' << source["line"].get<std::uint64_t>();
        if (source.contains("column") &&
            source["column"].is_number_unsigned()) {
            out << ':' << source["column"].get<std::uint64_t>();
        }
    }
    return out.str();
}

layout::Length config_length(const json& value, std::string_view widget_id,
                             std::string_view object_path) {
    try {
        if (value.is_number_integer()) {
            return layout::Length::cells(value.get<std::int32_t>());
        }
        return layout::length_from_json(value);
    } catch (const std::exception& error) {
        fail(widget_id, object_path, error.what());
    }
}

std::vector<widgets::TextHighlightRule>
highlight_rules(const json& value, std::string_view widget_id,
                std::string_view object_path) {
    if (!value.is_array()) {
        fail(widget_id, object_path, "highlight must be an array");
    }
    std::vector<widgets::TextHighlightRule> rules;
    rules.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        const json& item = value[index];
        const std::string path =
            std::string(object_path) + "/" + std::to_string(index);
        if (!item.is_object()) {
            fail(widget_id, path, "highlight rule must be an object");
        }
        static const std::set<std::string> members = {"case_sensitive", "name",
                                                      "needle"};
        for (auto member = item.begin(); member != item.end(); ++member) {
            if (members.count(member.key()) == 0) {
                fail(widget_id, child_path(path, member.key()),
                     "unknown highlight-rule member");
            }
        }
        widgets::TextHighlightRule rule;
        rule.name = required_string(item, "name", widget_id, path);
        rule.needle = required_string(item, "needle", widget_id, path);
        const auto sensitive = item.find("case_sensitive");
        if (sensitive != item.end()) {
            if (!sensitive->is_boolean()) {
                fail(widget_id, child_path(path, "case_sensitive"),
                     "expected a boolean");
            }
            rule.case_sensitive = sensitive->get<bool>();
        }
        rules.push_back(std::move(rule));
    }
    return rules;
}

widgets::TableColumnSpec table_column(const json& value,
                                      std::string_view widget_id,
                                      std::string_view object_path) {
    if (!value.is_object()) {
        fail(widget_id, object_path, "table column must be an object");
    }
    static const std::set<std::string> members = {
        "cell_renderer", "filterable", "header",    "hidden",
        "key",           "max_width",  "min_width", "missing_text",
        "sortable",      "type",       "width"};
    for (auto member = value.begin(); member != value.end(); ++member) {
        if (members.count(member.key()) == 0) {
            fail(widget_id, child_path(object_path, member.key()),
                 "unknown table-column member");
        }
    }
    widgets::TableColumnSpec column;
    column.key = required_string(value, "key", widget_id, object_path);
    if (value.contains("header")) {
        column.header =
            required_string(value, "header", widget_id, object_path);
    }
    if (value.contains("type")) {
        column.type = required_string(value, "type", widget_id, object_path);
    }
    if (value.contains("width")) {
        column.width = config_length(value.at("width"), widget_id,
                                     child_path(object_path, "width"));
    }
    if (value.contains("min_width")) {
        column.min_width =
            required_int32(value, "min_width", widget_id, object_path);
    }
    if (value.contains("max_width")) {
        column.max_width =
            required_int32(value, "max_width", widget_id, object_path);
    }
    if (value.contains("hidden")) {
        column.hidden = required_bool(value, "hidden", widget_id, object_path);
    }
    if (value.contains("sortable")) {
        column.sortable =
            required_bool(value, "sortable", widget_id, object_path);
    }
    if (value.contains("filterable")) {
        column.filterable =
            required_bool(value, "filterable", widget_id, object_path);
    }
    if (value.contains("missing_text")) {
        column.missing_text =
            required_string(value, "missing_text", widget_id, object_path);
    }
    if (value.contains("cell_renderer")) {
        column.cell_renderer =
            required_string(value, "cell_renderer", widget_id, object_path);
    }
    return column;
}

std::vector<widgets::TableSortDescriptor>
table_sort(const json& value, std::string_view widget_id,
           std::string_view object_path) {
    if (!value.is_array()) {
        fail(widget_id, object_path, "table sort must be an array");
    }
    std::vector<widgets::TableSortDescriptor> result;
    result.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        const json& item = value[index];
        const std::string path =
            std::string(object_path) + "/" + std::to_string(index);
        if (!item.is_object()) {
            fail(widget_id, path, "table sort descriptor must be an object");
        }
        static const std::set<std::string> members = {"column", "direction",
                                                      "nulls"};
        for (auto member = item.begin(); member != item.end(); ++member) {
            if (members.count(member.key()) == 0) {
                fail(widget_id, child_path(path, member.key()),
                     "unknown table-sort member");
            }
        }
        widgets::TableSortDescriptor descriptor;
        descriptor.column = required_string(item, "column", widget_id, path);
        const std::string direction = item.value("direction", "asc");
        if (direction == "asc") {
            descriptor.direction = widgets::TableSortDirection::Asc;
        } else if (direction == "desc") {
            descriptor.direction = widgets::TableSortDirection::Desc;
        } else {
            fail(widget_id, child_path(path, "direction"),
                 "expected 'asc' or 'desc'");
        }
        const std::string nulls = item.value("nulls", "last");
        if (nulls == "first") {
            descriptor.nulls = widgets::TableNulls::First;
        } else if (nulls == "last") {
            descriptor.nulls = widgets::TableNulls::Last;
        } else {
            fail(widget_id, child_path(path, "nulls"),
                 "expected 'first' or 'last'");
        }
        result.push_back(std::move(descriptor));
    }
    return result;
}

void apply_container_config(Widget& widget, const json& config,
                            std::string_view widget_id,
                            std::string_view object_path,
                            std::set<std::string>& consumed) {
    if (auto* stack = dynamic_cast<widgets::Stack*>(&widget)) {
        const std::string axis =
            required_string(config, "axis", widget_id, object_path);
        if (axis != "horizontal" && axis != "vertical") {
            fail(widget_id, child_path(object_path, "axis"),
                 "expected 'horizontal' or 'vertical'");
        }
        stack->set_axis(axis == "horizontal" ? layout::Axis::Horizontal
                                             : layout::Axis::Vertical);
        stack->set_gap(required_int32(config, "gap", widget_id, object_path));
        stack->set_cross_fill(
            required_bool(config, "cross_fill", widget_id, object_path));
        const json& tracks = config.at("tracks");
        for (std::size_t index = 0; index < tracks.size(); ++index) {
            stack->set_track(index,
                             config_length(tracks[index], widget_id,
                                           child_path(object_path, "tracks") +
                                               "/" + std::to_string(index)));
        }
        consumed.insert({"axis", "gap", "cross_fill", "tracks"});
        return;
    }
    if (auto* flex = dynamic_cast<widgets::Flex*>(&widget)) {
        const std::string axis =
            required_string(config, "axis", widget_id, object_path);
        if (axis != "horizontal" && axis != "vertical") {
            fail(widget_id, child_path(object_path, "axis"),
                 "expected 'horizontal' or 'vertical'");
        }
        flex->set_axis(axis == "horizontal" ? layout::Axis::Horizontal
                                            : layout::Axis::Vertical);
        flex->set_gap(required_int32(config, "gap", widget_id, object_path));
        const std::string justify =
            required_string(config, "justify", widget_id, object_path);
        if (justify != "start" && justify != "center" && justify != "end" &&
            justify != "space-between") {
            fail(widget_id, child_path(object_path, "justify"),
                 "expected start, center, end, or space-between");
        }
        flex->set_justify(justify == "center" ? layout::FlexJustify::Center
                          : justify == "end"  ? layout::FlexJustify::End
                          : justify == "space-between"
                              ? layout::FlexJustify::SpaceBetween
                              : layout::FlexJustify::Start);
        const std::string align =
            required_string(config, "align_items", widget_id, object_path);
        if (align != "stretch" && align != "start" && align != "center" &&
            align != "end") {
            fail(widget_id, child_path(object_path, "align_items"),
                 "expected stretch, start, center, or end");
        }
        flex->set_align_items(align == "start"    ? layout::FlexAlign::Start
                              : align == "center" ? layout::FlexAlign::Center
                              : align == "end"    ? layout::FlexAlign::End
                                                  : layout::FlexAlign::Stretch);
        const json& items = config.at("items");
        std::vector<layout::FlexItem> values;
        values.reserve(items.size());
        for (std::size_t index = 0; index < items.size(); ++index) {
            const json& item = items[index];
            const std::string path =
                child_path(object_path, "items") + "/" + std::to_string(index);
            if (!item.is_object()) {
                fail(widget_id, path, "flex item must be an object");
            }
            const std::string self =
                required_string(item, "align_self", widget_id, path);
            if (self != "auto" && self != "stretch" && self != "start" &&
                self != "center" && self != "end") {
                fail(widget_id, child_path(path, "align_self"),
                     "expected auto, stretch, start, center, or end");
            }
            values.push_back(layout::FlexItem{
                required_int32(item, "grow", widget_id, path),
                required_int32(item, "shrink", widget_id, path),
                self == "stretch"  ? layout::FlexAlign::Stretch
                : self == "start"  ? layout::FlexAlign::Start
                : self == "center" ? layout::FlexAlign::Center
                : self == "end"    ? layout::FlexAlign::End
                                   : layout::FlexAlign::Auto});
        }
        flex->set_items(std::move(values));
        consumed.insert({"axis", "gap", "justify", "align_items", "items"});
        return;
    }
    if (auto* split = dynamic_cast<widgets::SplitPane*>(&widget)) {
        const std::string axis =
            required_string(config, "axis", widget_id, object_path);
        if (axis != "horizontal" && axis != "vertical") {
            fail(widget_id, child_path(object_path, "axis"),
                 "expected 'horizontal' or 'vertical'");
        }
        split->set_axis(axis == "horizontal" ? layout::Axis::Horizontal
                                             : layout::Axis::Vertical);
        const auto parse_values = [&](std::string_view member) {
            const json& values = config.at(std::string(member));
            std::vector<std::int32_t> parsed;
            parsed.reserve(values.size());
            for (std::size_t index = 0; index < values.size(); ++index) {
                const std::string path = child_path(object_path, member) + "/" +
                                         std::to_string(index);
                if (!values[index].is_number_integer()) {
                    fail(widget_id, path, "expected an integer");
                }
                try {
                    parsed.push_back(values[index].get<std::int32_t>());
                } catch (const json::exception& error) {
                    fail(widget_id, path, error.what());
                }
            }
            return parsed;
        };
        split->set_weights(parse_values("weights"));
        split->set_minima(parse_values("minima"));
        consumed.insert({"axis", "weights", "minima"});
        return;
    }
    if (auto* grid = dynamic_cast<widgets::Grid*>(&widget)) {
        const auto parse_tracks = [&](std::string_view member) {
            const json& values = config.at(std::string(member));
            std::vector<layout::Length> tracks;
            tracks.reserve(values.size());
            for (std::size_t index = 0; index < values.size(); ++index) {
                tracks.push_back(config_length(values[index], widget_id,
                                               child_path(object_path, member) +
                                                   "/" +
                                                   std::to_string(index)));
            }
            return tracks;
        };
        grid->set_rows(parse_tracks("rows"));
        grid->set_columns(parse_tracks("columns"));
        grid->set_gaps(
            required_int32(config, "row_gap", widget_id, object_path),
            required_int32(config, "column_gap", widget_id, object_path));
        const json& placements = config.at("placements");
        std::vector<layout::GridPlacement> values;
        values.reserve(placements.size());
        for (std::size_t index = 0; index < placements.size(); ++index) {
            const json& placement = placements[index];
            const std::string path = child_path(object_path, "placements") +
                                     "/" + std::to_string(index);
            if (!placement.is_object()) {
                fail(widget_id, path, "grid placement must be an object");
            }
            values.push_back(layout::GridPlacement{
                static_cast<std::size_t>(
                    required_int32(placement, "row", widget_id, path)),
                static_cast<std::size_t>(
                    required_int32(placement, "column", widget_id, path)),
                static_cast<std::size_t>(
                    required_int32(placement, "row_span", widget_id, path)),
                static_cast<std::size_t>(required_int32(
                    placement, "column_span", widget_id, path))});
        }
        grid->set_placements(std::move(values));
        consumed.insert(
            {"rows", "columns", "row_gap", "column_gap", "placements"});
        return;
    }
    if (auto* dock = dynamic_cast<widgets::Dock*>(&widget)) {
        const json& edges = config.at("edges");
        for (std::size_t index = 0; index < edges.size(); ++index) {
            if (!edges[index].is_string()) {
                fail(widget_id,
                     child_path(object_path, "edges") + "/" +
                         std::to_string(index),
                     "expected a dock edge string");
            }
            const std::string edge = edges[index].get<std::string>();
            if (edge != "top" && edge != "bottom" && edge != "left" &&
                edge != "right" && edge != "fill") {
                fail(widget_id,
                     child_path(object_path, "edges") + "/" +
                         std::to_string(index),
                     "expected top, bottom, left, right, or fill");
            }
            const layout::DockEdge value =
                edge == "bottom"  ? layout::DockEdge::Bottom
                : edge == "left"  ? layout::DockEdge::Left
                : edge == "right" ? layout::DockEdge::Right
                : edge == "fill"  ? layout::DockEdge::Fill
                                  : layout::DockEdge::Top;
            dock->set_edge(index, value);
        }
        const json& extents = config.at("extents");
        for (std::size_t index = 0; index < extents.size(); ++index) {
            dock->set_extent(index,
                             config_length(extents[index], widget_id,
                                           child_path(object_path, "extents") +
                                               "/" + std::to_string(index)));
        }
        consumed.insert({"edges", "extents"});
        return;
    }
    if (auto* overlay = dynamic_cast<widgets::Overlay*>(&widget)) {
        const json& placements = config.at("placements");
        for (std::size_t index = 0; index < placements.size(); ++index) {
            const json& placement = placements[index];
            const std::string path = child_path(object_path, "placements") +
                                     "/" + std::to_string(index);
            if (!placement.is_object()) {
                fail(widget_id, path, "overlay placement must be an object");
            }
            overlay->set_placement(
                index,
                Point{required_int32(placement, "x", widget_id, path),
                      required_int32(placement, "y", widget_id, path)},
                Size{required_int32(placement, "width", widget_id, path),
                     required_int32(placement, "height", widget_id, path)});
        }
        consumed.insert("placements");
        return;
    }
    if (auto* scroll = dynamic_cast<widgets::ScrollView*>(&widget)) {
        scroll->set_scroll_axes(
            required_bool(config, "scroll_x", widget_id, object_path),
            required_bool(config, "scroll_y", widget_id, object_path));
        scroll->scroll_to(
            required_int32(config, "offset_x", widget_id, object_path),
            required_int32(config, "offset_y", widget_id, object_path));
        consumed.insert({"scroll_x", "scroll_y", "offset_x", "offset_y"});
    }
}

void apply_special_config(Widget& widget, const json& config,
                          std::string_view type, std::string_view widget_id,
                          std::string_view object_path, bool injected_model,
                          std::set<std::string>& consumed) {
    apply_container_config(widget, config, widget_id, object_path, consumed);

    if (auto* area = dynamic_cast<widgets::TextArea*>(&widget)) {
        std::string error;
        if (!area->set_highlights(
                highlight_rules(config.at("highlight"), widget_id,
                                child_path(object_path, "highlight")),
                &error)) {
            fail(widget_id, child_path(object_path, "highlight"), error);
        }
        consumed.insert("highlight");
    }
    if (auto* view = dynamic_cast<widgets::TextView*>(&widget);
        view && config.contains("highlight")) {
        std::string error;
        if (!view->set_highlights(
                highlight_rules(config.at("highlight"), widget_id,
                                child_path(object_path, "highlight")),
                &error)) {
            fail(widget_id, child_path(object_path, "highlight"), error);
        }
        consumed.insert("highlight");
    }
    if (auto* table = dynamic_cast<widgets::Table*>(&widget)) {
        const json& columns = config.at("columns");
        if (!columns.empty()) {
            std::vector<widgets::TableColumnSpec> values;
            values.reserve(columns.size());
            for (std::size_t index = 0; index < columns.size(); ++index) {
                values.push_back(
                    table_column(columns[index], widget_id,
                                 child_path(object_path, "columns") + "/" +
                                     std::to_string(index)));
            }
            table->set_columns(std::move(values));
        }
        const auto& renderers = config.at("renderers");
        const std::string path = child_path(object_path, "renderers");
        if (!renderers.is_object()) {
            fail(widget_id, path, "expected a map of column keys to renderer names");
        }
        if (!renderers.empty()) {
            auto specs = table->columns();
            for (auto it = renderers.begin(); it != renderers.end(); ++it) {
                const auto column = std::find_if(
                    specs.begin(), specs.end(), [&](const auto& spec) {
                        return spec.key == it.key();
                    });
                const auto name = required_string(renderers, it.key(), widget_id, path);
                if (column == specs.end() || name.empty()) {
                    fail(widget_id, child_path(path, it.key()),
                         "expected an existing column and nonempty renderer name");
                }
                if (!column->cell_renderer.empty() && column->cell_renderer != name) {
                    fail(widget_id, child_path(path, it.key()),
                         "renderer conflicts with column cell_renderer");
                }
                column->cell_renderer = name;
            }
            table->set_columns(std::move(specs));
        }
        const json& sort = config.at("sort");
        if (!sort.empty() &&
            !table->set_sort(
                table_sort(sort, widget_id, child_path(object_path, "sort")),
                false)) {
            fail(widget_id, child_path(object_path, "sort"),
                 "table rejected the sort descriptors");
        }
        const auto filter = config.find("filter");
        if (filter != config.end() && filter->is_object()) {
            for (auto column = filter->begin(); column != filter->end();
                 ++column) {
                if (!column.value().is_string()) {
                    fail(widget_id,
                         child_path(child_path(object_path, "filter"),
                                    column.key()),
                         "column filter must be a string");
                }
                if (!table->set_column_filter(
                        column.key(), column.value().get<std::string>())) {
                    fail(widget_id,
                         child_path(child_path(object_path, "filter"),
                                    column.key()),
                         "table rejected the column filter");
                }
            }
            consumed.insert("filter");
        }
        consumed.insert({"columns", "sort"});
        consumed.insert("renderers");
        consumed.insert("conditional_styles");
    }
    if (auto* menu = dynamic_cast<widgets::Menu*>(&widget)) {
        std::vector<json> separators;
        const json& configured = config.at("separators");
        separators.reserve(configured.size());
        for (const json& key : configured) {
            separators.push_back(key);
        }
        std::string error;
        if (!menu->set_separators(std::move(separators), &error)) {
            fail(widget_id, child_path(object_path, "separators"), error);
        }
        if (!menu->set_submenus(config.at("submenus"), &error)) {
            fail(widget_id, child_path(object_path, "submenus"), error);
        }
        consumed.insert({"separators", "submenus"});
    }
    if (dynamic_cast<widgets::Dialog*>(&widget) != nullptr &&
        config.contains("body") && config.at("body").is_object()) {
        consumed.insert("body");
    }

    const auto reject_reference = [&](std::string_view member) {
        if (config.contains(std::string(member))) {
            fail(widget_id, child_path(object_path, member),
                 "requires the application model/buffer graph constructor");
        }
    };
    if (type == "text-area") {
        reject_reference("buffer");
    } else if (type == "text-view") {
        reject_reference("buffer");
        if (injected_model && config.contains("model")) {
            consumed.insert("model");
        } else {
            reject_reference("model");
        }
    } else if (type == "markdown-view") {
        if (injected_model) {
            consumed.insert("source");
        } else {
            reject_reference("source");
        }
    } else if (type == "progress-bar") {
        if (injected_model && config.contains("model")) {
            consumed.insert("model");
        } else {
            reject_reference("model");
        }
    } else if (type == "list-view") {
        if (injected_model) {
            for (const std::string member : {"model", "items", "row_key"}) {
                if (config.contains(member)) {
                    consumed.insert(member);
                }
            }
        } else {
            reject_reference("model");
            reject_reference("items");
            reject_reference("row_key");
        }
    } else if (type == "table") {
        if (injected_model) {
            for (const std::string member : {"model", "row_key"}) {
                if (config.contains(member)) {
                    consumed.insert(member);
                }
            }
        } else {
            reject_reference("model");
            reject_reference("row_key");
        }
    } else if (type == "tree-view") {
        if (injected_model) {
            for (const std::string member : {"nodes", "node_key"}) {
                if (config.contains(member)) {
                    consumed.insert(member);
                }
            }
        } else {
            reject_reference("nodes");
            reject_reference("node_key");
        }
    } else if (type == "select" || type == "menu" ||
               type == "command-palette") {
        if (injected_model && config.contains("items")) {
            consumed.insert("items");
        } else {
            reject_reference("items");
        }
    }
}

void apply_progress_properties(Widget& widget, const json& config,
                               std::string_view widget_id,
                               std::string_view object_path,
                               std::set<std::string>& consumed) {
    if (!config.contains("min") || !config.contains("max")) {
        return;
    }
    PropertyBase* min_property = widget.properties().find("min");
    PropertyBase* max_property = widget.properties().find("max");
    if (min_property == nullptr || max_property == nullptr ||
        widget.properties().find("value") == nullptr ||
        widget.properties().find("clamp_policy") == nullptr) {
        fail(widget_id, object_path,
             "progress-bar factory does not expose the required live "
             "properties");
    }
    const double desired_min = config.at("min").get<double>();
    const double desired_max = config.at("max").get<double>();
    const double current_min = min_property->value_json().get<double>();
    const double current_max = max_property->value_json().get<double>();
    const auto assign = [&](std::string_view name) {
        try {
            widget.properties().assign_config(name,
                                              config.at(std::string(name)));
            consumed.insert(std::string(name));
        } catch (const std::exception& error) {
            fail(widget_id, child_path(object_path, name), error.what());
        }
    };
    if (desired_min > current_max) {
        assign("max");
        assign("min");
    } else if (desired_max < current_min) {
        assign("min");
        assign("max");
    } else {
        assign("min");
        assign("max");
    }
    assign("value");
    assign("clamp_policy");
}

void configure_constraints(WidgetConfig& widget, const json& config,
                           std::string_view id, std::string_view object_path) {
    if (!config.contains("constraints")) {
        return;
    }
    const auto& limits = config.at("constraints");
    const auto path = child_path(object_path, "constraints");
    static const std::set<std::string> names = {
        "width", "height", "min_width", "min_height", "max_width", "max_height"};
    if (!limits.is_object()) {
        fail(id, path, "constraints must be an object");
    }
    for (auto entry = limits.begin(); entry != limits.end(); ++entry) {
        if (!names.count(entry.key())) {
            fail(id, child_path(path, entry.key()), "unknown widget constraint");
        }
    }
    const auto cells = [&](const std::string& key, std::int32_t fallback) {
        if (!limits.contains(key)) {
            return fallback;
        }
        const auto& value = limits.at(key);
        if (value.is_number_integer() && value >= 0 && value <= layout::kMaxCellsValue) {
            return value.get<std::int32_t>();
        }
        if (value.is_string()) {
            try {
                const auto length = layout::length_from_json(value);
                if (length.kind == layout::LengthKind::Cells) {
                    return length.value;
                }
            } catch (const layout::UnitError& error) {
                fail(id, child_path(path, key), error.what());
            }
        }
        fail(id, child_path(path, key), "expected nonnegative cells or cells(n)");
    };
    const auto bounds = [&](const std::string& axis, std::int32_t& minimum,
                            std::int32_t& maximum) {
        minimum = cells("min_" + axis, minimum);
        maximum = cells("max_" + axis, maximum);
        if (limits.contains(axis)) {
            const auto fixed = cells(axis, 0);
            minimum = std::max(minimum, fixed);
            maximum = std::min(maximum, fixed);
        }
        if (minimum > maximum) {
            fail(id, child_path(path, axis), "conflicting widget constraints");
        }
    };
    bounds("width", widget.min_size.width, widget.max_size.width);
    bounds("height", widget.min_size.height, widget.max_size.height);
}

using ThemeCache = std::map<std::string, std::shared_ptr<const style::CompiledTheme>>;

void configure_appearance(Widget& widget, const json& config, const json& plan,
                          std::string_view id, std::string_view path,
                          const tags::TypeRegistry& types, ThemeCache& themes) {
    const auto compile = [&](const std::string& name, json data,
                             const std::string& member) {
        const auto location = child_path(path, member);
        try {
            data["schema"] = std::string(style::Theme::kSchema);
            data["name"] = name;
            if (!data.contains("version")) {
                data["version"] = "1.0.0";
            }
            auto result = style::compile_theme(style::Theme::from_json(data), &types);
            if (!result.ok()) {
                fail(id, location, result.diagnostics.empty()
                    ? "invalid theme" : result.diagnostics.front().message);
            }
            return std::move(*result.theme);
        } catch (const RuntimeConstructionError&) {
            throw;
        } catch (const std::exception& error) {
            fail(id, location, error.what());
        }
    };
    if (config.contains("theme")) {
        std::string name = required_string(config, "theme", id, path);
        if (name.rfind("theme:", 0) == 0) {
            name.erase(0, 6);
        }
        if (!themes.count(name)) {
            if (plan.contains("declarations") && plan.at("declarations").contains("themes")) {
                for (const auto& item : plan.at("declarations").at("themes")) {
                    if (!item.is_object() || item.value("name", "") != name ||
                        item.contains("path")) {
                        continue;
                    }
                    json data = item.value("styles", json::object());
                    for (const auto* key : {"tokens", "version"}) {
                        if (item.contains(key)) {
                            data[key] = item.at(key);
                        }
                    }
                    themes.emplace(name, std::make_shared<style::CompiledTheme>(
                        compile(name, std::move(data), "theme")));
                    break;
                }
            }
            if (!themes.count(name)) {
                fail(id, child_path(path, "theme"), "expected a declared inline theme");
            }
        }
        widget.set_theme_scope(themes.at(name));
    }
    if (config.contains("style")) {
        const auto& patch = config.at("style");
        if (!patch.is_object()) {
            fail(id, child_path(path, "style"), "style must be an object");
        }
        for (auto it = patch.begin(); it != patch.end(); ++it) {
            if (it.key() != "fg" && it.key() != "bg" && it.key() != "attrs") {
                fail(id, child_path(path, "style"), "expected fg, bg or attrs");
            }
        }
        if (!patch.empty()) {
            widget.set_instance_style(compile("instance", {{"defaults", patch}}, "style").defaults);
        }
    }
    auto* table = dynamic_cast<widgets::Table*>(&widget);
    if (table == nullptr || !config.contains("conditional_styles")) {
        return;
    }
    const auto base = child_path(path, "conditional_styles");
    const auto& items = config.at("conditional_styles");
    if (!items.is_array() || items.size() > 256) {
        fail(id, base, "expected an array of at most 256 rules");
    }
    using Op = widgets::TablePredicateOp;
    static const std::map<std::string, Op> ops = {
        {"eq", Op::Equal}, {"ne", Op::NotEqual}, {"lt", Op::Less},
        {"le", Op::LessEqual}, {"gt", Op::Greater}, {"ge", Op::GreaterEqual},
        {"contains", Op::Contains}, {"isnull", Op::IsNull}};
    std::set<std::string> columns;
    for (const auto& column : table->columns()) {
        columns.insert(column.key);
    }
    std::vector<widgets::TableConditionalStyle> rules;
    for (std::size_t index = 0; index < items.size(); ++index) {
        const auto& item = items[index];
        const auto at = child_path(base, std::to_string(index));
        if (!item.is_object()) {
            fail(id, at, "conditional style must be an object");
        }
        for (auto it = item.begin(); it != item.end(); ++it) {
            if (it.key() != "column" && it.key() != "op" &&
                it.key() != "value" && it.key() != "style") {
                fail(id, child_path(at, it.key()), "unknown conditional style member");
            }
        }
        const auto column = required_string(item, "column", id, at);
        if (!columns.count(column)) {
            fail(id, at + "/column", "unknown table column");
        }
        const auto op = ops.find(required_string(item, "op", id, at));
        if (op == ops.end()) {
            fail(id, at + "/op", "unknown table predicate");
        }
        if (op->second != Op::IsNull && !item.contains("value")) {
            fail(id, at + "/value", "predicate requires a value");
        }
        const auto value = item.value("value", json(nullptr));
        if (op->second == Op::Contains && !value.is_string()) {
            fail(id, at + "/value", "contains requires a string");
        }
        if (op->second == Op::IsNull && !value.is_null()) {
            fail(id, at + "/value", "isnull takes no value");
        }
        const auto patch = item.find("style");
        if (patch == item.end() || !patch->is_object() || patch->empty()) {
            fail(id, at + "/style", "expected fg, bg or attrs");
        }
        for (auto it = patch->begin(); it != patch->end(); ++it) {
            if (it.key() != "fg" && it.key() != "bg" && it.key() != "attrs") {
                fail(id, at + "/style", "expected fg, bg or attrs");
            }
        }
        const auto member = "conditional_styles/" + std::to_string(index) + "/style";
        rules.push_back({column, op->second, value,
                         compile("cell", {{"defaults", *patch}}, member).defaults});
    }
    table->set_conditional_styles(std::move(rules));
}


void apply_widget_config(Widget& widget, const json& config,
                         std::string_view type, std::string_view widget_id,
                         std::string_view object_path, bool injected_model) {
    if (!config.is_object()) {
        fail(widget_id, object_path, "widget config must be an object");
    }
    std::set<std::string> consumed = {"children", "classes", "id",
                                      "slots",    "tags",    "type"};

    consumed.insert({"constraints", "style", "theme"});
    apply_special_config(widget, config, type, widget_id, object_path,
                         injected_model, consumed);
    if (type == "progress-bar") {
        apply_progress_properties(widget, config, widget_id, object_path,
                                  consumed);
    }

    for (auto member = config.begin(); member != config.end(); ++member) {
        const std::string& name = member.key();
        if (consumed.count(name) != 0 || name.rfind("x-", 0) == 0) {
            continue;
        }
        if (widget.properties().find(name) == nullptr) {
            fail(widget_id, child_path(object_path, name),
                 "registered widget factory exposes no live config adapter");
        }
        try {
            widget.properties().assign_config(name, member.value());
        } catch (const std::exception& error) {
            fail(widget_id, child_path(object_path, name), error.what());
        }
    }
}

std::vector<tags::TagAssignment> config_tags(const json& config,
                                             std::string_view widget_id,
                                             std::string_view object_path) {
    std::vector<tags::TagAssignment> result;
    for (const std::string member : {"tags", "classes"}) {
        const auto values = config.find(member);
        if (values == config.end()) {
            continue;
        }
        if (!values->is_array()) {
            fail(widget_id, child_path(object_path, member),
                 "expected an array");
        }
        for (std::size_t index = 0; index < values->size(); ++index) {
            if (!(*values)[index].is_string()) {
                fail(widget_id,
                     child_path(object_path, member) + "/" +
                         std::to_string(index),
                     "expected a tag string");
            }
            try {
                tags::Tag tag =
                    tags::Tag::parse((*values)[index].get<std::string>(),
                                     child_path(object_path, member) + "/" +
                                         std::to_string(index));
                tags::validate_assignment(tag, tags::Provenance::Config);
                const tags::TagAssignment assignment{std::move(tag),
                                                     tags::Provenance::Config};
                if (std::find(result.begin(), result.end(), assignment) ==
                    result.end()) {
                    result.push_back(assignment);
                }
            } catch (const std::exception& error) {
                fail(widget_id,
                     child_path(object_path, member) + "/" +
                         std::to_string(index),
                     error.what());
            }
        }
    }
    return result;
}

data::Model& referenced_model(const json& config, std::string_view member,
                              const data::ModelRegistry* models,
                              std::string_view widget_id,
                              std::string_view object_path) {
    if (models == nullptr) {
        fail(widget_id, child_path(object_path, member),
             "requires a constructed application model graph");
    }
    const std::string reference =
        required_string(config, member, widget_id, object_path);
    if (reference.rfind("model:", 0) != 0) {
        fail(widget_id, child_path(object_path, member),
             "expected a model: reference");
    }
    const std::string id = reference.substr(6);
    data::Model* model = models->lookup(id);
    if (model == nullptr) {
        fail(widget_id, child_path(object_path, member),
             "reference does not name a constructed whole model");
    }
    return *model;
}

std::unique_ptr<Widget> create_planned_widget(
    std::string_view type, const WidgetRegistration& registration,
    WidgetConfig config, const json& config_value,
    RuntimeWidgetServices services, std::string_view widget_id,
    std::string_view object_path, bool& injected_model) {
    injected_model = false;
    if (type == "progress-bar" && config_value.contains("model")) {
        if (registration.origin != "core" ||
            registration.type_name != "ProgressBar") {
            fail(widget_id, object_path,
                 "overridden progress-bar factory exposes no model-binding "
                 "adapter");
        }
        data::Model& model = referenced_model(
            config_value, "model", services.models, widget_id, object_path);
        if (dynamic_cast<data::ScalarModel*>(&model) == nullptr) {
            fail(widget_id, child_path(object_path, "model"),
                 "progress-bar requires a scalar model");
        }
        injected_model = true;
    }
    if ((type == "text-view" && config_value.contains("model")) ||
        (type == "markdown-view" && config_value.contains("source"))) {
        const bool markdown = type == "markdown-view";
        const std::string member = markdown ? "source" : "model";
        if (registration.origin != "core" ||
            registration.type_name != (markdown ? "MarkdownView" : "TextView")) {
            fail(widget_id, object_path, "overridden " + std::string(type) +
                 " factory exposes no model-binding adapter");
        }
        data::Model& model = referenced_model(
            config_value, member, services.models, widget_id, object_path);
        if (dynamic_cast<data::StreamModel*>(&model) == nullptr) {
            fail(widget_id, child_path(object_path, member),
                 std::string(type) + " requires a stream model");
        }
        injected_model = true;
    }
    if (type == "list-view" &&
        (config_value.contains("model") || config_value.contains("items"))) {
        if (registration.origin != "core" ||
            registration.type_name != "ListView") {
            fail(widget_id, object_path,
                 "overridden list-view factory exposes no model-injection "
                 "adapter");
        }
        if (config_value.contains("model") && config_value.contains("items") &&
            config_value.at("model") != config_value.at("items")) {
            fail(widget_id, object_path,
                 "list-view model and items references disagree");
        }
        const std::string member =
            config_value.contains("model") ? "model" : "items";
        data::Model& model = referenced_model(
            config_value, member, services.models, widget_id, object_path);
        auto* list = dynamic_cast<data::KeyedListModel*>(&model);
        if (list == nullptr) {
            fail(widget_id, child_path(object_path, member),
                 "list-view requires a keyed-list model");
        }
        if (config_value.contains("row_key")) {
            const std::string key = required_string(config_value, "row_key",
                                                    widget_id, object_path);
            if (key != list->declared_key()) {
                fail(widget_id, child_path(object_path, "row_key"),
                     "does not match the referenced model key '" +
                         list->declared_key() + "'");
            }
        }
        injected_model = true;
        return std::make_unique<widgets::ListView>(std::move(config), *list);
    }
    if (type == "table" && config_value.contains("model")) {
        if (registration.origin != "core" ||
            registration.type_name != "Table") {
            fail(widget_id, object_path,
                 "overridden table factory exposes no model-injection adapter");
        }
        data::Model& model = referenced_model(
            config_value, "model", services.models, widget_id, object_path);
        auto* table = dynamic_cast<data::TableModel*>(&model);
        if (table == nullptr) {
            fail(widget_id, child_path(object_path, "model"),
                 "table requires a table model");
        }
        if (config_value.contains("row_key")) {
            const std::string key = required_string(config_value, "row_key",
                                                    widget_id, object_path);
            if (key != table->declared_key()) {
                fail(widget_id, child_path(object_path, "row_key"),
                     "does not match the referenced model key '" +
                         table->declared_key() + "'");
            }
        }
        injected_model = true;
        return std::make_unique<widgets::Table>(std::move(config), *table);
    }
    if (type == "tree-view" && config_value.contains("nodes")) {
        if (registration.origin != "core" ||
            registration.type_name != "TreeView") {
            fail(widget_id, object_path,
                 "overridden tree-view factory exposes no model-injection "
                 "adapter");
        }
        data::Model& model = referenced_model(
            config_value, "nodes", services.models, widget_id, object_path);
        auto* tree = dynamic_cast<data::TreeModel*>(&model);
        if (tree == nullptr) {
            fail(widget_id, child_path(object_path, "nodes"),
                 "tree-view requires a tree model");
        }
        if (config_value.contains("node_key")) {
            const std::string key = required_string(config_value, "node_key",
                                                    widget_id, object_path);
            if (key != tree->node_key_field()) {
                fail(widget_id, child_path(object_path, "node_key"),
                     "does not match the referenced model key '" +
                         tree->node_key_field() + "'");
            }
        }
        injected_model = true;
        return std::make_unique<widgets::TreeView>(std::move(config), *tree);
    }
    if (type == "tree-view" && config_value.contains("node_key")) {
        if (registration.origin != "core" ||
            registration.type_name != "TreeView") {
            fail(widget_id, object_path,
                 "overridden tree-view factory exposes no node-key adapter");
        }
        injected_model = true;
        return std::make_unique<widgets::TreeView>(
            std::move(config),
            required_string(config_value, "node_key", widget_id, object_path));
    }
    if ((type == "select" || type == "menu" || type == "command-palette") &&
        config_value.contains("items")) {
        const std::string expected = type == "select" ? "Select"
                                     : type == "menu" ? "Menu"
                                                      : "CommandPalette";
        if (registration.origin != "core" ||
            registration.type_name != expected) {
            fail(widget_id, object_path,
                 "overridden " + std::string(type) +
                     " factory exposes no keyed-list injection adapter");
        }
        data::Model& model = referenced_model(
            config_value, "items", services.models, widget_id, object_path);
        auto* list = dynamic_cast<data::KeyedListModel*>(&model);
        if (list == nullptr) {
            fail(widget_id, child_path(object_path, "items"),
                 std::string(type) + " requires a keyed-list items model");
        }
        injected_model = true;
        if (type == "select") {
            return std::make_unique<widgets::Select>(std::move(config), *list);
        }
        if (type == "menu") {
            return std::make_unique<widgets::Menu>(std::move(config), *list);
        }
        return std::make_unique<widgets::CommandPalette>(std::move(config),
                                                         *list);
    }
    return registration.configured_factory(std::move(config));
}

} // namespace

RuntimeConstructionError::RuntimeConstructionError(std::string widget_id,
                                                   std::string object_path,
                                                   std::string detail)
    : Error(
          error_message(widget_id, object_path, std::move(detail)), [&] {
        Error::Options options;
        options.code = "config.error";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      widget_id_(std::move(widget_id)), object_path_(std::move(object_path)) {}

Widget* RuntimeWidgetForest::find(std::string_view id) const {
    const auto found = widgets_.find(std::string(id));
    return found == widgets_.end() ? nullptr : found->second;
}

RuntimeView* RuntimeWidgetForest::find_view(std::string_view id) {
    const auto found =
        std::find_if(views_.begin(), views_.end(),
                     [id](const RuntimeView& view) { return view.id == id; });
    return found == views_.end() ? nullptr : &*found;
}

const RuntimeView* RuntimeWidgetForest::find_view(std::string_view id) const {
    const auto found =
        std::find_if(views_.begin(), views_.end(),
                     [id](const RuntimeView& view) { return view.id == id; });
    return found == views_.end() ? nullptr : &*found;
}

std::vector<std::string> RuntimeWidgetForest::widget_ids() const {
    std::vector<std::string> ids;
    ids.reserve(widgets_.size());
    for (const auto& [id, widget] : widgets_) {
        (void)widget;
        ids.push_back(id);
    }
    return ids;
}

RuntimeWidgetForest instantiate_widget_forest(const ConstructionPlan& plan,
                                              const WidgetRegistry& registry,
                                              RuntimeWidgetServices services) {
    RuntimeWidgetForest result;
    if (!plan.value.is_object()) {
        fail({}, {}, "construction plan must be an object");
    }
    const auto views = plan.value.find("views");
    const auto widgets = plan.value.find("widgets");
    if (views == plan.value.end() || !views->is_array()) {
        fail({}, "/views", "construction plan views must be an array");
    }
    if (widgets == plan.value.end() || !widgets->is_array()) {
        fail({}, "/widgets", "construction plan widgets must be an array");
    }

    ThemeCache themes;
    tags::TypeRegistry types;
    for (const auto& name : registry.names()) {
        if (const auto* entry = registry.lookup(name)) {
            (void)types.register_type(entry->type_name);
        }
    }
    std::map<std::string, RuntimeView*> views_by_id;
    std::map<std::string, std::vector<std::string>> expected_roots;
    result.views_.reserve(views->size());
    for (std::size_t index = 0; index < views->size(); ++index) {
        const json& planned = (*views)[index];
        const std::string path = "/views/" + std::to_string(index);
        if (!planned.is_object()) {
            fail({}, path, "planned view must be an object");
        }
        RuntimeView view;
        view.id = required_string(planned, "id", {}, path);
        const auto focus = planned.find("focus_entry");
        if (focus != planned.end() && !focus->is_null()) {
            if (!focus->is_string()) {
                fail({}, child_path(path, "focus_entry"),
                     "expected a string or null");
            }
            view.focus_entry = focus->get<std::string>();
        }
        const auto roots = planned.find("roots");
        if (roots == planned.end() || !roots->is_array()) {
            fail({}, child_path(path, "roots"),
                 "planned view roots must be an array");
        }
        std::vector<std::string> root_ids;
        root_ids.reserve(roots->size());
        for (std::size_t root = 0; root < roots->size(); ++root) {
            if (!(*roots)[root].is_string()) {
                fail({}, child_path(path, "roots") + "/" + std::to_string(root),
                     "planned root id must be a string");
            }
            root_ids.push_back((*roots)[root].get<std::string>());
        }
        result.views_.push_back(std::move(view));
        RuntimeView& stored = result.views_.back();
        if (!views_by_id.emplace(stored.id, &stored).second) {
            fail({}, path, "duplicate planned view id '" + stored.id + "'");
        }
        expected_roots.emplace(stored.id, std::move(root_ids));
    }

    std::map<std::string, std::string> widget_views;
    for (std::size_t index = 0; index < widgets->size(); ++index) {
        const json& planned = (*widgets)[index];
        const std::string plan_path = "/widgets/" + std::to_string(index);
        if (!planned.is_object()) {
            fail({}, plan_path, "planned widget must be an object");
        }
        const std::string id = required_string(planned, "id", {}, plan_path);
        const std::string type =
            required_string(planned, "type", id, plan_path);
        const std::string view_id =
            required_string(planned, "view", id, plan_path);
        const std::string object_path = planned.value("object_path", plan_path);
        const auto view = views_by_id.find(view_id);
        if (view == views_by_id.end()) {
            fail(id, object_path,
                 "references unknown planned view '" + view_id + "'");
        }
        if (result.widgets_.count(id) != 0) {
            fail(id, object_path, "duplicate widget id in construction plan");
        }
        const WidgetRegistration* registration = registry.lookup(type);
        if (registration == nullptr) {
            fail(id, object_path,
                 "widget type '" + type + "' is not registered");
        }
        if (!registration->configured_factory) {
            fail(id, object_path,
                 "widget type '" + type +
                     "' has no config-aware declarative factory");
        }
        const auto config_value = planned.find("config");
        if (config_value == planned.end() || !config_value->is_object()) {
            fail(id, child_path(object_path, "config"),
                 "planned widget config must be an object");
        }
        WidgetConfig config;
        configure_constraints(config, *config_value, id, object_path);
        config.id = id;
        config.id_provenance = tags::Provenance::Config;
        config.type_name = registration->type_name;
        config.focusable = planned.value("focusable", false);
        config.tags = config_tags(*config_value, id, object_path);
        config.source_location =
            source_location(planned.value("source", json{}));

        std::unique_ptr<Widget> widget;
        bool injected_model = false;
        try {
            widget = create_planned_widget(
                type, *registration, std::move(config), *config_value, services,
                id, object_path, injected_model);
        } catch (const RuntimeConstructionError&) {
            throw;
        } catch (const std::exception& error) {
            fail(id, object_path,
                 "registered factory for '" + type +
                     "' failed: " + error.what());
        }
        if (widget == nullptr) {
            fail(id, object_path,
                 "registered factory for '" + type + "' returned null");
        }
        if (widget->id() != id) {
            fail(id, object_path,
                 "registered factory did not preserve the validated widget "
                 "id");
        }
        if (widget->type_name() != registration->type_name) {
            fail(id, object_path,
                 "registered factory produced type spelling '" +
                     std::string(widget->type_name()) + "' instead of '" +
                     registration->type_name + "'");
        }
        try {
            apply_widget_config(*widget, *config_value, type, id, object_path,
                                injected_model);
            // Rules refer to the final column set, including explicit overrides.
            configure_appearance(*widget, *config_value, plan.value, id, object_path,
                                 types, themes);
            if (services.builder_persistence != nullptr) {
                const auto restored = services.builder_persistence->find(id);
                if (restored != services.builder_persistence->end()) {
                    if (!restored->second.is_object()) {
                        fail(id, object_path,
                             "builder persistence values must be an object");
                    }
                    for (auto field = restored->second.begin();
                         field != restored->second.end(); ++field) {
                        widget->restore_persistence_field(field.key(),
                                                          field.value());
                    }
                }
            }
        } catch (const RuntimeConstructionError&) {
            throw;
        } catch (const std::exception& error) {
            fail(id, object_path, error.what());
        }

        Widget* raw = widget.get();
        const auto parent = planned.find("parent");
        const std::string relation = planned.value("relation", "");
        if (parent == planned.end() || parent->is_null()) {
            if (relation.rfind("root-slot:", 0) == 0) {
                fail(id, object_path,
                     "named view-slot attachment requires a registered slot "
                     "adapter; plain Widget roots cannot represent it");
            }
            const std::string expected =
                "root:" + std::to_string(view->second->roots.size());
            if (relation != expected) {
                fail(id, object_path,
                     "planned root relation must be '" + expected + "'");
            }
            view->second->roots.push_back(std::move(widget));
        } else {
            if (!parent->is_string()) {
                fail(id, object_path,
                     "planned parent must be a string or null");
            }
            const std::string parent_id = parent->get<std::string>();
            Widget* parent_widget = result.find(parent_id);
            if (parent_widget == nullptr) {
                fail(id, object_path,
                     "parent '" + parent_id +
                         "' must precede its child in the construction plan");
            }
            if (widget_views.at(parent_id) != view_id) {
                fail(id, object_path,
                     "parent '" + parent_id + "' belongs to a different view");
            }
            if (relation == "slot:body") {
                auto* dialog = dynamic_cast<widgets::Dialog*>(parent_widget);
                if (dialog == nullptr) {
                    fail(id, object_path,
                         "dialog body relation requires a Dialog parent");
                }
                try {
                    dialog->set_body_widget(std::move(widget));
                } catch (const std::exception& error) {
                    fail(id, object_path,
                         "cannot attach dialog body to parent '" + parent_id +
                             "': " + error.what());
                }
                result.widgets_.emplace(id, raw);
                widget_views.emplace(id, view_id);
                continue;
            }
            if (relation.rfind("slot:", 0) == 0) {
                fail(id, object_path,
                     "named-slot attachment requires a registered slot "
                     "adapter; plain Widget children cannot represent it");
            }
            const std::string expected =
                "child:" + std::to_string(parent_widget->child_count());
            if (relation != expected) {
                fail(id, object_path,
                     "planned child relation must be '" + expected + "'");
            }
            try {
                parent_widget->add_child(std::move(widget));
            } catch (const std::exception& error) {
                fail(id, object_path,
                     "cannot attach to parent '" + parent_id +
                         "': " + error.what());
            }
        }
        result.widgets_.emplace(id, raw);
        widget_views.emplace(id, view_id);
    }

    for (const RuntimeView& view : result.views_) {
        std::vector<std::string> actual_roots;
        actual_roots.reserve(view.roots.size());
        for (const auto& root : view.roots) {
            actual_roots.emplace_back(root->id());
        }
        if (actual_roots != expected_roots.at(view.id)) {
            fail({}, "/views",
                 "constructed roots for view '" + view.id +
                     "' do not match its planned roots");
        }
        if (view.focus_entry.has_value()) {
            const auto target = widget_views.find(*view.focus_entry);
            if (target == widget_views.end()) {
                fail({}, "/views",
                     "focus entry '" + *view.focus_entry +
                         "' does not name a constructed widget");
            }
            if (target->second != view.id) {
                fail({}, "/views",
                     "focus entry '" + *view.focus_entry +
                         "' belongs to a different view");
            }
        }
    }
    return result;
}

} // namespace avui::config

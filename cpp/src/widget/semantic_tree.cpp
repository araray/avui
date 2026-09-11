#include <avui/widget/semantic_tree.hpp>

#include <array>
#include <cmath>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/core/state.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui {
namespace {

using Json = nlohmann::json;

constexpr std::array<std::pair<std::string_view, std::string_view>, 9>
    kVirtualCollections{{
        {"headers", "column-header"},
        {"rows", "row"},
        {"cells", "cell"},
        {"options", "option"},
        {"items", "treeitem"},
        {"children", "group"},
        {"blocks", "article"},
        {"notifications", "status"},
        {"fields", "status"},
    }};

std::string json_text(const Json& record, std::string_view key,
                      std::string fallback = {}) {
    const auto found = record.find(std::string(key));
    return found != record.end() && found->is_string()
               ? found->get<std::string>()
               : std::move(fallback);
}

bool boolean(const Json& record, std::string_view key, bool fallback = false) {
    const auto found = record.find(std::string(key));
    return found != record.end() && found->is_boolean()
               ? found->get<bool>()
               : fallback;
}

Json number(const Json& value) {
    if (value.is_number_float()) {
        return std::isfinite(value.get<double>()) ? value : Json(nullptr);
    }
    return value.is_number_integer() || value.is_number_unsigned()
               ? value
               : Json(nullptr);
}

Json scalar(const Json& value) {
    if (value.is_null() || value.is_string() || value.is_boolean() ||
        value.is_number_integer() || value.is_number_unsigned()) {
        return value;
    }
    if (value.is_number_float() && std::isfinite(value.get<double>())) {
        return value;
    }
    return nullptr;
}

const Json& field(const Json& record, std::string_view key) {
    static const Json missing;
    const auto found = record.find(std::string(key));
    return found == record.end() ? missing : *found;
}

Json relation(const Json& record,
              std::initializer_list<std::string_view> keys) {
    Json output = Json::array();
    for (const std::string_view key : keys) {
        const Json& value = field(record, key);
        if (value.is_string()) {
            output.push_back(value);
            return output;
        }
        if (!value.is_array()) {
            continue;
        }
        for (const auto& entry : value) {
            if (entry.is_string()) {
                output.push_back(entry);
            }
        }
        return output;
    }
    return output;
}

bool interaction_has(const Json& inspection, std::string_view state) {
    const Json& interaction = field(inspection, "interaction");
    if (!interaction.is_object()) {
        return false;
    }
    for (const auto& entry : interaction) {
        if (entry.is_string() && entry.get<std::string>() == state) {
            return true;
        }
    }
    return false;
}

bool nested_bool(const Json& inspection, std::string_view key) {
    for (const auto& entry : inspection) {
        if (entry.is_object() && boolean(entry, key)) {
            return true;
        }
    }
    return false;
}

Json value_range(const Json& record) {
    const Json minimum = number(field(record, "min"));
    const Json maximum = number(field(record, "max"));
    Json current = number(field(record, "current"));
    if (current.is_null()) {
        current = number(field(record, "value"));
    }
    if (minimum.is_null() && maximum.is_null() && current.is_null()) {
        return nullptr;
    }
    return {{"min", minimum}, {"max", maximum}, {"current", current}};
}

Json table_coordinates(const Json& record) {
    return {
        {"rowIndex", number(field(record, "row_index"))},
        {"columnIndex", number(field(record, "column_index"))},
        {"rowCount", number(field(record, "row_count"))},
        {"columnCount", number(field(record, "column_count"))},
    };
}

std::string accessible_name(const Json& record) {
    for (const std::string_view key : {"name", "label", "title", "text",
                                       "key"}) {
        const Json& selected = field(record, key);
        if (selected.is_string()) {
            return selected.get<std::string>();
        }
    }
    return {};
}

Json virtual_children(const Json& record, const std::string& parent_id,
                      bool inherited_enabled);

Json virtual_node(const Json& record, std::string node_id,
                  std::string_view fallback_role, bool inherited_enabled) {
    std::string description = json_text(record, "description");
    if (description.empty()) {
        description = json_text(record, "error");
    }
    Json value = scalar(field(record, "value"));
    if (value.is_null()) {
        value = scalar(field(record, "value_text"));
    }
    const Json& error = field(record, "error");
    const bool has_error = !error.is_null() && error != "" && error != false;
    const std::string role =
        json_text(record, "role", std::string(fallback_role));
    const std::string child_parent = node_id;
    return {
        {"id", std::move(node_id)},
        {"widgetAddress", nullptr},
        {"role", role},
        {"name", accessible_name(record)},
        {"description", description.empty() ? Json(nullptr) : Json(description)},
        {"value", std::move(value)},
        {"valueRange", value_range(record)},
        {"states",
         {{"enabled", boolean(record, "enabled", inherited_enabled)},
          {"focused", boolean(record, "focused") || boolean(record, "cursor")},
          {"selected", boolean(record, "selected")},
          {"checked", boolean(record, "checked")},
          {"expanded", boolean(record, "expanded")},
          {"invalid", boolean(record, "invalid") || has_error},
          {"busy", boolean(record, "busy")},
          {"modal", boolean(record, "modal")}}},
        {"relationships",
         {{"labelledBy",
           relation(record, {"labelled_by", "labelled-by", "labelledBy"})},
          {"describedBy",
           relation(record,
                    {"described_by", "described-by", "describedBy"})}}},
        {"table", table_coordinates(record)},
        {"children",
         virtual_children(record, child_parent, inherited_enabled)},
    };
}

Json virtual_children(const Json& record, const std::string& parent_id,
                      bool inherited_enabled) {
    Json output = Json::array();
    for (const auto& [collection, fallback_role] : kVirtualCollections) {
        const Json& entries = field(record, collection);
        if (!entries.is_array()) {
            continue;
        }
        std::size_t index = 0;
        for (const auto& entry : entries) {
            if (entry.is_object()) {
                output.push_back(virtual_node(
                    entry, parent_id + "/" + std::string(collection) + "/" +
                               std::to_string(index),
                    fallback_role, inherited_enabled));
            }
            ++index;
        }
    }
    return output;
}

std::size_t count_nodes(const Json& roots) {
    std::size_t total = 0;
    std::vector<const Json*> stack;
    for (const auto& root : roots) {
        stack.push_back(&root);
    }
    while (!stack.empty()) {
        const Json* selected = stack.back();
        stack.pop_back();
        if (!selected->is_object()) {
            continue;
        }
        ++total;
        const Json& children = field(*selected, "children");
        if (children.is_array()) {
            for (const auto& child : children) {
                stack.push_back(&child);
            }
        }
    }
    return total;
}

} // namespace

SemanticTree::SemanticTree(const WidgetTree& tree) : tree_(&tree) {
    constexpr std::string_view suffix = "/widget/";
    const std::string& prefix = tree.address_prefix();
    const std::size_t view_marker = prefix.rfind("/view/");
    if (prefix.size() < suffix.size() ||
        prefix.compare(prefix.size() - suffix.size(), suffix.size(), suffix) !=
            0 ||
        view_marker == std::string::npos) {
        throw std::invalid_argument(
            "semantic tree requires a canonical view widget scope");
    }
    view_address_ = prefix.substr(0, prefix.size() - suffix.size());
    const std::string encoded_view =
        view_address_.substr(view_marker + std::string_view("/view/").size());
    address_ = view_address_.substr(0, view_marker) + "/semantree/" +
               encoded_view;
}

Json SemanticTree::widget_node(const Widget& widget) const {
    const Json inspection = widget.inspect();
    const Json& raw_accessibility = field(inspection, "accessibility");
    const Json empty = Json::object();
    const Json& accessibility =
        raw_accessibility.is_object() ? raw_accessibility : empty;

    std::string role = json_text(accessibility, "role");
    if (role.empty()) {
        role = json_text(inspection, "style_role", "generic");
    }
    std::string name = accessible_name(accessibility);
    if (name.empty()) {
        name = json_text(inspection, "accessible_name");
    }
    const std::string description = json_text(accessibility, "description");
    Json value = scalar(field(accessibility, "value"));
    if (value.is_null()) {
        value = scalar(field(accessibility, "value_text"));
    }
    Json range = value_range(accessibility);
    if (role == "progressbar") {
        const Json& progress = field(inspection, "progress_bar");
        if (progress.is_object()) {
            value = scalar(field(progress, "value"));
            range = value_range(progress);
        }
    }

    const bool enabled = boolean(accessibility, "enabled",
                                 widget.enablement() == Enablement::ENABLED);
    Json children = virtual_children(accessibility, widget.address(), enabled);
    for (std::size_t index = 0; index < widget.child_count(); ++index) {
        const Widget* child = widget.child_widget(index);
        if (child != nullptr && child->visibility() == Visibility::VISIBLE) {
            children.push_back(widget_node(*child));
        }
    }
    return {
        {"id", widget.address()},
        {"widgetAddress", widget.address()},
        {"role", std::move(role)},
        {"name", std::move(name)},
        {"description", description.empty() ? Json(nullptr) : Json(description)},
        {"value", std::move(value)},
        {"valueRange", std::move(range)},
        {"states",
         {{"enabled", enabled},
          {"focused", tree_->focus_state(widget) == Focus::FOCUSED},
          {"selected", boolean(accessibility, "selected") ||
                           interaction_has(inspection, "selected")},
          {"checked", boolean(accessibility, "checked") ||
                          interaction_has(inspection, "checked")},
          {"expanded", boolean(accessibility, "expanded") ||
                           interaction_has(inspection, "expanded")},
          {"invalid", boolean(accessibility, "invalid") ||
                          interaction_has(inspection, "invalid") ||
                          widget.availability() == Availability::ERROR},
          {"busy", boolean(accessibility, "busy") ||
                       nested_bool(inspection, "busy") ||
                       widget.availability() == Availability::LOADING},
          {"modal", boolean(accessibility, "modal")}}},
        {"relationships",
         {{"labelledBy",
           relation(accessibility,
                    {"labelled_by", "labelled-by", "labelledBy"})},
          {"describedBy",
           relation(accessibility,
                    {"described_by", "described-by", "describedBy"})}}},
        {"table", table_coordinates(accessibility)},
        {"children", std::move(children)},
    };
}

Json SemanticTree::snapshot() const {
    Json roots = Json::array();
    for (Widget* root : tree_->base_roots()) {
        if (root->visibility() == Visibility::VISIBLE) {
            roots.push_back(widget_node(*root));
        }
    }
    for (Widget* root : tree_->overlay_roots()) {
        if (root->visibility() == Visibility::VISIBLE) {
            roots.push_back(widget_node(*root));
        }
    }
    const std::size_t total = count_nodes(roots);
    return {
        {"$schema", kSemanticTreeSchema},
        {"address", address_},
        {"viewAddress", view_address_},
        {"nodeCount", total},
        {"roots", std::move(roots)},
    };
}

std::string SemanticTree::serialize() const { return snapshot().dump(); }

} // namespace avui

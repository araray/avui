// Registered declarative schemas for the core widget catalog.
#include <avui/widgets/builtins.hpp>

#include <cstdint>
#include <initializer_list>
#include <map>
#include <string>
#include <string_view>
#include <utility>

namespace avui::widgets {
namespace {

using json = nlohmann::json;

json defaulted(json rule, json value) {
    rule["default"] = std::move(value);
    return rule;
}

json string_rule() { return {{"type", "string"}}; }

json nonempty_string() { return {{"type", "string"}, {"minLength", 1}}; }

json boolean_rule(bool initial) {
    return defaulted({{"type", "boolean"}}, initial);
}

json integer_rule(std::int64_t initial, std::int64_t minimum = 0) {
    return defaulted({{"type", "integer"}, {"minimum", minimum}}, initial);
}

json number_rule(double initial) {
    return defaulted({{"type", "number"}}, initial);
}

json enum_rule(std::initializer_list<const char*> choices,
               std::string initial) {
    json values = json::array();
    for (const char* choice : choices) {
        values.push_back(choice);
    }
    return defaulted({{"enum", std::move(values)}}, std::move(initial));
}

json string_array() {
    return {
        {"type", "array"}, {"items", nonempty_string()}, {"uniqueItems", true}};
}

json extension_pattern() { return {{"^x-[A-Za-z0-9][A-Za-z0-9._-]*$", true}}; }

json common_properties(std::string_view name) {
    return {
        {"type", {{"const", std::string(name)}}},
        {"id",
         {{"type", "string"}, {"pattern", "^[A-Za-z][A-Za-z0-9._/-]{0,127}$"}}},
        {"tags", string_array()},
        {"classes", string_array()},
        {"constraints", {{"type", "object"}}},
        {"style", {{"type", "object"}}},
        {"theme", nonempty_string()}};
}

void add_composition(json& properties) {
    properties["children"] = {{"type", "array"}};
    properties["slots"] = {{"type", "object"}};
}

json widget_schema(std::string name, json specific, bool container = false) {
    json properties = common_properties(name);
    if (container) {
        add_composition(properties);
    }
    for (auto property = specific.begin(); property != specific.end();
         ++property) {
        properties[property.key()] = property.value();
    }
    return {{"$schema", "https://json-schema.org/draft/2020-12/schema"},
            {"$id", "avui.widget/" + name + ".config/v1"},
            {"title", "AVUI " + name + " widget config"},
            {"type", "object"},
            {"properties", std::move(properties)},
            {"patternProperties", extension_pattern()},
            {"additionalProperties", false},
            {"required", {"type", "id"}}};
}

json model_reference() { return nonempty_string(); }

json length_array() {
    return {{"type", "array"},
            {"items", {{"type", {"integer", "string", "object"}}}}};
}

json label_schema() {
    return widget_schema(
        "label",
        {{"text", defaulted(string_rule(), "")},
         {"align", enum_rule({"left", "center", "right"}, "left")},
         {"ellipsis", enum_rule({"end", "start", "middle", "none"}, "end")},
         {"max_length", integer_rule(0)},
         {"selectable", boolean_rule(false)},
         {"marquee", boolean_rule(false)},
         {"marquee_speed",
          defaulted({{"type", "number"}, {"exclusiveMinimum", 0}}, 5.0)},
         {"marquee_gap", integer_rule(2)},
         {"marquee_mode", enum_rule({"loop", "bounce"}, "loop")}});
}

json button_schema() {
    return widget_schema(
        "button",
        {{"text", defaulted(string_rule(), "")},
         {"command", defaulted(string_rule(), "")},
         {"command_args", defaulted({{"type", "object"}}, json::object())},
         {"variant", enum_rule({"default", "primary", "danger"}, "default")},
         {"confirm", defaulted(string_rule(), "")},
         {"disabled", boolean_rule(false)}});
}

json text_input_schema() {
    return widget_schema(
        "text-input",
        {{"value", defaulted(string_rule(), "")},
         {"placeholder", defaulted(string_rule(), "")},
         {"read_only", boolean_rule(false)},
         {"password", boolean_rule(false)},
         {"validate", defaulted(string_rule(), "")},
         {"max_length", integer_rule(0)},
         {"mode", enum_rule({"controlled", "uncontrolled"}, "uncontrolled")}});
}

json text_area_schema() {
    return widget_schema(
        "text-area",
        {{"wrap", enum_rule({"none", "char", "word"}, "word")},
         {"align", enum_rule({"left", "center", "right"}, "left")},
         {"line_numbers", boolean_rule(false)},
         {"selectable", boolean_rule(true)},
         {"highlight", defaulted({{"type", "array"}}, json::array())},
         {"buffer", {{"type", {"string", "object"}}}}});
}

json text_view_schema() {
    return widget_schema(
        "text-view",
        {{"model", model_reference()},
         {"wrap", enum_rule({"none", "char", "word"}, "word")},
         {"align", enum_rule({"left", "center", "right"}, "left")},
         {"follow", boolean_rule(false)},
         {"line_numbers", boolean_rule(false)},
         {"parse_ansi", boolean_rule(false)},
         {"selectable", boolean_rule(true)},
         {"highlight", defaulted({{"type", "array"}}, json::array())},
         {"buffer", {{"type", {"string", "object"}}}}});
}

json progress_bar_schema() {
    return widget_schema(
        "progress-bar",
        {{"model", model_reference()},
         {"min", number_rule(0.0)},
         {"max", number_rule(100.0)},
         {"value", number_rule(0.0)},
         {"clamp_policy", enum_rule({"clamp", "error"}, "clamp")},
         {"indeterminate", boolean_rule(false)},
         {"label", defaulted(string_rule(), "")},
         {"formatter", defaulted(string_rule(), "")},
         {"orientation", enum_rule({"horizontal"}, "horizontal")}});
}

json list_view_schema() {
    return widget_schema(
        "list-view",
        {{"model", model_reference()},
         {"items", model_reference()},
         {"row_key", nonempty_string()},
         {"selection", enum_rule({"none", "single", "multi"}, "single")},
         {"sort", enum_rule({"none", "asc", "desc", "natural"}, "none")},
         {"filter", defaulted(string_rule(), "")},
         {"filter_mode",
          enum_rule({"regex", "substring", "fuzzy"}, "substring")},
         {"filter_case",
          enum_rule({"smart", "sensitive", "insensitive"}, "smart")},
         {"show_count", boolean_rule(false)},
         {"empty_text", defaulted(string_rule(), "(empty)")},
         {"item_renderer", defaulted(string_rule(), "")}});
}

json table_schema() {
    return widget_schema(
        "table",
        {{"model", model_reference()},
         {"columns", defaulted({{"type", "array"}}, json::array())},
         {"header", boolean_rule(true)},
         {"grid", boolean_rule(false)},
         {"zebra", boolean_rule(false)},
         {"selection", enum_rule({"none", "row", "multi_row", "cell"}, "row")},
         {"sort", defaulted({{"type", "array"}}, json::array())},
         {"filter", {{"type", {"string", "object"}}}},
         {"filter_mode", enum_rule({"substring", "regex"}, "substring")},
         {"pin_columns",
          defaulted({{"type", "integer"}, {"minimum", 0}, {"maximum", 4096}},
                    0)},
         {"row_key", nonempty_string()},
         {"show_counts", boolean_rule(false)},
         {"renderers", defaulted({{"type", "object"}}, json::object())},
         {"row_renderer", defaulted(string_rule(), "")},
         {"extra_cells", enum_rule({"ignore", "surface"}, "ignore")}});
}

json stack_schema() {
    return widget_schema(
        "stack",
        {{"axis", enum_rule({"vertical", "horizontal"}, "vertical")},
         {"gap", integer_rule(0)},
         {"cross_fill", boolean_rule(true)},
         {"tracks", defaulted(length_array(), json::array())}},
        true);
}

json dock_schema() {
    json edge = {{"enum", {"top", "bottom", "left", "right", "fill"}}};
    return widget_schema(
        "dock",
        {{"edges", defaulted({{"type", "array"}, {"items", std::move(edge)}},
                             json::array())},
         {"extents", defaulted(length_array(), json::array())}},
        true);
}

json overlay_schema() {
    json placement = {{"type", "object"},
                      {"properties",
                       {{"x", {{"type", "integer"}}},
                        {"y", {{"type", "integer"}}},
                        {"width", {{"type", "integer"}, {"minimum", 0}}},
                        {"height", {{"type", "integer"}, {"minimum", 0}}}}},
                      {"additionalProperties", false},
                      {"required", {"x", "y", "width", "height"}}};
    return widget_schema(
        "overlay",
        {{"placements",
          defaulted({{"type", "array"}, {"items", std::move(placement)}},
                    json::array())}},
        true);
}

json scroll_view_schema() {
    return widget_schema("scroll-view",
                         {{"scroll_x", boolean_rule(false)},
                          {"scroll_y", boolean_rule(true)},
                          {"offset_x", integer_rule(0)},
                          {"offset_y", integer_rule(0)}},
                         true);
}

} // namespace

const std::map<std::string, nlohmann::json>& builtin_widget_config_schemas() {
    static const std::map<std::string, json> schemas = {
        {"button", button_schema()},
        {"dock", dock_schema()},
        {"label", label_schema()},
        {"list-view", list_view_schema()},
        {"overlay", overlay_schema()},
        {"progress-bar", progress_bar_schema()},
        {"scroll-view", scroll_view_schema()},
        {"stack", stack_schema()},
        {"table", table_schema()},
        {"text-area", text_area_schema()},
        {"text-input", text_input_schema()},
        {"text-view", text_view_schema()},
    };
    return schemas;
}

} // namespace avui::widgets

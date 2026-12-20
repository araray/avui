// Registered declarative schemas for the core widget catalog.
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/form_controls.hpp>
#include <avui/widgets/status_surfaces.hpp>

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

json bindable(json rule) {
    rule["x-avui-binding"] = "read-write";
    return rule;
}

json writable(json rule) {
    rule["x-avui-binding"] = "write";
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

json animated_loading_properties() {
    // OBS-022: every schema whose widget renders presentation states
    // accepts the animated LOADING keys (the registry bounds names at
    // runtime; the schema stays a plain string so custom registered
    // spinners need no schema edit).
    return {
        {"animated_loading", bindable(boolean_rule(false))},
        {"spinner", bindable(defaulted(string_rule(), "dots"))},
    };
}

json loading_overlay_properties() {
    // AVUI-WID-056: the declarative loading overlay, on every container.
    return {
        {"loading", bindable(boolean_rule(false))},
        {"spinner", bindable(defaulted(string_rule(), "dots"))},
    };
}

json widget_schema(std::string name, json specific, bool container = false) {
    json properties = common_properties(name);
    if (container) {
        add_composition(properties);
        properties.update(loading_overlay_properties());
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
        {{"text", bindable(defaulted(string_rule(), ""))},
         {"align",
          bindable(enum_rule({"left", "center", "right"}, "left"))},
         {"ellipsis",
          bindable(enum_rule({"end", "start", "middle", "none"}, "end"))},
         {"max_length", bindable(integer_rule(0))},
         {"selectable", bindable(boolean_rule(false))},
         {"marquee", bindable(boolean_rule(false))},
         {"marquee_speed",
          bindable(defaulted(
              {{"type", "number"}, {"exclusiveMinimum", 0}}, 5.0))},
         {"marquee_gap", bindable(integer_rule(2))},
         {"marquee_mode",
          bindable(enum_rule({"loop", "bounce"}, "loop"))}});
}

json button_schema() {
    return widget_schema(
        "button",
        {{"text", bindable(defaulted(string_rule(), ""))},
         {"command", bindable(defaulted(string_rule(), ""))},
         {"command_args",
          bindable(defaulted({{"type", "object"}}, json::object()))},
         {"variant",
          bindable(enum_rule({"default", "primary", "danger"}, "default"))},
         {"confirm", bindable(defaulted(string_rule(), ""))},
         {"disabled", bindable(boolean_rule(false))}});
}

json dialog_schema() {
    json action = {
        {"type", "object"},
        {"properties",
         {{"label", {{"type", "string"}, {"maxLength", 4096}}},
          {"command", string_rule()},
          {"args", defaulted({{"type", "object"}}, json::object())},
          {"role",
           enum_rule({"ordinary", "default", "cancel"}, "ordinary")},
          {"variant",
           enum_rule({"default", "primary", "danger"}, "default")}}},
        {"additionalProperties", false},
    };
    return widget_schema(
        "dialog",
        {{"title", bindable(defaulted(string_rule(), ""))},
         {"body", bindable(defaulted(
                      {{"type", {"string", "object"}}}, ""))},
         {"actions",
          bindable(defaulted({{"type", "array"},
                              {"items", std::move(action)},
                              {"maxItems", 32}},
                             json::array()))},
         {"modal", bindable(boolean_rule(true))},
         {"dismiss_policy",
          bindable(enum_rule({"reject", "dismiss"}, "reject"))}});
}

json boolean_form_schema(std::string name) {
    return widget_schema(
        std::move(name),
        {{"checked", bindable(boolean_rule(false))},
         {"label", bindable(defaulted(string_rule(), ""))},
         {"command", bindable(defaulted(string_rule(), ""))},
         {"invalid", bindable(boolean_rule(false))},
         {"disabled", bindable(boolean_rule(false))}});
}

json radio_group_schema() {
    json option = {
        {"type", "object"},
        {"properties",
         {{"value",
           {{"type", "string"},
            {"minLength", 1},
            {"maxLength", kMaxRadioValueBytes}}},
          {"label",
           {{"type", "string"}, {"maxLength", kMaxFormLabelBytes}}},
          {"disabled", boolean_rule(false)}}},
        {"additionalProperties", false},
        {"required", {"value", "label"}}};
    return widget_schema(
        "radio-group",
        {{"label", bindable(defaulted(string_rule(), ""))},
         {"options",
          bindable(defaulted(
              {{"type", "array"},
               {"items", std::move(option)},
               {"maxItems", kMaxRadioOptions}},
              json::array()))},
         {"value",
          bindable(defaulted(
              {{"type", "string"}, {"maxLength", kMaxRadioValueBytes}},
              ""))},
         {"command", bindable(defaulted(string_rule(), ""))},
         {"invalid", bindable(boolean_rule(false))},
         {"disabled", bindable(boolean_rule(false))}});
}

json text_input_schema() {
    return widget_schema(
        "text-input",
        {{"value", bindable(defaulted(string_rule(), ""))},
         {"placeholder", bindable(defaulted(string_rule(), ""))},
         {"read_only", bindable(boolean_rule(false))},
         {"password", bindable(boolean_rule(false))},
         {"validate", bindable(defaulted(string_rule(), ""))},
         {"max_length", bindable(integer_rule(0))},
         {"mode", bindable(enum_rule({"controlled", "uncontrolled"},
                                     "uncontrolled"))}});
}

json text_area_schema() {
    return widget_schema(
        "text-area",
        {{"wrap", bindable(enum_rule({"none", "char", "word"}, "word"))},
         {"align",
          bindable(enum_rule({"left", "center", "right"}, "left"))},
         {"line_numbers", bindable(boolean_rule(false))},
         {"selectable", bindable(boolean_rule(true))},
         {"highlight", defaulted({{"type", "array"}}, json::array())},
         {"buffer", {{"type", {"string", "object"}}}}});
}

json text_view_schema() {
    return widget_schema(
        "text-view",
        {{"model", model_reference()},
         {"wrap", bindable(enum_rule({"none", "char", "word"}, "word"))},
         {"align",
          bindable(enum_rule({"left", "center", "right"}, "left"))},
         {"follow", bindable(boolean_rule(false))},
         {"line_numbers", bindable(boolean_rule(false))},
         {"parse_ansi", bindable(boolean_rule(false))},
         {"selectable", bindable(boolean_rule(true))},
         {"highlight", defaulted({{"type", "array"}}, json::array())},
         {"buffer", {{"type", {"string", "object"}}}}});
}

json markdown_view_schema() {
    return widget_schema(
        "markdown-view",
        {{"source", nonempty_string()},
         {"wrap", bindable(enum_rule({"none", "char", "word"}, "word"))},
         {"max_blocks",
          bindable(defaulted({{"type", "integer"},
                             {"minimum", 16},
                             {"maximum", 4096}},
                          256))},
         {"toc", bindable(boolean_rule(false))},
         {"anchors", bindable(boolean_rule(true))},
         {"follow", bindable(boolean_rule(true))},
         {"highlight_theme", bindable(defaulted(string_rule(), ""))}});
}

json agent_transcript_schema() {
    return widget_schema(
        "agent-transcript",
        {{"wrap", bindable(enum_rule({"none", "char", "word"}, "word"))},
         {"align",
          bindable(enum_rule({"left", "center", "right"}, "left"))},
         {"follow", bindable(boolean_rule(true))},
         {"line_numbers", bindable(boolean_rule(false))},
         {"parse_ansi", bindable(boolean_rule(false))},
         {"selectable", bindable(boolean_rule(true))},
         {"timestamp_mode",
          bindable(enum_rule({"absolute", "relative"}, "absolute"))},
         {"persist_content", bindable(boolean_rule(false))},
         {"highlight", defaulted({{"type", "array"}}, json::array())}});
}

json agent_approval_schema() {
    return widget_schema("agent-approval", {});
}

json agent_tool_inspector_schema() {
    return widget_schema("agent-tool-inspector", {});
}

json agent_diff_view_schema() {
    return widget_schema(
        "agent-diff-view",
        {{"mode", bindable(enum_rule({"inline", "side-by-side"}, "inline"))}});
}

json agent_graph_schema() {
    return widget_schema("agent-graph", {});
}

json agent_composer_schema() {
    return widget_schema(
        "agent-composer",
        {{"wrap", bindable(enum_rule({"none", "char", "word"}, "word"))},
         {"align", bindable(enum_rule({"left", "center", "right"}, "left"))},
         {"line_numbers", bindable(boolean_rule(false))},
         {"selectable", bindable(boolean_rule(true))},
         {"history_capacity",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", 10000}},
                             500))},
         {"undo_capacity",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", 10000}},
                             100))},
         {"undo_bytes",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", 64 << 20}},
                             8 << 20))},
         {"max_paste_bytes",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", (1 << 20) - 1}},
                             256 << 10))},
         {"completion_budget_ms",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", 5000}},
                             200))},
         {"completion_candidates",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", 1000}},
                             200))},
         {"completion_adapter",
          bindable(defaulted({{"type", "string"}, {"maxLength", 128}}, ""))},
         {"highlight_transform",
          bindable(defaulted({{"type", "string"}, {"maxLength", 128}}, ""))},
         {"persist_history", bindable(boolean_rule(true))},
         {"persist_draft", bindable(boolean_rule(false))},
         {"highlight", defaulted({{"type", "array"}}, json::array())}});
}

json progress_bar_schema() {
    return widget_schema(
        "progress-bar",
        {{"model", model_reference()},
         {"min", bindable(number_rule(0.0))},
         {"max", bindable(number_rule(100.0))},
         {"value", bindable(number_rule(0.0))},
         {"clamp_policy",
          bindable(enum_rule({"clamp", "error"}, "clamp"))},
         {"indeterminate", bindable(boolean_rule(false))},
         {"label", bindable(defaulted(string_rule(), ""))},
         {"formatter", bindable(defaulted(string_rule(), ""))},
         {"detail_fields",
          bindable(defaulted({{"type", "array"},
                              {"items", nonempty_string()},
                              {"maxItems", 4}},
                             json::array()))},
         {"orientation",
          bindable(enum_rule({"horizontal"}, "horizontal"))}});
}

json canvas_schema() {
    json schema = widget_schema(
        "canvas",
        {{"renderer",
          bindable({{"type", "string"},
                    {"minLength", 1},
                    {"maxLength", 128},
                    {"pattern", "^[a-z0-9]+(-[a-z0-9]+)*$"}})},
         {"series", bindable(defaulted(
             {{"type", "array"}, {"items", {{"type", "number"}}},
              {"maxItems", 1024}}, json::array()))}});
    // Declarative Canvas instances cannot carry callbacks; a registered name
    // is therefore mandatory even though in-code CanvasWidget instances may
    // install a callback directly.
    schema["required"].push_back("renderer");
    return schema;
}

json status_bar_schema() {
    json width = {
        {"anyOf",
         json::array({{{"enum", {"auto", "flex"}}},
                      {{"type", "integer"},
                       {"minimum", 1},
                       {"maximum", 4096}}})},
        {"default", "auto"},
    };
    json field = {
        {"type", "object"},
        {"properties",
         {{"id",
           {{"type", "string"}, {"minLength", 1}, {"maxLength", 128}}},
          {"text", defaulted({{"type", "string"},
                              {"maxLength", kMaxStatusTextBytes}},
                             "")},
          {"align", enum_rule({"left", "center", "right"}, "left")},
          {"width", std::move(width)},
          {"state",
           enum_rule({"normal", "empty", "loading", "stale", "degraded",
                      "error", "unavailable", "permission-denied"},
                     "normal")},
          {"detail", defaulted({{"type", "string"},
                                {"maxLength", kMaxStatusTextBytes}},
                               "")}}},
        {"additionalProperties", false},
        {"required", {"id"}},
    };
    return widget_schema(
        "status-bar",
        {{"fields",
          bindable(defaulted({{"type", "array"},
                              {"items", std::move(field)},
                              {"maxItems", kMaxStatusFields}},
                             json::array()))}});
}

json notification_center_schema() {
    const json severity = {
        {"enum", {"info", "success", "warning", "error", "critical"}}};
    json severity_properties = json::object();
    const json style_defaults = {{"info", "notification-info"},
                                 {"success", "notification-success"},
                                 {"warning", "notification-warning"},
                                 {"error", "notification-error"},
                                 {"critical", "notification-critical"}};
    for (const char* name : {"info", "success", "warning", "error",
                             "critical"}) {
        severity_properties[name] = defaulted(
            {{"type", "string"},
             {"pattern", "^[a-z0-9][a-z0-9._:-]{0,127}$"}},
            style_defaults.at(name));
    }
    json styles = {{"type", "object"},
                   {"properties", std::move(severity_properties)},
                   {"additionalProperties", false}};
    return widget_schema(
        "notification-center",
        {{"max_visible",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", kMaxNotificationsVisible}},
                             3))},
         {"duration",
          bindable(defaulted({{"type", "number"},
                              {"minimum", 0},
                              {"maximum", 3600}},
                             5.0))},
         {"severity_styles",
          bindable(defaulted(std::move(styles), style_defaults))},
         {"position",
          bindable(enum_rule({"top-left", "top-right", "bottom-left",
                              "bottom-right"},
                             "top-right"))},
         {"muted_severities",
          bindable(defaulted({{"type", "array"},
                              {"items", severity},
                              {"uniqueItems", true},
                              {"maxItems", 5}},
                             json::array()))}});
}

json list_view_schema() {
    return widget_schema(
        "list-view",
        {{"model", model_reference()},
         {"items", model_reference()},
         {"row_key", nonempty_string()},
         {"selection",
          bindable(enum_rule({"none", "single", "multi"}, "single"))},
         {"sort",
          bindable(enum_rule({"none", "asc", "desc", "natural"}, "none"))},
         {"filter", bindable(defaulted(string_rule(), ""))},
         {"filter_mode",
          bindable(enum_rule({"regex", "substring", "fuzzy"}, "substring"))},
         {"filter_case",
          bindable(enum_rule({"smart", "sensitive", "insensitive"},
                             "smart"))},
         {"show_count", bindable(boolean_rule(false))},
         {"empty_text", bindable(defaulted(string_rule(), "(empty)"))},
         {"item_renderer", bindable(defaulted(string_rule(), ""))}});
}

json choice_surface_schema(std::string name, bool filtering, bool menu) {
    json properties = {
        {"items", model_reference()},
        {"placeholder", bindable(defaulted(string_rule(), ""))},
    };
    if (filtering) {
        properties["filter"] =
            bindable(defaulted(string_rule(), ""));
    }
    if (menu) {
        const json scalar_key = {{"type", {"string", "number", "boolean"}}};
        properties["separators"] = defaulted(
            {{"type", "array"},
             {"items", scalar_key},
             {"uniqueItems", true},
             {"maxItems", 4096}},
            json::array());
        const json submenu = {
            {"type", "object"},
            {"properties",
             {{"parent", scalar_key},
              {"items",
               {{"type", "array"},
                {"items", {{"type", "object"}}},
                {"maxItems", 4096}}}}},
            {"additionalProperties", false},
            {"required", {"parent", "items"}},
        };
        properties["submenus"] = defaulted(
            {{"type", "array"},
             {"items", submenu},
             {"maxItems", 4096}},
            json::array());
    }
    return widget_schema(std::move(name), std::move(properties));
}

json tree_view_schema() {
    return widget_schema(
        "tree-view",
        {{"nodes", model_reference()},
         {"node_key", nonempty_string()},
         {"lazy", bindable(boolean_rule(false))},
         {"indent",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 1},
                              {"maximum", 16}},
                             2))},
         {"connectors",
          bindable(enum_rule({"auto", "ascii", "light", "heavy",
                              "double", "rounded", "dashed"},
                             "auto"))}});
}

json table_schema() {
    return widget_schema(
        "table",
        {{"model", model_reference()},
         {"columns", writable(defaulted({{"type", "array"}}, json::array()))},
         {"header", bindable(boolean_rule(true))},
         {"grid", bindable(boolean_rule(false))},
         {"zebra", bindable(boolean_rule(false))},
         {"selection",
          bindable(enum_rule({"none", "row", "multi_row", "cell"}, "row"))},
         {"sort", writable(defaulted({{"type", "array"}}, json::array()))},
         {"filter", bindable({{"type", {"string", "object"}}})},
         {"filter_mode",
          bindable(enum_rule({"substring", "regex"}, "substring"))},
         {"pin_columns",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 0},
                              {"maximum", 4096}},
                             0))},
         {"row_key", nonempty_string()},
         {"show_counts", bindable(boolean_rule(false))},
         {"renderers", defaulted({{"type", "object"}}, json::object())},
         {"conditional_styles", {{"type", "array"}, {"maxItems", 256}}},
         {"row_renderer", bindable(defaulted(string_rule(), ""))},
         {"extra_cells",
          bindable(enum_rule({"ignore", "surface"}, "ignore"))}});
}

json stack_schema() {
    return widget_schema(
        "stack",
        {{"axis",
          writable(enum_rule({"vertical", "horizontal"}, "vertical"))},
         {"gap", writable(integer_rule(0))},
         {"cross_fill", writable(boolean_rule(true))},
         {"tracks", writable(defaulted(length_array(), json::array()))}},
        true);
}

json flex_schema() {
    json weight =
        {{"type", "integer"}, {"minimum", 0}, {"maximum", 10000}};
    json item = {
        {"type", "object"},
        {"properties",
         {{"grow", defaulted(weight, 0)},
          {"shrink", defaulted(weight, 1)},
          {"align_self",
           enum_rule({"auto", "stretch", "start", "center", "end"},
                     "auto")}}},
        {"additionalProperties", false}};
    return widget_schema(
        "flex",
        {{"axis",
          writable(enum_rule({"horizontal", "vertical"}, "horizontal"))},
         {"gap", writable(integer_rule(0))},
         {"justify",
          writable(enum_rule({"start", "center", "end", "space-between"},
                             "start"))},
         {"align_items",
          writable(enum_rule({"stretch", "start", "center", "end"},
                             "stretch"))},
         {"items",
          writable(defaulted({{"type", "array"},
                              {"items", std::move(item)},
                              {"maxItems", 4096}},
                             json::array()))}},
        true);
}

json frame_schema() {
    json schema = widget_schema(
        "frame",
        {{"title",
          bindable(defaulted(
              {{"type", "string"}, {"maxLength", 4096}}, ""))},
         {"footer",
          bindable(defaulted(
              {{"type", "string"}, {"maxLength", 4096}}, ""))},
         {"padding",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 0},
                              {"maximum", 4096}},
                             0))},
         {"children",
          {{"type", "array"}, {"minItems", 1}, {"maxItems", 1}}},
         {"slots", {{"type", "object"}, {"maxProperties", 0}}}},
        true);
    schema["required"].push_back("children");
    return schema;
}

json tabs_schema() {
    json schema = widget_schema(
        "tabs",
        {{"active_index",
          bindable(defaulted({{"type", "integer"},
                              {"minimum", 0},
                              {"maximum", 4095}},
                             0))},
         {"children",
          {{"type", "array"}, {"minItems", 1}, {"maxItems", 4096}}},
         {"slots", {{"type", "object"}, {"maxProperties", 0}}}},
        true);
    schema["required"].push_back("children");
    return schema;
}

json split_schema() {
    const json positive = {{"type", "integer"},
                           {"minimum", 1},
                           {"maximum", layout::kMaxSplitWeight}};
    json schema = widget_schema(
        "split",
        {{"axis",
          writable(enum_rule({"horizontal", "vertical"}, "horizontal"))},
         {"weights",
          writable(defaulted({{"type", "array"},
                              {"items", positive},
                              {"maxItems", kMaxSplitChildren}},
                             json::array()))},
         {"minima",
          writable(defaulted({{"type", "array"},
                              {"items", positive},
                              {"maxItems", kMaxSplitChildren}},
                             json::array()))},
         {"children",
          {{"type", "array"}, {"minItems", 2}, {"maxItems", 4096}}},
         {"slots", {{"type", "object"}, {"maxProperties", 0}}}},
        true);
    schema["required"].push_back("children");
    return schema;
}

json grid_schema() {
    json tracks = length_array();
    tracks["maxItems"] = 4096;
    json placement = {
        {"type", "object"},
        {"properties",
         {{"row", { {"type", "integer"}, {"minimum", 0}, {"maximum", 4095} }},
          {"column", { {"type", "integer"}, {"minimum", 0}, {"maximum", 4095} }},
          {"row_span", defaulted({{"type", "integer"},
                                  {"minimum", 1},
                                  {"maximum", 4096}},
                                 1)},
          {"column_span", defaulted({{"type", "integer"},
                                     {"minimum", 1},
                                     {"maximum", 4096}},
                                    1)}}},
        {"additionalProperties", false},
        {"required", {"row", "column"}}};
    return widget_schema(
        "grid",
        {{"rows", writable(defaulted(tracks, json::array()))},
         {"columns", writable(defaulted(tracks, json::array()))},
         {"row_gap", writable(integer_rule(0))},
         {"column_gap", writable(integer_rule(0))},
         {"placements",
          writable(defaulted({{"type", "array"},
                              {"items", std::move(placement)},
                              {"maxItems", 4096}},
                             json::array()))}},
        true);
}

json dock_schema() {
    json edge = {{"enum", {"top", "bottom", "left", "right", "fill"}}};
    return widget_schema(
        "dock",
        {{"edges",
          writable(defaulted(
              {{"type", "array"}, {"items", std::move(edge)}},
              json::array()))},
         {"extents", writable(defaulted(length_array(), json::array()))}},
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
          writable(defaulted(
              {{"type", "array"}, {"items", std::move(placement)}},
              json::array()))}},
        true);
}

json scroll_view_schema() {
    return widget_schema("scroll-view",
                         {{"scroll_x", writable(boolean_rule(false))},
                          {"scroll_y", writable(boolean_rule(true))},
                          {"offset_x", writable(integer_rule(0))},
                          {"offset_y", writable(integer_rule(0))}},
                         true);
}

} // namespace

const std::map<std::string, nlohmann::json>& builtin_widget_config_schemas() {
    static const std::map<std::string, json> schemas = [] {
        std::map<std::string, json> built = {
            {"agent-approval", agent_approval_schema()},
            {"agent-composer", agent_composer_schema()},
            {"agent-diff-view", agent_diff_view_schema()},
            {"agent-graph", agent_graph_schema()},
            {"agent-tool-inspector", agent_tool_inspector_schema()},
            {"agent-transcript", agent_transcript_schema()},
            {"button", button_schema()},
            {"canvas", canvas_schema()},
            {"checkbox", boolean_form_schema("checkbox")},
            {"command-palette",
             choice_surface_schema("command-palette", true, false)},
            {"dialog", dialog_schema()},
            {"dock", dock_schema()},
            {"flex", flex_schema()},
            {"frame", frame_schema()},
            {"grid", grid_schema()},
            {"label", label_schema()},
            {"list-view", list_view_schema()},
            {"menu", choice_surface_schema("menu", false, true)},
            {"notification-center", notification_center_schema()},
            {"overlay", overlay_schema()},
            {"progress-bar", progress_bar_schema()},
            {"radio-group", radio_group_schema()},
            {"scroll-view", scroll_view_schema()},
            {"select", choice_surface_schema("select", true, false)},
            {"split", split_schema()},
            {"stack", stack_schema()},
            {"status-bar", status_bar_schema()},
            {"table", table_schema()},
            {"tabs", tabs_schema()},
            {"text-area", text_area_schema()},
            {"text-input", text_input_schema()},
            {"text-view", text_view_schema()},
            {"markdown-view", markdown_view_schema()},
            {"toggle", boolean_form_schema("toggle")},
            {"tree-view", tree_view_schema()},
        };
        // OBS-022: the animated LOADING keys, on every schema whose
        // widget renders presentation states (the registry bounds names at
        // runtime).
        for (const char* name :
             {"agent-diff-view", "agent-graph", "agent-transcript",
              "agent-tool-inspector", "canvas", "command-palette",
              "list-view", "markdown-view", "menu", "progress-bar",
              "select", "status-bar", "table", "text-view", "tree-view"}) {
            built[name]["properties"].update(animated_loading_properties());
        }
        return built;
    }();
    return schemas;
}

} // namespace avui::widgets

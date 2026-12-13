// Core widget registration implementation (AVUI-WID-002/035).
#include <avui/widgets/builtins.hpp>

#include <utility>

#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/agent_approval.hpp>
#include <avui/widgets/agent_composer.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/agent_graph.hpp>
#include <avui/widgets/agent_tool_inspector.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/canvas_widget.hpp>
#include <avui/widgets/choice_surfaces.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/form_controls.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/markdown_view.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>
#include <avui/widgets/tree_view.hpp>

namespace avui::widgets {
namespace {

template <typename T>
WidgetRegistration registration(std::string name, std::string type_name) {
    WidgetRegistration value;
    value.name = std::move(name);
    value.type_name = std::move(type_name);
    value.config_schema = "avui.widget/" + value.name + ".config/v1";
    value.config_schema_document =
        builtin_widget_config_schemas().at(value.name);
    value.state_version = 1;
    value.origin = "core";
    value.child_container = value.name == "dock" || value.name == "flex" ||
                            value.name == "frame" || value.name == "grid" ||
                            value.name == "overlay" ||
                            value.name == "scroll-view" ||
                            value.name == "split" || value.name == "stack" ||
                            value.name == "tabs";
    value.focusable =
        value.name == "button" || value.name == "checkbox" ||
        value.name == "command-palette" || value.name == "list-view" ||
        value.name == "markdown-view" ||
        value.name == "menu" || value.name == "radio-group" ||
        value.name == "select" || value.name == "table" ||
        value.name == "text-area" || value.name == "text-input" ||
        value.name == "text-view" || value.name == "agent-transcript" ||
        value.name == "agent-composer" ||
        value.name == "agent-diff-view" ||
        value.name == "agent-graph" ||
        value.name == "agent-tool-inspector" ||
        value.name == "toggle" ||
        value.name == "tree-view";
    value.configured_factory =
        [name = value.name, type_name = value.type_name](WidgetConfig config) {
            if (config.id.empty()) {
                config.id = name + "-prototype";
            }
            if (config.type_name.empty() || config.type_name == "Widget") {
                config.type_name = type_name;
            }
            return std::make_unique<T>(std::move(config));
        };
    return value;
}

} // namespace

const std::vector<std::string>& builtin_widget_names() {
    static const std::vector<std::string> names = {
        "agent-approval", "agent-composer", "agent-diff-view", "agent-graph", "agent-tool-inspector", "agent-transcript", "button",       "canvas",       "checkbox",
        "command-palette", "dialog",       "dock",            "flex",
        "frame",           "grid",         "label",           "list-view",
        "markdown-view",
        "menu",
        "notification-center", "overlay",  "progress-bar",    "radio-group",
        "scroll-view",     "select",       "split",           "stack",
        "status-bar",
        "table",           "tabs",         "text-area",       "text-input",
        "text-view",       "toggle",       "tree-view",
    };
    return names;
}

RegistrationResult register_builtin_widgets(WidgetRegistry& registry) {
    for (const std::string& name : builtin_widget_names()) {
        if (const WidgetRegistration* existing = registry.lookup(name)) {
            return {false, "widget.registry.builtins: '" + name +
                               "' already belongs to origin '" +
                               existing->origin + "'; no built-ins registered"};
        }
    }

    std::vector<WidgetRegistration> registrations;
    registrations.reserve(builtin_widget_names().size());
    registrations.push_back(registration<AgentApproval>(
        "agent-approval", "AgentApproval"));
    registrations.push_back(registration<AgentComposer>(
        "agent-composer", "AgentComposer"));
    registrations.push_back(registration<AgentDiffView>(
        "agent-diff-view", "AgentDiffView"));
    registrations.push_back(registration<AgentGraph>(
        "agent-graph", "AgentGraph"));
    registrations.push_back(registration<AgentToolInspector>(
        "agent-tool-inspector", "AgentToolInspector"));
    registrations.push_back(registration<AgentTranscript>(
        "agent-transcript", "AgentTranscript"));
    registrations.push_back(registration<Button>("button", "Button"));
    registrations.push_back(registration<CanvasWidget>("canvas", "Canvas"));
    registrations.push_back(
        registration<Checkbox>("checkbox", "Checkbox"));
    registrations.push_back(registration<CommandPalette>(
        "command-palette", "CommandPalette"));
    registrations.push_back(registration<Dialog>("dialog", "Dialog"));
    registrations.push_back(registration<Dock>("dock", "Dock"));
    registrations.push_back(registration<Flex>("flex", "Flex"));
    registrations.push_back(registration<Frame>("frame", "Frame"));
    registrations.push_back(registration<Grid>("grid", "Grid"));
    registrations.push_back(registration<Label>("label", "Label"));
    registrations.push_back(registration<ListView>("list-view", "ListView"));
    registrations.push_back(
        registration<markdown_view>("markdown-view", "MarkdownView"));
    registrations.push_back(registration<Menu>("menu", "Menu"));
    registrations.push_back(registration<NotificationCenter>(
        "notification-center", "NotificationCenter"));
    registrations.push_back(registration<Overlay>("overlay", "Overlay"));
    registrations.push_back(
        registration<ProgressBar>("progress-bar", "ProgressBar"));
    registrations.push_back(
        registration<RadioGroup>("radio-group", "RadioGroup"));
    registrations.push_back(
        registration<ScrollView>("scroll-view", "ScrollView"));
    registrations.push_back(registration<Select>("select", "Select"));
    registrations.push_back(registration<SplitPane>("split", "SplitPane"));
    registrations.push_back(registration<Stack>("stack", "Stack"));
    registrations.push_back(
        registration<StatusBar>("status-bar", "StatusBar"));
    registrations.push_back(registration<Table>("table", "Table"));
    registrations.push_back(registration<Tabs>("tabs", "Tabs"));
    registrations.push_back(registration<TextArea>("text-area", "TextArea"));
    registrations.push_back(registration<TextInput>("text-input", "TextInput"));
    registrations.push_back(registration<TextView>("text-view", "TextView"));
    registrations.push_back(registration<Toggle>("toggle", "Toggle"));
    registrations.push_back(registration<TreeView>("tree-view", "TreeView"));

    for (WidgetRegistration& value : registrations) {
        const RegistrationResult result = registry.add(std::move(value));
        if (!result.ok) {
            return result;
        }
    }
    return {true, "registered " +
                      std::to_string(builtin_widget_names().size()) +
                      " built-in widget types"};
}

RegistrationResult register_builtin_widgets() {
    return register_builtin_widgets(registry::default_widget_registry());
}

} // namespace avui::widgets

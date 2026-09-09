// B06 A0 — native corpus driver (AVUI-A11Y-003/004 cross-runtime parity).
//
// Builds the semantic-corpus cases against the native widget catalog, projects
// each through avui::SemanticTree, and emits one machine-readable document on
// stdout:
//
//   {"schema":"avui.a11y-cpp-runtime/v1","cases":[{"id":...,"snapshot":{...}}]}
//
// The Python validator (tests/a11y/validate_corpus.py --cpp-output) compares
// each snapshot against the shared corpus expectations; uncovered cases are
// reported as explicit coverage findings. This driver is evidence-only: it
// never mutates production code and never acquires a terminal.
//
// Build (read-only B05 integration build):
//   g++ -std=c++20 -I cpp/include tests/a11y/cpp_corpus_driver.cpp \
//     -L /av/data/swarm/avui/B05/int/build/cpp -lavui_core -o /tmp/cpp_corpus_driver

#include <iostream>
#include <memory>
#include <string>

#include <nlohmann/json.hpp>

#include <avui/core/state.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/widget/semantic_tree.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/canvas_widget.hpp>
#include <avui/widgets/form_controls.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/text_input.hpp>

namespace {

using namespace avui;
using namespace avui::widgets;
using Json = nlohmann::json;

WidgetConfig make_config(std::string id, bool focusable = false) {
    WidgetConfig config;
    config.id = std::move(id);
    config.focusable = focusable;
    return config;
}

class CorpusSpark final : public Widget {
  public:
    explicit CorpusSpark(WidgetConfig config)
        : Widget(std::move(config)) {}

    Json inspect() const override {
        Json output = Widget::inspect();
        output["accessibility"] = {
            {"role", "image"},
            {"name", "Sparkline"},
            {"value", "(no samples)"},
        };
        return output;
    }
};

Json semantic_snapshot(std::unique_ptr<Widget> widget, bool overlay) {
    Queue queue;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    WidgetTree tree(std::move(tree_config));
    Widget& mounted = overlay ? tree.mount_overlay_root(std::move(widget))
                              : tree.mount_root(std::move(widget));
    return SemanticTree(tree).snapshot();
}

Json case_entry(const std::string& id, Json snapshot) {
    return Json{{"id", id}, {"snapshot", std::move(snapshot)}};
}

}  // namespace

int main() {
    Json cases = Json::array();

    {
        auto widget = std::make_unique<Label>(make_config("heading"));
        widget->set_text("Hello");
        cases.push_back(case_entry("core/label-text", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<Button>(make_config("save", true));
        widget->set_text("Save");
        cases.push_back(case_entry("core/button-default", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<Button>(make_config("stop", true));
        widget->set_text("Stop");
        widget->set_enablement(Enablement::DISABLED);
        cases.push_back(case_entry("core/button-disabled", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<Button>(make_config("sync", true));
        widget->set_text("Sync");
        widget->set_busy(true);
        cases.push_back(case_entry("core/button-busy", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<Checkbox>(make_config("agree"));
        widget->set_label("Agree");
        widget->set_checked(true);
        widget->set_invalid(true);
        cases.push_back(
            case_entry("core/checkbox-checked-invalid", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<Toggle>(make_config("wifi"));
        widget->set_label("Wifi");
        widget->set_checked(true);
        cases.push_back(case_entry("core/toggle-on", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<TextInput>(make_config("search", true));
        widget->set_value("hello");
        cases.push_back(case_entry("core/text-input-value", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<TextInput>(make_config("secret", true));
        widget->set_value("hunter2");
        widget->set_password(true);
        cases.push_back(
            case_entry("core/text-input-password-redacted", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<ProgressBar>(make_config("load"));
        widget->set_min(0.0);
        widget->set_max(100.0);
        widget->set_value(40.0);
        cases.push_back(case_entry("core/progress-bar-range", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<CanvasWidget>(make_config("chart"));
        cases.push_back(case_entry("core/canvas-image", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<Dialog>(make_config("confirm"));
        widget->set_title("Confirm stop");
        widget->set_modal(true);
        widget->set_body("Stop the job?");
        widget->set_visibility(Visibility::VISIBLE);
        cases.push_back(case_entry("shell/dialog-modal", semantic_snapshot(std::move(widget), true)));
    }
    {
        auto widget = std::make_unique<Dialog>(make_config("about"));
        widget->set_title("About");
        widget->set_modal(false);
        widget->set_visibility(Visibility::VISIBLE);
        cases.push_back(case_entry("shell/dialog-modeless", semantic_snapshot(std::move(widget), true)));
    }
    {
        auto widget = std::make_unique<AgentTranscript>(make_config("transcript"));
        cases.push_back(case_entry("agent/transcript-log", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<CorpusSpark>(make_config("metrics-spark", true));
        cases.push_back(case_entry("custom/conformance-semantic", semantic_snapshot(std::move(widget), false)));
    }

    Json document{{"schema", "avui.a11y-cpp-runtime/v1"}, {"cases", std::move(cases)}};
    std::cout << document.dump() << "\n";
    return 0;
}

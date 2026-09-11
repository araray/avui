// B06 A0/A1 — native corpus driver (AVUI-A11Y-003/004 cross-runtime parity).
//
// Builds every semantic-corpus case against the native widget catalog,
// projects each through avui::SemanticTree, and emits one machine-readable
// document on stdout:
//
//   {"schema":"avui.a11y-cpp-runtime/v1","cases":[{"id":...,"snapshot":{...}}]}
//
// The Python validator (tests/a11y/validate_corpus.py --cpp-output) compares
// each snapshot against the shared corpus expectations; uncovered cases are
// reported as explicit coverage findings. This driver is evidence-only: it
// never mutates production code and never acquires a terminal.
//
// Build (read-only B06 integration build; compile the changed widget
// sources from this worktree first so the remediation is under test):
//   g++ -std=c++17 -I cpp/include -I <B06 int build>/cpp/generated \
//     -isystem /home/linuxbrew/.linuxbrew/include \
//     -c tests/a11y/cpp_corpus_driver.cpp -o /tmp/a1/driver.o
//   g++ /tmp/a1/driver.o /tmp/a1/cpp_src_*.o \
//     -L <B06 int build>/cpp -lavui_core -o /tmp/cpp_corpus_driver

#include <iostream>
#include <memory>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/state.hpp>
#include <avui/data/models.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/widget/semantic_tree.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_approval.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/canvas_widget.hpp>
#include <avui/widgets/choice_surfaces.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/form_controls.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>
#include <avui/widgets/text_buffer.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>
#include <avui/widgets/tree_view.hpp>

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

struct Arrangement {
    std::int32_t width;
    std::int32_t height;
    bool drain;
};

Json semantic_snapshot(std::unique_ptr<Widget> widget, bool overlay,
                       const Arrangement* arrange = nullptr) {
    Queue queue;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    WidgetTree tree(std::move(tree_config));
    Widget& mounted = overlay ? tree.mount_overlay_root(std::move(widget))
                              : tree.mount_root(std::move(widget));
    if (arrange != nullptr) {
        const Size available{arrange->width, arrange->height};
        mounted.measure(available);
        mounted.arrange(Rect{0, 0, arrange->width, arrange->height});
        queue.drain(4096);
    }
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
        auto widget = std::make_unique<RadioGroup>(make_config("mode"));
        widget->set_label("Mode");
        widget->set_options({{"fast", "Fast"}, {"slow", "Slow"}});
        widget->set_value("fast");
        cases.push_back(case_entry("core/radio-group", semantic_snapshot(std::move(widget), false)));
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
        auto widget = std::make_unique<TextArea>(make_config("draft"));
        widget->set_text("line one");
        cases.push_back(
            case_entry("core/text-area-multiline", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto buffer = std::make_shared<TextBuffer>();
        auto widget = std::make_unique<TextView>(make_config("readout"), buffer);
        widget->set_text("doc line");
        cases.push_back(
            case_entry("core/text-view-content-value", semantic_snapshot(std::move(widget), false)));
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
        auto widget = std::make_unique<Frame>(make_config("panel"));
        widget->set_title("Details");
        cases.push_back(case_entry("core/frame-title-name", semantic_snapshot(std::move(widget), false)));
    }
    {
        data::KeyedListModel model("keys-items", "id");
        model.replace_all({
            Json{{"id", "a"}, {"label", "Alpha"}},
            Json{{"id", "b"}, {"label", "Beta"}},
        });
        auto widget = std::make_unique<ListView>(make_config("items"), model);
        const Arrangement arrange{24, 8, true};
        cases.push_back(case_entry(
            "collections/list-view-cursor",
            semantic_snapshot(std::move(widget), false, &arrange)));
    }
    {
        data::TableModel model(
            "rows-jobs", "id",
            {data::ColumnMeta("id", "any", "auto", true, true, "Id"),
             data::ColumnMeta("state", "any", "auto", true, true, "State")});
        model.apply_merge(
            Json::array({
                Json{{"id", "1"}, {"state", "running"}},
                Json{{"id", "2"}, {"state", "done"}},
            }),
            data::MergePolicy::Replace);
        auto widget = std::make_unique<Table>(make_config("jobs"), model);
        const Arrangement arrange{24, 8, false};
        cases.push_back(case_entry(
            "collections/table-grid", semantic_snapshot(std::move(widget), false, &arrange)));
    }
    {
        data::TableModel model(
            "rows-coords", "id",
            {data::ColumnMeta("id", "any", "auto", true, true, "Id")});
        model.apply_merge(Json::array({Json{{"id", "1"}}}),
                          data::MergePolicy::Replace);
        auto widget = std::make_unique<Table>(make_config("coords"), model);
        widget->toggle_selection();
        const Arrangement arrange{16, 4, false};
        cases.push_back(case_entry(
            "collections/table-row-coordinates",
            semantic_snapshot(std::move(widget), false, &arrange)));
    }
    {
        data::TreeModel model("nodes-fs", "id");
        std::string error;
        model.add_node(Json{{"id", "root"}, {"label", "Root"}}, nullptr, error);
        model.add_node(Json{{"id", "child"}, {"label", "Child"}},
                       Json("root"), error);
        auto widget = std::make_unique<TreeView>(make_config("fs"), model);
        const Arrangement arrange{24, 8, true};
        cases.push_back(case_entry(
            "collections/tree-view-items",
            semantic_snapshot(std::move(widget), false, &arrange)));
    }
    {
        auto widget = std::make_unique<Tabs>(make_config("views"));
        cases.push_back(case_entry("collections/tabs-role", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<Menu>(make_config("actions"));
        cases.push_back(case_entry("collections/menu-role", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<CommandPalette>(make_config("palette"));
        cases.push_back(
            case_entry("collections/command-palette-role", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<SplitPane>(make_config("panes"));
        auto left = std::make_unique<Label>(make_config("left"));
        left->set_text("L");
        auto right = std::make_unique<Label>(make_config("right"));
        right->set_text("R");
        widget->add_child(std::move(left));
        widget->add_child(std::move(right));
        const Arrangement arrange{20, 4, false};
        cases.push_back(case_entry(
            "collections/split-role", semantic_snapshot(std::move(widget), false, &arrange)));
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
        auto widget = std::make_unique<StatusBar>(make_config("status"));
        widget->set_fields(Json::array({
            Json{{"id", "mode"}, {"text", "INSPECT"}, {"state", "error"}},
        }));
        cases.push_back(
            case_entry("shell/status-bar-fields", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<NotificationCenter>(make_config("toasts"));
        widget->set_visibility(Visibility::VISIBLE);
        cases.push_back(case_entry(
            "shell/notification-center-region", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<AgentTranscript>(make_config("transcript"));
        cases.push_back(case_entry("agent/transcript-log", semantic_snapshot(std::move(widget), false)));
    }
    {
        auto widget = std::make_unique<AgentApproval>(make_config("approval"));
        widget->set_visibility(Visibility::VISIBLE);
        cases.push_back(case_entry("agent/approval-role", semantic_snapshot(std::move(widget), true)));
    }
    {
        auto widget = std::make_unique<CorpusSpark>(make_config("metrics-spark", true));
        cases.push_back(case_entry("custom/conformance-semantic", semantic_snapshot(std::move(widget), false)));
    }

    Json document{{"schema", "avui.a11y-cpp-runtime/v1"}, {"cases", std::move(cases)}};
    std::cout << document.dump() << "\n";
    return 0;
}

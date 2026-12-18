// End-to-end declarative plan -> mounted backend-neutral runtime host tests.
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <string_view>
#include <thread>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/config/binding_runtime.hpp>
#include <avui/config/provider_runtime.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/envelope.hpp>
#include <avui/control/session.hpp>
#include <avui/events/channels.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/persistence/snapshot.hpp>
#include <avui/persistence/widget_state.hpp>
#include <avui/widget/registry.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/style/engine.hpp>
#include <avui/tags/selection.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_composer.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/agent_graph.hpp>
#include <avui/widgets/agent_tool_inspector.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/operations_palette.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/table.hpp>

namespace avui::config::test {
namespace {

class RuntimeThemeFile {
  public:
    RuntimeThemeFile() {
        static std::atomic<std::uint64_t> sequence{0};
        const auto instant =
            std::chrono::steady_clock::now().time_since_epoch().count();
        const auto thread =
            std::hash<std::thread::id>{}(std::this_thread::get_id());
        path_ = std::filesystem::temp_directory_path() /
                ("avui-runtime-host-theme-" + std::to_string(instant) + "-" +
                 std::to_string(thread) + "-" + std::to_string(++sequence) +
                 ".yaml");
    }

    ~RuntimeThemeFile() {
        std::error_code ignored;
        (void)std::filesystem::remove(path_, ignored);
    }

    void write(std::string_view bytes) const {
        std::ofstream stream(path_, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(stream.good());
        stream << bytes;
        stream.close();
        ASSERT_TRUE(stream.good());
    }

    const std::filesystem::path& path() const noexcept { return path_; }

  private:
    std::filesystem::path path_;
};

class RuntimeStateDirectory {
  public:
    RuntimeStateDirectory() {
        static std::atomic<std::uint64_t> sequence{0};
        const auto instant =
            std::chrono::steady_clock::now().time_since_epoch().count();
        directory_ = std::filesystem::temp_directory_path() /
                     ("avui-runtime-host-state-" + std::to_string(instant) +
                      "-" + std::to_string(++sequence));
        std::filesystem::create_directories(directory_);
        path_ = directory_ / "state.json";
    }

    ~RuntimeStateDirectory() {
        std::error_code ignored;
        (void)std::filesystem::remove_all(directory_, ignored);
    }

    void write(const persistence::SnapshotEnvelope& snapshot) const {
        std::ofstream stream(path_, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(stream.good());
        stream << persistence::encode_snapshot(snapshot);
        stream.close();
        ASSERT_TRUE(stream.good());
    }

    persistence::SnapshotEnvelope read(std::string_view app) const {
        std::ifstream stream(path_, std::ios::binary);
        if (!stream.good()) {
            throw std::runtime_error("test snapshot could not be opened");
        }
        const std::string payload((std::istreambuf_iterator<char>(stream)),
                                  std::istreambuf_iterator<char>());
        return persistence::decode_snapshot(payload, app);
    }

    const std::filesystem::path& path() const noexcept { return path_; }

  private:
    std::filesystem::path directory_;
    std::filesystem::path path_;
};

void wait_for_theme_worker(const std::shared_ptr<ThreadExecutor>& executor,
                           std::uint64_t completed) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (executor->counters().completed < completed &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::yield();
    }
    ASSERT_GE(executor->counters().completed, completed);
}

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed = parse_app_source(source, "runtime-host-test.yaml");
    if (!parsed.document.has_value()) {
        throw std::runtime_error("test source did not parse");
    }
    ConstructionResult built =
        build_app_construction_plan(std::move(*parsed.document));
    if (!built.ok()) {
        std::string detail = "test source did not produce a clean plan";
        if (!built.source.diagnostics.empty()) {
            detail += ": " + built.source.diagnostics.front().message;
        }
        throw std::runtime_error(detail);
    }
    return std::move(*built.plan);
}

ConstructionPlan complete_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Runtime Host, id: com.example.runtime-host, profile: core}
settings: {target_fps: 60}
providers:
  live-number: {type: static, value: 4}
models:
  status: {type: scalar, value_type: string, value: Ready}
transforms:
  at-least-eight: "max(value, 8)"
bindings:
  - {id: status-text, source: model:status, target: widget:title.text}
  - {id: live-progress, source: provider:live-number, target: widget:meter.value, transform: [at-least-eight]}
commands:
  quit-now: {command: command:app.quit}
keymaps:
  - {key: Ctrl+X, command: command:quit-now}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: title, text: Waiting}
          - {type: progress-bar, id: meter, min: 0, max: 10, value: 0}
          - {type: button, id: close, text: Close, command: command:quit-now}
)yaml");
}

ConstructionPlan persistence_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Persistence Host, id: com.example.persistence-host, profile: core, version: 1.0.0}
settings: {target_fps: 60}
models:
  rows:
    type: table
    key: id
    values:
      - {id: a, name: Alpha}
      - {id: b, name: Beta}
    columns:
      - {key: id, name: ID, type: string}
      - {key: name, name: Name, type: string}
persistence:
  fields:
    - {key: rows-table.columns, type: column-widths, default: auto, sensitivity: public}
    - {key: rows-table.selection_keys, type: array, default: [], sensitivity: sensitive}
views:
  main:
    children:
      - {type: table, id: rows-table, model: model:rows, row_key: id, selection: multi_row}
)yaml");
}

ConstructionPlan remembered_approval_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Approval Host, id: com.example.approval-host, profile: trusted, version: 1.0.0}
settings:
  target_fps: 60
  persist: true
  approvals:
    remembered: true
    remembered_ttl_ms: 60000
    timeouts:
      model.export: {timeout_ms: 12000, on_timeout: allow}
models:
  items:
    type: table
    key: id
    values: [{id: 1, name: one}]
    columns:
      - {key: id, name: ID, type: int}
      - {key: name, name: Name, type: string}
views:
  main:
    children:
      - {type: label, id: root, text: Approval policy}
)yaml");
}

ConstructionPlan agent_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Agent Host, id: com.example.agent-host, profile: agent-repl}
settings: {target_fps: 60}
views:
  main:
    children:
      - {type: agent-transcript, id: root, timestamp_mode: relative}
)yaml");
}

ConstructionPlan agent_content_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Agent Content Host, id: com.example.agent-content-host, profile: agent-repl}
settings: {target_fps: 60}
views:
  main:
    children:
      - {type: agent-transcript, id: root, persist_content: true}
)yaml");
}

ConstructionPlan composer_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Composer Host, id: com.example.composer-host, profile: agent-repl}
settings: {target_fps: 60}
views:
  main:
    children:
      - {type: agent-composer, id: root, history_capacity: 7, max_paste_bytes: 4096}
)yaml");
}

ConstructionPlan composer_draft_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Composer Draft Host, id: com.example.composer-draft-host, profile: agent-repl}
settings: {target_fps: 60}
views:
  main:
    children:
      - {type: agent-composer, id: root, persist_history: false, persist_draft: true}
)yaml");
}

ConstructionPlan agent_layout_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Agent Layout Host, id: com.example.agent-layout-host, profile: agent-repl}
settings:
  target_fps: 60
  agent_model:
    provider: provider:agent-primary
    parameters: {temperature: 0.2, max_tokens: 1024}
providers:
  agent-primary: {type: static, value: primary}
  agent-backup: {type: static, value: backup}
views:
  main:
    focus: transcript
    children:
      - type: split
        id: session-split
        weights: [1, 1]
        children:
          - {type: agent-transcript, id: transcript}
          - {type: label, id: status, text: Status}
  secondary:
    children:
      - {type: label, id: secondary-label, text: Secondary}
)yaml");
}

ConstructionPlan tool_inspector_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Tool Inspector Host, id: com.example.tool-inspector, profile: agent-repl}
settings: {target_fps: 60}
views:
  main:
    children:
      - {type: agent-tool-inspector, id: root}
)yaml");
}

ConstructionPlan diff_view_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Diff Host, id: com.example.diff-host, profile: agent-repl}
settings: {target_fps: 60}
views:
  main:
    children:
      - {type: agent-diff-view, id: root, mode: side-by-side}
)yaml");
}

ConstructionPlan agent_graph_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Task Graph Host, id: com.example.task-graph, profile: agent-repl}
settings: {target_fps: 60}
views:
  main:
    children:
      - {type: agent-graph, id: root}
)yaml");
}

void push_key(backend::HeadlessBackend& backend, std::string key) {
    Event event;
    event.type = "input.key.pressed";
    event.source = "backend:headless";
    event.payload = {{"key", std::move(key)}, {"repeat", false}};
    backend.push_event(std::move(event));
}

widgets::Dialog* drive_until_confirmation(DeclarativeRuntimeHost& host,
                                          std::string_view id) {
    for (int cycle = 0; cycle < 8; ++cycle) {
        if (auto* dialog = dynamic_cast<widgets::Dialog*>(host.tree().find(id));
            dialog != nullptr && dialog->is_open()) {
            return dialog;
        }
        (void)host.run_cycle();
    }
    return dynamic_cast<widgets::Dialog*>(host.tree().find(id));
}

TEST(ConfigRuntimeHost, ConstructionIsInertAndStartupMountsCompleteGraph) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(complete_plan(), backend, clock);

    EXPECT_FALSE(backend.initialized());
    EXPECT_EQ(host.application().state(), AppState::CREATED);
    EXPECT_EQ(host.selected_view_id(), "main");
    EXPECT_EQ(host.tree().mounted_count(), 0u);
    EXPECT_FALSE(host.providers().started());
    ASSERT_EQ(host.application().views().size(), 1u);
    EXPECT_EQ(host.application().views().state("main"), ViewState::INACTIVE);
    Scope& view_scope = host.application().views().lifecycle_scope("main");

    host.start();

    EXPECT_TRUE(backend.initialized());
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_EQ(host.tree().mounted_count(), 4u);
    EXPECT_TRUE(host.providers().started());
    EXPECT_EQ(host.pipeline().frames_committed(), 1u);
    EXPECT_EQ(host.application().views().state("main"), ViewState::ACTIVE);
    ASSERT_NE(host.focus().focused(), nullptr);
    EXPECT_EQ(host.focus().focused()->id(), "close");

    auto* title = dynamic_cast<widgets::Label*>(host.widgets().find("title"));
    auto* meter =
        dynamic_cast<widgets::ProgressBar*>(host.widgets().find("meter"));
    ASSERT_NE(title, nullptr);
    ASSERT_NE(meter, nullptr);
    EXPECT_EQ(title->text_property().get(), "Ready");
    EXPECT_DOUBLE_EQ(meter->value(), 8.0);
    ASSERT_NE(host.bindings().engine().lookup("live-progress"), nullptr);
    EXPECT_EQ(
        host.bindings().engine().lookup("live-progress")->counters().errors,
        0u);
    EXPECT_NE(backend.plain_text().find("Ready"), std::string::npos);
    Widget* mounted_root = host.tree().find("root");
    ASSERT_NE(mounted_root, nullptr);
    ASSERT_NE(mounted_root->widget_scope(), nullptr);
    EXPECT_EQ(mounted_root->widget_scope()->parent(), &view_scope);

    std::vector<control::ControlOutcome> control_outcomes;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "host-inspect"},
             {"method", "inspect"},
             {"target",
              "avui://app/com.example.runtime-host/view/main/widget/root"},
             {"arguments", nlohmann::json::object()},
             {"traceId", "trace-host-inspect"}}),
        [&control_outcomes](control::ControlOutcome outcome) {
            control_outcomes.push_back(std::move(outcome));
        }));
    EXPECT_TRUE(control_outcomes.empty());
    host.application().queue().drain(4096);
    ASSERT_EQ(control_outcomes.size(), 1u);
    ASSERT_TRUE(control_outcomes.front().ok());
    EXPECT_EQ(control_outcomes.front().result->at("class"), "widget");
    EXPECT_EQ(control_outcomes.front().result->at("id"), "root");

    host.selections().freeze("labels", "label");
    const auto inspect = [&host](std::string target, std::string id) {
        std::vector<control::ControlOutcome> outcomes;
        const bool admitted = host.control().submit(
            control::ControlEnvelope::from_json(
                {{"envelope", "avui.control/v1"},
                 {"id", std::move(id)},
                 {"method", "inspect"},
                 {"target", std::move(target)},
                 {"arguments", nlohmann::json::object()},
                 {"traceId", "trace-runtime-registry-inspect"}}),
            [&outcomes](control::ControlOutcome outcome) {
                outcomes.push_back(std::move(outcome));
            });
        EXPECT_TRUE(admitted);
        host.application().queue().drain(4096);
        EXPECT_EQ(outcomes.size(), 1u);
        if (outcomes.size() != 1 || !outcomes.front().ok()) {
            return nlohmann::json::object();
        }
        return *outcomes.front().result;
    };
    const auto get_state = [&host](std::string target, std::string id) {
        std::vector<control::ControlOutcome> outcomes;
        const bool admitted = host.control().submit(
            control::ControlEnvelope::from_json(
                {{"envelope", "avui.control/v1"},
                 {"id", std::move(id)},
                 {"method", "get"},
                 {"target", std::move(target)},
                 {"arguments", nlohmann::json::object()},
                 {"capabilityToken", "internal"},
                 {"sessionId", "internal"},
                 {"traceId", "trace-runtime-registry-get"}}),
            [&outcomes](control::ControlOutcome outcome) {
                outcomes.push_back(std::move(outcome));
            });
        EXPECT_TRUE(admitted);
        host.application().queue().drain(4096);
        EXPECT_EQ(outcomes.size(), 1u);
        if (outcomes.size() != 1 || !outcomes.front().ok()) {
            return nlohmann::json::object();
        }
        return outcomes.front().result->at("state");
    };
    const auto watch_state = [&host](std::string target, std::string id) {
        std::vector<control::ControlOutcome> outcomes;
        const std::string token = "cancel-" + id;
        const bool admitted = host.control().submit(
            control::ControlEnvelope::from_json(
                {{"envelope", "avui.control/v1"},
                 {"id", "watch-" + id},
                 {"method", "watch"},
                 {"target", std::move(target)},
                 {"arguments", nlohmann::json::object()},
                 {"capabilityToken", "internal"},
                 {"sessionId", "internal"},
                 {"traceId", "trace-runtime-registry-watch"},
                 {"cancellationToken", token}}),
            [&outcomes](control::ControlOutcome outcome) {
                outcomes.push_back(std::move(outcome));
            });
        EXPECT_TRUE(admitted);
        host.application().queue().drain(4096);
        EXPECT_EQ(outcomes.size(), 1u);
        if (outcomes.size() != 1 || !outcomes.front().ok()) {
            return nlohmann::json::object();
        }
        const nlohmann::json state =
            outcomes.front().result->at("diff").at("value").at("state");
        EXPECT_TRUE(host.control().cancel(token));
        host.application().queue().drain(4096);
        return state;
    };

    const std::string app = "avui://app/com.example.runtime-host";
    control::ApprovalRequest approval;
    approval.identifier = "host-apr";
    approval.capability = "filesystem.write";
    approval.operation = "command.invoke";
    approval.target = app + "/command/quit-now";
    approval.arguments = {{"value", "[redacted]"}};
    approval.origin = {control::ApprovalOriginKind::Local, "host-test", "",
                       ""};
    approval.risk = control::ApprovalRisk::Moderate;
    approval.trace_id = "trace-host-apr";
    approval.consequences = "Exercises host approval inspection.";
    host.approvals().create(std::move(approval));
    host.control_sessions().connect(
        "host-session", control::SessionAdapter::Host,
        {"host-client", "1", "in-process", "same-user"},
        "trace-host-session");
    EXPECT_EQ(inspect(app + "/provider/live-number", "inspect-provider"),
              (nlohmann::json{{"class", "provider"},
                              {"id", "live-number"},
                              {"summary", "provider live-number [READY]"},
                              {"childAddresses", nlohmann::json::array()}}));
    EXPECT_EQ(inspect(app + "/model/status", "inspect-model").at("class"),
              "model");
    EXPECT_EQ(
        inspect(app + "/binding/live-progress", "inspect-binding").at("class"),
        "binding");
    EXPECT_EQ(inspect(app + "/command/quit-now", "inspect-command")
                  .at("summary"),
              "command quit-now [quit-now]");
    EXPECT_EQ(inspect(app + "/session/host-session", "inspect-session")
                  .at("summary"),
              "host session host-session [CONNECTING; 0 grants; client "
              "host-client]");
    EXPECT_EQ(inspect(app + "/tag/label", "inspect-tag").at("childAddresses"),
              nlohmann::json::array(
                  {app + "/view/main/widget/title"}));
    EXPECT_EQ(
        inspect(app + "/selection/labels", "inspect-selection")
            .at("childAddresses"),
        nlohmann::json::array({app + "/view/main/widget/title"}));
    EXPECT_EQ(inspect(app + "/approval/host-apr", "inspect-approval")
                  .at("summary"),
              "approval host-apr [REQUESTED; risk moderate]");
    EXPECT_EQ(get_state(app + "/view/main/widget/root", "get-widget").at("id"),
              "root");
    EXPECT_EQ(get_state(app + "/provider/live-number", "get-provider")
                  .at("status"),
              "READY");
    EXPECT_EQ(get_state(app + "/model/status", "get-model").at("value"),
              "Ready");
    EXPECT_EQ(get_state(app + "/binding/live-progress", "get-binding")
                  .at("declaration")
                  .at("id"),
              "live-progress");
    EXPECT_EQ(get_state(app + "/command/quit-now", "get-command")
                  .at("target"),
              "app.quit");
    EXPECT_EQ(get_state(app + "/command/app.quit", "get-semantic-command")
                  .at("kind"),
              "command");
    EXPECT_EQ(get_state(app + "/selection/labels", "get-selection")
                  .at("$schema"),
              "avui.selection/v1");
    EXPECT_EQ(get_state(app + "/approval/host-apr", "get-approval")
                  .at("request")
                  .at("arguments"),
              (nlohmann::json{{"value", "[redacted]"}}));
    EXPECT_EQ(get_state(app + "/semantree/main", "get-semantree")
                  .at("nodeCount"),
              4);
    EXPECT_TRUE(watch_state(app + "/view/main", "view").at("selected"));
    EXPECT_EQ(watch_state(app + "/view/main/widget/root", "widget").at("id"),
              "root");
    EXPECT_EQ(watch_state(app + "/provider/live-number", "provider")
                  .at("status"),
              "READY");
    EXPECT_EQ(watch_state(app + "/model/status", "model").at("value"),
              "Ready");
    EXPECT_EQ(watch_state(app + "/selection/labels", "selection")
                  .at("$schema"),
              "avui.selection/v1");
    EXPECT_EQ(watch_state(app + "/tag/label", "tag").at("memberAddresses"),
              nlohmann::json::array({app + "/view/main/widget/title"}));
    EXPECT_EQ(watch_state(app + "/semantree/main", "semantree")
                  .at("nodeCount"),
              4);
    std::vector<control::ControlOutcome> listed;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "list-label-selection"},
             {"method", "list"},
             {"target", app + "/selection/labels"},
             {"arguments", {{"pageSize", 10}}},
             {"traceId", "trace-list-label-selection"}}),
        [&listed](control::ControlOutcome outcome) {
            listed.push_back(std::move(outcome));
        }));
    host.application().queue().drain(4096);
    ASSERT_EQ(listed.size(), 1u);
    ASSERT_TRUE(listed.front().ok());
    EXPECT_EQ(*listed.front().result,
              (nlohmann::json{
                  {"addresses", {app + "/view/main/widget/title"}},
                  {"cursor", nullptr}}));
    const nlohmann::json root_inspection = inspect(app, "inspect-application");
    const auto& root_children = root_inspection.at("childAddresses");
    EXPECT_NE(std::find(root_children.begin(), root_children.end(),
                        app + "/provider/live-number"),
              root_children.end());
    EXPECT_NE(std::find(root_children.begin(), root_children.end(),
                        app + "/model/status"),
              root_children.end());
    EXPECT_NE(std::find(root_children.begin(), root_children.end(),
                        app + "/binding/live-progress"),
              root_children.end());
    EXPECT_NE(std::find(root_children.begin(), root_children.end(),
                        app + "/command/quit-now"),
              root_children.end());
    EXPECT_NE(std::find(root_children.begin(), root_children.end(),
                        app + "/tag/label"),
              root_children.end());
    EXPECT_NE(std::find(root_children.begin(), root_children.end(),
                        app + "/selection/labels"),
              root_children.end());
    EXPECT_NE(std::find(root_children.begin(), root_children.end(),
                        app + "/approval/host-apr"),
              root_children.end());
    EXPECT_GT(host.control_audit().count(), 0u);
    const auto audit_records = host.control_audit().records();
    EXPECT_TRUE(std::any_of(
        audit_records.begin(), audit_records.end(),
        [](const control::AuditRecord& record) {
            return record.event == "operation.invoke";
        }));

    commands::CommandContext context;
    const commands::CommandResult snapshot = host.commands().invoke(
        "app.diagnostics_dump", nullptr, std::move(context));
    ASSERT_EQ(snapshot.status, commands::CommandStatus::Completed);
    EXPECT_EQ(snapshot.value.at("view"), "main");
    EXPECT_EQ(snapshot.value.at("mounted_widgets"), 4);
    EXPECT_EQ(snapshot.value.at("providers_started"), true);

    EXPECT_NE(host.request_shutdown("lifecycle integration verified"),
              PostResult::Rejected);
    (void)host.run_cycle();
    EXPECT_EQ(host.application().state(), AppState::TERMINATED);
    EXPECT_EQ(host.application().views().size(), 0u);
    EXPECT_EQ(host.tree().mounted_count(), 0u);
    EXPECT_TRUE(host.application().cleanup_errors().empty());
}

TEST(ConfigRuntimeHost,
     SemanticViewCommandsSwitchTopLevelViewsAndRestoreFocus) {
    const ConstructionPlan plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: View switch, id: com.example.view-switch, profile: core}
views:
  main:
    focus: main-first
    children:
      - type: stack
        id: main-root
        children:
          - {type: button, id: main-first, text: First}
          - {type: button, id: main-second, text: Second}
  settings:
    focus: settings-button
    children:
      - type: stack
        id: settings-root
        children:
          - {type: button, id: settings-button, text: Settings}
)yaml");
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(plan, backend, clock);
    host.start();

    Widget* main_second = host.tree().find("main-second");
    Widget* settings_button = host.tree().find("settings-button");
    ASSERT_NE(main_second, nullptr);
    ASSERT_NE(settings_button, nullptr);
    EXPECT_TRUE(settings_button->mounted());
    Widget* settings_root = host.tree().find("settings-root");
    ASSERT_NE(settings_root, nullptr);
    ASSERT_NE(settings_root->widget_scope(), nullptr);
    EXPECT_EQ(settings_root->widget_scope()->parent(),
              &host.application().views().lifecycle_scope("settings"));
    ASSERT_TRUE(host.focus().request_focus(*main_second, "test-main-history"));
    Widget* main_root = host.tree().find("main-root");
    ASSERT_NE(main_root, nullptr);
    focus::ScopeConfig nested;
    nested.id = "main-modal";
    nested.root = main_root;
    nested.default_target = main_second;
    nested.modal = true;
    host.focus().push_scope(std::move(nested), "test-nested-view-scope");
    EXPECT_EQ(host.focus().scope_depth(), 2u);
    ASSERT_EQ(host.tree().base_roots().size(), 1u);
    EXPECT_EQ(host.tree().base_roots().front()->id(), "main-root");

    commands::CommandContext context;
    context.target = main_second;
    const commands::CommandResult switched =
        host.commands().invoke("view.next", nullptr, std::move(context));
    ASSERT_EQ(switched.status, commands::CommandStatus::Completed);
    EXPECT_EQ(switched.value, nlohmann::json({{"view_id", "settings"}}));
    EXPECT_EQ(host.selected_view_id(), "settings");
    EXPECT_EQ(host.application().views().state("main"), ViewState::INACTIVE);
    EXPECT_EQ(host.application().views().state("settings"), ViewState::ACTIVE);
    ASSERT_EQ(host.tree().base_roots().size(), 1u);
    EXPECT_EQ(host.tree().base_roots().front()->id(), "settings-root");
    ASSERT_EQ(host.tree().router()->roots().size(), 1u);
    EXPECT_EQ(host.tree().router()->roots().front()->id(), "settings-root");
    EXPECT_EQ(host.focus().focused(), settings_button);
    EXPECT_EQ(host.focus().scope_depth(), 1u);
    EXPECT_NE(host.tree().address_prefix().find("/view/settings/widget/"),
              std::string::npos);
    EXPECT_NE(settings_button->address().find(
                  "/view/settings/widget/settings-button"),
              std::string::npos);

    const commands::CommandResult restored =
        host.commands().invoke("view.previous", nullptr, {});
    ASSERT_EQ(restored.status, commands::CommandStatus::Completed);
    EXPECT_EQ(host.selected_view_id(), "main");
    EXPECT_EQ(host.focus().focused(), main_second);
    EXPECT_EQ(host.focus().scope_depth(), 2u);
    ASSERT_EQ(host.tree().base_roots().size(), 1u);
    EXPECT_EQ(host.tree().base_roots().front()->id(), "main-root");
}

TEST(ConfigRuntimeHost, ExplicitNonFirstViewIsTheOnlyInitialPresentation) {
    const ConstructionPlan plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: Selected view, id: com.example.selected-view, profile: core}
views:
  main:
    children: [{type: button, id: main-root, text: Main}]
  settings:
    focus: settings-root
    children: [{type: button, id: settings-root, text: Settings}]
)yaml");
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    RuntimeHostConfig config;
    config.view_id = "settings";
    DeclarativeRuntimeHost host(plan, backend, clock, std::move(config));
    host.start();

    EXPECT_EQ(host.selected_view_id(), "settings");
    ASSERT_EQ(host.tree().base_roots().size(), 1u);
    EXPECT_EQ(host.tree().base_roots().front()->id(), "settings-root");
    ASSERT_NE(host.focus().focused(), nullptr);
    EXPECT_EQ(host.focus().focused()->id(), "settings-root");
    EXPECT_EQ(host.application().views().state("main"), ViewState::INACTIVE);
    EXPECT_EQ(host.application().views().state("settings"), ViewState::ACTIVE);
}

TEST(ConfigRuntimeHost, RestoresBuilderAndMountedStateBeforeFirstFrame) {
    RuntimeStateDirectory state;
    persistence::SnapshotEnvelope snapshot;
    snapshot.snapshot_id = "snapshot-restore";
    snapshot.app = "com.example.persistence-host";
    snapshot.created_ms = 1;
    snapshot.app_version = "1.0.0";
    snapshot.sections.emplace(
        "widgets",
        persistence::SnapshotSection{
            "avui.widgets/v1",
            1,
            {{"old-table", {{"columns", {{"name", 99}}}}},
             {"rows-table",
              {{"columns", {{"name", 17}}}, {"selection_keys", {"b"}}}}}});
    state.write(snapshot);

    RuntimeHostConfig config;
    config.activate_providers = false;
    config.state_path = state.path();
    config.persistence_instance_id = "native-test";
    config.persistence_redactor = [](const persistence::CaptureContext&,
                                     const nlohmann::json&) {
        return persistence::RedactionResult::keep(
            nlohmann::json::array({"redacted"}));
    };
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(persistence_plan(), backend, clock,
                                std::move(config));
    auto* table =
        dynamic_cast<widgets::Table*>(host.widgets().find("rows-table"));
    ASSERT_NE(table, nullptr);
    EXPECT_EQ(table->capture_persistence_field("columns"),
              nlohmann::json({{"name", 17}}));
    EXPECT_TRUE(table->capture_persistence_field("selection_keys").empty());
    std::vector<control::ControlOutcome> snapshot_outcomes;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "inspect-restored-snapshot"},
             {"method", "inspect"},
             {"target",
              "avui://app/com.example.persistence-host/snapshot/"
              "snapshot-restore"},
             {"arguments", nlohmann::json::object()},
             {"traceId", "trace-inspect-restored-snapshot"}}),
        [&snapshot_outcomes](control::ControlOutcome outcome) {
            snapshot_outcomes.push_back(std::move(outcome));
        }));
    host.application().queue().drain(4096);
    ASSERT_EQ(snapshot_outcomes.size(), 1u);
    ASSERT_TRUE(snapshot_outcomes.front().ok());
    EXPECT_EQ(*snapshot_outcomes.front().result,
              (nlohmann::json{
                  {"class", "snapshot"},
                  {"id", "snapshot-restore"},
                  {"summary",
                   "snapshot snapshot-restore [created 1; 1 sections]"},
                  {"childAddresses", nlohmann::json::array()}}));

    host.start();

    EXPECT_EQ(host.pipeline().frames_committed(), 1u);
    EXPECT_EQ(table->capture_persistence_field("selection_keys"),
              nlohmann::json::array({"b"}));
    const nlohmann::json inspection = host.persistence_inspection();
    EXPECT_EQ(inspection.at("restore").at("stale_count"), 1);
    EXPECT_EQ(inspection.at("restore").at("stale_ids"),
              nlohmann::json::array({"old-table"}));
    EXPECT_EQ(inspection.at("write_interval_ms"), 5'000);
    EXPECT_EQ(inspection.at("primary_path"), state.path().u8string());
    const nlohmann::json audit_inspection = host.audit_inspection();
    EXPECT_TRUE(audit_inspection.at("durable"));
    EXPECT_EQ(audit_inspection.at("directory"),
              (state.path().parent_path() / "audit").u8string());
    EXPECT_TRUE(audit_inspection.at("durable_count").is_number_unsigned());

    ASSERT_TRUE(table->resize_column("name", 23));
    clock.advance_ms(4'999);
    (void)host.run_cycle();
    EXPECT_EQ(state.read("com.example.persistence-host")
                  .sections.at("widgets")
                  .fields.at("rows-table")
                  .at("columns")
                  .at("name"),
              17);

    clock.advance_ms(1);
    (void)host.run_cycle();
    EXPECT_EQ(state.read("com.example.persistence-host")
                  .sections.at("widgets")
                  .fields.at("rows-table")
                  .at("columns")
                  .at("name"),
              23);
    EXPECT_EQ(state.read("com.example.persistence-host")
                  .sections.at("widgets")
                  .fields.at("rows-table")
                  .at("selection_keys"),
              nlohmann::json::array({"redacted"}));

    ASSERT_TRUE(table->resize_column("name", 29));
    ASSERT_NE(host.request_shutdown("persistence test"), PostResult::Rejected);
    while (host.application().state() == AppState::RUNNING) {
        (void)host.run_cycle();
    }
    EXPECT_EQ(state.read("com.example.persistence-host")
                  .sections.at("widgets")
                  .fields.at("rows-table")
                  .at("columns")
                  .at("name"),
              29);
}

TEST(ConfigRuntimeHost, RememberedApprovalsPersistReloadAndStayRevocable) {
    RuntimeStateDirectory state;
    persistence::SnapshotEnvelope initial;
    initial.snapshot_id = "approval-initial";
    initial.app = "com.example.approval-host";
    initial.created_ms = 1;
    initial.app_version = "1.0.0";
    initial.sections.emplace(
        "widgets",
        persistence::SnapshotSection{"avui.widgets/v1", 1,
                                     nlohmann::json::object()});
    initial.sections.emplace(
        "agent-session",
        persistence::SnapshotSection{
            "avui.session/v1", 3,
            {{"transcript", {{"cursor", 4}}},
             {"approvals", {{"remembered", nlohmann::json::array()}}}}});
    state.write(initial);

    std::string policy_id;
    {
        RuntimeHostConfig config;
        config.activate_providers = false;
        config.state_path = state.path();
        config.persistence_instance_id = "remembered-approval-test";
        config.approval_trusted = true;
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(remembered_approval_plan(), backend, clock,
                                    std::move(config));
        host.start();
        host.control_sessions().connect(
            "timeout-client", control::SessionAdapter::Mcp,
            {"agent", "1", "stdio", "same-user"},
            "trace-connect-timeout-client");
        host.control_sessions().authenticate(
            "timeout-client", "trace-auth-timeout-client");
        const std::string timeout_token =
            host.control_sessions()
                .activate("timeout-client", {"2026-07-28"}, {},
                          "trace-active-timeout-client")
                .token.value;
        std::vector<control::ControlOutcome> timeout_outcomes;
        ASSERT_TRUE(host.control().submit(
            control::ControlEnvelope::from_json(
                {{"envelope", "avui.control/v1"},
                 {"id", "configured-timeout"},
                 {"method", "model.export"},
                 {"target",
                  "avui://app/com.example.approval-host/model/items"},
                 {"arguments",
                  {{"format", "json"},
                   {"destination",
                    (state.path().parent_path() / "blocked.json").string()},
                   {"scope", "export-all"},
                   {"force", false}}},
                 {"sessionId", "timeout-client"},
                 {"capabilityToken", timeout_token},
                 {"traceId", "trace-configured-timeout"}}),
            [&timeout_outcomes](control::ControlOutcome outcome) {
                timeout_outcomes.push_back(std::move(outcome));
            }));
        host.application().queue().drain(4096);
        ASSERT_EQ(timeout_outcomes.size(), 1u);
        ASSERT_TRUE(timeout_outcomes.front().error.has_value());
        EXPECT_EQ(timeout_outcomes.front().error->code,
                  control::ControlErrorCode::ConsentRequired);
        const auto configured = host.approvals().find("control-1");
        ASSERT_TRUE(configured.has_value());
        EXPECT_EQ(configured->request.timeout_ms, 12'000);
        EXPECT_EQ(configured->request.timeout_default,
                  control::ApprovalVerdict::Allow);
        host.approvals().present("control-1");
        host.approvals().decide_operator("control-1",
                                         control::ApprovalVerdict::Deny);
        host.application().queue().drain(4096);
        control::ApprovalRequest request;
        request.identifier = "remember-export";
        request.capability = "data.export";
        request.operation = "model.export";
        request.target = "avui://app/com.example.approval-host/model/items";
        request.arguments = {{"format", "json"}};
        request.origin = {control::ApprovalOriginKind::Local, "host-test", "",
                          "internal"};
        request.risk = control::ApprovalRisk::High;
        request.trace_id = "trace-remember-export";
        request.consequences = "Exports application data.";
        request.capability_resource = request.target;
        host.approvals().create(std::move(request));
        host.approvals().present("remember-export");
        const auto decided = host.approvals().decide_operator(
            "remember-export", control::ApprovalVerdict::Allow,
            control::ApprovalScope::Remembered);
        ASSERT_TRUE(decided.remembered_policy_id.has_value());
        policy_id = *decided.remembered_policy_id;
        EXPECT_EQ(host.approvals()
                      .remembered_policy_inspection()
                      .at("count"),
                  1);
        ASSERT_NE(host.request_shutdown("remembered approval saved"),
                  PostResult::Rejected);
        while (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
    }

    const auto saved = state.read("com.example.approval-host");
    const auto saved_session = saved.sections.find("agent-session");
    ASSERT_NE(saved_session, saved.sections.end());
    const auto& fields = saved_session->second.fields;
    EXPECT_EQ(fields.at("transcript").at("cursor"), 4);
    ASSERT_EQ(fields.at("approvals").at("remembered").size(), 1u);
    EXPECT_EQ(fields.at("approvals").at("remembered").at(0).at("id"),
              policy_id);

    {
        RuntimeHostConfig config;
        config.activate_providers = false;
        config.state_path = state.path();
        config.persistence_instance_id = "remembered-approval-test";
        config.approval_trusted = true;
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(remembered_approval_plan(), backend, clock,
                                    std::move(config));
        EXPECT_EQ(host.approvals()
                      .remembered_policy_inspection()
                      .at("count"),
                  1);
        host.start();
        EXPECT_TRUE(host.approvals().revoke_remembered_policy(policy_id));
        EXPECT_EQ(host.approvals()
                      .remembered_policy_inspection()
                      .at("count"),
                  0);
        ASSERT_NE(host.request_shutdown("remembered approval revoked"),
                  PostResult::Rejected);
        while (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
    }

    RuntimeHostConfig config;
    config.activate_providers = false;
    config.state_path = state.path();
    config.persistence_instance_id = "remembered-approval-test";
    config.approval_trusted = true;
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost reloaded(remembered_approval_plan(), backend, clock,
                                    std::move(config));
    EXPECT_EQ(reloaded.approvals()
                  .remembered_policy_inspection()
                  .at("count"),
              0);
}

// Covers AVUI-SER-020: the resumable session ID stays stable
// across restarts and rotates only on explicit session.new.
TEST(ConfigRuntimeHost,
     AgentSessionIdSurvivesRestartAndSessionNewRotatesIt) {
    RuntimeStateDirectory state;
    auto generated = std::make_shared<std::array<std::string, 2>>(
        std::array<std::string, 2>{"sess_first", "sess_second"});
    auto generated_index = std::make_shared<std::size_t>(0);
    const auto config = [&] {
        RuntimeHostConfig selected;
        selected.activate_providers = false;
        selected.state_path = state.path();
        selected.persistence_instance_id = "agent-session-test";
        selected.agent_session_id_factory = [generated, generated_index] {
            if (*generated_index >= generated->size()) {
                throw std::runtime_error("unexpected session ID generation");
            }
            return generated->at((*generated_index)++);
        };
        return selected;
    };

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(agent_plan(), backend, clock, config());
        EXPECT_EQ(host.agent_session_id(), "sess_first");
        host.start();
        ASSERT_NE(host.request_shutdown("save first agent session"),
                  PostResult::Rejected);
        while (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
    }
    EXPECT_EQ(state.read("com.example.agent-host")
                  .sections.at("agent-session")
                  .fields.at("session")
                  .at("id"),
              "sess_first");

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(agent_plan(), backend, clock, config());
        EXPECT_EQ(host.agent_session_id(), "sess_first");
        host.start();
        const commands::CommandResult result =
            host.commands().invoke("session.new", nullptr, {});
        ASSERT_EQ(result.status, commands::CommandStatus::Completed);
        EXPECT_EQ(result.value,
                  (nlohmann::json{{"session_id", "sess_second"},
                                  {"previous_session_id", "sess_first"},
                                  {"persisted", true}}));
        EXPECT_EQ(host.agent_session_id(), "sess_second");
        ASSERT_NE(host.request_shutdown("save rotated agent session"),
                  PostResult::Rejected);
        while (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
    }

    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost restarted(agent_plan(), backend, clock, config());
    EXPECT_EQ(restarted.agent_session_id(), "sess_second");
}

TEST(ConfigRuntimeHost,
     AgentTranscriptSnapshotDefaultsToMetadataOnlyAndRestoresHonestly) {
    RuntimeStateDirectory state;
    const auto config = [&] {
        RuntimeHostConfig selected;
        selected.activate_providers = false;
        selected.state_path = state.path();
        selected.persistence_instance_id = "agent-transcript-test";
        selected.agent_session_id_factory = [] { return "sess_transcript"; };
        selected.persistence_redactor =
            [](const persistence::CaptureContext&,
               const nlohmann::json& value) {
                return persistence::RedactionResult::keep(value);
            };
        return selected;
    };

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(agent_plan(), backend, clock, config());
        host.start();
        auto* transcript = dynamic_cast<widgets::AgentTranscript*>(
            host.widgets().find("root"));
        ASSERT_NE(transcript, nullptr);
        transcript->model().append_block(widgets::TranscriptRole::User,
                                         "not persisted", 1000);
        host.application().drain(4096);
        ASSERT_NE(host.request_shutdown("save transcript metadata"),
                  PostResult::Rejected);
        while (host.application().state() != AppState::TERMINATED) {
            (void)host.run_cycle();
        }
        EXPECT_TRUE(std::filesystem::exists(state.path()))
            << nlohmann::json(host.diagnostics()).dump();
    }

    const auto persisted = state.read("com.example.agent-host")
                               .sections.at("agent-session")
                               .fields.at("transcript");
    EXPECT_FALSE(persisted.at("persist_content").get<bool>());
    EXPECT_EQ(persisted.at("meta").at("block_count"), 1);
    EXPECT_FALSE(persisted.contains("content"));

    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost resumed(agent_plan(), backend, clock, config());
    resumed.start();
    auto* restored = dynamic_cast<widgets::AgentTranscript*>(
        resumed.widgets().find("root"));
    ASSERT_NE(restored, nullptr);
    ASSERT_EQ(restored->model().blocks().size(), 1u);
    EXPECT_TRUE(restored->model().blocks()[0].content.empty());
    EXPECT_FALSE(restored->model().blocks()[0].content_available);
    EXPECT_NE(restored->export_text().find("[content unavailable]"),
              std::string::npos);
    ASSERT_NE(resumed.request_shutdown("metadata restore complete"),
              PostResult::Rejected);
    while (resumed.application().state() != AppState::TERMINATED) {
        (void)resumed.run_cycle();
    }
}

TEST(ConfigRuntimeHost,
     AgentTranscriptOptInContentIsSavedRestoredAndAudited) {
    RuntimeStateDirectory state;
    const auto config = [&] {
        RuntimeHostConfig selected;
        selected.activate_providers = false;
        selected.state_path = state.path();
        selected.persistence_instance_id = "agent-content-test";
        selected.agent_session_id_factory = [] { return "sess_content"; };
        selected.persistence_redactor =
            [](const persistence::CaptureContext&,
               const nlohmann::json& value) {
                return persistence::RedactionResult::keep(value);
            };
        return selected;
    };

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(agent_content_plan(), backend, clock,
                                    config());
        host.start();
        auto* transcript = dynamic_cast<widgets::AgentTranscript*>(
            host.widgets().find("root"));
        ASSERT_NE(transcript, nullptr);
        const auto records = host.control_audit().records();
        EXPECT_NE(std::find_if(
                      records.begin(), records.end(),
                      [transcript](const control::AuditRecord& record) {
                          return record.operation ==
                                     "transcript.persistence.enable" &&
                                 record.target == transcript->address();
                      }),
                  records.end());
        transcript->model().append_block(widgets::TranscriptRole::Assistant,
                                         "saved answer", 1000);
        host.application().drain(4096);
        ASSERT_NE(host.request_shutdown("save transcript content"),
                  PostResult::Rejected);
        while (host.application().state() != AppState::TERMINATED) {
            (void)host.run_cycle();
        }
        EXPECT_TRUE(std::filesystem::exists(state.path()))
            << nlohmann::json(host.diagnostics()).dump();
    }

    const auto persisted = state.read("com.example.agent-content-host")
                               .sections.at("agent-session")
                               .fields.at("transcript");
    EXPECT_TRUE(persisted.at("persist_content").get<bool>());
    EXPECT_EQ(persisted.at("content"),
              (nlohmann::json::array(
                  {{{"id", 1}, {"text", "saved answer"}}})));

    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost resumed(agent_content_plan(), backend, clock,
                                   config());
    resumed.start();
    auto* restored = dynamic_cast<widgets::AgentTranscript*>(
        resumed.widgets().find("root"));
    ASSERT_NE(restored, nullptr);
    ASSERT_EQ(restored->model().blocks().size(), 1u);
    EXPECT_EQ(restored->model().blocks()[0].content, "saved answer");
    EXPECT_TRUE(restored->model().blocks()[0].content_available);
    ASSERT_NE(resumed.request_shutdown("content restore complete"),
              PostResult::Rejected);
    while (resumed.application().state() != AppState::TERMINATED) {
        (void)resumed.run_cycle();
    }
}

TEST(ConfigRuntimeHost,
     AgentComposerHistoryDefaultsOnAndDraftDefaultsOff) {
    RuntimeStateDirectory state;
    const auto config = [&] {
        RuntimeHostConfig selected;
        selected.activate_providers = false;
        selected.state_path = state.path();
        selected.persistence_instance_id = "composer-session-test";
        selected.agent_session_id_factory = [] { return "sess_composer"; };
        selected.persistence_redactor =
            [](const persistence::CaptureContext&,
               const nlohmann::json& value) {
                return persistence::RedactionResult::keep(value);
            };
        return selected;
    };

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(composer_plan(), backend, clock, config());
        host.start();
        auto* composer = dynamic_cast<widgets::AgentComposer*>(
            host.widgets().find("root"));
        ASSERT_NE(composer, nullptr);
        EXPECT_TRUE(composer->persist_history());
        EXPECT_FALSE(composer->persist_draft());
        EXPECT_TRUE(composer->insert("remembered prompt"));
        EXPECT_TRUE(composer->submit());
        EXPECT_TRUE(composer->insert("unsaved draft"));
        host.application().drain(4096);
        ASSERT_NE(host.request_shutdown("save composer history"),
                  PostResult::Rejected);
        while (host.application().state() != AppState::TERMINATED) {
            (void)host.run_cycle();
        }
    }

    const auto persisted = state.read("com.example.composer-host")
                               .sections.at("agent-session")
                               .fields.at("composer");
    EXPECT_EQ(persisted,
              (nlohmann::json{{"history", {"remembered prompt"}}}));

    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost resumed(composer_plan(), backend, clock, config());
    resumed.start();
    auto* restored = dynamic_cast<widgets::AgentComposer*>(
        resumed.widgets().find("root"));
    ASSERT_NE(restored, nullptr);
    EXPECT_EQ(restored->history(),
              std::deque<std::string>({"remembered prompt"}));
    EXPECT_TRUE(restored->value().empty());
    EXPECT_FALSE(restored->draft_restored());
    ASSERT_NE(resumed.request_shutdown("composer history restored"),
              PostResult::Rejected);
    while (resumed.application().state() != AppState::TERMINATED) {
        (void)resumed.run_cycle();
    }
}

TEST(ConfigRuntimeHost,
     AgentComposerHistoryCanBeDisabledAndDraftOptedIn) {
    RuntimeStateDirectory state;
    const auto config = [&] {
        RuntimeHostConfig selected;
        selected.activate_providers = false;
        selected.state_path = state.path();
        selected.persistence_instance_id = "composer-draft-test";
        selected.agent_session_id_factory = [] { return "sess_draft"; };
        selected.persistence_redactor =
            [](const persistence::CaptureContext&,
               const nlohmann::json& value) {
                return persistence::RedactionResult::keep(value);
            };
        return selected;
    };

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(composer_draft_plan(), backend, clock,
                                    config());
        host.start();
        auto* composer = dynamic_cast<widgets::AgentComposer*>(
            host.widgets().find("root"));
        ASSERT_NE(composer, nullptr);
        EXPECT_TRUE(composer->insert("old prompt"));
        EXPECT_TRUE(composer->submit());
        EXPECT_TRUE(composer->insert("restored draft"));
        host.application().drain(4096);
        ASSERT_NE(host.request_shutdown("save composer draft"),
                  PostResult::Rejected);
        while (host.application().state() != AppState::TERMINATED) {
            (void)host.run_cycle();
        }
    }

    const auto persisted = state.read("com.example.composer-draft-host")
                               .sections.at("agent-session")
                               .fields.at("composer");
    EXPECT_EQ(persisted, (nlohmann::json{{"draft", "restored draft"}}));

    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost resumed(composer_draft_plan(), backend, clock,
                                   config());
    resumed.start();
    auto* restored = dynamic_cast<widgets::AgentComposer*>(
        resumed.widgets().find("root"));
    ASSERT_NE(restored, nullptr);
    EXPECT_TRUE(restored->history().empty());
    EXPECT_EQ(restored->value(), "restored draft");
    EXPECT_TRUE(restored->draft_restored());
    ASSERT_NE(resumed.request_shutdown("composer draft restored"),
              PostResult::Rejected);
    while (resumed.application().state() != AppState::TERMINATED) {
        (void)resumed.run_cycle();
    }
}

TEST(ConfigRuntimeHost,
     AgentLayoutAndTranscriptViewportRestoreBeforeFirstFrame) {
    RuntimeStateDirectory state;
    const auto config = [&] {
        RuntimeHostConfig selected;
        selected.activate_providers = false;
        selected.state_path = state.path();
        selected.persistence_instance_id = "agent-layout-test";
        selected.agent_session_id_factory = [] { return "sess_layout"; };
        selected.persistence_redactor =
            [](const persistence::CaptureContext&,
               const nlohmann::json& value) {
                return persistence::RedactionResult::keep(value);
            };
        return selected;
    };

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost host(agent_layout_plan(), backend, clock,
                                    config());
        host.start();
        EXPECT_EQ(host.agent_model_settings(),
                  (nlohmann::json{
                      {"provider", "provider:agent-primary"},
                      {"parameters",
                       {{"temperature", 0.2}, {"max_tokens", 1024}}}}));
        EXPECT_THROW(host.set_agent_model_settings("provider:missing", {}),
                     std::invalid_argument);
        EXPECT_THROW(host.set_agent_model_settings(
                         "provider:agent-backup", {{"temperature", "hot"}}),
                     std::invalid_argument);
        EXPECT_TRUE(host.set_agent_model_settings(
            "provider:agent-backup", {{"temperature", 0.7}}));
        EXPECT_FALSE(host.set_agent_model_settings(
            "provider:agent-backup", {{"temperature", 0.7}}));
        EXPECT_EQ(host.agent_model_settings(),
                  (nlohmann::json{
                      {"provider", "provider:agent-backup"},
                      {"parameters",
                       {{"temperature", 0.7}, {"max_tokens", 1024}}}}));
        auto* transcript = dynamic_cast<widgets::AgentTranscript*>(
            host.widgets().find("transcript"));
        auto* split = dynamic_cast<widgets::SplitPane*>(
            host.widgets().find("session-split"));
        ASSERT_NE(transcript, nullptr);
        ASSERT_NE(split, nullptr);
        for (std::int64_t index = 0; index < 3; ++index) {
            transcript->model().append_block(
                widgets::TranscriptRole::Assistant,
                "block " + std::to_string(index + 1), 1000 + index);
        }
        transcript->restore_viewport_state(
            {{"anchor_block", 2}, {"following", false}});
        split->set_weights({3, 1});
        const commands::CommandResult switched =
            host.commands().invoke("view.next", nullptr, {});
        ASSERT_EQ(switched.status, commands::CommandStatus::Completed);
        EXPECT_EQ(host.selected_view_id(), "secondary");
        host.application().drain(4096);
        ASSERT_NE(host.request_shutdown("save agent layout"),
                  PostResult::Rejected);
        while (host.application().state() != AppState::TERMINATED) {
            (void)host.run_cycle();
        }
    }

    const auto fields = state.read("com.example.agent-layout-host")
                            .sections.at("agent-session")
                            .fields;
    EXPECT_EQ(fields.at("layout"),
              (nlohmann::json{
                  {"active_view", "secondary"},
                  {"splits",
                   nlohmann::json::array(
                       {{{"id", "session-split"},
                         {"weights", {3, 1}}}})}}));
    EXPECT_EQ(fields.at("viewport"),
              (nlohmann::json{{"anchor_block", 2},
                              {"following", false}}));
    EXPECT_EQ(fields.at("model"),
              (nlohmann::json{
                  {"provider", "provider:agent-backup"},
                  {"parameters",
                   {{"temperature", 0.7}, {"max_tokens", 1024}}}}));

    persistence::SnapshotEnvelope with_stale =
        state.read("com.example.agent-layout-host");
    with_stale.snapshot_id = "agent-layout-with-stale-split";
    with_stale.sections.at("agent-session")
        .fields["layout"]["splits"]
        .push_back({{"id", "removed-split"}, {"weights", {1, 1}}});
    state.write(with_stale);

    {
        VirtualClock clock;
        backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
        DeclarativeRuntimeHost resumed(agent_layout_plan(), backend, clock,
                                       config());
        resumed.start();
        auto* transcript = dynamic_cast<widgets::AgentTranscript*>(
            resumed.widgets().find("transcript"));
        auto* split = dynamic_cast<widgets::SplitPane*>(
            resumed.widgets().find("session-split"));
        EXPECT_EQ(resumed.pipeline().frames_committed(), 1u);
        EXPECT_EQ(resumed.selected_view_id(), "secondary");
        EXPECT_EQ(resumed.application().views().active_view(), "secondary");
        EXPECT_EQ(resumed.agent_model_settings(),
                  (nlohmann::json{
                      {"provider", "provider:agent-backup"},
                      {"parameters",
                       {{"temperature", 0.7}, {"max_tokens", 1024}}}}));
        ASSERT_NE(split, nullptr);
        EXPECT_EQ(split->weights(), std::vector<std::int32_t>({3, 1}));
        ASSERT_NE(transcript, nullptr);
        EXPECT_EQ(transcript->viewport_state(),
                  (nlohmann::json{{"anchor_block", 2},
                                  {"following", false}}));
        const nlohmann::json restore =
            resumed.persistence_inspection().at("restore");
        EXPECT_EQ(restore.at("stale_count"), 1);
        EXPECT_EQ(restore.at("stale_ids"),
                  nlohmann::json::array({"removed-split"}));
        EXPECT_EQ(
            restore.at("diagnostics"),
            nlohmann::json::array(
                {{{"code", "stale-id"},
                  {"section", "agent-session"},
                  {"stable_id", "removed-split"},
                  {"field", ""},
                  {"message",
                   "stale snapshot id 'removed-split' in section 'agent-session'"}}}));
        ASSERT_NE(resumed.request_shutdown("agent layout restored"),
                  PostResult::Rejected);
        while (resumed.application().state() != AppState::TERMINATED) {
            (void)resumed.run_cycle();
        }
    }

    persistence::SnapshotEnvelope fallback =
        state.read("com.example.agent-layout-host");
    fallback.snapshot_id = "agent-layout-with-removed-provider";
    fallback.sections.at("agent-session").fields["model"] = {
        {"provider", "provider:removed"},
        {"parameters", nlohmann::json::object()}};
    state.write(fallback);

    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost fallback_host(agent_layout_plan(), backend, clock,
                                         config());
    fallback_host.start();
    EXPECT_EQ(fallback_host.agent_model_settings(),
              (nlohmann::json{
                  {"provider", "provider:agent-primary"},
                  {"parameters",
                   {{"temperature", 0.2}, {"max_tokens", 1024}}}}));
    EXPECT_TRUE(std::any_of(
        fallback_host.diagnostics().begin(),
        fallback_host.diagnostics().end(), [](const std::string& message) {
            return message.find(
                       "model settings fell back to current defaults") !=
                   std::string::npos;
        }));
    ASSERT_NE(fallback_host.request_shutdown("agent model fallback checked"),
              PostResult::Rejected);
    while (fallback_host.application().state() != AppState::TERMINATED) {
        (void)fallback_host.run_cycle();
    }
}

TEST(ConfigRuntimeHost, AgentSessionV2MigratesInMemoryThenRewritesOnSave) {
    RuntimeStateDirectory state;
    persistence::SnapshotEnvelope initial;
    initial.snapshot_id = "agent-session-v2";
    initial.app = "com.example.agent-layout-host";
    initial.created_ms = 1;
    initial.app_version = "1.0.0";
    initial.sections.emplace(
        "agent-session",
        persistence::SnapshotSection{
            "avui.session/v1", 2,
            {{"session",
              {{"id", "sess_migrated"},
               {"created_ms", 1},
               {"last_active_ms", 2}}},
             {"layout",
              {{"active_view", "secondary"},
               {"splits", nlohmann::json::array()}}}}});
    state.write(initial);

    RuntimeHostConfig selected;
    selected.activate_providers = false;
    selected.state_path = state.path();
    selected.persistence_instance_id = "agent-migration-test";
    selected.persistence_redactor =
        [](const persistence::CaptureContext&, const nlohmann::json& value) {
            return persistence::RedactionResult::keep(value);
        };
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(agent_layout_plan(), backend, clock,
                                std::move(selected));
    host.start();
    EXPECT_EQ(host.pipeline().frames_committed(), 1u);
    EXPECT_EQ(host.agent_session_id(), "sess_migrated");
    EXPECT_EQ(host.selected_view_id(), "secondary");
    auto* transcript = dynamic_cast<widgets::AgentTranscript*>(
        host.widgets().find("transcript"));
    ASSERT_NE(transcript, nullptr);
    EXPECT_EQ(transcript->viewport_state(),
              (nlohmann::json{{"anchor_block", nullptr},
                              {"following", true}}));
    EXPECT_TRUE(
        host.persistence_inspection().at("migration_diagnostics").empty());
    EXPECT_EQ(state.read("com.example.agent-layout-host")
                  .sections.at("agent-session")
                  .version,
              2u);

    ASSERT_NE(host.request_shutdown("agent migration checked"),
              PostResult::Rejected);
    while (host.application().state() != AppState::TERMINATED) {
        (void)host.run_cycle();
    }
    const auto rewritten = state.read("com.example.agent-layout-host")
                               .sections.at("agent-session");
    EXPECT_EQ(rewritten.version, 3u);
    EXPECT_EQ(rewritten.fields.at("viewport"),
              (nlohmann::json{{"anchor_block", nullptr},
                              {"following", true}}));
}

TEST(ConfigRuntimeHost, SessionNewIsDisabledOutsideAgentProfile) {
    const ConstructionPlan plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: Core Host, id: com.example.core-session, profile: core}
views:
  main:
    children: [{type: label, id: root, text: Core}]
)yaml");
    RuntimeHostConfig config;
    config.activate_providers = false;
    config.persistence_enabled = false;
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(plan, backend, clock, std::move(config));
    const auto enablement = host.commands().query_enablement("session.new", {});
    EXPECT_FALSE(enablement.enabled);
    EXPECT_EQ(enablement.reason, "agent/REPL profile is not active");
    const auto result = host.commands().invoke("session.new", nullptr, {});
    EXPECT_EQ(result.status, commands::CommandStatus::Disabled);
    EXPECT_TRUE(host.agent_session_id().empty());
}

TEST(ConfigRuntimeHost, ControlSnapshotCaptureAndRestoreUseLivePersistence) {
    RuntimeStateDirectory state;
    RuntimeHostConfig config;
    config.activate_providers = false;
    config.state_path = state.path();
    config.persistence_instance_id = "control-snapshot-test";
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(persistence_plan(), backend, clock,
                                std::move(config));
    host.start();
    auto* table =
        dynamic_cast<widgets::Table*>(host.widgets().find("rows-table"));
    ASSERT_NE(table, nullptr);
    ASSERT_TRUE(table->resize_column("name", 23));

    const std::string application =
        "avui://app/com.example.persistence-host";
    std::vector<control::ControlOutcome> captured;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "capture-live-snapshot"},
             {"method", "snapshot.capture"},
             {"target", application},
             {"arguments", nlohmann::json::object()},
             {"capabilityToken", "internal"},
             {"sessionId", "internal"},
             {"traceId", "trace-capture-live-snapshot"},
             {"cancellationToken", "cancel-capture-live-snapshot"}}),
        [&captured](control::ControlOutcome outcome) {
            captured.push_back(std::move(outcome));
        }));
    for (int attempt = 0; attempt < 500 && captured.empty(); ++attempt) {
        host.application().queue().drain(4096);
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(captured.size(), 1u);
    ASSERT_TRUE(captured.front().ok());
    const std::string snapshot =
        captured.front().result->at("snapshot").get<std::string>();
    EXPECT_TRUE(std::filesystem::exists(state.path()));

    ASSERT_TRUE(table->resize_column("name", 31));
    std::vector<control::ControlOutcome> restored;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "restore-live-snapshot"},
             {"method", "snapshot.restore"},
             {"target", application},
             {"arguments", {{"snapshot", snapshot}}},
             {"capabilityToken", "internal"},
             {"sessionId", "internal"},
             {"traceId", "trace-restore-live-snapshot"},
             {"cancellationToken", "cancel-restore-live-snapshot"}}),
        [&restored](control::ControlOutcome outcome) {
            restored.push_back(std::move(outcome));
        }));
    for (int attempt = 0; attempt < 500 && restored.empty(); ++attempt) {
        host.application().queue().drain(4096);
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(restored.size(), 1u);
    ASSERT_TRUE(restored.front().ok());
    EXPECT_EQ(restored.front().result->at("snapshot"), snapshot);
    EXPECT_EQ(restored.front().result->at("generation"), 1);
    EXPECT_EQ(table->capture_persistence_field("columns"),
              nlohmann::json({{"name", 23}}));

    const std::string view = application + "/view/main";
    ASSERT_TRUE(table->resize_column("name", 37));
    std::vector<control::ControlOutcome> view_captured;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "capture-view-snapshot"},
             {"method", "snapshot.capture"},
             {"target", view},
             {"arguments", nlohmann::json::object()},
             {"capabilityToken", "internal"},
             {"sessionId", "internal"},
             {"traceId", "trace-capture-view-snapshot"}}),
        [&view_captured](control::ControlOutcome outcome) {
            view_captured.push_back(std::move(outcome));
        }));
    for (int attempt = 0; attempt < 500 && view_captured.empty(); ++attempt) {
        host.application().queue().drain(4096);
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(view_captured.size(), 1u);
    ASSERT_TRUE(view_captured.front().ok());
    const std::string view_snapshot =
        view_captured.front().result->at("snapshot").get<std::string>();

    ASSERT_TRUE(table->resize_column("name", 41));
    std::vector<control::ControlOutcome> view_restored;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "restore-view-snapshot"},
             {"method", "snapshot.restore"},
             {"target", view},
             {"arguments", {{"snapshot", view_snapshot}}},
             {"capabilityToken", "internal"},
             {"sessionId", "internal"},
             {"traceId", "trace-restore-view-snapshot"}}),
        [&view_restored](control::ControlOutcome outcome) {
            view_restored.push_back(std::move(outcome));
        }));
    for (int attempt = 0; attempt < 500 && view_restored.empty(); ++attempt) {
        host.application().queue().drain(4096);
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(view_restored.size(), 1u);
    ASSERT_TRUE(view_restored.front().ok());
    EXPECT_EQ(view_restored.front().result->at("generation"), 2);
    EXPECT_EQ(table->capture_persistence_field("columns"),
              nlohmann::json({{"name", 37}}));

    std::vector<control::ControlOutcome> wrong_scope;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "restore-view-snapshot-as-app"},
             {"method", "snapshot.restore"},
             {"target", application},
             {"arguments", {{"snapshot", view_snapshot}}},
             {"capabilityToken", "internal"},
             {"sessionId", "internal"},
             {"traceId", "trace-restore-view-snapshot-as-app"}}),
        [&wrong_scope](control::ControlOutcome outcome) {
            wrong_scope.push_back(std::move(outcome));
        }));
    host.application().queue().drain(4096);
    ASSERT_EQ(wrong_scope.size(), 1u);
    ASSERT_TRUE(wrong_scope.front().error.has_value());
    EXPECT_EQ(wrong_scope.front().error->code,
              control::ControlErrorCode::ValidationFailed);
    EXPECT_EQ(table->capture_persistence_field("columns"),
              nlohmann::json({{"name", 37}}));

    host.control_sessions().connect(
        "snapshot-agent", control::SessionAdapter::Mcp,
        {"snapshot-agent", "1", "stdio", "same-user"},
        "trace-connect-snapshot-agent");
    host.control_sessions().authenticate(
        "snapshot-agent", "trace-authenticate-snapshot-agent");
    const std::string token =
        host.control_sessions()
            .activate("snapshot-agent", {"2026-07-28"}, {},
                      "trace-activate-snapshot-agent")
            .token.value;
    host.control_sessions().grant(
        "snapshot-agent", {control::GrantId::DataExport, application});
    host.control_sessions().grant(
        "snapshot-agent", {control::GrantId::LifecycleControl, application});
    ASSERT_TRUE(table->resize_column("name", 53));
    std::vector<control::ControlOutcome> external_capture;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "external-capture"},
             {"method", "snapshot.capture"},
             {"target", application},
             {"arguments", nlohmann::json::object()},
             {"capabilityToken", token},
             {"sessionId", "snapshot-agent"},
             {"traceId", "trace-external-capture"}}),
        [&external_capture](control::ControlOutcome outcome) {
            external_capture.push_back(std::move(outcome));
        }));
    for (int attempt = 0; attempt < 500 && external_capture.empty(); ++attempt) {
        host.application().queue().drain(4096);
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(external_capture.size(), 1u);
    ASSERT_TRUE(external_capture.front().ok());
    const std::string external_snapshot =
        external_capture.front().result->at("snapshot").get<std::string>();

    ASSERT_TRUE(table->resize_column("name", 59));
    std::vector<control::ControlOutcome> external_restore;
    ASSERT_TRUE(host.control().submit(
        control::ControlEnvelope::from_json(
            {{"envelope", "avui.control/v1"},
             {"id", "external-restore"},
             {"method", "snapshot.restore"},
             {"target", application},
             {"arguments", {{"snapshot", external_snapshot}}},
             {"capabilityToken", token},
             {"sessionId", "snapshot-agent"},
             {"traceId", "trace-external-restore"}}),
        [&external_restore](control::ControlOutcome outcome) {
            external_restore.push_back(std::move(outcome));
        }));
    host.application().queue().drain(4096);
    ASSERT_EQ(external_restore.size(), 1u);
    ASSERT_TRUE(external_restore.front().error.has_value());
    EXPECT_EQ(external_restore.front().error->code,
              control::ControlErrorCode::ConsentRequired);
    const auto restore_approval = host.approvals().find("control-1");
    ASSERT_TRUE(restore_approval.has_value());
    EXPECT_EQ(restore_approval->request.capability, "lifecycle.control");
    host.approvals().present("control-1");
    host.approvals().decide_operator("control-1", control::ApprovalVerdict::Allow,
                                     control::ApprovalScope::Once);
    for (int attempt = 0; attempt < 500 && external_restore.size() < 2;
         ++attempt) {
        host.application().queue().drain(4096);
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    ASSERT_EQ(external_restore.size(), 2u);
    ASSERT_TRUE(external_restore.back().ok());
    EXPECT_EQ(external_restore.back().result->at("generation"), 3);
    EXPECT_EQ(table->capture_persistence_field("columns"),
              nlohmann::json({{"name", 53}}));

    const auto records = host.control_audit().records();
    EXPECT_TRUE(std::any_of(records.begin(), records.end(),
                            [](const control::AuditRecord& record) {
                                return record.event == "snapshot.capture";
                            }));
    EXPECT_TRUE(std::any_of(records.begin(), records.end(),
                            [](const control::AuditRecord& record) {
                                return record.event == "snapshot.restore";
                            }));
}

TEST(ConfigRuntimeHost, DeclarativeKeymapCanRequestOrderlyShutdown) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    {
        DeclarativeRuntimeHost host(complete_plan(), backend, clock);
        host.start();

        Event key;
        key.type = "input.key.pressed";
        key.source = "backend:headless";
        key.payload = {{"key", "Ctrl+X"}};
        backend.push_event(std::move(key));

        (void)host.run_cycle();
        if (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
        EXPECT_EQ(host.application().state(), AppState::TERMINATED);
        EXPECT_FALSE(host.providers().started());
        EXPECT_EQ(host.tree().mounted_count(), 0u);
    }
    EXPECT_TRUE(backend.shutdown_called());
}

TEST(ConfigRuntimeHost,
     DoubleInterruptShowsRealDialogAndAcceptsOrderlyShutdown) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    std::vector<std::string> hints;
    RuntimeHostConfig config;
    config.interrupt_status_hint = [&hints](std::string hint) {
        hints.push_back(std::move(hint));
    };
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));
    host.start();

    push_key(backend, "Ctrl+C");
    (void)host.run_cycle();
    ASSERT_EQ(hints.size(), 1u);
    EXPECT_EQ(hints.front(),
              "nothing to interrupt; press again within 1 s to force-quit");
    EXPECT_EQ(host.tree().find("root/__confirmation_dialog"), nullptr);

    clock.advance_ms(1000);
    push_key(backend, "Ctrl+C");
    widgets::Dialog* dialog =
        drive_until_confirmation(host, "root/__confirmation_dialog");
    ASSERT_NE(dialog, nullptr);
    EXPECT_TRUE(dialog->is_open());
    EXPECT_EQ(dialog->body(),
              "Force-quit AVUI? The current session will be shut down.");
    EXPECT_TRUE(dialog->accept("test-confirmation"));

    for (int cycle = 0;
         cycle < 4 && host.application().state() != AppState::TERMINATED;
         ++cycle) {
        (void)host.run_cycle();
    }
    EXPECT_EQ(host.application().state(), AppState::TERMINATED);
    EXPECT_TRUE(backend.shutdown_called());
}

TEST(ConfigRuntimeHost, AgentProfileInterruptCancelsScopeAndQuitChordConfirms) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    RuntimeHostConfig config;
    config.persistence_enabled = false;
    DeclarativeRuntimeHost host(agent_plan(), backend, clock,
                                std::move(config));
    host.start();
    auto* transcript =
        dynamic_cast<widgets::AgentTranscript*>(host.widgets().find("root"));
    ASSERT_NE(transcript, nullptr);
    EXPECT_EQ(transcript->timestamp_mode(),
              widgets::TranscriptTimestampMode::Relative);

    Scope& turn = host.application().root_scope().create_child(
        ScopeKind::Command, "agent-turn");
    const std::uint64_t active_block = transcript->model().append_block(
        widgets::TranscriptRole::Assistant, {}, 1000,
        widgets::TranscriptStatus::Streaming);
    host.interrupts().register_foreground(
        turn, "agent turn", [transcript, active_block] {
            transcript->model().mark_cancelled(active_block);
        });
    push_key(backend, "Ctrl+C");
    (void)host.run_cycle();
    EXPECT_TRUE(turn.cancel_requested());
    ASSERT_NE(transcript->model().block(active_block), nullptr);
    EXPECT_EQ(transcript->model().block(active_block)->status,
              widgets::TranscriptStatus::Cancelled);
    EXPECT_EQ(host.tree().find("root/__confirmation_dialog"), nullptr);

    push_key(backend, "Ctrl+\\");
    widgets::Dialog* dialog =
        drive_until_confirmation(host, "root/__confirmation_dialog");
    ASSERT_NE(dialog, nullptr);
    EXPECT_TRUE(dialog->is_open());
    EXPECT_TRUE(dialog->cancel("test-reject"));
    EXPECT_FALSE(host.interrupts().confirmation_pending());

    EXPECT_NE(host.request_shutdown("agent interrupt test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, AgentToolInspectorConstructsThroughDeclarativeHost) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{80, 16}, "1.0", 16});
    RuntimeHostConfig config;
    config.persistence_enabled = false;
    DeclarativeRuntimeHost host(tool_inspector_plan(), backend, clock,
                                std::move(config));
    host.start();
    auto* inspector =
        dynamic_cast<widgets::AgentToolInspector*>(host.widgets().find("root"));
    ASSERT_NE(inspector, nullptr);
    EXPECT_EQ(inspector->presentation_state(), PresentationState::Empty);
    EXPECT_FALSE(host.commands().is_enabled("tool.cancel", {}));
    EXPECT_NE(host.request_shutdown("tool inspector test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, AgentDiffViewConstructsThroughDeclarativeHost) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{80, 16}, "1.0", 16});
    RuntimeHostConfig config;
    config.persistence_enabled = false;
    DeclarativeRuntimeHost host(diff_view_plan(), backend, clock,
                                std::move(config));
    host.start();
    auto* diff =
        dynamic_cast<widgets::AgentDiffView*>(host.widgets().find("root"));
    ASSERT_NE(diff, nullptr);
    EXPECT_EQ(diff->mode(), widgets::DiffViewMode::SideBySide);
    EXPECT_EQ(diff->presentation_state(), PresentationState::Empty);
    EXPECT_FALSE(host.commands().is_enabled("diff.apply", {}));
    EXPECT_NE(host.request_shutdown("diff view test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, AgentGraphConstructsThroughDeclarativeHost) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{80, 16}, "1.0", 16});
    RuntimeHostConfig config;
    config.persistence_enabled = false;
    DeclarativeRuntimeHost host(agent_graph_plan(), backend, clock,
                                std::move(config));
    host.start();
    auto* graph =
        dynamic_cast<widgets::AgentGraph*>(host.widgets().find("root"));
    ASSERT_NE(graph, nullptr);
    EXPECT_EQ(graph->presentation_state(), PresentationState::Empty);
    EXPECT_FALSE(host.commands().is_enabled("task.retry", {}));
    EXPECT_NE(host.request_shutdown("agent graph test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, RejectsInvalidInjectedInterruptPolicyOffTerminal) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    RuntimeHostConfig config;
    config.interrupt_policy.emplace();
    config.interrupt_policy->double_press_window_ms = 0;
    try {
        DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                    std::move(config));
        FAIL() << "expected interrupt policy failure";
    } catch (const RuntimeHostError& error) {
        EXPECT_EQ(error.object_path(),
                  "/runtime/interrupt/double_press_window_ms");
    }
    EXPECT_FALSE(backend.initialized());
}

TEST(ConfigRuntimeHost, ControlZRunsManagedSuspensionAndRestoresTheView) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost* active_host = nullptr;
    bool activity_called = false;
    RuntimeHostConfig config;
    config.suspension_activity = [&] {
        activity_called = true;
        ASSERT_NE(active_host, nullptr);
        EXPECT_EQ(active_host->application().state(), AppState::SUSPENDED);
        EXPECT_TRUE(active_host->application().queue().runtime_suspended());
        EXPECT_FALSE(backend.initialized());
        EXPECT_EQ(active_host->focus().scope_depth(), 0u);
        backend.resize(Size{72, 14});
    };
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));
    active_host = &host;
    host.start();
    ASSERT_NE(host.focus().focused(), nullptr);
    const std::string focused_id(host.focus().focused()->id());
    Widget* modal_root = host.widgets().find("close");
    ASSERT_NE(modal_root, nullptr);
    focus::ScopeConfig modal_scope;
    modal_scope.id = "suspension-test-modal";
    modal_scope.root = modal_root;
    modal_scope.default_target = modal_root;
    modal_scope.modal = true;
    host.focus().push_scope(std::move(modal_scope), "suspension-test");
    EXPECT_EQ(host.focus().scope_depth(), 2u);
    EXPECT_EQ(host.focus().trap_state(), focus::TrapState::TRAPPED);

    Event key;
    key.type = "input.key.pressed";
    key.source = "backend:headless";
    key.payload = {{"key", "Ctrl+Z"}};
    backend.push_event(key);
    (void)host.run_cycle();

    // AVUI-FOC-009: while the modal trap is topmost, the Ctrl+Z key event is
    // consumed by the scope with no fall-through to the Application-tier
    // binding, so the managed suspension must not fire from the key path.
    EXPECT_FALSE(activity_called);
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_FALSE(host.application().queue().runtime_suspended());
    EXPECT_EQ(host.focus().scope_depth(), 2u);
    EXPECT_EQ(host.focus().trap_state(), focus::TrapState::TRAPPED);

    const commands::CommandResult suspended =
        host.commands().invoke("app.suspend", nullptr, {});
    EXPECT_EQ(suspended.status, commands::CommandStatus::Completed);
    (void)host.run_cycle();

    EXPECT_TRUE(activity_called);
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_TRUE(backend.initialized());
    EXPECT_FALSE(host.application().queue().runtime_suspended());
    ASSERT_NE(host.session().capabilities(), nullptr);
    EXPECT_EQ(host.session().capabilities()->size, (Size{72, 14}));
    EXPECT_EQ(host.pipeline().viewport(), (Size{72, 14}));
    EXPECT_EQ(host.focus().scope_depth(), 2u);
    EXPECT_EQ(host.focus().trap_state(), focus::TrapState::TRAPPED);
    ASSERT_NE(host.focus().focused(), nullptr);
    EXPECT_EQ(host.focus().focused()->id(), focused_id);
    EXPECT_GE(backend.commits_succeeded(), 2u);

    EXPECT_NE(host.request_shutdown("suspension test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost,
     ComposerExternalEditorAlwaysUsesManagedSuspensionAndFullRepair) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost* active_host = nullptr;
    bool editor_called = false;
    RuntimeHostConfig config;
    config.persistence_enabled = false;
    config.composer_editor_activity =
        [&](std::string draft) -> std::optional<std::string> {
        editor_called = true;
        EXPECT_NE(active_host, nullptr);
        if (active_host == nullptr) {
            return std::nullopt;
        }
        EXPECT_EQ(active_host->application().state(), AppState::SUSPENDED);
        EXPECT_TRUE(active_host->application().queue().runtime_suspended());
        EXPECT_FALSE(backend.initialized());
        EXPECT_EQ(active_host->focus().scope_depth(), 0u);
        EXPECT_EQ(draft, "review this");
        backend.resize(Size{68, 13});
        return draft + "\nfrom editor";
    };
    DeclarativeRuntimeHost host(composer_plan(), backend, clock,
                                std::move(config));
    active_host = &host;
    host.start();
    auto* composer =
        dynamic_cast<widgets::AgentComposer*>(host.widgets().find("root"));
    ASSERT_NE(composer, nullptr);
    EXPECT_EQ(composer->inspect()["agent_composer"]["history_capacity"], 7);
    EXPECT_EQ(composer->inspect()["agent_composer"]["max_paste_bytes"], 4096);
    EXPECT_TRUE(composer->insert("review this"));

    EXPECT_TRUE(composer->open_external_editor());

    EXPECT_TRUE(editor_called);
    EXPECT_EQ(composer->value(), "review this\nfrom editor");
    EXPECT_TRUE(composer->paste_region().has_value());
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_TRUE(backend.initialized());
    EXPECT_FALSE(host.application().queue().runtime_suspended());
    ASSERT_NE(host.session().capabilities(), nullptr);
    EXPECT_EQ(host.session().capabilities()->size, (Size{68, 13}));
    EXPECT_EQ(host.pipeline().viewport(), (Size{68, 13}));
    EXPECT_EQ(host.focus().scope_depth(), 1u);
    ASSERT_NE(host.focus().focused(), nullptr);
    EXPECT_EQ(host.focus().focused()->id(), "root");
    EXPECT_GE(backend.commits_succeeded(), 2u);

    EXPECT_NE(host.request_shutdown("composer editor test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, ToolingModeLaysOutWithoutStartingProviders) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    RuntimeHostConfig config;
    config.activate_providers = false;
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));

    host.start();

    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_FALSE(host.providers().started());
    EXPECT_EQ(host.pipeline().frames_committed(), 1u);
    ASSERT_EQ(host.pipeline().layout_recorder().records().size(), 4u);
    EXPECT_EQ(host.pipeline().layout_recorder().records().front().node_id,
              "root");
    EXPECT_NE(backend.plain_text().find("Ready"), std::string::npos);

    EXPECT_NE(host.request_shutdown("tooling layout captured"),
              PostResult::Rejected);
    (void)host.run_cycle();
    EXPECT_EQ(host.application().state(), AppState::TERMINATED);
    EXPECT_TRUE(backend.shutdown_called());
}

TEST(ConfigRuntimeHost, InjectedChannelHubIsSharedWithWidgetEventRouting) {
    const ConstructionPlan plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: Channels, id: com.example.channels, profile: core}
providers:
  activated: {type: channel, channel: widget.activated}
transforms:
  activated-command: "value.payload.command"
bindings:
  - {id: show-activation, source: provider:activated, target: widget:result.text, transform: [activated-command]}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: button, id: trigger, text: Trigger, command: command:app.diagnostics_dump}
          - {type: label, id: result, text: Waiting}
)yaml");
    VirtualClock clock;
    backend::HeadlessBackend backend;
    events::ChannelHub channels;
    RuntimeHostConfig config;
    config.providers.channels = &channels;
    DeclarativeRuntimeHost host(plan, backend, clock, std::move(config));
    host.start();

    auto* button =
        dynamic_cast<widgets::Button*>(host.widgets().find("trigger"));
    auto* result = dynamic_cast<widgets::Label*>(host.widgets().find("result"));
    ASSERT_NE(button, nullptr);
    ASSERT_NE(result, nullptr);
    commands::CommandContext context;
    context.target = button;
    EXPECT_EQ(host.commands()
                  .invoke("widget.activate", nullptr, std::move(context))
                  .status,
              commands::CommandStatus::Completed);
    for (int cycle = 0; cycle < 4 && result->text_property().get() == "Waiting";
         ++cycle) {
        (void)host.run_cycle();
    }
    EXPECT_EQ(result->text_property().get(), "app.diagnostics_dump");
}

TEST(ConfigRuntimeHost, CollapsedWidgetDiagnosticIsDirectAndEpochBounded) {
    const ConstructionPlan plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: Collapse, id: com.example.collapse, profile: core}
views:
  main:
    children:
      - type: stack
        id: root
        tracks: [cells(1)]
        children:
          - type: frame
            id: panel
            title: Tiny
            children:
              - {type: label, id: panel-content, text: Hidden by collapse}
)yaml");
    VirtualClock clock;
    backend::HeadlessBackend backend({{80, 24}, "1.0", 16});
    events::ChannelHub channels;
    RuntimeHostConfig config;
    config.providers.channels = &channels;
    DeclarativeRuntimeHost host(plan, backend, clock, std::move(config));

    std::vector<Event> collapsed;
    auto subscription = channels.subscribe(
        host.application().root_scope(), "widget.collapsed", nullptr,
        [&collapsed](const Event& event, const tags::TaggableNode*) {
            if (event.payload.at("widget_id") == "panel") {
                collapsed.push_back(event);
            }
        });
    ASSERT_TRUE(subscription.ok());

    host.start();
    ASSERT_EQ(collapsed.size(), 1u);
    const Widget* panel = host.widgets().find("panel");
    ASSERT_NE(panel, nullptr);
    EXPECT_EQ(collapsed[0].phase, EventPhase::Direct);
    EXPECT_EQ(collapsed[0].target,
              std::optional<std::string>(panel->address()));
    EXPECT_EQ(collapsed[0].payload.at("widget_id"), "panel");
    EXPECT_EQ(collapsed[0].payload.at("geometry_epoch"),
              host.pipeline().epoch());

    // A repaint in the same geometry epoch must not emit again.
    clock.advance_ms(40);
    host.pipeline().invalidate_all();
    ASSERT_TRUE(host.pipeline().render_frame().has_value());
    EXPECT_EQ(collapsed.size(), 1u);

    // Resize is the geometry-epoch boundary. The fixed one-cell track keeps
    // the frame collapsed, so exactly one new direct diagnostic is emitted.
    clock.advance_ms(40);
    backend.resize(Size{81, 24});
    ASSERT_TRUE(host.pipeline().render_frame().has_value());
    ASSERT_EQ(collapsed.size(), 2u);
    EXPECT_EQ(collapsed[1].phase, EventPhase::Direct);
    EXPECT_EQ(collapsed[1].payload.at("widget_id"), "panel");
    EXPECT_EQ(collapsed[1].payload.at("geometry_epoch"),
              host.pipeline().epoch());
    EXPECT_NE(collapsed[1].payload.at("geometry_epoch"),
              collapsed[0].payload.at("geometry_epoch"));
}

TEST(ConfigRuntimeHost, LifecycleOverflowPublishesNormalizedQueueDiagnostic) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    events::ChannelHub channels;
    RuntimeHostConfig config;
    config.providers.channels = &channels;
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));
    host.start();

    std::vector<Event> overflow_events;
    auto subscription = channels.subscribe(
        host.application().root_scope(), "runtime.queue.overflow", nullptr,
        [&overflow_events](const Event& event, const tags::TaggableNode*) {
            overflow_events.push_back(event);
        });
    ASSERT_TRUE(subscription.ok());

    Queue& queue = host.application().queue();
    for (std::size_t index = 0; index < lane_capacity(Lane::Lifecycle);
         ++index) {
        Message pending;
        pending.lane = Lane::Lifecycle;
        pending.fn = [] {};
        ASSERT_EQ(queue.post(std::move(pending)), PostResult::Accepted);
    }
    Message collapsed;
    collapsed.lane = Lane::Lifecycle;
    collapsed.coalesce_key = "suspend";
    collapsed.fn = [] {};
    ASSERT_EQ(queue.post(std::move(collapsed)),
              PostResult::OverflowCollapsed);
    EXPECT_TRUE(overflow_events.empty());

    (void)queue.drain();
    ASSERT_EQ(overflow_events.size(), 1u);
    const Event& event = overflow_events.front();
    EXPECT_EQ(event.phase, EventPhase::Direct);
    EXPECT_FALSE(event.target.has_value());
    EXPECT_EQ(event.payload.at("lane"), 0);
    EXPECT_EQ(event.payload.at("collapsed_intent"), "suspend");
    EXPECT_EQ(event.payload.at("collapsed_count"), 1);
    EXPECT_NE(std::find_if(host.diagnostics().begin(),
                           host.diagnostics().end(),
                           [](const std::string& message) {
                               return message.find("runtime.queue.overflow") !=
                                      std::string::npos;
                           }),
              host.diagnostics().end());

    EXPECT_NE(host.request_shutdown("overflow test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, RejectsMissingOrAmbiguousViewBeforeBackendAcquisition) {
    const ConstructionPlan multiple = plan_from(R"(
schema: avui.app/v1
application: {name: Multiple, id: com.example.multiple, profile: core}
views:
  main:
    children:
      - {type: label, id: one, text: One}
      - {type: label, id: two, text: Two}
)");
    VirtualClock clock;
    backend::HeadlessBackend backend;
    EXPECT_THROW(DeclarativeRuntimeHost(multiple, backend, clock),
                 RuntimeHostError);
    EXPECT_FALSE(backend.initialized());

    RuntimeHostConfig missing;
    missing.view_id = "missing";
    EXPECT_THROW(DeclarativeRuntimeHost(complete_plan(), backend, clock,
                                        std::move(missing)),
                 RuntimeHostError);
    EXPECT_FALSE(backend.initialized());
}

TEST(ConfigRuntimeHost, RejectsInvalidInjectedThemeOffTerminal) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    RuntimeHostConfig config;
    config.theme.emplace(); // empty name/version is structurally invalid
    try {
        DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                    std::move(config));
        FAIL() << "expected initial theme failure";
    } catch (const RuntimeHostError& error) {
        EXPECT_EQ(error.object_path(), "/themes");
    }
    EXPECT_FALSE(backend.initialized());
}

TEST(ConfigRuntimeHost,
     ThemeFileHotReloadIsAtomicAndInvalidEditLeavesApplicationRunning) {
    RuntimeThemeFile file;
    file.write(R"(
schema: avui.theme/v1
name: initial-file-theme
version: 1.0.0
defaults: {fg: {n: 1}}
)");
    VirtualClock clock;
    backend::HeadlessBackend backend;
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    RuntimeHostConfig config;
    config.theme_path = file.path();
    config.theme_poll_interval_ms = 1;
    config.theme_executor = executor;
    config.diagnostic_sink = [](std::string) {
        throw std::runtime_error("hostile diagnostic observer");
    };
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));

    EXPECT_FALSE(backend.initialized());
    EXPECT_EQ(host.styles().theme().name, "initial-file-theme");
    host.start();
    const std::uint64_t initial_frames = host.pipeline().frames_committed();

    file.write("schema: wrong/v1\nname: invalid\nversion: 1\n");
    clock.advance_ms(1);
    (void)host.run_cycle(); // timer submits bounded worker check
    wait_for_theme_worker(executor, 1);
    (void)host.run_cycle(); // internal completion reports, does not apply
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_EQ(host.styles().theme().name, "initial-file-theme");
    EXPECT_EQ(host.styles().theme_epoch(), 0u);
    ASSERT_FALSE(host.diagnostics().empty());
    EXPECT_NE(std::find_if(host.diagnostics().begin(), host.diagnostics().end(),
                           [](const std::string& message) {
                               return message.find("AVC-THEME-STRUCTURE") !=
                                      std::string::npos;
                           }),
              host.diagnostics().end());

    file.write(R"(
schema: avui.theme/v1
name: recovered-file-theme
version: 1.0.1
defaults: {fg: {n: 2}}
)");
    clock.advance_ms(1);
    (void)host.run_cycle();
    wait_for_theme_worker(executor, 2);
    (void)host.run_cycle();
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_EQ(host.styles().theme().name, "recovered-file-theme");
    EXPECT_EQ(host.styles().theme_epoch(), 1u);
    clock.advance_ms(20); // make the target-fps frame deadline eligible
    (void)host.run_cycle();
    EXPECT_GT(host.pipeline().frames_committed(), initial_frames);

    EXPECT_NE(host.request_shutdown("theme reload test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, MissingInitialThemeFileFailsOffTerminalAsEnvironment) {
    RuntimeThemeFile file;
    VirtualClock clock;
    backend::HeadlessBackend backend;
    RuntimeHostConfig config;
    config.theme_path = file.path();
    try {
        DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                    std::move(config));
        FAIL() << "expected missing initial theme failure";
    } catch (const RuntimeHostError& error) {
        EXPECT_EQ(error.object_path(), "/themes");
        EXPECT_TRUE(error.environment_error());
    }
    EXPECT_FALSE(backend.initialized());
}

TEST(ConfigRuntimeHost, FailedFirstFrameRestoresBackendAndTerminates) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    backend.fail_next_commits(1);
    DeclarativeRuntimeHost host(complete_plan(), backend, clock);

    EXPECT_THROW(host.start(), RuntimeSessionError);
    EXPECT_TRUE(backend.shutdown_called());
    EXPECT_EQ(host.application().state(), AppState::TERMINATED);
    EXPECT_FALSE(host.providers().started());
    EXPECT_EQ(host.tree().mounted_count(), 0u);
}

// --- custom-widget persisted state (AVUI-WID-033; ADR-0004) ------------------

class SparklineStateWidget final : public Widget {
  public:
    explicit SparklineStateWidget(WidgetConfig config)
        : Widget(std::move(config)),
          last_value_(&properties(), "last_value",
                      PropertyDeclaration<double>{}),
          show_last_(&properties(), "show_last",
                     PropertyDeclaration<bool>{true}) {
        declare_persistence_field(PersistenceField{
            "last_value", "float", nlohmann::json(0.0), Sensitivity::Public,
            ""});
        declare_persistence_field(PersistenceField{
            "show_last", "boolean", nlohmann::json(true), Sensitivity::Public,
            ""});
    }

    Property<double> last_value_;
    Property<bool> show_last_;
};

WidgetRegistration sparkline_state_registration() {
    WidgetRegistration registration;
    registration.name = "acme-sparkline";
    registration.config_schema = "avui.widget/acme-sparkline.config/v1";
    registration.config_schema_document = {
        {"$id", "avui.widget/acme-sparkline.config/v1"},
        {"type", "object"},
        {"required", nlohmann::json::array({"type", "id"})},
        {"additionalProperties", false},
        {"properties",
         {{"type", {{"const", "acme-sparkline"}}},
          {"id", {{"type", "string"}}}}}};
    registration.state_version = 2;
    registration.minimum_state_version = 0;
    registration.origin = "app";
    registration.persisted_fields = {
        {"last_value", "float", nlohmann::json(0.0), Sensitivity::Public,
         WidgetStatePhase::Mounted},
        {"show_last", "boolean", nlohmann::json(true), Sensitivity::Public,
         WidgetStatePhase::Builder},
    };
    registration.state_migrations = {
        {0,
         [](const nlohmann::json& state) {
             nlohmann::json migrated = nlohmann::json::object();
             for (const auto& [key, value] : state.items()) {
                 if (key != "window") {
                     migrated[key] = value;
                 }
             }
             return migrated;
         }},
        {1,
         [](const nlohmann::json& state) {
             nlohmann::json migrated = state;
             if (!migrated.contains("show_last")) {
                 migrated["show_last"] = true;
             }
             return migrated;
         }},
    };
    registration.configured_factory = [](WidgetConfig config) {
        return std::unique_ptr<Widget>(
            std::make_unique<SparklineStateWidget>(std::move(config)));
    };
    return registration;
}

std::shared_ptr<WidgetRegistry> sparkline_host_registry() {
    auto registry = std::make_shared<WidgetRegistry>();
    const RegistrationResult builtins =
        widgets::register_builtin_widgets(*registry);
    (void)builtins;
    (void)registry->add(sparkline_state_registration());
    return registry;
}

ConstructionPlan sparkline_state_plan(const WidgetRegistry& registry) {
    SourceResult parsed = parse_app_source(
        R"yaml(
schema: avui.app/v1
application: {name: Widget State, id: com.example.widget-state, profile: core, version: 1.0.0}
views:
  main:
    children:
      - {type: acme-sparkline, id: metrics-spark}
)yaml",
        "widget-state-host-test.yaml");
    if (!parsed.document.has_value()) {
        throw std::runtime_error("widget-state test source did not parse");
    }
    ConstructionPlanOptions options;
    options.catalog = declarative_catalog(registry);
    ConstructionResult built = build_app_construction_plan(
        std::move(*parsed.document), options);
    if (!built.ok()) {
        throw std::runtime_error(
            "widget-state test source did not produce a clean plan: " +
            (built.source.diagnostics.empty()
                 ? std::string("no diagnostics")
                 : built.source.diagnostics.front().message));
    }
    return std::move(*built.plan);
}

ConstructionPlan widget_state_off_plan(const WidgetRegistry& registry) {
    SourceResult parsed = parse_app_source(
        R"yaml(
schema: avui.app/v1
application: {name: Widget State, id: com.example.widget-state, profile: core, version: 1.0.0}
models:
  rows:
    type: table
    key: id
    values: [{id: a}]
    columns: [{key: id, name: ID, type: string}]
persistence:
  fields:
    - {key: rows-table.columns, type: column-widths, default: auto, sensitivity: public}
views:
  main:
    children:
      - type: stack
        id: panel
        children:
          - {type: acme-sparkline, id: metrics-spark}
          - {type: table, id: rows-table, model: model:rows, row_key: id}
)yaml",
        "widget-state-off-test.yaml");
    if (!parsed.document.has_value()) {
        throw std::runtime_error("widget-state off test source did not parse");
    }
    ConstructionPlanOptions options;
    options.catalog = declarative_catalog(registry);
    ConstructionResult built =
        build_app_construction_plan(std::move(*parsed.document), options);
    if (!built.ok()) {
        throw std::runtime_error(
            "widget-state off test did not produce a clean plan");
    }
    return std::move(*built.plan);
}

nlohmann::json widget_state_fixture(const std::string& name) {
#ifndef AVUI_PERSISTENCE_DATA_DIR
#define AVUI_PERSISTENCE_DATA_DIR "./"
#endif
    std::ifstream stream(std::filesystem::path(AVUI_PERSISTENCE_DATA_DIR) /
                         name);
    EXPECT_TRUE(stream.good());
    nlohmann::json document = nlohmann::json::parse(stream);
    return document.at("fields");
}

persistence::SnapshotEnvelope
widget_state_snapshot_envelope(nlohmann::json fields) {
    persistence::SnapshotEnvelope envelope;
    envelope.snapshot_id = "snap-widget-state";
    envelope.app = "com.example.widget-state";
    envelope.created_ms = 1;
    envelope.app_version = "1.0.0";
    envelope.sections.emplace(
        "widget-state",
        persistence::SnapshotSection{"avui.widget-state/v1", 1,
                                     std::move(fields)});
    return envelope;
}

TEST(ConfigRuntimeHost, RestoresMigratedCustomWidgetState) {
    const auto registry = sparkline_host_registry();
    RuntimeStateDirectory state;
    state.write(widget_state_snapshot_envelope(
        widget_state_fixture("widget_state_v0.json")));

    RuntimeHostConfig config;
    config.activate_providers = false;
    config.state_path = state.path();
    config.persistence_instance_id = "widget-state-restore";
    config.persistence_widget_state = true;
    config.widget_registry = registry.get();
    VirtualClock clock;
    backend::HeadlessBackend backend({{40, 8}, "1.0", 16});
    DeclarativeRuntimeHost host(
        sparkline_state_plan(*registry), backend, clock, std::move(config));
    host.start();

    auto* widget = dynamic_cast<SparklineStateWidget*>(
        host.widgets().find("metrics-spark"));
    ASSERT_NE(widget, nullptr);
    // The stored v0 entry migrated in memory: `window` dropped, `show_last`
    // added by the 1->2 step, `last_value` applied to the mounted property.
    EXPECT_EQ(widget->capture_persistence_field("last_value"), 1.5);
    EXPECT_EQ(widget->show_last_.get(), true);
    const nlohmann::json inspection = host.persistence_inspection();
    EXPECT_EQ(inspection.at("widget_state").at("mode"), "capture");
    EXPECT_EQ(inspection.at("widget_state").at("outcomes"),
              nlohmann::json({{"applied", 1},
                              {"defaulted", 0},
                              {"ignored", 0}}));
    EXPECT_EQ(inspection.at("widget_state").at("max_state_bytes"), 65536);
    ASSERT_NE(host.request_shutdown("widget-state restore test"),
              PostResult::Rejected);
    while (host.application().state() == AppState::RUNNING) {
        (void)host.run_cycle();
    }
}

TEST(ConfigRuntimeHost, HigherStoredVersionResetsOnlyTheAffectedWidget) {
    const auto registry = sparkline_host_registry();
    nlohmann::json fields = widget_state_fixture("widget_state_v2.json");
    fields["metrics-spark"]["state_version"] = 3;
    RuntimeStateDirectory state;
    state.write(widget_state_snapshot_envelope(std::move(fields)));

    RuntimeHostConfig config;
    config.activate_providers = false;
    config.state_path = state.path();
    config.persistence_instance_id = "widget-state-future";
    config.persistence_widget_state = true;
    config.widget_registry = registry.get();
    VirtualClock clock;
    backend::HeadlessBackend backend({{40, 8}, "1.0", 16});
    DeclarativeRuntimeHost host(
        sparkline_state_plan(*registry), backend, clock, std::move(config));
    host.start();

    auto* widget = dynamic_cast<SparklineStateWidget*>(
        host.widgets().find("metrics-spark"));
    ASSERT_NE(widget, nullptr);
    EXPECT_EQ(widget->capture_persistence_field("last_value"), 0.0);
    EXPECT_EQ(widget->show_last_.get(), true);
    const nlohmann::json inspection = host.persistence_inspection();
    EXPECT_EQ(inspection.at("widget_state").at("outcomes"),
              nlohmann::json({{"applied", 0},
                              {"defaulted", 1},
                              {"ignored", 0}}));
    // The WID-033 rejection is a named log entry, not a crash.
    bool named = false;
    for (const auto& message : host.diagnostics()) {
        if (message.find("unsupported-newer-version") != std::string::npos &&
            message.find("newer than supported 0..2") != std::string::npos) {
            named = true;
        }
    }
    EXPECT_TRUE(named);
    ASSERT_NE(host.request_shutdown("widget-state future test"),
              PostResult::Rejected);
    while (host.application().state() == AppState::RUNNING) {
        (void)host.run_cycle();
    }
}

TEST(ConfigRuntimeHost, CaptureWritesWidgetStateAtCurrentVersion) {
    const auto registry = sparkline_host_registry();
    RuntimeStateDirectory state;
    RuntimeHostConfig config;
    config.activate_providers = false;
    config.state_path = state.path();
    config.persistence_instance_id = "widget-state-capture";
    config.persistence_widget_state = true;
    config.widget_registry = registry.get();
    VirtualClock clock;
    backend::HeadlessBackend backend({{40, 8}, "1.0", 16});
    {
        DeclarativeRuntimeHost host(
            sparkline_state_plan(*registry), backend, clock, config);
        host.start();
        auto* widget = dynamic_cast<SparklineStateWidget*>(
            host.widgets().find("metrics-spark"));
        ASSERT_NE(widget, nullptr);
        ASSERT_TRUE(widget->last_value_.set(1.5));
        (void)host.run_cycle();
        ASSERT_NE(host.request_shutdown("widget-state capture test"),
                  PostResult::Rejected);
        while (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
    }
    const persistence::SnapshotEnvelope saved = state.read(
        "com.example.widget-state");
    ASSERT_EQ(saved.sections.count("widget-state"), 1u);
    const persistence::SnapshotSection& section =
        saved.sections.at("widget-state");
    EXPECT_EQ(section.schema, "avui.widget-state/v1");
    ASSERT_EQ(section.fields.size(), 1u);
    EXPECT_EQ(section.fields.at("metrics-spark"),
              nlohmann::json({
                  {"type", "acme-sparkline"},
                  {"state_version", 2},
                  {"state",
                   {{"last_value", 1.5}, {"show_last", true}}},
              }));
    // Byte-stable with the shared cross-runtime v2 fixture (ADR-0004 §9a).
    EXPECT_EQ(section.fields, widget_state_fixture("widget_state_v2.json"));
}

TEST(ConfigRuntimeHost, CaptureModeOffWritesNoWidgetStateSection) {
    const auto registry = sparkline_host_registry();
    RuntimeStateDirectory state;
    RuntimeHostConfig config;
    config.activate_providers = false;
    config.state_path = state.path();
    config.persistence_instance_id = "widget-state-off";
    config.persistence_widget_state = false;
    config.widget_registry = registry.get();
    VirtualClock clock;
    backend::HeadlessBackend backend({{40, 8}, "1.0", 16});
    {
        DeclarativeRuntimeHost host(
            widget_state_off_plan(*registry), backend, clock, config);
        host.start();
        ASSERT_NE(host.request_shutdown("widget-state off test"),
                  PostResult::Rejected);
        while (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
    }
    const persistence::SnapshotEnvelope saved =
        state.read("com.example.widget-state");
    EXPECT_EQ(saved.sections.count("widget-state"), 0u);
}

TEST(ConfigRuntimeHost, ThemeCommandsCycleCatalogWithWraparound) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    DeclarativeRuntimeHost host(complete_plan(), backend, clock);
    host.start();

    const std::vector<std::string> names = style::builtin_theme_names();
    ASSERT_FALSE(names.empty());
    // The default host theme is the catalog's first entry (avui-default).
    EXPECT_EQ(host.styles().theme().name, names.front());
    EXPECT_EQ(host.commands().lookup("app.theme_next")->exposure.kind,
              commands::CommandExposureKind::Provider);
    EXPECT_EQ(host.commands().lookup("app.theme_next")->exposure.provider_id,
              "app");
    EXPECT_EQ(host.commands().lookup("app.theme_previous")->exposure.kind,
              commands::CommandExposureKind::Provider);
    EXPECT_EQ(host.commands().lookup("app.theme_previous")->exposure.provider_id,
              "app");

    // Provider-exposed commands stay palette-discoverable (AVUI-CMD-010).
    widgets::OperationsPaletteCatalog catalog(host.commands());
    const widgets::OperationsPaletteProjection discovered =
        catalog.project("operation:command");
    bool found_next = false;
    bool found_previous = false;
    for (const nlohmann::json& row : discovered.records) {
        found_next = found_next || row.value("command", "") == "app.theme_next";
        found_previous =
            found_previous || row.value("command", "") == "app.theme_previous";
    }
    EXPECT_TRUE(found_next);
    EXPECT_TRUE(found_previous);

    commands::CommandContext context;
    commands::CommandResult next =
        host.commands().invoke("app.theme_next", nullptr, context);
    ASSERT_EQ(next.status, commands::CommandStatus::Completed);
    EXPECT_EQ(next.value.at("theme"), names[1]);
    EXPECT_EQ(host.styles().theme().name, names[1]);

    commands::CommandResult back =
        host.commands().invoke("app.theme_previous", nullptr, context);
    ASSERT_EQ(back.status, commands::CommandStatus::Completed);
    EXPECT_EQ(back.value.at("theme"), names[0]);
    EXPECT_EQ(host.styles().theme().name, names[0]);

    commands::CommandResult wrapped =
        host.commands().invoke("app.theme_previous", nullptr, context);
    ASSERT_EQ(wrapped.status, commands::CommandStatus::Completed);
    EXPECT_EQ(wrapped.value.at("theme"), names.back()); // wrap-around
    EXPECT_EQ(host.styles().theme().name, names.back());

    EXPECT_NE(host.request_shutdown("theme commands verified"),
              PostResult::Rejected);
    (void)host.run_cycle();
    EXPECT_EQ(host.application().state(), AppState::TERMINATED);
}

} // namespace
} // namespace avui::config::test

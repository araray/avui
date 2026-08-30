#include <gtest/gtest.h>

#include <memory>
#include <set>
#include <string>
#include <vector>

#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/tags/group_operations.hpp>
#include <avui/tags/selection.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_graph.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

AgentGraphNode task(std::string id, std::string label, AgentTaskState state,
                    std::optional<std::string> parent = std::nullopt,
                    std::vector<std::string> dependencies = {}) {
    AgentGraphNode value;
    value.task_id = std::move(id);
    value.label = std::move(label);
    value.state = state;
    value.delegated_by = std::move(parent);
    value.dependencies = std::move(dependencies);
    value.log_link = "transcript:" + value.task_id;
    value.origin = "local-session";
    value.detail = "Bounded task detail";
    value.started_ms = 10;
    value.tags.push_back(
        {tags::Tag::parse("agent:planner"), tags::Provenance::Code});
    if (state == AgentTaskState::WaitingApproval)
        value.approval_id = "approval-" + value.task_id;
    return value;
}

void add(AgentGraphModel& model, AgentGraphNode value) {
    std::string error;
    ASSERT_TRUE(model.add_node(std::move(value), error)) << error;
}

class Actions final : public AgentTaskActionService {
  public:
    std::set<std::string> cancel_denied;
    std::set<std::string> retry_denied;
    std::vector<std::string> cancelled;
    std::vector<std::string> retried;
    std::vector<std::string> logs;
    std::vector<std::string> approvals;
    mutable std::size_t cancel_checks = 0;
    mutable std::size_t retry_checks = 0;

    bool can_cancel(const AgentGraphNode& node,
                    const commands::CommandContext&) const override {
        ++cancel_checks;
        return cancel_denied.count(node.task_id) == 0;
    }
    bool can_retry(const AgentGraphNode& node,
                   const commands::CommandContext&) const override {
        ++retry_checks;
        return retry_denied.count(node.task_id) == 0;
    }
    bool can_open_log(const AgentGraphNode& node,
                      const commands::CommandContext&) const override {
        return !node.log_link.empty();
    }
    bool can_raise_approval(
        const AgentGraphNode& node,
        const commands::CommandContext&) const override {
        return !node.approval_id.empty();
    }
    commands::CommandResult
    cancel(const AgentGraphNode& node,
           const commands::CommandContext&) override {
        cancelled.push_back(node.task_id);
        return commands::CommandResult::completed({{"task_id", node.task_id}});
    }
    commands::CommandResult
    retry(const AgentGraphNode& node,
          const commands::CommandContext&) override {
        retried.push_back(node.task_id);
        return commands::CommandResult::completed({{"task_id", node.task_id}});
    }
    commands::CommandResult
    open_log(const AgentGraphNode& node,
             const commands::CommandContext&) override {
        logs.push_back(node.task_id);
        return commands::CommandResult::completed({{"log", node.log_link}});
    }
    commands::CommandResult
    raise_approval(const AgentGraphNode& node,
                   const commands::CommandContext&) override {
        approvals.push_back(node.task_id);
        return commands::CommandResult::completed(
            {{"approval", node.approval_id}});
    }
};

std::string widget_address(const tags::TaggableNode& node) {
    return dynamic_cast<const Widget&>(node).address();
}

TEST(AgentGraphModel, PreservesHierarchyValidatesDagStatesAndBounds) {
    AgentGraphModel model;
    AgentGraphNode root = task("root", "Coordinator", AgentTaskState::Running);
    root.kind = AgentGraphNodeKind::Agent;
    add(model, root);
    add(model, task("plan", "Plan work", AgentTaskState::Succeeded, "root"));
    add(model, task("build", "Build change", AgentTaskState::Running, "root",
                    {"plan"}));
    add(model, task("approval", "Review write",
                    AgentTaskState::WaitingApproval, "root", {"build"}));

    EXPECT_EQ(model.size(), 4u);
    EXPECT_EQ(model.delegation_edges(), 3u);
    EXPECT_EQ(model.dependency_edges(), 2u);
    EXPECT_EQ(model.tree_model().children_of("root"),
              (std::vector<nlohmann::json>{"plan", "build", "approval"}));
    EXPECT_NE(model.tree_model().get("build")->at("label")
                  .get<std::string>()
                  .find("[>] running"),
              std::string::npos);
    EXPECT_EQ(model.duration_ms(*model.node("build"), 45), 35);

    std::string error;
    AgentGraphNode cycle = *model.node("plan");
    cycle.dependencies = {"approval"};
    EXPECT_FALSE(model.replace_node(std::move(cycle), error));
    EXPECT_NE(error.find("cycle"), std::string::npos);
    EXPECT_FALSE(model.add_node(
        task("missing", "Missing dependency", AgentTaskState::Pending,
             std::nullopt, {"absent"}),
        error));
    EXPECT_NE(error.find("not found"), std::string::npos);

    ASSERT_TRUE(model.set_state("build", AgentTaskState::Failed, 50, error));
    EXPECT_EQ(model.node("build")->finished_ms, 50);
    ASSERT_TRUE(model.set_state("build", AgentTaskState::Running, 70, error));
    EXPECT_EQ(model.node("build")->started_ms, 70);
    EXPECT_FALSE(model.set_state("plan", AgentTaskState::Running, 80, error));
    EXPECT_NE(error.find("terminal"), std::string::npos);

    const std::uint64_t before_revision = model.revision();
    EXPECT_EQ(model.remove_node("build"), 1u);
    EXPECT_EQ(model.revision(), before_revision + 1);
    ASSERT_NE(model.node("approval"), nullptr);
    EXPECT_TRUE(model.node("approval")->dependencies.empty());
    EXPECT_EQ(model.inspect()["states"]["waiting-approval"], 1);

    AgentGraphConfig limits;
    limits.max_nodes = 1;
    limits.max_edges = 1;
    limits.max_node_bytes = 64;
    limits.max_total_bytes = 64;
    AgentGraphModel bounded(limits);
    EXPECT_FALSE(bounded.add_node(
        task("too-large", std::string(60, 'x'), AgentTaskState::Pending),
        error));
    EXPECT_EQ(bounded.rejected_nodes(), 1u);
    EXPECT_EQ(bounded.size(), 0u);
}

TEST(AgentGraph, CommandsRecheckPolicyAndKeyboardMovesFocusToDetail) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "agent-graph-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    router.set_focus_manager(&focus);
    Actions actions;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.focus = &focus;
    tree_config.agent_task_actions = &actions;
    WidgetTree tree(tree_config);

    auto owner = std::make_unique<AgentGraph>(config("graph"));
    add(owner->model(),
        task("root", "Coordinator", AgentTaskState::Running));
    add(owner->model(),
        task("failed", "Failed test", AgentTaskState::Failed, "root"));
    add(owner->model(), task("approval", "Needs approval",
                             AgentTaskState::WaitingApproval, "root"));
    AgentGraph& mounted =
        static_cast<AgentGraph&>(tree.mount_root(std::move(owner)));
    layout::LayoutContext layout;
    mounted.measure(layout, Size{90, 18});
    mounted.arrange(layout, Rect{0, 0, 90, 18});
    focus.push_scope(focus::ScopeConfig{"main", &mounted});
    queue.drain();
    ASSERT_TRUE(focus.request_focus(mounted, "test"));
    ASSERT_TRUE(mounted.tree_view().expand("root"));
    ASSERT_TRUE(mounted.tree_view().move_cursor(1));
    ASSERT_EQ(mounted.selected_node()->task_id, "failed");

    commands::CommandContext context;
    context.target = &mounted;
    EXPECT_TRUE(commands.is_enabled("task.retry", context));
    const std::size_t checks_before = actions.retry_checks;
    EXPECT_EQ(commands.invoke("task.retry", nlohmann::json::object(), context)
                  .status,
              commands::CommandStatus::Completed);
    EXPECT_GT(actions.retry_checks, checks_before);
    EXPECT_EQ(actions.retried, (std::vector<std::string>{"failed"}));

    router.dispatch_input(emitter.emit(
        "input.key.pressed", {{"key", "Enter"}, {"repeat", false}}));
    EXPECT_TRUE(mounted.detail_focused());
    EXPECT_EQ(focus.focused(), &mounted.detail_view());
    EXPECT_NE(mounted.detail_view().export_text().find("Failed test"),
              std::string::npos);
    router.dispatch_input(emitter.emit(
        "input.key.pressed", {{"key", "Esc"}, {"repeat", false}}));
    EXPECT_FALSE(mounted.detail_focused());
    EXPECT_EQ(focus.focused(), &mounted);

    mounted.tree_view().move_cursor(1);
    ASSERT_EQ(mounted.selected_node()->task_id, "approval");
    EXPECT_EQ(commands.invoke("task.approval.open", nlohmann::json::object(),
                              context)
                  .status,
              commands::CommandStatus::Completed);
    EXPECT_EQ(actions.approvals,
              (std::vector<std::string>{"approval"}));
    EXPECT_EQ(mounted.inspect()["accessibility"]["role"], "tree");
}

TEST(AgentGraph, FrozenTagSelectionBatchRetryUsesPerTargetChecks) {
    VirtualClock clock;
    Application app("agent-batch", clock);
    tags::TagIndex index;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "agent-graph-batch"};
    commands::CommandRegistry commands{emitter};
    Actions actions;
    actions.retry_denied.insert("denied");
    WidgetTree::Config tree_config;
    tree_config.queue = &app.queue();
    tree_config.tag_index = &index;
    tree_config.commands = &commands;
    tree_config.agent_task_actions = &actions;
    tree_config.address_prefix =
        "avui://app/agent-batch/view/main/widget/";
    WidgetTree tree(tree_config);

    auto owner = std::make_unique<AgentGraph>(config("graph"));
    add(owner->model(), task("root", "Coordinator", AgentTaskState::Running));
    add(owner->model(),
        task("retry-me", "Retry me", AgentTaskState::Failed, "root"));
    add(owner->model(),
        task("denied", "Denied retry", AgentTaskState::Failed, "root"));
    add(owner->model(),
        task("done", "Already done", AgentTaskState::Succeeded, "root"));
    AgentGraph& mounted =
        static_cast<AgentGraph&>(tree.mount_root(std::move(owner)));
    app.queue().drain();

    ASSERT_NE(mounted.task_target("retry-me"), nullptr);
    ASSERT_NE(mounted.task_target("denied"), nullptr);
    auto compiled =
        tags::compile_query("task-state:failed", &index.types());
    ASSERT_TRUE(compiled.ok());
    EXPECT_EQ(index.query(*compiled.matcher).nodes.size(), 2u);
    tags::SelectionManager selections(app, index, widget_address);
    tags::SelectionSet& failed =
        selections.freeze("failed-tasks", "task-state:failed");
    ASSERT_EQ(failed.members().size(), 2u);
    tags::GroupOperations groups(tree);
    const tags::GroupResult result =
        groups.invoke_command(failed, "task.retry", nlohmann::json::object());
    EXPECT_EQ(result.requested, 2u);
    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.skipped, 1u);
    EXPECT_EQ(result.failed, 0u);
    EXPECT_TRUE(result.fully_accounted());
    EXPECT_EQ(actions.retried,
              (std::vector<std::string>{"retry-me"}));
    EXPECT_GE(actions.retry_checks, 3u); // enablement plus execution recheck
    EXPECT_EQ(mounted.inspect()["tag_selection_interop"], true);
}

TEST(AgentGraph, BuiltinRegistrationIsFocusableAndConstructible) {
    WidgetRegistry registry;
    ASSERT_TRUE(register_builtin_widgets(registry).ok);
    const WidgetRegistration* metadata = registry.lookup("agent-graph");
    ASSERT_NE(metadata, nullptr);
    EXPECT_TRUE(metadata->focusable);
    EXPECT_FALSE(metadata->child_container);
    std::unique_ptr<Widget> created =
        registry.create("agent-graph", config("created"));
    EXPECT_NE(dynamic_cast<AgentGraph*>(created.get()), nullptr);
}

} // namespace
} // namespace avui::widgets::test

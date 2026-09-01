// Agent approval overlay conformance — AVUI-AGT-003/009…012.
#include <gtest/gtest.h>

#include <map>
#include <memory>
#include <string>
#include <utility>

#include <avui/control/approval.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_approval.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
  WidgetConfig value;
  value.id = std::move(id);
  return value;
}

class PreviewStore final : public ApprovalPreviewService {
public:
  std::optional<ApprovalPreview>
  resolve(std::string_view reference) const override {
    resolutions.push_back(std::string(reference));
    const auto found = previews.find(std::string(reference));
    return found == previews.end()
               ? std::optional<ApprovalPreview>{}
               : std::optional<ApprovalPreview>{found->second};
  }

  std::map<std::string, ApprovalPreview> previews;
  mutable std::vector<std::string> resolutions;
};

struct AgentApprovalFixture : ::testing::Test {
  Queue queue;
  VirtualClock clock;
  Scheduler scheduler{clock, queue};
  std::uint64_t sequence = 0;
  EventEmitter emitter{[this] { return ++sequence; }, clock,
                       "approval-widget-test"};
  commands::CommandRegistry commands{emitter};
  focus::FocusManager focus{emitter};
  events::Router router{emitter, commands};
  PreviewStore previews;
  std::unique_ptr<WidgetTree> tree;
  std::unique_ptr<control::RememberedPolicyRegistry> remembered_policy;
  std::unique_ptr<control::ApprovalRegistry> approvals;
  Stack *base = nullptr;
  Button *invoker = nullptr;
  AgentApproval *approval = nullptr;

  void SetUp() override { initialize(true); }

  void initialize(bool remembered) {
    router.set_focus_manager(&focus);
    router.set_view_id_provider([] { return std::string("main"); });
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.focus = &focus;
    tree = std::make_unique<WidgetTree>(std::move(tree_config));
    control::ApprovalRegistryOptions options;
    options.trusted = remembered;
    options.remembered_allowed = remembered;
    remembered_policy =
        std::make_unique<control::RememberedPolicyRegistry>(
            control::RememberedPolicyOptions{
                remembered, control::kDefaultRememberedPolicyTtlMs,
                control::kMaximumRememberedPolicyDecisions, {}, {}, {}});
    approvals = std::make_unique<control::ApprovalRegistry>(
        "avui://app/test", scheduler, emitter,
        control::ApprovalRegistry::EventSink{}, options, nullptr,
        remembered_policy.get());
    previews.previews.emplace(
        "avui://app/test/view/main/widget/proposal",
        ApprovalPreview{
            ApprovalPreviewKind::UnifiedDiff, "README update",
            "--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-old\n+new\n"
            "@@ -4 +4 @@\n-before\n+after\n"});
    tree->attach_approval_services(approvals.get(), &previews);

    auto root = std::make_unique<Stack>(config("base"));
    base = root.get();
    auto button = std::make_unique<Button>(config("invoke"));
    button->set_text("Run agent");
    invoker = button.get();
    root->add_child(std::move(button));
    auto presenter = std::make_unique<AgentApproval>(config("approval"));
    approval = presenter.get();
    root->add_child(std::move(presenter));
    tree->mount_root(std::move(root));
    queue.drain();
    focus::ScopeConfig scope;
    scope.id = "main";
    scope.root = base;
    scope.default_target = invoker;
    focus.push_scope(std::move(scope), "test-view");
    ASSERT_TRUE(focus.request_focus(*invoker, "test-invoker"));
  }

  void TearDown() override {
    if (tree != nullptr) {
      tree->shutdown_unmount_all();
    }
    if (approvals != nullptr) {
      approvals->close();
    }
  }

  void drain() {
    for (int pass = 0; pass < 10; ++pass) {
      queue.drain();
    }
  }

  void request(std::string identifier, bool preview = true,
               std::int64_t timeout_ms = 60'000) {
    control::ApprovalRequest value;
    value.identifier = identifier;
    value.capability = "filesystem.write";
    value.operation = "write-file";
    value.target = "avui://app/test/view/main/widget/editor";
    value.arguments = {{"path", "/workspace/readme.md"},
                       {"argv", {"apply-patch", "[REDACTED]"}},
                       {"token", "[REDACTED]"}};
    value.origin = {control::ApprovalOriginKind::External,
                    "review-agent",
                    "1.2",
                    "stdio",
                    "mcp",
                    "local-process"};
    value.risk = control::ApprovalRisk::High;
    value.trace_id = "trace-" + identifier;
    value.consequences = "Overwrite a workspace file with the proposed content";
    value.preview_ref =
        preview ? "avui://app/test/view/main/widget/proposal" : "";
    value.timeout_ms = timeout_ms;
    approvals->create(std::move(value));
  }

  Event key(std::string value) {
    return emitter.emit("input.key.pressed",
                        {{"key", std::move(value)}, {"repeat", false}});
  }

  commands::CommandContext overlay_context() const {
    commands::CommandContext context;
    context.scope_id = approval->overlay_root_id();
    return context;
  }
};

TEST_F(AgentApprovalFixture,
       PresentsTruthfulDiffAndConvergesPointerAndSemanticCommands) {
  EXPECT_FALSE(commands.is_enabled("approval.allow", overlay_context()));
  request("write");
  drain();

  const auto record = approvals->find("write");
  ASSERT_TRUE(record.has_value());
  EXPECT_EQ(record->state, control::ApprovalState::Presented);
  EXPECT_TRUE(approval->is_open());
  EXPECT_EQ(focus.trap_state(), focus::TrapState::TRAPPED);
  EXPECT_TRUE(commands.is_enabled("approval.allow", overlay_context()));
  EXPECT_EQ(approval->remaining_seconds(), 60);
  EXPECT_EQ(approval->diff_view().model().total_hunks(), 2u);
  ASSERT_EQ(previews.resolutions.size(), 1u);

  const std::string summary = approval->summary_text();
  for (const std::string expected :
       {"[HIGH RISK]", "Capability: filesystem.write", "Operation: write-file",
        "Data leaving this process: no", "Origin: external: review-agent 1.2",
        "adapter=mcp", "Timeout: 60s (default deny)",
        "Arguments (redacted before presentation)", "[REDACTED]",
        "Exact argv"}) {
    EXPECT_NE(summary.find(expected), std::string::npos) << expected;
  }
  EXPECT_EQ(approval->diff_view().visibility(), Visibility::VISIBLE);
  commands::CommandContext pointer = overlay_context();
  pointer.target = &approval->details_button();
  EXPECT_EQ(
      commands.invoke("widget.activate", nlohmann::json::object(), pointer)
          .status,
      commands::CommandStatus::Completed);
  EXPECT_FALSE(approval->details_expanded());
  EXPECT_EQ(approval->diff_view().visibility(), Visibility::COLLAPSED);
  EXPECT_EQ(commands
                .invoke("approval.toggle_details", nlohmann::json::object(),
                        overlay_context())
                .status,
            commands::CommandStatus::Completed);

  pointer = overlay_context();
  pointer.target = &approval->scope_button();
  EXPECT_EQ(
      commands.invoke("widget.activate", nlohmann::json::object(), pointer)
          .status,
      commands::CommandStatus::Completed);
  EXPECT_EQ(approval->selected_scope(), control::ApprovalScope::Session);
  EXPECT_EQ(commands
                .invoke("approval.cycle_scope", nlohmann::json::object(),
                        overlay_context())
                .status,
            commands::CommandStatus::Completed);
  EXPECT_EQ(approval->selected_scope(), control::ApprovalScope::Scoped);
  commands.invoke("approval.cycle_scope", nlohmann::json::object(),
                  overlay_context());
  EXPECT_EQ(approval->selected_scope(), control::ApprovalScope::Remembered);
  EXPECT_EQ(
      commands
          .invoke("diff.hunk.next", nlohmann::json::object(), overlay_context())
          .status,
      commands::CommandStatus::Completed);
  EXPECT_EQ(approval->diff_view().current_hunk_index(), 1u);
  EXPECT_TRUE(approval->accept("action-row-activation"));
  drain();
  EXPECT_EQ(approvals->find("write")->verdict, control::ApprovalVerdict::Allow);
  EXPECT_EQ(approvals->find("write")->scope,
            control::ApprovalScope::Remembered);
}

TEST_F(AgentApprovalFixture, EscapeDeniesAndEnterAllowsNextQueuedRequest) {
  request("first", false);
  request("second", false);
  drain();
  ASSERT_EQ(approvals->find("first")->state, control::ApprovalState::Presented);
  ASSERT_EQ(approvals->find("second")->state,
            control::ApprovalState::Requested);

  router.dispatch_input(key("Esc"));
  drain();
  EXPECT_EQ(approvals->find("first")->verdict, control::ApprovalVerdict::Deny);
  EXPECT_EQ(approvals->find("second")->state,
            control::ApprovalState::Presented);
  EXPECT_EQ(approval->current_approval_id(), "second");

  router.dispatch_input(key("Enter"));
  drain();
  EXPECT_EQ(approvals->find("second")->state, control::ApprovalState::Decided);
  EXPECT_EQ(approvals->find("second")->verdict,
            control::ApprovalVerdict::Allow);
  EXPECT_EQ(approvals->find("second")->scope, control::ApprovalScope::Once);
  EXPECT_FALSE(approval->is_open());
  EXPECT_FALSE(commands.is_enabled("approval.allow", overlay_context()));
}

TEST_F(AgentApprovalFixture, ExistingTopmostModalDefersPresentation) {
  auto blocker_owner = std::make_unique<Dialog>(config("blocking-dialog"));
  blocker_owner->set_title("Finish current decision");
  blocker_owner->set_body("The approval must wait behind this modal.");
  blocker_owner->set_actions(
      nlohmann::json::array({{{"label", "Close"}, {"role", "cancel"}}}));
  Dialog *blocker = blocker_owner.get();
  tree->mount(*base, std::move(blocker_owner));
  drain();
  ASSERT_TRUE(blocker->is_open());

  request("blocked", false);
  drain();
  ASSERT_TRUE(approvals->find("blocked").has_value());
  EXPECT_EQ(approvals->find("blocked")->state,
            control::ApprovalState::Requested);
  EXPECT_FALSE(approval->is_open());

  EXPECT_TRUE(blocker->dismiss("test-finished"));
  clock.advance_ms(50);
  scheduler.run_due();
  drain();
  EXPECT_EQ(approvals->find("blocked")->state,
            control::ApprovalState::Presented);
  EXPECT_TRUE(approval->is_open());
}

TEST_F(AgentApprovalFixture, VisibleTimeoutDeniesAndRestoresInvoker) {
  request("deadline", false, 1'000);
  drain();
  EXPECT_EQ(approval->remaining_seconds(), 1);
  ASSERT_TRUE(approval->is_open());

  clock.advance_ms(1'000);
  scheduler.run_due();
  drain();
  const auto record = approvals->find("deadline");
  ASSERT_TRUE(record.has_value());
  EXPECT_EQ(record->state, control::ApprovalState::TimedOut);
  EXPECT_EQ(record->verdict, control::ApprovalVerdict::Deny);
  EXPECT_FALSE(approval->is_open());
  EXPECT_EQ(focus.focused(), invoker);
}

TEST_F(AgentApprovalFixture, ObserverFailuresAreContainedAndPresenterIsLeased) {
  int delivered = 0;
  approvals->add_transition_observer([](const control::ApprovalRecord &) {
    throw std::runtime_error("boom");
  });
  approvals->add_transition_observer(
      [&delivered](const control::ApprovalRecord &) { ++delivered; });
  EXPECT_FALSE(approvals->claim_presenter("other"));
  request("observed", false);
  drain();
  EXPECT_GE(delivered, 2);
  EXPECT_GE(approvals->transition_observer_failures(), 2u);
  EXPECT_EQ(approvals->presenter_owner(), "approval");
}

} // namespace
} // namespace avui::widgets::test

#include <gtest/gtest.h>

#include <memory>
#include <sstream>
#include <string>

#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

std::string sample_diff() {
    return "--- a/src/main.cpp\n"
           "+++ b/src/main.cpp\n"
           "@@ -1,5 +1,5 @@ startup\n"
           " int main() {\n"
           "-  return old_value;\n"
           "+  return new_value;\n"
           " }\n"
           " context\n"
           " tail\n"
           "@@ -20,2 +20,3 @@ worker\n"
           " before\n"
           "+inserted\n"
           " after\n";
}

class Actions final : public DiffReviewActionService {
  public:
    bool apply_allowed = true;
    bool reject_allowed = true;
    int apply_checks = 0;
    int reject_checks = 0;
    int apply_requests = 0;
    int reject_requests = 0;
    DiffReviewRequest last;

    bool can_apply(const DiffReviewRequest&,
                   const commands::CommandContext&) const override {
        ++const_cast<Actions*>(this)->apply_checks;
        return apply_allowed;
    }
    bool can_reject(const DiffReviewRequest&,
                    const commands::CommandContext&) const override {
        ++const_cast<Actions*>(this)->reject_checks;
        return reject_allowed;
    }
    commands::CommandResult request_apply_approval(
        const DiffReviewRequest& request,
        const commands::CommandContext&) override {
        ++apply_requests;
        last = request;
        return commands::CommandResult::completed({{"approval", "apply"}});
    }
    commands::CommandResult request_reject_approval(
        const DiffReviewRequest& request,
        const commands::CommandContext&) override {
        ++reject_requests;
        last = request;
        return commands::CommandResult::completed({{"approval", "reject"}});
    }
};

TEST(AgentDiffModel, ParsesLineNumbersPathsAndIntraLineSpans) {
    AgentDiffModel model;
    ASSERT_TRUE(model.load_unified(sample_diff(), "diff-1", "trace-1"));
    ASSERT_EQ(model.retained_hunks(), 2u);
    EXPECT_EQ(model.total_hunks(), 2u);
    const DiffHunk* first = model.hunk(0);
    ASSERT_NE(first, nullptr);
    EXPECT_EQ(first->old_path, "a/src/main.cpp");
    EXPECT_EQ(first->new_path, "b/src/main.cpp");
    ASSERT_GE(first->lines.size(), 3u);
    EXPECT_EQ(first->lines[1].old_line, 2u);
    EXPECT_EQ(first->lines[2].new_line, 2u);
    ASSERT_TRUE(first->lines[1].changed_span.has_value());
    ASSERT_TRUE(first->lines[2].changed_span.has_value());
    EXPECT_GT(first->lines[1].changed_span->start, 0u);
    EXPECT_FALSE(model.truncated());
    EXPECT_NE(model.export_unified().find("-  return old_value;"),
              std::string::npos);
}

TEST(AgentDiffModel, ReportsEveryBoundAndNeverEnablesIncompleteApplyData) {
    AgentDiffViewConfig limits;
    limits.max_hunks = 1;
    limits.max_lines = 2;
    limits.max_line_bytes = 32;
    limits.max_total_bytes = 128;
    AgentDiffModel model(limits);
    ASSERT_TRUE(model.load_unified(sample_diff(), "bounded", "trace"));
    EXPECT_EQ(model.retained_hunks(), 1u);
    EXPECT_EQ(model.total_hunks(), 2u);
    EXPECT_EQ(model.retained_lines(), 2u);
    EXPECT_GT(model.dropped_hunks(), 0u);
    EXPECT_GT(model.dropped_lines(), 0u);
    EXPECT_TRUE(model.truncated());

    AgentDiffModel path_model(limits);
    const std::string long_path(200, 'p');
    ASSERT_TRUE(path_model.load_unified(
        "--- a/" + long_path + "\n+++ b/" + long_path +
            "\n@@ -1 +1 @@\n-old\n+new\n",
        "path-bound", "trace"));
    EXPECT_TRUE(path_model.truncated());
    EXPECT_LE(path_model.retained_bytes(), limits.max_total_bytes);

    std::string error;
    EXPECT_FALSE(path_model.load_unified("", std::string(4097, 'x'),
                                         "trace", &error));
    EXPECT_NE(error.find("4096"), std::string::npos);
}

TEST(AgentDiffView, VirtualizesHunksFoldsContextAndAlignsBothModes) {
    AgentDiffViewConfig limits;
    limits.projection_hunks = 3;
    limits.max_projection_lines = 24;
    limits.context_lines = 1;
    AgentDiffModel model(limits);
    std::ostringstream source;
    source << "--- a/café\n+++ b/ação\n";
    for (int hunk = 0; hunk < 100; ++hunk) {
        source << "@@ -" << (hunk * 20 + 1) << ",10 +" << (hunk * 20 + 1)
               << ",10 @@\n";
        for (int line = 0; line < 8; ++line)
            source << " context-" << line << '\n';
        source << "-old-" << hunk << "\n+new-" << hunk << '\n';
    }
    ASSERT_TRUE(model.load_unified(source.str(), "large", "trace"));
    AgentDiffView view(config("diff"), model);
    EXPECT_EQ(view.materialized_hunks(), 3u);
    EXPECT_LE(view.materialized_rows(), 24u);
    EXPECT_NE(view.inline_view().export_text().find("a/café → b/ação"),
              std::string::npos);
    EXPECT_NE(view.inline_view().export_text().find("unchanged lines folded"),
              std::string::npos);
    EXPECT_TRUE(view.select_hunk(50));
    EXPECT_EQ(view.inspect()["diff_view"]["hunk_position"], "hunk 51/100");

    view.set_mode(DiffViewMode::SideBySide);
    EXPECT_EQ(view.old_view().buffer().size(), view.new_view().buffer().size());
    EXPECT_EQ(view.old_view().visibility(), Visibility::VISIBLE);
    EXPECT_EQ(view.inline_view().visibility(), Visibility::HIDDEN);
    layout::LayoutContext layout;
    view.measure(layout, Size{80, 8});
    view.arrange(layout, Rect{0, 0, 80, 8});
    EXPECT_TRUE(view.scroll_rows(2));
    EXPECT_EQ(view.old_view().scroll_line_id(),
              view.new_view().scroll_line_id());
}

TEST(AgentDiffView, CommandsRecheckHostPolicyAndOnlyRequestApproval) {
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "agent-diff-test"};
    commands::CommandRegistry commands{emitter};
    Actions actions;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.commands = &commands;
    tree_config.diff_review_actions = &actions;
    WidgetTree tree(tree_config);

    auto owner = std::make_unique<AgentDiffView>(config("review"));
    owner->model().load_unified(sample_diff(), "diff-approval", "trace-approval");
    AgentDiffView& mounted =
        static_cast<AgentDiffView&>(tree.mount_root(std::move(owner)));
    queue.drain();
    commands::CommandContext context;
    context.target = &mounted;

    EXPECT_TRUE(commands.is_enabled("diff.apply", context));
    const int checks = actions.apply_checks;
    const auto result =
        commands.invoke("diff.apply", nlohmann::json::object(), context);
    EXPECT_EQ(result.status, commands::CommandStatus::Completed);
    EXPECT_GT(actions.apply_checks, checks);
    EXPECT_EQ(actions.apply_requests, 1);
    EXPECT_EQ(actions.last.diff_id, "diff-approval");
    EXPECT_EQ(actions.last.preview, mounted.model().export_unified());

    actions.reject_allowed = false;
    EXPECT_FALSE(commands.is_enabled("diff.reject", context));
    EXPECT_EQ(actions.reject_requests, 0);
}

TEST(AgentDiffView, BuiltinRegistrationIsFocusableAndConstructible) {
    WidgetRegistry registry;
    ASSERT_TRUE(register_builtin_widgets(registry).ok);
    const WidgetRegistration* metadata = registry.lookup("agent-diff-view");
    ASSERT_NE(metadata, nullptr);
    EXPECT_TRUE(metadata->focusable);
    std::unique_ptr<Widget> created =
        registry.create("agent-diff-view", config("created"));
    EXPECT_NE(dynamic_cast<AgentDiffView*>(created.get()), nullptr);
}

} // namespace
} // namespace avui::widgets::test

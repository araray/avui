#include <gtest/gtest.h>

#include <memory>
#include <string>

#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_tool_inspector.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
  WidgetConfig value;
  value.id = std::move(id);
  return value;
}

class Actions final : public ToolActionService {
public:
  bool cancel_allowed = true;
  bool retry_allowed = true;
  int cancel_checks = 0;
  int retry_checks = 0;
  int cancellations = 0;
  int retries = 0;

  bool can_cancel(const ToolCallRecord &,
                  const commands::CommandContext &) const override {
    ++const_cast<Actions *>(this)->cancel_checks;
    return cancel_allowed;
  }
  bool can_retry(const ToolCallRecord &,
                 const commands::CommandContext &) const override {
    ++const_cast<Actions *>(this)->retry_checks;
    return retry_allowed;
  }
  commands::CommandResult cancel(const ToolCallRecord &call,
                                 const commands::CommandContext &) override {
    ++cancellations;
    return commands::CommandResult::completed({{"call_id", call.call_id}});
  }
  commands::CommandResult retry(const ToolCallRecord &call,
                                const commands::CommandContext &) override {
    ++retries;
    return commands::CommandResult::completed({{"call_id", call.call_id}});
  }
};

TEST(AgentToolInspectorModel, RedactsBeforeStorageBoundsAndDistinguishesEmpty) {
  AgentToolInspectorConfig limits;
  limits.capacity = 2;
  limits.preview_bytes = 16;
  limits.detail_bytes = 64;
  limits.max_total_bytes = 1024;
  AgentToolInspectorModel model(limits);

  EXPECT_TRUE(model.begin_call("call-1", "shell", "tool.run",
                               {{"token", "secret"}, {"path", "/tmp"}},
                               "trace-1", 100));
  EXPECT_TRUE(model.append_stdout("call-1", "token=secret visible output"));
  EXPECT_TRUE(model.set_result("call-1", {{"password", "secret"}}));
  EXPECT_TRUE(model.finish_call("call-1", ToolCallStatus::Succeeded, 135));

  const ToolCallRecord *selected = model.call("call-1");
  ASSERT_NE(selected, nullptr);
  EXPECT_EQ(selected->command_address, "command:tool.run");
  EXPECT_TRUE(selected->arguments_redacted);
  EXPECT_EQ(selected->arguments["token"], "***REDACTED***");
  EXPECT_NE(selected->stdout_text.find("***REDACTED***"), std::string::npos);
  EXPECT_EQ(model.duration_ms(*selected, 999), 35);
  EXPECT_FALSE(model.finish_call("call-1", ToolCallStatus::Failed, 140));

  EXPECT_TRUE(
      model.begin_call("call-2", "read", "file.read", {}, "trace-2", 200));
  EXPECT_TRUE(
      model.begin_call("call-3", "write", "file.write", {}, "trace-3", 300));
  EXPECT_EQ(model.size(), 2u);
  EXPECT_EQ(model.call("call-1"), nullptr);
  EXPECT_EQ(model.dropped_calls(), 1u);
}

// Covers AVUI-AGT-021: tool-call events traverse the generic bounded
// adapter and surface gap/drop loss accounting visibly.
TEST(AgentToolInspectorStream, UsesBoundedEventAdapterAndSurfacesLoss) {
  AgentToolInspectorModel model;
  AgentToolInspectorStream stream(model, 3);
  stream.feed_event({{"sequence", 1},
                     {"kind", "started"},
                     {"call_id", "call-1"},
                     {"tool_name", "shell"},
                     {"command_address", "tool.run"},
                     {"arguments", {{"auth", "hidden"}}},
                     {"trace_id", "trace-1"},
                     {"monotonic_ms", 10}});
  EXPECT_EQ(stream.drain(), 1u);
  stream.feed_event({{"sequence", 3},
                     {"kind", "stdout"},
                     {"call_id", "call-1"},
                     {"text", "hello"}});
  stream.feed_event({{"sequence", 4},
                     {"kind", "succeeded"},
                     {"call_id", "call-1"},
                     {"monotonic_ms", 20}});
  stream.finish();
  ASSERT_NE(model.call("call-1"), nullptr);
  EXPECT_EQ(model.call("call-1")->status, ToolCallStatus::Succeeded);
  EXPECT_EQ(model.sequence_gaps(), 1u);
  EXPECT_EQ(model.missing_sequences(), 1u);

  AgentToolInspectorModel flooded_model;
  AgentToolInspectorStream flooded(flooded_model, 2);
  for (std::uint64_t sequence = 1; sequence <= 5; ++sequence) {
    flooded.feed_event({{"sequence", sequence},
                        {"kind", "stdout"},
                        {"call_id", "missing"},
                        {"text", "x"}});
  }
  EXPECT_EQ(flooded_model.stream_dropped(), 3u);
}

TEST(AgentToolInspector, CommandsRecheckCapabilitiesAndDetailIsBounded) {
  Queue queue;
  VirtualClock clock;
  Scheduler scheduler(clock, queue);
  std::uint64_t sequence = 0;
  EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                       "agent-tool-inspector-test"};
  commands::CommandRegistry commands{emitter};
  Actions actions;
  WidgetTree::Config tree_config;
  tree_config.queue = &queue;
  tree_config.scheduler = &scheduler;
  tree_config.commands = &commands;
  tree_config.tool_actions = &actions;
  WidgetTree tree(tree_config);

  auto owner = std::make_unique<AgentToolInspector>(config("tools"));
  owner->model().begin_call("call-1", "shell", "tool.run", {}, "trace-1", 0);
  AgentToolInspector &mounted =
      static_cast<AgentToolInspector &>(tree.mount_root(std::move(owner)));
  queue.drain();
  auto *table = dynamic_cast<Table *>(mounted.child(0));
  ASSERT_NE(table, nullptr);
  ASSERT_EQ(table->columns().size(), 11u);
  for (const auto &column : table->columns()) {
    EXPECT_EQ(column.width.kind, layout::Length::auto_().kind) << column.key;
  }
  commands::CommandContext context;
  context.target = &mounted;

  EXPECT_TRUE(commands.is_enabled("tool.cancel", context));
  const int checks_before = actions.cancel_checks;
  EXPECT_EQ(
      commands.invoke("tool.cancel", nlohmann::json::object(), context).status,
      commands::CommandStatus::Completed);
  EXPECT_GT(actions.cancel_checks, checks_before);
  EXPECT_EQ(actions.cancellations, 1);

  mounted.model().finish_call("call-1", ToolCallStatus::Failed, 25,
                              "password=hidden");
  EXPECT_TRUE(commands.is_enabled("tool.retry", context));
  EXPECT_EQ(
      commands.invoke("tool.retry", nlohmann::json::object(), context).status,
      commands::CommandStatus::Completed);
  EXPECT_EQ(actions.retries, 1);
  EXPECT_EQ(
      commands.invoke("tool.detail.toggle", nlohmann::json::object(), context)
          .value["open"],
      true);
  EXPECT_TRUE(mounted.detail_open());
  EXPECT_EQ(mounted.inspect()["accessibility"]["role"], "table");
}

TEST(AgentToolInspector, BuiltinRegistrationIsFocusableAndConstructible) {
  WidgetRegistry registry;
  ASSERT_TRUE(register_builtin_widgets(registry).ok);
  const WidgetRegistration *metadata = registry.lookup("agent-tool-inspector");
  ASSERT_NE(metadata, nullptr);
  EXPECT_TRUE(metadata->focusable);
  std::unique_ptr<Widget> created =
      registry.create("agent-tool-inspector", config("created"));
  EXPECT_NE(dynamic_cast<AgentToolInspector *>(created.get()), nullptr);
}

} // namespace
} // namespace avui::widgets::test

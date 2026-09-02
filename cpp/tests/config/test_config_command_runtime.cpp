// Declarative command alias/keymap graph tests (AVUI-CFG-009/011/027/028,
// AVUI-CMD-001…004).
#include <gtest/gtest.h>

#include <string_view>

#include <avui/config/command_runtime.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/table.hpp>

namespace avui::config::test {
namespace {

ConstructionPlan plan_from(std::string_view source) {
  SourceResult parsed = parse_app_source(source, "command-runtime-test.yaml");
  if (!parsed.document.has_value()) {
    throw std::runtime_error("test source did not parse");
  }
  ConstructionResult built =
      build_app_construction_plan(std::move(*parsed.document));
  if (!built.ok()) {
    throw std::runtime_error("test source did not produce a clean plan");
  }
  return std::move(*built.plan);
}

WidgetRegistry builtins() {
  WidgetRegistry registry;
  const RegistrationResult registered =
      widgets::register_builtin_widgets(registry);
  if (!registered.ok) {
    throw std::runtime_error(registered.diagnostic);
  }
  return registry;
}

TEST(ConfigCommandRuntime, BuildsAliasesTargetsAndExclusiveKeyBindings) {
  const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
commands:
  capture:
    command: command:app.capture
    title: Capture status
    args: {widget: status, message: configured}
    agent: {exposure: safe}
    capabilities: [process.execute]
  capture-twice:
    command: command:capture
    args: {count: 2}
    agent: {exposure: provider, provider: provider:jobs}
    capabilities: [network.http]
keymaps:
  - {key: Ctrl+R, command: command:capture-twice, when: state:enabled}
  - {key: Ctrl+R, command: command:capture, when: state:disabled}
views:
  main:
    children:
      - {type: label, id: status, text: Ready}
      - {type: button, id: trigger, text: Capture, command: command:capture}
)");
  WidgetRegistry widget_registry = builtins();
  RuntimeWidgetForest forest = instantiate_widget_forest(plan, widget_registry);
  auto *button = dynamic_cast<widgets::Button *>(forest.find("trigger"));
  ASSERT_NE(button, nullptr);
  EXPECT_EQ(button->command(), "capture");

  VirtualClock clock;
  std::uint64_t sequence = 0;
  EventEmitter emitter{[&] { return ++sequence; }, clock, "commands"};
  commands::CommandRegistry registry(emitter);
  ASSERT_TRUE(registry.register_command(
      "app.capture", "Capture",
      {{"message", commands::ArgKind::String, true},
       {"count", commands::ArgKind::Integer, false}}));
  nlohmann::json received;
  const events::Node *target = nullptr;
  registry.add_handler("app.capture", commands::HandlerTier::WidgetLocal,
                       "status", nullptr,
                       [&](const commands::CommandContext &context) {
                         received = context.args;
                         target = context.target;
                         return commands::CommandResult::completed();
                       });
  commands::Keymap keymap;
  RuntimeCommandServices services;
  services.commands = &registry;
  services.keymap = &keymap;
  services.widgets = &forest;
  auto graph = instantiate_command_graph(plan, services);

  EXPECT_EQ(graph->command_order(),
            (std::vector<std::string>{"capture", "capture-twice"}));
  EXPECT_TRUE(registry.is_alias("capture"));
  EXPECT_TRUE(registry.is_alias("capture-twice"));
  ASSERT_NE(registry.alias_metadata("capture"), nullptr);
  EXPECT_EQ(registry.alias_metadata("capture")->title, "Capture status");
  EXPECT_EQ(registry.alias_metadata("capture")->exposure.kind,
            commands::CommandExposureKind::Safe);
  ASSERT_NE(registry.alias_metadata("capture-twice"), nullptr);
  EXPECT_EQ(registry.alias_metadata("capture-twice")->exposure.kind,
            commands::CommandExposureKind::Provider);
  EXPECT_EQ(registry.alias_metadata("capture-twice")->exposure.provider_id,
            "jobs");
  EXPECT_EQ(registry.effective_capabilities("capture-twice"),
            (std::vector<std::string>{"network.http", "process.execute"}));
  ASSERT_EQ(graph->keymap_bindings().size(), 2u);
  commands::KeyContext context;
  context.focused = forest.find("status");
  const commands::KeyBinding *binding =
      keymap.effective(input::parse_key_chord("Ctrl+R"), context);
  ASSERT_NE(binding, nullptr);
  EXPECT_EQ(binding->command, "capture-twice");

  commands::CommandContext invocation;
  invocation.target = context.focused;
  EXPECT_EQ(registry.invoke(binding->command, nullptr, invocation).status,
            commands::CommandStatus::Completed);
  EXPECT_EQ(received,
            nlohmann::json({{"count", 2}, {"message", "configured"}}));
  ASSERT_NE(target, nullptr);
  EXPECT_EQ(target->id(), "status");

  graph.reset();
  EXPECT_FALSE(registry.is_alias("capture"));
  EXPECT_FALSE(registry.is_alias("capture-twice"));
  EXPECT_EQ(keymap.effective(input::parse_key_chord("Ctrl+R"), context),
            nullptr);
}

TEST(ConfigCommandRuntime,
     RejectsInvalidOrderTargetsSelectorsAndEmergencyKeys) {
  ConstructionPlan corrupt = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
commands: {run: {command: command:app.run}}
views: {}
)");
  corrupt.value["command_order"] = nlohmann::json::array();
  VirtualClock clock;
  std::uint64_t sequence = 0;
  EventEmitter emitter{[&] { return ++sequence; }, clock, "commands"};
  commands::CommandRegistry registry(emitter);
  ASSERT_TRUE(registry.register_command("app.run", "Run"));
  commands::Keymap keymap;
  RuntimeCommandServices services;
  services.commands = &registry;
  services.keymap = &keymap;
  EXPECT_THROW(instantiate_command_graph(corrupt, services),
               CommandConstructionError);

  const ConstructionPlan missing = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
commands: {run: {command: command:app.missing}}
views: {}
)");
  EXPECT_THROW(instantiate_command_graph(missing, services),
               CommandConstructionError);

  const ConstructionPlan bad_keymap = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
keymaps:
  - {key: F10, command: command:app.run}
views: {}
)");
  EXPECT_THROW(instantiate_command_graph(bad_keymap, services),
               CommandConstructionError);

  const ConstructionPlan bad_selector = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
keymaps:
  - {key: Ctrl+R, command: command:app.run, when: "("}
views: {}
)");
  EXPECT_THROW(instantiate_command_graph(bad_selector, services),
               CommandConstructionError);
}

TEST(ConfigCommandRuntime, WorkedTableAliasTargetsMountedWidget) {
  const ConstructionPlan plan = plan_from(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: dashboard}
commands:
  sort-newest:
    command: command:table.sort
    args: {widget: metrics-table, key: ts, direction: descending}
views:
  main:
    children:
      - type: table
        id: metrics-table
        columns: [{key: ts, header: Timestamp}]
)");
  WidgetRegistry widget_registry = builtins();
  RuntimeWidgetForest forest = instantiate_widget_forest(plan, widget_registry);
  auto *table = dynamic_cast<widgets::Table *>(forest.find("metrics-table"));
  ASSERT_NE(table, nullptr);

  VirtualClock clock;
  Application application("command-table", clock);
  EventEmitter emitter{[&] { return application.next_sequence(); }, clock,
                       "commands"};
  commands::CommandRegistry registry(emitter);
  commands::Keymap keymap;
  WidgetTree::Config tree_config;
  tree_config.queue = &application.queue();
  tree_config.commands = &registry;
  tree_config.registry = &widget_registry;
  WidgetTree tree(std::move(tree_config));
  for (RuntimeView &view : forest.views()) {
    for (auto &root : view.roots) {
      tree.mount_root(std::move(root));
    }
    view.roots.clear();
  }
  application.drain(4096); // widget on_mount registers table commands
  ASSERT_TRUE(registry.is_registered("table.sort"));

  RuntimeCommandServices services;
  services.commands = &registry;
  services.keymap = &keymap;
  services.widgets = &forest;
  auto graph = instantiate_command_graph(plan, services);
  EXPECT_EQ(registry.invoke("sort-newest", nullptr, commands::CommandContext{})
                .status,
            commands::CommandStatus::Completed);
  ASSERT_EQ(table->sorting().size(), 1u);
  EXPECT_EQ(table->sorting()[0].column, "ts");
  EXPECT_EQ(table->sorting()[0].direction, widgets::TableSortDirection::Desc);
}

} // namespace
} // namespace avui::config::test

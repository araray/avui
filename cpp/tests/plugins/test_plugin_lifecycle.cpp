// Focused tests for the application-scoped plugin lifecycle coordinator
// (AVUI-PLG-011; spec file 13 Table 14.12). Fake hooks and a fake clock keep
// every report deterministic; fatal conditions propagate unwrapped.

#include <gtest/gtest.h>

#include <functional>
#include <map>
#include <string>
#include <vector>

#include <avui/plugins/lifecycle.hpp>
#include <avui/plugins/plugin_boundary.hpp>

namespace {

using avui::plugins::HookTarget;
using avui::plugins::LifecycleCoordinator;
using avui::plugins::LifecycleRunReport;

class FakeClock {
public:
  double now() const { return now_; }
  void advance(double seconds) { now_ += seconds; }

private:
  double now_ = 0.0;
};

HookTarget target(std::string name, int priority, bool required,
                  std::map<std::string, std::function<void()>> hooks) {
  HookTarget t;
  t.name = std::move(name);
  t.priority = priority;
  t.required = required;
  t.hooks = std::move(hooks);
  return t;
}

TEST(LifecycleCoordinator, SixNormativeHookNames) {
  EXPECT_TRUE(avui::plugins::is_lifecycle_hook_name("on_register"));
  EXPECT_TRUE(avui::plugins::is_lifecycle_hook_name("on_validate"));
  EXPECT_TRUE(avui::plugins::is_lifecycle_hook_name("on_compat_check"));
  EXPECT_TRUE(avui::plugins::is_lifecycle_hook_name("on_app_start"));
  EXPECT_TRUE(avui::plugins::is_lifecycle_hook_name("on_reload"));
  EXPECT_TRUE(avui::plugins::is_lifecycle_hook_name("on_app_stop"));
  EXPECT_FALSE(avui::plugins::is_lifecycle_hook_name("on_boot"));
  EXPECT_FALSE(avui::plugins::is_lifecycle_hook_name(""));
}

TEST(LifecycleCoordinator, HooksRunInPriorityThenNameOrder) {
  std::vector<std::string> calls;
  std::vector<HookTarget> targets;
  targets.push_back(
      target("b", 5, false, {{"on_app_start", [&] { calls.push_back("b"); }}}));
  targets.push_back(
      target("a", 5, false, {{"on_app_start", [&] { calls.push_back("a"); }}}));
  targets.push_back(
      target("c", 1, false, {{"on_app_start", [&] { calls.push_back("c"); }}}));
  LifecycleCoordinator coordinator;
  const LifecycleRunReport report = coordinator.run("on_app_start", targets);
  EXPECT_EQ(calls, (std::vector<std::string>{"c", "a", "b"}));
  EXPECT_TRUE(report.ok());
  EXPECT_EQ(report.failed, 0U);
  EXPECT_EQ(report.outcomes.size(), 3U);
}

TEST(LifecycleCoordinator, OnRegisterFailureRejectsRegistration) {
  std::vector<HookTarget> targets;
  targets.push_back(
      target("plugin", 0, false,
             {{"on_register", [] { throw std::runtime_error("hostile"); }}}));
  LifecycleCoordinator coordinator;
  bool caught = false;
  try {
    coordinator.run("on_register", targets);
  } catch (const avui::Error &error) {
    caught = true;
    EXPECT_EQ(error.context()["plugin"], "plugin");
    EXPECT_EQ(error.context()["hook"], "on_register");
  }
  EXPECT_TRUE(caught);
}

TEST(LifecycleCoordinator, OnValidateFailureAccumulatesWithoutAborting) {
  std::vector<HookTarget> targets;
  targets.push_back(target(
      "a", 0, false, {{"on_validate", [] { throw std::runtime_error("n"); }}}));
  targets.push_back(target("b", 1, false, {{"on_validate", [] {}}}));
  LifecycleCoordinator coordinator;
  const LifecycleRunReport report = coordinator.run("on_validate", targets);
  EXPECT_FALSE(report.ok());
  EXPECT_EQ(report.failed, 1U);
  EXPECT_EQ(report.outcomes[0].status, "failed");
  EXPECT_EQ(report.outcomes[1].status, "invoked");
}

TEST(LifecycleCoordinator, OnCompatCheckFailureRefusesOnlyThatPlugin) {
  std::vector<HookTarget> targets;
  targets.push_back(target("bad", 0, false, {{"on_compat_check", [] {
                                                throw std::runtime_error("x");
                                              }}}));
  targets.push_back(target("good", 1, false, {{"on_compat_check", [] {}}}));
  LifecycleCoordinator coordinator;
  const LifecycleRunReport report = coordinator.run("on_compat_check", targets);
  EXPECT_EQ(report.failed, 1U);
  EXPECT_EQ(report.outcomes[1].plugin, "good");
  EXPECT_EQ(report.outcomes[1].status, "invoked");
}

TEST(LifecycleCoordinator, OnAppStartFailureDisablesPluginAndContinues) {
  std::vector<std::string> calls;
  std::vector<HookTarget> targets;
  targets.push_back(target("bad", 0, false, {{"on_app_start", [] {
                                                throw std::runtime_error("s");
                                              }}}));
  targets.push_back(target(
      "good", 1, false, {{"on_app_start", [&] { calls.push_back("good"); }}}));
  LifecycleCoordinator coordinator;
  const LifecycleRunReport report = coordinator.run("on_app_start", targets);
  EXPECT_EQ(report.failed, 1U);
  EXPECT_EQ(calls, std::vector<std::string>{"good"});
  EXPECT_EQ(coordinator.started_plugins(), std::vector<std::string>{"good"});
}

TEST(LifecycleCoordinator, RequiredStartFailureRollsBackNewestFirst) {
  std::vector<std::string> events;
  std::vector<HookTarget> targets;
  targets.push_back(
      target("first", 0, false,
             {{"on_app_start", [&] { events.push_back("start:first"); }},
              {"on_app_stop", [&] { events.push_back("stop:first"); }}}));
  targets.push_back(
      target("second", 1, false,
             {{"on_app_start", [&] { events.push_back("start:second"); }},
              {"on_app_stop", [&] { events.push_back("stop:second"); }}}));
  targets.push_back(
      target("required", 2, true,
             {{"on_app_start", [] { throw std::runtime_error("required"); }}}));
  LifecycleCoordinator coordinator;
  bool caught = false;
  try {
    coordinator.run("on_app_start", targets);
  } catch (const avui::Error &error) {
    caught = true;
    EXPECT_EQ(error.code(), "capability.plugin_start_rolled_back");
    EXPECT_EQ(error.context()["plugin"], "required");
    ASSERT_TRUE(error.context()["rollback"].is_array());
    EXPECT_EQ(error.context()["rollback"][0]["plugin"], "second");
    EXPECT_EQ(error.context()["rollback"][1]["plugin"], "first");
  }
  EXPECT_TRUE(caught);
  EXPECT_EQ(events, (std::vector<std::string>{"start:first", "start:second",
                                              "stop:second", "stop:first"}));
  EXPECT_TRUE(coordinator.started_plugins().empty());
}

TEST(LifecycleCoordinator, OnReloadFailureRetainsPriorState) {
  std::vector<HookTarget> targets;
  targets.push_back(target(
      "bad", 0, false, {{"on_reload", [] { throw std::runtime_error("x"); }}}));
  targets.push_back(target("good", 1, false, {{"on_reload", [] {}}}));
  LifecycleCoordinator coordinator;
  const LifecycleRunReport report = coordinator.run("on_reload", targets);
  EXPECT_EQ(report.failed, 1U);
  EXPECT_EQ(report.outcomes[1].plugin, "good");
  EXPECT_EQ(report.outcomes[1].status, "invoked");
}

TEST(LifecycleCoordinator, OnAppStopRunsNewestFirstAndContainsFailures) {
  std::vector<std::string> events;
  LifecycleCoordinator coordinator;
  std::vector<HookTarget> targets;
  targets.push_back(target("a", 0, false,
                           {{"on_app_start", [] {}},
                            {"on_app_stop", [&] { events.push_back("a"); }}}));
  targets.push_back(target(
      "b", 1, false, {{"on_app_start", [] {}}, {"on_app_stop", [&] {
                                                  events.push_back("b");
                                                  throw std::runtime_error("x");
                                                }}}));
  coordinator.run("on_app_start", targets);
  const LifecycleRunReport report = coordinator.run("on_app_stop", targets);
  EXPECT_EQ(events, (std::vector<std::string>{"b", "a"}));
  EXPECT_EQ(report.failed, 1U);
  EXPECT_TRUE(coordinator.started_plugins().empty());
}

TEST(LifecycleCoordinator, CancellationSkipsRemainingHooksWithAccounting) {
  std::vector<std::string> calls;
  std::vector<HookTarget> targets;
  targets.push_back(
      target("a", 0, false, {{"on_app_start", [&] { calls.push_back("a"); }}}));
  targets.push_back(
      target("b", 1, false, {{"on_app_start", [&] { calls.push_back("b"); }}}));
  targets.push_back(
      target("c", 2, false, {{"on_app_start", [&] { calls.push_back("c"); }}}));
  bool cancelled = false;
  // The second hook requests cancellation while it runs.
  std::function<void()> original = targets[1].hooks["on_app_start"];
  targets[1].hooks["on_app_start"] = [&] {
    original();
    cancelled = true;
  };
  LifecycleCoordinator coordinator;
  const LifecycleRunReport report =
      coordinator.run("on_app_start", targets, [&] { return cancelled; });
  EXPECT_EQ(calls, (std::vector<std::string>{"a", "b"}));
  EXPECT_EQ(report.skipped, 1U);
  EXPECT_EQ(report.outcomes[2].plugin, "c");
  EXPECT_EQ(report.outcomes[2].status, "skipped");
}

TEST(LifecycleCoordinator, HookTimeoutIsIsolatedAndAccounted) {
  FakeClock fake;
  std::vector<HookTarget> targets;
  targets.push_back(target("slow", 0, false,
                           {{"on_app_start", [&] { fake.advance(100.0); }}}));
  LifecycleCoordinator coordinator([&fake] { return fake.now(); }, 1.0);
  const LifecycleRunReport report = coordinator.run("on_app_start", targets);
  EXPECT_EQ(report.failed, 1U);
  EXPECT_EQ(report.outcomes[0].status, "timeout");
  EXPECT_EQ(report.outcomes[0].error_code, "capability.plugin_hook_timeout");
}

TEST(LifecycleCoordinator, FatalConditionsPropagateUnwrapped) {
  std::vector<HookTarget> targets;
  targets.push_back(target(
      "doomed", 0, false,
      {{"on_app_start", [] { throw avui::plugins::FatalCondition(); }}}));
  LifecycleCoordinator coordinator;
  bool caught = false;
  try {
    coordinator.run("on_app_start", targets);
  } catch (const avui::plugins::FatalCondition &) {
    caught = true;
  }
  EXPECT_TRUE(caught);
}

TEST(LifecycleCoordinator, InvalidTargetShapeIsStructured) {
  LifecycleCoordinator coordinator;
  std::vector<HookTarget> bad_name;
  bad_name.push_back(target("", 0, false, {}));
  EXPECT_THROW(coordinator.run("on_app_start", bad_name), avui::Error);
  std::vector<HookTarget> bad_hook;
  bad_hook.push_back(target("p", 0, false, {{"on_boot", [] {}}}));
  EXPECT_THROW(coordinator.run("on_app_start", bad_hook), avui::Error);
  EXPECT_THROW(coordinator.run("on_boot", {}), avui::Error);
}

TEST(LifecycleCoordinator, TargetBoundIsVisible) {
  LifecycleCoordinator coordinator(
      {}, avui::plugins::kDefaultHookTimeoutSeconds, 1);
  std::vector<HookTarget> targets;
  targets.push_back(target("a", 0, false, {{"on_app_start", [] {}}}));
  targets.push_back(target("b", 0, false, {{"on_app_start", [] {}}}));
  EXPECT_THROW(coordinator.run("on_app_start", targets), avui::Error);
}

} // namespace

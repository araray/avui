// Focused tests for the scoped DI container (AVUI-PLG-017…021).
// AVUI-PLG-020: teardown disposes in exact reverse construction order.
// AVUI-PLG-021: cycles fail at resolution naming the full path.

#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <vector>

#include <avui/plugins/container.hpp>

namespace {

using avui::plugins::make_registration;
using avui::plugins::ServiceContainer;
using avui::plugins::ServiceRegistration;
using avui::plugins::ServiceScope;

struct Clock {
  int value = 0;
};

std::shared_ptr<Clock> clock_factory(const avui::plugins::ServiceResolver &) {
  return std::make_shared<Clock>();
}

TEST(ServiceContainer, FiveNormativeScopesExist) {
  EXPECT_STREQ(avui::plugins::service_scope_name(ServiceScope::Process),
               "process");
  EXPECT_STREQ(avui::plugins::service_scope_name(ServiceScope::Application),
               "application");
  EXPECT_STREQ(avui::plugins::service_scope_name(ServiceScope::View), "view");
  EXPECT_STREQ(avui::plugins::service_scope_name(ServiceScope::Widget),
               "widget");
  EXPECT_STREQ(avui::plugins::service_scope_name(ServiceScope::Command),
               "command");
  EXPECT_LT(avui::plugins::service_scope_rank(ServiceScope::Process),
            avui::plugins::service_scope_rank(ServiceScope::Application));
  EXPECT_LT(avui::plugins::service_scope_rank(ServiceScope::Widget),
            avui::plugins::service_scope_rank(ServiceScope::Command));
}

TEST(ServiceContainer, NestedResolutionWalksToOwningContainer) {
  ServiceContainer process(ServiceScope::Process, "process");
  ServiceContainer *app =
      process.create_child(ServiceScope::Application, "app");
  ServiceContainer *view = app->create_child(ServiceScope::View, "main");
  process.register_service(
      make_registration<Clock>("shared", ServiceScope::Process));
  auto shared = process.resolve("shared");
  ASSERT_TRUE(shared != nullptr);
  EXPECT_EQ(view->resolve("shared"), shared);
}

TEST(ServiceContainer, ChildShadowsParentRegistration) {
  ServiceContainer process(ServiceScope::Process, "process");
  ServiceContainer *app =
      process.create_child(ServiceScope::Application, "app");
  process.register_service(
      make_registration<Clock>("clock", ServiceScope::Process));
  app->register_service(
      make_registration<Clock>("clock", ServiceScope::Application));
  auto app_instance = app->resolve("clock");
  auto process_instance = process.resolve("clock");
  EXPECT_NE(app_instance, process_instance);
}

TEST(ServiceContainer, DuplicateFailsNamingBothSidesAndIsAtomic) {
  ServiceContainer app(ServiceScope::Application, "app");
  ServiceRegistration first = make_registration<Clock>(
      "clock", ServiceScope::Application, clock_factory, {}, "existing");
  ServiceRegistration second = make_registration<Clock>(
      "clock", ServiceScope::Application, clock_factory, {}, "incoming");
  EXPECT_FALSE(app.register_service(first).has_value());
  try {
    app.register_service(second);
    FAIL() << "expected duplicate refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.duplicate");
    EXPECT_EQ(error.context()["existing_summary"], "existing");
    EXPECT_EQ(error.context()["incoming_summary"], "incoming");
  }
  EXPECT_TRUE(app.resolve("clock") != nullptr); // original untouched
}

TEST(ServiceContainer, OverrideIsExplicitAndNeverSilent) {
  ServiceContainer app(ServiceScope::Application, "app");
  app.register_service(make_registration<Clock>(
      "clock", ServiceScope::Application, clock_factory, {}, "first"));
  auto diagnostic = app.register_service(
      make_registration<Clock>("clock", ServiceScope::Application,
                               clock_factory, {}, "second"),
      true);
  ASSERT_TRUE(diagnostic.has_value());
  EXPECT_EQ(diagnostic->service, "clock");
  EXPECT_EQ(diagnostic->replaced_summary, "first");
  EXPECT_EQ(diagnostic->replacing_summary, "second");
}

TEST(ServiceContainer, RegistrationScopeMustMatchContainerScope) {
  ServiceContainer app(ServiceScope::Application, "app");
  try {
    app.register_service(
        make_registration<Clock>("per-view", ServiceScope::View));
    FAIL() << "expected scope mismatch";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.scope_mismatch");
  }
}

TEST(ServiceContainer, CycleFailsNamingTheFullPath) {
  ServiceContainer app(ServiceScope::Application, "app");
  ServiceRegistration a;
  a.name = "a";
  a.scope = ServiceScope::Application;
  a.factory = [](const avui::plugins::ServiceResolver &resolver) {
    return resolver.resolve("b");
  };
  ServiceRegistration b;
  b.name = "b";
  b.scope = ServiceScope::Application;
  b.factory = [](const avui::plugins::ServiceResolver &resolver) {
    return resolver.resolve("a");
  };
  app.register_service(a);
  app.register_service(b);
  try {
    app.resolve("a");
    FAIL() << "expected cycle refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.cycle");
    ASSERT_TRUE(error.context()["cycle"].is_array());
    EXPECT_EQ(error.context()["cycle"].dump(), R"(["a","b","a"])");
  }
}

TEST(ServiceContainer, MissingServiceIsStructured) {
  ServiceContainer app(ServiceScope::Application, "app");
  try {
    app.resolve("nope");
    FAIL() << "expected missing refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.missing");
  }
}

TEST(ServiceContainer, LifetimeEnforcementIsStructural) {
  // Command-scoped services are invisible to the longer-lived application
  // scope; the narrower scope resolves the wider-lifetime service.
  ServiceContainer app(ServiceScope::Application, "app");
  ServiceContainer *command = app.create_child(ServiceScope::Command, "cmd");
  command->register_service(
      make_registration<Clock>("per-invocation", ServiceScope::Command));
  try {
    app.resolve("per-invocation");
    FAIL() << "expected missing refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.missing");
  }
  app.register_service(
      make_registration<Clock>("wide", ServiceScope::Application));
  EXPECT_TRUE(command->resolve("wide") != nullptr);
}

TEST(ServiceContainer, CommandScopeInstancesArePerInvocationContainer) {
  ServiceContainer app(ServiceScope::Application, "app");
  ServiceContainer *first = app.create_child(ServiceScope::Command, "cmd-1");
  ServiceContainer *second = app.create_child(ServiceScope::Command, "cmd-2");
  app.register_service(
      make_registration<Clock>("ctx", ServiceScope::Application));
  first->register_service(
      make_registration<Clock>("invocation", ServiceScope::Command));
  second->register_service(
      make_registration<Clock>("invocation", ServiceScope::Command));
  EXPECT_EQ(first->resolve("ctx"), second->resolve("ctx")); // shared
  EXPECT_NE(first->resolve("invocation"), second->resolve("invocation"));
  EXPECT_EQ(first->resolve("invocation"), first->resolve("invocation"));
}

TEST(ServiceContainer, TeardownIsExactReverseConstructionOrder) {
  ServiceContainer app(ServiceScope::Application, "app");
  std::vector<std::string> disposal;
  for (int index = 0; index < 4; ++index) {
    const std::string name = "svc" + std::to_string(index);
    app.register_service(make_registration<Clock>(
        name, ServiceScope::Application, clock_factory,
        [&disposal, name](Clock *) { disposal.push_back(name); }));
    app.resolve(name);
  }
  app.close();
  ASSERT_EQ(disposal.size(), 4U);
  EXPECT_EQ(disposal[0], "svc3");
  EXPECT_EQ(disposal[1], "svc2");
  EXPECT_EQ(disposal[2], "svc1");
  EXPECT_EQ(disposal[3], "svc0");
}

TEST(ServiceContainer, ChildrenCloseBeforeParentAndDependenciesStayAlive) {
  ServiceContainer process(ServiceScope::Process, "process");
  ServiceContainer *app =
      process.create_child(ServiceScope::Application, "app");
  std::vector<std::string> events;
  process.register_service(make_registration<Clock>(
      "base", ServiceScope::Process, clock_factory,
      [&events](Clock *) { events.push_back("parent"); }));
  app->register_service(make_registration<Clock>(
      "leaf", ServiceScope::Application,
      [](const avui::plugins::ServiceResolver &r) {
        (void)r.resolve("base");
        return std::make_shared<Clock>();
      },
      [&events](Clock *) { events.push_back("child"); }));
  app->resolve("leaf");
  process.close();
  ASSERT_EQ(events.size(), 2U);
  EXPECT_EQ(events[0], "child");
  EXPECT_EQ(events[1], "parent");
}

TEST(ServiceContainer, DisposerFailureIsContainedAndTeardownIsExhaustive) {
  ServiceContainer app(ServiceScope::Application, "app");
  bool quiet_disposed = false;
  app.register_service(make_registration<Clock>(
      "a", ServiceScope::Application, clock_factory,
      [](Clock *) { throw std::runtime_error("boom"); }));
  app.register_service(make_registration<Clock>(
      "b", ServiceScope::Application, clock_factory,
      [&quiet_disposed](Clock *) { quiet_disposed = true; }));
  app.resolve("a");
  app.resolve("b");
  const avui::plugins::ServiceCloseReport report = app.close();
  EXPECT_FALSE(report.ok());
  ASSERT_EQ(report.failures.size(), 1U);
  EXPECT_EQ(report.failures[0].code(), "capability.service.disposal");
  EXPECT_TRUE(quiet_disposed); // teardown continued past the failure
  EXPECT_TRUE(app.closed());
  const avui::plugins::ServiceCloseReport second = app.close(); // idempotent
  EXPECT_TRUE(second.ok());
}

TEST(ServiceContainer, ClosedContainerRefusesUse) {
  ServiceContainer app(ServiceScope::Application, "app");
  app.register_service(
      make_registration<Clock>("clock", ServiceScope::Application));
  app.close();
  try {
    app.resolve("clock");
    FAIL() << "expected closed refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.closed");
  }
  try {
    app.register_service(
        make_registration<Clock>("other", ServiceScope::Application));
    FAIL() << "expected closed refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.closed");
  }
  try {
    app.create_child(ServiceScope::Command, "late");
    FAIL() << "expected closed refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.closed");
  }
}

TEST(ServiceContainer, RegistrationBoundIsVisible) {
  ServiceContainer app(ServiceScope::Application, "app", {}, {}, 2);
  EXPECT_FALSE(app.register_service(
                      make_registration<Clock>("a", ServiceScope::Application))
                   .has_value());
  EXPECT_FALSE(app.register_service(
                      make_registration<Clock>("b", ServiceScope::Application))
                   .has_value());
  try {
    app.register_service(
        make_registration<Clock>("c", ServiceScope::Application));
    FAIL() << "expected bound refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.bound");
  }
}

TEST(ServiceContainer, ResolutionDepthBoundIsEnforced) {
  ServiceContainer app(ServiceScope::Application, "app", {}, {}, 256, 2);
  ServiceRegistration one;
  one.name = "one";
  one.scope = ServiceScope::Application;
  one.factory = [](const avui::plugins::ServiceResolver &r) {
    return r.resolve("two");
  };
  ServiceRegistration two;
  two.name = "two";
  two.scope = ServiceScope::Application;
  two.factory = [](const avui::plugins::ServiceResolver &r) {
    return r.resolve("three");
  };
  app.register_service(one);
  app.register_service(two);
  app.register_service(
      make_registration<Clock>("three", ServiceScope::Application));
  try {
    app.resolve("one");
    FAIL() << "expected depth refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.depth");
  }
}

TEST(ServiceContainer, FactoryFailureIsStructured) {
  ServiceContainer app(ServiceScope::Application, "app");
  ServiceRegistration broken;
  broken.name = "broken";
  broken.scope = ServiceScope::Application;
  broken.factory = [](const avui::plugins::ServiceResolver &) {
    throw std::runtime_error("boom");
    return std::shared_ptr<void>{};
  };
  app.register_service(broken);
  try {
    app.resolve("broken");
    FAIL() << "expected construction failure";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.construction_failed");
    EXPECT_FALSE(error.retry_safe());
  }
}

TEST(ServiceContainer, TypedHelperGuaranteesDeclaredTypeAndNonNull) {
  ServiceContainer app(ServiceScope::Application, "app");
  ServiceRegistration bad;
  bad.name = "null";
  bad.scope = ServiceScope::Application;
  bad.factory = [](const avui::plugins::ServiceResolver &) {
    return std::shared_ptr<void>{};
  };
  app.register_service(bad);
  try {
    app.resolve("null");
    FAIL() << "expected null-instance refusal";
  } catch (const avui::Error &error) {
    EXPECT_EQ(error.code(), "capability.service.invalid_instance");
  }
  EXPECT_EQ(app.constructed_keys().size(), 0U);
}

TEST(ServiceContainer, ConstructionOrderIsRecordedForLeakChecks) {
  ServiceContainer app(ServiceScope::Application, "app");
  app.register_service(
      make_registration<Clock>("a", ServiceScope::Application));
  app.register_service(
      make_registration<Clock>("b", ServiceScope::Application));
  app.resolve("b");
  app.resolve("a");
  const std::vector<std::string> keys = app.constructed_keys();
  ASSERT_EQ(keys.size(), 2U);
  EXPECT_EQ(keys[0], "b");
  EXPECT_EQ(keys[1], "a");
  EXPECT_EQ(app.instance_count(), 2U);
}

} // namespace

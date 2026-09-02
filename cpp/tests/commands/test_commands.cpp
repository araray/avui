// Command system tests (§5.6.7, AVUI-CMD-001/002).
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/runtime/scheduler.hpp>

#include "../events/mock_widget.hpp"

namespace avui::commands::test {
namespace {

struct CommandsFixture : ::testing::Test {
  VirtualClock clock;
  std::uint64_t seq = 0;
  EventEmitter emitter{[this] { return ++seq; }, clock, "command-router"};
  CommandRegistry reg{emitter};
  std::vector<Event> events;
  events::test::MockWidget button{"ok", "Button", true};

  CommandsFixture() {
    reg.set_event_sink([this](const Event &e) { events.push_back(e); });
  }

  CommandContext ctx() {
    CommandContext c;
    c.target = &button;
    c.view_id = "main";
    c.scope_id = "main";
    return c;
  }
};

TEST_F(CommandsFixture, RegistrationAndLookup) {
  EXPECT_TRUE(reg.register_command("app.quit", "Quit the application"));
  EXPECT_TRUE(reg.is_registered("app.quit"));
  EXPECT_FALSE(reg.register_command("app.quit", "duplicate")); // taken
  EXPECT_FALSE(reg.register_command("noNamespace", "bad"));    // not dotted
  EXPECT_FALSE(reg.register_command("App.Quit", "bad"));       // case
  const auto *meta = reg.lookup("app.quit");
  ASSERT_NE(meta, nullptr);
  EXPECT_EQ(meta->title, "Quit the application");
  EXPECT_EQ(reg.lookup("nope.missing"), nullptr);
}

TEST_F(CommandsFixture, ArgSchemaValidation) {
  reg.register_command("table.sort", "Sort",
                       {ArgField{"column", ArgKind::String, true},
                        ArgField{"ascending", ArgKind::Boolean, false}});
  reg.add_handler(
      "table.sort", HandlerTier::Application, "", nullptr,
      [](const CommandContext &) { return CommandResult::completed(); });

  // Missing required argument.
  CommandResult r = reg.invoke("table.sort", {{"ascending", true}}, ctx());
  EXPECT_EQ(r.status, CommandStatus::Failed);
  // Wrong kind.
  r = reg.invoke("table.sort", {{"column", 3}}, ctx());
  EXPECT_EQ(r.status, CommandStatus::Failed);
  // Unknown argument.
  r = reg.invoke("table.sort", {{"column", "x"}, {"bogus", 1}}, ctx());
  EXPECT_EQ(r.status, CommandStatus::Failed);
  // Valid.
  r = reg.invoke("table.sort", {{"column", "x"}, {"ascending", false}}, ctx());
  EXPECT_EQ(r.status, CommandStatus::Completed);
  // Command with no schema rejects arguments.
  reg.register_command("app.quit", "Quit");
  reg.add_handler(
      "app.quit", HandlerTier::Application, "", nullptr,
      [](const CommandContext &) { return CommandResult::completed(); });
  r = reg.invoke("app.quit", {{"force", true}}, ctx());
  EXPECT_EQ(r.status, CommandStatus::Failed);
  r = reg.invoke("app.quit", nullptr, ctx());
  EXPECT_EQ(r.status, CommandStatus::Completed);
}

TEST_F(CommandsFixture, LocalPlanAddsAliasCapabilitiesAndRedacts) {
  ASSERT_TRUE(
      reg.register_command("process.run", "Run process",
                           {ArgField{"token", ArgKind::String, false, true}},
                           CommandExposure::local_only(), {"process.execute"}));
  ASSERT_TRUE(reg.register_alias(
      "run-networked", "process.run", nlohmann::json::object(), {}, {}, {},
      CommandExposure::local_only(), {"network.http"}));
  const CommandInvocationPlan plan =
      reg.prepare_invocation("run-networked", {{"token", "private"}});
  EXPECT_EQ(plan.effective_args.at("token"), "private");
  EXPECT_EQ(plan.redacted_args.at("token"), "[REDACTED]");
  EXPECT_EQ(plan.capabilities,
            (std::vector<std::string>{"network.http", "process.execute"}));
  EXPECT_FALSE(reg.register_command("process.bad", "Bad", {},
                                    CommandExposure::local_only(),
                                    {"Process.Execute"}));
  EXPECT_FALSE(reg.register_alias(
      "bad-capability", "process.run", nlohmann::json::object(), {}, {}, {},
      CommandExposure::local_only(), {"network.http", "network.http"}));
}

TEST_F(CommandsFixture, EnablementQueryableWithoutExecution) {
  reg.register_command("view.next", "Next view");
  int predicate_calls = 0;
  int handler_calls = 0;
  reg.add_handler(
      "view.next", HandlerTier::Application, "",
      [&predicate_calls](const CommandContext &) {
        ++predicate_calls;
        return false; // disabled
      },
      [&handler_calls](const CommandContext &) {
        ++handler_calls;
        return CommandResult::completed();
      },
      [](const CommandContext &) { return "missing capability network.http"; });

  const EnablementResult enablement = reg.query_enablement("view.next", ctx());
  EXPECT_FALSE(enablement.enabled);
  EXPECT_EQ(enablement.reason, "missing capability network.http");
  EXPECT_EQ(predicate_calls, 1);
  EXPECT_EQ(handler_calls, 0); // AVUI-CMD-002: no execution

  const CommandResult r = reg.invoke("view.next", nullptr, ctx());
  EXPECT_EQ(r.status, CommandStatus::Disabled);
  EXPECT_EQ(handler_calls, 0); // disabled handler never ran
  EXPECT_TRUE(events.empty()); // no command.invoked for a disabled command
  EXPECT_EQ(reg.query_enablement("missing.command", ctx()).reason,
            "unregistered command 'missing.command'");
}

TEST_F(CommandsFixture, DeclarativeAliasesMergeArgsAndOverrideTargetContext) {
  ASSERT_TRUE(
      reg.register_command("app.capture", "Capture",
                           {ArgField{"message", ArgKind::String, true},
                            ArgField{"count", ArgKind::Integer, false}}));
  nlohmann::json received;
  const events::Node *target = nullptr;
  reg.add_handler("app.capture", HandlerTier::WidgetLocal, "ok", nullptr,
                  [&](const CommandContext &context) {
                    received = context.args;
                    target = context.target;
                    return CommandResult::completed();
                  });
  ASSERT_TRUE(reg.register_alias(
      "capture-now", "app.capture", {{"message", "fixed"}},
      [this] { return static_cast<const events::Node *>(&button); }));
  std::string error;
  EXPECT_TRUE(reg.validate_alias("capture-now", error)) << error;
  EXPECT_TRUE(reg.is_enabled("capture-now", CommandContext{}));

  const CommandResult result =
      reg.invoke("capture-now", {{"count", 2}}, CommandContext{});
  EXPECT_EQ(result.status, CommandStatus::Completed);
  EXPECT_EQ(received, nlohmann::json({{"count", 2}, {"message", "fixed"}}));
  EXPECT_EQ(target, &button);
  ASSERT_EQ(events.size(), 2u);
  EXPECT_EQ(events[0].payload.at("command"), "capture-now");
  EXPECT_EQ(events[1].payload.at("command"), "capture-now");
  EXPECT_TRUE(reg.remove_alias("capture-now"));
  EXPECT_FALSE(reg.is_alias("capture-now"));
}

TEST_F(CommandsFixture, AliasChainsKeepOnePendingCorrelationLifecycle) {
  ASSERT_TRUE(reg.register_command("app.async", "Async"));
  reg.add_handler(
      "app.async", HandlerTier::Application, "", nullptr,
      [](const CommandContext &) { return CommandResult::pending(); });
  ASSERT_TRUE(reg.register_alias("inner", "app.async"));
  ASSERT_TRUE(reg.register_alias("outer", "inner"));
  std::string error;
  EXPECT_TRUE(reg.validate_alias("outer", error)) << error;

  const CommandResult invoked = reg.invoke("outer", nullptr, CommandContext{});
  EXPECT_EQ(invoked.status, CommandStatus::Pending);
  EXPECT_EQ(reg.pending_count(), 1u);
  ASSERT_TRUE(
      reg.complete(invoked.correlation_id, CommandResult::completed("done")));
  EXPECT_EQ(reg.pending_count(), 0u);
  ASSERT_EQ(events.size(), 2u);
  EXPECT_EQ(events[0].type, "command.invoked");
  EXPECT_EQ(events[1].type, "command.completed");
  EXPECT_EQ(events[0].payload.at("command"), "outer");
  EXPECT_EQ(events[1].payload.at("command"), "outer");
}

TEST_F(CommandsFixture, AliasValidationRejectsCyclesAndArgumentMismatch) {
  ASSERT_TRUE(reg.register_command(
      "app.count", "Count", {ArgField{"count", ArgKind::Integer, true}}));
  ASSERT_TRUE(reg.register_alias("bad-args", "app.count", {{"count", "many"}}));
  std::string error;
  EXPECT_FALSE(reg.validate_alias("bad-args", error));
  EXPECT_NE(error.find("expected integer"), std::string::npos);

  ASSERT_TRUE(reg.register_alias("cycle-a", "cycle-b"));
  ASSERT_TRUE(reg.register_alias("cycle-b", "cycle-a"));
  EXPECT_FALSE(reg.validate_alias("cycle-a", error));
  EXPECT_NE(error.find("cycle"), std::string::npos);
}

TEST_F(CommandsFixture, HandlerPrecedenceApplicationViewWidget) {
  reg.register_command("overlay.dismiss", "Dismiss");
  std::vector<std::string> fired;
  reg.add_handler("overlay.dismiss", HandlerTier::WidgetLocal, "ok", nullptr,
                  [&fired](const CommandContext &) {
                    fired.push_back("widget");
                    return CommandResult::completed();
                  });
  reg.add_handler("overlay.dismiss", HandlerTier::Application, "", nullptr,
                  [&fired](const CommandContext &) {
                    fired.push_back("app");
                    return CommandResult::completed();
                  });
  reg.add_handler("overlay.dismiss", HandlerTier::ViewScope, "main", nullptr,
                  [&fired](const CommandContext &) {
                    fired.push_back("view");
                    return CommandResult::completed();
                  });

  // Application-global wins over view/scope and widget-local (§5.6.7).
  reg.invoke("overlay.dismiss", nullptr, ctx());
  EXPECT_EQ(fired, (std::vector<std::string>{"app"}));
}

TEST_F(CommandsFixture, HandlerPrecedenceFallsToNextWhenDisabled) {
  reg.register_command("overlay.dismiss", "Dismiss");
  std::vector<std::string> fired;
  reg.add_handler(
      "overlay.dismiss", HandlerTier::Application, "",
      [](const CommandContext &) { return false; }, // disabled
      [&fired](const CommandContext &) {
        fired.push_back("app");
        return CommandResult::completed();
      });
  reg.add_handler("overlay.dismiss", HandlerTier::ViewScope, "main", nullptr,
                  [&fired](const CommandContext &) {
                    fired.push_back("view");
                    return CommandResult::completed();
                  });
  reg.invoke("overlay.dismiss", nullptr, ctx());
  EXPECT_EQ(fired, (std::vector<std::string>{"view"}));

  // A disabled global handler explains unavailability even when a later
  // view-scoped handler does not match.
  CommandContext other = ctx();
  other.view_id = "settings";
  other.scope_id = "settings";
  EnablementResult enablement = reg.query_enablement("overlay.dismiss", other);
  EXPECT_FALSE(enablement.enabled);
  EXPECT_EQ(enablement.reason, "command unavailable");

  ASSERT_TRUE(reg.register_command("view.only", "View only"));
  reg.add_handler(
      "view.only", HandlerTier::ViewScope, "main", nullptr,
      [](const CommandContext &) { return CommandResult::completed(); });
  enablement = reg.query_enablement("view.only", other);
  EXPECT_FALSE(enablement.enabled);
  EXPECT_EQ(enablement.reason, "wrong focus scope");
}

TEST_F(CommandsFixture, CorrelationIdsPropagateToEvents) {
  reg.register_command("app.quit", "Quit");
  reg.add_handler("app.quit", HandlerTier::Application, "", nullptr,
                  [](const CommandContext &) {
                    return CommandResult::completed({{"bye", true}});
                  });
  CommandContext c = ctx();
  c.trace_id = "tr-from-key-event";
  const CommandResult r = reg.invoke("app.quit", nullptr, std::move(c));
  EXPECT_EQ(r.status, CommandStatus::Completed);
  EXPECT_EQ(r.correlation_id, "tr-from-key-event");

  // command.invoked + command.completed, both carrying the trace ID.
  ASSERT_EQ(events.size(), 2u);
  EXPECT_EQ(events[0].type, "command.invoked");
  EXPECT_EQ(events[1].type, "command.completed");
  for (const Event &e : events) {
    EXPECT_EQ(e.trace_id, "tr-from-key-event");
    EXPECT_EQ(e.payload["correlation"], "tr-from-key-event");
    EXPECT_EQ(e.payload["command"], "app.quit");
  }
  EXPECT_EQ(events[1].payload["result"]["bye"], true);
}

TEST_F(CommandsFixture, SensitiveArgumentsAreRedactedOnlyInRecords) {
  ASSERT_TRUE(reg.register_command(
      "text.insert", "Insert text",
      {ArgField{"text", ArgKind::String, true, true},
       ArgField{"source", ArgKind::String, false, false}}));
  nlohmann::json handler_args;
  reg.add_handler("text.insert", HandlerTier::Application, "", nullptr,
                  [&](const CommandContext &context) {
                    handler_args = context.args;
                    return CommandResult::completed();
                  });

  EXPECT_EQ(reg.invoke("text.insert",
                       {{"text", "correct horse battery staple"},
                        {"source", "keyboard"}},
                       ctx())
                .status,
            CommandStatus::Completed);
  EXPECT_EQ(handler_args["text"], "correct horse battery staple");
  ASSERT_GE(events.size(), 2u);
  EXPECT_EQ(events[0].type, "command.invoked");
  EXPECT_EQ(events[0].payload["args"]["text"], "[REDACTED]");
  EXPECT_EQ(events[0].payload["args"]["source"], "keyboard");
  EXPECT_EQ(events[0].serialize().find("correct horse"), std::string::npos);
}

TEST_F(CommandsFixture, LifecycleObserversCanSubscribeAndDetach) {
  reg.register_command("app.quit", "Quit");
  reg.add_handler(
      "app.quit", HandlerTier::Application, "", nullptr,
      [](const CommandContext &) { return CommandResult::completed(); });

  std::vector<std::string> observed;
  const std::uint64_t observer =
      reg.add_observer([&](const Event &e) { observed.push_back(e.type); });
  reg.invoke("app.quit", nullptr, ctx());
  EXPECT_EQ(observed,
            (std::vector<std::string>{"command.invoked", "command.completed"}));

  EXPECT_TRUE(reg.remove_observer(observer));
  EXPECT_FALSE(reg.remove_observer(observer));
  observed.clear();
  reg.invoke("app.quit", nullptr, ctx());
  EXPECT_TRUE(observed.empty());
}

TEST_F(CommandsFixture, EventSinkCanDetachItselfSafely) {
  reg.register_command("app.quit", "Quit");
  reg.add_handler(
      "app.quit", HandlerTier::Application, "", nullptr,
      [](const CommandContext &) { return CommandResult::completed(); });
  int calls = 0;
  reg.set_event_sink([&](const Event &) {
    reg.set_event_sink({});
    ++calls;
  });

  EXPECT_EQ(reg.invoke("app.quit", nullptr, ctx()).status,
            CommandStatus::Completed);
  EXPECT_EQ(calls, 1);
}

TEST_F(CommandsFixture, LifecycleObserverDeliveryUsesAStableSnapshot) {
  reg.register_command("app.quit", "Quit");
  reg.add_handler(
      "app.quit", HandlerTier::Application, "", nullptr,
      [](const CommandContext &) { return CommandResult::completed(); });

  EXPECT_THROW(reg.add_observer({}), CommandError);
  std::vector<std::string> second_events;
  std::vector<std::string> late_events;
  std::uint64_t second = 0;
  reg.add_observer([&](const Event &event) {
    if (event.type == "command.invoked") {
      EXPECT_TRUE(reg.remove_observer(second));
      reg.add_observer(
          [&](const Event &late) { late_events.push_back(late.type); });
    }
  });
  second = reg.add_observer(
      [&](const Event &event) { second_events.push_back(event.type); });

  EXPECT_EQ(reg.invoke("app.quit", nullptr, ctx()).status,
            CommandStatus::Completed);
  EXPECT_EQ(second_events, (std::vector<std::string>{"command.invoked"}));
  EXPECT_EQ(late_events, (std::vector<std::string>{"command.completed"}));
}

TEST_F(CommandsFixture, InvocationOwnsAStableHandlerSnapshot) {
  reg.register_command("app.quit", "Quit");
  EXPECT_THROW(
      reg.add_handler("app.quit", HandlerTier::Application, "", nullptr, {}),
      CommandError);

  int calls = 0;
  const std::uint64_t handler =
      reg.add_handler("app.quit", HandlerTier::Application, "", nullptr,
                      [&](const CommandContext &) {
                        ++calls;
                        return CommandResult::completed();
                      });
  reg.add_observer([&](const Event &event) {
    if (event.type == "command.invoked") {
      EXPECT_TRUE(reg.remove_handler(handler));
    }
  });

  EXPECT_EQ(reg.invoke("app.quit", nullptr, ctx()).status,
            CommandStatus::Completed);
  EXPECT_EQ(calls, 1);
  EXPECT_EQ(reg.invoke("app.quit", nullptr, ctx()).status,
            CommandStatus::Disabled);
}

TEST_F(CommandsFixture, WidgetLocalHandlersCanDetachWithTheirWidget) {
  reg.register_command("widget.activate", "Activate widget");
  int calls = 0;
  const std::uint64_t handler =
      reg.add_handler("widget.activate", HandlerTier::WidgetLocal, "ok",
                      nullptr, [&calls](const CommandContext &) {
                        ++calls;
                        return CommandResult::completed();
                      });

  CommandContext c = ctx();
  c.target = &button;
  EXPECT_EQ(reg.invoke("widget.activate", nullptr, c).status,
            CommandStatus::Completed);
  EXPECT_EQ(calls, 1);

  EXPECT_TRUE(reg.remove_handler(handler));
  EXPECT_FALSE(reg.remove_handler(handler));
  EXPECT_EQ(reg.invoke("widget.activate", nullptr, c).status,
            CommandStatus::Disabled);
  EXPECT_EQ(calls, 1);
}

TEST_F(CommandsFixture, AsyncHandlerCompletionAndCancellation) {
  reg.register_command("provider.refresh", "Refresh");
  reg.add_handler("provider.refresh", HandlerTier::Application, "", nullptr,
                  [](const CommandContext &) {
                    return CommandResult::pending(); // async
                  });
  const CommandResult r = reg.invoke("provider.refresh", nullptr, ctx());
  EXPECT_EQ(r.status, CommandStatus::Pending);
  EXPECT_EQ(reg.pending_count(), 1u);
  EXPECT_EQ(events.back().type, "command.invoked");
  std::vector<CommandResult> observed;
  EXPECT_TRUE(
      reg.observe_pending(r.correlation_id, [&](const CommandResult &result) {
        observed.push_back(result);
      }));
  EXPECT_FALSE(
      reg.observe_pending(r.correlation_id, [](const CommandResult &) {}));

  // Async completion by correlation ID.
  EXPECT_TRUE(
      reg.complete(r.correlation_id, CommandResult::completed({{"rows", 3}})));
  EXPECT_EQ(reg.pending_count(), 0u);
  EXPECT_EQ(events.back().type, "command.completed");
  EXPECT_EQ(events.back().payload["result"]["rows"], 3);
  ASSERT_EQ(observed.size(), 1u);
  EXPECT_EQ(observed[0].status, CommandStatus::Completed);
  EXPECT_EQ(observed[0].correlation_id, r.correlation_id);
  EXPECT_EQ(observed[0].value, nlohmann::json({{"rows", 3}}));

  // Cancellation path.
  const CommandResult r2 = reg.invoke("provider.refresh", nullptr, ctx());
  EXPECT_TRUE(
      reg.observe_pending(r2.correlation_id, [&](const CommandResult &result) {
        observed.push_back(result);
      }));
  EXPECT_TRUE(reg.cancel(r2.correlation_id, "user aborted"));
  EXPECT_EQ(events.back().type, "command.cancelled");
  EXPECT_EQ(events.back().payload["reason"], "user aborted");
  ASSERT_EQ(observed.size(), 2u);
  EXPECT_EQ(observed[1].status, CommandStatus::Cancelled);
  EXPECT_EQ(observed[1].error, "user aborted");

  EXPECT_FALSE(reg.complete("cmd-bogus", CommandResult::completed()));
}

TEST_F(CommandsFixture, AgentExposureIsExplicitTypedAndAdmissionSafe) {
  ASSERT_TRUE(
      reg.register_command("app.search", "Search",
                           {ArgField{"query", ArgKind::String, true, true},
                            ArgField{"limit", ArgKind::Integer, false}},
                           CommandExposure::safe()));
  ASSERT_TRUE(reg.register_alias("search-now", "app.search", {{"limit", 5}}, {},
                                 "Search now", "",
                                 CommandExposure::provider("search-provider")));

  const AgentInvocationPlan safe = reg.prepare_agent_invocation(
      "app.search", {{"query", "private"}, {"limit", 2}});
  EXPECT_EQ(safe.exposure.kind, CommandExposureKind::Safe);
  EXPECT_EQ(safe.effective_args,
            (nlohmann::json{{"query", "private"}, {"limit", 2}}));
  EXPECT_EQ(safe.redacted_args,
            (nlohmann::json{{"query", "[REDACTED]"}, {"limit", 2}}));

  const AgentInvocationPlan provider =
      reg.prepare_agent_invocation("search-now", {{"query", "private"}});
  EXPECT_EQ(provider.exposure.kind, CommandExposureKind::Provider);
  EXPECT_EQ(provider.exposure.provider_id, "search-provider");
  EXPECT_EQ(provider.effective_args,
            (nlohmann::json{{"query", "private"}, {"limit", 5}}));
  EXPECT_EQ(provider.redacted_args,
            (nlohmann::json{{"query", "[REDACTED]"}, {"limit", 5}}));

  ASSERT_TRUE(reg.register_command("app.local", "Local"));
  EXPECT_THROW(reg.prepare_agent_invocation("app.local", nullptr),
               CommandError);
  EXPECT_TRUE(reg.set_agent_exposure("app.local", CommandExposure::safe()));
  EXPECT_NO_THROW(reg.prepare_agent_invocation("app.local", nullptr));
  EXPECT_FALSE(
      reg.set_agent_exposure("missing.command", CommandExposure::safe()));
  EXPECT_THROW(reg.prepare_agent_invocation("app.search", {{"query", 7}}),
               CommandError);
}

TEST_F(CommandsFixture, UnknownCommandAndHandlerExceptions) {
  EXPECT_EQ(reg.invoke("nope.missing", nullptr, ctx()).status,
            CommandStatus::Unknown);

  reg.register_command("app.crash", "Boom");
  reg.add_handler("app.crash", HandlerTier::Application, "", nullptr,
                  [](const CommandContext &) -> CommandResult {
                    throw std::runtime_error("handler blew up");
                  });
  const CommandResult r = reg.invoke("app.crash", nullptr, ctx());
  EXPECT_EQ(r.status, CommandStatus::Failed); // never propagates
  EXPECT_EQ(events.back().type, "command.failed");
  EXPECT_EQ(events.back().payload["error"], "handler blew up");
}

} // namespace
} // namespace avui::commands::test

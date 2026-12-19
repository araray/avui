#include <avui/commands/commands.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/models.hpp>
#include <avui/data/providers.hpp>
#include <avui/events/router.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/selection.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>
#include <avui/widgets/tree_view.hpp>

namespace {

avui::control::ControlEnvelope
envelope(std::string method, std::string target,
         nlohmann::json arguments = nlohmann::json::object(),
         std::string id = "request-1",
         std::optional<std::uint32_t> timeout_ms = std::nullopt,
         std::optional<std::string> session_id = std::nullopt,
         std::optional<std::string> capability_token = std::nullopt,
         std::optional<std::string> cancellation_token = std::nullopt,
         std::optional<std::string> idempotency_key = std::nullopt) {
  if (arguments.is_null()) {
    arguments = nlohmann::json::object();
  }
  nlohmann::json document = {
      {"envelope", "avui.control/v1"},     {"id", id},
      {"method", std::move(method)},       {"target", std::move(target)},
      {"arguments", std::move(arguments)}, {"traceId", "trace-" + id}};
  if (timeout_ms) {
    document["timeoutMs"] = *timeout_ms;
  }
  if (session_id) {
    document["sessionId"] = *session_id;
  }
  if (capability_token) {
    document["capabilityToken"] = *capability_token;
  }
  if (cancellation_token) {
    document["cancellationToken"] = *cancellation_token;
  }
  if (idempotency_key) {
    document["idempotencyKey"] = *idempotency_key;
  }
  return avui::control::ControlEnvelope::from_json(document);
}

avui::WidgetConfig widget_config(std::string id, std::string type_name) {
  avui::WidgetConfig result;
  result.id = std::move(id);
  result.type_name = std::move(type_name);
  return result;
}

avui::control::AuditLogOptions audit_options() {
  avui::control::AuditLogOptions options;
  options.timestamp_factory = [] { return "2026-09-01T10:14:03.512Z"; };
  return options;
}

class ControlDispatcherFixture : public ::testing::Test {
protected:
  ControlDispatcherFixture()
      : application("demo", clock), providers(application), models(application),
        bindings(application,
                 avui::data::BindingContext{&providers, &models, nullptr}),
        emitter([this] { return ++event_sequence; }, clock, "control-test"),
        commands(emitter), focus(emitter), router(emitter, commands),
        audit(audit_options()),
        approvals("avui://app/demo", application.scheduler(), emitter, {}, {},
                  &audit),
        sessions("avui://app/demo", application.scheduler(), emitter, {},
                 &approvals, {}, avui::control::kMaximumControlSessions,
                 &audit) {
    application.views().add("main");
    application.views().add("metrics");
    avui::WidgetTree::Config config;
    config.queue = &application.queue();
    config.focus = &focus;
    config.router = &router;
    config.address_prefix = "avui://app/demo/view/main/widget/";
    tree = std::make_unique<avui::WidgetTree>(config);
    auto root = std::make_unique<avui::Widget>(widget_config("root", "Stack"));
    root->set_focusable(true);
    auto child =
        std::make_unique<avui::Widget>(widget_config("child", "Label"));
    child->set_focusable(true);
    avui::PropertyDeclaration<std::string> text_declaration;
    text_declaration.initial = "ready";
    text_declaration.normalize = [](const std::string &value) {
      return "[" + value + "]";
    };
    child_text = std::make_unique<avui::Property<std::string>>(
        &child->properties(), "text", std::move(text_declaration));
    root->add_child(std::move(child));
    tree->mount_root(std::move(root));
    router.set_focus_manager(&focus);
    application.queue().drain(4096);
    resolver = std::make_shared<avui::control::RuntimeControlObjectResolver>(
        application, *tree, "main",
        avui::control::RuntimeControlObjectSources{
            &providers, &models, &bindings, &commands, nullptr, nullptr,
            &approvals, &sessions, &diagnostics, &snapshots, nullptr});
    dispatcher = std::make_unique<avui::control::ControlDispatcher>(
        application.queue(), application.scheduler(), resolver, &sessions,
        &approvals, &audit);
  }

  void TearDown() override {
    dispatcher->close();
    for (const std::string &identifier : bindings.binding_ids()) {
      bindings.remove(identifier);
    }
    providers.shutdown();
    sessions.close();
    approvals.close();
    audit.close();
    child_text.reset();
    tree.reset();
    application.queue().drain(4096);
  }

  avui::VirtualClock clock;
  avui::Application application;
  avui::data::ProviderManager providers;
  avui::data::ModelRegistry models;
  avui::data::BindingEngine bindings;
  std::uint64_t event_sequence = 0;
  avui::EventEmitter emitter;
  avui::commands::CommandRegistry commands;
  avui::focus::FocusManager focus;
  avui::events::Router router;
  avui::control::AuditLog audit;
  avui::control::ApprovalRegistry approvals;
  avui::control::SessionRegistry sessions;
  std::unique_ptr<avui::WidgetTree> tree;
  std::unique_ptr<avui::Property<std::string>> child_text;
  std::vector<std::string> diagnostics;
  std::vector<avui::control::RuntimeSnapshotRecord> snapshots;
  std::shared_ptr<avui::control::RuntimeControlObjectResolver> resolver;
  std::unique_ptr<avui::control::ControlDispatcher> dispatcher;
};

TEST_F(ControlDispatcherFixture, ResolvesApprovalLifecycleWithoutArguments) {
  avui::control::ApprovalRequest request;
  request.identifier = "apr-1";
  request.capability = "filesystem.write";
  request.operation = "command.invoke";
  request.target = "avui://app/demo/command/files.write";
  request.arguments = {{"content", "[redacted]"}};
  request.origin = {avui::control::ApprovalOriginKind::External, "agent", "",
                    ""};
  request.risk = avui::control::ApprovalRisk::High;
  request.trace_id = "trace-apr-1";
  request.consequences = "Writes a file.";
  approvals.create(std::move(request));

  const auto report = resolver->inspect("avui://app/demo/approval/apr-1");
  ASSERT_TRUE(report.has_value());
  EXPECT_EQ(report->summary, "approval apr-1 [REQUESTED; risk high]");
  EXPECT_EQ(report->summary.find("content"), std::string::npos);
  const auto app = resolver->inspect("avui://app/demo");
  ASSERT_TRUE(app.has_value());
  EXPECT_NE(std::find(app->child_addresses.begin(), app->child_addresses.end(),
                      "avui://app/demo/approval/apr-1"),
            app->child_addresses.end());
  const auto state = resolver->get("avui://app/demo/approval/apr-1");
  ASSERT_TRUE(state.has_value());
  EXPECT_EQ(state->state,
            (nlohmann::json{{"status", "REQUESTED"},
                            {"createdMs", 0},
                            {"updatedMs", 0},
                            {"verdict", nullptr},
                              {"scope", nullptr},
                              {"via", nullptr},
                              {"rememberedPolicyId", nullptr},
                              {"request",
                             {{"capability", "filesystem.write"},
                              {"operation", "command.invoke"},
                              {"target", "avui://app/demo/command/files.write"},
                              {"arguments", {{"content", "[redacted]"}}},
                              {"origin",
                               {{"kind", "external"},
                                {"name", "agent"},
                                {"version", ""},
                                {"transport", ""},
                                {"adapter", "host"},
                                {"origin", "local"}}},
                              {"risk", "high"},
                              {"traceId", "trace-apr-1"},
                              {"consequences", "Writes a file."},
                              {"previewRef", ""},
                              {"dataLeaving", false},
                              {"timeoutMs", 60'000},
                              {"timeoutDefault", "deny"},
                              {"sessionId", ""}}}}));
}

TEST_F(ControlDispatcherFixture, ResolvesLiveSessionWithoutBearerToken) {
  sessions.connect("ses-1", avui::control::SessionAdapter::Mcp,
                   {"orchestrator", "0.4", "stdio", "same-user"},
                   "trace-session-connect");
  const auto report = resolver->inspect("avui://app/demo/session/ses-1");
  ASSERT_TRUE(report.has_value());
  EXPECT_EQ(report->summary,
            "mcp session ses-1 [CONNECTING; 0 grants; client orchestrator]");
  EXPECT_EQ(report->summary.find("capt_"), std::string::npos);
  const auto app = resolver->inspect("avui://app/demo");
  ASSERT_TRUE(app.has_value());
  EXPECT_NE(std::find(app->child_addresses.begin(), app->child_addresses.end(),
                      "avui://app/demo/session/ses-1"),
            app->child_addresses.end());
}

TEST_F(ControlDispatcherFixture,
       CommandInvokeUsesTypedRouterAndRejectsLocalExposure) {
  using namespace avui::commands;
  using namespace avui::control;
  ASSERT_TRUE(commands.register_command(
      "app.greet", "Greet",
      {ArgField{"name", ArgKind::String, true},
       ArgField{"secret", ArgKind::String, false, true}},
      CommandExposure::safe()));
  std::size_t calls = 0;
  commands.add_handler(
      "app.greet", HandlerTier::Application, "", {},
      [&calls](const CommandContext &context) {
        ++calls;
        EXPECT_EQ(context.view_id, "main");
        EXPECT_EQ(context.trace_id, "trace-command-greet");
        EXPECT_EQ(context.args.at("secret"), "hidden");
        return CommandResult::completed(
            {{"message",
              "hello " + context.args.at("name").get<std::string>()}});
      });

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/app.greet",
               {{"name", "Ada"}, {"secret", "hidden"}}, "command-greet",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].ok());
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{{"status", "completed"},
                            {"correlationId", "trace-command-greet"},
                            {"value", {{"message", "hello Ada"}}},
                            {"diagnostic", nullptr}}));
  EXPECT_EQ(calls, 1u);
  const auto records = audit.records();
  const auto invoked = std::find_if(
      records.begin(), records.end(), [](const AuditRecord &record) {
        return record.trace_id == "trace-command-greet" &&
               record.event == "operation.invoke";
      });
  ASSERT_NE(invoked, records.end());
  EXPECT_NE(std::find(invoked->redaction_fields.begin(),
                      invoked->redaction_fields.end(), "arguments.secret"),
            invoked->redaction_fields.end());

  ASSERT_TRUE(commands.register_command("app.local", "Local"));
  EXPECT_THROW(dispatcher->submit(envelope("command.invoke",
                                           "avui://app/demo/command/app.local",
                                           {}, "command-local", std::nullopt,
                                           "internal", "internal"),
                                  [](ControlOutcome) {}),
               ControlEnvelopeError);
}

TEST_F(ControlDispatcherFixture,
       CommandInvokeDeduplicatesPendingAndCompletedRetriesAndCancels) {
  using namespace avui::commands;
  using namespace avui::control;
  ASSERT_TRUE(commands.register_command(
      "app.slow", "Slow", {ArgField{"value", ArgKind::Integer, true}},
      CommandExposure::safe()));
  std::size_t calls = 0;
  commands.add_handler("app.slow", HandlerTier::Application, "", {},
                       [&calls](const CommandContext &) {
                         ++calls;
                         return CommandResult::pending();
                       });
  std::vector<ControlOutcome> first;
  std::vector<ControlOutcome> second;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/app.slow",
               {{"value", 7}}, "slow-first", std::nullopt, "internal",
               "internal", "cancel-slow", "retry-slow"),
      [&first](ControlOutcome outcome) {
        first.push_back(std::move(outcome));
      }));
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/app.slow",
               {{"value", 7}}, "slow-second", std::nullopt, "internal",
               "internal", std::nullopt, "retry-slow"),
      [&second](ControlOutcome outcome) {
        second.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  EXPECT_EQ(calls, 1u);
  EXPECT_TRUE(first.empty());
  EXPECT_TRUE(second.empty());
  ASSERT_TRUE(commands.complete("trace-slow-first",
                                CommandResult::completed({{"done", true}})));
  application.queue().drain(4096);
  ASSERT_EQ(first.size(), 1u);
  ASSERT_EQ(second.size(), 1u);
  EXPECT_EQ(first[0].result->at("value"), nlohmann::json({{"done", true}}));
  EXPECT_EQ(second[0].result->at("correlationId"), "trace-slow-first");

  std::vector<ControlOutcome> cached;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/app.slow",
               {{"value", 7}}, "slow-third", std::nullopt, "internal",
               "internal", std::nullopt, "retry-slow"),
      [&cached](ControlOutcome outcome) {
        cached.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(cached.size(), 1u);
  EXPECT_EQ(calls, 1u);

  std::vector<ControlOutcome> conflict;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/app.slow",
               {{"value", 8}}, "slow-conflict", std::nullopt, "internal",
               "internal", std::nullopt, "retry-slow"),
      [&conflict](ControlOutcome outcome) {
        conflict.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(conflict.size(), 1u);
  ASSERT_TRUE(conflict[0].error.has_value());
  EXPECT_EQ(conflict[0].error->code, ControlErrorCode::ValidationFailed);

  std::vector<ControlOutcome> cancelled;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/app.slow",
               {{"value", 9}}, "slow-cancel", std::nullopt, "internal",
               "internal", "cancel-now"),
      [&cancelled](ControlOutcome outcome) {
        cancelled.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(dispatcher->cancel("cancel-now"));
  application.queue().drain(4096);
  ASSERT_EQ(cancelled.size(), 1u);
  ASSERT_TRUE(cancelled[0].error.has_value());
  EXPECT_EQ(cancelled[0].error->code, ControlErrorCode::OperationCancelled);
  EXPECT_EQ(commands.pending_count(), 0u);

  std::vector<ControlOutcome> timed_out;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/app.slow",
               {{"value", 10}}, "slow-timeout", 1000, "internal", "internal",
               "timeout-command"),
      [&timed_out](ControlOutcome outcome) {
        timed_out.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  clock.advance_ms(1000);
  application.scheduler().run_due();
  application.queue().drain(4096);
  ASSERT_EQ(timed_out.size(), 1u);
  ASSERT_TRUE(timed_out[0].error.has_value());
  EXPECT_EQ(timed_out[0].error->code, ControlErrorCode::OperationTimeout);
  EXPECT_EQ(commands.pending_count(), 0u);
  EXPECT_EQ(dispatcher->counters().command_timed_out, 1u);

  std::vector<ControlOutcome> closed;
  ASSERT_TRUE(dispatcher->submit(envelope("command.invoke",
                                          "avui://app/demo/command/app.slow",
                                          {{"value", 11}}, "slow-close",
                                          std::nullopt, "internal", "internal"),
                                 [&closed](ControlOutcome outcome) {
                                   closed.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  dispatcher->close();
  ASSERT_EQ(closed.size(), 1u);
  ASSERT_TRUE(closed[0].error.has_value());
  EXPECT_EQ(closed[0].error->code, ControlErrorCode::OperationCancelled);
  EXPECT_EQ(commands.pending_count(), 0u);
  const auto closed_records = audit.records();
  EXPECT_NE(std::find_if(closed_records.begin(), closed_records.end(),
                         [](const AuditRecord &record) {
                           return record.trace_id == "trace-slow-close" &&
                                  record.event == "operation.result" &&
                                  record.error_code == "operation.cancelled";
                         }),
            closed_records.end());
}

TEST_F(ControlDispatcherFixture,
       ProviderCommandRequiresConsentAndRechecksExposureBeforeExecution) {
  using namespace avui::commands;
  using namespace avui::control;
  avui::data::ProviderConfig provider_config;
  provider_config.id = "feed";
  providers.add(std::make_unique<avui::data::StaticProvider>(
      std::move(provider_config), nlohmann::json{{"value", 1}}));
  ASSERT_TRUE(commands.register_command(
      "entry.append", "Append",
      {ArgField{"secret", ArgKind::String, true, true}},
      CommandExposure::provider("feed")));
  std::size_t calls = 0;
  commands.add_handler("entry.append", HandlerTier::Application, "", {},
                       [&calls](const CommandContext &) {
                         ++calls;
                         return CommandResult::completed({{"appended", true}});
                       });
  sessions.connect("agent-command", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-agent-command");
  sessions.authenticate("agent-command", "trace-auth-agent-command");
  const std::string token = sessions
                                .activate("agent-command", {"2026-07-28"}, {},
                                          "trace-active-agent-command")
                                .token.value;

  std::vector<ControlOutcome> changed;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/entry.append",
               {{"secret", "private"}}, "provider-command-changed",
               std::nullopt, "agent-command", token),
      [&changed](ControlOutcome outcome) {
        changed.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(changed.size(), 1u);
  ASSERT_TRUE(changed[0].error.has_value());
  EXPECT_EQ(changed[0].error->code, ControlErrorCode::ConsentRequired);
  const auto first_approval = approvals.find("control-1");
  ASSERT_TRUE(first_approval.has_value());
  EXPECT_EQ(first_approval->request.capability, "provider.exec");
  EXPECT_EQ(first_approval->request.arguments.at("secret"), "[REDACTED]");
  ASSERT_TRUE(commands.set_agent_exposure("entry.append",
                                          CommandExposure::local_only()));
  approvals.present("control-1");
  approvals.decide_operator("control-1", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  application.queue().drain(4096);
  ASSERT_EQ(changed.size(), 2u);
  ASSERT_TRUE(changed.back().error.has_value());
  EXPECT_EQ(changed.back().error->code, ControlErrorCode::ValidationFailed);
  EXPECT_EQ(calls, 0u);

  ASSERT_TRUE(commands.set_agent_exposure("entry.append",
                                          CommandExposure::provider("feed")));
  std::vector<ControlOutcome> allowed;
  ASSERT_TRUE(dispatcher->submit(
      envelope("command.invoke", "avui://app/demo/command/entry.append",
               {{"secret", "private"}}, "provider-command-allowed",
               std::nullopt, "agent-command", token),
      [&allowed](ControlOutcome outcome) {
        allowed.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  approvals.present("control-2");
  approvals.decide_operator("control-2", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  application.queue().drain(4096);
  ASSERT_EQ(allowed.size(), 2u);
  EXPECT_TRUE(allowed.back().ok());
  EXPECT_EQ(calls, 1u);
}

TEST_F(ControlDispatcherFixture,
       InputInjectRoutesNormalizedEventsAndRejectsPartialScopeEscape) {
  using namespace avui::control;
  avui::Widget *root = tree->find("root");
  avui::Widget *child = tree->find("child");
  ASSERT_NE(root, nullptr);
  ASSERT_NE(child, nullptr);
  focus.push_scope({"main", root}, "input-test-scope");
  ASSERT_TRUE(focus.request_focus(*child, "input-test"));
  std::vector<avui::Event> journal;
  router.set_journal(
      [&journal](const avui::Event &event) { journal.push_back(event); });

  const nlohmann::json batch = {
      {"events",
       {{{"type", "input.key.pressed"},
         {"payload", {{"key", "Enter"}, {"text", nullptr}, {"repeat", false}}},
         {"modifiers", nlohmann::json::array()}},
        {{"type", "input.text"},
         {"payload", {{"text", "é"}}},
         {"modifiers", nlohmann::json::array()}},
        {{"type", "input.paste"},
         {"payload", {{"text", "ok"}, {"size", 2}, {"truncated", false}}},
         {"modifiers", nlohmann::json::array()}},
        {{"type", "input.mouse.pressed"},
         {"payload",
          {{"x", 0},
           {"y", 0},
           {"button", "left"},
           {"delta_x", 0},
           {"delta_y", 0},
           {"capture", false}}},
         {"modifiers", nlohmann::json::array()}},
        {{"type", "input.mouse.moved"},
         {"payload",
          {{"x", 1},
           {"y", 1},
           {"button", "left"},
           {"delta_x", 0},
           {"delta_y", 0},
           {"capture", false}}},
         {"modifiers", nlohmann::json::array()}},
        {{"type", "input.mouse.released"},
         {"payload",
          {{"x", 1},
           {"y", 1},
           {"button", "left"},
           {"delta_x", 0},
           {"delta_y", 0},
           {"capture", false}}},
         {"modifiers", nlohmann::json::array()}},
        {{"type", "input.mouse.wheel"},
         {"payload",
          {{"x", 1},
           {"y", 1},
           {"button", "none"},
           {"delta_x", 0},
           {"delta_y", -1},
           {"capture", false}}},
         {"modifiers", nlohmann::json::array()}}}}};
  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("input.inject", "avui://app/demo/view/main", batch,
               "input-batch", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].result.has_value());
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{{"eventsDelivered", 7},
                            {"target", "avui://app/demo/view/main"}}));
  EXPECT_GE(journal.size(), 7u);
  EXPECT_TRUE(
      std::all_of(journal.begin(), journal.end(), [](const avui::Event &event) {
        return event.trace_id == "trace-input-batch";
      }));
  const auto audit_records = audit.records();
  EXPECT_TRUE(std::any_of(audit_records.begin(), audit_records.end(),
                          [](const AuditRecord &record) {
                            return record.trace_id == "trace-input-batch" &&
                                   record.event == "input.inject";
                          }));

  const std::size_t before = journal.size();
  const nlohmann::json escaped = {{"events",
                                   {{{"type", "input.text"},
                                     {"payload", {{"text", "x"}}},
                                     {"modifiers", nlohmann::json::array()}},
                                    {{"type", "input.mouse.pressed"},
                                     {"payload",
                                      {{"x", 0},
                                       {"y", 0},
                                       {"button", "left"},
                                       {"delta_x", 0},
                                       {"delta_y", 0},
                                       {"capture", false}}},
                                     {"modifiers", nlohmann::json::array()}}}}};
  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(envelope("input.inject", child->address(),
                                          escaped, "input-escaped",
                                          std::nullopt, "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code, ControlErrorCode::ValidationFailed);
  EXPECT_EQ(journal.size(), before);

  const std::size_t depth = application.queue().depth(avui::Lane::Internal);
  EXPECT_THROW(
      dispatcher->submit(
          envelope("input.inject", child->address(),
                   {{"events",
                     {{{"type", "input.text"},
                       {"payload", {{"text", "ab"}}},
                       {"modifiers", nlohmann::json::array()}}}}},
                   "input-invalid", std::nullopt, "internal", "internal"),
          [](ControlOutcome) {}),
      ControlEnvelopeError);
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth);
}

TEST_F(ControlDispatcherFixture,
       InputInjectRequiresConsentAndRechecksExactWidgetScope) {
  using namespace avui::control;
  avui::Widget *root = tree->find("root");
  avui::Widget *child = tree->find("child");
  ASSERT_NE(root, nullptr);
  ASSERT_NE(child, nullptr);
  focus.push_scope({"main", root}, "input-consent-scope");
  ASSERT_TRUE(focus.request_focus(*child, "input-consent"));
  std::vector<avui::Event> journal;
  router.set_journal(
      [&journal](const avui::Event &event) { journal.push_back(event); });
  sessions.connect("agent-input", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-agent-input");
  sessions.authenticate("agent-input", "trace-auth-agent-input");
  const std::string token = sessions
                                .activate("agent-input", {"2026-07-28"}, {},
                                          "trace-active-agent-input")
                                .token.value;
  const nlohmann::json arguments = {
      {"events",
       {{{"type", "input.text"},
         {"payload", {{"text", "z"}}},
         {"modifiers", nlohmann::json::array()}}}}};

  std::vector<ControlOutcome> changed;
  ASSERT_TRUE(dispatcher->submit(envelope("input.inject", child->address(),
                                          arguments, "input-changed",
                                          std::nullopt, "agent-input", token),
                                 [&changed](ControlOutcome outcome) {
                                   changed.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_EQ(changed.size(), 1u);
  ASSERT_TRUE(changed[0].error.has_value());
  EXPECT_EQ(changed[0].error->code, ControlErrorCode::ConsentRequired);
  const auto input_approval = approvals.find("control-1");
  ASSERT_TRUE(input_approval.has_value());
  EXPECT_EQ(
      input_approval->request.arguments.at("events").at(0).at("payload").at(
          "text"),
      "[REDACTED]");
  ASSERT_TRUE(focus.request_focus(*root, "input-focus-changed"));
  approvals.present("control-1");
  approvals.decide_operator("control-1", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  application.queue().drain(4096);
  ASSERT_EQ(changed.size(), 2u);
  ASSERT_TRUE(changed.back().error.has_value());
  EXPECT_EQ(changed.back().error->code, ControlErrorCode::ValidationFailed);
  EXPECT_TRUE(std::none_of(journal.begin(), journal.end(),
                           [](const avui::Event &event) {
                             return event.source == "control:input";
                           }));

  ASSERT_TRUE(focus.request_focus(*child, "input-focus-restored"));
  std::vector<ControlOutcome> allowed;
  ASSERT_TRUE(dispatcher->submit(envelope("input.inject", child->address(),
                                          arguments, "input-allowed",
                                          std::nullopt, "agent-input", token),
                                 [&allowed](ControlOutcome outcome) {
                                   allowed.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  approvals.present("control-2");
  approvals.decide_operator("control-2", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  application.queue().drain(4096);
  ASSERT_EQ(allowed.size(), 2u);
  EXPECT_TRUE(allowed.back().ok());
  ASSERT_FALSE(journal.empty());
  EXPECT_EQ(journal.back().source, "control:input");
  EXPECT_EQ(journal.back().trace_id, "trace-input-allowed");
}

TEST_F(ControlDispatcherFixture, ResolvesLiveHierarchy) {
  const auto app = resolver->inspect("avui://app/demo");
  ASSERT_TRUE(app.has_value());
  EXPECT_EQ(app->to_json(),
            (nlohmann::json{
                {"class", "app"},
                {"id", "demo"},
                {"summary", "application demo [CREATED]"},
                {"childAddresses",
                 {"avui://app/demo/semantree/main", "avui://app/demo/view/main",
                  "avui://app/demo/view/metrics"}}}));

  const auto view = resolver->inspect("avui://app/demo/view/main");
  ASSERT_TRUE(view.has_value());
  EXPECT_EQ(
      view->child_addresses,
      (std::vector<std::string>{"avui://app/demo/view/main/widget/root"}));
  const auto root = resolver->inspect("avui://app/demo/view/main/widget/root");
  ASSERT_TRUE(root.has_value());
  EXPECT_EQ(
      root->child_addresses,
      (std::vector<std::string>{"avui://app/demo/view/main/widget/child"}));
  EXPECT_FALSE(resolver->inspect("avui://app/other").has_value());
  const auto semantic = resolver->inspect("avui://app/demo/semantree/main");
  ASSERT_TRUE(semantic.has_value());
  EXPECT_EQ(semantic->summary, "semantic tree main [2 nodes]");
  EXPECT_EQ(
      semantic->child_addresses,
      (std::vector<std::string>{"avui://app/demo/view/main/widget/root"}));
  EXPECT_FALSE(
      resolver->inspect("avui://app/demo/semantree/metrics").has_value());
}

TEST_F(ControlDispatcherFixture, ResolvesOverlayAndDiagnosticLiveness) {
  auto overlay =
      std::make_unique<avui::Widget>(widget_config("palette", "Dialog"));
  overlay->add_child(
      std::make_unique<avui::Widget>(widget_config("choice", "Label")));
  tree->mount_overlay_root(std::move(overlay));
  diagnostics.push_back("provider payload was excluded");
  snapshots.push_back({"snap-1", 42, 1});
  application.queue().drain(4096);

  const auto app = resolver->inspect("avui://app/demo");
  ASSERT_TRUE(app.has_value());
  EXPECT_NE(std::find(app->child_addresses.begin(), app->child_addresses.end(),
                      "avui://app/demo/overlay/palette"),
            app->child_addresses.end());
  EXPECT_NE(std::find(app->child_addresses.begin(), app->child_addresses.end(),
                      "avui://app/demo/diagnostic/d1"),
            app->child_addresses.end());
  EXPECT_NE(std::find(app->child_addresses.begin(), app->child_addresses.end(),
                      "avui://app/demo/snapshot/snap-1"),
            app->child_addresses.end());

  const auto view = resolver->inspect("avui://app/demo/view/main");
  ASSERT_TRUE(view.has_value());
  EXPECT_EQ(
      view->child_addresses,
      (std::vector<std::string>{"avui://app/demo/view/main/widget/root"}));
  EXPECT_EQ(
      resolver->list("avui://app/demo/view/main"),
      (std::vector<std::string>{"avui://app/demo/view/main/widget/root",
                                "avui://app/demo/view/main/widget/child"}));

  const auto report = resolver->inspect("avui://app/demo/overlay/palette");
  ASSERT_TRUE(report.has_value());
  EXPECT_EQ(
      report->to_json(),
      (nlohmann::json{{"class", "overlay"},
                      {"id", "palette"},
                      {"summary", "overlay palette [mounted]"},
                      {"childAddresses",
                       {"avui://app/demo/overlay/palette/widget/palette"}}}));
  EXPECT_EQ(resolver->list("avui://app/demo/overlay/palette"),
            (std::vector<std::string>{
                "avui://app/demo/overlay/palette/widget/palette",
                "avui://app/demo/overlay/palette/widget/choice"}));
  const auto choice =
      resolver->inspect("avui://app/demo/overlay/palette/widget/choice");
  ASSERT_TRUE(choice.has_value());
  EXPECT_EQ(choice->object_class, "widget");
  const auto diagnostic = resolver->inspect("avui://app/demo/diagnostic/d1");
  ASSERT_TRUE(diagnostic.has_value());
  EXPECT_EQ(diagnostic->summary, "diagnostic d1 [recorded]");
  EXPECT_EQ(diagnostic->summary.find("payload"), std::string::npos);
  EXPECT_FALSE(resolver->inspect("avui://app/demo/diagnostic/d01").has_value());
  const auto diagnostic_state = resolver->get("avui://app/demo/diagnostic/d1");
  ASSERT_TRUE(diagnostic_state.has_value());
  EXPECT_EQ(diagnostic_state->state,
            (nlohmann::json{{"message", "provider payload was excluded"}}));
  const auto snapshot = resolver->inspect("avui://app/demo/snapshot/snap-1");
  ASSERT_TRUE(snapshot.has_value());
  EXPECT_EQ(snapshot->summary, "snapshot snap-1 [created 42; 1 sections]");
  EXPECT_EQ(resolver->list("avui://app/demo/snapshot/snap-1"),
            (std::vector<std::string>{}));
}

TEST_F(ControlDispatcherFixture, InspectionRunsOnlyThroughCentralQueue) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(
      dispatcher->submit(envelope("inspect", "avui://app/demo"),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  EXPECT_TRUE(outcomes.empty());
  EXPECT_EQ(application.queue().drain(4096), 1u);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].ok());
  EXPECT_EQ(outcomes[0].result->at("class"), "app");
  EXPECT_EQ(dispatcher->counters().completed, 1u);
}

TEST_F(ControlDispatcherFixture, ListIsDeterministicAndPaginated) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(
      dispatcher->submit(envelope("list", "avui://app/demo", {{"pageSize", 1}}),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{{"addresses", {"avui://app/demo/semantree/main"}},
                            {"cursor", "1"}}));

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("list", "avui://app/demo", {{"pageSize", 1}, {"cursor", "1"}}),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{{"addresses", {"avui://app/demo/view/main"}},
                            {"cursor", "2"}}));
}

TEST_F(ControlDispatcherFixture,
       ExternalSessionRechecksStateAndFiltersReadMembership) {
  sessions.connect("external", avui::control::SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("external", "trace-auth");
  sessions.activate("external", {"2026-07-28"}, {}, "trace-active");

  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("list", "avui://app/demo", {{"pageSize", 100}}, "external-list",
               std::nullopt, "external"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{
                {"addresses",
                 {"avui://app/demo/session/external",
                  "avui://app/demo/view/main", "avui://app/demo/view/metrics"}},
                {"cursor", nullptr}}));

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("inspect", "avui://app/demo/view/main/widget/root", {},
               "external-denied", std::nullopt, "external"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::CapabilityDenied);

  sessions.grant("external", {avui::control::GrantId::StateRead,
                              "avui://app/demo/view/main/widget/*"});
  outcomes.clear();
  ASSERT_TRUE(
      dispatcher->submit(envelope("inspect", "avui://app/demo/view/main", {},
                                  "external-view", std::nullopt, "external"),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(outcomes[0].result->at("childAddresses"),
            nlohmann::json::array({"avui://app/demo/view/main/widget/root"}));

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("inspect", "avui://app/demo", {}, "paused-before-execute",
               std::nullopt, "external"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  sessions.pause("external", "trace-pause", "operator");
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::SessionNotActive);
}

TEST_F(ControlDispatcherFixture,
       GetRequiresLiveScopedTokenAndReturnsTypedObjectState) {
  sessions.connect("reader", avui::control::SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("reader", "trace-auth");
  const auto activation = sessions.activate(
      "reader", {"2026-07-28"},
      {{avui::control::GrantId::TreeRead, "avui://app/demo/semantree/main"},
       {avui::control::GrantId::StateRead,
        "avui://app/demo/view/main/widget/*"}},
      "trace-active", 1'000);

  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/semantree/main", {}, "get-tree",
               std::nullopt, "reader", activation.token.value),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("class"), "semantree");
  EXPECT_EQ(outcomes.back().result->at("state").at("$schema"),
            "avui.semantic/v1");
  EXPECT_EQ(outcomes.back().result->at("state").at("nodeCount"), 2);
  std::vector<avui::control::AuditRecord> audit_chain;
  for (const auto &record : audit.records()) {
    if (record.trace_id == "trace-get-tree") {
      audit_chain.push_back(record);
    }
  }
  ASSERT_EQ(audit_chain.size(), 3u);
  EXPECT_EQ(audit_chain[0].event, "operation.invoke");
  EXPECT_EQ(audit_chain[1].event, "capability.check");
  EXPECT_EQ(audit_chain[2].event, "operation.result");
  ASSERT_TRUE(audit_chain[1].capability_check.has_value());
  EXPECT_EQ(audit_chain[1].capability_check->grant, "tree.read");
  EXPECT_EQ(audit_chain[1].capability_check->result, "granted");
  EXPECT_LT(audit_chain[0].sequence, audit_chain[1].sequence);
  EXPECT_LT(audit_chain[1].sequence, audit_chain[2].sequence);
  EXPECT_NE(std::find(audit_chain[0].redaction_fields.begin(),
                      audit_chain[0].redaction_fields.end(), "capabilityToken"),
            audit_chain[0].redaction_fields.end());
  nlohmann::json audit_json = nlohmann::json::array();
  for (const auto &record : audit_chain) {
    audit_json.push_back(record.to_json());
  }
  EXPECT_EQ(audit_json.dump().find(activation.token.value), std::string::npos);

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {}, "get-widget",
               std::nullopt, "reader", activation.token.value),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("class"), "widget");
  EXPECT_EQ(outcomes.back().result->at("state").at("id"), "root");

  outcomes.clear();
  const std::size_t depth_before_denial =
      application.queue().depth(avui::Lane::Internal);
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {}, "bad-token",
               std::nullopt, "reader", "capt_invalid_bearer"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal),
            depth_before_denial);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code,
            avui::control::ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(outcomes.back().error->context->at("authorization"),
            "token-invalid");
  std::vector<avui::control::AuditRecord> denied_audit;
  for (const auto &record : audit.records()) {
    if (record.trace_id == "trace-bad-token") {
      denied_audit.push_back(record);
    }
  }
  ASSERT_EQ(denied_audit.size(), 3u);
  EXPECT_EQ(denied_audit[0].event, "operation.invoke");
  EXPECT_EQ(denied_audit[1].event, "capability.check");
  EXPECT_EQ(denied_audit[1].status, "denied");
  EXPECT_EQ(denied_audit[2].event, "operation.result");
  EXPECT_EQ(denied_audit[2].error_code, "capability.denied");

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/semantree/main", {}, "internal-get",
               std::nullopt, "internal", "internal"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_TRUE(outcomes.back().ok());

  outcomes.clear();
  ASSERT_TRUE(
      dispatcher->submit(envelope("get", "avui://app/demo/semantree/main", {},
                                  "expired-before-execute", std::nullopt,
                                  "reader", activation.token.value),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  clock.advance_ms(1'000);
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code,
            avui::control::ControlErrorCode::CapabilityDenied);
  EXPECT_TRUE(outcomes.back().error->retryable);
  EXPECT_EQ(outcomes.back().error->context->at("authorization"),
            "token-expired");
  std::vector<avui::control::AuditRecord> expired_audit;
  for (const auto &record : audit.records()) {
    if (record.trace_id == "trace-expired-before-execute") {
      expired_audit.push_back(record);
    }
  }
  ASSERT_EQ(expired_audit.size(), 4u);
  EXPECT_EQ(expired_audit[0].event, "operation.invoke");
  EXPECT_EQ(expired_audit[1].event, "capability.check");
  EXPECT_EQ(expired_audit[1].status, "granted");
  EXPECT_EQ(expired_audit[2].event, "capability.check");
  EXPECT_EQ(expired_audit[2].status, "denied");
  EXPECT_EQ(expired_audit[3].event, "operation.result");
}

TEST_F(ControlDispatcherFixture,
       FocusSetTargetsWidgetOrSelectedViewAndReportsPriorFocus) {
  using namespace avui::control;
  avui::Widget *root = tree->find("root");
  avui::Widget *child = tree->find("child");
  ASSERT_NE(root, nullptr);
  ASSERT_NE(child, nullptr);
  focus.push_scope({"main", root}, "test-focus-scope");
  EXPECT_EQ(focus.focused(), root);

  EXPECT_THROW(dispatcher->submit(
                   envelope("focus.set", child->address(),
                            {{"unexpected", true}}, "focus-unknown-argument",
                            std::nullopt, "internal", "internal"),
                   [](ControlOutcome) {}),
               ControlEnvelopeError);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(envelope("focus.set", child->address(), {},
                                          "focus-child", std::nullopt,
                                          "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"focusedAddress", child->address()},
                            {"priorFocus", root->address()}}));
  EXPECT_EQ(focus.focused(), child);

  ASSERT_TRUE(dispatcher->submit(
      envelope("focus.set", "avui://app/demo/view/main", {}, "focus-view",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"focusedAddress", root->address()},
                            {"priorFocus", child->address()}}));
  EXPECT_EQ(focus.focused(), root);

  ASSERT_TRUE(dispatcher->submit(
      envelope("focus.set", "avui://app/demo/view/metrics", {},
               "focus-inactive-view", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::ValidationFailed);
  EXPECT_EQ(focus.focused(), root);
}

TEST_F(ControlDispatcherFixture,
       FocusSetRequiresScopedWriteGrantAndRechecksAtExecution) {
  using namespace avui::control;
  avui::Widget *root = tree->find("root");
  avui::Widget *child = tree->find("child");
  ASSERT_NE(root, nullptr);
  ASSERT_NE(child, nullptr);
  focus.push_scope({"main", root}, "test-focus-scope");
  sessions.connect("denied-focus", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-denied-focus");
  sessions.authenticate("denied-focus", "trace-auth-denied-focus");
  const std::string denied_token =
      sessions
          .activate("denied-focus", {"2026-07-28"}, {},
                    "trace-active-denied-focus")
          .token.value;
  sessions.connect("focus-writer", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-focus-writer");
  sessions.authenticate("focus-writer", "trace-auth-focus-writer");
  const std::string writer_token =
      sessions
          .activate("focus-writer", {"2026-07-28"},
                    {{GrantId::PropertyWrite, child->address()}},
                    "trace-active-focus-writer")
          .token.value;

  std::vector<ControlOutcome> denied;
  const std::size_t depth_before =
      application.queue().depth(avui::Lane::Internal);
  ASSERT_TRUE(dispatcher->submit(envelope("focus.set", child->address(), {},
                                          "focus-denied", std::nullopt,
                                          "denied-focus", denied_token),
                                 [&denied](ControlOutcome outcome) {
                                   denied.push_back(std::move(outcome));
                                 }));
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth_before);
  ASSERT_EQ(denied.size(), 1u);
  ASSERT_TRUE(denied[0].error.has_value());
  EXPECT_EQ(denied[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(focus.focused(), root);

  std::vector<ControlOutcome> revoked;
  ASSERT_TRUE(dispatcher->submit(envelope("focus.set", child->address(), {},
                                          "focus-revoked", std::nullopt,
                                          "focus-writer", writer_token),
                                 [&revoked](ControlOutcome outcome) {
                                   revoked.push_back(std::move(outcome));
                                 }));
  ASSERT_TRUE(sessions.revoke("focus-writer", GrantId::PropertyWrite));
  application.queue().drain(4096);
  ASSERT_EQ(revoked.size(), 1u);
  ASSERT_TRUE(revoked[0].error.has_value());
  EXPECT_EQ(revoked[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(focus.focused(), root);

  sessions.grant("focus-writer", {GrantId::PropertyWrite, child->address()});
  std::vector<ControlOutcome> granted;
  ASSERT_TRUE(dispatcher->submit(envelope("focus.set", child->address(), {},
                                          "focus-granted", std::nullopt,
                                          "focus-writer", writer_token),
                                 [&granted](ControlOutcome outcome) {
                                   granted.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_EQ(granted.size(), 1u);
  EXPECT_TRUE(granted[0].ok());
  EXPECT_EQ(focus.focused(), child);
}

TEST_F(ControlDispatcherFixture, SelectionApplyReplacesEveryWidgetShape) {
  using namespace avui::control;
  auto overlay_owner = std::make_unique<avui::widgets::TextView>(
      widget_config("overlay-selection", "TextView"));
  overlay_owner->set_selectable(true);
  overlay_owner->set_text("overlay");
  const auto overlay_line = overlay_owner->buffer().line(0).id;
  overlay_owner->set_selection({overlay_line, 0}, {overlay_line, 1});
  auto *overlay = static_cast<avui::widgets::TextView *>(
      &tree->mount_overlay_root(std::move(overlay_owner)));

  avui::data::KeyedListModel list_model("selection-items", "id");
  list_model.replace_all({{{"id", "a"}}, {{"id", "b"}}, {{"id", "c"}}});
  auto list_owner = std::make_unique<avui::widgets::ListView>(
      widget_config("selection-list", "ListView"), list_model);
  list_owner->set_selection_mode(avui::widgets::ListSelectionMode::Multi);
  auto *list = static_cast<avui::widgets::ListView *>(
      &tree->mount_root(std::move(list_owner)));

  avui::data::TableModel table_model(
      "selection-rows", "id",
      {{"id", "string", "fixed(3)", true, true},
       {"name", "string", "fixed(8)", true, true}},
      100);
  ASSERT_TRUE(table_model
                  .apply_merge({{{"id", "a"}, {"name", "alpha"}},
                                {{"id", "b"}, {"name", "beta"}}},
                               avui::data::MergePolicy::Replace)
                  .ok());
  auto table_owner = std::make_unique<avui::widgets::Table>(
      widget_config("selection-table", "Table"), table_model);
  table_owner->set_selection_mode(avui::widgets::TableSelectionMode::Cell);
  auto *table = static_cast<avui::widgets::Table *>(
      &tree->mount_root(std::move(table_owner)));

  avui::data::TreeModel tree_model("selection-tree-model", "id");
  std::string tree_error;
  ASSERT_TRUE(tree_model.add_node({{"id", "a"}, {"label", "alpha"}}, nullptr,
                                  tree_error));
  ASSERT_TRUE(tree_model.add_node({{"id", "c"}, {"label", "gamma"}}, nullptr,
                                  tree_error));
  auto tree_owner = std::make_unique<avui::widgets::TreeView>(
      widget_config("selection-tree", "TreeView"), tree_model);
  auto *tree_view = static_cast<avui::widgets::TreeView *>(
      &tree->mount_root(std::move(tree_owner)));

  auto input_owner = std::make_unique<avui::widgets::TextInput>(
      widget_config("selection-input", "TextInput"));
  input_owner->set_value("A\xF0\x9F\x91\x8D"
                         "B");
  auto *input = static_cast<avui::widgets::TextInput *>(
      &tree->mount_root(std::move(input_owner)));

  auto area_owner = std::make_unique<avui::widgets::TextArea>(
      widget_config("selection-area", "TextArea"));
  area_owner->set_selectable(true);
  area_owner->set_text("first\nsecond");
  auto *area = static_cast<avui::widgets::TextArea *>(
      &tree->mount_root(std::move(area_owner)));

  auto text_owner = std::make_unique<avui::widgets::TextView>(
      widget_config("selection-text", "TextView"));
  text_owner->set_selectable(true);
  text_owner->set_text("zero\none");
  auto *text = static_cast<avui::widgets::TextView *>(
      &tree->mount_root(std::move(text_owner)));

  application.queue().drain(4096);

  EXPECT_THROW(
      dispatcher->submit(
          envelope("selection.apply", list->address(),
                   {{"ranges", nlohmann::json::array()}, {"unexpected", true}},
                   "selection-bad-shape", std::nullopt, "internal", "internal"),
          [](ControlOutcome) {}),
      ControlEnvelopeError);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", list->address(),
               {{"ranges", {{{"key", "c"}}, {{"key", "a"}}}}}, "selection-list",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"ranges", {{{"key", "a"}}, {{"key", "c"}}}},
                            {"memberCount", 1}}));

  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", "avui://app/demo/view/main",
               {{"ranges", {{{"key", "b"}}}}}, "selection-view", std::nullopt,
               "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(list->selection().keys(), std::vector<nlohmann::json>({"b"}));
  EXPECT_TRUE(overlay->has_selection());

  ASSERT_TRUE(dispatcher->submit(envelope("selection.apply", list->address(),
                                          {{"ranges", {{{"key", "missing"}}}}},
                                          "selection-invalid", std::nullopt,
                                          "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::ValidationFailed);
  EXPECT_EQ(list->selection().keys(), std::vector<nlohmann::json>({"b"}));

  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", table->address(),
               {{"ranges", {{{"row", "b"}, {"column", "name"}}}}},
               "selection-table", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("ranges"),
            nlohmann::json::array({{{"row", "b"}, {"column", "name"}}}));

  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", tree_view->address(),
               {{"ranges", {{{"key", "c"}}}}}, "selection-tree", std::nullopt,
               "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(tree_view->selection().keys(), std::vector<nlohmann::json>({"c"}));

  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", input->address(),
               {{"ranges", {{{"start", 1}, {"end", 2}}}}}, "selection-input",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("ranges"),
            nlohmann::json::array({{{"start", 1}, {"end", 2}}}));

  const auto area_first = area->buffer().line(0).id;
  const auto area_second = area->buffer().line(1).id;
  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", area->address(),
               {{"ranges",
                 {{{"start", {{"lineId", area_first}, {"grapheme", 1}}},
                   {"end", {{"lineId", area_second}, {"grapheme", 2}}}}}}},
               "selection-area", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(area->selection().first,
            (avui::widgets::TextLocation{area_first, 1}));
  EXPECT_EQ(area->selection().second,
            (avui::widgets::TextLocation{area_second, 2}));

  const auto text_first = text->buffer().line(0).id;
  const auto text_second = text->buffer().line(1).id;
  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", text->address(),
               {{"ranges",
                 {{{"start", {{"lineId", text_first}, {"grapheme", 1}}},
                   {"end", {{"lineId", text_second}, {"grapheme", 2}}}}}}},
               "selection-text", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(text->selection().first,
            (avui::widgets::TextLocation{text_first, 1}));
  EXPECT_EQ(text->selection().second,
            (avui::widgets::TextLocation{text_second, 2}));

  std::vector<std::unique_ptr<avui::Widget>> detached;
  for (const char *identifier :
       {"overlay-selection", "selection-list", "selection-table",
        "selection-tree", "selection-input", "selection-area",
        "selection-text"}) {
    detached.push_back(tree->unmount(identifier));
  }
  application.queue().drain(4096);
  detached.clear();
}

TEST_F(ControlDispatcherFixture,
       SelectionApplyIsolatesHeterogeneousNamedSetMembers) {
  using namespace avui::control;
  avui::tags::TagIndex local_tags;
  avui::WidgetTree::Config config;
  config.queue = &application.queue();
  config.tag_index = &local_tags;
  config.address_prefix = "avui://app/demo/view/main/widget/";
  avui::WidgetTree local_tree(config);

  avui::data::KeyedListModel first_model("named-first-model", "id");
  first_model.replace_all({{{"id", "a"}}, {{"id", "b"}}});
  auto first_owner = std::make_unique<avui::widgets::ListView>(
      widget_config("named-first", "ListView"), first_model);
  first_owner->set_selection_mode(avui::widgets::ListSelectionMode::Multi);
  auto *first = static_cast<avui::widgets::ListView *>(
      &local_tree.mount_root(std::move(first_owner)));

  avui::data::KeyedListModel second_model("named-second-model", "id");
  second_model.replace_all({{{"id", "b"}}, {{"id", "c"}}});
  auto second_owner = std::make_unique<avui::widgets::ListView>(
      widget_config("named-second", "ListView"), second_model);
  second_owner->set_selection_mode(avui::widgets::ListSelectionMode::Multi);
  auto *second = static_cast<avui::widgets::ListView *>(
      &local_tree.mount_root(std::move(second_owner)));

  auto text_owner = std::make_unique<avui::widgets::TextView>(
      widget_config("named-text", "TextView"));
  text_owner->set_selectable(true);
  text_owner->set_text("named");
  auto *text = static_cast<avui::widgets::TextView *>(
      &local_tree.mount_root(std::move(text_owner)));
  for (avui::Widget *widget :
       std::vector<avui::Widget *>{first, second, text}) {
    widget->assign_tag("selection-batch", avui::tags::Provenance::Code);
  }
  application.queue().drain(4096);

  avui::tags::SelectionManager local_selections(
      application, local_tags, [](const avui::tags::TaggableNode &node) {
        return std::string(static_cast<const avui::Widget &>(node).address());
      });
  auto &named = local_selections.freeze("selection-set", "selection-batch");
  auto local_resolver =
      std::make_shared<avui::control::RuntimeControlObjectResolver>(
          application, local_tree, "main",
          avui::control::RuntimeControlObjectSources{
              nullptr, nullptr, nullptr, nullptr, &local_tags,
              &local_selections, &approvals, &sessions, &diagnostics,
              &snapshots, nullptr});
  avui::control::ControlDispatcher local_dispatcher(
      application.queue(), application.scheduler(), local_resolver, &sessions,
      &approvals, &audit);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(local_dispatcher.submit(
      envelope("selection.apply", named.address(),
               {{"ranges", {{{"key", "b"}}}}}, "selection-named", std::nullopt,
               "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("memberCount"), 2);
  EXPECT_EQ(first->selection().keys(), std::vector<nlohmann::json>({"b"}));
  EXPECT_EQ(second->selection().keys(), std::vector<nlohmann::json>({"b"}));

  ASSERT_TRUE(local_dispatcher.submit(
      envelope("selection.apply", named.address(),
               {{"ranges", {{{"key", "missing"}}}}}, "selection-named-invalid",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::ValidationFailed);
  EXPECT_EQ(first->selection().keys(), std::vector<nlohmann::json>({"b"}));

  ASSERT_TRUE(local_dispatcher.submit(
      envelope("selection.apply", named.address(),
               {{"ranges", nlohmann::json::array()}}, "selection-named-clear",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("memberCount"), 3);
  EXPECT_TRUE(first->selection().empty());
  EXPECT_TRUE(second->selection().empty());

  local_dispatcher.close();
  std::vector<std::unique_ptr<avui::Widget>> detached;
  for (const char *identifier : {"named-first", "named-second", "named-text"}) {
    detached.push_back(local_tree.unmount(identifier));
  }
  application.queue().drain(4096);
  detached.clear();
}

TEST_F(ControlDispatcherFixture,
       SelectionApplyRequiresScopedWriteGrantAndRechecksAtExecution) {
  using namespace avui::control;
  avui::data::KeyedListModel model("selection-auth-items", "id");
  model.replace_all({{{"id", "a"}}, {{"id", "b"}}});
  auto owner = std::make_unique<avui::widgets::ListView>(
      widget_config("selection-auth-list", "ListView"), model);
  owner->set_selection_mode(avui::widgets::ListSelectionMode::Multi);
  auto *list = static_cast<avui::widgets::ListView *>(
      &tree->mount_root(std::move(owner)));
  application.queue().drain(4096);
  std::map<std::string, std::string> tokens;
  for (const auto &entry :
       std::vector<std::pair<std::string, std::vector<CapabilityGrant>>>{
           {"denied-selection", {}},
           {"selection-writer",
            {{GrantId::PropertyWrite, std::string(list->address())}}}}) {
    sessions.connect(entry.first, SessionAdapter::Mcp,
                     {"agent", "1", "stdio", "same-user"},
                     "trace-connect-" + entry.first);
    sessions.authenticate(entry.first, "trace-auth-" + entry.first);
    tokens.emplace(entry.first,
                   sessions
                       .activate(entry.first, {"2026-07-28"}, entry.second,
                                 "trace-active-" + entry.first)
                       .token.value);
  }

  std::vector<ControlOutcome> denied;
  const auto depth_before = application.queue().depth(avui::Lane::Internal);
  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", list->address(),
               {{"ranges", {{{"key", "a"}}}}}, "selection-denied", std::nullopt,
               "denied-selection", tokens["denied-selection"]),
      [&denied](ControlOutcome outcome) {
        denied.push_back(std::move(outcome));
      }));
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth_before);
  ASSERT_EQ(denied.size(), 1u);
  ASSERT_TRUE(denied[0].error.has_value());
  EXPECT_EQ(denied[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_TRUE(list->selection().empty());

  std::vector<ControlOutcome> revoked;
  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", list->address(),
               {{"ranges", {{{"key", "a"}}}}}, "selection-revoked",
               std::nullopt, "selection-writer", tokens["selection-writer"]),
      [&revoked](ControlOutcome outcome) {
        revoked.push_back(std::move(outcome));
      }));
  ASSERT_TRUE(sessions.revoke("selection-writer", GrantId::PropertyWrite));
  application.queue().drain(4096);
  ASSERT_EQ(revoked.size(), 1u);
  ASSERT_TRUE(revoked[0].error.has_value());
  EXPECT_EQ(revoked[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_TRUE(list->selection().empty());

  sessions.grant("selection-writer",
                 {GrantId::PropertyWrite, std::string(list->address())});
  std::vector<ControlOutcome> granted;
  ASSERT_TRUE(dispatcher->submit(
      envelope("selection.apply", list->address(),
               {{"ranges", {{{"key", "b"}}}}}, "selection-granted",
               std::nullopt, "selection-writer", tokens["selection-writer"]),
      [&granted](ControlOutcome outcome) {
        granted.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(granted.size(), 1u);
  EXPECT_TRUE(granted[0].ok());
  EXPECT_EQ(list->selection().keys(), std::vector<nlohmann::json>({"b"}));

  auto detached = tree->unmount("selection-auth-list");
  application.queue().drain(4096);
  detached.reset();
}

TEST_F(ControlDispatcherFixture,
       ScrollToAppliesOffsetsAndStableAnchorsAcrossViewSurfaces) {
  using namespace avui::control;
  auto overlay_owner = std::make_unique<avui::widgets::TextView>(
      widget_config("overlay-log", "TextView"));
  overlay_owner->set_text("overlay-zero\noverlay-one\noverlay-two");
  auto *overlay = static_cast<avui::widgets::TextView *>(
      &tree->mount_overlay_root(std::move(overlay_owner)));
  auto text_owner = std::make_unique<avui::widgets::TextView>(
      widget_config("log", "TextView"));
  text_owner->set_wrap(avui::widgets::TextWrap::None);
  text_owner->set_text("zero\none\ntwo\nthree");
  auto *text = static_cast<avui::widgets::TextView *>(
      &tree->mount_root(std::move(text_owner)));
  avui::data::KeyedListModel model("items", "id");
  model.replace_all({{{"id", "a"}}, {{"id", "b"}}, {{"id", "c"}}});
  auto list_owner = std::make_unique<avui::widgets::ListView>(
      widget_config("items", "ListView"), model);
  auto *list = static_cast<avui::widgets::ListView *>(
      &tree->mount_root(std::move(list_owner)));
  avui::data::TableModel table_model(
      "rows", "id",
      {{"id", "string", "fixed(3)", true, true},
       {"name", "string", "fixed(8)", true, true}},
      100);
  ASSERT_TRUE(table_model
                  .apply_merge({{{"id", "a"}, {"name", "alpha"}},
                                {{"id", "b"}, {"name", "beta"}},
                                {{"id", "c"}, {"name", "gamma"}}},
                               avui::data::MergePolicy::Replace)
                  .ok());
  auto table_owner = std::make_unique<avui::widgets::Table>(
      widget_config("rows", "Table"), table_model);
  auto *table = static_cast<avui::widgets::Table *>(
      &tree->mount_root(std::move(table_owner)));
  avui::data::TreeModel tree_model("nodes", "id");
  std::string tree_error;
  ASSERT_TRUE(tree_model.add_node({{"id", "a"}, {"label", "alpha"}}, nullptr,
                                  tree_error));
  ASSERT_TRUE(tree_model.add_node({{"id", "b"}, {"label", "beta"}}, nullptr,
                                  tree_error));
  ASSERT_TRUE(tree_model.add_node({{"id", "c"}, {"label", "gamma"}}, nullptr,
                                  tree_error));
  auto tree_owner = std::make_unique<avui::widgets::TreeView>(
      widget_config("nodes", "TreeView"), tree_model);
  auto *tree_view = static_cast<avui::widgets::TreeView *>(
      &tree->mount_root(std::move(tree_owner)));
  application.queue().drain(4096);

  EXPECT_THROW(
      dispatcher->submit(envelope("scroll.to", text->address(),
                                  {{"offset", {{"row", 1}}}, {"anchor", "a"}},
                                  "scroll-conflicting", std::nullopt,
                                  "internal", "internal"),
                         [](ControlOutcome) {}),
      ControlEnvelopeError);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", "avui://app/demo/view/main",
               {{"offset", {{"row", 2}, {"column", 4}}}}, "scroll-view",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("offset"),
            (nlohmann::json{{"row", 2}, {"column", 4}}));
  EXPECT_EQ(outcomes.back().result->at("anchor"), text->scroll_anchor());
  EXPECT_EQ(overlay->scroll_line(), 0u);

  auto scroll_owner = std::make_unique<avui::widgets::ScrollView>(
      widget_config("plain-scroll", "ScrollView"));
  auto *plain_scroll = static_cast<avui::widgets::ScrollView *>(
      &tree->mount_root(std::move(scroll_owner)));
  application.queue().drain(4096);
  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", plain_scroll->address(),
               {{"offset", {{"row", 8}, {"column", 5}}}}, "scroll-plain",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"offset", {{"row", 0}, {"column", 0}}},
                            {"anchor", nullptr}}));

  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", list->address(), {{"anchor", "c"}},
               "scroll-list-anchor", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"offset", {{"row", 2}, {"column", 0}}},
                            {"anchor", "c"}}));

  ASSERT_TRUE(dispatcher->submit(envelope("scroll.to", list->address(),
                                          {{"anchor", "missing"}},
                                          "scroll-list-missing-anchor",
                                          std::nullopt, "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::ValidationFailed);
  EXPECT_EQ(list->scroll_row(), 2u);

  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", table->address(), {{"anchor", "b"}, {"column", 3}},
               "scroll-table-anchor", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"offset", {{"row", 1}, {"column", 3}}},
                            {"anchor", "b"}}));

  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", tree_view->address(), {{"anchor", "c"}},
               "scroll-tree-anchor", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"offset", {{"row", 2}, {"column", 0}}},
                            {"anchor", "c"}}));

  const auto first_line = text->buffer().line(0).id;
  ASSERT_TRUE(dispatcher->submit(
      envelope(
          "scroll.to", text->address(),
          {{"anchor", {{"lineId", first_line}, {"wrapRow", 0}}}, {"column", 2}},
          "scroll-text-anchor", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("offset"),
            (nlohmann::json{{"row", 0}, {"column", 2}}));

  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", "avui://app/demo/view/main/widget/root",
               {{"offset", {{"row", 1}}}}, "scroll-not-scrollable",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::ValidationFailed);
  std::vector<std::unique_ptr<avui::Widget>> detached;
  for (const char *identifier :
       {"overlay-log", "log", "plain-scroll", "items", "rows", "nodes"}) {
    detached.push_back(tree->unmount(identifier));
  }
  application.queue().drain(4096);
  detached.clear();
}

TEST_F(ControlDispatcherFixture,
       ScrollToRequiresScopedWriteGrantAndRechecksAtExecution) {
  using namespace avui::control;
  auto owner = std::make_unique<avui::widgets::TextView>(
      widget_config("log", "TextView"));
  owner->set_wrap(avui::widgets::TextWrap::None);
  owner->set_text("zero\none\ntwo");
  auto *text = static_cast<avui::widgets::TextView *>(
      &tree->mount_root(std::move(owner)));
  application.queue().drain(4096);
  std::map<std::string, std::string> tokens;
  for (const auto &entry :
       std::vector<std::pair<std::string, std::vector<CapabilityGrant>>>{
           {"denied-scroll", {}},
           {"scroll-writer",
            {{GrantId::PropertyWrite, std::string(text->address())}}}}) {
    sessions.connect(entry.first, SessionAdapter::Mcp,
                     {"agent", "1", "stdio", "same-user"},
                     "trace-connect-" + entry.first);
    sessions.authenticate(entry.first, "trace-auth-" + entry.first);
    tokens.emplace(entry.first,
                   sessions
                       .activate(entry.first, {"2026-07-28"}, entry.second,
                                 "trace-active-" + entry.first)
                       .token.value);
  }

  std::vector<ControlOutcome> denied;
  const std::size_t depth_before =
      application.queue().depth(avui::Lane::Internal);
  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", text->address(), {{"offset", {{"row", 1}}}},
               "scroll-denied", std::nullopt, "denied-scroll",
               tokens.at("denied-scroll")),
      [&denied](ControlOutcome outcome) {
        denied.push_back(std::move(outcome));
      }));
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth_before);
  ASSERT_TRUE(denied[0].error.has_value());
  EXPECT_EQ(denied[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(text->scroll_line(), 0u);

  std::vector<ControlOutcome> revoked;
  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", text->address(), {{"offset", {{"row", 1}}}},
               "scroll-revoked", std::nullopt, "scroll-writer",
               tokens.at("scroll-writer")),
      [&revoked](ControlOutcome outcome) {
        revoked.push_back(std::move(outcome));
      }));
  ASSERT_TRUE(sessions.revoke("scroll-writer", GrantId::PropertyWrite));
  application.queue().drain(4096);
  ASSERT_TRUE(revoked[0].error.has_value());
  EXPECT_EQ(revoked[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(text->scroll_line(), 0u);

  sessions.grant("scroll-writer",
                 {GrantId::PropertyWrite, std::string(text->address())});
  std::vector<ControlOutcome> granted;
  ASSERT_TRUE(dispatcher->submit(
      envelope("scroll.to", text->address(), {{"offset", {{"row", 2}}}},
               "scroll-granted", std::nullopt, "scroll-writer",
               tokens.at("scroll-writer")),
      [&granted](ControlOutcome outcome) {
        granted.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(granted[0].ok());
  EXPECT_EQ(text->scroll_line(), 2u);
}

TEST_F(ControlDispatcherFixture,
       ProviderRefreshReturnsTypedRunStatusAndRejectsBadTargets) {
  using namespace avui::control;
  avui::data::ProviderConfig config;
  config.id = "feed";
  providers.add(std::make_unique<avui::data::StaticProvider>(
      std::move(config), nlohmann::json{{"value", 7}}));
  const std::string target = "avui://app/demo/provider/feed";

  EXPECT_THROW(dispatcher->submit(
                   envelope("provider.refresh", target, {{"unexpected", true}},
                            "refresh-bad-arguments", std::nullopt, "internal",
                            "internal"),
                   [](ControlOutcome) {}),
               ControlEnvelopeError);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(envelope("provider.refresh", target, {},
                                          "refresh-feed", std::nullopt,
                                          "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"runId", "refresh-feed"},
                            {"status", "accepted"},
                            {"diagnostics", {"provider 'feed' refreshed"}}}));
  ASSERT_NE(providers.lookup("feed"), nullptr);
  EXPECT_EQ(providers.lookup("feed")->counters().polls, 1u);

  ASSERT_TRUE(dispatcher->submit(
      envelope("provider.refresh", "avui://app/demo/provider/missing", {},
               "refresh-missing", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::AddressUnresolvable);
}

TEST_F(ControlDispatcherFixture,
       ProviderRefreshRequiresScopedExecGrantAndRechecksAtExecution) {
  using namespace avui::control;
  avui::data::ProviderConfig config;
  config.id = "feed";
  providers.add(std::make_unique<avui::data::StaticProvider>(
      std::move(config), nlohmann::json{{"value", 7}}));
  const std::string target = "avui://app/demo/provider/feed";
  std::map<std::string, std::string> tokens;
  for (const auto &entry :
       std::vector<std::pair<std::string, std::vector<CapabilityGrant>>>{
           {"denied-provider", {}},
           {"provider-runner", {{GrantId::ProviderExec, target}}}}) {
    sessions.connect(entry.first, SessionAdapter::Mcp,
                     {"agent", "1", "stdio", "same-user"},
                     "trace-connect-" + entry.first);
    sessions.authenticate(entry.first, "trace-auth-" + entry.first);
    tokens.emplace(entry.first,
                   sessions
                       .activate(entry.first, {"2026-07-28"}, entry.second,
                                 "trace-active-" + entry.first)
                       .token.value);
  }

  std::vector<ControlOutcome> denied;
  const std::size_t depth_before =
      application.queue().depth(avui::Lane::Internal);
  ASSERT_TRUE(dispatcher->submit(
      envelope("provider.refresh", target, {}, "refresh-denied", std::nullopt,
               "denied-provider", tokens.at("denied-provider")),
      [&denied](ControlOutcome outcome) {
        denied.push_back(std::move(outcome));
      }));
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth_before);
  ASSERT_TRUE(denied[0].error.has_value());
  EXPECT_EQ(denied[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(providers.lookup("feed")->counters().polls, 0u);

  std::vector<ControlOutcome> revoked;
  ASSERT_TRUE(dispatcher->submit(
      envelope("provider.refresh", target, {}, "refresh-revoked", std::nullopt,
               "provider-runner", tokens.at("provider-runner")),
      [&revoked](ControlOutcome outcome) {
        revoked.push_back(std::move(outcome));
      }));
  ASSERT_TRUE(sessions.revoke("provider-runner", GrantId::ProviderExec));
  application.queue().drain(4096);
  ASSERT_TRUE(revoked[0].error.has_value());
  EXPECT_EQ(revoked[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(providers.lookup("feed")->counters().polls, 0u);

  sessions.grant("provider-runner", {GrantId::ProviderExec, target});
  std::vector<ControlOutcome> granted;
  ASSERT_TRUE(dispatcher->submit(
      envelope("provider.refresh", target, {}, "refresh-granted", std::nullopt,
               "provider-runner", tokens.at("provider-runner")),
      [&granted](ControlOutcome outcome) {
        granted.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(granted[0].ok());
  EXPECT_EQ(providers.lookup("feed")->counters().polls, 1u);
}

TEST_F(ControlDispatcherFixture,
       ModelExportWritesAllAndVisibleProjectionsWithAudit) {
  using namespace avui::control;
  auto &model = static_cast<avui::data::TableModel &>(
      models.add(std::make_unique<avui::data::TableModel>(
          "jobs", "id",
          std::vector<avui::data::ColumnMeta>{
              {"id", "int", "fixed(3)", true, true},
              {"name", "string", "fixed(12)", true, true},
              {"status", "string", "fixed(10)", true, true}},
          100)));
  ASSERT_TRUE(
      model
          .apply_merge({{{"id", 1}, {"name", "compile"}, {"status", "running"}},
                        {{"id", 2}, {"name", "test"}, {"status", "done"}}},
                       avui::data::MergePolicy::Replace)
          .ok());
  auto table_owner = std::make_unique<avui::widgets::Table>(
      widget_config("jobs-table", "Table"), model);
  table_owner->set_filter("running");
  auto *table = static_cast<avui::widgets::Table *>(
      &tree->mount_root(std::move(table_owner)));
  application.queue().drain(4096);

  const std::filesystem::path directory =
      std::filesystem::temp_directory_path() /
      ("avui-control-export-test-" +
       std::to_string(
           std::chrono::steady_clock::now().time_since_epoch().count()));
  ASSERT_TRUE(std::filesystem::create_directories(directory));
  auto run_export = [&](nlohmann::json arguments,
                        std::string identifier) -> ControlOutcome {
    std::mutex mutex;
    std::condition_variable ready;
    std::optional<ControlOutcome> terminal;
    EXPECT_TRUE(dispatcher->submit(
        envelope("model.export", model.address(), std::move(arguments),
                 std::move(identifier), std::nullopt, "internal", "internal"),
        [&](ControlOutcome outcome) {
          {
            std::lock_guard<std::mutex> lock(mutex);
            terminal = std::move(outcome);
          }
          ready.notify_one();
        }));
    application.queue().drain(4096);
    std::unique_lock<std::mutex> lock(mutex);
    if (!ready.wait_for(lock, std::chrono::seconds(5),
                        [&] { return terminal.has_value(); })) {
      throw std::runtime_error("control export test timed out");
    }
    return std::move(*terminal);
  };

  const std::filesystem::path all_path = directory / "all.jsonl";
  const ControlOutcome all = run_export({{"format", "jsonl"},
                                         {"destination", all_path.string()},
                                         {"scope", "export-all"},
                                         {"force", false}},
                                        "export-all");
  ASSERT_TRUE(all.ok());
  ASSERT_TRUE(all.result.has_value());
  EXPECT_EQ(all.result->at("rowCount"), 2);
  std::ifstream all_input(all_path, std::ios::binary);
  const std::string all_payload{std::istreambuf_iterator<char>(all_input),
                                std::istreambuf_iterator<char>()};
  EXPECT_EQ(static_cast<std::size_t>(
                std::count(all_payload.begin(), all_payload.end(), '\n')),
            2u);

  const std::filesystem::path visible_path = directory / "visible.csv";
  const ControlOutcome visible =
      run_export({{"format", "csv"},
                  {"destination", visible_path.string()},
                  {"scope", "export-what-I-see"},
                  {"force", false},
                  {"presentation", table->address()}},
                 "export-visible");
  ASSERT_TRUE(visible.ok());
  ASSERT_TRUE(visible.result.has_value());
  EXPECT_EQ(visible.result->at("rowCount"), 1);
  std::ifstream visible_input(visible_path, std::ios::binary);
  const std::string visible_payload{
      std::istreambuf_iterator<char>(visible_input),
      std::istreambuf_iterator<char>()};
  EXPECT_NE(visible_payload.find("compile"), std::string::npos);
  EXPECT_EQ(visible_payload.find("test"), std::string::npos);

  const auto records = audit.records();
  const auto event = std::find_if(
      records.begin(), records.end(), [](const AuditRecord &record) {
        return record.trace_id == "trace-export-visible" &&
               record.event == "data.export";
      });
  ASSERT_NE(event, records.end());
  EXPECT_EQ(event->target, model.address());
  EXPECT_EQ(event->status, "succeeded");

  EXPECT_THROW(
      dispatcher->submit(
          envelope("model.export", model.address(),
                   {{"format", "json"},
                    {"destination", (directory / "ambiguous.json").string()},
                    {"scope", "export-what-I-see"},
                    {"force", false}},
                   "export-ambiguous", std::nullopt, "internal", "internal"),
          [](ControlOutcome) {}),
      ControlEnvelopeError);
  // Windows: the still-open export readers block directory deletion (no
  // FILE_SHARE_DELETE on ordinary streams), so they close first.
  all_input.close();
  visible_input.close();
  std::filesystem::remove_all(directory);
}

TEST_F(ControlDispatcherFixture, ModelExportWritesVisibleWindowForLazyTable) {
  using namespace avui::control;
  auto &model = static_cast<avui::widgets::LazyTableModel &>(
      models.add(std::make_unique<avui::widgets::LazyTableModel>(
          "lazy-jobs", "id",
          std::vector<avui::data::ColumnMeta>{
              {"id", "int", "cells(3)", true, true},
              {"name", "string", "cells(12)", true, true},
              {"status", "string", "cells(10)", true, true}},
          6,
          [](std::size_t row) {
            return nlohmann::json{
                {"id", row + 1},
                {"name", "job-" + std::to_string(row + 1)},
                {"status", std::string(row % 2 == 0 ? "running" : "done")}};
          },
          [](std::size_t row) { return nlohmann::json(row + 1); },
          [](const nlohmann::json &key) -> std::optional<std::size_t> {
            if (!key.is_number_integer()) {
              return std::nullopt;
            }
            const std::int64_t value = key.get<std::int64_t>();
            if (value < 1 || value > 6) {
              return std::nullopt;
            }
            return static_cast<std::size_t>(value - 1);
          })));
  auto table_owner = std::make_unique<avui::widgets::Table>(
      widget_config("lazy-jobs-table", "Table"), model);
  auto *table = static_cast<avui::widgets::Table *>(
      &tree->mount_root(std::move(table_owner)));
  application.queue().drain(4096);

  const std::filesystem::path directory =
      std::filesystem::temp_directory_path() /
      ("avui-control-lazy-export-test-" +
       std::to_string(
           std::chrono::steady_clock::now().time_since_epoch().count()));
  ASSERT_TRUE(std::filesystem::create_directories(directory));
  auto run_export = [&](nlohmann::json arguments,
                        std::string identifier) -> ControlOutcome {
    std::mutex mutex;
    std::condition_variable ready;
    std::optional<ControlOutcome> terminal;
    EXPECT_TRUE(dispatcher->submit(
        envelope("model.export", model.address(), std::move(arguments),
                 std::move(identifier), std::nullopt, "internal", "internal"),
        [&](ControlOutcome outcome) {
          {
            std::lock_guard<std::mutex> lock(mutex);
            terminal = std::move(outcome);
          }
          ready.notify_one();
        }));
    application.queue().drain(4096);
    std::unique_lock<std::mutex> lock(mutex);
    if (!ready.wait_for(lock, std::chrono::seconds(5),
                        [&] { return terminal.has_value(); })) {
      throw std::runtime_error("control lazy export test timed out");
    }
    return std::move(*terminal);
  };

  const std::filesystem::path visible_path = directory / "lazy-visible.json";
  const ControlOutcome visible =
      run_export({{"format", "json"},
                  {"destination", visible_path.string()},
                  {"scope", "export-what-I-see"},
                  {"force", false},
                  {"presentation", table->address()}},
                 "export-lazy-visible");
  ASSERT_TRUE(visible.ok());
  ASSERT_TRUE(visible.result.has_value());
  EXPECT_EQ(visible.result->at("rowCount"), 6);
  std::ifstream visible_input(visible_path, std::ios::binary);
  const std::string visible_payload{
      std::istreambuf_iterator<char>(visible_input),
      std::istreambuf_iterator<char>()};
  nlohmann::json expected = nlohmann::json::array();
  for (std::size_t row = 0; row < 6; ++row) {
    expected.push_back({{"id", row + 1},
                       {"name", "job-" + std::to_string(row + 1)},
                       {"status", std::string(row % 2 == 0 ? "running"
                                                            : "done")}});
  }
  EXPECT_EQ(nlohmann::json::parse(visible_payload), expected);
  EXPECT_GE(model.materialized_total(), 6u);

  const auto records = audit.records();
  const auto event = std::find_if(
      records.begin(), records.end(), [](const AuditRecord &record) {
        return record.trace_id == "trace-export-lazy-visible" &&
               record.event == "data.export";
      });
  ASSERT_NE(event, records.end());
  EXPECT_EQ(event->target, model.address());
  EXPECT_EQ(event->status, "succeeded");

  visible_input.close();
  std::filesystem::remove_all(directory);
}

TEST_F(ControlDispatcherFixture,
       BindingUpdateReevaluatesThroughLiveBindingAndReportsRevision) {
  using namespace avui::control;
  auto &source = static_cast<avui::data::ObjectModel &>(
      models.add(std::make_unique<avui::data::ObjectModel>(
          "binding-source", nlohmann::json{{"value", 7}})));
  auto &target_model = static_cast<avui::data::ObjectModel &>(
      models.add(std::make_unique<avui::data::ObjectModel>(
          "binding-target", nlohmann::json{{"value", 0}})));
  avui::data::BindingDeclaration declaration;
  declaration.id = "copy";
  declaration.source = "model:binding-source.value";
  declaration.target = "model:binding-target.value";
  declaration.type = "int";
  avui::data::Binding &binding = bindings.add(std::move(declaration));

  EXPECT_THROW(dispatcher->submit(
                   envelope("binding.update", binding.address(),
                            {{"unexpected", true}}, "binding-bad-arguments",
                            std::nullopt, "internal", "internal"),
                   [](ControlOutcome) {}),
               ControlEnvelopeError);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(envelope("binding.update", binding.address(),
                                          {}, "binding-copy", std::nullopt,
                                          "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].ok());
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{{"revision", 1}, {"outcome", "queued"}}));
  EXPECT_EQ(target_model.value_at("value"), 0);
  application.queue().drain(4096);
  EXPECT_EQ(target_model.value_at("value"), 7);
  EXPECT_EQ(source.value_at("value"), 7);
  const auto state = resolver->get(binding.address());
  ASSERT_TRUE(state.has_value());
  EXPECT_EQ(state->state.at("revision"), 1);
  EXPECT_EQ(state->state.at("lastReevaluationOutcome"), "queued");

  binding.detach();
  ASSERT_TRUE(dispatcher->submit(envelope("binding.update", binding.address(),
                                          {}, "binding-disabled", std::nullopt,
                                          "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"revision", 2}, {"outcome", "disabled"}}));

  auto &reverse_source = static_cast<avui::data::ObjectModel &>(
      models.add(std::make_unique<avui::data::ObjectModel>(
          "reverse-source", nlohmann::json{{"value", 1}})));
  models.add(std::make_unique<avui::data::ObjectModel>(
      "reverse-target", nlohmann::json{{"value", 13}}));
  avui::data::BindingDeclaration reverse_declaration;
  reverse_declaration.id = "reverse-copy";
  reverse_declaration.source = "model:reverse-source.value";
  reverse_declaration.target = "model:reverse-target.value";
  reverse_declaration.type = "int";
  reverse_declaration.direction = avui::data::BindingDirection::OneWayToSource;
  avui::data::Binding &reverse = bindings.add(std::move(reverse_declaration));
  ASSERT_TRUE(dispatcher->submit(envelope("binding.update", reverse.address(),
                                          {}, "binding-reverse", std::nullopt,
                                          "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"revision", 1}, {"outcome", "applied"}}));
  EXPECT_EQ(reverse_source.value_at("value"), 13);

  avui::data::ProviderConfig provider_config;
  provider_config.id = "dormant";
  providers.add(std::make_unique<avui::data::StaticProvider>(
      std::move(provider_config), nlohmann::json{{"value", 9}}));
  avui::data::BindingDeclaration dormant_declaration;
  dormant_declaration.id = "dormant-copy";
  dormant_declaration.source = "provider:dormant.value";
  dormant_declaration.target = "model:binding-target.value";
  dormant_declaration.type = "int";
  avui::data::Binding &dormant = bindings.add(std::move(dormant_declaration));
  ASSERT_TRUE(dispatcher->submit(envelope("binding.update", dormant.address(),
                                          {}, "binding-dormant", std::nullopt,
                                          "internal", "internal"),
                                 [&outcomes](ControlOutcome outcome) {
                                   outcomes.push_back(std::move(outcome));
                                 }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(*outcomes.back().result,
            (nlohmann::json{{"revision", 1}, {"outcome", "no-source-value"}}));
  EXPECT_EQ(target_model.value_at("value"), 7);

  ASSERT_TRUE(dispatcher->submit(
      envelope("binding.update", "avui://app/demo/binding/missing", {},
               "binding-missing", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::AddressUnresolvable);
}

TEST_F(ControlDispatcherFixture,
       BindingUpdateRequiresScopedWriteGrantAndRechecksAtExecution) {
  using namespace avui::control;
  models.add(std::make_unique<avui::data::ObjectModel>(
      "binding-source", nlohmann::json{{"value", 7}}));
  auto &target_model = static_cast<avui::data::ObjectModel &>(
      models.add(std::make_unique<avui::data::ObjectModel>(
          "binding-target", nlohmann::json{{"value", 0}})));
  avui::data::BindingDeclaration declaration;
  declaration.id = "copy";
  declaration.source = "model:binding-source.value";
  declaration.target = "model:binding-target.value";
  declaration.type = "int";
  avui::data::Binding &binding = bindings.add(std::move(declaration));
  const std::string target = binding.address();

  std::map<std::string, std::string> tokens;
  for (const auto &entry :
       std::vector<std::pair<std::string, std::vector<CapabilityGrant>>>{
           {"denied-writer", {}},
           {"binding-writer", {{GrantId::PropertyWrite, target}}}}) {
    sessions.connect(entry.first, SessionAdapter::Mcp,
                     {"agent", "1", "stdio", "same-user"},
                     "trace-connect-" + entry.first);
    sessions.authenticate(entry.first, "trace-auth-" + entry.first);
    tokens.emplace(entry.first,
                   sessions
                       .activate(entry.first, {"2026-07-28"}, entry.second,
                                 "trace-active-" + entry.first)
                       .token.value);
  }

  std::vector<ControlOutcome> denied;
  const std::size_t depth_before =
      application.queue().depth(avui::Lane::Internal);
  ASSERT_TRUE(dispatcher->submit(
      envelope("binding.update", target, {}, "binding-denied", std::nullopt,
               "denied-writer", tokens.at("denied-writer")),
      [&denied](ControlOutcome outcome) {
        denied.push_back(std::move(outcome));
      }));
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth_before);
  ASSERT_TRUE(denied[0].error.has_value());
  EXPECT_EQ(denied[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(binding.reevaluation_revision(), 0u);

  std::vector<ControlOutcome> revoked;
  ASSERT_TRUE(dispatcher->submit(
      envelope("binding.update", target, {}, "binding-revoked", std::nullopt,
               "binding-writer", tokens.at("binding-writer")),
      [&revoked](ControlOutcome outcome) {
        revoked.push_back(std::move(outcome));
      }));
  ASSERT_TRUE(sessions.revoke("binding-writer", GrantId::PropertyWrite));
  application.queue().drain(4096);
  ASSERT_TRUE(revoked[0].error.has_value());
  EXPECT_EQ(revoked[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(binding.reevaluation_revision(), 0u);
  EXPECT_EQ(target_model.value_at("value"), 0);

  sessions.grant("binding-writer", {GrantId::PropertyWrite, target});
  std::vector<ControlOutcome> granted;
  ASSERT_TRUE(dispatcher->submit(
      envelope("binding.update", target, {}, "binding-granted", std::nullopt,
               "binding-writer", tokens.at("binding-writer")),
      [&granted](ControlOutcome outcome) {
        granted.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(granted[0].ok());
  EXPECT_EQ(binding.reevaluation_revision(), 1u);
  application.queue().drain(4096);
  EXPECT_EQ(target_model.value_at("value"), 7);
}

TEST_F(ControlDispatcherFixture,
       PropertySetValidatesNormalizesAndKeepsRejectionsAtomic) {
  using namespace avui::control;
  const std::size_t audit_before = audit.count();
  const std::size_t depth_before =
      application.queue().depth(avui::Lane::Internal);
  EXPECT_THROW(
      dispatcher->submit(envelope("property.set",
                                  "avui://app/demo/view/main/widget/child",
                                  {{"property", "text"}}, "missing-value",
                                  std::nullopt, "internal", "internal"),
                         [](ControlOutcome) {}),
      ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(
          envelope("property.set", "avui://app/demo/view/main/widget/child",
                   {{"property", ""}, {"value", "x"}}, "empty-property",
                   std::nullopt, "internal", "internal"),
          [](ControlOutcome) {}),
      ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(
          envelope("property.set", "avui://app/demo/view/main/widget/child",
                   {{"property", "text"}, {"value", "x"}, {"extra", true}},
                   "unknown-field", std::nullopt, "internal", "internal"),
          [](ControlOutcome) {}),
      ControlEnvelopeError);
  EXPECT_EQ(audit.count(), audit_before);
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth_before);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", "synced"}}, "set-text",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(
      *outcomes.back().result,
      (nlohmann::json{{"appliedValue", "[synced]"},
                      {"validationDiagnostics", nlohmann::json::array()}}));
  EXPECT_EQ(child_text->get(), "[synced]");

  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", 7}}, "set-invalid",
               std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 2u);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::ValidationFailed);
  EXPECT_EQ(outcomes.back().error->category, "property");
  ASSERT_TRUE(outcomes.back().error->context.has_value());
  EXPECT_EQ(outcomes.back().error->context->at("property"), "text");
  EXPECT_FALSE(
      outcomes.back().error->context->at("validationDiagnostics").empty());
  EXPECT_EQ(child_text->get(), "[synced]");

  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/missing",
               {{"property", "text"}, {"value", "ignored"}},
               "set-missing-widget", std::nullopt, "internal", "internal"),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::AddressUnresolvable);
}

TEST_F(ControlDispatcherFixture,
       PropertySetRequiresScopedWriteGrantAndRechecksAtExecution) {
  using namespace avui::control;
  sessions.connect("denied-writer", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-denied-writer");
  sessions.authenticate("denied-writer", "trace-auth-denied-writer");
  const std::string denied_token =
      sessions
          .activate("denied-writer", {"2026-07-28"}, {},
                    "trace-active-denied-writer")
          .token.value;
  sessions.connect("writer", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-writer");
  sessions.authenticate("writer", "trace-auth-writer");
  const std::string writer_token =
      sessions
          .activate("writer", {"2026-07-28"},
                    {{GrantId::PropertyWrite,
                      "avui://app/demo/view/main/widget/child"}},
                    "trace-active-writer")
          .token.value;

  std::vector<ControlOutcome> denied;
  const std::size_t depth_before =
      application.queue().depth(avui::Lane::Internal);
  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", "denied"}}, "denied-set",
               std::nullopt, "denied-writer", denied_token),
      [&denied](ControlOutcome outcome) {
        denied.push_back(std::move(outcome));
      }));
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth_before);
  ASSERT_EQ(denied.size(), 1u);
  ASSERT_TRUE(denied[0].error.has_value());
  EXPECT_EQ(denied[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(child_text->get(), "ready");

  std::vector<ControlOutcome> applied;
  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", "queued"}},
               "revoked-before-set", std::nullopt, "writer", writer_token),
      [&applied](ControlOutcome outcome) {
        applied.push_back(std::move(outcome));
      }));
  ASSERT_TRUE(sessions.revoke("writer", GrantId::PropertyWrite));
  application.queue().drain(4096);
  ASSERT_EQ(applied.size(), 1u);
  ASSERT_TRUE(applied[0].error.has_value());
  EXPECT_EQ(applied[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(child_text->get(), "ready");

  sessions.grant("writer", {GrantId::PropertyWrite,
                            "avui://app/demo/view/main/widget/child"});
  applied.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", "granted"}}, "granted-set",
               std::nullopt, "writer", writer_token),
      [&applied](ControlOutcome outcome) {
        applied.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(applied.size(), 1u);
  EXPECT_TRUE(applied[0].ok());
  EXPECT_EQ(child_text->get(), "[granted]");
}

TEST_F(ControlDispatcherFixture,
       PropertySetConsentAllowOnceMutatesOnlyTheParkedRequest) {
  using namespace avui::control;
  sessions.connect("consent-writer", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-consent-writer");
  sessions.authenticate("consent-writer", "trace-auth-consent-writer");
  const std::string token = sessions
                                .activate("consent-writer", {"2026-07-28"}, {},
                                          "trace-active-consent-writer")
                                .token.value;
  auto policy = std::make_shared<CapabilityPolicyEngine>(
      [](const CapabilityPolicyRequest &request) {
        return request.grant == GrantId::PropertyWrite
                   ? CapabilityPolicyDecision::consent(
                         ApprovalRisk::Moderate,
                         "Changes one validated widget property.")
                   : CapabilityPolicyDecision::denied();
      });
  dispatcher->close();
  dispatcher = std::make_unique<ControlDispatcher>(
      application.queue(), application.scheduler(), resolver, &sessions,
      &approvals, &audit, std::move(policy));

  std::vector<ControlOutcome> first;
  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", "allowed"}}, "consent-set-once",
               std::nullopt, "consent-writer", token),
      [&first](ControlOutcome outcome) {
        first.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(first.size(), 1u);
  ASSERT_TRUE(first[0].error.has_value());
  EXPECT_EQ(first[0].error->code, ControlErrorCode::ConsentRequired);
  EXPECT_EQ(child_text->get(), "ready");
  const auto request = approvals.find("control-1");
  ASSERT_TRUE(request.has_value());
  EXPECT_EQ(request->request.capability, "property.write");
  approvals.present("control-1");
  approvals.decide_operator("control-1", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  application.queue().drain(4096);
  ASSERT_EQ(first.size(), 2u);
  EXPECT_TRUE(first.back().ok());
  EXPECT_EQ(child_text->get(), "[allowed]");

  std::vector<ControlOutcome> repeated;
  ASSERT_TRUE(dispatcher->submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", "denied"}}, "consent-set-again",
               std::nullopt, "consent-writer", token),
      [&repeated](ControlOutcome outcome) {
        repeated.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(repeated.size(), 1u);
  ASSERT_TRUE(repeated[0].error.has_value());
  EXPECT_EQ(repeated[0].error->code, ControlErrorCode::ConsentRequired);
  EXPECT_EQ(child_text->get(), "[allowed]");
  approvals.present("control-2");
  approvals.decide_operator("control-2", ApprovalVerdict::Deny);
  application.queue().drain(4096);
  ASSERT_EQ(repeated.size(), 2u);
  ASSERT_TRUE(repeated.back().error.has_value());
  EXPECT_EQ(repeated.back().error->code, ControlErrorCode::ConsentDenied);
  EXPECT_EQ(child_text->get(), "[allowed]");
}

TEST_F(ControlDispatcherFixture,
       ExternalProducerAdmissionUsesPublishedAuthoritySnapshot) {
  sessions.connect("producer", avui::control::SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"},
                   "trace-connect-producer");
  sessions.authenticate("producer", "trace-auth-producer");
  const auto activation =
      sessions.activate("producer", {"2026-07-28"},
                        {{avui::control::GrantId::StateRead,
                          "avui://app/demo/view/main/widget/*"}},
                        "trace-active-producer");
  std::atomic_bool submitted = false;
  std::vector<avui::control::ControlOutcome> outcomes;
  std::thread producer([&] {
    submitted = dispatcher->submit(
        envelope("get", "avui://app/demo/view/main/widget/root", {},
                 "producer-get", std::nullopt, "producer",
                 activation.token.value),
        [&outcomes](avui::control::ControlOutcome outcome) {
          outcomes.push_back(std::move(outcome));
        });
  });
  producer.join();

  EXPECT_TRUE(submitted);
  EXPECT_TRUE(outcomes.empty());
  std::vector<avui::control::AuditRecord> admitted_audit;
  for (const auto &record : audit.records()) {
    if (record.trace_id == "trace-producer-get") {
      admitted_audit.push_back(record);
    }
  }
  ASSERT_EQ(admitted_audit.size(), 2u);
  EXPECT_EQ(admitted_audit[0].event, "operation.invoke");
  EXPECT_EQ(admitted_audit[1].event, "capability.check");
  EXPECT_EQ(admitted_audit[1].status, "granted");

  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_TRUE(outcomes[0].ok());
}

TEST_F(ControlDispatcherFixture,
       WatchRenewsSuspendsResumesAndRechecksGrantAtDelivery) {
  sessions.connect("watcher", avui::control::SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("watcher", "trace-auth");
  const auto activation =
      sessions.activate("watcher", {"2026-07-28"},
                        {{avui::control::GrantId::StateRead,
                          "avui://app/demo/view/main/widget/*"}},
                        "trace-active");

  std::vector<avui::control::ControlOutcome> stream;
  ASSERT_TRUE(dispatcher->submit(
      envelope("watch", "avui://app/demo/view/main/widget/root", {},
               "watch-root", 500, "watcher", activation.token.value,
               "cancel-watch-root"),
      [&stream](avui::control::ControlOutcome outcome) {
        stream.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(stream.size(), 1u);
  ASSERT_TRUE(stream.back().ok());
  const nlohmann::json initial = *stream.back().result;
  EXPECT_EQ(initial.at("kind"), "snapshot");
  EXPECT_EQ(initial.at("sequence"), 1);
  EXPECT_EQ(initial.at("generation"), 0);
  EXPECT_EQ(initial.at("diff").at("value").at("class"), "widget");

  avui::Widget *root = tree->find("root");
  ASSERT_NE(root, nullptr);
  root->set_availability(avui::Availability::UNAVAILABLE);
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  application.queue().drain(4096);
  ASSERT_EQ(stream.size(), 2u);
  ASSERT_TRUE(stream.back().ok());
  EXPECT_EQ(stream.back().result->at("kind"), "changed");
  EXPECT_EQ(stream.back().result->at("sequence"), 2);
  EXPECT_EQ(stream.back().result->at("generation"), 1);
  EXPECT_EQ(stream.back().result->at("diff").at("value").at("state").at(
                "availability"),
            "UNAVAILABLE");

  std::vector<avui::control::ControlOutcome> renewals;
  ASSERT_TRUE(dispatcher->submit(
      envelope("watch", "avui://app/demo/view/main/widget/root", {},
               "renew-root", 1'000, "watcher", activation.token.value,
               "cancel-watch-root"),
      [&renewals](avui::control::ControlOutcome outcome) {
        renewals.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(renewals.size(), 1u);
  ASSERT_TRUE(renewals.back().ok());
  EXPECT_EQ(renewals.back().result->at("kind"), "renewed");
  EXPECT_EQ(renewals.back().result->at("subscriptionId"),
            initial.at("subscriptionId"));
  EXPECT_EQ(dispatcher->counters().active_subscriptions, 1u);

  sessions.pause("watcher", "trace-pause", "operator");
  root->set_visibility(avui::Visibility::HIDDEN);
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  application.queue().drain(4096);
  EXPECT_EQ(stream.size(), 2u);

  sessions.resume("watcher", "trace-resume");
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  application.queue().drain(4096);
  ASSERT_EQ(stream.size(), 3u);
  ASSERT_TRUE(stream.back().ok());
  EXPECT_EQ(stream.back().result->at("kind"), "resumed");
  EXPECT_EQ(stream.back().result->at("sequence"), 3);
  EXPECT_EQ(stream.back().result->at("generation"), 2);
  EXPECT_EQ(
      stream.back().result->at("diff").at("value").at("state").at("visibility"),
      "HIDDEN");

  root->set_availability(avui::Availability::ERROR);
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  EXPECT_EQ(application.queue().drain(1), 1u);
  ASSERT_TRUE(sessions.revoke("watcher", avui::control::GrantId::StateRead));
  application.queue().drain(4096);
  ASSERT_EQ(stream.size(), 4u);
  ASSERT_TRUE(stream.back().error.has_value());
  EXPECT_EQ(stream.back().error->code,
            avui::control::ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(dispatcher->counters().active_subscriptions, 0u);
}

TEST_F(ControlDispatcherFixture,
       WatchRequiresCancelKeyAndEndsOnCancelOrExpiry) {
  EXPECT_THROW(dispatcher->submit(envelope("watch", "avui://app/demo/view/main",
                                           {}, "missing-cancel", std::nullopt,
                                           "internal", "internal"),
                                  [](avui::control::ControlOutcome) {}),
               avui::control::ControlEnvelopeError);

  std::vector<avui::control::ControlOutcome> cancelled;
  ASSERT_TRUE(dispatcher->submit(
      envelope("watch", "avui://app/demo/view/main", {}, "cancelled-watch", 500,
               "internal", "internal", "cancel-view"),
      [&cancelled](avui::control::ControlOutcome outcome) {
        cancelled.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(cancelled.size(), 1u);
  EXPECT_TRUE(cancelled.front().ok());
  ASSERT_TRUE(dispatcher->cancel("cancel-view"));
  application.queue().drain(4096);
  ASSERT_EQ(cancelled.size(), 2u);
  ASSERT_TRUE(cancelled.back().error.has_value());
  EXPECT_EQ(cancelled.back().error->code,
            avui::control::ControlErrorCode::OperationCancelled);

  std::vector<avui::control::ControlOutcome> expired;
  ASSERT_TRUE(dispatcher->submit(
      envelope("watch", "avui://app/demo/semantree/main", {}, "expired-watch",
               500, "internal", "internal", "expire-tree"),
      [&expired](avui::control::ControlOutcome outcome) {
        expired.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  clock.advance_ms(500);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  application.queue().drain(4096);
  ASSERT_EQ(expired.size(), 2u);
  ASSERT_TRUE(expired.back().error.has_value());
  EXPECT_EQ(expired.back().error->code,
            avui::control::ControlErrorCode::OperationCancelled);
  EXPECT_TRUE(expired.back().error->retryable);
  const auto counters = dispatcher->counters();
  EXPECT_EQ(counters.watch_cancelled, 1u);
  EXPECT_EQ(counters.watch_expired, 1u);
  EXPECT_EQ(counters.active_subscriptions, 0u);
}

TEST_F(ControlDispatcherFixture,
       WatchCoalescesLatestStateUnderQueueBackpressure) {
  std::vector<avui::control::ControlOutcome> stream;
  ASSERT_TRUE(dispatcher->submit(
      envelope("watch", "avui://app/demo/view/main/widget/root", {},
               "backpressured-watch", std::nullopt, "internal", "internal",
               "cancel-backpressured-watch"),
      [&stream](avui::control::ControlOutcome outcome) {
        stream.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  avui::Widget *root = tree->find("root");
  ASSERT_NE(root, nullptr);
  for (std::size_t index = 0; index < avui::lane_capacity(avui::Lane::Internal);
       ++index) {
    avui::Message filler;
    filler.fn = [] {};
    filler.lane = avui::Lane::Internal;
    EXPECT_EQ(application.queue().post(std::move(filler)),
              avui::PostResult::Accepted);
  }

  root->set_availability(avui::Availability::LOADING);
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  EXPECT_EQ(application.queue().drain(65), 65u);
  EXPECT_EQ(stream.size(), 1u);

  root->set_visibility(avui::Visibility::COLLAPSED);
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  EXPECT_EQ(application.queue().drain(65), 65u);
  EXPECT_EQ(stream.size(), 1u);
  EXPECT_EQ(dispatcher->counters().watch_events_coalesced, 1u);

  while (application.queue().drain(4096) != 0) {
  }
  ASSERT_EQ(stream.size(), 2u);
  ASSERT_TRUE(stream.back().ok());
  const nlohmann::json &latest = *stream.back().result;
  EXPECT_EQ(latest.at("sequence"), 3);
  EXPECT_EQ(latest.at("generation"), 2);
  EXPECT_EQ(latest.at("droppedEvents"), 1);
  EXPECT_EQ(latest.at("diff").at("value").at("state").at("availability"),
            "LOADING");
  EXPECT_EQ(latest.at("diff").at("value").at("state").at("visibility"),
            "COLLAPSED");

  for (std::size_t index = 0; index < avui::lane_capacity(avui::Lane::Internal);
       ++index) {
    avui::Message filler;
    filler.fn = [] {};
    filler.lane = avui::Lane::Internal;
    EXPECT_EQ(application.queue().post(std::move(filler)),
              avui::PostResult::Accepted);
  }
  root->set_availability(avui::Availability::AVAILABLE);
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  EXPECT_EQ(application.queue().drain(65), 65u);
  clock.advance_ms(50);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  EXPECT_EQ(application.queue().drain(65), 65u);
  while (application.queue().drain(4096) != 0) {
  }
  ASSERT_EQ(stream.size(), 3u);
  ASSERT_TRUE(stream.back().ok());
  const nlohmann::json &recovered = *stream.back().result;
  EXPECT_EQ(recovered.at("sequence"), 4);
  EXPECT_EQ(recovered.at("generation"), 3);
  EXPECT_EQ(recovered.at("droppedEvents"), 1);
  EXPECT_EQ(recovered.at("diff").at("value").at("state").at("availability"),
            "AVAILABLE");
  ASSERT_TRUE(dispatcher->cancel("cancel-backpressured-watch"));
  application.queue().drain(4096);
}

TEST_F(ControlDispatcherFixture, WatchEnforcesPerSessionSubscriptionBound) {
  std::vector<avui::control::ControlOutcome> outcomes;
  for (std::size_t index = 0; index < 65; ++index) {
    ASSERT_TRUE(dispatcher->submit(
        envelope("watch", "avui://app/demo/view/main", {},
                 "bounded-watch-" + std::to_string(index), std::nullopt,
                 "internal", "internal",
                 "cancel-bounded-watch-" + std::to_string(index)),
        [&outcomes](avui::control::ControlOutcome outcome) {
          outcomes.push_back(std::move(outcome));
        }));
  }
  while (application.queue().drain(4096) != 0) {
  }
  ASSERT_EQ(outcomes.size(), 65u);
  EXPECT_EQ(static_cast<std::size_t>(
                std::count_if(outcomes.begin(), outcomes.end(),
                              [](const avui::control::ControlOutcome &outcome) {
                                return outcome.ok();
                              })),
            64u);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code,
            avui::control::ControlErrorCode::ValidationFailed);
  EXPECT_TRUE(outcomes.back().error->retryable);
  EXPECT_EQ(dispatcher->counters().active_subscriptions, 64u);
  for (std::size_t index = 0; index < 64; ++index) {
    EXPECT_TRUE(
        dispatcher->cancel("cancel-bounded-watch-" + std::to_string(index)));
  }
  while (application.queue().drain(4096) != 0) {
  }
}

TEST_F(ControlDispatcherFixture,
       ApprovalDecisionIsScopedIdempotentAndIssuesLiveGrant) {
  using namespace avui::control;
  std::map<std::string, std::string> tokens;
  for (const auto &entry :
       std::vector<std::pair<std::string, std::vector<CapabilityGrant>>>{
           {"manager", {{GrantId::ApprovalManage, "filesystem.*"}}},
           {"requester", {}}}) {
    sessions.connect(entry.first, SessionAdapter::Mcp,
                     {entry.first, "1", "stdio", "same-user"},
                     "trace-connect-" + entry.first);
    sessions.authenticate(entry.first, "trace-auth-" + entry.first);
    tokens.emplace(entry.first,
                   sessions
                       .activate(entry.first, {"2026-07-28"}, entry.second,
                                 "trace-active-" + entry.first)
                       .token.value);
  }
  ApprovalRequest request;
  request.identifier = "apr-grant";
  request.capability = "filesystem.write";
  request.operation = "command.invoke";
  request.target = "avui://app/demo/model/output";
  request.arguments = {{"path", "[redacted]"}};
  request.origin = {ApprovalOriginKind::External, "requester", "", ""};
  request.risk = ApprovalRisk::High;
  request.trace_id = "trace-request";
  request.consequences = "Writes the selected output.";
  request.session_id = "requester";
  approvals.create(std::move(request));
  approvals.present("apr-grant");

  std::vector<ControlOutcome> decisions;
  ASSERT_TRUE(dispatcher->submit(
      envelope("approval.decide", "avui://app/demo/approval/apr-grant",
               {{"outcome", "allow"}, {"scope", "scoped"}}, "decide-grant",
               std::nullopt, "manager", tokens.at("manager")),
      [&decisions](ControlOutcome outcome) {
        decisions.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(decisions.size(), 1u);
  ASSERT_TRUE(decisions[0].result.has_value());
  EXPECT_EQ(*decisions[0].result,
            (nlohmann::json{{"outcome", "allow"},
                            {"scope", "scoped"},
                            {"traceId", "trace-request"}}));
  EXPECT_EQ(sessions.authorize("requester", tokens.at("requester"),
                               GrantId::FsWrite,
                               "avui://app/demo/model/output"),
            AuthorizationResult::Granted);
  EXPECT_EQ(sessions.authorize("requester", tokens.at("requester"),
                               GrantId::FsWrite, "avui://app/demo/model/other"),
            AuthorizationResult::OutOfScope);

  std::vector<ControlOutcome> duplicate;
  ASSERT_TRUE(dispatcher->submit(
      envelope("approval.decide", "avui://app/demo/approval/apr-grant",
               {{"outcome", "deny"}}, "decide-duplicate", std::nullopt,
               "manager", tokens.at("manager")),
      [&duplicate](ControlOutcome outcome) {
        duplicate.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(duplicate.size(), 1u);
  EXPECT_EQ(duplicate[0].result, decisions[0].result);

  std::vector<std::string> approval_events;
  std::vector<AuditRecord> decision_audit;
  for (const AuditRecord &entry : audit.records()) {
    if (entry.trace_id == "trace-request") {
      approval_events.push_back(entry.event);
    }
    if (entry.trace_id == "trace-decide-grant") {
      decision_audit.push_back(entry);
    }
  }
  EXPECT_EQ(approval_events, (std::vector<std::string>{"approval.requested",
                                                       "approval.presented",
                                                       "approval.decided"}));
  ASSERT_EQ(decision_audit.size(), 3u);
  EXPECT_EQ(decision_audit[0].event, "operation.invoke");
  EXPECT_EQ(decision_audit[1].event, "capability.check");
  EXPECT_EQ(decision_audit[2].event, "operation.result");
  EXPECT_TRUE(std::all_of(decision_audit.begin(), decision_audit.end(),
                          [](const AuditRecord &entry) {
                            return entry.approval_ref ==
                                   "avui://app/demo/approval/apr-grant";
                          }));
}

TEST_F(ControlDispatcherFixture, ApprovalDecisionRejectsSelfDelegation) {
  using namespace avui::control;
  sessions.connect("self", SessionAdapter::Mcp,
                   {"self", "1", "stdio", "same-user"}, "trace-connect-self");
  sessions.authenticate("self", "trace-auth-self");
  const std::string token =
      sessions
          .activate("self", {"2026-07-28"},
                    {{GrantId::ApprovalManage, "filesystem.*"}},
                    "trace-active-self")
          .token.value;
  ApprovalRequest request;
  request.identifier = "apr-self";
  request.capability = "filesystem.write";
  request.operation = "command.invoke";
  request.target = "avui://app/demo/model/output";
  request.origin = {ApprovalOriginKind::External, "self", "", ""};
  request.risk = ApprovalRisk::High;
  request.trace_id = "trace-self";
  request.consequences = "Writes output.";
  request.session_id = "self";
  approvals.create(std::move(request));
  approvals.present("apr-self");

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("approval.decide", "avui://app/demo/approval/apr-self",
               {{"outcome", "allow"}, {"scope", "once"}}, "decide-self",
               std::nullopt, "self", token),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code, ControlErrorCode::CapabilityDenied);
}

TEST_F(ControlDispatcherFixture,
       ConsentRequiredParksAndAllowOnceResumesOnlyOneEnvelope) {
  using namespace avui::control;
  sessions.connect("requester", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("requester", "trace-auth");
  const std::string token =
      sessions.activate("requester", {"2026-07-28"}, {}, "trace-active")
          .token.value;
  auto policy = std::make_shared<CapabilityPolicyEngine>(
      [](const CapabilityPolicyRequest &request) {
        if (request.grant == GrantId::StateRead &&
            request.authorization == AuthorizationResult::Denied) {
          return CapabilityPolicyDecision::consent(
              ApprovalRisk::Moderate, "Reads the selected live widget state.");
        }
        return request.authorization == AuthorizationResult::Granted
                   ? CapabilityPolicyDecision::granted()
                   : CapabilityPolicyDecision::denied();
      });
  const auto redacted =
      policy->redact_arguments({{"apiToken", "secret"}, {"plain", "visible"}});
  EXPECT_EQ(redacted.at("apiToken"), "***REDACTED***");
  EXPECT_EQ(redacted.at("plain"), "visible");
  dispatcher->close();
  dispatcher = std::make_unique<ControlDispatcher>(
      application.queue(), application.scheduler(), resolver, &sessions,
      &approvals, &audit, policy);

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {}, "get-once",
               std::nullopt, "requester", token),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code, ControlErrorCode::ConsentRequired);
  ASSERT_TRUE(outcomes[0].error->context.has_value());
  EXPECT_EQ(outcomes[0].error->context->at("approval"),
            "avui://app/demo/approval/control-1");
  EXPECT_EQ(dispatcher->counters().active_parked, 1u);

  const auto requested = approvals.find("control-1");
  ASSERT_TRUE(requested.has_value());
  EXPECT_EQ(requested->request.risk, ApprovalRisk::Moderate);
  EXPECT_EQ(requested->request.session_id, "requester");
  approvals.present("control-1");
  approvals.decide_operator("control-1", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 2u);
  EXPECT_TRUE(outcomes.back().ok());
  EXPECT_EQ(sessions.authorize("requester", token, GrantId::StateRead,
                               "avui://app/demo/view/main/widget/root"),
            AuthorizationResult::Denied);

  std::vector<ControlOutcome> repeated;
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {}, "get-again",
               std::nullopt, "requester", token),
      [&repeated](ControlOutcome outcome) {
        repeated.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(repeated.size(), 1u);
  ASSERT_TRUE(repeated[0].error.has_value());
  EXPECT_EQ(repeated[0].error->code, ControlErrorCode::ConsentRequired);
  approvals.present("control-2");
  approvals.decide_operator("control-2", ApprovalVerdict::Deny);
  application.queue().drain(4096);
  ASSERT_EQ(repeated.size(), 2u);
  ASSERT_TRUE(repeated.back().error.has_value());
  EXPECT_EQ(repeated.back().error->code, ControlErrorCode::ConsentDenied);

  std::vector<AuditRecord> correlated;
  for (const AuditRecord &entry : audit.records()) {
    if (entry.trace_id == "trace-get-once") {
      correlated.push_back(entry);
    }
  }
  ASSERT_EQ(correlated.size(), 6u);
  EXPECT_EQ(correlated[0].event, "operation.invoke");
  EXPECT_EQ(correlated[1].event, "capability.check");
  ASSERT_TRUE(correlated[1].capability_check.has_value());
  EXPECT_EQ(correlated[1].capability_check->result, "consent-required");
  EXPECT_EQ(correlated[2].event, "approval.requested");
  EXPECT_EQ(correlated[3].event, "approval.presented");
  EXPECT_EQ(correlated[4].event, "approval.decided");
  EXPECT_EQ(correlated[5].event, "operation.result");
  EXPECT_EQ(correlated[5].approval_ref, "avui://app/demo/approval/control-1");
  const ControlDispatcherCounters counters = dispatcher->counters();
  EXPECT_EQ(counters.active_parked, 0u);
  EXPECT_EQ(counters.consent_required, 2u);
  EXPECT_EQ(counters.consent_resumed, 1u);
  EXPECT_EQ(counters.consent_denied, 1u);
}

TEST_F(ControlDispatcherFixture,
       RevokedRememberedConsentCannotExecuteParkedMutation) {
  using namespace avui::control;
  RememberedPolicyRegistry remembered(
      {true, 60'000, 8, [] { return 0; }, {}, {}});
  ApprovalRegistry local_approvals(
      "avui://app/demo", application.scheduler(), emitter, {}, {true, true},
      &audit, &remembered);
  SessionRegistry local_sessions(
      "avui://app/demo", application.scheduler(), emitter, {},
      &local_approvals, {}, kMaximumControlSessions, &audit);
  local_sessions.connect("remembered-writer", SessionAdapter::Mcp,
                         {"agent", "1", "stdio", "same-user"},
                         "trace-connect-remembered-writer");
  local_sessions.authenticate("remembered-writer",
                              "trace-auth-remembered-writer");
  const std::string token =
      local_sessions
          .activate("remembered-writer", {"2026-07-28"}, {},
                    "trace-active-remembered-writer")
          .token.value;
  auto local_resolver = std::make_shared<RuntimeControlObjectResolver>(
      application, *tree, "main",
      RuntimeControlObjectSources{
          &providers, &models, &bindings, &commands, nullptr, nullptr,
          &local_approvals, &local_sessions, &diagnostics, &snapshots,
          nullptr});
  auto policy = std::make_shared<CapabilityPolicyEngine>(
      [](const CapabilityPolicyRequest &request) {
        return request.grant == GrantId::PropertyWrite
                   ? CapabilityPolicyDecision::consent(
                         ApprovalRisk::Moderate,
                         "Changes one validated widget property.")
                   : CapabilityPolicyDecision::denied();
      },
      avui::data::RedactionPolicy{}, &remembered);
  ControlDispatcher local_dispatcher(
      application.queue(), application.scheduler(), local_resolver,
      &local_sessions, &local_approvals, &audit, std::move(policy));

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(local_dispatcher.submit(
      envelope("property.set", "avui://app/demo/view/main/widget/child",
               {{"property", "text"}, {"value", "blocked"}},
               "remembered-set", std::nullopt, "remembered-writer", token),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes.front().error.has_value());
  EXPECT_EQ(outcomes.front().error->code, ControlErrorCode::ConsentRequired);
  local_approvals.present("control-1");
  const ApprovalRecord decided = local_approvals.decide_operator(
      "control-1", ApprovalVerdict::Allow, ApprovalScope::Remembered);
  ASSERT_TRUE(decided.remembered_policy_id.has_value());
  ASSERT_TRUE(local_approvals.revoke_remembered_policy(
      *decided.remembered_policy_id));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 2u);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(child_text->get(), "ready");

  local_dispatcher.close();
  local_sessions.close();
  local_approvals.close();
}

TEST_F(ControlDispatcherFixture,
       ConsentTimeoutAndCloseRaceFinishParkedEnvelopeExactlyOnce) {
  using namespace avui::control;
  sessions.connect("requester", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("requester", "trace-auth");
  const std::string token =
      sessions.activate("requester", {"2026-07-28"}, {}, "trace-active")
          .token.value;
  auto policy = std::make_shared<CapabilityPolicyEngine>(
      [](const CapabilityPolicyRequest &) {
        return CapabilityPolicyDecision::consent(
            ApprovalRisk::Low, "Reads one live object.",
            "operator consent is required", {}, false, 1'000);
      });
  dispatcher->close();
  dispatcher = std::make_unique<ControlDispatcher>(
      application.queue(), application.scheduler(), resolver, &sessions,
      &approvals, &audit, std::move(policy));

  std::vector<ControlOutcome> timed;
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {}, "timed",
               std::nullopt, "requester", token),
      [&timed](ControlOutcome outcome) {
        timed.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(timed.size(), 1u);
  clock.advance_ms(1'000);
  EXPECT_EQ(application.scheduler().run_due(), 1u);
  application.queue().drain(4096);
  ASSERT_EQ(timed.size(), 2u);
  ASSERT_TRUE(timed.back().error.has_value());
  EXPECT_EQ(timed.back().error->code, ControlErrorCode::ConsentDenied);
  const auto timed_record = approvals.find("control-1");
  ASSERT_TRUE(timed_record.has_value());
  EXPECT_EQ(timed_record->state, ApprovalState::TimedOut);

  std::vector<ControlOutcome> raced;
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {}, "raced",
               std::nullopt, "requester", token),
      [&raced](ControlOutcome outcome) {
        raced.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  approvals.present("control-2");
  approvals.decide_operator("control-2", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  dispatcher->close();
  ASSERT_EQ(raced.size(), 2u);
  ASSERT_TRUE(raced.back().error.has_value());
  EXPECT_EQ(raced.back().error->code, ControlErrorCode::OperationCancelled);
  application.queue().drain(4096);
  EXPECT_EQ(raced.size(), 2u);
  EXPECT_EQ(dispatcher->counters().cancelled_on_close, 1u);
}

TEST_F(ControlDispatcherFixture,
       ConsentContinuationRejectionFinishesParkedEnvelopeExactlyOnce) {
  using namespace avui::control;
  sessions.connect("requester", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("requester", "trace-auth");
  const std::string token =
      sessions.activate("requester", {"2026-07-28"}, {}, "trace-active")
          .token.value;
  dispatcher->close();
  dispatcher = std::make_unique<ControlDispatcher>(
      application.queue(), application.scheduler(), resolver, &sessions,
      &approvals, &audit,
      std::make_shared<CapabilityPolicyEngine>(
          [](const CapabilityPolicyRequest &) {
            return CapabilityPolicyDecision::consent(ApprovalRisk::Low,
                                                     "Reads one live object.");
          }));

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {}, "rejected",
               std::nullopt, "requester", token),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  for (std::size_t index = 0; index < avui::lane_capacity(avui::Lane::Internal);
       ++index) {
    ASSERT_EQ(application.queue().post(
                  {[] {}, avui::Lane::Internal, "", false, 0, false}),
              avui::PostResult::Accepted);
  }
  approvals.present("control-1");
  approvals.decide_operator("control-1", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  ASSERT_EQ(outcomes.size(), 2u);
  ASSERT_TRUE(outcomes.back().error.has_value());
  EXPECT_EQ(outcomes.back().error->code, ControlErrorCode::OperationCancelled);
  EXPECT_EQ(dispatcher->counters().active_parked, 0u);
  EXPECT_EQ(dispatcher->counters().consent_continuation_rejected, 1u);
  while (application.queue().depth(avui::Lane::Internal) != 0) {
    application.queue().drain(4096);
  }
  EXPECT_EQ(outcomes.size(), 2u);
}

TEST_F(ControlDispatcherFixture, ConsentParkingHasAHardBound) {
  using namespace avui::control;
  sessions.connect("requester", SessionAdapter::Mcp,
                   {"agent", "1", "stdio", "same-user"}, "trace-connect");
  sessions.authenticate("requester", "trace-auth");
  const std::string token =
      sessions.activate("requester", {"2026-07-28"}, {}, "trace-active")
          .token.value;
  dispatcher->close();
  dispatcher = std::make_unique<ControlDispatcher>(
      application.queue(), application.scheduler(), resolver, &sessions,
      &approvals, &audit,
      std::make_shared<CapabilityPolicyEngine>(
          [](const CapabilityPolicyRequest &) {
            return CapabilityPolicyDecision::consent(ApprovalRisk::Low,
                                                     "Reads one live object.");
          }));

  std::vector<std::vector<ControlOutcome>> outcomes(kMaximumPendingApprovals +
                                                    1);
  for (std::size_t index = 0; index < kMaximumPendingApprovals; ++index) {
    ASSERT_TRUE(dispatcher->submit(
        envelope("get", "avui://app/demo/view/main/widget/root", {},
                 "bounded-" + std::to_string(index), std::nullopt, "requester",
                 token),
        [&selected = outcomes[index]](ControlOutcome outcome) {
          selected.push_back(std::move(outcome));
        }));
    application.queue().drain(4096);
    ASSERT_EQ(outcomes[index].size(), 1u);
    ASSERT_TRUE(outcomes[index][0].error.has_value());
    EXPECT_EQ(outcomes[index][0].error->code,
              ControlErrorCode::ConsentRequired);
  }
  ASSERT_TRUE(dispatcher->submit(
      envelope("get", "avui://app/demo/view/main/widget/root", {},
               "bounded-overflow", std::nullopt, "requester", token),
      [&selected = outcomes.back()](ControlOutcome outcome) {
        selected.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.back().size(), 1u);
  ASSERT_TRUE(outcomes.back()[0].error.has_value());
  EXPECT_EQ(outcomes.back()[0].error->code, ControlErrorCode::ConsentDenied);
  const ControlDispatcherCounters counters = dispatcher->counters();
  EXPECT_EQ(counters.active_parked, kMaximumPendingApprovals);
  EXPECT_EQ(counters.consent_required, kMaximumPendingApprovals);
  EXPECT_EQ(counters.consent_denied, 1u);
  EXPECT_FALSE(approvals.find("control-65").has_value());
  dispatcher->close();
  for (std::size_t index = 0; index < kMaximumPendingApprovals; ++index) {
    ASSERT_EQ(outcomes[index].size(), 2u);
    ASSERT_TRUE(outcomes[index].back().error.has_value());
    EXPECT_EQ(outcomes[index].back().error->code,
              ControlErrorCode::OperationCancelled);
  }
}

TEST_F(ControlDispatcherFixture, LivenessAndDeadlineAreCheckedAtExecution) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("inspect", "avui://app/demo/view/main/widget/root"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  child_text.reset();
  ASSERT_NE(tree->unmount("root"), nullptr);
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::AddressUnresolvable);

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("inspect", "avui://app/demo", {}, "timeout", 500),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  clock.advance_ms(500);
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::OperationTimeout);
}

TEST_F(ControlDispatcherFixture,
       LifecycleControlUsesViewAndSessionOwnersAndAuditsTransitions) {
  using namespace avui::control;
  std::vector<ControlOutcome> outcomes;
  auto run = [this, &outcomes](ControlEnvelope request) {
    outcomes.clear();
    EXPECT_TRUE(dispatcher->submit(std::move(request),
                                   [&outcomes](ControlOutcome outcome) {
                                     outcomes.push_back(std::move(outcome));
                                   }));
    application.queue().drain(4096);
    EXPECT_EQ(outcomes.size(), 1u);
    return outcomes.at(0);
  };

  const ControlOutcome stopped_view =
      run(envelope("lifecycle.control", "avui://app/demo/view/metrics",
                   {{"action", "stop"}, {"reason", "operator closed metrics"}},
                   "lifecycle-view", std::nullopt, "internal", "internal"));
  ASSERT_TRUE(stopped_view.ok());
  EXPECT_EQ(*stopped_view.result, (nlohmann::json{{"action", "stop"},
                                                  {"from", "INACTIVE"},
                                                  {"to", "TERMINATED"}}));

  sessions.connect("worker", SessionAdapter::Mcp,
                   {"worker", "1", "stdio", "same-user"},
                   "trace-connect-worker");
  sessions.authenticate("worker", "trace-auth-worker");
  (void)sessions.activate("worker", {"2026-07-28"}, {}, "trace-active-worker");
  const std::string target = "avui://app/demo/session/worker";
  EXPECT_EQ(
      *run(envelope("lifecycle.control", target, {{"action", "pause"}},
                    "lifecycle-pause", std::nullopt, "internal", "internal"))
           .result,
      (nlohmann::json{
          {"action", "pause"}, {"from", "ACTIVE"}, {"to", "PAUSED"}}));
  EXPECT_EQ(
      *run(envelope("lifecycle.control", target, {{"action", "resume"}},
                    "lifecycle-resume", std::nullopt, "internal", "internal"))
           .result,
      (nlohmann::json{
          {"action", "resume"}, {"from", "PAUSED"}, {"to", "ACTIVE"}}));
  EXPECT_EQ(*run(envelope("lifecycle.control", target,
                          {{"action", "quarantine"}}, "lifecycle-quarantine",
                          std::nullopt, "internal", "internal"))
                 .result,
            (nlohmann::json{{"action", "quarantine"},
                            {"from", "ACTIVE"},
                            {"to", "QUARANTINED"}}));
  EXPECT_EQ(
      *run(envelope("lifecycle.control", target, {{"action", "stop"}},
                    "lifecycle-stop", std::nullopt, "internal", "internal"))
           .result,
      (nlohmann::json{{"action", "stop"},
                      {"from", "QUARANTINED"},
                      {"to", "DISCONNECTED"}}));
  EXPECT_FALSE(sessions.find("worker").has_value());

  std::size_t lifecycle_records = 0;
  for (const AuditRecord &record : audit.records()) {
    if (record.event == "lifecycle.control" && record.status == "succeeded") {
      ++lifecycle_records;
    }
  }
  EXPECT_EQ(lifecycle_records, 5u);
}

TEST_F(ControlDispatcherFixture,
       LifecycleControlStopsApplicationThroughOrderedShutdown) {
  application.set_step_hook("commit_first_frame", [](avui::Application &app) {
    app.confirm_first_frame_committed();
  });
  application.run_startup();
  ASSERT_EQ(application.state(), avui::AppState::RUNNING);
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("lifecycle.control", "avui://app/demo",
               {{"action", "stop"}, {"reason", "agent requested stop"}},
               "lifecycle-app-stop", std::nullopt, "internal", "internal"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].ok());
  EXPECT_EQ(*outcomes[0].result, (nlohmann::json{{"action", "stop"},
                                                 {"from", "RUNNING"},
                                                 {"to", "TERMINATED"}}));
  EXPECT_EQ(application.state(), avui::AppState::TERMINATED);
  EXPECT_EQ(application.shutdown_reason(), "agent requested stop");
  for (const std::string &step : avui::Application::shutdown_step_names()) {
    EXPECT_NE(std::find(application.executed_steps().begin(),
                        application.executed_steps().end(), step),
              application.executed_steps().end());
  }
}

TEST_F(ControlDispatcherFixture,
       LifecycleControlRequiresConsentAndCannotTargetIssuingSession) {
  using namespace avui::control;
  sessions.connect("controller", SessionAdapter::Mcp,
                   {"controller", "1", "stdio", "same-user"},
                   "trace-connect-controller");
  sessions.authenticate("controller", "trace-auth-controller");
  const std::string token =
      sessions
          .activate("controller", {"2026-07-28"}, {}, "trace-active-controller")
          .token.value;
  sessions.connect("target", SessionAdapter::Mcp,
                   {"target", "1", "stdio", "same-user"},
                   "trace-connect-target");
  sessions.authenticate("target", "trace-auth-target");
  (void)sessions.activate("target", {"2026-07-28"}, {}, "trace-active-target");

  std::vector<ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("lifecycle.control", "avui://app/demo/session/target",
               {{"action", "pause"}, {"reason", "operator review"}},
               "lifecycle-consent", std::nullopt, "controller", token),
      [&outcomes](ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code, ControlErrorCode::ConsentRequired);
  const auto request = approvals.find("control-1");
  ASSERT_TRUE(request.has_value());
  EXPECT_EQ(request->request.capability, "lifecycle.control");
  EXPECT_EQ(
      request->request.arguments,
      (nlohmann::json{{"action", "pause"}, {"reason", "operator review"}}));
  approvals.present("control-1");
  approvals.decide_operator("control-1", ApprovalVerdict::Allow,
                            ApprovalScope::Once);
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 2u);
  ASSERT_TRUE(outcomes.back().ok());
  EXPECT_EQ(outcomes.back().result->at("to"), "PAUSED");
  ASSERT_TRUE(sessions.find("target").has_value());
  EXPECT_EQ(sessions.find("target")->state, SessionState::Paused);

  std::vector<ControlOutcome> self;
  ASSERT_TRUE(dispatcher->submit(
      envelope("lifecycle.control", "avui://app/demo/session/controller",
               {{"action", "stop"}}, "lifecycle-self", std::nullopt,
               "controller", token),
      [&self](ControlOutcome outcome) { self.push_back(std::move(outcome)); }));
  ASSERT_EQ(self.size(), 1u);
  ASSERT_TRUE(self[0].error.has_value());
  EXPECT_EQ(self[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_FALSE(approvals.find("control-2").has_value());
  EXPECT_EQ(sessions.find("controller")->state, SessionState::Active);

  sessions.connect("recheck", SessionAdapter::Mcp,
                   {"recheck", "1", "stdio", "same-user"},
                   "trace-connect-recheck");
  sessions.authenticate("recheck", "trace-auth-recheck");
  (void)sessions.activate("recheck", {"2026-07-28"}, {},
                          "trace-active-recheck");
  const std::string recheck_target = "avui://app/demo/session/recheck";
  sessions.grant("controller", {GrantId::LifecycleControl, recheck_target});
  dispatcher->close();
  auto direct_policy = std::make_shared<CapabilityPolicyEngine>(
      [](const CapabilityPolicyRequest &request) {
        return request.authorization == AuthorizationResult::Granted
                   ? CapabilityPolicyDecision::granted()
                   : CapabilityPolicyDecision::denied();
      });
  dispatcher = std::make_unique<ControlDispatcher>(
      application.queue(), application.scheduler(), resolver, &sessions,
      &approvals, &audit, std::move(direct_policy));

  std::vector<ControlOutcome> revoked;
  ASSERT_TRUE(dispatcher->submit(
      envelope("lifecycle.control", recheck_target, {{"action", "pause"}},
               "lifecycle-revoked", std::nullopt, "controller", token),
      [&revoked](ControlOutcome outcome) {
        revoked.push_back(std::move(outcome));
      }));
  ASSERT_TRUE(sessions.revoke("controller", GrantId::LifecycleControl));
  application.queue().drain(4096);
  ASSERT_EQ(revoked.size(), 1u);
  ASSERT_TRUE(revoked[0].error.has_value());
  EXPECT_EQ(revoked[0].error->code, ControlErrorCode::CapabilityDenied);
  EXPECT_EQ(sessions.find("recheck")->state, SessionState::Active);

  sessions.grant("controller", {GrantId::LifecycleControl, recheck_target});
  std::vector<ControlOutcome> granted;
  ASSERT_TRUE(dispatcher->submit(
      envelope("lifecycle.control", recheck_target, {{"action", "pause"}},
               "lifecycle-granted", std::nullopt, "controller", token),
      [&granted](ControlOutcome outcome) {
        granted.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(granted.size(), 1u);
  ASSERT_TRUE(granted[0].ok());
  EXPECT_EQ(sessions.find("recheck")->state, SessionState::Paused);
}

TEST_F(ControlDispatcherFixture, InvalidArgumentsFailBeforeAdmission) {
  const std::size_t depth = application.queue().depth(avui::Lane::Internal);
  EXPECT_THROW(
      dispatcher->submit(envelope("inspect", "avui://app/demo", {{"depth", 1}}),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(envelope("list", "avui://app/demo", {{"pageSize", 0}}),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(envelope("get", "avui://app/demo/semantree/main",
                                  {{"depth", 1}}, "bad-get", std::nullopt,
                                  std::nullopt, "internal"),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(dispatcher->submit(envelope("list", "avui://app/demo",
                                           {{"cursor", std::string(257, '1')}}),
                                  [](avui::control::ControlOutcome) {}),
               avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(
          envelope("snapshot.capture", "avui://app/demo", {{"force", true}}),
          [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(envelope("snapshot.restore", "avui://app/demo", {}),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(dispatcher->submit(
                   envelope("snapshot.restore", "avui://app/demo",
                            {{"snapshot", "avui://app/other/snapshot/snap-1"}}),
                   [](avui::control::ControlOutcome) {}),
               avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(envelope("lifecycle.control", "avui://app/demo", {}),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(dispatcher->submit(envelope("lifecycle.control",
                                           "avui://app/demo/view/main",
                                           {{"action", "pause"}}),
                                  [](avui::control::ControlOutcome) {}),
               avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(envelope("lifecycle.control",
                                  "avui://app/demo/session/missing",
                                  {{"action", "stop"}, {"extra", true}}),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth);
}

TEST_F(ControlDispatcherFixture, CloseCancelsPendingWithOriginalCorrelation) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(
      dispatcher->submit(envelope("inspect", "avui://app/demo", {}, "closing"),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  dispatcher->close();
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(outcomes[0].id, "closing");
  EXPECT_EQ(outcomes[0].trace_id, "trace-closing");
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::OperationCancelled);
  application.queue().drain(4096);
  EXPECT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(dispatcher->counters().cancelled_on_close, 1u);
}

TEST_F(ControlDispatcherFixture, BackpressureAndCompletionFailureAreContained) {
  std::size_t rejected_completions = 0;
  for (std::size_t index = 0; index < avui::lane_capacity(avui::Lane::Internal);
       ++index) {
    ASSERT_EQ(application.queue().post(
                  {[] {}, avui::Lane::Internal, "", false, 0, false}),
              avui::PostResult::Accepted);
  }
  EXPECT_FALSE(dispatcher->submit(
      envelope("inspect", "avui://app/demo", {}, "rejected"),
      [&rejected_completions](avui::control::ControlOutcome) {
        ++rejected_completions;
      }));
  EXPECT_EQ(dispatcher->counters().rejected, 1u);
  EXPECT_EQ(rejected_completions, 0u);
  std::vector<avui::control::AuditRecord> rejected_audit;
  for (const auto &record : audit.records()) {
    if (record.trace_id == "trace-rejected") {
      rejected_audit.push_back(record);
    }
  }
  ASSERT_EQ(rejected_audit.size(), 2u);
  EXPECT_EQ(rejected_audit[0].event, "operation.invoke");
  EXPECT_EQ(rejected_audit[1].event, "operation.result");
  EXPECT_EQ(rejected_audit[1].error_code, "operation.cancelled");
  while (application.queue().depth(avui::Lane::Internal) != 0) {
    application.queue().drain(4096);
  }

  ASSERT_TRUE(
      dispatcher->submit(envelope("inspect", "avui://app/demo", {}, "callback"),
                         [](avui::control::ControlOutcome) {
                           throw std::runtime_error("consumer failed");
                         }));
  application.queue().drain(4096);
  EXPECT_EQ(dispatcher->counters().completed, 1u);
  EXPECT_EQ(dispatcher->counters().completion_failures, 1u);
}

} // namespace

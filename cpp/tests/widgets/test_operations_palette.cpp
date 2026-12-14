// Cross-object operations catalog — file 09 §10.5.3, AVUI-AGT-023.
#include <gtest/gtest.h>

#include <algorithm>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/data/manager.hpp>
#include <avui/data/providers.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/choice_surfaces.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/operations_palette.hpp>

namespace avui::widgets::test {
namespace {

const nlohmann::json* record(const OperationsPaletteProjection& projection,
                             std::string_view id) {
    const auto found =
        std::find_if(projection.records.begin(), projection.records.end(),
                     [id](const nlohmann::json& item) {
                         return item.value("id", "") == id;
                     });
    return found == projection.records.end() ? nullptr : &*found;
}

TEST(OperationsPalette,
     SharedQueryProjectsCommandsProvidersWidgetsReasonsArgumentsAndRecent) {
    VirtualClock clock;
    Application application("operations", clock);
    EventEmitter emitter{[&] { return application.next_sequence(); }, clock,
                         "operations-test"};
    commands::CommandRegistry commands{emitter};
    ASSERT_TRUE(commands.register_command(
        "app.run", "Run task",
        {commands::ArgField{"count", commands::ArgKind::Integer, true}},
        commands::CommandExposure::safe()));
    ASSERT_TRUE(commands.register_command(
        "app.blocked", "Deploy safely", {}, commands::CommandExposure::safe()));
    ASSERT_TRUE(commands.register_command("app.secret", "Internal only"));
    commands.add_handler("app.run", commands::HandlerTier::Application, "",
                         nullptr, [](const commands::CommandContext&) {
                             return commands::CommandResult::completed();
                         });
    commands.add_handler(
        "app.blocked", commands::HandlerTier::Application, "",
        [](const commands::CommandContext&) { return false; },
        [](const commands::CommandContext&) {
            return commands::CommandResult::completed();
        },
        [](const commands::CommandContext&) {
            return "missing capability process.execute";
        });
    ASSERT_TRUE(commands.register_alias("run-now", "app.run", {{"count", 2}},
                                        {}, "Run now", "configured shortcut",
                                        commands::CommandExposure::provider(
                                            "metrics")));

    data::ProviderManager providers(application);
    data::ProviderConfig provider_config;
    provider_config.id = "metrics";
    providers.add(std::make_unique<data::StaticProvider>(provider_config, 42));

    WidgetTree::Config tree_config;
    tree_config.queue = &application.queue();
    tree_config.commands = &commands;
    WidgetTree tree(std::move(tree_config));
    WidgetConfig label_config;
    label_config.id = "status";
    auto label = std::make_unique<Label>(label_config);
    label->assign_tag("user:critical", tags::Provenance::Code);
    Label* target = label.get();
    tree.mount_root(std::move(label));
    application.drain(4096);

    OperationsPaletteCatalog catalog(commands, &providers, &tree,
                                     OperationsPaletteOptions{2, 128});
    commands::CommandContext context;
    context.target = target;
    context.view_id = "main";
    context.scope_id = "main";

    OperationsPaletteProjection commands_only =
        catalog.project("operation:command", context);
    ASSERT_TRUE(commands_only.ok());
    EXPECT_EQ(commands_only.command_count, 3u);
    EXPECT_EQ(commands_only.records.size(), 3u);
    const nlohmann::json* blocked =
        record(commands_only, "command:app.blocked");
    ASSERT_NE(blocked, nullptr);
    EXPECT_EQ(blocked->at("disabled"), true);
    EXPECT_EQ(blocked->at("disabled_reason"),
              "missing capability process.execute");
    const nlohmann::json* run = record(commands_only, "command:app.run");
    ASSERT_NE(run, nullptr);
    EXPECT_EQ(run->at("argument_schema").at(0).at("kind"), "integer");
    EXPECT_EQ(run->at("argument_schema").at(0).at("required"), true);
    const nlohmann::json* alias = record(commands_only, "command:run-now");
    ASSERT_NE(alias, nullptr);
    EXPECT_EQ(alias->at("argument_schema").at(0).at("kind"), "integer");
    EXPECT_EQ(alias->at("command_args").at("count"), 2);

    // Local-only commands never surface as palette candidates
    // (AVUI-CMD-010).
    EXPECT_EQ(record(commands_only, "command:app.secret"), nullptr);

    const OperationsPaletteProjection provider =
        catalog.project("#metrics", context);
    ASSERT_TRUE(provider.ok());
    ASSERT_EQ(provider.records.size(), 1u);
    EXPECT_EQ(provider.records.front().at("kind"), "provider");
    EXPECT_EQ(provider.records.front().at("label"),
              "Provider · metrics [created]");

    const OperationsPaletteProjection by_tag =
        catalog.project("user:critical", context);
    ASSERT_TRUE(by_tag.ok());
    ASSERT_EQ(by_tag.records.size(), 1u);
    EXPECT_EQ(by_tag.records.front().at("id"), "widget:status");
    const OperationsPaletteProjection by_type =
        catalog.project("type:Label", context);
    ASSERT_TRUE(by_type.ok());
    ASSERT_EQ(by_type.records.size(), 1u);
    EXPECT_EQ(by_type.records.front().at("kind"), "widget");

    const OperationsPaletteProjection invalid = catalog.project("(", context);
    EXPECT_FALSE(invalid.ok());
    EXPECT_TRUE(invalid.records.empty());
    EXPECT_FALSE(invalid.diagnostics.empty());

    EXPECT_EQ(commands.invoke("app.run", {{"count", 1}}, context).status,
              commands::CommandStatus::Completed);
    const OperationsPaletteProjection recent = catalog.project("", context);
    ASSERT_FALSE(recent.records.empty());
    EXPECT_EQ(recent.records.front().at("id"), "command:app.run");
    EXPECT_EQ(recent.records.front().at("recent"), true);
    EXPECT_EQ(catalog.recent_commands(), (std::vector<std::string>{"app.run"}));

    data::KeyedListModel model("operations", "id");
    const OperationsPaletteProjection populated =
        catalog.populate(model, "operation:provider", context);
    ASSERT_TRUE(populated.ok());
    EXPECT_EQ(model.size(), 1u);
    EXPECT_EQ(model.at(0).at("id"), "provider:metrics");

    WidgetConfig palette_config;
    palette_config.id = "operations-palette";
    CommandPalette palette(palette_config);
    OperationsPaletteBinding binding(catalog, palette, [&] { return context; });
    palette.set_filter("#metrics");
    ASSERT_TRUE(binding.last_projection().ok());
    EXPECT_TRUE(palette.model_pre_filtered());
    EXPECT_EQ(palette.visible_item_count(), 1u);
    EXPECT_EQ(palette.model().at(0).at("id"), "provider:metrics");
    palette.set_filter("operation:command");
    EXPECT_EQ(palette.visible_item_count(), 3u);
    palette.set_filter("(");
    EXPECT_FALSE(binding.last_projection().ok());
    EXPECT_EQ(palette.visible_item_count(), 0u);

    WidgetConfig failed_palette_config;
    failed_palette_config.id = "failed-operations-palette";
    CommandPalette failed_palette(failed_palette_config);
    EXPECT_THROW(OperationsPaletteBinding failed_binding(
                     catalog, failed_palette,
                     []() -> commands::CommandContext {
                         throw std::runtime_error("context unavailable");
                     }),
                 std::runtime_error);
    EXPECT_FALSE(failed_palette.model_pre_filtered());

    OperationsPaletteCatalog bounded(commands, &providers, &tree,
                                     OperationsPaletteOptions{0, 2});
    const OperationsPaletteProjection limited = bounded.project("", context);
    EXPECT_EQ(limited.records.size(), 2u);
    EXPECT_TRUE(limited.truncated);
    EXPECT_EQ(limited.overflow_count, 3u);
}

TEST(OperationsPalette,
     CapabilitySearchRoutesConsentBeforeAuditedInvocation) {
    VirtualClock clock;
    Application application("guarded-operations", clock);
    EventEmitter emitter{[&] { return application.next_sequence(); }, clock,
                         "guarded-operations"};
    commands::CommandRegistry commands{emitter};
    ASSERT_TRUE(commands.register_command(
        "deploy.apply", "Deploy release",
        {commands::ArgField{"environment", commands::ArgKind::String, true},
         commands::ArgField{"token", commands::ArgKind::String, false, true}},
        commands::CommandExposure::safe(), {"process.execute"}));
    std::vector<nlohmann::json> received;
    commands.add_handler(
        "deploy.apply", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext& context) {
            received.push_back(context.args);
            return commands::CommandResult::completed();
        });
    ASSERT_TRUE(commands.register_alias(
        "deploy-production", "deploy.apply", {{"environment", "production"}},
        {}, {}, {}, commands::CommandExposure::safe(), {"network.http"}));
    EXPECT_EQ(commands.effective_capabilities("deploy-production"),
              (std::vector<std::string>{"network.http", "process.execute"}));

    control::AuditLog audit;
    control::ApprovalRegistryOptions approval_options;
    approval_options.trusted = true;
    control::ApprovalRegistry approvals(
        "avui://app/guarded-operations", application.scheduler(), emitter, {},
        approval_options, &audit);
    OperationsPaletteCommandPolicy policy(
        commands, "avui://app/guarded-operations", approvals, audit, {},
        [] { return "session-1"; });
    OperationsPaletteCatalog catalog(commands, nullptr, nullptr, {}, &policy);
    const OperationsPaletteProjection projection =
        catalog.project("capability:process.execute");
    ASSERT_EQ(projection.records.size(), 2u);
    const nlohmann::json* direct =
        record(projection, "command:deploy.apply");
    ASSERT_NE(direct, nullptr);
    EXPECT_EQ(direct->at("disabled"), false);
    EXPECT_EQ(direct->at("capabilities"),
              nlohmann::json::array({"process.execute"}));
    EXPECT_EQ(direct->at("unmet_capabilities"),
              nlohmann::json::array({"process.execute"}));
    EXPECT_EQ(direct->at("capability_warning"),
              "approval required: process.execute");

    const std::string secret = "must-not-be-retained";
    const commands::CommandResult pending = policy.invoke(
        "deploy.apply", {{"environment", "staging"}, {"token", secret}}, {});
    EXPECT_EQ(pending.status, commands::CommandStatus::Pending);
    EXPECT_TRUE(received.empty());
    const std::vector<std::string> pending_ids = approvals.pending_identifiers();
    ASSERT_EQ(pending_ids.size(), 1u);
    approvals.present(pending_ids.front());
    approvals.decide_operator(pending_ids.front(),
                              control::ApprovalVerdict::Allow,
                              control::ApprovalScope::Session);
    ASSERT_EQ(received.size(), 1u);
    EXPECT_EQ(received.front().at("token"), secret);

    std::vector<control::AuditRecord> operation_records;
    for (const control::AuditRecord& audit_record : audit.records()) {
        if (audit_record.event == "operation.invoke" ||
            audit_record.event == "operation.result") {
            operation_records.push_back(audit_record);
        }
    }
    ASSERT_EQ(operation_records.size(), 2u);
    EXPECT_EQ(operation_records[0].event, "operation.invoke");
    EXPECT_EQ(operation_records[1].event, "operation.result");
    EXPECT_EQ(operation_records[0].trace_id, pending.correlation_id);
    EXPECT_NE(std::find(operation_records[0].redaction_fields.begin(),
                        operation_records[0].redaction_fields.end(),
                        "arguments.token"),
              operation_records[0].redaction_fields.end());

    const commands::CommandResult again = policy.invoke(
        "deploy.apply", {{"environment", "staging"}, {"token", secret}}, {});
    EXPECT_EQ(again.status, commands::CommandStatus::Completed);
    EXPECT_EQ(received.size(), 2u);
    EXPECT_TRUE(approvals.pending_identifiers().empty());
}

TEST(OperationsPalette,
     PolicyBoundsAuthoritySanitizesFailuresAndWithdrawsOwnedApproval) {
  VirtualClock clock;
  Application application("policy-close", clock);
  EventEmitter emitter{[&] { return application.next_sequence(); }, clock,
                       "policy-close"};
  commands::CommandRegistry commands{emitter};
  ASSERT_TRUE(commands.register_command("deploy.apply", "Deploy", {},
                                        commands::CommandExposure::local_only(),
                                        {"process.execute"}));
  commands.add_handler("deploy.apply", commands::HandlerTier::Application, "",
                       nullptr, [](const commands::CommandContext &) {
                         return commands::CommandResult::completed();
                       });
  ASSERT_TRUE(commands.register_command("unsafe.fail", "Fail"));
  commands.add_handler(
      "unsafe.fail", commands::HandlerTier::Application, "", nullptr,
      [](const commands::CommandContext &) -> commands::CommandResult {
        throw std::runtime_error("\x1b]52;clipboard\x07" +
                                 std::string(2'000, 'x'));
      });

  control::AuditLog audit;
  control::ApprovalRegistryOptions approval_options;
  approval_options.trusted = true;
  control::ApprovalRegistry approvals("avui://app/policy-close",
                                      application.scheduler(), emitter, {},
                                      approval_options, &audit);

  std::set<std::string> excessive_grants;
  for (std::size_t index = 0; index < 65; ++index) {
    excessive_grants.insert("capability." + std::to_string(index));
  }
  EXPECT_THROW(
      OperationsPaletteCommandPolicy(commands, "avui://app/policy-close",
                                     approvals, audit, excessive_grants),
      std::invalid_argument);
  EXPECT_THROW(OperationsPaletteCommandPolicy(commands, "avui://app/other",
                                              approvals, audit),
               std::invalid_argument);

  OperationsPaletteCommandPolicy policy(commands, "avui://app/policy-close",
                                        approvals, audit, {},
                                        [] { return "session-close"; });
  const commands::CommandResult failure = policy.invoke("unsafe.fail", {}, {});
  EXPECT_EQ(failure.status, commands::CommandStatus::Failed);
  EXPECT_LE(failure.error.size(), 1'024u);
  EXPECT_EQ(failure.error.find('\x1b'), std::string::npos);

  const commands::CommandResult pending = policy.invoke("deploy.apply", {}, {});
  ASSERT_EQ(pending.status, commands::CommandStatus::Pending);
  ASSERT_EQ(approvals.pending_identifiers().size(), 1u);

  policy.close();

  EXPECT_TRUE(approvals.pending_identifiers().empty());
  const std::vector<control::AuditRecord> records = audit.records();
  const auto cancelled = std::find_if(
      records.begin(), records.end(), [&](const control::AuditRecord &item) {
        return item.event == "operation.result" &&
               item.trace_id == pending.correlation_id;
      });
  ASSERT_NE(cancelled, records.end());
  EXPECT_EQ(cancelled->status, "cancelled");
  ASSERT_TRUE(cancelled->error_code.has_value());
  EXPECT_EQ(*cancelled->error_code, "command.cancelled");
  policy.close();
}

TEST(OperationsPalette,
     CatalogAndBindingRejectConflictsAndPreserveCallerInvoker) {
  VirtualClock clock;
  Application application("binding-owner", clock);
  EventEmitter emitter{[&] { return application.next_sequence(); }, clock,
                       "binding-owner"};
  commands::CommandRegistry commands{emitter};
  OperationsPaletteCatalog catalog(commands);

  data::KeyedListModel wrong_key("wrong-key", "key");
  EXPECT_THROW(catalog.populate(wrong_key, ""), std::invalid_argument);

  WidgetConfig refresh_config;
  refresh_config.id = "refresh-conflict";
  CommandPalette refresh_conflict(refresh_config);
  refresh_conflict.set_model_refresh([] {});
  EXPECT_THROW(OperationsPaletteBinding(catalog, refresh_conflict),
               std::invalid_argument);
  EXPECT_TRUE(refresh_conflict.has_model_refresh());
  EXPECT_FALSE(refresh_conflict.model_pre_filtered());

  WidgetConfig owner_config;
  owner_config.id = "binding-owner";
  CommandPalette owner_palette(owner_config);
  owner_palette.set_command_invoker(
      [](std::string_view, nlohmann::json, commands::CommandContext) {
        return commands::CommandResult::completed();
      });
  {
    OperationsPaletteBinding binding(catalog, owner_palette);
    EXPECT_TRUE(owner_palette.has_command_invoker());
    EXPECT_TRUE(owner_palette.has_model_refresh());
  }
  EXPECT_TRUE(owner_palette.has_command_invoker());
  EXPECT_FALSE(owner_palette.has_model_refresh());
}

} // namespace
} // namespace avui::widgets::test

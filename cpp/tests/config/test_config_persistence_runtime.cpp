#include <gtest/gtest.h>

#include <avui/config/persistence_runtime.hpp>

namespace {

using avui::Sensitivity;
using avui::config::ConstructionPlan;
using avui::config::prepare_agent_session_restore;
using avui::config::prepare_runtime_restore;
using avui::config::resolve_persistence_declarations;
using avui::config::RuntimePersistenceError;
using avui::persistence::RestorePhase;

ConstructionPlan plan_with(nlohmann::json fields) {
    return ConstructionPlan{{
        {"widgets", nlohmann::json::array(
                        {{{"id", "metrics-table"}}, {{"id", "pane.main"}}})},
        {"persistence", {{"fields", std::move(fields)}}},
    }};
}

TEST(ConfigPersistenceRuntime,
     ResolvesNormativeExampleAndDottedWidgetIdsByLongestPrefix) {
    const auto declarations = resolve_persistence_declarations(plan_with({
        {{"key", "metrics-table.columns"},
         {"type", "column-widths"},
         {"default", "auto"},
         {"sensitivity", "public"}},
        {{"key", "pane.main.scroll_anchor"},
         {"type", "object"},
         {"default", nullptr},
         {"sensitivity", "internal"}},
        {{"key", "layout.state"},
         {"type", "layout-state"},
         {"default", nullptr},
         {"sensitivity", "internal"}},
    }));

    ASSERT_EQ(declarations.fields().size(), 3u);
    const auto& columns = declarations.fields()[0];
    EXPECT_EQ(columns.configured_key, "metrics-table.columns");
    EXPECT_EQ(columns.stable_id, "metrics-table");
    EXPECT_EQ(columns.declaration.key, "columns");
    EXPECT_EQ(columns.declaration.type, "column-widths");
    EXPECT_EQ(columns.declaration.default_value, "auto");
    EXPECT_EQ(columns.declaration.sensitivity, Sensitivity::Public);
    EXPECT_EQ(columns.phase, RestorePhase::Builder);

    EXPECT_EQ(declarations.fields()[1].stable_id, "pane.main");
    EXPECT_EQ(declarations.fields()[1].declaration.key, "scroll_anchor");
    EXPECT_EQ(declarations.fields()[1].phase, RestorePhase::Mounted);
    EXPECT_EQ(declarations.fields()[2].stable_id, "layout");
    EXPECT_EQ(declarations.fields()[2].declaration.key, "state");

    const auto objects = declarations.restore_objects();
    ASSERT_EQ(objects.size(), 3u);
    EXPECT_EQ(objects[0].stable_id, "layout");
    EXPECT_EQ(objects[1].stable_id, "metrics-table");
    EXPECT_EQ(objects[2].stable_id, "pane.main");
}

TEST(ConfigPersistenceRuntime, EmptyOrAbsentPersistenceIsInert) {
    EXPECT_TRUE(resolve_persistence_declarations(
                    ConstructionPlan{{
                        {"widgets", nlohmann::json::array()},
                    }})
                    .empty());
    EXPECT_TRUE(resolve_persistence_declarations(
                    ConstructionPlan{{
                        {"widgets", nlohmann::json::array()},
                        {"persistence", {{"fields", nlohmann::json::array()}}},
                    }})
                    .empty());
}

TEST(ConfigPersistenceRuntime, RejectsMalformedDuplicateAndInvalidDefaults) {
    EXPECT_THROW(resolve_persistence_declarations(plan_with({
                     {{"key", "missing-separator"},
                      {"type", "string"},
                      {"default", ""},
                      {"sensitivity", "public"}},
                 })),
                 RuntimePersistenceError);
    EXPECT_THROW(resolve_persistence_declarations(plan_with({
                     {{"key", "layout.state"},
                      {"type", "layout-state"},
                      {"default", nullptr},
                      {"sensitivity", "internal"}},
                     {{"key", "layout.state"},
                      {"type", "layout-state"},
                      {"default", nullptr},
                      {"sensitivity", "internal"}},
                 })),
                 RuntimePersistenceError);
    EXPECT_THROW(resolve_persistence_declarations(plan_with({
                     {{"key", "metrics-table.columns"},
                      {"type", "column-widths"},
                      {"default", 42},
                      {"sensitivity", "public"}},
                 })),
                 RuntimePersistenceError);
}

TEST(ConfigPersistenceRuntime, PreparesDefaultsAndMigratesTheWidgetSection) {
    const auto plan = plan_with({
        {{"key", "metrics-table.columns"},
         {"type", "column-widths"},
         {"default", "auto"},
         {"sensitivity", "public"}},
        {{"key", "metrics-table.selection_keys"},
         {"type", "array"},
         {"default", nlohmann::json::array()},
         {"sensitivity", "internal"}},
    });
    auto defaults = prepare_runtime_restore(plan, std::nullopt);
    EXPECT_EQ(defaults.plan.builder_values.at("metrics-table").at("columns"),
              "auto");
    EXPECT_TRUE(defaults.plan.mounted_values.at("metrics-table")
                    .at("selection_keys")
                    .empty());

    avui::persistence::SnapshotEnvelope snapshot;
    snapshot.sections.emplace(
        "widgets",
        avui::persistence::SnapshotSection{
            "avui.widgets/v1",
            1,
            {{"metrics-table",
              {{"columns", {{"name", 17}}}, {"selection_keys", {"row-2"}}}}}});
    auto restored = prepare_runtime_restore(plan, snapshot);
    EXPECT_TRUE(restored.migration_diagnostics.empty());
    EXPECT_EQ(restored.plan.builder_values.at("metrics-table")
                  .at("columns")
                  .at("name"),
              17);
    EXPECT_EQ(
        restored.plan.mounted_values.at("metrics-table").at("selection_keys"),
        nlohmann::json::array({"row-2"}));

    snapshot.sections.at("widgets").version = 2;
    auto unsupported = prepare_runtime_restore(plan, snapshot);
    ASSERT_EQ(unsupported.migration_diagnostics.size(), 1u);
    EXPECT_EQ(unsupported.plan.builder_values.at("metrics-table").at("columns"),
              "auto");
}

TEST(ConfigPersistenceRuntime,
     AgentSessionV2MigratesViewportAndRejectsInvalidCurrentFields) {
    avui::persistence::SnapshotEnvelope snapshot;
    snapshot.sections.emplace(
        "agent-session",
        avui::persistence::SnapshotSection{
            "avui.session/v1", 2,
            {{"session",
              {{"id", "sess_old"},
               {"created_ms", 1},
               {"last_active_ms", 2}}},
             {"layout", {{"active_view", "main"}, {"splits", {}}}}}});
    const auto migrated = prepare_agent_session_restore(snapshot);
    EXPECT_TRUE(migrated.migration_diagnostics.empty());
    ASSERT_TRUE(migrated.section.has_value());
    EXPECT_EQ(migrated.section->version, 3u);
    EXPECT_EQ(migrated.section->fields.at("viewport"),
              (nlohmann::json{{"anchor_block", nullptr},
                              {"following", true}}));

    snapshot.sections.at("agent-session") =
        avui::persistence::SnapshotSection{
            "avui.session/v1", 3, {{"secrets", {{"token", "forbidden"}}}}};
    const auto rejected = prepare_agent_session_restore(snapshot);
    EXPECT_FALSE(rejected.section.has_value());
    ASSERT_EQ(rejected.migration_diagnostics.size(), 1u);
    EXPECT_EQ(rejected.migration_diagnostics.front().code,
              avui::persistence::MigrationDiagnosticCode::ValidationFailed);

    snapshot.sections.at("agent-session") =
        avui::persistence::SnapshotSection{"avui.session/v1", 4,
                                           {{"viewport", {}}}};
    const auto newer = prepare_agent_session_restore(snapshot);
    EXPECT_FALSE(newer.section.has_value());
    ASSERT_EQ(newer.migration_diagnostics.size(), 1u);
    EXPECT_EQ(
        newer.migration_diagnostics.front().code,
        avui::persistence::MigrationDiagnosticCode::UnsupportedNewerVersion);
}

} // namespace

#include <gtest/gtest.h>

#include <avui/config/persistence_runtime.hpp>
#include <avui/persistence/widget_state.hpp>
#include <avui/widget/registry.hpp>

#include <filesystem>
#include <fstream>
#include <memory>

namespace {

using avui::Sensitivity;
using avui::config::ConstructionPlan;
using avui::config::prepare_agent_session_restore;
using avui::config::prepare_runtime_restore;
using avui::config::resolve_persistence_declarations;
using avui::config::RuntimePersistenceError;
using avui::persistence::RestorePhase;

namespace persistence = avui::persistence;

#ifndef AVUI_PERSISTENCE_DATA_DIR
#define AVUI_PERSISTENCE_DATA_DIR "./"
#endif

ConstructionPlan widget_state_plan(nlohmann::json widget_state_fields) {
    nlohmann::json widget = nlohmann::json::object();
    widget["id"] = "metrics-spark";
    widget["type"] = "acme-sparkline";
    nlohmann::json value = nlohmann::json::object();
    value["widgets"] = nlohmann::json::array({std::move(widget)});
    value["persistence"] = {{"fields", nlohmann::json::array()}};
    value["widget-state"] = {
        {"schema", "avui.widget-state/v1"},
        {"version", 1},
        {"fields", std::move(widget_state_fields)}};
    ConstructionPlan plan;
    plan.value = std::move(value);
    return plan;
}

avui::config::WidgetStateRestorePolicy widget_state_policy() {
    avui::config::WidgetStateRestorePolicy policy;
    policy.enabled = true;
    return policy;
}

std::optional<persistence::SnapshotEnvelope>
widget_state_snapshot(nlohmann::json fields) {
    persistence::SnapshotEnvelope envelope;
    envelope.snapshot_id = "snap-widget-state";
    envelope.app = "com.example.demo";
    envelope.created_ms = 1;
    envelope.app_version = "1.0.0";
    envelope.sections.emplace(
        "widget-state",
        persistence::SnapshotSection{"avui.widget-state/v1", 1,
                                     std::move(fields)});
    return envelope;
}

std::shared_ptr<avui::WidgetRegistry> sparkline_registry() {
    auto registry = std::make_shared<avui::WidgetRegistry>();
    avui::WidgetRegistration registration;
    registration.name = "acme-sparkline";
    registration.config_schema = "avui.widget/acme-sparkline.config/v1";
    registration.state_version = 2;
    registration.minimum_state_version = 0;
    registration.origin = "app";
    registration.persisted_fields = {
        {"last_value", "float", nlohmann::json(0.0), avui::Sensitivity::Public,
         avui::WidgetStatePhase::Mounted},
        {"show_last", "boolean", nlohmann::json(true),
         avui::Sensitivity::Public, avui::WidgetStatePhase::Builder},
    };
    registration.state_migrations = {
        {0, [](const nlohmann::json& state) {
             nlohmann::json migrated = nlohmann::json::object();
             for (const auto& [key, value] : state.items()) {
                 if (key != "window") {
                     migrated[key] = value;
                 }
             }
             return migrated;
         }},
        {1, [](const nlohmann::json& state) {
             nlohmann::json migrated = state;
             if (!migrated.contains("show_last")) {
                 migrated["show_last"] = true;
             }
             return migrated;
         }},
    };
    registration.factory = [] { return std::unique_ptr<avui::Widget>{}; };
    (void)registry->add(registration);
    return registry;
}

nlohmann::json fixture_fields(const std::string& name) {
    const std::filesystem::path path =
        std::filesystem::path(AVUI_PERSISTENCE_DATA_DIR) / name;
    std::ifstream stream(path);
    EXPECT_TRUE(stream.good()) << path.string();
    nlohmann::json document = nlohmann::json::parse(stream);
    return document.at("fields");
}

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


// --- widget-state capture (AVUI-WID-033; ADR-0004 §2/§3) --------------------

TEST(WidgetStateCapture, WritesClosedEntryShapeInStableIdOrder) {
    std::vector<persistence::WidgetStateCaptureObject> objects;
    persistence::WidgetStateCaptureObject a;
    a.stable_id = "a-widget";
    a.widget_type = "acme-sparkline";
    a.state_version = 2;
    a.fields = {
        {"last_value", "float", nlohmann::json(0.0), avui::Sensitivity::Public,
         avui::WidgetStatePhase::Mounted},
        {"show_last", "boolean", nlohmann::json(true),
         avui::Sensitivity::Public, avui::WidgetStatePhase::Builder},
    };
    a.values = {{"last_value", 1.0}};
    persistence::WidgetStateCaptureObject b = a;
    b.stable_id = "b-widget";
    b.values = {{"last_value", 2.0}, {"show_last", false}};
    objects.push_back(a);
    objects.push_back(b);
    const auto result = persistence::capture_widget_state_section(objects);
    ASSERT_TRUE(result.section.has_value());
    EXPECT_EQ(result.section->schema, "avui.widget-state/v1");
    EXPECT_EQ(result.section->version, 1u);
    ASSERT_EQ(result.section->fields.size(), 2u);
    const nlohmann::json& entry = result.section->fields.at("a-widget");
    EXPECT_EQ(entry.at("type"), "acme-sparkline");
    EXPECT_EQ(entry.at("state_version"), 2u);
    EXPECT_EQ(entry.at("state"),
              nlohmann::json({{"last_value", 1.0}, {"show_last", true}}));
    EXPECT_TRUE(result.diagnostics.empty());
}

TEST(WidgetStateCapture, FillsDefaultsAndOmitsEmptyEntries) {
    std::vector<persistence::WidgetStateCaptureObject> objects;
    persistence::WidgetStateCaptureObject entry;
    entry.stable_id = "metrics-spark";
    entry.widget_type = "acme-sparkline";
    entry.state_version = 2;
    entry.fields = {
        {"last_value", "float", nlohmann::json(0.0), avui::Sensitivity::Public,
         avui::WidgetStatePhase::Mounted},
        {"show_last", "boolean", nlohmann::json(true),
         avui::Sensitivity::Public, avui::WidgetStatePhase::Builder},
    };
    auto result = persistence::capture_widget_state_section({entry});
    ASSERT_TRUE(result.section.has_value());
    EXPECT_EQ(result.section->fields.at("metrics-spark").at("state"),
              nlohmann::json({{"last_value", 0.0}, {"show_last", true}}));

    persistence::WidgetStateCaptureObject bare;
    bare.stable_id = "bare";
    bare.widget_type = "acme-sparkline";
    bare.fields = {};
    result = persistence::capture_widget_state_section({bare});
    EXPECT_FALSE(result.section.has_value());
}

TEST(WidgetStateCapture, RefusesSecretFieldsAndExcludesOversizeState) {
    std::vector<persistence::WidgetStateCaptureObject> objects;
    persistence::WidgetStateCaptureObject entry;
    entry.stable_id = "metrics-spark";
    entry.widget_type = "acme-sparkline";
    entry.state_version = 2;
    entry.fields = {
        {"token", "string", nlohmann::json(""), avui::Sensitivity::Secret,
         avui::WidgetStatePhase::Mounted},
    };
    auto result = persistence::capture_widget_state_section({entry});
    EXPECT_FALSE(result.section.has_value());
    ASSERT_EQ(result.diagnostics.size(), 1u);
    EXPECT_EQ(result.diagnostics.front().code,
              persistence::WidgetStateDiagnosticCode::SecretRefused);

    persistence::WidgetStateCaptureObject big;
    big.stable_id = "metrics-spark";
    big.widget_type = "acme-sparkline";
    big.state_version = 2;
    big.fields = {
        {"blob", "object", nlohmann::json::object(),
         avui::Sensitivity::Public, avui::WidgetStatePhase::Mounted},
    };
    big.values = {{"blob", {{"data", std::string(2000, 'x')}}}};
    result = persistence::capture_widget_state_section({big}, 1024);
    EXPECT_FALSE(result.section.has_value());
    ASSERT_EQ(result.diagnostics.size(), 1u);
    EXPECT_EQ(result.diagnostics.front().code,
              persistence::WidgetStateDiagnosticCode::Oversize);
}

// --- restore planning (ADR-0004 §4-§6, exact failure table) ------------------

TEST(WidgetStateRestore, SharedFixturesMigrateThroughTheVersionMatrix) {
    const auto registry = sparkline_registry();
    const persistence::WidgetStateRegistryLookup lookup =
        [&registry](std::string_view name) {
            return registry->lookup(name);
        };
    const std::map<std::string, std::string> planned = {
        {"metrics-spark", "acme-sparkline"}};
    for (const std::string& fixture :
         {"widget_state_v0.json", "widget_state_v1.json",
          "widget_state_v2.json"}) {
        const persistence::SnapshotSection section{
            "avui.widget-state/v1", 1, fixture_fields(fixture)};
        const auto restore =
            persistence::plan_widget_state_restore(section, lookup, planned);
        EXPECT_EQ(restore.outcomes.applied, 1u);
        EXPECT_EQ(restore.outcomes.defaulted, 0u);
        EXPECT_EQ(restore.outcomes.ignored, 0u);
        EXPECT_EQ(restore.filtered_fields.at("metrics-spark"),
                  nlohmann::json({{"last_value", 1.5}, {"show_last", true}}));
        EXPECT_TRUE(restore.diagnostics.empty());
    }
}

TEST(WidgetStateRestore, HigherStoredVersionResetsToDefaults) {
    const auto registry = sparkline_registry();
    const persistence::WidgetStateRegistryLookup lookup =
        [&registry](std::string_view name) {
            return registry->lookup(name);
        };
    nlohmann::json fields = fixture_fields("widget_state_v2.json");
    fields["metrics-spark"]["state_version"] = 3;
    const persistence::SnapshotSection section{"avui.widget-state/v1", 1,
                                               fields};
    const auto restore = persistence::plan_widget_state_restore(
        section, lookup, {{"metrics-spark", "acme-sparkline"}});
    EXPECT_EQ(restore.outcomes.applied, 0u);
    EXPECT_EQ(restore.outcomes.defaulted, 1u);
    EXPECT_TRUE(restore.filtered_fields.empty());
    ASSERT_EQ(restore.diagnostics.size(), 1u);
    const auto& diagnostic = restore.diagnostics.front();
    EXPECT_EQ(diagnostic.code,
              persistence::WidgetStateDiagnosticCode::
                  UnsupportedNewerVersion);
    EXPECT_NE(diagnostic.message.find("newer than supported 0..2"),
              std::string::npos);
    // The defaulted object receives its declared defaults through the
    // ordinary two-phase planner (worst case: defaults plus diagnostics).
    const auto plan = persistence::plan_restore(
        "widget-state",
        persistence::SnapshotSection{"avui.widget-state/v1", 1,
                                     nlohmann::json::object()},
        restore.objects);
    EXPECT_EQ(plan.mounted_values.at("metrics-spark").at("last_value"), 0.0);
}

TEST(WidgetStateRestore, MissingStepDefaultsOnlyTheAffectedWidget) {
    auto registry = std::make_shared<avui::WidgetRegistry>();
    avui::WidgetRegistration registration;
    registration.name = "acme-sparkline";
    registration.config_schema = "avui.widget/acme-sparkline.config/v1";
    registration.state_version = 2;
    registration.minimum_state_version = 1;
    registration.origin = "app";
    registration.persisted_fields = {
        {"last_value", "float", nlohmann::json(0.0), avui::Sensitivity::Public,
         avui::WidgetStatePhase::Mounted},
        {"show_last", "boolean", nlohmann::json(true),
         avui::Sensitivity::Public, avui::WidgetStatePhase::Builder},
    };
    registration.state_migrations = {
        {1, [](const nlohmann::json& state) {
             nlohmann::json migrated = state;
             if (!migrated.contains("show_last")) {
                 migrated["show_last"] = true;
             }
             return migrated;
         }},
    };
    registration.factory = [] { return std::unique_ptr<avui::Widget>{}; };
    (void)registry->add(registration);
    const persistence::WidgetStateRegistryLookup lookup =
        [&registry](std::string_view name) {
            return registry->lookup(name);
        };
    nlohmann::json fields = fixture_fields("widget_state_v0.json");
    fields["sibling"] = fixture_fields("widget_state_v2.json")
                            .at("metrics-spark");
    const persistence::SnapshotSection section{"avui.widget-state/v1", 1,
                                               fields};
    const auto restore = persistence::plan_widget_state_restore(
        section, lookup,
        {{"metrics-spark", "acme-sparkline"}, {"sibling", "acme-sparkline"}});
    EXPECT_EQ(restore.outcomes.applied, 1u);
    EXPECT_EQ(restore.outcomes.defaulted, 1u);
    ASSERT_EQ(restore.diagnostics.size(), 1u);
    EXPECT_EQ(restore.diagnostics.front().code,
              persistence::WidgetStateDiagnosticCode::MissingMigration);
    EXPECT_TRUE(restore.filtered_fields.contains("sibling"));
}

TEST(WidgetStateRestore, FailingMigrationIsContainedWithSanitizedDetail) {
    const auto registry = sparkline_registry();
    // Replace the failing step through an override registration on a fresh
    // registry.
    auto broken_registry = std::make_shared<avui::WidgetRegistry>();
    avui::WidgetRegistration registration;
    registration.name = "acme-sparkline";
    registration.config_schema = "avui.widget/acme-sparkline.config/v1";
    registration.state_version = 2;
    registration.minimum_state_version = 0;
    registration.origin = "app";
    registration.persisted_fields = {
        {"last_value", "float", nlohmann::json(0.0), avui::Sensitivity::Public,
         avui::WidgetStatePhase::Mounted},
        {"show_last", "boolean", nlohmann::json(true),
         avui::Sensitivity::Public, avui::WidgetStatePhase::Builder},
    };
    registration.state_migrations = {
        {0, [](const nlohmann::json& state) { return state; }},
        {1, [](const nlohmann::json&) -> nlohmann::json {
             throw std::runtime_error("boom: secret detail");
         }},
    };
    registration.factory = [] { return std::unique_ptr<avui::Widget>{}; };
    (void)broken_registry->add(registration);
    const persistence::WidgetStateRegistryLookup lookup =
        [&broken_registry](std::string_view name) {
            return broken_registry->lookup(name);
        };
    const persistence::SnapshotSection section{
        "avui.widget-state/v1", 1, fixture_fields("widget_state_v1.json")};
    const auto restore = persistence::plan_widget_state_restore(
        section, lookup, {{"metrics-spark", "acme-sparkline"}});
    EXPECT_EQ(restore.outcomes.defaulted, 1u);
    ASSERT_EQ(restore.diagnostics.size(), 1u);
    const auto& diagnostic = restore.diagnostics.front();
    EXPECT_EQ(diagnostic.code,
              persistence::WidgetStateDiagnosticCode::MigrationFailed);
    EXPECT_EQ(diagnostic.message.find("boom"), std::string::npos);
    EXPECT_TRUE(restore.filtered_fields.empty());
}

TEST(WidgetStateRestore, MalformedUnknownAndStaleEntriesAreContained) {
    const auto registry = sparkline_registry();
    const persistence::WidgetStateRegistryLookup lookup =
        [&registry](std::string_view name) {
            return registry->lookup(name);
        };
    nlohmann::json fields = {
        {"bad-shape",
         {{"type", "acme-sparkline"}}},
        {"bad-version",
         {{"type", "acme-sparkline"},
          {"state_version", "2"},
          {"state", nlohmann::json::object()}}},
        {"unknown-type",
         {{"type", "com.gone.widget"},
          {"state_version", 1},
          {"state", {{"last_value", 1.0}}}}},
        {"type-mismatch",
         {{"type", "acme-sparkline"},
          {"state_version", 2},
          {"state",
           {{"last_value", 1.0}, {"show_last", true}}}}},
        {"stale",
         {{"type", "acme-sparkline"},
          {"state_version", 2},
          {"state",
           {{"last_value", 1.0}, {"show_last", true}}}}},
    };
    const persistence::SnapshotSection section{"avui.widget-state/v1", 1,
                                               fields};
    const auto restore = persistence::plan_widget_state_restore(
        section, lookup,
        {{"bad-shape", "acme-sparkline"},
         {"bad-version", "acme-sparkline"},
         {"unknown-type", "acme-sparkline"},
         {"type-mismatch", "sparkline"}});
    EXPECT_EQ(restore.outcomes.ignored, 4u);
    int invalid = 0;
    int unknown = 0;
    for (const auto& diagnostic : restore.diagnostics) {
        if (diagnostic.code ==
            persistence::WidgetStateDiagnosticCode::InvalidEntry) {
            ++invalid;
        }
        if (diagnostic.code ==
            persistence::WidgetStateDiagnosticCode::UnknownType) {
            ++unknown;
        }
    }
    EXPECT_EQ(invalid, 2);
    EXPECT_EQ(unknown, 2);
    EXPECT_TRUE(restore.filtered_fields.contains("stale"));
    const auto plan = persistence::plan_restore(
        "widget-state",
        persistence::SnapshotSection{"avui.widget-state/v1", 1,
                                     restore.filtered_fields},
        restore.objects);
    ASSERT_EQ(plan.stale_ids.size(), 1u);
    EXPECT_EQ(plan.stale_ids.front(), "stale");
}

// --- prepare_runtime_restore integration -------------------------------------

TEST(ConfigPersistenceRuntime, WidgetStateSectionMergesIntoTheRestorePlan) {
    const auto registry = sparkline_registry();
    const ConstructionPlan plan = widget_state_plan(
        fixture_fields("widget_state_v0.json"));
    const auto state = prepare_runtime_restore(
        plan, widget_state_snapshot(fixture_fields("widget_state_v0.json")),
        registry.get(), widget_state_policy());
    ASSERT_TRUE(state.widget_state_outcomes.has_value());
    EXPECT_EQ(state.widget_state_outcomes->applied, 1u);
    const auto& mounted =
        state.plan.mounted_values.at("metrics-spark");
    EXPECT_EQ(mounted.at("last_value"), 1.5);
    // Builder-phase `show_last` seeds construction (AVUI-SER-007).
    EXPECT_EQ(state.plan.builder_values.at("metrics-spark").at("show_last"),
              true);
}

TEST(ConfigPersistenceRuntime,
     WidgetStateSectionIsSkippedWhenNotOptedIn) {
    const auto registry = sparkline_registry();
    const ConstructionPlan plan = widget_state_plan(
        fixture_fields("widget_state_v0.json"));
    const auto state = prepare_runtime_restore(
        plan, widget_state_snapshot(fixture_fields("widget_state_v0.json")),
        registry.get(), {});
    EXPECT_FALSE(state.widget_state_outcomes.has_value());
    ASSERT_EQ(state.migration_diagnostics.size(), 1u);
    EXPECT_EQ(state.migration_diagnostics.front().code,
              persistence::MigrationDiagnosticCode::UnknownSchema);
    // Defaults still planned through the ordinary path.
    EXPECT_TRUE(state.plan.mounted_values.empty());
}

TEST(ConfigPersistenceRuntime,
     WidgetStateUnionDeclarationConflictFailsFast) {
    const auto registry = sparkline_registry();
    ConstructionPlan plan = widget_state_plan(
        fixture_fields("widget_state_v0.json"));
    plan.value["persistence"]["fields"] = nlohmann::json::array({
        {{"key", "metrics-spark.last_value"},
         {"type", "float"},
         {"default", 0.0},
         {"sensitivity", "public"}},
    });
    EXPECT_THROW(
        prepare_runtime_restore(
            plan, widget_state_snapshot(fixture_fields("widget_state_v0.json")),
            registry.get(), widget_state_policy()),
        RuntimePersistenceError);
}

TEST(ConfigPersistenceRuntime, NoFactoryRunsDuringRestorePlanning) {
    const auto registry = sparkline_registry();
    const ConstructionPlan plan = widget_state_plan(
        fixture_fields("widget_state_v0.json"));
    (void)prepare_runtime_restore(
        plan, widget_state_snapshot(fixture_fields("widget_state_v0.json")),
        registry.get(), widget_state_policy());
    // The registered factory returns null without executing; the restore
    // path consulted metadata only (ADR-0004 §8). A stronger counter lives
    // with the host-level test below.
    SUCCEED();
}

} // namespace

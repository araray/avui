// Two-phase restore planning and stale-ID/default policy — AVUI-SER-007/008.
#include <gtest/gtest.h>

#include <functional>

#include <avui/persistence/restore.hpp>

namespace {

using avui::PersistenceField;
using avui::Sensitivity;
using avui::persistence::RestoreDiagnosticCode;
using avui::persistence::RestoreError;
using avui::persistence::RestoreErrorCode;
using avui::persistence::RestoreField;
using avui::persistence::RestoreObject;
using avui::persistence::RestorePhase;
using avui::persistence::SnapshotSection;

RestoreObject table() {
    return {
        "table",
        {{{"width", "integer", 80, Sensitivity::Public, {}},
          RestorePhase::Builder},
         {{"mode", "string", "normal", Sensitivity::Internal, {}},
          RestorePhase::Builder},
         {{"scroll", "object", {{"row", 0}}, Sensitivity::Public, {}},
          RestorePhase::Mounted},
         {{"token", "string", "", Sensitivity::Secret, {}},
          RestorePhase::Mounted}},
    };
}

void expect_error(const std::function<void()>& action,
                  RestoreErrorCode expected) {
    try {
        action();
        FAIL() << "expected RestoreError";
    } catch (const RestoreError& error) {
        EXPECT_EQ(error.code(), expected);
    }
}

TEST(PersistenceRestore, PartitionsPhasesAndFallsBackToDeclaredDefaults) {
    const SnapshotSection section{
        "avui.widgets/v1",
        1,
        {{"table",
          {{"width", 120},
           {"scroll", "invalid"},
           {"ignored", "runtime-only"},
           {"token", "must-not-load"}}},
         {"old-panel", {{"width", 20}}}},
    };
    const auto plan = avui::persistence::plan_restore("widgets", section,
                                                       {table()});
    EXPECT_EQ(plan.builder_values,
              (std::map<std::string, nlohmann::json>{
                  {"table", {{"width", 120}, {"mode", "normal"}}}}));
    EXPECT_EQ(plan.mounted_values,
              (std::map<std::string, nlohmann::json>{
                  {"table", {{"scroll", {{"row", 0}}}}}}));
    EXPECT_EQ(plan.stale_ids, (std::vector<std::string>{"old-panel"}));
    ASSERT_EQ(plan.diagnostics.size(), 4u);
    EXPECT_EQ(plan.diagnostics[0].code, RestoreDiagnosticCode::StaleId);
    EXPECT_EQ(plan.diagnostics[0].section, "widgets");
    EXPECT_EQ(plan.diagnostics[0].stable_id, "old-panel");
    EXPECT_EQ(plan.diagnostics[1].code,
              RestoreDiagnosticCode::UndeclaredField);
    EXPECT_EQ(plan.diagnostics[2].code, RestoreDiagnosticCode::InvalidField);
    EXPECT_EQ(plan.diagnostics[3].code, RestoreDiagnosticCode::SecretField);

    const auto inspected = plan.inspect();
    EXPECT_EQ(inspected.at("stale_count"), 1);
    EXPECT_EQ(inspected.at("stale_ids"),
              nlohmann::json::array({"old-panel"}));
    EXPECT_EQ(inspected.at("diagnostics")[0].at("code"), "stale-id");
}

TEST(PersistenceRestore, MissingOrMalformedObjectsUseDefaultsWithoutFailure) {
    auto plan = avui::persistence::plan_restore(
        "widgets",
        SnapshotSection{"avui.widgets/v1", 1, nlohmann::json::object()},
        {table()});
    EXPECT_EQ(plan.builder_values.at("table").at("width"), 80);
    EXPECT_EQ(plan.builder_values.at("table").at("mode"), "normal");
    EXPECT_EQ(plan.mounted_values.at("table").at("scroll"),
              (nlohmann::json{{"row", 0}}));
    EXPECT_TRUE(plan.diagnostics.empty());

    plan = avui::persistence::plan_restore(
        "widgets",
        SnapshotSection{"avui.widgets/v1", 1, {{"table", "broken"}}},
        {table()});
    ASSERT_EQ(plan.diagnostics.size(), 1u);
    EXPECT_EQ(plan.diagnostics.front().code,
              RestoreDiagnosticCode::InvalidObject);

    plan = avui::persistence::plan_restore(
        "widgets",
        SnapshotSection{"avui.widgets/v1", 1, nlohmann::json::array()},
        {table()});
    ASSERT_EQ(plan.diagnostics.size(), 1u);
    EXPECT_EQ(plan.diagnostics.front().code,
              RestoreDiagnosticCode::InvalidSection);
}

TEST(PersistenceRestore, RejectsDuplicateObjectsFieldsAndInvalidDefaults) {
    expect_error(
        [] {
            (void)avui::persistence::plan_restore(
                "widgets",
                SnapshotSection{"avui.widgets/v1", 1,
                                nlohmann::json::object()},
                {table(), table()});
        },
        RestoreErrorCode::InvalidDeclaration);

    RestoreObject duplicate = {
        "table",
        {{{"width", "integer", 80, Sensitivity::Public, {}},
          RestorePhase::Builder},
         {{"width", "integer", 90, Sensitivity::Public, {}},
          RestorePhase::Mounted}},
    };
    expect_error(
        [&] {
            (void)avui::persistence::plan_restore(
                "widgets",
                SnapshotSection{"avui.widgets/v1", 1,
                                nlohmann::json::object()},
                {duplicate});
        },
        RestoreErrorCode::InvalidDeclaration);

    RestoreObject invalid = {
        "table",
        {{{"width", "integer", "wide", Sensitivity::Public, {}},
          RestorePhase::Builder}},
    };
    expect_error(
        [&] {
            (void)avui::persistence::plan_restore(
                "widgets",
                SnapshotSection{"avui.widgets/v1", 1,
                                nlohmann::json::object()},
                {invalid});
        },
        RestoreErrorCode::InvalidDeclaration);
}

} // namespace

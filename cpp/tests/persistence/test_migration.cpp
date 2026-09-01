// Versioned snapshot section migration — AVUI-SER-006.
#include <gtest/gtest.h>

#include <stdexcept>
#include <string>
#include <vector>

#include <avui/persistence/migration.hpp>

namespace {

using avui::persistence::MigrationDiagnosticCode;
using avui::persistence::MigrationError;
using avui::persistence::MigrationErrorCode;
using avui::persistence::SectionMigrationRegistry;
using avui::persistence::SnapshotSection;

SectionMigrationRegistry registry(std::vector<std::string>* calls = nullptr) {
    SectionMigrationRegistry result;
    result.register_section(
        "avui.session/v1", 1, 3, [](const nlohmann::json& fields) {
            return fields.is_object() && fields.contains("follow") &&
                   fields.at("follow").is_boolean() &&
                   fields.contains("history") &&
                   fields.at("history").is_array();
        });
    result.register_migration(
        "avui.session/v1", 1,
        [calls](const nlohmann::json& fields) {
            if (calls != nullptr) {
                calls->push_back("1->2");
            }
            nlohmann::json output = fields;
            output["history"] = nlohmann::json::array({output.at("draft")});
            output.erase("draft");
            return output;
        });
    result.register_migration(
        "avui.session/v1", 2,
        [calls](const nlohmann::json& fields) {
            if (calls != nullptr) {
                calls->push_back("2->3");
            }
            nlohmann::json output = fields;
            output["follow"] = true;
            return output;
        });
    return result;
}

TEST(PersistenceMigration, AppliesAdjacentChainAndValidatesCurrentSchema) {
    std::vector<std::string> calls;
    SectionMigrationRegistry migrations = registry(&calls);
    const SnapshotSection original{"avui.session/v1", 1, {{"draft", "hello"}}};
    const auto result = migrations.migrate("agent-session", original);
    ASSERT_TRUE(result.ready());
    ASSERT_TRUE(result.section.has_value());
    EXPECT_EQ(result.section->version, 3u);
    EXPECT_EQ(result.section->fields,
              (nlohmann::json{{"history", {"hello"}}, {"follow", true}}));
    EXPECT_TRUE(result.diagnostics.empty());
    EXPECT_EQ(calls, (std::vector<std::string>{"1->2", "2->3"}));
    EXPECT_EQ(original.version, 1u);
    EXPECT_EQ(original.fields, (nlohmann::json{{"draft", "hello"}}));
}

TEST(PersistenceMigration, SkipsNewerSectionWithNamedSupportedRange) {
    const auto result = registry().migrate(
        "agent-session",
        SnapshotSection{"avui.session/v1", 4, {{"history", {}}, {"follow", true}}});
    EXPECT_FALSE(result.ready());
    ASSERT_EQ(result.diagnostics.size(), 1u);
    const auto& diagnostic = result.diagnostics.front();
    EXPECT_EQ(diagnostic.code,
              MigrationDiagnosticCode::UnsupportedNewerVersion);
    EXPECT_EQ(diagnostic.section, "agent-session");
    EXPECT_EQ(diagnostic.version, 4u);
    EXPECT_EQ(diagnostic.minimum_supported, 1u);
    EXPECT_EQ(diagnostic.current_supported, 3u);
    EXPECT_NE(diagnostic.message.find("agent-session"), std::string::npos);
    EXPECT_NE(diagnostic.message.find("4"), std::string::npos);
    EXPECT_NE(diagnostic.message.find("1..3"), std::string::npos);
}

TEST(PersistenceMigration, MissingFailedAndInvalidMigrationsExposeNoState) {
    SectionMigrationRegistry missing;
    missing.register_section("avui.session/v1", 1, 2,
                             [](const auto&) { return true; });
    auto result = missing.migrate(
        "session", SnapshotSection{"avui.session/v1", 1, {{"draft", "safe"}}});
    EXPECT_FALSE(result.ready());
    EXPECT_EQ(result.diagnostics.front().code,
              MigrationDiagnosticCode::MissingMigration);

    SectionMigrationRegistry failed;
    failed.register_section("avui.session/v1", 1, 2,
                            [](const auto&) { return true; });
    failed.register_migration("avui.session/v1", 1, [](const auto&) -> nlohmann::json {
        throw std::runtime_error("boom");
    });
    result = failed.migrate(
        "session", SnapshotSection{"avui.session/v1", 1, {{"draft", "safe"}}});
    EXPECT_FALSE(result.ready());
    EXPECT_EQ(result.diagnostics.front().code,
              MigrationDiagnosticCode::MigrationFailed);

    SectionMigrationRegistry invalid = registry();
    result = invalid.migrate(
        "session", SnapshotSection{"avui.session/v1", 3, {{"history", {}}}});
    EXPECT_FALSE(result.ready());
    EXPECT_EQ(result.diagnostics.front().code,
              MigrationDiagnosticCode::ValidationFailed);
}

TEST(PersistenceMigration, RegistrationIsClosedAndAdjacent) {
    SectionMigrationRegistry migrations;
    migrations.register_section("avui.session/v1", 1, 2,
                                [](const auto&) { return true; });
    try {
        migrations.register_section("avui.session/v1", 1, 2,
                                    [](const auto&) { return true; });
        FAIL() << "expected MigrationError";
    } catch (const MigrationError& error) {
        EXPECT_EQ(error.code(), MigrationErrorCode::DuplicateRegistration);
    }
    try {
        migrations.register_migration("avui.session/v1", 2,
                                      [](const auto& value) { return value; });
        FAIL() << "expected MigrationError";
    } catch (const MigrationError& error) {
        EXPECT_EQ(error.code(), MigrationErrorCode::InvalidRegistration);
    }
}

} // namespace

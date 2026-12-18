// Versioned per-section snapshot migrations — AVUI-SER-006.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/persistence/snapshot.hpp>

namespace avui::persistence {

enum class MigrationErrorCode : std::uint8_t {
    InvalidRegistration,
    DuplicateRegistration,
};

const char* to_string(MigrationErrorCode code) noexcept;

class MigrationError : public Error {
public:
    MigrationError(MigrationErrorCode code, std::string message);
    MigrationErrorCode code() const noexcept { return code_; }

private:
    MigrationErrorCode code_;
};

enum class MigrationDiagnosticCode : std::uint8_t {
    UnknownSchema,
    UnsupportedOlderVersion,
    UnsupportedNewerVersion,
    MissingMigration,
    MigrationFailed,
    ValidationFailed,
};

const char* to_string(MigrationDiagnosticCode code) noexcept;

struct MigrationDiagnostic {
    MigrationDiagnosticCode code = MigrationDiagnosticCode::ValidationFailed;
    std::string section;
    std::string schema;
    std::uint64_t version = 0;
    std::uint64_t minimum_supported = 0;
    std::uint64_t current_supported = 0;
    std::string message;
};

struct MigrationResult {
    std::optional<SnapshotSection> section;
    std::vector<MigrationDiagnostic> diagnostics;

    bool ready() const noexcept { return section.has_value(); }
};

using SectionMigrator =
    std::function<nlohmann::json(const nlohmann::json& fields)>;
using SectionValidator =
    std::function<bool(const nlohmann::json& fields)>;

class SectionMigrationRegistry {
public:
    void register_section(std::string schema, std::uint64_t minimum_version,
                          std::uint64_t current_version,
                          SectionValidator validator);
    void register_migration(std::string_view schema,
                            std::uint64_t from_version,
                            SectionMigrator migrator);

    MigrationResult migrate(std::string_view section_name,
                            const SnapshotSection& section) const;

    std::size_t size() const noexcept { return definitions_.size(); }

private:
    struct Definition {
        std::uint64_t minimum_version = 1;
        std::uint64_t current_version = 1;
        SectionValidator validator;
        std::map<std::uint64_t, SectionMigrator> migrations;
    };

    std::map<std::string, Definition> definitions_;
};

} // namespace avui::persistence

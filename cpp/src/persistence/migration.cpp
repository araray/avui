#include <avui/persistence/migration.hpp>

#include <limits>
#include <utility>

namespace avui::persistence {
namespace {

constexpr std::uint64_t kMaxVersion =
    static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max());

[[noreturn]] void fail(MigrationErrorCode code, std::string message) {
    throw MigrationError(code, std::move(message));
}

bool valid_name(std::string_view value) {
    return !value.empty() && value.size() <= 256 &&
           value.find('\0') == std::string_view::npos;
}

MigrationResult skipped(MigrationDiagnosticCode code,
                        std::string_view section_name,
                        std::string_view schema, std::uint64_t version,
                        std::uint64_t minimum, std::uint64_t current,
                        std::string message) {
    MigrationResult result;
    result.diagnostics.push_back(MigrationDiagnostic{
        code, std::string(section_name), std::string(schema), version, minimum,
        current, std::move(message)});
    return result;
}

bool exact_snapshot_fields(std::string_view schema, std::uint64_t version,
                           const nlohmann::json& fields) {
    try {
        const SnapshotEnvelope probe{
            "migration-validation",
            "migration-validation",
            0,
            "migration-validation",
            {{"section", SnapshotSection{std::string(schema), version,
                                          fields}}},
        };
        (void)snapshot_to_json(probe);
        return true;
    } catch (const SnapshotError&) {
        return false;
    }
}

} // namespace

const char* to_string(MigrationErrorCode code) noexcept {
    switch (code) {
    case MigrationErrorCode::InvalidRegistration:
        return "invalid-registration";
    case MigrationErrorCode::DuplicateRegistration:
        return "duplicate-registration";
    }
    return "invalid-registration";
}

MigrationError::MigrationError(MigrationErrorCode code, std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "io.persistence_error";
        options.category = ErrorCategory::Io;
        options.scope = ErrorScope::Provider;
        options.remediation = "Correct the snapshot or storage operation and retry safely.";
        return options;
    }()), code_(code) {}

const char* to_string(MigrationDiagnosticCode code) noexcept {
    switch (code) {
    case MigrationDiagnosticCode::UnknownSchema:
        return "unknown-schema";
    case MigrationDiagnosticCode::UnsupportedOlderVersion:
        return "unsupported-older-version";
    case MigrationDiagnosticCode::UnsupportedNewerVersion:
        return "unsupported-newer-version";
    case MigrationDiagnosticCode::MissingMigration:
        return "missing-migration";
    case MigrationDiagnosticCode::MigrationFailed:
        return "migration-failed";
    case MigrationDiagnosticCode::ValidationFailed:
        return "validation-failed";
    }
    return "validation-failed";
}

void SectionMigrationRegistry::register_section(
    std::string schema, std::uint64_t minimum_version,
    std::uint64_t current_version, SectionValidator validator) {
    if (!valid_name(schema) || minimum_version == 0 ||
        minimum_version > current_version || current_version > kMaxVersion ||
        !validator) {
        fail(MigrationErrorCode::InvalidRegistration,
             "snapshot section registration is invalid");
    }
    const auto [position, inserted] = definitions_.emplace(
        std::move(schema),
        Definition{minimum_version, current_version, std::move(validator), {}});
    (void)position;
    if (!inserted) {
        fail(MigrationErrorCode::DuplicateRegistration,
             "snapshot section schema is already registered");
    }
}

void SectionMigrationRegistry::register_migration(
    std::string_view schema, std::uint64_t from_version,
    SectionMigrator migrator) {
    const auto found = definitions_.find(std::string(schema));
    if (found == definitions_.end() || !migrator || from_version == 0 ||
        from_version < found->second.minimum_version ||
        from_version >= found->second.current_version) {
        fail(MigrationErrorCode::InvalidRegistration,
             "snapshot section migration registration is invalid");
    }
    const auto [position, inserted] = found->second.migrations.emplace(
        from_version, std::move(migrator));
    (void)position;
    if (!inserted) {
        fail(MigrationErrorCode::DuplicateRegistration,
             "snapshot section migration step is already registered");
    }
}

MigrationResult SectionMigrationRegistry::migrate(
    std::string_view section_name, const SnapshotSection& section) const {
    if (!valid_name(section_name)) {
        return skipped(MigrationDiagnosticCode::ValidationFailed, section_name,
                       section.schema, section.version, 0, 0,
                       "snapshot section name is invalid");
    }
    const auto found = definitions_.find(section.schema);
    if (found == definitions_.end()) {
        return skipped(MigrationDiagnosticCode::UnknownSchema, section_name,
                       section.schema, section.version, 0, 0,
                       "snapshot section '" + std::string(section_name) +
                           "' uses unregistered schema '" + section.schema +
                           "'");
    }
    const Definition& definition = found->second;
    if (section.version > definition.current_version) {
        return skipped(
            MigrationDiagnosticCode::UnsupportedNewerVersion, section_name,
            section.schema, section.version, definition.minimum_version,
            definition.current_version,
            "snapshot section '" + std::string(section_name) + "' version " +
                std::to_string(section.version) + " is newer than supported " +
                std::to_string(definition.minimum_version) + ".." +
                std::to_string(definition.current_version));
    }
    if (section.version < definition.minimum_version) {
        return skipped(
            MigrationDiagnosticCode::UnsupportedOlderVersion, section_name,
            section.schema, section.version, definition.minimum_version,
            definition.current_version,
            "snapshot section '" + std::string(section_name) + "' version " +
                std::to_string(section.version) + " is older than supported " +
                std::to_string(definition.minimum_version) + ".." +
                std::to_string(definition.current_version));
    }

    nlohmann::json fields = section.fields;
    for (std::uint64_t version = section.version;
         version < definition.current_version; ++version) {
        const auto migration = definition.migrations.find(version);
        if (migration == definition.migrations.end()) {
            return skipped(
                MigrationDiagnosticCode::MissingMigration, section_name,
                section.schema, version, definition.minimum_version,
                definition.current_version,
                "snapshot section '" + std::string(section_name) +
                    "' has no migration from version " +
                    std::to_string(version) + " to " +
                    std::to_string(version + 1));
        }
        try {
            fields = migration->second(fields);
        } catch (const std::exception&) {
            return skipped(
                MigrationDiagnosticCode::MigrationFailed, section_name,
                section.schema, version, definition.minimum_version,
                definition.current_version,
                "snapshot section '" + std::string(section_name) +
                    "' migration failed from version " +
                    std::to_string(version) + " to " +
                    std::to_string(version + 1));
        } catch (...) {
            return skipped(
                MigrationDiagnosticCode::MigrationFailed, section_name,
                section.schema, version, definition.minimum_version,
                definition.current_version,
                "snapshot section '" + std::string(section_name) +
                    "' migration failed from version " +
                    std::to_string(version) + " to " +
                    std::to_string(version + 1));
        }
    }

    bool valid = exact_snapshot_fields(section.schema,
                                       definition.current_version, fields);
    if (valid) {
        try {
            valid = definition.validator(fields);
        } catch (...) {
            valid = false;
        }
    }
    if (!valid) {
        return skipped(
            MigrationDiagnosticCode::ValidationFailed, section_name,
            section.schema, definition.current_version,
            definition.minimum_version, definition.current_version,
            "snapshot section '" + std::string(section_name) +
                "' failed current-schema validation after migration");
    }

    MigrationResult result;
    result.section = SnapshotSection{section.schema,
                                     definition.current_version,
                                     std::move(fields)};
    return result;
}

} // namespace avui::persistence

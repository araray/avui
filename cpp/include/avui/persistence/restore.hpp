// Two-phase snapshot restore planning and stale-ID accounting.
// AVUI-SER-007/008.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/persistence.hpp>
#include <avui/persistence/snapshot.hpp>

namespace avui::persistence {

enum class RestorePhase : std::uint8_t {
    Builder,
    Mounted,
};

const char* to_string(RestorePhase phase) noexcept;

struct RestoreField {
    PersistenceField declaration;
    RestorePhase phase = RestorePhase::Mounted;
};

struct RestoreObject {
    std::string stable_id;
    std::vector<RestoreField> fields;
};

enum class RestoreErrorCode : std::uint8_t {
    InvalidDeclaration,
};

const char* to_string(RestoreErrorCode code) noexcept;

class RestoreError : public Error {
public:
    RestoreError(RestoreErrorCode code, std::string message);
    RestoreErrorCode code() const noexcept { return code_; }

private:
    RestoreErrorCode code_;
};

enum class RestoreDiagnosticCode : std::uint8_t {
    StaleId,
    InvalidSection,
    InvalidObject,
    UndeclaredField,
    InvalidField,
    SecretField,
};

const char* to_string(RestoreDiagnosticCode code) noexcept;

struct RestoreDiagnostic {
    RestoreDiagnosticCode code = RestoreDiagnosticCode::InvalidField;
    std::string section;
    std::string stable_id;
    std::string field;
    std::string message;
};

struct RestorePlan {
    // Each map is stable ID -> declared field object.
    std::map<std::string, nlohmann::json> builder_values;
    std::map<std::string, nlohmann::json> mounted_values;
    std::vector<RestoreDiagnostic> diagnostics;
    std::vector<std::string> stale_ids;

    std::size_t stale_count() const noexcept { return stale_ids.size(); }
    nlohmann::json inspect() const;
};

RestorePlan plan_restore(std::string section_name,
                         const SnapshotSection& section,
                         const std::vector<RestoreObject>& objects);

} // namespace avui::persistence

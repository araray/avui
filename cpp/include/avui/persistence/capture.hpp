// Opt-in stable-ID persistence capture and sensitivity enforcement.
// AVUI-SER-002…004.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <functional>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/persistence.hpp>
#include <avui/persistence/snapshot.hpp>

namespace avui::persistence {

enum class CaptureErrorCode : std::uint8_t {
    InvalidDeclaration,
    InvalidValue,
    RedactorRequired,
    SecretValue,
    DuplicateStableId,
};

const char* to_string(CaptureErrorCode code) noexcept;

class CaptureError : public Error {
public:
    CaptureError(CaptureErrorCode code, std::string message);
    CaptureErrorCode code() const noexcept { return code_; }

private:
    CaptureErrorCode code_;
};

struct CaptureContext {
    std::string_view stable_id;
    const PersistenceField& field;
};

struct RedactionResult {
    bool excluded = false;
    nlohmann::json value = nullptr;

    static RedactionResult keep(nlohmann::json value);
    static RedactionResult exclude();
};

using Redactor = std::function<RedactionResult(
    const CaptureContext&, const nlohmann::json&)>;

struct PersistenceObject {
    std::string stable_id;
    std::vector<PersistenceField> declarations;
    std::map<std::string, nlohmann::json> values;
};

// Validate and detach a value against one declaration's exact JSON/domain
// type contract. Restore uses the same validator as capture so the two paths
// cannot drift.
nlohmann::json validate_declared_value(const PersistenceField& field,
                                       const nlohmann::json& value);

nlohmann::json capture_declared_fields(
    const PersistenceObject& object,
    const Redactor& redactor = {});

SnapshotSection capture_snapshot_section(
    std::string schema, std::uint64_t version,
    const std::vector<PersistenceObject>& objects,
    const Redactor& redactor = {});

} // namespace avui::persistence

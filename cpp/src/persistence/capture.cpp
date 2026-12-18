#include <avui/persistence/capture.hpp>
#include <avui/persistence/widget_state.hpp>

#include <cmath>
#include <cstddef>
#include <set>
#include <stdexcept>
#include <utility>

namespace avui::persistence {
namespace {

constexpr std::size_t kMaxJsonDepth = 64;
constexpr std::size_t kMaxJsonNodes = 100'000;

[[noreturn]] void fail(CaptureErrorCode code, std::string message) {
    throw CaptureError(code, std::move(message));
}

void validate_json(const nlohmann::json& value, std::size_t depth,
                   std::size_t& nodes) {
    ++nodes;
    if (depth > kMaxJsonDepth || nodes > kMaxJsonNodes) {
        fail(CaptureErrorCode::InvalidValue,
             "persistence value exceeds structural bounds");
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned() || value.is_string()) {
        return;
    }
    if (value.is_number_float()) {
        if (!std::isfinite(value.get<double>())) {
            fail(CaptureErrorCode::InvalidValue,
                 "persistence value must be finite");
        }
        return;
    }
    if (value.is_array()) {
        for (const auto& item : value) {
            validate_json(item, depth + 1, nodes);
        }
        return;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            (void)key;
            validate_json(item, depth + 1, nodes);
        }
        return;
    }
    fail(CaptureErrorCode::InvalidValue,
         "persistence value must contain only exact JSON values");
}

bool matches_type(const nlohmann::json& value, std::string_view type) {
    const bool supported =
        type == "string" || type == "integer" || type == "number" ||
        type == "boolean" || type == "object" || type == "array" ||
        type == "null" || type == "float" || type == "session-id" ||
        type == "string-ring" || type == "layout-state" ||
        type == "column-widths";
    if (!supported) {
        fail(CaptureErrorCode::InvalidDeclaration,
             "persistence field has an unsupported declared type");
    }
    // Null is the common "not yet available" sentinel for declared fields;
    // the recovered examples use it for session IDs, layout state, cursor keys,
    // and composer drafts.
    if (value.is_null()) {
        return true;
    }
    if (type == "string") {
        return value.is_string();
    }
    if (type == "integer") {
        return value.is_number_integer() || value.is_number_unsigned();
    }
    if (type == "number") {
        return value.is_number();
    }
    if (type == "boolean") {
        return value.is_boolean();
    }
    if (type == "object") {
        return value.is_object();
    }
    if (type == "array") {
        return value.is_array();
    }
    if (type == "null") {
        return false;
    }
    if (type == "float") {
        return value.is_number();
    }
    if (type == "session-id") {
        return value.is_string();
    }
    if (type == "string-ring") {
        if (!value.is_array()) {
            return false;
        }
        for (const auto& item : value) {
            if (!item.is_string()) {
                return false;
            }
        }
        return true;
    }
    if (type == "layout-state") {
        return value.is_object();
    }
    if (type == "column-widths") {
        return value.is_object() || (value.is_string() && value == "auto");
    }
    return false;
}

bool valid_sensitivity(Sensitivity sensitivity) {
    switch (sensitivity) {
    case Sensitivity::Public:
    case Sensitivity::Internal:
    case Sensitivity::Sensitive:
    case Sensitivity::Secret:
        return true;
    }
    return false;
}

nlohmann::json checked_value(const PersistenceField& field,
                             const nlohmann::json& value) {
    std::size_t nodes = 0;
    validate_json(value, 0, nodes);
    if (!matches_type(value, field.type)) {
        fail(CaptureErrorCode::InvalidValue,
             "persistence field value does not match its declared type");
    }
    return value;
}

void validate_stable_id(std::string_view value) {
    if (value.empty() || value.size() > 256 ||
        value.find('\0') != std::string_view::npos) {
        fail(CaptureErrorCode::InvalidDeclaration,
             "persistence stable ID must be non-empty bounded text");
    }
}

} // namespace

const char* to_string(CaptureErrorCode code) noexcept {
    switch (code) {
    case CaptureErrorCode::InvalidDeclaration:
        return "invalid-declaration";
    case CaptureErrorCode::InvalidValue:
        return "invalid-value";
    case CaptureErrorCode::RedactorRequired:
        return "redactor-required";
    case CaptureErrorCode::SecretValue:
        return "secret-value";
    case CaptureErrorCode::DuplicateStableId:
        return "duplicate-stable-id";
    }
    return "invalid-declaration";
}

CaptureError::CaptureError(CaptureErrorCode code, std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "io.persistence_error";
        options.category = ErrorCategory::Io;
        options.scope = ErrorScope::Provider;
        options.remediation = "Correct the snapshot or storage operation and retry safely.";
        return options;
    }()), code_(code) {}

RedactionResult RedactionResult::keep(nlohmann::json value) {
    std::size_t nodes = 0;
    validate_json(value, 0, nodes);
    return {false, std::move(value)};
}

RedactionResult RedactionResult::exclude() { return {true, nullptr}; }

nlohmann::json validate_declared_value(const PersistenceField& field,
                                       const nlohmann::json& value) {
    return checked_value(field, value);
}

nlohmann::json capture_declared_fields(const PersistenceObject& object,
                                       const Redactor& redactor) {
    validate_stable_id(object.stable_id);
    nlohmann::json output = nlohmann::json::object();
    std::set<std::string> seen;
    for (const PersistenceField& field : object.declarations) {
        if (field.key.empty() || field.key.size() > 256 ||
            field.key.find('\0') != std::string::npos ||
            !seen.insert(field.key).second) {
            fail(CaptureErrorCode::InvalidDeclaration,
                 "persistence fields require unique bounded keys");
        }
        if (field.type.empty() || field.type.size() > 128 ||
            field.type.find('\0') != std::string::npos) {
            fail(CaptureErrorCode::InvalidDeclaration,
                 "persistence fields require bounded type names");
        }
        if (!valid_sensitivity(field.sensitivity)) {
            fail(CaptureErrorCode::InvalidDeclaration,
                 "persistence field has an invalid sensitivity class");
        }
        const auto value = object.values.find(field.key);
        if (field.sensitivity == Sensitivity::Secret) {
            if (value != object.values.end()) {
                fail(CaptureErrorCode::SecretValue,
                     "secret value reached snapshot capture");
            }
            continue;
        }
        nlohmann::json selected = validate_declared_value(
            field, value == object.values.end() ? field.default_value
                                                : value->second);
        if (field.sensitivity == Sensitivity::Sensitive) {
            if (!redactor) {
                fail(CaptureErrorCode::RedactorRequired,
                     "sensitive persistence field requires redaction");
            }
            RedactionResult result =
                redactor(CaptureContext{object.stable_id, field}, selected);
            if (result.excluded) {
                continue;
            }
            selected = validate_declared_value(field, result.value);
        }
        output[field.key] = std::move(selected);
    }
    return output;
}

SnapshotSection capture_snapshot_section(
    std::string schema, std::uint64_t version,
    const std::vector<PersistenceObject>& objects, const Redactor& redactor) {
    nlohmann::json fields = nlohmann::json::object();
    std::set<std::string> stable_ids;
    for (const PersistenceObject& object : objects) {
        validate_stable_id(object.stable_id);
        if (!stable_ids.insert(object.stable_id).second) {
            fail(CaptureErrorCode::DuplicateStableId,
                 "duplicate persistence stable ID");
        }
        fields[object.stable_id] = capture_declared_fields(object, redactor);
    }
    return {std::move(schema), version, std::move(fields)};
}

} // namespace avui::persistence

namespace avui::persistence {
namespace {

bool widget_state_value_in_bounds(const nlohmann::json& value, std::size_t depth,
                                  std::size_t& nodes) {
    ++nodes;
    if (depth > kMaxWidgetStateDepth || nodes > kMaxJsonNodes) {
        return false;
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned() || value.is_string()) {
        return true;
    }
    if (value.is_number_float()) {
        return std::isfinite(value.get<double>());
    }
    if (value.is_array()) {
        for (const auto& item : value) {
            if (!widget_state_value_in_bounds(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            (void)key;
            if (!widget_state_value_in_bounds(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    return false;
}

} // namespace

const char* to_string(WidgetStateDiagnosticCode code) noexcept {
    switch (code) {
    case WidgetStateDiagnosticCode::UnknownType:
        return "unknown-type";
    case WidgetStateDiagnosticCode::UnsupportedNewerVersion:
        return "unsupported-newer-version";
    case WidgetStateDiagnosticCode::MissingMigration:
        return "missing-migration";
    case WidgetStateDiagnosticCode::MigrationFailed:
        return "migration-failed";
    case WidgetStateDiagnosticCode::InvalidEntry:
        return "invalid-entry";
    case WidgetStateDiagnosticCode::InvalidValue:
        return "invalid-value";
    case WidgetStateDiagnosticCode::Oversize:
        return "oversize";
    case WidgetStateDiagnosticCode::SecretRefused:
        return "secret-refused";
    case WidgetStateDiagnosticCode::EntryOverflow:
        return "entry-overflow";
    case WidgetStateDiagnosticCode::DeclarationConflict:
        return "declaration-conflict";
    }
    return "invalid-entry";
}

WidgetStateCaptureResult capture_widget_state_section(
    const std::vector<WidgetStateCaptureObject>& objects,
    std::size_t max_state_bytes, const Redactor& redactor) {
    if (max_state_bytes < kMinimumMaxWidgetStateBytes) {
        throw std::invalid_argument(
            "widget state byte ceiling must be at least 1024");
    }
    WidgetStateCaptureResult result;
    nlohmann::json fields = nlohmann::json::object();
    std::set<std::string> seen;
    bool overflowed = false;
    for (const WidgetStateCaptureObject& object : objects) {
        if (!seen.insert(object.stable_id).second) {
            fail(CaptureErrorCode::DuplicateStableId,
                 "duplicate widget state stable ID");
        }
        if (overflowed) {
            continue;
        }
        if (fields.size() >= kMaxWidgetStateEntries) {
            overflowed = true;
            result.diagnostics.push_back(
                {WidgetStateDiagnosticCode::EntryOverflow,
                 std::string(kWidgetStateSection), object.stable_id,
                 object.widget_type,
                 "widget-state section exceeded 4096 entries; further entries "
                 "were not captured"});
            continue;
        }
        nlohmann::json state = nlohmann::json::object();
        for (const WidgetPersistedField& field : object.fields) {
            if (field.sensitivity == Sensitivity::Secret) {
                result.diagnostics.push_back(
                    {WidgetStateDiagnosticCode::SecretRefused,
                     std::string(kWidgetStateSection), object.stable_id,
                     object.widget_type,
                     "secret-classified field '" + field.key +
                         "' is never persisted (AVUI-SER-004)"});
                continue;
            }
            const auto value = object.values.find(field.key);
            const PersistenceField declaration{field.key, field.type,
                                               field.default_value,
                                               field.sensitivity};
            nlohmann::json selected;
            try {
                selected = validate_declared_value(
                    declaration,
                    value == object.values.end() ? field.default_value
                                                 : value->second);
            } catch (const CaptureError&) {
                result.diagnostics.push_back(
                    {WidgetStateDiagnosticCode::InvalidValue,
                     std::string(kWidgetStateSection), object.stable_id,
                     object.widget_type,
                     "field '" + field.key +
                         "' does not match its declared type and was excluded"});
                continue;
            }
            if (field.sensitivity == Sensitivity::Sensitive) {
                if (!redactor) {
                    continue;
                }
                RedactionResult redacted =
                    redactor(CaptureContext{object.stable_id, declaration},
                             selected);
                if (redacted.excluded) {
                    continue;
                }
                try {
                    selected = validate_declared_value(declaration,
                                                       redacted.value);
                } catch (const CaptureError&) {
                    continue;
                }
            }
            state[field.key] = std::move(selected);
        }
        if (state.empty()) {
            continue;
        }
        std::size_t nodes = 0;
        if (!widget_state_value_in_bounds(state, 1, nodes)) {
            result.diagnostics.push_back(
                {WidgetStateDiagnosticCode::Oversize,
                 std::string(kWidgetStateSection), object.stable_id,
                 object.widget_type,
                 "widget state exceeds the structural bounds and was not "
                 "captured"});
            continue;
        }
        std::size_t encoded_size = 0;
        try {
            encoded_size =
                state.dump(-1, ' ', false,
                           nlohmann::json::error_handler_t::strict)
                    .size();
        } catch (const std::exception&) {
            result.diagnostics.push_back(
                {WidgetStateDiagnosticCode::Oversize,
                 std::string(kWidgetStateSection), object.stable_id,
                 object.widget_type,
                 "widget state is not canonically serializable and was not "
                 "captured"});
            continue;
        }
        if (encoded_size > max_state_bytes) {
            result.diagnostics.push_back(
                {WidgetStateDiagnosticCode::Oversize,
                 std::string(kWidgetStateSection), object.stable_id,
                 object.widget_type,
                 "widget state is " + std::to_string(encoded_size) +
                     " bytes, exceeding the " +
                     std::to_string(max_state_bytes) +
                     "-byte ceiling; previous file untouched"});
            continue;
        }
        fields[object.stable_id] = {
            {"type", object.widget_type},
            {"state_version", object.state_version},
            {"state", std::move(state)},
        };
    }
    if (!fields.empty()) {
        result.section = SnapshotSection{std::string(kWidgetStateSchema),
                                         kWidgetStateSectionVersion,
                                         std::move(fields)};
    }
    return result;
}

} // namespace avui::persistence

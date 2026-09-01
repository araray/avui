#include <avui/persistence/capture.hpp>

#include <cmath>
#include <set>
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
    : std::runtime_error(std::move(message)), code_(code) {}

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

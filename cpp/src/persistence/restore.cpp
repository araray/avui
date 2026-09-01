#include <avui/persistence/restore.hpp>

#include <set>
#include <string_view>
#include <utility>

#include <avui/persistence/capture.hpp>

namespace avui::persistence {
namespace {

[[noreturn]] void fail(std::string message) {
    throw RestoreError(RestoreErrorCode::InvalidDeclaration,
                       std::move(message));
}

bool valid_name(std::string_view value) {
    return !value.empty() && value.size() <= 256 &&
           value.find('\0') == std::string_view::npos;
}

void diagnose(RestorePlan& plan, RestoreDiagnosticCode code,
              const std::string& section, const std::string& stable_id,
              std::string field, std::string message) {
    plan.diagnostics.push_back(RestoreDiagnostic{
        code, section, stable_id, std::move(field), std::move(message)});
}

nlohmann::json checked_default(const RestoreField& field) {
    try {
        return validate_declared_value(field.declaration,
                                       field.declaration.default_value);
    } catch (const CaptureError&) {
        fail("restore declaration has an invalid default value");
    }
}

} // namespace

const char* to_string(RestorePhase phase) noexcept {
    switch (phase) {
    case RestorePhase::Builder:
        return "builder";
    case RestorePhase::Mounted:
        return "mounted";
    }
    return "mounted";
}

const char* to_string(RestoreErrorCode code) noexcept {
    switch (code) {
    case RestoreErrorCode::InvalidDeclaration:
        return "invalid-declaration";
    }
    return "invalid-declaration";
}

RestoreError::RestoreError(RestoreErrorCode code, std::string message)
    : std::runtime_error(std::move(message)), code_(code) {}

const char* to_string(RestoreDiagnosticCode code) noexcept {
    switch (code) {
    case RestoreDiagnosticCode::StaleId:
        return "stale-id";
    case RestoreDiagnosticCode::InvalidSection:
        return "invalid-section";
    case RestoreDiagnosticCode::InvalidObject:
        return "invalid-object";
    case RestoreDiagnosticCode::UndeclaredField:
        return "undeclared-field";
    case RestoreDiagnosticCode::InvalidField:
        return "invalid-field";
    case RestoreDiagnosticCode::SecretField:
        return "secret-field";
    }
    return "invalid-field";
}

nlohmann::json RestorePlan::inspect() const {
    nlohmann::json diagnostic_values = nlohmann::json::array();
    for (const RestoreDiagnostic& diagnostic : diagnostics) {
        diagnostic_values.push_back(
            {{"code", to_string(diagnostic.code)},
             {"section", diagnostic.section},
             {"stable_id", diagnostic.stable_id},
             {"field", diagnostic.field},
             {"message", diagnostic.message}});
    }
    return {{"stale_count", stale_count()},
            {"stale_ids", stale_ids},
            {"diagnostics", std::move(diagnostic_values)}};
}

RestorePlan plan_restore(std::string section_name,
                         const SnapshotSection& section,
                         const std::vector<RestoreObject>& objects) {
    if (!valid_name(section_name)) {
        fail("restore section name must be non-empty bounded text");
    }

    std::map<std::string, const RestoreObject*> declarations;
    for (const RestoreObject& object : objects) {
        if (!valid_name(object.stable_id) ||
            !declarations.emplace(object.stable_id, &object).second) {
            fail("restore objects require unique bounded stable IDs");
        }
        std::set<std::string> keys;
        for (const RestoreField& field : object.fields) {
            if (!valid_name(field.declaration.key) ||
                !keys.insert(field.declaration.key).second) {
                fail("restore fields require unique bounded keys");
            }
            if (field.phase != RestorePhase::Builder &&
                field.phase != RestorePhase::Mounted) {
                fail("restore field has an invalid phase");
            }
            (void)checked_default(field);
        }
    }

    RestorePlan plan;
    const nlohmann::json* snapshot_objects = &section.fields;
    const nlohmann::json empty = nlohmann::json::object();
    if (!snapshot_objects->is_object()) {
        diagnose(plan, RestoreDiagnosticCode::InvalidSection, section_name, {},
                 {}, "snapshot section fields are not an object; defaults used");
        snapshot_objects = &empty;
    }

    for (const auto& [stable_id, value] : snapshot_objects->items()) {
        (void)value;
        if (declarations.count(stable_id) == 0) {
            plan.stale_ids.push_back(stable_id);
            diagnose(plan, RestoreDiagnosticCode::StaleId, section_name,
                     stable_id, {}, "stale snapshot id '" + stable_id +
                                        "' in section '" + section_name + "'");
        }
    }

    for (const auto& [stable_id, object] : declarations) {
        const auto snapshot_object = snapshot_objects->find(stable_id);
        const nlohmann::json* values = &empty;
        if (snapshot_object != snapshot_objects->end()) {
            if (snapshot_object->is_object()) {
                values = &*snapshot_object;
            } else {
                diagnose(plan, RestoreDiagnosticCode::InvalidObject,
                         section_name, stable_id, {},
                         "snapshot object is not a field object; defaults used");
            }
        }

        std::set<std::string> declared_keys;
        for (const RestoreField& field : object->fields) {
            declared_keys.insert(field.declaration.key);
        }
        for (const auto& [key, value] : values->items()) {
            (void)value;
            if (declared_keys.count(key) == 0) {
                diagnose(plan, RestoreDiagnosticCode::UndeclaredField,
                         section_name, stable_id, key,
                         "undeclared snapshot field ignored");
            }
        }

        for (const RestoreField& field : object->fields) {
            const PersistenceField& declaration = field.declaration;
            const auto found = values->find(declaration.key);
            if (declaration.sensitivity == Sensitivity::Secret) {
                if (found != values->end()) {
                    diagnose(plan, RestoreDiagnosticCode::SecretField,
                             section_name, stable_id, declaration.key,
                             "secret-classified snapshot field ignored");
                }
                continue;
            }

            nlohmann::json selected;
            if (found == values->end()) {
                selected = checked_default(field);
            } else {
                try {
                    selected = validate_declared_value(declaration, *found);
                } catch (const CaptureError&) {
                    selected = checked_default(field);
                    diagnose(plan, RestoreDiagnosticCode::InvalidField,
                             section_name, stable_id, declaration.key,
                             "invalid snapshot field; declared default used");
                }
            }
            auto& phase = field.phase == RestorePhase::Builder
                              ? plan.builder_values
                              : plan.mounted_values;
            if (phase.count(stable_id) == 0) {
                phase.emplace(stable_id, nlohmann::json::object());
            }
            phase.at(stable_id)[declaration.key] = std::move(selected);
        }
    }
    return plan;
}

} // namespace avui::persistence

#include <avui/persistence/restore.hpp>

#include <avui/widget/registry.hpp>

#include <avui/messages.hpp>
#include <avui/persistence/capture.hpp>
#include <avui/persistence/widget_state.hpp>

#include <cmath>
#include <cstdint>
#include <set>
#include <string_view>
#include <utility>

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
        fail(messages::translate("persistence.restore.declaration_default").text);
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
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "io.persistence_error";
        options.category = ErrorCategory::Io;
        options.scope = ErrorScope::Provider;
        options.remediation = "Correct the snapshot or storage operation and retry safely.";
        return options;
    }()), code_(code) {}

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
        fail(messages::translate("persistence.restore.section_name").text);
    }

    std::map<std::string, const RestoreObject*> declarations;
    for (const RestoreObject& object : objects) {
        if (!valid_name(object.stable_id) ||
            !declarations.emplace(object.stable_id, &object).second) {
            fail(messages::translate("persistence.restore.unique_stable_ids").text);
        }
        std::set<std::string> keys;
        for (const RestoreField& field : object.fields) {
            if (!valid_name(field.declaration.key) ||
                !keys.insert(field.declaration.key).second) {
                fail(messages::translate("persistence.restore.unique_keys").text);
            }
            if (field.phase != RestorePhase::Builder &&
                field.phase != RestorePhase::Mounted) {
                fail(messages::translate("persistence.restore.field_phase").text);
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

namespace avui::persistence {
namespace {

bool widget_state_in_bounds(const nlohmann::json& value, std::size_t depth,
                            std::size_t& nodes) {
    ++nodes;
    if (depth > kMaxWidgetStateDepth || nodes > 100'000) {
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
            if (!widget_state_in_bounds(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            (void)key;
            if (!widget_state_in_bounds(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    return false;
}

RestoreField widget_state_field(const WidgetPersistedField& field) {
    PersistenceField declaration{field.key, field.type, field.default_value,
                                 field.sensitivity};
    return RestoreField{std::move(declaration),
                        field.phase == WidgetStatePhase::Builder
                            ? RestorePhase::Builder
                            : RestorePhase::Mounted};
}

} // namespace

WidgetStateRestore plan_widget_state_restore(
    const SnapshotSection& section, const WidgetStateRegistryLookup& registry,
    const std::map<std::string, std::string>& planned_types) {
    WidgetStateRestore result;
    if (!section.fields.is_object()) {
        return result;
    }
    for (const auto& [stable_id, raw] : section.fields.items()) {
        if (planned_types.find(stable_id) == planned_types.end()) {
            // Widget ID absent from the current tree: the existing stale-ID
            // policy applies (ignored, counted by the restore planner).
            result.filtered_fields[stable_id] = raw;
            continue;
        }
        std::string stored_type =
            raw.is_object() && raw.contains("type") && raw["type"].is_string()
                ? raw["type"].get<std::string>()
                : std::string{};
        const auto emit = [&](WidgetStateDiagnosticCode code,
                              const std::string& message) {
            result.diagnostics.push_back(
                {code, std::string(kWidgetStateSection), stable_id,
                 stored_type, message});
        };
        const WidgetRegistration* registration = registry(stored_type);
        if (!raw.is_object() || !raw.contains("state_version") ||
            !raw.contains("state") || raw.size() != 3 ||
            stored_type.empty() || stored_type.size() > 256 ||
            stored_type.find('\0') != std::string::npos ||
            !raw["state_version"].is_number_integer() ||
            raw["state_version"].get<std::int64_t>() < 0 ||
            raw["state_version"].get<std::uint64_t>() > 0xFFFFFFFFULL ||
            !raw["state"].is_object()) {
            emit(WidgetStateDiagnosticCode::InvalidEntry,
                 "widget-state entry is malformed and was ignored");
            ++result.outcomes.ignored;
            continue;
        }
        if (registration == nullptr) {
            emit(WidgetStateDiagnosticCode::UnknownType,
                 "widget type '" + stored_type +
                     "' is not registered; entry ignored and defaults used");
            ++result.outcomes.ignored;
            continue;
        }
        // Stored state belongs to the current widget type only; a mismatched
        // registration is ignored rather than applied to a foreign object.
        const auto planned = planned_types.find(stable_id);
        const WidgetRegistration* planned_registration =
            registry(planned->second);
        if (planned_registration == nullptr ||
            planned_registration->name != registration->name) {
            emit(WidgetStateDiagnosticCode::UnknownType,
                 "stored type '" + stored_type +
                     "' does not match the current widget type; entry ignored "
                     "and defaults used");
            ++result.outcomes.ignored;
            continue;
        }
        if (registration->persisted_fields.empty()) {
            emit(WidgetStateDiagnosticCode::UnknownType,
                 "widget type '" + stored_type +
                     "' declares no persisted fields; entry ignored");
            ++result.outcomes.ignored;
            continue;
        }
        RestoreObject object{stable_id, {}};
        object.fields.reserve(registration->persisted_fields.size());
        for (const WidgetPersistedField& field : registration->persisted_fields) {
            object.fields.push_back(widget_state_field(field));
        }
        const std::uint32_t stored_version =
            raw["state_version"].get<std::uint32_t>();
        if (stored_version > registration->state_version) {
            emit(WidgetStateDiagnosticCode::UnsupportedNewerVersion,
                 "stored state version " + std::to_string(stored_version) +
                     " is newer than supported " +
                     std::to_string(registration->minimum_state_version) +
                     ".." + std::to_string(registration->state_version) +
                     "; reset to declared defaults (AVUI-WID-033)");
            result.objects.push_back(std::move(object));
            ++result.outcomes.defaulted;
            continue;
        }
        nlohmann::json migrated = raw["state"];
        std::uint32_t version = stored_version;
        bool failed = false;
        while (version < registration->state_version) {
            const auto step = registration->state_migrations.find(version);
            if (step == registration->state_migrations.end()) {
                emit(WidgetStateDiagnosticCode::MissingMigration,
                     "no migration from state version " +
                         std::to_string(version) + " to " +
                         std::to_string(version + 1) +
                         "; reset to declared defaults");
                failed = true;
                break;
            }
            try {
                nlohmann::json migrated_result = step->second(migrated);
                if (!migrated_result.is_object()) {
                    failed = true;
                } else {
                    std::size_t nodes = 0;
                    if (!widget_state_in_bounds(migrated_result, 1, nodes)) {
                        failed = true;
                    } else {
                        for (const WidgetPersistedField& field :
                             registration->persisted_fields) {
                            if (migrated_result.contains(field.key)) {
                                (void)validate_declared_value(
                                    PersistenceField{
                                        field.key, field.type,
                                        field.default_value,
                                        field.sensitivity},
                                    migrated_result[field.key]);
                            }
                        }
                        migrated = std::move(migrated_result);
                    }
                }
            } catch (const std::exception&) {
                failed = true;
            }
            if (failed) {
                emit(WidgetStateDiagnosticCode::MigrationFailed,
                     "migration from state version " +
                         std::to_string(version) + " to " +
                         std::to_string(version + 1) +
                         " failed; reset to declared defaults");
                break;
            }
            ++version;
        }
        if (failed) {
            result.objects.push_back(std::move(object));
            ++result.outcomes.defaulted;
            continue;
        }
        result.filtered_fields[stable_id] = std::move(migrated);
        result.objects.push_back(std::move(object));
        ++result.outcomes.applied;
    }
    return result;
}

} // namespace avui::persistence

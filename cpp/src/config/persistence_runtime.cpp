#include <avui/config/persistence_runtime.hpp>

#include <algorithm>
#include <map>
#include <set>
#include <sstream>
#include <utility>

#include <avui/persistence/capture.hpp>
#include <avui/persistence/widget_state.hpp>
#include <avui/widget/registry.hpp>

namespace avui::config {
namespace {

using json = nlohmann::json;

[[noreturn]] void fail(std::string key, std::string detail) {
    throw RuntimePersistenceError(std::move(key), std::move(detail));
}

std::string required_text(const json& object, const char* member,
                          const std::string& key) {
    const auto found = object.find(member);
    if (found == object.end() || !found->is_string() ||
        found->get_ref<const std::string&>().empty()) {
        fail(key, std::string("persistence field ") + member +
                      " must be non-empty text");
    }
    return found->get<std::string>();
}

Sensitivity sensitivity_from_string(const std::string& value,
                                    const std::string& key) {
    if (value == "public") {
        return Sensitivity::Public;
    }
    if (value == "internal") {
        return Sensitivity::Internal;
    }
    if (value == "sensitive") {
        return Sensitivity::Sensitive;
    }
    if (value == "secret") {
        return Sensitivity::Secret;
    }
    fail(key, "persistence sensitivity must be public, internal, sensitive, "
              "or secret");
}

std::vector<std::string> planned_widget_ids(const ConstructionPlan& plan) {
    std::vector<std::string> ids;
    const auto widgets = plan.value.find("widgets");
    if (widgets == plan.value.end()) {
        return ids;
    }
    if (!widgets->is_array()) {
        fail({}, "construction plan widgets must be an array");
    }
    for (const auto& widget : *widgets) {
        if (!widget.is_object()) {
            fail({}, "construction plan widget must be an object");
        }
        const auto id = widget.find("id");
        if (id == widget.end() || !id->is_string() ||
            id->get_ref<const std::string&>().empty()) {
            fail({}, "construction plan widget ID must be non-empty text");
        }
        ids.push_back(id->get<std::string>());
    }
    std::sort(ids.begin(), ids.end(),
              [](const std::string& left, const std::string& right) {
                  if (left.size() != right.size()) {
                      return left.size() > right.size();
                  }
                  return left < right;
              });
    return ids;
}

std::map<std::string, std::string>
planned_widget_types(const ConstructionPlan& plan) {
    std::map<std::string, std::string> planned;
    const auto widgets = plan.value.find("widgets");
    if (widgets == plan.value.end() || !widgets->is_array()) {
        return planned;
    }
    for (const auto& widget : *widgets) {
        if (!widget.is_object() || !widget.contains("id") ||
            !widget["id"].is_string() || !widget.contains("type") ||
            !widget["type"].is_string()) {
            fail({}, "construction plan widget must carry id and type text");
        }
        planned.emplace(widget["id"].get<std::string>(),
                        widget["type"].get<std::string>());
    }
    return planned;
}

std::pair<std::string, std::string>
split_key(const std::string& key, const std::vector<std::string>& widget_ids) {
    for (const auto& id : widget_ids) {
        if (key.size() > id.size() + 1 && key.compare(0, id.size(), id) == 0 &&
            key[id.size()] == '.') {
            return {id, key.substr(id.size() + 1)};
        }
    }
    const auto separator = key.rfind('.');
    if (separator == std::string::npos || separator == 0 ||
        separator + 1 == key.size()) {
        fail(key, "persistence key must be <stable-id>.<field-key>");
    }
    return {key.substr(0, separator), key.substr(separator + 1)};
}

persistence::RestorePhase phase_for(const PersistenceField& declaration) {
    // Schema 8.1 intentionally keeps the declaration compact. Domain types
    // whose values seed construction are the stable phase discriminator.
    if (declaration.type == "column-widths" ||
        declaration.type == "session-id") {
        return persistence::RestorePhase::Builder;
    }
    return persistence::RestorePhase::Mounted;
}

bool valid_agent_session_fields(const nlohmann::json& fields) {
    static const std::set<std::string> allowed = {
        "session", "transcript", "composer", "approvals",
        "layout",  "model",      "viewport"};
    if (!fields.is_object()) {
        return false;
    }
    for (const auto& [key, value] : fields.items()) {
        if (allowed.count(key) == 0 || !value.is_object()) {
            return false;
        }
    }
    const auto viewport = fields.find("viewport");
    if (viewport == fields.end()) {
        return true;
    }
    if (viewport->size() != 2 || !viewport->contains("anchor_block") ||
        !viewport->contains("following") ||
        !viewport->at("following").is_boolean()) {
        return false;
    }
    const nlohmann::json& anchor = viewport->at("anchor_block");
    if (anchor.is_null()) {
        return true;
    }
    if (anchor.is_number_unsigned()) {
        return anchor.get<std::uint64_t>() > 0;
    }
    return anchor.is_number_integer() && anchor.get<std::int64_t>() > 0;
}

} // namespace

RuntimePersistenceError::RuntimePersistenceError(std::string key,
                                                 std::string detail)
    : Error("config.persistence" +
                         (key.empty() ? std::string{} : " at '" + key + "'") +
                         ": " + detail, [&] {
        Error::Options options;
        options.code = "io.persistence_error";
        options.category = ErrorCategory::Io;
        options.scope = ErrorScope::Provider;
        options.remediation = "Correct the snapshot or storage operation and retry safely.";
        return options;
    }()),
      key_(std::move(key)) {}

std::vector<persistence::RestoreObject>
RuntimePersistenceDeclarations::restore_objects() const {
    std::map<std::string, std::vector<persistence::RestoreField>> grouped;
    for (const auto& field : fields_) {
        grouped[field.stable_id].push_back(
            persistence::RestoreField{field.declaration, field.phase});
    }
    std::vector<persistence::RestoreObject> result;
    result.reserve(grouped.size());
    for (auto& [stable_id, fields] : grouped) {
        result.push_back(persistence::RestoreObject{std::move(stable_id),
                                                    std::move(fields)});
    }
    return result;
}

RuntimePersistenceDeclarations
resolve_persistence_declarations(const ConstructionPlan& plan) {
    RuntimePersistenceDeclarations result;
    if (!plan.value.is_object()) {
        fail({}, "construction plan must be an object");
    }
    const auto persistence = plan.value.find("persistence");
    if (persistence == plan.value.end() || persistence->is_null()) {
        return result;
    }
    if (!persistence->is_object()) {
        fail({}, "persistence section must be an object");
    }
    const auto fields = persistence->find("fields");
    if (fields == persistence->end()) {
        return result;
    }
    if (!fields->is_array()) {
        fail({}, "persistence fields must be an array");
    }

    const auto widget_ids = planned_widget_ids(plan);
    std::set<std::pair<std::string, std::string>> seen;
    result.fields_.reserve(fields->size());
    for (const auto& value : *fields) {
        if (!value.is_object()) {
            fail({}, "persistence field declaration must be an object");
        }
        const std::string configured_key = required_text(value, "key", {});
        const auto [stable_id, field_key] =
            split_key(configured_key, widget_ids);
        if (!seen.emplace(stable_id, field_key).second) {
            fail(configured_key,
                 "duplicate persistence declaration for resolved object field");
        }
        const std::string type = required_text(value, "type", configured_key);
        const std::string sensitivity =
            required_text(value, "sensitivity", configured_key);
        const auto default_value = value.find("default");
        if (default_value == value.end()) {
            fail(configured_key,
                 "persistence field default must be explicitly declared");
        }
        PersistenceField declaration{
            field_key,
            type,
            *default_value,
            sensitivity_from_string(sensitivity, configured_key),
            {}};
        try {
            (void)persistence::validate_declared_value(
                declaration, declaration.default_value);
        } catch (const std::exception& error) {
            fail(configured_key, error.what());
        }
        result.fields_.push_back(ResolvedPersistenceField{
            configured_key, stable_id, declaration, phase_for(declaration)});
    }
    return result;
}

AgentSessionRestore prepare_agent_session_restore(
    const std::optional<persistence::SnapshotEnvelope>& snapshot) {
    AgentSessionRestore result;
    if (!snapshot.has_value()) {
        return result;
    }
    const auto source = snapshot->sections.find("agent-session");
    if (source == snapshot->sections.end()) {
        return result;
    }
    persistence::SectionMigrationRegistry migrations;
    migrations.register_section("avui.session/v1", 2, 3,
                                valid_agent_session_fields);
    migrations.register_migration(
        "avui.session/v1", 2, [](const nlohmann::json& fields) {
            nlohmann::json migrated = fields;
            if (!migrated.contains("viewport")) {
                migrated["viewport"] = {
                    {"anchor_block", nullptr}, {"following", true}};
            }
            return migrated;
        });
    auto migrated = migrations.migrate("agent-session", source->second);
    result.section = std::move(migrated.section);
    result.migration_diagnostics = std::move(migrated.diagnostics);
    return result;
}

RuntimeRestoreState prepare_runtime_restore(
    const ConstructionPlan& plan,
    const std::optional<persistence::SnapshotEnvelope>& snapshot,
    const WidgetRegistry* registry, WidgetStateRestorePolicy widget_state) {
    RuntimeRestoreState state;
    state.declarations = resolve_persistence_declarations(plan);
    const auto objects = state.declarations.restore_objects();
    persistence::SnapshotSection selected{"avui.widgets/v1", 1,
                                          nlohmann::json::object()};
    std::vector<persistence::MigrationDiagnostic> migration_diagnostics;
    if (snapshot.has_value()) {
        const auto found = snapshot->sections.find("widgets");
        if (found != snapshot->sections.end()) {
            persistence::SectionMigrationRegistry migrations;
            migrations.register_section("avui.widgets/v1", 1, 1,
                                        [](const nlohmann::json& fields) {
                                            return fields.is_object();
                                        });
            auto migrated = migrations.migrate("widgets", found->second);
            migration_diagnostics = std::move(migrated.diagnostics);
            if (migrated.section.has_value()) {
                selected = std::move(*migrated.section);
            }
        }
    }
    state.plan = persistence::plan_restore("widgets", selected, objects);

    persistence::RestorePlan widget_state_plan;
    std::vector<persistence::MigrationDiagnostic> widget_state_migration;
    if (snapshot.has_value()) {
        const auto found = snapshot->sections.find("widget-state");
        if (found != snapshot->sections.end()) {
            persistence::SectionMigrationRegistry migrations;
            if (widget_state.enabled && registry != nullptr) {
                migrations.register_section(
                    "avui.widget-state/v1", 1, 1,
                    [](const nlohmann::json& fields) {
                        return fields.is_object();
                    });
            }
            auto migrated = migrations.migrate("widget-state", found->second);
            widget_state_migration = std::move(migrated.diagnostics);
            if (migrated.section.has_value()) {
                // Registry metadata only: no factory executes during restore
                // planning (ADR-0004 §8).
                persistence::WidgetStateRestore restore =
                    persistence::plan_widget_state_restore(
                        *migrated.section,
                        [registry](std::string_view name) {
                            return registry != nullptr
                                       ? registry->lookup(name)
                                       : nullptr;
                        },
                        planned_widget_types(plan));
                // The two declaration paths may address the same widget
                // instance but never the same resolved object field
                // (ADR-0004 §3).
                std::set<std::pair<std::string, std::string>> declared;
                for (const auto& resolved : state.declarations.fields()) {
                    declared.emplace(resolved.stable_id,
                                     resolved.declaration.key);
                }
                for (const auto& object : restore.objects) {
                    for (const auto& field : object.fields) {
                        if (declared.count({object.stable_id,
                                            field.declaration.key}) != 0) {
                            fail(object.stable_id + "." +
                                     field.declaration.key,
                                 "widget registration and persistence "
                                 "declaration address the same resolved "
                                 "object field");
                        }
                    }
                }
                persistence::SnapshotSection filtered{
                    std::string(persistence::kWidgetStateSchema),
                    migrated.section->version,
                    restore.filtered_fields};
                widget_state_plan =
                    persistence::plan_restore("widget-state", filtered,
                                              restore.objects);
                state.widget_state_diagnostics =
                    std::move(restore.diagnostics);
                state.widget_state_outcomes = restore.outcomes;
            }
        }
    }
    state.migration_diagnostics = std::move(migration_diagnostics);
    state.migration_diagnostics.insert(
        state.migration_diagnostics.end(),
        widget_state_migration.begin(), widget_state_migration.end());
    // Merge the two-phase plans so both sections restore through one map.
    for (const auto& [stable_id, values] : widget_state_plan.builder_values) {
        nlohmann::json& merged = state.plan.builder_values[stable_id];
        if (!merged.is_object()) {
            merged = nlohmann::json::object();
        }
        for (const auto& [key, value] : values.items()) {
            merged[key] = value;
        }
    }
    for (const auto& [stable_id, values] : widget_state_plan.mounted_values) {
        nlohmann::json& merged = state.plan.mounted_values[stable_id];
        if (!merged.is_object()) {
            merged = nlohmann::json::object();
        }
        for (const auto& [key, value] : values.items()) {
            merged[key] = value;
        }
    }
    state.plan.diagnostics.insert(state.plan.diagnostics.end(),
                                  widget_state_plan.diagnostics.begin(),
                                  widget_state_plan.diagnostics.end());
    state.plan.stale_ids.insert(state.plan.stale_ids.end(),
                                widget_state_plan.stale_ids.begin(),
                                widget_state_plan.stale_ids.end());
    return state;
}

} // namespace avui::config

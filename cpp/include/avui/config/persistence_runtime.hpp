// Declarative persistence-field resolution for validated construction plans.
// AVUI-SER-002/003/007 and file 07 Schema 8.1.
#pragma once

#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/persistence/migration.hpp>
#include <avui/persistence/restore.hpp>
#include <avui/persistence/widget_state.hpp>

namespace avui {

class WidgetRegistry;

namespace config {

class RuntimePersistenceError : public Error {
  public:
    RuntimePersistenceError(std::string key, std::string detail);

    const std::string& key() const noexcept { return key_; }

  private:
    std::string key_;
};

struct ResolvedPersistenceField {
    // Exact dotted spelling from avui.app/v1.
    std::string configured_key;
    // Stable snapshot object identity and its object-local field declaration.
    std::string stable_id;
    PersistenceField declaration;
    persistence::RestorePhase phase = persistence::RestorePhase::Mounted;
};

class RuntimePersistenceDeclarations {
  public:
    const std::vector<ResolvedPersistenceField>& fields() const noexcept {
        return fields_;
    }
    bool empty() const noexcept { return fields_.empty(); }

    // Shape consumed directly by the two-phase restore planner.
    std::vector<persistence::RestoreObject> restore_objects() const;

  private:
    friend RuntimePersistenceDeclarations
    resolve_persistence_declarations(const ConstructionPlan&);
    std::vector<ResolvedPersistenceField> fields_;
};

// Resolves `<stable-id>.<field-key>` declarations. Planned widget IDs win by
// longest prefix, so an ID such as `pane.main` resolves
// `pane.main.scroll_anchor` without ambiguity. Non-widget application objects
// (for example `layout.state`) fall back to the last dot and are adapted by
// their owning runtime service.
RuntimePersistenceDeclarations
resolve_persistence_declarations(const ConstructionPlan& plan);

struct RuntimeRestoreState {
    RuntimePersistenceDeclarations declarations;
    persistence::RestorePlan plan;
    std::vector<persistence::MigrationDiagnostic> migration_diagnostics;
    // Bounded per-widget widget-state diagnostics and outcome counts
    // (AVUI-WID-033; ADR-0004 §5/§7). Empty/nullopt when no widget-state
    // section was present.
    std::vector<persistence::WidgetStateDiagnostic> widget_state_diagnostics;
    std::optional<persistence::WidgetStateOutcomes> widget_state_outcomes;
};

// Application-level persistence.widget_state switch (ADR-0004 §3). Default
// off: byte-identical behavior, no new serialization surface.
struct WidgetStateRestorePolicy {
    bool enabled = false;
    std::uint64_t max_state_bytes =
        persistence::kDefaultMaxWidgetStateBytes;
};

struct AgentSessionRestore {
    std::optional<persistence::SnapshotSection> section;
    std::vector<persistence::MigrationDiagnostic> migration_diagnostics;
};

// Migrate the profile-owned `agent-session` section to avui.session/v1
// version 3. Version 2 gains a neutral viewport; failed/unsupported sections
// expose diagnostics and no partially migrated state.
AgentSessionRestore prepare_agent_session_restore(
    const std::optional<persistence::SnapshotEnvelope>& snapshot);

// Prepare the built-in widget section for the host. Missing state is planned
// as an empty current-version section so every declaration still receives its
// configured default. Unsupported or failed migrations likewise degrade to
// defaults while retaining their typed diagnostics.
RuntimeRestoreState prepare_runtime_restore(
    const ConstructionPlan& plan,
    const std::optional<persistence::SnapshotEnvelope>& snapshot,
    const WidgetRegistry* registry = nullptr,
    WidgetStateRestorePolicy widget_state = {});

} // namespace config
} // namespace avui

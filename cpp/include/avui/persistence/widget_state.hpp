// Custom-widget persisted state: the `widget-state` section of
// avui.snapshot/v1 (AVUI-WID-033; ADR-0004).
//
// One entry per widget instance, keyed by the resolved stable ID, of the
// closed shape {type, state_version, state}. The section's own envelope
// version is governed by AVUI-SER-006; each entry's payload version is
// governed here: adjacent migration chains from registration metadata,
// higher-version rejection with a reset to declared defaults, and per-entry
// containment that never rejects the section and never blocks other widgets.
// Registration metadata is consulted only — no factory executes during
// capture, migration, or restore planning (ADR-0004 §8).
//
// Capture is implemented in capture.cpp; restore planning in restore.cpp.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/persistence.hpp>
#include <avui/persistence/capture.hpp>
#include <avui/persistence/restore.hpp>
#include <avui/persistence/snapshot.hpp>

#include <optional>

namespace avui {

struct WidgetRegistration;

} // namespace avui

namespace avui::persistence {

inline constexpr std::string_view kWidgetStateSection = "widget-state";
inline constexpr std::string_view kWidgetStateSchema = "avui.widget-state/v1";
inline constexpr std::uint64_t kWidgetStateSectionVersion = 1;
inline constexpr std::size_t kMaxWidgetStateEntries = 4096;
inline constexpr std::size_t kMaxWidgetStateDepth = 32;
inline constexpr std::size_t kDefaultMaxWidgetStateBytes = 65536;
inline constexpr std::size_t kMinimumMaxWidgetStateBytes = 1024;

enum class WidgetStateDiagnosticCode : std::uint8_t {
    UnknownType,
    UnsupportedNewerVersion,
    MissingMigration,
    MigrationFailed,
    InvalidEntry,
    InvalidValue,
    Oversize,
    SecretRefused,
    EntryOverflow,
    DeclarationConflict,
};

const char* to_string(WidgetStateDiagnosticCode code) noexcept;

struct WidgetStateDiagnostic {
    WidgetStateDiagnosticCode code = WidgetStateDiagnosticCode::InvalidEntry;
    std::string section;
    std::string stable_id;
    std::string widget_type;
    std::string message;
};

// Bounded per-widget restore outcome counts (ADR-0004 §7).
struct WidgetStateOutcomes {
    std::size_t applied = 0;
    std::size_t defaulted = 0;
    std::size_t ignored = 0;
};

// Live declared values for exactly one widget instance. `values` must carry
// only non-secret declared field keys; secret-classified fields are refused
// by registration classification alone and are never read.
struct WidgetStateCaptureObject {
    std::string stable_id;
    std::string widget_type;
    std::uint32_t state_version = 0;
    std::vector<WidgetPersistedField> fields;
    std::map<std::string, nlohmann::json> values;
};

struct WidgetStateCaptureResult {
    std::optional<SnapshotSection> section;
    std::vector<WidgetStateDiagnostic> diagnostics;
};

WidgetStateCaptureResult capture_widget_state_section(
    const std::vector<WidgetStateCaptureObject>& objects,
    std::size_t max_state_bytes = kDefaultMaxWidgetStateBytes,
    const Redactor& redactor = {});

// Per-entry restore planning result before two-phase application. The
// `filtered_fields` document carries the migrated state of applied entries
// only, ready for plan_restore; entries of widget IDs absent from the tree
// stay so the stale-ID policy counts them (table case #2).
struct WidgetStateRestore {
    std::vector<RestoreObject> objects;
    nlohmann::json filtered_fields;
    std::vector<WidgetStateDiagnostic> diagnostics;
    WidgetStateOutcomes outcomes;
};

// Registry lookup seam; satisfied by WidgetRegistry::lookup.
using WidgetStateRegistryLookup =
    std::function<const WidgetRegistration*(std::string_view)>;

// `planned_types` maps planned stable ID → registered widget type for the
// configuration under construction.
WidgetStateRestore plan_widget_state_restore(
    const SnapshotSection& section, const WidgetStateRegistryLookup& registry,
    const std::map<std::string, std::string>& planned_types);

} // namespace avui::persistence

// Pure legacy configuration migration — AVUI-MAINT-021..024/026/027,
// AVUI-CFG-012, AVUI-CLI-005, AC-21 (native side of B02-M2).
//
// Detection and transformation of the documented legacy sources frozen in
// tests/migration/avui.migration-mapping.v1.json: both AVUI2 YAML dialects
// (window-layout, system-monitor) and the original AVUI 1.x forms
// (serialized `save_layout` layouts and handler maps, dialect
// `avui1-legacy`). The mapping tables of that file are normative: no
// runtime may grow private mapping extensions. The result documents,
// reports, and message strings are byte-equivalent with the Python
// migrator (python/avui/config/migration.py) for the frozen corpus, and
// every migrated document passes the ordinary ten-stage v1 validation
// pipeline before publication.
//
// Transformation is pure: the input document is never mutated, no file is
// touched, no command is executed, no module/plugin is imported or
// evaluated, and shell-requiring behavior is only ever quarantined as
// disabled `x-avui2-quarantined-command` extension data (AVUI-MAINT-023).
// Unmapped legacy fields are preserved visibly under `x-avui2-*`
// extension keys and reported as manual actions (AVUI-MAINT-024). No
// v1→v2 migration exists because no successor schema exists (CFG-013
// deferred); a document that declares a `schema:` identifier is rejected
// by the source-identification contract instead of being
// heuristic-migrated.
//
// Failures ride the canonical `avui::Error` root with the closed stable
// codes of the corpus (`config.migration_*`); messages and context are
// bounded and never echo hostile document content.
//
// The CLI dispatcher, the central runtime host, and CMake registration
// are integration deltas owned by the batch integrator; this module is
// consumed through its library surface only.
#pragma once

#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <nlohmann/json.hpp>

namespace avui::config {

inline constexpr std::string_view kMigrationReportSchema =
    "avui.migration-report/v1";
inline constexpr std::string_view kMigrationTargetSchema = "avui.app/v1";

// Confidence levels of the mapping table's confidence contract.
enum class MigrationConfidence : std::uint8_t {
  High,
  Medium,
  Low,
};
const char *migration_confidence_name(MigrationConfidence confidence) noexcept;

// The three frozen dialects (`avui2-window-layout`,
// `avui2-system-monitor`, `avui1-legacy`).
enum class LegacyDialect : std::uint8_t {
  WindowLayout,
  SystemMonitor,
  Avui1Legacy,
};
const char *legacy_dialect_name(LegacyDialect dialect) noexcept;

// One explicit automatic mapping or manual follow-up of the frozen
// `avui.migration-report/v1` contract.
struct MigrationAction {
  std::string code;
  MigrationConfidence confidence = MigrationConfidence::High;
  std::string object_path; // bounded (<=512 bytes); "" is the root
  std::string message;     // bounded (<=512 bytes)
  bool manual = false;

  nlohmann::json to_json() const;
};

// Machine-readable account of one legacy-to-v1 transformation.
struct MigrationReport {
  std::string source; // bounded (<=4096 bytes); never document content
  std::string target;
  LegacyDialect dialect = LegacyDialect::WindowLayout;
  std::vector<MigrationAction> actions;

  nlohmann::json to_json() const;
};

// The migrated document plus its audit report.
struct MigrationResult {
  nlohmann::json document;
  MigrationReport report;
};

// Structured migration failure with the closed corpus codes:
// config.migration_failed, config.migration_target_unsupported,
// config.migration_source_invalid, config.migration_dialect_unknown,
// config.migration_widget_unsupported.
class ConfigMigrationError : public avui::Error {
public:
  ConfigMigrationError(std::string message, std::string code,
                       nlohmann::json context, std::string remediation = "");
};

// Identify the legacy dialect of a parsed legacy document (the safe YAML
// or JSON front end's value). A document that declares a `schema:` key is
// never heuristic-migrated: the exact declared identifier is reported in
// the structured rejection context (source-identification contract).
LegacyDialect detect_legacy_dialect(const nlohmann::json &value);

// Purely transform a recognized legacy document without mutating it.
// `source` is a bounded provenance label (path or "<memory>").
MigrationResult migrate_legacy_document(
    const nlohmann::json &value, std::string source = "<memory>",
    std::string target = std::string(kMigrationTargetSchema));

// Canonical expanded/defaulted model of a successful construction plan —
// the native counterpart of Python's `normalize_app_document`
// (AVUI-CFG-029). Deep-copies the validated source document, overlays the
// plan's application/effective settings and every planned widget config at
// its object path, then materializes the generated schema defaults.
// Throws std::invalid_argument when the result carries errors or has no
// plan (a programming/data-boundary failure, not a domain failure).
nlohmann::json normalize_app_document(const ConstructionResult &result);

// Canonical JSON text of a migrated document: 2-space indent, sorted keys,
// raw UTF-8, trailing newline — byte-identical with the Python canonical
// serialization used by the frozen corpus artifacts.
std::string migration_canonical_text(const nlohmann::json &document);

struct MigrationPublication {
  MigrationReport report;
  std::filesystem::path output;
};

// Validate-and-publish a migrated document at `destination`: refuse to
// overwrite the input or an existing destination, run the full ten-stage
// v1 pipeline (strict unknown keys, inspect-only trust, no shell) over the
// staged canonical text, publish the *normalized* document atomically
// (staged temporary file plus a no-replace hard link), and never leave
// temporary artifacts behind on any path. Throws ConfigMigrationError for
// document failures and avui::Error/std::filesystem errors for
// environment faults; the input file is preserved byte-for-byte on every
// failure path.
MigrationPublication publish_migrated_document(
    const std::filesystem::path &source_path, const nlohmann::json &migrated,
    const MigrationReport &report, const std::filesystem::path &destination);

// Default no-clobber destination of `config migrate`: `<stem>.avui.yaml`
// (or `.avui.json` for JSON sources) beside the input.
std::filesystem::path
migration_default_destination(const std::filesystem::path &source_path);

} // namespace avui::config

// Shared Table 14.9 registry-entry core — the closed serialized contract of
// `avui.registry-entry/v1` (spec file 13 §14.3.1, Table 14.9; AVUI-PLG-001…003;
// AVUI-CFG-021 origin package naming; ADR-0006 §14.3.4 refusal posture).
//
// One entry core is used by all nine typed registry views (the normative
// nine-kind set of §14.3.1: widgets, providers, commands/actions, transforms,
// themes, backends, serializers, config extensions, dev tools). The corpus
// under tests/plugins/ (B03-P0) is the normative hostile/canonical fixture;
// validate_entry_document() implements exactly the closed rules the corpus
// declares, returning violation classes from the closed manifest rule-id set.
//
// Factory references are never serialized (AVUI-PLG-003): this record has no
// factory member and the validator rejects any smuggled factory spelling.
// Validation is a pure function: no import, no factory execution, no terminal
// work (inert/safe-mode posture, ADR-0004 §8; §14.1.1).
#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::plugins {

inline constexpr std::string_view kRegistryEntrySchema =
    "avui.registry-entry/v1";

// Closed nine-kind set (AVUI-PLG-001). Ordinals are stable contract surface
// (inspection projections serialize the plural spelling).
enum class RegistryKind : std::uint8_t {
  Widgets,
  Providers,
  Commands,
  Transforms,
  Themes,
  Backends,
  Serializers,
  ConfigExtensions,
  DevTools,
};

// Plural spelling used by `avui.registry-entry/v1` documents.
std::string registry_kind_spelling(RegistryKind kind);
// Frozen singular name-prefix mapping (schema: widgets->`widget`, …,
// dev-tools->`devtool`).
std::string registry_kind_prefix(RegistryKind kind);
bool registry_kind_from_spelling(std::string_view spelling, RegistryKind &out);

enum class FactoryStatus : std::uint8_t { InProcess, Inert };
enum class ApiStability : std::uint8_t { Stable, Provisional, Internal };
enum class TrustIsolation : std::uint8_t {
  InProcessTrusted,
  OutOfProcessIsolated,
};
enum class EntryStatus : std::uint8_t { Active, Deprecated, Withdrawn };

std::string factory_status_spelling(FactoryStatus value);
std::string api_stability_spelling(ApiStability value);
std::string trust_isolation_spelling(TrustIsolation value);
std::string entry_status_spelling(EntryStatus value);

struct EntryOrigin {
  std::string package;   // `avui-core` for framework built-ins (AVUI-CFG-021)
  std::string publisher; // user-safe
  std::optional<std::string> path; // exactly one of path/uri
  std::optional<std::string> uri;
  std::optional<std::string> hash; // optional `sha256:<64 hex>` (N-39)
};

struct EntryDeprecation {
  std::string code;            // `AVL-<UPPER-SNAKE>` (AVUI-MAINT-002)
  std::string migration_note;  // user-safe
  std::string removal_version; // SemVer, never earlier than next major
};

struct RegistryEntry {
  RegistryKind kind = RegistryKind::Widgets;
  std::string name;
  std::string version;       // SemVer of the entry itself
  std::string framework;     // compatible framework version range
  std::string config_schema; // stable schema id, or the token `avui:empty`
  std::string summary;       // user-safe single line
  std::vector<std::string> capabilities;
  EntryOrigin origin;
  FactoryStatus factory_status = FactoryStatus::InProcess;
  ApiStability api_stability = ApiStability::Stable;
  TrustIsolation trust_isolation = TrustIsolation::InProcessTrusted;
  std::uint16_t priority = 0; // listing order only; never duplicate resolution
  EntryStatus status = EntryStatus::Active;
  bool override_acknowledged = false;
  std::optional<EntryDeprecation> deprecation;
};

// Closed violation classes — the frozen rule-id set of the shared corpus
// manifest (tests/plugins/manifest.json). A violation is reported as its
// rule-id spelling so rejection diagnostics name the declared class.
//
// `entry.schema-discriminator` is an implementation-facing addition used when
// the self-describing `schema` member is missing or wrong; every other class
// is a corpus rule id.
struct ViolationClasses {
  static constexpr std::string_view kBounds = "bounds";
  static constexpr std::string_view kCapabilityGrammar = "capability-grammar";
  static constexpr std::string_view kClosedMembers = "closed-members";
  static constexpr std::string_view kConfigSchemaId = "config-schema-id";
  static constexpr std::string_view kDeprecationRecord = "deprecation-record";
  static constexpr std::string_view kFrameworkRange = "framework-range";
  static constexpr std::string_view kKindClosed = "kind-closed";
  static constexpr std::string_view kNameGrammar = "name-grammar";
  static constexpr std::string_view kNameKindCorrespondence =
      "name-kind-correspondence";
  static constexpr std::string_view kNoFactorySerialization =
      "no-factory-serialization";
  static constexpr std::string_view kOriginSupplyChain = "origin-supply-chain";
  static constexpr std::string_view kSafeDiagnostics = "safe-diagnostics";
  static constexpr std::string_view kSemver = "semver";
  static constexpr std::string_view kStatusClosed = "status-closed";
  static constexpr std::string_view kTrustIsolation = "trust-isolation";
  static constexpr std::string_view kSchemaDiscriminator =
      "entry.schema-discriminator";
};

// Document bounds (deterministic rejection before any mutation).
inline constexpr std::size_t kMaxDocumentBytes = 64u * 1024u;
inline constexpr std::size_t kMaxDocumentDepth = 4;
inline constexpr std::size_t kMaxNameBytes = 512;
inline constexpr std::size_t kMaxFrameworkBytes = 256;
inline constexpr std::size_t kMaxCapabilityItems = 32;
inline constexpr std::size_t kMaxCapabilityBytes = 128;
inline constexpr std::size_t kMaxOriginPackageBytes = 256;
inline constexpr std::size_t kMaxSafeTextBytes = 256;
inline constexpr std::size_t kMaxOriginPathBytes = 1024;
inline constexpr std::size_t kMaxOriginUriBytes = 2048;
inline constexpr std::size_t kMaxConfigSchemaBytes = 256;
inline constexpr std::size_t kMaxDeprecationCodeBytes = 64;

// Field grammars shared with the registry/manager layers.
bool valid_entry_name(std::string_view name);
bool valid_entry_name_for_kind(std::string_view name, RegistryKind kind);
bool valid_semver(std::string_view value);
bool valid_framework_range(std::string_view value);
bool valid_capability_name(std::string_view value);
bool valid_config_schema_id(std::string_view value);
bool safe_text(std::string_view value); // non-empty, no C0/C1-excluded controls
bool valid_deprecation_code(std::string_view value);

// Deterministic origin spelling for duplicate/override diagnostics:
// `<package>@<path-or-uri>` — two origins are always distinguishable when
// their locations differ (AVUI-PLG-005/006 name both origins).
std::string origin_spelling(const EntryOrigin &origin);

// Validate one serialized registry-entry document against the closed
// `avui.registry-entry/v1` rules. Returns the sorted, de-duplicated violation
// classes; empty means valid. Pure: never throws, never executes factories.
std::vector<std::string>
validate_entry_document(const nlohmann::json &document);

// Parse a validated document. Throws std::invalid_argument (bounded message,
// no hostile echo) when the document violates the closed rules; the message
// names the violation classes. Callers should validate first and reject on
// violations before calling this.
RegistryEntry entry_from_json(const nlohmann::json &document);

// Canonical serialized projection: closed member set, sorted keys, compact
// separators — byte-identical to the corpus canonical form (sorted keys, no
// insignificant whitespace) for accepted entries. `overrideAcknowledged` is
// emitted only when true; `deprecation` only when present; so a round trip
// through entry_from_json reproduces the original canonical bytes.
nlohmann::json entry_to_json(const RegistryEntry &entry);

} // namespace avui::plugins

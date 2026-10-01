// Declarative validation — Table 8.8 stages 6-9.
#pragma once

#include <filesystem>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#include <avui/config/schema.hpp>

namespace avui {
class WidgetRegistry;
namespace data {
class ProviderRegistry;
}
}

namespace avui::config {

// True when the path's DACL grants Everyone write (the Windows form of
// the POSIX world-writable plugin-path rule; false where not applicable).
bool plugin_path_world_writable(const std::filesystem::path& path);

// Immutable metadata snapshot used by non-executing validation. The core
// snapshot is derived from AVUI's typed registries; applications may add
// their own pre-registered metadata without loading plugins during validation.
struct DeclarativeCatalog {
    std::set<std::string> widget_types;
    std::set<std::string> provider_types;
    std::set<std::string> model_types;
    std::set<std::string> parser_types;
    std::set<std::string> transform_types;
    std::set<std::string> command_names;
    std::set<std::string> plugin_names;

    // Widget types that admit ordered children, and the exact named slots
    // admitted by any slot-based registered type (AVUI-CFG-008).
    std::set<std::string> child_container_types;
    std::set<std::string> focusable_widget_types;
    std::map<std::string, std::set<std::string>> widget_slots;
    // Generated profiles cannot enumerate custom types already registered by
    // an embedding. Exact-registry snapshots place those trusted names here;
    // ad-hoc catalog additions remain profile-gated by default.
    std::set<std::string> profile_independent_widget_types;
    // Self-contained schema fragments from already-registered metadata.
    // Validation never invokes the associated factories.
    std::map<std::string, nlohmann::json> widget_config_schemas;
};

DeclarativeCatalog core_declarative_catalog();

// Snapshot the exact supplied widget registry for inert stages 6-10 while
// retaining AVUI's core provider/model/parser/transform/command metadata.
// No factory is invoked. Custom names become declaratively usable immediately
// after registration, as required by AVUI-WID-032.
DeclarativeCatalog declarative_catalog(const WidgetRegistry& registry);

// Exact widget + provider snapshot for embeddings with real extension
// providers. Optional-capability names become valid only after their concrete
// registration is present; no factory is invoked during this snapshot.
DeclarativeCatalog declarative_catalog(
    const WidgetRegistry& widgets,
    const data::ProviderRegistry& providers);

struct RegistryValidationOptions {
    DeclarativeCatalog catalog = core_declarative_catalog();
    // CLI --profile seam. Empty uses application.profile from the document.
    std::optional<std::string> profile_override;
    // A runtime loader may resolve selected optional package declarations
    // after inert validation and before terminal mode. Type references still
    // resolve only through the catalog; this flag applies only to plugins[].
    bool allow_optional_plugin_declarations = false;
    std::size_t max_diagnostics = 256;
};

// Stage 6: resolve stable type/profile/plugin names without constructing
// factories or importing code.
SourceResult validate_app_registry(SourceDocument document,
                                   RegistryValidationOptions options = {});

// Stage 7: resolve the closed reference-prefix set against declarations and
// framework metadata, check duplicate identities, and validate tree
// children/slot composition.
SourceResult validate_app_references(SourceDocument document,
                                     RegistryValidationOptions options = {});

struct SemanticValidationOptions {
    DeclarativeCatalog catalog = core_declarative_catalog();
    // Promote catalog entries whose default severity is `error-leaning`.
    bool strict = false;
    std::size_t max_diagnostics = 256;
};

// Stage 8: cross-node semantic invariants plus the generated closed lint
// catalog. Suppressions come only from settings.lint.disable.
SourceResult validate_app_semantics(SourceDocument document,
                                    SemanticValidationOptions options = {});

SourceResult load_semantically_validated_app(
    const std::filesystem::path& root_path,
    CompositionOptions composition_options = {},
    StructuralValidationOptions structural_options = {},
    RegistryValidationOptions registry_options = {},
    SemanticValidationOptions semantic_options = {});

enum class TrustStance { InspectOnly, Restricted, Trusted };
std::string_view to_string(TrustStance stance) noexcept;

struct SecurityClassification {
    bool executable_artifact = false;
    std::set<std::string> required_capabilities;
    std::set<std::string> requested_capabilities;

    nlohmann::json to_json() const;
};

struct SecurityValidationOptions {
    TrustStance trust = TrustStance::InspectOnly;
    std::optional<std::string> profile_override;
    // Attributable grants supplied by CLI/embedding policy. Document
    // settings.capabilities requests never grant themselves authority.
    std::set<std::string> granted_capabilities;
    bool no_shell = false;
    bool check_file_permissions = true;
    // Config-declared file/cwd/theme/persistence/plugin paths must remain
    // within these roots. Empty disables path-root checks for in-memory use;
    // the file-loading entry point defaults it to the root document parent.
    std::vector<std::filesystem::path> allowed_path_roots;
    std::size_t max_diagnostics = 256;
};

SecurityClassification classify_app_security(const SourceDocument& document);

// Stage 9: trust/profile/capability decisions, executable classification,
// shell policy, source ownership/mode checks, and declared path hygiene.
SourceResult validate_app_security(SourceDocument document,
                                   SecurityValidationOptions options = {});

SourceResult load_security_validated_app(
    const std::filesystem::path& root_path,
    CompositionOptions composition_options = {},
    StructuralValidationOptions structural_options = {},
    RegistryValidationOptions registry_options = {},
    SemanticValidationOptions semantic_options = {},
    SecurityValidationOptions security_options = {});

struct ConstructionPlanOptions {
    DeclarativeCatalog catalog = core_declarative_catalog();
    std::optional<std::string> profile_override;
    bool strict_unknown_keys = false;
    std::size_t max_diagnostics = 256;
};

struct ConstructionPlan {
    // Deterministic, JSON-compatible effective plan. It contains no runtime
    // pointers, factories, handles, or resolved secret values.
    nlohmann::json value;

    nlohmann::json to_json() const { return value; }
};

struct ConstructionResult {
    SourceResult source;
    std::optional<ConstructionPlan> plan;

    bool has_errors() const noexcept { return source.has_errors(); }
    bool ok() const noexcept { return plan.has_value() && source.ok(); }
};

// Stage 10: materialize a deterministic off-terminal build plan and prove
// post-build graph invariants without invoking any registered factory.
ConstructionResult build_app_construction_plan(
    SourceDocument document, ConstructionPlanOptions options = {});

// Complete Table 8.8 stages 1-10 entry point for every config-loading CLI.
ConstructionResult load_fully_validated_app(
    const std::filesystem::path& root_path,
    CompositionOptions composition_options = {},
    StructuralValidationOptions structural_options = {},
    RegistryValidationOptions registry_options = {},
    SemanticValidationOptions semantic_options = {},
    SecurityValidationOptions security_options = {},
    ConstructionPlanOptions construction_options = {});

// Shared stages 1-7 entry point. All stages remain off-terminal and inert.
SourceResult
load_resolved_app(const std::filesystem::path& root_path,
                  CompositionOptions composition_options = {},
                  StructuralValidationOptions structural_options = {},
                  RegistryValidationOptions registry_options = {});

} // namespace avui::config

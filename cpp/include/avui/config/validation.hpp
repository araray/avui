// Declarative registry/reference validation — Table 8.8 stages 6-7.
#pragma once

#include <filesystem>
#include <map>
#include <optional>
#include <set>
#include <string>

#include <avui/config/schema.hpp>

namespace avui::config {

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
};

DeclarativeCatalog core_declarative_catalog();

struct RegistryValidationOptions {
    DeclarativeCatalog catalog = core_declarative_catalog();
    // CLI --profile seam. Empty uses application.profile from the document.
    std::optional<std::string> profile_override;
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

// Shared stages 1-7 entry point. All stages remain off-terminal and inert.
SourceResult
load_resolved_app(const std::filesystem::path& root_path,
                  CompositionOptions composition_options = {},
                  StructuralValidationOptions structural_options = {},
                  RegistryValidationOptions registry_options = {});

} // namespace avui::config

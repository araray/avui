// Generated schema publication + structural validation (Table 8.8 stage 5).
#pragma once

#include <cstddef>
#include <filesystem>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/composition.hpp>

namespace avui::config {

struct StructuralValidationOptions {
    // CI/migration mode: unknown keys remain errors even when the document
    // requests settings.unknown_keys: warn (AVUI-CFG-014).
    bool strict_unknown_keys = false;
    // Accumulate defects without allowing a hostile document to create an
    // unbounded diagnostic vector.
    std::size_t max_diagnostics = 256;
};

// Exact generated artifact published by the future `avui schema` command.
std::string_view app_schema_json() noexcept;
const nlohmann::json& app_schema_document();
std::string_view profile_matrix_json() noexcept;
const nlohmann::json& profile_matrix_document();
std::string_view lint_catalog_json() noexcept;
const nlohmann::json& lint_catalog_document();

// Validate one include-expanded/interpolated document against the generated
// JSON Schema. No registry lookup, construction, plugin loading, provider
// execution, or terminal I/O occurs here.
SourceResult validate_app_structure(SourceDocument document,
                                    StructuralValidationOptions options = {});

// Validate one subtree against a self-contained registered JSON-Schema
// fragment using the same diagnostics, provenance, strictness, and bounds as
// stage 5. `$ref` values resolve within `schema` (AVUI-WID-032).
std::vector<Diagnostic> validate_schema_fragment(
    const SourceDocument& document, const nlohmann::json& value,
    const nlohmann::json& schema, std::string object_path,
    StructuralValidationOptions options = {});

// Shared stages 1-5 entry point for CLI/library consumers.
SourceResult load_structurally_validated_app(
    const std::filesystem::path& root_path,
    CompositionOptions composition_options = {},
    StructuralValidationOptions validation_options = {});

} // namespace avui::config

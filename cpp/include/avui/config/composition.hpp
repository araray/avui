// Declarative include expansion and interpolation — Table 8.8 stages 3-4
// (AVUI-CFG-016…020/027). File imports resolve as a bounded DAG with source
// provenance; interpolation is typed, explicit, non-recursive, and preserves
// secret references without ever resolving secret values.
#pragma once

#include <filesystem>
#include <functional>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/source.hpp>

namespace avui::config {

struct CompositionOptions {
    // Per-document parser ceilings. Import graph ceilings are independent so
    // lowering include depth does not accidentally reject ordinary YAML
    // nesting in each source document.
    SourceLimits source_limits;
    std::size_t max_import_depth = 32;
    std::size_t max_expanded_nodes = 100000;
    std::size_t max_expanded_bytes = 16u * 1024u * 1024u;
    std::size_t max_interpolation_file_bytes = 64u * 1024u;

    // Typed values supplied by the future repeatable CLI --set surface.
    std::map<std::string, nlohmann::json> arguments;
    // Empty means process getenv. Tests/embedders can inject an inert source.
    std::function<std::optional<std::string>(std::string_view)> environment;

    // File imports and ${file:} reads must remain under one of these roots.
    // Empty defaults to the root configuration file's parent directory.
    std::vector<std::filesystem::path> file_roots;
};

// Load one root configuration, recursively expand local file imports, apply
// typed merge/!append semantics, namespace aliased declarations, then resolve
// ${env:}, ${file:}, ${arg:}, and ${cfg:}. ${secret:} remains an opaque marked
// reference. Package/network imports are rejected by this core offline path;
// package resolution is a separate staged capability (AVUI-CFG-017/021).
SourceResult load_composed_app(const std::filesystem::path& root_path,
                               CompositionOptions options = {});

// Stage-4 entry point for an already include-expanded in-memory document.
// `root_path` supplies the default file root and fallback provenance base.
SourceResult interpolate_app(SourceDocument document,
                             const std::filesystem::path& root_path,
                             CompositionOptions options = {});

} // namespace avui::config

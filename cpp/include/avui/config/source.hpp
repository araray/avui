// Declarative source loading — validation stages 1-2 of Table 8.8
// (AVUI-CFG-003/004/005/016/027). YAML 1.2 and JSON enter through one safe,
// bounded parser and produce the same JSON-compatible data model plus
// file/line/column provenance. No document content is executed.
#pragma once

#include <cstddef>
#include <cstdint>
#include <map>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::config {

inline constexpr std::string_view kAppSchema = "avui.app/v1";

enum class DiagnosticSeverity { Info, Warning, Error };

std::string_view to_string(DiagnosticSeverity severity) noexcept;

struct SourceLocation {
    std::string file;
    std::size_t line = 1;
    std::size_t column = 1;

    bool operator==(const SourceLocation& other) const noexcept {
        return file == other.file && line == other.line &&
               column == other.column;
    }
};

struct Diagnostic {
    std::string code;
    DiagnosticSeverity severity = DiagnosticSeverity::Error;
    std::string message;
    SourceLocation location;
    // RFC 6901 JSON Pointer into the expanded document; empty means root.
    std::string object_path;
    std::optional<std::string> suggestion;
    // Import sites from the root document to the file containing `location`.
    std::vector<SourceLocation> import_chain;

    nlohmann::json to_json() const;
};

struct SourceLimits {
    // Import expansion has the same registered byte/node/depth defaults
    // (§8.3.1). Parsing enforces them before later expansion can begin.
    std::size_t max_bytes = 16u * 1024u * 1024u;
    std::size_t max_nodes = 100000;
    std::size_t max_depth = 32;
};

struct SourceDocument {
    nlohmann::json value;
    // Provenance is indexed by RFC 6901 JSON Pointer. Every converted node,
    // including the root at "", has an entry.
    std::map<std::string, SourceLocation> provenance;
    std::map<std::string, std::vector<SourceLocation>> import_chains;
    // Paths of sequences explicitly tagged !append. The tag is composition
    // metadata and never leaks into the abstract JSON-compatible model.
    std::set<std::string> append_sequences;
    // Whole or embedded ${secret:...} references discovered at stage 4.
    std::set<std::string> secret_paths;
    std::size_t source_bytes = 0;
    std::size_t node_count = 0;

    SourceLocation location_for(std::string_view object_path) const;
    std::vector<SourceLocation>
    import_chain_for(std::string_view object_path) const;
};

struct SourceResult {
    std::optional<SourceDocument> document;
    std::vector<Diagnostic> diagnostics;
    // Stable fingerprint of the bytes presented to the parser. Watchers use
    // it to suppress duplicate validation work/diagnostics while still
    // detecting same-size, same-timestamp file replacements.
    std::uint64_t source_fingerprint = 0;
    // I/O/environment faults map to CLI exit 2; document-content failures map
    // to exit 1 (AVUI-CLI-003).
    bool environment_error = false;

    bool has_errors() const noexcept;
    bool ok() const noexcept { return document.has_value() && !has_errors(); }
};

// Parse arbitrary declarative data with the same safe, bounded YAML 1.2
// front end as application documents, but without imposing an application
// schema identifier. This is the shared entry point for separately versioned
// pure-data documents such as avui.theme/v1.
SourceResult parse_data_source(std::string_view text,
                               std::string source_name = "<memory>",
                               SourceLimits limits = {});

// Bounded file counterpart of parse_data_source().
SourceResult load_data_source(const std::string& path,
                              SourceLimits limits = {});

// Parse text as safe YAML 1.2 core-schema input. JSON is accepted through the
// same front end because it is a YAML 1.2 subset (AVUI-CFG-003). This performs
// Table 8.8 stages 1 (syntax) and 2 (exact schema identifier).
SourceResult parse_app_source(std::string_view text,
                              std::string source_name = "<memory>",
                              SourceLimits limits = {});

// Bounded file front end. File-open/read failures are environment faults;
// malformed contents are ordinary accumulated diagnostics.
SourceResult load_app_source(const std::string& path, SourceLimits limits = {});

} // namespace avui::config

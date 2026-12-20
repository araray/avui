// Declarative include composition + interpolation (Table 8.8 stages 3-4).
#include <avui/config/composition.hpp>
#include "packages.hpp"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <set>
#include <sstream>
#include <utility>

#include <avui/text/utf8.hpp>

namespace avui::config {
namespace {

constexpr std::string_view kImportShape = "AVC-IMPORT-SHAPE";
constexpr std::string_view kImportPath = "AVC-IMPORT-PATH";
constexpr std::string_view kImportNetwork = "AVC-IMPORT-NETWORK";
constexpr std::string_view kImportPackage = "AVC-IMPORT-PACKAGE";
constexpr std::string_view kImportCycle = "AVC-IMPORT-CYCLE";
constexpr std::string_view kImportLimit = "AVC-IMPORT-LIMIT";
constexpr std::string_view kImportAlias = "AVC-IMPORT-ALIAS";
constexpr std::string_view kMergeType = "AVC-IMPORT-TYPE";
constexpr std::string_view kInterpolationSyntax = "AVC-INTERPOLATION-SYNTAX";
constexpr std::string_view kInterpolationSource = "AVC-INTERPOLATION-SOURCE";
constexpr std::string_view kInterpolationUnresolved =
    "AVC-INTERPOLATION-UNRESOLVED";
constexpr std::string_view kInterpolationCycle = "AVC-INTERPOLATION-CYCLE";
constexpr std::string_view kInterpolationFile = "AVC-INTERPOLATION-FILE";
constexpr std::string_view kInterpolationPath = "AVC-INTERPOLATION-PATH";

std::string pointer_escape(std::string_view key) {
    std::string out;
    out.reserve(key.size());
    for (const char c : key) {
        if (c == '~') {
            out += "~0";
        } else if (c == '/') {
            out += "~1";
        } else {
            out.push_back(c);
        }
    }
    return out;
}

std::string child_path(std::string_view parent, std::string_view key) {
    return std::string(parent) + "/" + pointer_escape(key);
}

std::string index_path(std::string_view parent, std::size_t index) {
    return std::string(parent) + "/" + std::to_string(index);
}

bool path_belongs_to(std::string_view path, std::string_view root) {
    if (root.empty()) {
        return true;
    }
    return path == root || (path.size() > root.size() &&
                            path.compare(0, root.size(), root) == 0 &&
                            path[root.size()] == '/');
}

std::string location_text(const SourceLocation& where) {
    return where.file + ":" + std::to_string(where.line) + ":" +
           std::to_string(where.column);
}

void erase_metadata(SourceDocument& document, std::string_view root) {
    for (auto it = document.provenance.begin();
         it != document.provenance.end();) {
        it = path_belongs_to(it->first, root) ? document.provenance.erase(it)
                                              : std::next(it);
    }
    for (auto it = document.import_chains.begin();
         it != document.import_chains.end();) {
        it = path_belongs_to(it->first, root) ? document.import_chains.erase(it)
                                              : std::next(it);
    }
    for (auto it = document.append_sequences.begin();
         it != document.append_sequences.end();) {
        it = path_belongs_to(*it, root) ? document.append_sequences.erase(it)
                                        : std::next(it);
    }
    for (auto it = document.secret_paths.begin();
         it != document.secret_paths.end();) {
        it = path_belongs_to(*it, root) ? document.secret_paths.erase(it)
                                        : std::next(it);
    }
}

void copy_metadata(const SourceDocument& source, std::string_view source_root,
                   SourceDocument& destination,
                   std::string_view destination_root) {
    const auto remap = [source_root, destination_root](std::string_view path) {
        return std::string(destination_root) +
               std::string(path.substr(source_root.size()));
    };
    for (const auto& [path, where] : source.provenance) {
        if (path_belongs_to(path, source_root)) {
            destination.provenance[remap(path)] = where;
        }
    }
    for (const auto& [path, chain] : source.import_chains) {
        if (path_belongs_to(path, source_root)) {
            destination.import_chains[remap(path)] = chain;
        }
    }
    for (const std::string& path : source.append_sequences) {
        if (path_belongs_to(path, source_root)) {
            destination.append_sequences.insert(remap(path));
        }
    }
    for (const std::string& path : source.secret_paths) {
        if (path_belongs_to(path, source_root)) {
            destination.secret_paths.insert(remap(path));
        }
    }
}

void set_import_chain(SourceDocument& document,
                      const std::vector<SourceLocation>& chain) {
    for (const auto& [path, unused] : document.provenance) {
        (void)unused;
        document.import_chains[path] = chain;
    }
}

void stamp_metadata(SourceDocument& document, const nlohmann::json& value,
                    const std::string& path, const SourceLocation& location,
                    const std::vector<SourceLocation>& import_chain) {
    document.provenance[path] = location;
    document.import_chains[path] = import_chain;
    if (value.is_object()) {
        for (auto it = value.begin(); it != value.end(); ++it) {
            stamp_metadata(document, it.value(), child_path(path, it.key()),
                           location, import_chain);
        }
    } else if (value.is_array()) {
        for (std::size_t index = 0; index < value.size(); ++index) {
            stamp_metadata(document, value[index], index_path(path, index),
                           location, import_chain);
        }
    }
}

enum class JsonShape { Mapping, Sequence, Scalar };

JsonShape shape_of(const nlohmann::json& value) {
    if (value.is_object()) {
        return JsonShape::Mapping;
    }
    if (value.is_array()) {
        return JsonShape::Sequence;
    }
    return JsonShape::Scalar;
}

std::string shape_name(JsonShape shape) {
    switch (shape) {
    case JsonShape::Mapping:
        return "mapping";
    case JsonShape::Sequence:
        return "sequence";
    case JsonShape::Scalar:
        return "scalar";
    }
    return "scalar";
}

void add_diagnostic(std::vector<Diagnostic>& diagnostics,
                    const SourceDocument& document, std::string code,
                    std::string message, std::string path,
                    std::optional<std::string> suggestion = std::nullopt) {
    diagnostics.push_back(
        Diagnostic{std::move(code), DiagnosticSeverity::Error,
                   std::move(message), document.location_for(path), path,
                   std::move(suggestion), document.import_chain_for(path)});
}

void copy_json_subtree(const SourceDocument& source,
                       const nlohmann::json& source_value,
                       std::string_view source_path,
                       SourceDocument& destination,
                       nlohmann::json& destination_value,
                       std::string_view destination_path) {
    destination_value = source_value;
    erase_metadata(destination, destination_path);
    copy_metadata(source, source_path, destination, destination_path);
}

void merge_value(SourceDocument& base, nlohmann::json& base_value,
                 const SourceDocument& overlay,
                 const nlohmann::json& overlay_value, const std::string& path,
                 std::vector<Diagnostic>& diagnostics) {
    const JsonShape base_shape = shape_of(base_value);
    const JsonShape overlay_shape = shape_of(overlay_value);
    if (base_shape != overlay_shape && base_shape != JsonShape::Scalar &&
        overlay_shape != JsonShape::Scalar) {
        const SourceLocation old_location = base.location_for(path);
        const SourceLocation new_location = overlay.location_for(path);
        add_diagnostic(diagnostics, overlay, std::string(kMergeType),
                       "cannot merge " + shape_name(overlay_shape) + " from " +
                           location_text(new_location) + " over " +
                           shape_name(base_shape) + " from " +
                           location_text(old_location),
                       path);
        return;
    }
    if (base_shape != overlay_shape) {
        const SourceLocation old_location = base.location_for(path);
        const SourceLocation new_location = overlay.location_for(path);
        add_diagnostic(diagnostics, overlay, std::string(kMergeType),
                       "cannot replace " + shape_name(base_shape) + " from " +
                           location_text(old_location) + " with " +
                           shape_name(overlay_shape) + " from " +
                           location_text(new_location),
                       path);
        return;
    }

    if (overlay_shape == JsonShape::Mapping) {
        base.provenance[path] = overlay.location_for(path);
        base.import_chains[path] = overlay.import_chain_for(path);
        for (auto it = overlay_value.begin(); it != overlay_value.end(); ++it) {
            const std::string child = child_path(path, it.key());
            auto base_child = base_value.find(it.key());
            if (base_child == base_value.end()) {
                base_value[it.key()] = it.value();
                copy_metadata(overlay, child, base, child);
            } else {
                merge_value(base, *base_child, overlay, it.value(), child,
                            diagnostics);
            }
        }
        return;
    }

    if (overlay_shape == JsonShape::Sequence &&
        overlay.append_sequences.find(path) != overlay.append_sequences.end()) {
        const std::size_t offset = base_value.size();
        for (std::size_t index = 0; index < overlay_value.size(); ++index) {
            base_value.push_back(overlay_value[index]);
            copy_metadata(overlay, index_path(path, index), base,
                          index_path(path, offset + index));
        }
        base.provenance[path] = overlay.location_for(path);
        base.import_chains[path] = overlay.import_chain_for(path);
        base.append_sequences.insert(path);
        return;
    }

    copy_json_subtree(overlay, overlay_value, path, base, base_value, path);
}

void merge_document(SourceDocument& base, const SourceDocument& overlay,
                    std::vector<Diagnostic>& diagnostics) {
    merge_value(base, base.value, overlay, overlay.value, "", diagnostics);
}

void remove_root_key(SourceDocument& document, const std::string& key) {
    if (!document.value.is_object()) {
        return;
    }
    document.value.erase(key);
    erase_metadata(document, child_path("", key));
}

bool valid_alias(std::string_view alias) {
    if (alias.empty() ||
        std::isalpha(static_cast<unsigned char>(alias.front())) == 0) {
        return false;
    }
    return std::all_of(alias.begin() + 1, alias.end(), [](unsigned char c) {
        return std::isalnum(c) != 0 || c == '-' || c == '_';
    });
}

std::set<std::string> mapping_names(const SourceDocument& document,
                                    const std::string& section) {
    std::set<std::string> out;
    const auto found = document.value.find(section);
    if (found != document.value.end() && found->is_object()) {
        for (auto it = found->begin(); it != found->end(); ++it) {
            out.insert(it.key());
        }
    }
    return out;
}

void collect_widget_ids(const nlohmann::json& value,
                        std::set<std::string>& ids) {
    if (value.is_object()) {
        const auto id = value.find("id");
        const auto type = value.find("type");
        if (id != value.end() && id->is_string() && type != value.end() &&
            type->is_string()) {
            ids.insert(id->get<std::string>());
        }
        for (auto it = value.begin(); it != value.end(); ++it) {
            collect_widget_ids(it.value(), ids);
        }
    } else if (value.is_array()) {
        for (const auto& child : value) {
            collect_widget_ids(child, ids);
        }
    }
}

std::string namespaced_reference(std::string value, std::string_view alias,
                                 const std::set<std::string>& local_names) {
    std::size_t best = 0;
    for (const std::string& name : local_names) {
        if (value == name || (value.size() > name.size() &&
                              value.compare(0, name.size(), name) == 0 &&
                              value[name.size()] == '.')) {
            best = std::max(best, name.size());
        }
    }
    if (best == 0) {
        return value;
    }
    return std::string(alias) + "/" + value;
}

void rewrite_references(
    nlohmann::json& value, std::string_view alias,
    const std::map<std::string, std::set<std::string>>& registries) {
    if (value.is_string()) {
        std::string text = value.get<std::string>();
        const std::size_t colon = text.find(':');
        if (colon != std::string::npos) {
            const std::string prefix = text.substr(0, colon);
            const auto registry = registries.find(prefix);
            if (registry != registries.end()) {
                text = prefix + ":" +
                       namespaced_reference(text.substr(colon + 1), alias,
                                            registry->second);
                value = std::move(text);
            }
        }
        return;
    }
    if (value.is_object()) {
        for (auto it = value.begin(); it != value.end(); ++it) {
            rewrite_references(it.value(), alias, registries);
        }
    } else if (value.is_array()) {
        for (auto& child : value) {
            rewrite_references(child, alias, registries);
        }
    }
}

void namespace_widget_ids(nlohmann::json& value, std::string_view alias) {
    if (value.is_object()) {
        auto id = value.find("id");
        const auto type = value.find("type");
        if (id != value.end() && id->is_string() && type != value.end() &&
            type->is_string()) {
            *id = std::string(alias) + "/" + id->get<std::string>();
        }
        for (auto it = value.begin(); it != value.end(); ++it) {
            namespace_widget_ids(it.value(), alias);
        }
    } else if (value.is_array()) {
        for (auto& child : value) {
            namespace_widget_ids(child, alias);
        }
    }
}

SourceDocument namespace_contribution(const SourceDocument& source,
                                      const std::string& alias) {
    const std::set<std::string> provider_names =
        mapping_names(source, "providers");
    const std::set<std::string> model_names = mapping_names(source, "models");
    const std::set<std::string> transform_names =
        mapping_names(source, "transforms");
    const std::set<std::string> command_names =
        mapping_names(source, "commands");
    const std::set<std::string> view_names = mapping_names(source, "views");
    std::set<std::string> widget_names;
    const auto views = source.value.find("views");
    if (views != source.value.end()) {
        collect_widget_ids(*views, widget_names);
    }
    std::set<std::string> theme_names;
    const auto themes = source.value.find("themes");
    if (themes != source.value.end() && themes->is_array()) {
        for (const auto& theme : *themes) {
            if (theme.is_object() && theme.contains("name") &&
                theme["name"].is_string()) {
                theme_names.insert(theme["name"].get<std::string>());
            }
        }
    }

    const std::map<std::string, std::set<std::string>> registries = {
        {"provider", provider_names},   {"model", model_names},
        {"transform", transform_names}, {"command", command_names},
        {"widget", widget_names},       {"theme", theme_names},
    };

    SourceDocument out;
    out.value = nlohmann::json::object();
    out.provenance[""] = source.location_for("");
    out.import_chains[""] = source.import_chain_for("");
    static const std::set<std::string> named_sections = {
        "providers", "models", "transforms", "commands", "views"};
    for (auto section = source.value.begin(); section != source.value.end();
         ++section) {
        const std::string section_path = child_path("", section.key());
        if (named_sections.find(section.key()) != named_sections.end() &&
            section->is_object()) {
            out.value[section.key()] = nlohmann::json::object();
            out.provenance[section_path] = source.location_for(section_path);
            out.import_chains[section_path] =
                source.import_chain_for(section_path);
            for (auto declaration = section->begin();
                 declaration != section->end(); ++declaration) {
                const std::string old_path =
                    child_path(section_path, declaration.key());
                const std::string new_path =
                    child_path(section_path, alias + "/" + declaration.key());
                out.value[section.key()][alias + "/" + declaration.key()] =
                    declaration.value();
                copy_metadata(source, old_path, out, new_path);
            }
        } else {
            out.value[section.key()] = section.value();
            copy_metadata(source, section_path, out, section_path);
        }
    }

    auto out_views = out.value.find("views");
    if (out_views != out.value.end()) {
        namespace_widget_ids(*out_views, alias);
    }
    auto bindings = out.value.find("bindings");
    if (bindings != out.value.end() && bindings->is_array()) {
        for (auto& binding : *bindings) {
            if (binding.is_object() && binding.contains("id") &&
                binding["id"].is_string()) {
                binding["id"] = alias + "/" + binding["id"].get<std::string>();
            }
        }
    }
    auto out_themes = out.value.find("themes");
    if (out_themes != out.value.end() && out_themes->is_array()) {
        for (auto& theme : *out_themes) {
            if (theme.is_object() && theme.contains("name") &&
                theme["name"].is_string()) {
                theme["name"] = alias + "/" + theme["name"].get<std::string>();
            }
        }
    }
    rewrite_references(out.value, alias, registries);
    out.source_bytes = source.source_bytes;
    out.node_count = source.node_count;
    return out;
}

std::filesystem::path canonical_path(const std::filesystem::path& path) {
    std::error_code error;
    std::filesystem::path canonical =
        std::filesystem::weakly_canonical(path, error);
    if (error) {
        canonical = path.lexically_normal();
    }
    // Native separators in every recorded origin/diagnostic: on Windows,
    // weakly_canonical preserves the appended component's forward slashes,
    // producing mixed-separator path strings in provenance records.
    canonical.make_preferred();
    return canonical;
}

bool is_within(const std::filesystem::path& path,
               const std::filesystem::path& root) {
    const std::filesystem::path normalized_path = canonical_path(path);
    const std::filesystem::path normalized_root = canonical_path(root);
    auto path_it = normalized_path.begin();
    for (auto root_it = normalized_root.begin();
         root_it != normalized_root.end(); ++root_it, ++path_it) {
        if (path_it == normalized_path.end() || *path_it != *root_it) {
            return false;
        }
    }
    return true;
}

class Composer {
  public:
    Composer(std::filesystem::path root, CompositionOptions options)
        : root_(canonical_path(std::move(root))), options_(std::move(options)) {
        if (options_.file_roots.empty()) {
            roots_.push_back(root_.parent_path());
        } else {
            for (const auto& path : options_.file_roots) {
                roots_.push_back(canonical_path(path));
            }
        }
    }

    SourceResult run() {
        SourceResult result;
        result.document = expand(root_, {}, 0);
        result.diagnostics = std::move(diagnostics_);
        result.environment_error = environment_error_;
        if (result.document.has_value()) {
            SourceResult interpolated =
                interpolate_app(std::move(*result.document), root_, options_);
            result.document = std::move(interpolated.document);
            result.diagnostics.insert(
                result.diagnostics.end(),
                std::make_move_iterator(interpolated.diagnostics.begin()),
                std::make_move_iterator(interpolated.diagnostics.end()));
            result.environment_error =
                result.environment_error || interpolated.environment_error;
        }
        return result;
    }

  private:
    std::optional<SourceDocument>
    expand(const std::filesystem::path& path,
           const std::vector<SourceLocation>& chain, std::size_t depth,
           std::optional<SourceDocument> package = std::nullopt) {
        if (depth > options_.max_import_depth) {
            Diagnostic diagnostic;
            diagnostic.code = std::string(kImportLimit);
            diagnostic.message =
                "import graph exceeds the configured depth ceiling of " +
                std::to_string(options_.max_import_depth);
            diagnostic.location = chain.empty()
                                      ? SourceLocation{path.string(), 1, 1}
                                      : chain.back();
            diagnostic.object_path = "";
            diagnostic.import_chain = chain;
            diagnostics_.push_back(std::move(diagnostic));
            return std::nullopt;
        }
        const std::filesystem::path canonical = canonical_path(path);
        const auto cycle = std::find(stack_.begin(), stack_.end(), canonical);
        if (cycle != stack_.end()) {
            std::ostringstream message;
            message << "import cycle: ";
            for (auto it = cycle; it != stack_.end(); ++it) {
                if (it != cycle) {
                    message << " -> ";
                }
                message << it->string();
            }
            message << " -> " << canonical.string();
            Diagnostic diagnostic;
            diagnostic.code = std::string(kImportCycle);
            diagnostic.message = message.str();
            diagnostic.location = chain.empty()
                                      ? SourceLocation{canonical.string(), 1, 1}
                                      : chain.back();
            diagnostic.object_path = "";
            diagnostic.import_chain = chain;
            diagnostics_.push_back(std::move(diagnostic));
            return std::nullopt;
        }

        stack_.push_back(canonical);
        SourceResult loaded;
        if (package) {
            loaded.document = std::move(package);
        } else {
            loaded = load_app_source(canonical.string(), options_.source_limits);
        }
        environment_error_ = environment_error_ || loaded.environment_error;
        for (Diagnostic& diagnostic : loaded.diagnostics) {
            diagnostic.import_chain = chain;
            diagnostics_.push_back(std::move(diagnostic));
        }
        if (!loaded.document.has_value()) {
            stack_.pop_back();
            return std::nullopt;
        }
        SourceDocument local = std::move(*loaded.document);
        set_import_chain(local, chain);
        total_bytes_ += local.source_bytes;
        total_nodes_ += local.node_count;
        if (total_bytes_ > options_.max_expanded_bytes ||
            total_nodes_ > options_.max_expanded_nodes) {
            add_diagnostic(
                diagnostics_, local, std::string(kImportLimit),
                "expanded import graph exceeds the configured total ceiling "
                "(bytes " +
                    std::to_string(total_bytes_) + "/" +
                    std::to_string(options_.max_expanded_bytes) + ", nodes " +
                    std::to_string(total_nodes_) + "/" +
                    std::to_string(options_.max_expanded_nodes) + ")",
                "");
            aggregate_limit_reached_ = true;
            stack_.pop_back();
            return std::nullopt;
        }

        SourceDocument accumulated;
        accumulated.value = nlohmann::json::object();
        accumulated.provenance[""] = local.location_for("");
        accumulated.import_chains[""] = chain;
        const auto imports = local.value.find("imports");
        if (imports != local.value.end()) {
            if (!imports->is_array()) {
                add_diagnostic(diagnostics_, local, std::string(kImportShape),
                               "imports must be a sequence", "/imports");
            } else {
                for (std::size_t index = 0; index < imports->size(); ++index) {
                    const std::string import_path =
                        index_path("/imports", index);
                    const nlohmann::json& declaration = (*imports)[index];
                    if (!declaration.is_object() ||
                        !declaration.contains("from") ||
                        !declaration["from"].is_string()) {
                        add_diagnostic(diagnostics_, local,
                                       std::string(kImportShape),
                                       "each import must be a mapping with "
                                       "string key 'from'",
                                       import_path);
                        continue;
                    }
                    const std::string from =
                        declaration["from"].get<std::string>();
                    std::optional<std::string> alias;
                    if (declaration.contains("as")) {
                        if (!declaration["as"].is_string() ||
                            !valid_alias(
                                declaration["as"].get<std::string>())) {
                            add_diagnostic(diagnostics_, local,
                                           std::string(kImportAlias),
                                           "import alias must start with a "
                                           "letter and contain "
                                           "only letters, digits, '-' or '_'",
                                           child_path(import_path, "as"));
                            continue;
                        }
                        alias = declaration["as"].get<std::string>();
                    }
                    std::filesystem::path resolved;
                    std::optional<SourceDocument> prepared;
                    if (from.rfind("pkg:", 0) == 0) {
                        try {
                            auto result = packages::resolve(
                                root_.parent_path(), declaration, options_.source_limits);
                            resolved = std::move(result.first);
                            prepared = std::move(result.second);
                        } catch (const std::exception& error) {
                            add_diagnostic(diagnostics_, local, std::string(kImportPackage),
                                           from.substr(0, 384) + ": " + error.what(),
                                           child_path(import_path, "from"));
                            continue;
                        }
                    } else if (package) {
                        add_diagnostic(diagnostics_, local, std::string(kImportPackage),
                                       "package dependencies must be locked pkg: imports",
                                       child_path(import_path, "from"));
                        continue;
                    } else {
                        if (from.find("://") != std::string::npos) {
                            add_diagnostic(
                                diagnostics_, local, std::string(kImportNetwork),
                                "network imports are disabled in the core offline "
                                "loader",
                                child_path(import_path, "from"));
                            continue;
                        }
                        std::string relative = from;
                        if (relative.rfind("file:", 0) == 0) {
                            relative.erase(0, 5);
                        }
                        if (relative.empty()) {
                            add_diagnostic(diagnostics_, local,
                                           std::string(kImportPath),
                                           "file import path must not be empty",
                                           child_path(import_path, "from"));
                            continue;
                        }
                        const std::filesystem::path raw(relative);
                        if (raw.is_absolute()) {
                            add_diagnostic(diagnostics_, local,
                                           std::string(kImportPath),
                                           "file import paths must be relative",
                                           child_path(import_path, "from"));
                            continue;
                        }
                        resolved =
                            canonical_path(canonical.parent_path() / raw);
                    }
                    const bool allowed =
                        std::any_of(roots_.begin(), roots_.end(),
                                    [&resolved](const auto& root) {
                                        return is_within(resolved, root);
                                    });
                    if (!allowed) {
                        add_diagnostic(
                            diagnostics_, local, std::string(kImportPath),
                            "file import escapes the configured roots",
                            child_path(import_path, "from"));
                        continue;
                    }
                    std::vector<SourceLocation> child_chain = chain;
                    child_chain.push_back(local.location_for(import_path));
                    std::optional<SourceDocument> child =
                        expand(resolved, child_chain, depth + 1, std::move(prepared));
                    if (!child.has_value()) {
                        if (aggregate_limit_reached_) {
                            break;
                        }
                        continue;
                    }
                    remove_root_key(*child, "schema");
                    remove_root_key(*child, "application");
                    remove_root_key(*child, "imports");
                    SourceDocument contribution =
                        alias.has_value()
                            ? namespace_contribution(*child, *alias)
                            : std::move(*child);
                    merge_document(accumulated, contribution, diagnostics_);
                }
            }
        }
        remove_root_key(local, "imports");
        merge_document(accumulated, local, diagnostics_);
        accumulated.source_bytes = total_bytes_;
        accumulated.node_count = total_nodes_;
        stack_.pop_back();
        return accumulated;
    }

    std::filesystem::path root_;
    CompositionOptions options_;
    std::vector<std::filesystem::path> roots_;
    std::vector<std::filesystem::path> stack_;
    std::vector<Diagnostic> diagnostics_;
    std::size_t total_bytes_ = 0;
    std::size_t total_nodes_ = 0;
    bool aggregate_limit_reached_ = false;
    bool environment_error_ = false;
};

struct Substitution {
    std::size_t begin = 0;
    std::size_t end = 0;
    std::string source;
    std::string payload;
    std::optional<std::string> default_value;
    std::string original;
};

struct ResolvedValue {
    nlohmann::json value;
    // Secret-reference paths relative to `value`; "" names the value itself.
    std::vector<std::string> secret_paths;
};

class Interpolator {
  public:
    Interpolator(SourceDocument document, std::filesystem::path root_path,
                 CompositionOptions options)
        : document_(std::move(document)),
          root_path_(canonical_path(std::move(root_path))),
          options_(std::move(options)) {
        if (options_.file_roots.empty()) {
            roots_.push_back(root_path_.parent_path());
        } else {
            for (const auto& path : options_.file_roots) {
                roots_.push_back(canonical_path(path));
            }
        }
    }

    SourceResult run() {
        resolve_at("");
        SourceResult result;
        result.document = std::move(document_);
        result.diagnostics = std::move(diagnostics_);
        result.environment_error = environment_error_;
        return result;
    }

  private:
    nlohmann::json* node_at(const std::string& path) {
        try {
            nlohmann::json::json_pointer pointer(path);
            return &document_.value.at(pointer);
        } catch (const nlohmann::json::exception&) {
            return nullptr;
        }
    }

    std::optional<std::string> cfg_pointer(std::string_view path) {
        if (path.empty()) {
            return std::nullopt;
        }
        if (path.front() == '/') {
            return std::string(path);
        }
        std::string pointer;
        std::size_t begin = 0;
        while (begin <= path.size()) {
            const std::size_t dot = path.find('.', begin);
            const std::string_view part = dot == std::string_view::npos
                                              ? path.substr(begin)
                                              : path.substr(begin, dot - begin);
            if (part.empty()) {
                return std::nullopt;
            }
            pointer += "/" + pointer_escape(part);
            if (dot == std::string_view::npos) {
                break;
            }
            begin = dot + 1;
        }
        return pointer;
    }

    std::vector<Substitution> substitutions(const std::string& text,
                                            const std::string& path,
                                            bool& syntax_ok) {
        std::vector<Substitution> out;
        syntax_ok = true;
        std::size_t cursor = 0;
        while (true) {
            const std::size_t begin = text.find("${", cursor);
            if (begin == std::string::npos) {
                break;
            }
            const std::size_t close = text.find('}', begin + 2);
            if (close == std::string::npos) {
                error(std::string(kInterpolationSyntax),
                      "unterminated interpolation expression", path);
                syntax_ok = false;
                break;
            }
            const std::string body = text.substr(begin + 2, close - begin - 2);
            const std::size_t colon = body.find(':');
            if (colon == std::string::npos || colon == 0 ||
                colon + 1 >= body.size()) {
                error(std::string(kInterpolationSyntax),
                      "interpolation must use ${source:value}", path);
                syntax_ok = false;
                cursor = close + 1;
                continue;
            }
            Substitution expression;
            expression.begin = begin;
            expression.end = close + 1;
            expression.source = body.substr(0, colon);
            expression.payload = body.substr(colon + 1);
            expression.original = text.substr(begin, close + 1 - begin);
            if (expression.source == "env" || expression.source == "arg") {
                const std::size_t fallback = expression.payload.find(":-");
                if (fallback != std::string::npos) {
                    expression.default_value =
                        expression.payload.substr(fallback + 2);
                    expression.payload.erase(fallback);
                }
            }
            out.push_back(std::move(expression));
            cursor = close + 1;
        }
        return out;
    }

    std::optional<std::string> environment(std::string_view name) {
        if (options_.environment) {
            return options_.environment(name);
        }
        const std::string key(name);
        const char* value = std::getenv(key.c_str());
        return value == nullptr ? std::nullopt
                                : std::optional<std::string>{value};
    }

    std::optional<std::string> read_file(const std::string& relative,
                                         const std::string& object_path) {
        const SourceLocation origin = document_.location_for(object_path);
        std::filesystem::path base = root_path_.parent_path();
        if (!origin.file.empty() && origin.file.front() != '<') {
            base = std::filesystem::path(origin.file).parent_path();
        }
        const std::filesystem::path requested(relative);
        if (requested.is_absolute()) {
            error(std::string(kInterpolationPath),
                  "${file:} paths must be relative", object_path);
            return std::nullopt;
        }
        const std::filesystem::path resolved = canonical_path(base / requested);
        const bool allowed = std::any_of(roots_.begin(), roots_.end(),
                                         [&resolved](const auto& root) {
                                             return is_within(resolved, root);
                                         });
        if (!allowed) {
            error(std::string(kInterpolationPath),
                  "${file:} path escapes the configured roots", object_path);
            return std::nullopt;
        }
        std::ifstream stream(resolved, std::ios::binary);
        if (!stream) {
            environment_error_ = true;
            error(std::string(kInterpolationFile),
                  "cannot open ${file:} interpolation source '" +
                      resolved.string() + "'",
                  object_path);
            return std::nullopt;
        }
        std::string bytes;
        bytes.reserve(
            std::min<std::size_t>(options_.max_interpolation_file_bytes, 8192));
        char buffer[4096];
        while (stream) {
            stream.read(buffer, static_cast<std::streamsize>(sizeof(buffer)));
            if (stream.gcount() > 0) {
                bytes.append(buffer, static_cast<std::size_t>(stream.gcount()));
            }
            if (bytes.size() > options_.max_interpolation_file_bytes) {
                error(
                    std::string(kInterpolationFile),
                    "${file:} source exceeds the configured byte ceiling of " +
                        std::to_string(options_.max_interpolation_file_bytes),
                    object_path);
                return std::nullopt;
            }
        }
        if (!stream.eof()) {
            environment_error_ = true;
            error(std::string(kInterpolationFile),
                  "failed while reading ${file:} interpolation source",
                  object_path);
            return std::nullopt;
        }
        if (!text::is_valid_utf8(bytes)) {
            error(std::string(kInterpolationFile),
                  "${file:} interpolation source is not valid UTF-8",
                  object_path);
            return std::nullopt;
        }
        return bytes;
    }

    std::optional<ResolvedValue>
    resolve_expression(const Substitution& expression,
                       const std::string& object_path) {
        if (expression.source == "env") {
            const auto value = environment(expression.payload);
            if (value.has_value()) {
                return ResolvedValue{nlohmann::json(*value), {}};
            }
            if (expression.default_value.has_value()) {
                return ResolvedValue{nlohmann::json(*expression.default_value),
                                     {}};
            }
            error(std::string(kInterpolationUnresolved),
                  "environment variable '" + expression.payload +
                      "' is unset and has no default",
                  object_path);
            return std::nullopt;
        }
        if (expression.source == "arg") {
            const auto value = options_.arguments.find(expression.payload);
            if (value != options_.arguments.end()) {
                return ResolvedValue{value->second, {}};
            }
            if (expression.default_value.has_value()) {
                return ResolvedValue{nlohmann::json(*expression.default_value),
                                     {}};
            }
            error(std::string(kInterpolationUnresolved),
                  "argument '" + expression.payload +
                      "' was not supplied and has no default",
                  object_path);
            return std::nullopt;
        }
        if (expression.source == "file") {
            const auto value = read_file(expression.payload, object_path);
            return value.has_value()
                       ? std::optional<ResolvedValue>{ResolvedValue{
                             nlohmann::json(*value), {}}}
                       : std::nullopt;
        }
        if (expression.source == "cfg") {
            const auto target = cfg_pointer(expression.payload);
            if (!target.has_value() || node_at(*target) == nullptr) {
                error(std::string(kInterpolationUnresolved),
                      "configuration path '" + expression.payload +
                          "' does not exist",
                      object_path);
                return std::nullopt;
            }
            if (!resolve_at(*target)) {
                return std::nullopt;
            }
            ResolvedValue resolved{*node_at(*target), {}};
            for (const std::string& secret_path : document_.secret_paths) {
                if (path_belongs_to(secret_path, *target)) {
                    resolved.secret_paths.push_back(
                        secret_path.substr(target->size()));
                }
            }
            return resolved;
        }
        if (expression.source == "secret") {
            const std::size_t slash = expression.payload.find('/');
            if (slash == std::string::npos || slash == 0 ||
                slash + 1 >= expression.payload.size()) {
                error(std::string(kInterpolationSyntax),
                      "secret references must use "
                      "${secret:provider/path}",
                      object_path);
                return std::nullopt;
            }
            return ResolvedValue{nlohmann::json(expression.original), {""}};
        }
        error(std::string(kInterpolationSource),
              "unknown interpolation source '" + expression.source +
                  "'; expected env, file, arg, cfg, or secret",
              object_path);
        return std::nullopt;
    }

    bool resolve_string(const std::string& path, const std::string& text) {
        bool syntax_ok = true;
        const std::vector<Substitution> expressions =
            substitutions(text, path, syntax_ok);
        if (!syntax_ok || expressions.empty()) {
            return syntax_ok;
        }
        if (expressions.size() == 1 && expressions[0].begin == 0 &&
            expressions[0].end == text.size()) {
            const SourceLocation origin = document_.location_for(path);
            const std::vector<SourceLocation> import_chain =
                document_.import_chain_for(path);
            const auto value = resolve_expression(expressions[0], path);
            if (!value.has_value()) {
                return false;
            }
            erase_metadata(document_, path);
            *node_at(path) = value->value;
            stamp_metadata(document_, value->value, path, origin, import_chain);
            for (const std::string& relative : value->secret_paths) {
                document_.secret_paths.insert(path + relative);
            }
            return true;
        }
        std::string output;
        std::size_t cursor = 0;
        for (const Substitution& expression : expressions) {
            output.append(text, cursor, expression.begin - cursor);
            const auto value = resolve_expression(expression, path);
            if (!value.has_value()) {
                return false;
            }
            output += value->value.is_string() ? value->value.get<std::string>()
                                               : value->value.dump();
            if (!value->secret_paths.empty()) {
                document_.secret_paths.insert(path);
            }
            cursor = expression.end;
        }
        output.append(text, cursor, text.size() - cursor);
        *node_at(path) = std::move(output);
        return true;
    }

    bool resolve_at(const std::string& path) {
        const int state = states_[path];
        if (state == 2) {
            return true;
        }
        if (state == 1) {
            const auto cycle = std::find(stack_.begin(), stack_.end(), path);
            std::ostringstream message;
            message << "configuration interpolation cycle: ";
            for (auto it = cycle; it != stack_.end(); ++it) {
                if (it != cycle) {
                    message << " -> ";
                }
                message << (it->empty() ? std::string("/") : *it);
            }
            message << " -> " << (path.empty() ? std::string("/") : path);
            error(std::string(kInterpolationCycle), message.str(), path);
            return false;
        }
        nlohmann::json* value = node_at(path);
        if (value == nullptr) {
            return false;
        }
        states_[path] = 1;
        stack_.push_back(path);
        bool ok = true;
        if (value->is_object()) {
            std::vector<std::string> keys;
            keys.reserve(value->size());
            for (auto it = value->begin(); it != value->end(); ++it) {
                keys.push_back(it.key());
            }
            for (const std::string& key : keys) {
                ok = resolve_at(child_path(path, key)) && ok;
            }
        } else if (value->is_array()) {
            const std::size_t size = value->size();
            for (std::size_t index = 0; index < size; ++index) {
                ok = resolve_at(index_path(path, index)) && ok;
            }
        } else if (value->is_string()) {
            ok = resolve_string(path, value->get<std::string>()) && ok;
        }
        stack_.pop_back();
        states_[path] = 2;
        return ok;
    }

    void error(std::string code, std::string message, const std::string& path) {
        diagnostics_.push_back(
            Diagnostic{std::move(code), DiagnosticSeverity::Error,
                       std::move(message), document_.location_for(path), path,
                       std::nullopt, document_.import_chain_for(path)});
    }

    SourceDocument document_;
    std::filesystem::path root_path_;
    CompositionOptions options_;
    std::vector<std::filesystem::path> roots_;
    std::map<std::string, int> states_;
    std::vector<std::string> stack_;
    std::vector<Diagnostic> diagnostics_;
    bool environment_error_ = false;
};

} // namespace

SourceResult load_composed_app(const std::filesystem::path& root_path,
                               CompositionOptions options) {
    return Composer(root_path, std::move(options)).run();
}

SourceResult interpolate_app(SourceDocument document,
                             const std::filesystem::path& root_path,
                             CompositionOptions options) {
    return Interpolator(std::move(document), root_path, std::move(options))
        .run();
}

} // namespace avui::config

// Safe declarative YAML/JSON source loading (Table 8.8 stages 1-2).
#include <avui/config/source.hpp>

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <charconv>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <limits>
#include <locale>
#include <sstream>
#include <system_error>
#include <utility>

#include <yaml-cpp/yaml.h>

#include <avui/text/utf8.hpp>

namespace avui::config {
namespace {

constexpr std::string_view kSyntaxCode = "AVC-SYNTAX";
constexpr std::string_view kSchemaMissingCode = "AVC-SCHEMA-MISSING";
constexpr std::string_view kSchemaUnknownCode = "AVC-SCHEMA-UNKNOWN";
constexpr std::string_view kLimitCode = "AVC-SOURCE-LIMIT";
constexpr std::string_view kIoCode = "AVC-IO-READ";

std::uint64_t fingerprint(std::string_view bytes) noexcept {
    // FNV-1a is deterministic across platforms and needs no process-global
    // state. This is a change detector, not a security/content identity.
    std::uint64_t hash = UINT64_C(14695981039346656037);
    for (const unsigned char byte : bytes) {
        hash ^= byte;
        hash *= UINT64_C(1099511628211);
    }
    return hash;
}

SourceLocation location(std::string_view file, const YAML::Mark& mark) {
    SourceLocation out;
    out.file = std::string(file);
    if (!mark.is_null()) {
        out.line = static_cast<std::size_t>(mark.line) + 1;
        out.column = static_cast<std::size_t>(mark.column) + 1;
    }
    return out;
}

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

std::string ascii_lower(std::string text) {
    std::transform(text.begin(), text.end(), text.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
    });
    return text;
}

bool is_standard_tag(const std::string& tag) {
    if (tag.empty() || tag == "?" || tag == "!") {
        return true;
    }
    static const std::set<std::string> tags = {
        "tag:yaml.org,2002:null", "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:int",  "tag:yaml.org,2002:float",
        "tag:yaml.org,2002:str",  "tag:yaml.org,2002:seq",
        "tag:yaml.org,2002:map",
    };
    return tags.find(tag) != tags.end();
}

bool is_forced_string(const YAML::Node& node) {
    const std::string tag = node.Tag();
    return tag == "!" || tag == "tag:yaml.org,2002:str";
}

std::string without_underscores(std::string text) {
    text.erase(std::remove(text.begin(), text.end(), '_'), text.end());
    return text;
}

std::optional<nlohmann::json> parse_integer(std::string text) {
    text = without_underscores(std::move(text));
    if (text.empty()) {
        return std::nullopt;
    }
    bool negative = false;
    std::size_t offset = 0;
    if (text[0] == '+' || text[0] == '-') {
        negative = text[0] == '-';
        offset = 1;
    }
    int base = 10;
    if (text.size() > offset + 2 && text[offset] == '0' &&
        (text[offset + 1] == 'x' || text[offset + 1] == 'X')) {
        base = 16;
        offset += 2;
    } else if (text.size() > offset + 2 && text[offset] == '0' &&
               (text[offset + 1] == 'o' || text[offset + 1] == 'O')) {
        base = 8;
        offset += 2;
    }
    if (offset >= text.size()) {
        return std::nullopt;
    }
    const char* begin = text.data() + static_cast<std::ptrdiff_t>(offset);
    const char* end = text.data() + static_cast<std::ptrdiff_t>(text.size());
    std::uint64_t magnitude = 0;
    const auto parsed = std::from_chars(begin, end, magnitude, base);
    if (parsed.ec != std::errc{} || parsed.ptr != end) {
        return std::nullopt;
    }
    if (negative) {
        const std::uint64_t min_magnitude =
            static_cast<std::uint64_t>(
                std::numeric_limits<std::int64_t>::max()) +
            1u;
        if (magnitude > min_magnitude) {
            return std::nullopt;
        }
        if (magnitude == min_magnitude) {
            return nlohmann::json(std::numeric_limits<std::int64_t>::min());
        }
        return nlohmann::json(-static_cast<std::int64_t>(magnitude));
    }
    if (magnitude <=
        static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max())) {
        return nlohmann::json(static_cast<std::int64_t>(magnitude));
    }
    return nlohmann::json(magnitude);
}

bool looks_integer(const std::string& raw) {
    const std::string text = without_underscores(raw);
    if (text.empty()) {
        return false;
    }
    std::size_t offset = (text[0] == '+' || text[0] == '-') ? 1u : 0u;
    if (offset >= text.size()) {
        return false;
    }
    if (text.size() > offset + 2 && text[offset] == '0' &&
        (text[offset + 1] == 'x' || text[offset + 1] == 'X')) {
        offset += 2;
        return offset < text.size() &&
               std::all_of(text.begin() + static_cast<std::ptrdiff_t>(offset),
                           text.end(), [](unsigned char c) {
                               return std::isxdigit(c) != 0;
                           });
    }
    if (text.size() > offset + 2 && text[offset] == '0' &&
        (text[offset + 1] == 'o' || text[offset + 1] == 'O')) {
        offset += 2;
        return offset < text.size() &&
               std::all_of(text.begin() + static_cast<std::ptrdiff_t>(offset),
                           text.end(),
                           [](char c) { return c >= '0' && c <= '7'; });
    }
    return std::all_of(text.begin() + static_cast<std::ptrdiff_t>(offset),
                       text.end(),
                       [](unsigned char c) { return std::isdigit(c) != 0; });
}

std::optional<double> parse_float(const std::string& raw) {
    const std::string text = without_underscores(raw);
    if (text.find_first_of(".eE") == std::string::npos) {
        return std::nullopt;
    }
    std::istringstream stream(text);
    stream.imbue(std::locale::classic());
    double value = 0.0;
    stream >> value;
    if (!stream || stream.peek() != std::char_traits<char>::eof() ||
        !std::isfinite(value)) {
        return std::nullopt;
    }
    return value;
}

struct Converter {
    std::string source_name;
    SourceLimits limits;
    SourceDocument document;
    std::vector<Diagnostic> diagnostics;
    std::size_t node_count = 0;
    bool node_limit_hit = false;

    void error(std::string code, std::string message, const YAML::Node& node,
               std::string path,
               std::optional<std::string> suggestion = std::nullopt) {
        diagnostics.push_back(
            Diagnostic{std::move(code), DiagnosticSeverity::Error,
                       std::move(message), location(source_name, node.Mark()),
                       std::move(path), std::move(suggestion), {}});
    }

    nlohmann::json scalar(const YAML::Node& node, const std::string& path) {
        const std::string raw = node.Scalar();
        if (is_forced_string(node)) {
            return raw;
        }
        const std::string tag = node.Tag();
        const std::string lower = ascii_lower(raw);
        const bool is_null = lower == "null" || raw == "~";
        if (tag == "tag:yaml.org,2002:null" && !is_null && !raw.empty()) {
            error(std::string(kSyntaxCode),
                  "explicit !!null scalar is not a YAML 1.2 core null", node,
                  path);
            return nullptr;
        }
        if (is_null || (tag == "tag:yaml.org,2002:null" && raw.empty())) {
            return nullptr;
        }
        const bool is_true = lower == "true";
        const bool is_false = lower == "false";
        if (tag == "tag:yaml.org,2002:bool" && !is_true && !is_false) {
            error(std::string(kSyntaxCode),
                  "explicit !!bool scalar must be true or false under the "
                  "YAML 1.2 core schema",
                  node, path);
            return nullptr;
        }
        if (is_true) {
            return true;
        }
        if (is_false) {
            return false;
        }
        if (lower == ".inf" || lower == "+.inf" || lower == "-.inf" ||
            lower == ".nan") {
            error(std::string(kSyntaxCode),
                  "non-finite YAML numbers are not representable in the "
                  "AVUI configuration data model",
                  node, path);
            return nullptr;
        }
        if (looks_integer(raw)) {
            if (const auto integer = parse_integer(raw)) {
                if (tag == "tag:yaml.org,2002:float") {
                    return integer->get<double>();
                }
                return *integer;
            }
            error(std::string(kSyntaxCode),
                  "integer is outside the 64-bit range", node, path);
            return nullptr;
        }
        if (const auto floating = parse_float(raw)) {
            return *floating;
        }
        if (tag == "tag:yaml.org,2002:int" ||
            tag == "tag:yaml.org,2002:float") {
            error(std::string(kSyntaxCode),
                  "explicit numeric tag does not contain a valid YAML 1.2 "
                  "core number",
                  node, path);
            return nullptr;
        }
        // YAML 1.2 core: legacy YAML 1.1 words such as yes/no/on/off remain
        // strings. This is the key parity difference from yaml-cpp's optional
        // Node::as<T>() conversions, which AVUI never invokes.
        return raw;
    }

    nlohmann::json convert(const YAML::Node& node, const std::string& path,
                           std::size_t depth) {
        if (node_limit_hit) {
            return nullptr;
        }
        ++node_count;
        document.provenance[path] = location(source_name, node.Mark());
        if (node_count > limits.max_nodes) {
            node_limit_hit = true;
            error(std::string(kLimitCode),
                  "source exceeds the configured node-count ceiling of " +
                      std::to_string(limits.max_nodes),
                  node, path);
            return nullptr;
        }
        if (depth > limits.max_depth) {
            error(std::string(kLimitCode),
                  "source exceeds the configured nesting-depth ceiling of " +
                      std::to_string(limits.max_depth),
                  node, path);
            return nullptr;
        }

        const std::string tag = node.Tag();
        if (tag == "!append") {
            if (!node.IsSequence()) {
                error(std::string(kSyntaxCode),
                      "the registered !append tag is valid only on sequences",
                      node, path);
            } else {
                document.append_sequences.insert(path);
            }
        } else if (!is_standard_tag(tag)) {
            error(std::string(kSyntaxCode),
                  "custom YAML tag '" + tag +
                      "' is not registered; the 1.0 tag set contains only "
                      "!append",
                  node, path);
        }

        if (node.IsNull()) {
            return nullptr;
        }
        if (node.IsScalar()) {
            return scalar(node, path);
        }
        if (node.IsSequence()) {
            nlohmann::json array = nlohmann::json::array();
            for (std::size_t index = 0; index < node.size(); ++index) {
                if (node_limit_hit) {
                    break;
                }
                array.push_back(
                    convert(node[index], index_path(path, index), depth + 1));
            }
            return array;
        }
        if (node.IsMap()) {
            nlohmann::json object = nlohmann::json::object();
            std::set<std::string> seen;
            for (const auto& entry : node) {
                if (node_limit_hit) {
                    break;
                }
                if (!entry.first.IsScalar()) {
                    error(std::string(kSyntaxCode),
                          "mapping keys must be scalar strings", entry.first,
                          path);
                    continue;
                }
                const std::string key = entry.first.Scalar();
                const std::string child = child_path(path, key);
                if (!seen.insert(key).second) {
                    error(std::string(kSyntaxCode),
                          "duplicate mapping key '" + key + "'", entry.first,
                          child);
                    continue;
                }
                object[key] = convert(entry.second, child, depth + 1);
            }
            return object;
        }
        error(std::string(kSyntaxCode), "undefined YAML node", node, path);
        return nullptr;
    }
};

void check_schema(SourceResult& result) {
    if (!result.document.has_value()) {
        return;
    }
    if (!result.document->value.is_object()) {
        result.diagnostics.push_back(Diagnostic{
            std::string(kSchemaMissingCode), DiagnosticSeverity::Error,
            "required key 'schema' is missing; AVUI does not infer document "
            "versions",
            result.document->location_for(""), "",
            std::string("use a mapping with schema: avui.app/v1"), {}});
        return;
    }
    const auto schema = result.document->value.find("schema");
    if (schema == result.document->value.end()) {
        result.diagnostics.push_back(Diagnostic{
            std::string(kSchemaMissingCode), DiagnosticSeverity::Error,
            "required key 'schema' is missing; AVUI does not infer document "
            "versions",
            result.document->location_for(""), "",
            std::string("add schema: avui.app/v1"), {}});
        return;
    }
    if (!schema->is_string() || schema->get<std::string>() != kAppSchema) {
        result.diagnostics.push_back(Diagnostic{
            std::string(kSchemaUnknownCode), DiagnosticSeverity::Error,
            "schema must equal the exact identifier 'avui.app/v1'",
            result.document->location_for("/schema"), "/schema",
            std::string("replace with avui.app/v1"), {}});
    }
}

} // namespace

std::string_view to_string(DiagnosticSeverity severity) noexcept {
    switch (severity) {
    case DiagnosticSeverity::Info:
        return "info";
    case DiagnosticSeverity::Warning:
        return "warning";
    case DiagnosticSeverity::Error:
        return "error";
    }
    return "error";
}

nlohmann::json Diagnostic::to_json() const {
    nlohmann::json out = {
        {"code", code},
        {"severity", to_string(severity)},
        {"message", message},
        {"location",
         {{"file", location.file},
          {"line", location.line},
          {"column", location.column}}},
        {"object_path", object_path},
    };
    out["suggestion"] = suggestion.has_value() ? nlohmann::json(*suggestion)
                                               : nlohmann::json(nullptr);
    out["import_chain"] = nlohmann::json::array();
    for (const SourceLocation& site : import_chain) {
        out["import_chain"].push_back(
            {{"file", site.file}, {"line", site.line}, {"column", site.column}});
    }
    return out;
}

SourceLocation
SourceDocument::location_for(std::string_view object_path) const {
    std::string path(object_path);
    while (true) {
        const auto found = provenance.find(path);
        if (found != provenance.end()) {
            return found->second;
        }
        if (path.empty()) {
            break;
        }
        const std::size_t separator = path.rfind('/');
        path.resize(separator == std::string::npos ? 0 : separator);
    }
    return SourceLocation{};
}

std::vector<SourceLocation>
SourceDocument::import_chain_for(std::string_view object_path) const {
    std::string path(object_path);
    while (true) {
        const auto found = import_chains.find(path);
        if (found != import_chains.end()) {
            return found->second;
        }
        if (path.empty()) {
            break;
        }
        const std::size_t separator = path.rfind('/');
        path.resize(separator == std::string::npos ? 0 : separator);
    }
    return {};
}

bool SourceResult::has_errors() const noexcept {
    return std::any_of(diagnostics.begin(), diagnostics.end(),
                       [](const Diagnostic& diagnostic) {
                           return diagnostic.severity ==
                                  DiagnosticSeverity::Error;
                       });
}

SourceResult parse_data_source(std::string_view text, std::string source_name,
                               SourceLimits limits) {
    SourceResult result;
    result.source_fingerprint = fingerprint(text);
    if (text.size() > limits.max_bytes) {
        result.diagnostics.push_back(Diagnostic{
            std::string(kLimitCode), DiagnosticSeverity::Error,
            "source exceeds the configured byte ceiling of " +
                std::to_string(limits.max_bytes),
            SourceLocation{std::move(source_name), 1, 1}, "", std::nullopt,
            {}});
        return result;
    }
    if (!text::is_valid_utf8(text)) {
        result.diagnostics.push_back(Diagnostic{
            std::string(kSyntaxCode), DiagnosticSeverity::Error,
            "configuration source is not valid UTF-8",
            SourceLocation{std::move(source_name), 1, 1}, "", std::nullopt,
            {}});
        return result;
    }
    try {
        const std::vector<YAML::Node> roots = YAML::LoadAll(std::string(text));
        if (roots.size() > 1) {
            result.diagnostics.push_back(Diagnostic{
                std::string(kSyntaxCode), DiagnosticSeverity::Error,
                "an AVUI source must contain exactly one YAML/JSON document",
                location(source_name, roots[1].Mark()), "", std::nullopt, {}});
            return result;
        }
        const YAML::Node root = roots.empty() ? YAML::Node{} : roots.front();
        Converter converter;
        converter.source_name = source_name;
        converter.limits = limits;
        converter.document.value = converter.convert(root, "", 0);
        converter.document.source_bytes = text.size();
        converter.document.node_count = converter.node_count;
        result.document = std::move(converter.document);
        result.diagnostics = std::move(converter.diagnostics);
    } catch (const YAML::ParserException& error) {
        result.diagnostics.push_back(Diagnostic{
            std::string(kSyntaxCode), DiagnosticSeverity::Error, error.msg,
            location(source_name, error.mark), "", std::nullopt, {}});
    } catch (const YAML::Exception& error) {
        result.diagnostics.push_back(Diagnostic{
            std::string(kSyntaxCode), DiagnosticSeverity::Error, error.what(),
            SourceLocation{std::move(source_name), 1, 1}, "", std::nullopt,
            {}});
    }
    return result;
}

SourceResult load_data_source(const std::string& path, SourceLimits limits) {
    SourceResult result;
    std::ifstream stream(path, std::ios::binary);
    if (!stream) {
        result.environment_error = true;
        result.diagnostics.push_back(
            Diagnostic{std::string(kIoCode), DiagnosticSeverity::Error,
                       "cannot open configuration source for reading",
                       SourceLocation{path, 1, 1}, "", std::nullopt, {}});
        return result;
    }
    std::string bytes;
    const std::size_t reserve = std::min<std::size_t>(limits.max_bytes, 65536);
    bytes.reserve(reserve);
    char buffer[8192];
    while (stream) {
        stream.read(buffer, static_cast<std::streamsize>(sizeof(buffer)));
        const std::streamsize count = stream.gcount();
        if (count > 0) {
            bytes.append(buffer, static_cast<std::size_t>(count));
        }
        if (bytes.size() > limits.max_bytes) {
            result.source_fingerprint = fingerprint(bytes);
            result.diagnostics.push_back(
                Diagnostic{std::string(kLimitCode), DiagnosticSeverity::Error,
                           "source exceeds the configured byte ceiling of " +
                               std::to_string(limits.max_bytes),
                           SourceLocation{path, 1, 1}, "", std::nullopt, {}});
            return result;
        }
    }
    if (!stream.eof()) {
        result.source_fingerprint = fingerprint(bytes);
        result.environment_error = true;
        result.diagnostics.push_back(
            Diagnostic{std::string(kIoCode), DiagnosticSeverity::Error,
                       "failed while reading configuration source",
                       SourceLocation{path, 1, 1}, "", std::nullopt, {}});
        return result;
    }
    return parse_data_source(bytes, path, limits);
}

SourceResult parse_app_source(std::string_view text, std::string source_name,
                              SourceLimits limits) {
    SourceResult result =
        parse_data_source(text, std::move(source_name), limits);
    check_schema(result);
    return result;
}

SourceResult load_app_source(const std::string& path, SourceLimits limits) {
    SourceResult result = load_data_source(path, limits);
    check_schema(result);
    return result;
}

} // namespace avui::config

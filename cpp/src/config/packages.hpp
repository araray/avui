// Local, locked configuration packages. Entries are parsed from the exact
// bytes whose digest was checked. No search path or network is consulted.
#pragma once

#include <avui/config/source.hpp>
#include <avui/persistence/snapshot.hpp>
#include <avui/plugins/semver.hpp>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <stdexcept>
#include <string>
#include <utility>

namespace avui::config::packages {

namespace fs = std::filesystem;
using Json = nlohmann::json;

inline void require(bool valid, const std::string& detail) {
    if (!valid) throw std::invalid_argument(detail);
}

inline fs::path confined(const fs::path& root, const fs::path& path) {
    require(!path.empty() && path.is_relative() &&
                path.string().find('\0') == std::string::npos,
            "package path must be relative");
    const auto target = fs::canonical(root / path);
    const auto relative = target.lexically_relative(root);
    require(!relative.empty() && *relative.begin() != "..",
            "package path escapes its root");
    return target;
}

inline std::string read(const fs::path& path, std::size_t limit) {
    require(fs::is_regular_file(path), "expected a regular package file");
    std::ifstream file(path, std::ios::binary);
    require(file.good(), "cannot read package file");
    std::string data;
    char buffer[8192];
    while (file.read(buffer, sizeof(buffer)) || file.gcount()) {
        data.append(buffer, static_cast<std::size_t>(file.gcount()));
        require(data.size() <= limit, "package file exceeds byte limit");
    }
    require(file.eof(), "cannot read package file");
    return data;
}

inline Json metadata(const std::string& source, const fs::path& path,
                     const char* schema, SourceLimits limits) {
    auto result = parse_data_source(source, path.string(), limits);
    require(result.ok() && result.document->value.is_object() &&
                result.document->value.value("schema", "") == schema,
            std::string("expected ") + schema + " in " + path.filename().string());
    return std::move(result.document->value);
}

inline Json bindings(const Json& manifest, const Json& declaration) {
    const auto specs = manifest.value("parameters", Json::object());
    const auto params = declaration.value("with", Json::object());
    const auto slots = manifest.value("slots", Json::array());
    const auto supplied = declaration.value("slots", Json::object());
    require(specs.is_object() && params.is_object() && slots.is_array() &&
                supplied.is_object(), "invalid package parameter or slot mapping");
    Json values = Json::object();
    for (const auto& item : params.items()) {
        require(specs.contains(item.key()), "undeclared package parameter");
    }
    for (const auto& item : specs.items()) {
        const auto& spec = item.value();
        const auto kind = spec.at("type").get<std::string>();
        const auto& name = item.key();
        const Json value = params.contains(name) ? params.at(name)
                                                  : spec.value("default", Json());
        require((kind == "string" && value.is_string()) ||
                    (kind == "boolean" && value.is_boolean()) ||
                    (kind == "integer" && value.is_number_integer()) ||
                    (kind == "number" && value.is_number()),
                "missing or mistyped parameter " + name);
        values["${param:" + name + "}"] = value;
    }
    for (const auto& item : supplied.items()) {
        require(std::find(slots.begin(), slots.end(), item.key()) != slots.end(),
                "undeclared package slot");
    }
    for (const auto& slot : slots) {
        const auto name = slot.get<std::string>();
        const auto content = supplied.value(name, Json::array());
        require(content.is_array() &&
                    std::all_of(content.begin(), content.end(),
                                [](const auto& node) { return node.is_object(); }),
                "slot requires a list of widget declarations");
        values["${slot:" + name + "}"] = content;
    }
    return values;
}

struct Expansion {
    const Json& values;
    SourceLimits limits;
    std::size_t nodes = 0;
    std::size_t bytes = 0;

    // Charge substitutions before copying them. Do not expand templates
    // inside the caller's data or recursively interpret an inserted string.
    Json visit(const Json& value, std::size_t depth, bool replace = true) {
        if (replace && value.is_string()) {
            const auto& text = value.get_ref<const std::string&>();
            if (text.rfind("${param:", 0) == 0 || text.rfind("${slot:", 0) == 0) {
                require(values.contains(text), "unknown package placeholder");
                return visit(values.at(text), depth, false);
            }
        }
        require(depth <= limits.max_depth && ++nodes <= limits.max_nodes,
                "package expansion exceeds depth or node limit");
        if (value.is_object()) {
            Json out = Json::object();
            for (const auto& item : value.items()) {
                bytes += item.key().size();
                require(bytes <= limits.max_bytes, "package expansion exceeds byte limit");
                out[item.key()] = visit(item.value(), depth + 1, replace);
            }
            return out;
        }
        if (value.is_array()) {
            Json out = Json::array();
            for (const auto& child : value) {
                out.push_back(visit(child, depth + 1, replace));
            }
            return out;
        }
        bytes += value.dump().size();
        require(bytes <= limits.max_bytes, "package expansion exceeds byte limit");
        return value;
    }
};

inline std::pair<fs::path, SourceDocument>
resolve(const fs::path& root, const Json& declaration, SourceLimits limits) {
    const auto source = declaration.at("from").get<std::string>();
    const auto at = source.find('@', 4);
    const auto name = source.substr(4, at - 4);
    static const std::regex valid_name("[A-Za-z][A-Za-z0-9_.-]{0,127}");
    require(at != std::string::npos && std::regex_match(name, valid_name),
            "expected pkg:name@range");
    const auto lock_path = confined(root, "avui.lock.json");
    const auto lock = metadata(read(lock_path, std::min<std::size_t>(limits.max_bytes, 1048576)),
                               lock_path, "avui.lock/v1", limits);
    const auto& pin = lock.at("packages").at(name);
    const auto version = pin.at("version").get<std::string>();
    require(plugins::framework_version_satisfies(version, source.substr(at + 1)),
            "locked version does not satisfy the requested range");
    const auto directory = confined(root, pin.at("path").get<std::string>());
    const auto path = confined(directory, "avui.pkg.json");
    const auto raw = read(path, std::min<std::size_t>(limits.max_bytes, 65536));
    const auto manifest = metadata(raw, path, "avui.pkg/v1", limits);
    require(manifest.at("name") == name && manifest.at("version") == version,
            "package identity differs from lock");
    const auto entry = confined(directory, manifest.at("entry").get<std::string>());
    const auto data = read(entry, limits.max_bytes);
    require(pin.at("digest") == persistence::sha256_digest(raw + "\n" + data),
            "package content differs from lock");
    auto parsed = parse_app_source(data, entry.string(), limits);
    require(parsed.ok(), "invalid entry document");
    auto& doc = *parsed.document;
    const auto values = bindings(manifest, declaration);
    Expansion expansion{values, limits};
    doc.value = expansion.visit(doc.value, 0);
    doc.node_count = std::max(doc.node_count, expansion.nodes);
    doc.source_bytes = std::max(doc.source_bytes, expansion.bytes) + raw.size();
    return {entry, std::move(doc)};
}

} // namespace avui::config::packages

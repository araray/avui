// Golden manifest tooling (AVUI-TEST-046/047): the C++ mirror of
// python/avui/testing/golden.py. The shared display-list corpus lives under
// the versioned avui.golden-manifest/v1 manifest committed beside this
// header; both runtimes read and write it identically (canonical
// sorted-key JSON, two-space indent, trailing newline), normalization is
// closed (a frame field is suppressed only when the manifest declares
// it in normalization.suppressed), and regeneration goes through the
// explicit update flow — AVUI_TEST_GOLDEN_UPDATE=1 here, with
// AVUI_UPDATE_GOLDEN=1 kept as a deprecated alias for one release.
//
// Test-only helper (not part of avui_core).
#pragma once

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <nlohmann/json.hpp>
#include <optional>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/persistence/snapshot.hpp>

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../tests/golden/display-lists"
#endif

namespace avui::golden {

namespace manifest {

inline constexpr const char* kManifestSchema = "avui.golden-manifest/v1";
inline constexpr const char* kGoldenSchema = "avui.display/v1";
inline constexpr const char* kFirstDifferenceSchema =
    "avui.golden-first-difference/v1";
inline constexpr const char* kUpdateDiffSchema = "avui.golden-update-diff/v1";
inline constexpr const char* kPlainTextSchema = "avui.plain-text/v1";
inline constexpr const char* kCellMatrixSchema = "avui.cell-matrix/v1";
inline constexpr const char* kUpdateEnv = "AVUI_TEST_GOLDEN_UPDATE";
inline constexpr const char* kLegacyUpdateEnv = "AVUI_UPDATE_GOLDEN";
inline constexpr const char* kManifestEnv = "AVUI_GOLDEN_MANIFEST";
inline constexpr const char* kArtifactDirEnv = "AVUI_GOLDEN_ARTIFACT_DIR";
inline constexpr int kMaxDiffLines = 400;

inline const std::string& update_remediation() {
    static const std::string text =
        "regenerate via the explicit update flow: `avui-test-golden update` "
        "(python) or AVUI_TEST_GOLDEN_UPDATE=1 (C++-shared path); the "
        "legacy AVUI_UPDATE_GOLDEN=1 spelling is a deprecated alias for one "
        "release";
    return text;
}

inline const std::string& deprecated_alias_note() {
    static const std::string text =
        "AVUI_UPDATE_GOLDEN=1 is a deprecated alias for one release; "
        "prefer AVUI_TEST_GOLDEN_UPDATE=1 or `avui-test-golden update`";
    return text;
}

class GoldenManifestError : public std::runtime_error {
public:
    explicit GoldenManifestError(const std::string& what)
        : std::runtime_error(what) {}
};

// The sanctioned visual-artifact kinds (AVUI-TEST-048): kind -> schema id.
// Anything else (SVG/HTML) is out of contract and fails closed on load.
inline const std::map<std::string, std::string>& visual_artifact_kinds() {
    static const std::map<std::string, std::string> kinds{
        {"cell-matrix", kCellMatrixSchema},
        {"plain-text", kPlainTextSchema},
    };
    return kinds;
}

enum class UpdateMode {
    kNone,
    kExplicit,
    kDeprecatedAlias,
};

inline UpdateMode update_requested() {
    const char* explicit_value = std::getenv(kUpdateEnv);
    if (explicit_value != nullptr && std::string(explicit_value) == "1") {
        return UpdateMode::kExplicit;
    }
    const char* legacy_value = std::getenv(kLegacyUpdateEnv);
    if (legacy_value != nullptr && std::string(legacy_value) == "1") {
        return UpdateMode::kDeprecatedAlias;
    }
    return UpdateMode::kNone;
}

inline std::string sha256_file_digest(const std::filesystem::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in.good()) {
        throw GoldenManifestError("cannot read " + path.string());
    }
    std::ostringstream buffer;
    buffer << in.rdbuf();
    const std::string bytes = buffer.str();
    return persistence::sha256_digest(bytes);
}

inline std::string read_text_file(const std::filesystem::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in.good()) {
        throw GoldenManifestError("cannot read " + path.string());
    }
    std::ostringstream buffer;
    buffer << in.rdbuf();
    return buffer.str();
}

inline void write_text_file(
    const std::filesystem::path& path,
    const std::string& content) {
    std::filesystem::create_directories(path.parent_path());
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    if (!out.good()) {
        throw GoldenManifestError("cannot write " + path.string());
    }
    out << content;
}

// Canonical serialization shared with the Python mirror: sorted keys, two-space
// indent, raw UTF-8, trailing newline — byte-identical on both runtimes.
inline std::string canonical_json(const nlohmann::json& document) {
    return document.dump(2) + "\n";
}

struct GoldenEntry {
    std::string name;
    std::string file;
    std::string schema;
    std::string digest;
    std::map<std::string, nlohmann::json> artifacts;
};

// Parse + validate the optional artifacts object of one manifest entry
// (closed shape, AVUI-TEST-048): kind -> {digest, file, schema, and
// trailing for plain-text / region for cell-matrix}.
inline std::map<std::string, nlohmann::json> parse_artifacts(
    const std::string& name,
    const nlohmann::json& entry) {
    std::map<std::string, nlohmann::json> artifacts;
    if (!entry.contains("artifacts") || entry.at("artifacts").is_null()) {
        return artifacts;
    }
    const nlohmann::json& declared = entry.at("artifacts");
    if (!declared.is_object()) {
        throw GoldenManifestError(
            "manifest entry '" + name + "': artifacts must be an object");
    }
    for (auto kind = declared.begin(); kind != declared.end(); ++kind) {
        const std::string kind_name = kind.key();
        const auto known = visual_artifact_kinds().find(kind_name);
        if (known == visual_artifact_kinds().end()) {
            throw GoldenManifestError(
                "manifest entry '" + name + "': visual-artifact kind '"
                + kind_name + "' is out of contract (sanctioned kinds are "
                "plain-text and cell-matrix; SVG/HTML are out of contract)");
        }
        const nlohmann::json& artifact = kind.value();
        if (!artifact.is_object() || !artifact.contains("digest")
            || !artifact.contains("file") || !artifact.contains("schema")) {
            throw GoldenManifestError(
                "manifest entry '" + name + "': artifact '" + kind_name
                + "' must carry digest/file/schema fields");
        }
        for (auto field = artifact.begin(); field != artifact.end(); ++field) {
            if (field.key() != "digest" && field.key() != "file"
                && field.key() != "region" && field.key() != "schema"
                && field.key() != "trailing") {
                throw GoldenManifestError(
                    "manifest entry '" + name + "': artifact '" + kind_name
                    + "' has unknown field '" + field.key() + "'");
            }
        }
        if (!artifact.at("digest").is_string()) {
            throw GoldenManifestError(
                "manifest entry '" + name + "': artifact '" + kind_name
                + "': digest must be sha256:<hex>");
        }
        const std::string digest = artifact.at("digest").get<std::string>();
        if (digest.size() != 71 || digest.substr(0, 7) != "sha256:") {
            throw GoldenManifestError(
                "manifest entry '" + name + "': artifact '" + kind_name
                + "': digest must be sha256:<hex>");
        }
        if (!artifact.at("file").is_string()
            || artifact.at("file").get<std::string>().empty()) {
            throw GoldenManifestError(
                "manifest entry '" + name + "': artifact '" + kind_name
                + "': file must be non-empty text");
        }
        if (!artifact.at("schema").is_string()
            || artifact.at("schema").get<std::string>() != known->second) {
            throw GoldenManifestError(
                "manifest entry '" + name + "': artifact '" + kind_name
                + "': schema must be " + known->second);
        }
        if (kind_name == "plain-text") {
            if (!artifact.contains("trailing")
                || !artifact.at("trailing").is_string()) {
                throw GoldenManifestError(
                    "manifest entry '" + name + "': plain-text artifact "
                    "must declare trailing 'trim' or 'preserve'");
            }
            const std::string trailing =
                artifact.at("trailing").get<std::string>();
            if (trailing != "trim" && trailing != "preserve") {
                throw GoldenManifestError(
                    "manifest entry '" + name + "': plain-text artifact "
                    "must declare trailing 'trim' or 'preserve'");
            }
        } else if (!artifact.contains("region")
                   || !artifact.at("region").is_object()
                   || !artifact.at("region").contains("x")
                   || !artifact.at("region").contains("y")
                   || !artifact.at("region").contains("width")
                   || !artifact.at("region").contains("height")
                   || !artifact.at("region").at("x").is_number_integer()
                   || !artifact.at("region").at("y").is_number_integer()
                   || !artifact.at("region").at("width").is_number_integer()
                   || !artifact.at("region").at("height")
                          .is_number_integer()) {
            throw GoldenManifestError(
                "manifest entry '" + name + "': cell-matrix artifact "
                "must declare an integer x/y/width/height region");
        }
        artifacts.emplace(kind_name, artifact);
    }
    return artifacts;
}

// Resolve the corpus directory from the manifest's declared corpus.path,
// mirroring the Python resolver: an absolute path wins; relative paths try
// the repository root (derived from the golden corpus define), the
// manifest's parent, and one level above that.
inline std::filesystem::path resolve_corpus_dir(
    const std::filesystem::path& manifest_path,
    const std::string& corpus_path_text) {
    const std::filesystem::path raw(corpus_path_text);
    std::error_code error;
    if (raw.is_absolute()) {
        return raw;
    }
    const std::filesystem::path repo_root =
        (std::filesystem::path(AVUI_GOLDEN_DIR) / "../../..")
            .lexically_normal();
    const std::vector<std::filesystem::path> candidates{
        repo_root / raw,
        manifest_path.parent_path() / raw,
        manifest_path.parent_path().parent_path() / raw,
    };
    for (const auto& candidate : candidates) {
        if (std::filesystem::is_directory(candidate, error)) {
            return candidate.lexically_normal();
        }
    }
    return candidates.front().lexically_normal();
}

class GoldenManifest {
public:
    GoldenManifest(
        std::filesystem::path manifest_path,
        std::filesystem::path corpus_dir,
        std::string corpus_path,
        std::map<std::string, GoldenEntry> entries,
        std::vector<std::string> suppressed,
        int max_artifact_files)
        : manifest_path_(std::move(manifest_path)),
          corpus_dir_(std::move(corpus_dir)),
          corpus_path_(std::move(corpus_path)),
          entries_(std::move(entries)),
          suppressed_(std::move(suppressed)),
          max_artifact_files_(max_artifact_files) {}

    static GoldenManifest load(
        const std::filesystem::path& manifest_path,
        const std::filesystem::path& corpus_dir) {
        nlohmann::json document;
        try {
            document = nlohmann::json::parse(read_text_file(manifest_path));
        } catch (const nlohmann::json::exception& error) {
            throw GoldenManifestError(
                "golden manifest " + manifest_path.string()
                + " is not valid JSON: " + error.what());
        }
        if (!document.is_object()) {
            throw GoldenManifestError(
                "golden manifest " + manifest_path.string()
                + " must be a JSON object");
        }
        if (!document.contains("$schema")
            || !document.at("$schema").is_string()
            || document.at("$schema").get<std::string>() != kManifestSchema) {
            throw GoldenManifestError(
                "golden manifest " + manifest_path.string()
                + " must declare schema " + kManifestSchema);
        }
        for (auto field = document.begin(); field != document.end(); ++field) {
            if (field.key() != "$schema" && field.key() != "corpus"
                && field.key() != "description" && field.key() != "entries"
                && field.key() != "normalization"
                && field.key() != "retention") {
                throw GoldenManifestError(
                    "golden manifest " + manifest_path.string()
                    + ": unknown top-level field '" + field.key() + "'");
            }
        }
        for (const char* required : {"corpus", "description", "entries",
                                    "normalization", "retention"}) {
            if (!document.contains(required)) {
                throw GoldenManifestError(
                    "golden manifest " + manifest_path.string()
                    + ": missing top-level field '" + required + "'");
            }
        }
        const nlohmann::json& corpus = document.at("corpus");
        const nlohmann::json& normalization = document.at("normalization");
        const nlohmann::json& retention = document.at("retention");
        const nlohmann::json& entries = document.at("entries");
        if (!corpus.is_object() || corpus.size() != 1
            || !corpus.contains("path") || !corpus.at("path").is_string()
            || corpus.at("path").get<std::string>().empty()) {
            throw GoldenManifestError(
                "manifest corpus: expected exactly a path field");
        }
        if (!normalization.is_object()
            || !normalization.contains("suppressed")
            || !normalization.at("suppressed").is_array()) {
            throw GoldenManifestError(
                "manifest normalization: expected exactly a suppressed "
                "field array");
        }
        if (!retention.is_object() || !retention.contains("max_artifact_files")
            || !retention.at("max_artifact_files").is_number_integer()) {
            throw GoldenManifestError(
                "manifest retention: expected exactly a bounded "
                "max_artifact_files integer");
        }
        const int max_artifact_files =
            retention.at("max_artifact_files").get<int>();
        if (max_artifact_files < 1) {
            throw GoldenManifestError(
                "manifest retention.max_artifact_files must be >= 1");
        }
        if (!entries.is_object()) {
            throw GoldenManifestError(
                "manifest entries: expected an object keyed by golden name");
        }
        std::map<std::string, GoldenEntry> loaded;
        for (auto member = entries.begin(); member != entries.end(); ++member) {
            const std::string& name = member.key();
            const nlohmann::json& entry = member.value();
            if (!entry.is_object()) {
                throw GoldenManifestError(
                    "manifest entry '" + name + "': expected an object");
            }
            for (auto field = entry.begin(); field != entry.end(); ++field) {
                if (field.key() != "artifacts" && field.key() != "digest"
                    && field.key() != "file" && field.key() != "schema") {
                    throw GoldenManifestError(
                        "manifest entry '" + name + "': unknown field '"
                        + field.key() + "'");
                }
            }
            if (!entry.contains("digest") || !entry.contains("file")
                || !entry.contains("schema")) {
                throw GoldenManifestError(
                    "manifest entry '" + name
                    + "': expected digest/file/schema fields");
            }
            if (!entry.at("digest").is_string()) {
                throw GoldenManifestError(
                    "manifest entry '" + name
                    + "': digest must be sha256:<hex>");
            }
            const std::string digest = entry.at("digest").get<std::string>();
            if (digest.size() != 71 || digest.substr(0, 7) != "sha256:") {
                throw GoldenManifestError(
                    "manifest entry '" + name
                    + "': digest must be sha256:<hex>");
            }
            if (!entry.at("file").is_string()) {
                throw GoldenManifestError(
                    "manifest entry '" + name
                    + "': file must be a corpus-relative .jsonl name");
            }
            const std::string file = entry.at("file").get<std::string>();
            if (file.size() < 6
                || file.compare(file.size() - 6, 6, ".jsonl") != 0
                || file.find('/') != std::string::npos) {
                throw GoldenManifestError(
                    "manifest entry '" + name
                    + "': file must be a corpus-relative .jsonl name");
            }
            if (!entry.at("schema").is_string()) {
                throw GoldenManifestError(
                    "manifest entry '" + name + "': schema must be "
                    + kGoldenSchema);
            }
            const std::string schema = entry.at("schema").get<std::string>();
            if (schema != kGoldenSchema) {
                throw GoldenManifestError(
                    "manifest entry '" + name + "': schema must be "
                    + kGoldenSchema);
            }
            loaded.emplace(
                name,
                GoldenEntry{
                    name,
                    file,
                    schema,
                    digest,
                    parse_artifacts(name, entry)});
        }
        std::vector<std::string> suppressed;
        for (const auto& field : normalization.at("suppressed")) {
            suppressed.push_back(field.get<std::string>());
        }
        return GoldenManifest(
            manifest_path,
            corpus_dir,
            corpus.at("path").get<std::string>(),
            std::move(loaded),
            std::move(suppressed),
            max_artifact_files);
    }

    // Load with the corpus directory resolved from the manifest document
    // (mirrors the Python resolver).
    static GoldenManifest load_auto(
        const std::filesystem::path& manifest_path) {
        std::string corpus_path_text;
        try {
            const nlohmann::json document =
                nlohmann::json::parse(read_text_file(manifest_path));
            corpus_path_text =
                document.at("corpus").at("path").get<std::string>();
        } catch (const nlohmann::json::exception& error) {
            throw GoldenManifestError(
                "golden manifest " + manifest_path.string()
                + " is not valid JSON or lacks corpus.path: "
                + error.what());
        }
        return load(
            manifest_path,
            resolve_corpus_dir(manifest_path, corpus_path_text));
    }

    // The default location: beside this header, unless the
    // AVUI_GOLDEN_MANIFEST environment overrides it.
    static GoldenManifest load_default() {
        std::filesystem::path manifest_path;
        if (const char* override = std::getenv(kManifestEnv)) {
            manifest_path = std::filesystem::path(override);
        } else {
            manifest_path =
                std::filesystem::path(AVUI_GOLDEN_DIR)
                / std::filesystem::path("../../../cpp/tests/golden")
                / "golden_manifest.json";
        }
        return load_auto(manifest_path.lexically_normal());
    }

    const std::filesystem::path& manifest_path() const { return manifest_path_; }
    const std::filesystem::path& corpus_dir() const { return corpus_dir_; }
    const std::vector<std::string>& suppressed() const { return suppressed_; }
    int max_artifact_files() const { return max_artifact_files_; }
    const std::map<std::string, GoldenEntry>& entries() const {
        return entries_;
    }

    const GoldenEntry* entry(const std::string& name) const {
        auto found = entries_.find(name);
        return found == entries_.end() ? nullptr : &found->second;
    }

    std::vector<std::string> names() const {
        std::vector<std::string> result;
        result.reserve(entries_.size());
        for (const auto& [name, value] : entries_) {
            result.push_back(name);
        }
        std::sort(result.begin(), result.end());
        return result;
    }

    nlohmann::json document() const {
        nlohmann::json entries = nlohmann::json::object();
        for (const auto& [name, value] : entries_) {
            nlohmann::json entry = nlohmann::json{
                {"digest", value.digest},
                {"file", value.file},
                {"schema", value.schema},
            };
            if (!value.artifacts.empty()) {
                nlohmann::json artifacts = nlohmann::json::object();
                for (const auto& [kind, artifact] : value.artifacts) {
                    artifacts[kind] = artifact;
                }
                entry["artifacts"] = artifacts;
            }
            entries[name] = entry;
        }
        return nlohmann::json{
            {"$schema", kManifestSchema},
            {"corpus", nlohmann::json{{"path", corpus_path_}}},
            {"description",
             "Versioned index of the shared display-list golden corpus "
             "(AVUI-TEST-046): golden name -> corpus file -> schema id "
             "-> digest, with the closed normalization declaration and the "
             "bounded review-artifact retention. Both runtimes read and "
             "write this file identically."},
            {"entries", entries},
            {"normalization",
             nlohmann::json{{"suppressed", suppressed_}}},
            {"retention",
             nlohmann::json{
                 {"max_artifact_files", max_artifact_files_}}},
        };
    }

    std::string canonical_bytes() const { return canonical_json(document()); }

    void write() const {
        write_text_file(manifest_path_, canonical_bytes());
    }

    void upsert_entry(const GoldenEntry& value) {
        entries_[value.name] = value;
    }

    void erase_entry(const std::string& name) { entries_.erase(name); }

private:
    std::filesystem::path manifest_path_;
    std::filesystem::path corpus_dir_;
    std::string corpus_path_;
    std::map<std::string, GoldenEntry> entries_;
    std::vector<std::string> suppressed_;
    int max_artifact_files_;
};

// ---------------------------------------------------------------------------
// Bounded artifact directory (AVUI-TEST-047)
// ---------------------------------------------------------------------------

inline std::filesystem::path artifact_dir(const GoldenManifest& manifest) {
    if (const char* override = std::getenv(kArtifactDirEnv)) {
        return std::filesystem::path(override);
    }
    return manifest.manifest_path().parent_path() / "artifacts";
}

inline std::filesystem::path previous_snapshot_path(
    const std::filesystem::path& directory,
    const std::string& name) {
    return directory / (name + ".previous.jsonl");
}

inline void enforce_retention(
    const std::filesystem::path& directory,
    int keep) {
    std::error_code error;
    if (!std::filesystem::is_directory(directory, error)) {
        return;
    }
    std::vector<std::filesystem::path> files;
    for (const auto& item : std::filesystem::directory_iterator(
             directory,
             error)) {
        if (item.is_regular_file()) {
            files.push_back(item.path());
        }
    }
    if (files.size() <= static_cast<std::size_t>(keep)) {
        return;
    }
    std::sort(
        files.begin(),
        files.end(),
        [](const auto& left, const auto& right) {
            return std::filesystem::last_write_time(left)
                 < std::filesystem::last_write_time(right);
        });
    const std::size_t excess = files.size() - static_cast<std::size_t>(keep);
    for (std::size_t index = 0; index < excess; ++index) {
        std::filesystem::remove(files[index], error);
    }
}

inline std::filesystem::path write_artifact(
    const std::filesystem::path& directory,
    const std::string& filename,
    const nlohmann::json& document,
    int max_files) {
    std::filesystem::path target = directory / filename;
    write_text_file(target, canonical_json(document));
    enforce_retention(directory, max_files);
    return target;
}

// ---------------------------------------------------------------------------
// Closed-normalization comparison + first-difference evidence (TEST-047)
// ---------------------------------------------------------------------------

struct FirstDifference {
    int frame_index = 0;
    std::string path;
    bool has_cell = false;
    int cell_x = 0;
    int cell_y = 0;
    nlohmann::json expected_run;
    nlohmann::json actual_run;

    nlohmann::json document(const std::string& golden) const {
        nlohmann::json cell = nullptr;
        if (has_cell) {
            cell = nlohmann::json{{"x", cell_x}, {"y", cell_y}};
        }
        return nlohmann::json{
            {"schema", kFirstDifferenceSchema},
            {"golden", golden},
            {"frame_index", frame_index},
            {"path", path},
            {"cell", cell},
            {"expected_run", expected_run},
            {"actual_run", actual_run},
            {"remediation", update_remediation()},
        };
    }
};

namespace detail {

inline void suppress_path(nlohmann::json& value, const std::string& field) {
    const auto dot = field.find('.');
    if (dot == std::string::npos) {
        if (value.is_object() && value.contains(field)) {
            value.erase(field);
        }
        return;
    }
    const std::string head = field.substr(0, dot);
    const std::string rest = field.substr(dot + 1);
    if (value.is_object() && value.contains(head)) {
        suppress_path(value.at(head), rest);
    }
}

inline std::string canonical_frame(const nlohmann::json& frame) {
    return frame.dump();
}

inline std::optional<std::string> first_path(
    const nlohmann::json& expected,
    const nlohmann::json& observed,
    const std::string& prefix) {
    if (expected.is_object() && observed.is_object()) {
        std::vector<std::string> keys;
        for (auto member = expected.begin(); member != expected.end();
             ++member) {
            keys.push_back(member.key());
        }
        for (auto member = observed.begin(); member != observed.end();
             ++member) {
            if (std::find(keys.begin(), keys.end(), member.key())
                == keys.end()) {
                keys.push_back(member.key());
            }
        }
        std::sort(keys.begin(), keys.end());
        for (const auto& key : keys) {
            const std::string child =
                prefix.empty() ? key : prefix + "." + key;
            const auto difference = first_path(
                expected.contains(key) ? expected.at(key)
                                        : nlohmann::json(nullptr),
                observed.contains(key) ? observed.at(key)
                                       : nlohmann::json(nullptr),
                child);
            if (difference.has_value()) {
                return difference;
            }
        }
        return std::nullopt;
    }
    if (expected.is_array() && observed.is_array()) {
        const std::size_t limit =
            std::max(expected.size(), observed.size());
        for (std::size_t index = 0; index < limit; ++index) {
            const nlohmann::json expected_item =
                index < expected.size() ? expected.at(index)
                                         : nlohmann::json(nullptr);
            const nlohmann::json observed_item =
                index < observed.size() ? observed.at(index)
                                         : nlohmann::json(nullptr);
            const auto difference = first_path(
                expected_item,
                observed_item,
                prefix + "[" + std::to_string(index) + "]");
            if (difference.has_value()) {
                return difference;
            }
        }
        return std::nullopt;
    }
    if (expected == observed) {
        return std::nullopt;
    }
    return prefix.empty() ? std::string("$") : prefix;
}

inline std::vector<std::string> split_lines(const std::string& text) {
    std::vector<std::string> lines;
    std::istringstream stream(text);
    std::string line;
    while (std::getline(stream, line)) {
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        lines.push_back(line);
    }
    return lines;
}

inline bool extract_coordinates(
    const nlohmann::json& frame,
    const std::string& path,
    int* x,
    int* y) {
    static const std::regex ops_pattern(R"(^ops\[(\d+)\])");
    static const std::regex cells_pattern(R"(cells\[(\d+)\])");
    std::smatch match;
    if (!std::regex_search(path, match, ops_pattern) || !frame.is_object()) {
        return false;
    }
    if (!frame.contains("ops") || !frame.at("ops").is_array()) {
        return false;
    }
    const auto& ops = frame.at("ops");
    const std::size_t index =
        static_cast<std::size_t>(std::stoul(match[1].str()));
    if (index >= ops.size() || !ops.at(index).is_object()) {
        return false;
    }
    const nlohmann::json& operation = ops.at(index);
    if (operation.value("op", std::string()) == "run") {
        if (!operation.contains("at") || !operation.at("at").is_object()) {
            return false;
        }
        int base_x = operation.at("at").at("x").get<int>();
        int base_y = operation.at("at").at("y").get<int>();
        std::smatch cell_match;
        if (std::regex_search(path, cell_match, cells_pattern)
            && operation.contains("cells")
            && operation.at("cells").is_array()) {
            const auto& cells = operation.at("cells");
            const std::size_t cell_index =
                static_cast<std::size_t>(std::stoul(cell_match[1].str()));
            for (std::size_t offset = 0; offset < cell_index
                 && offset < cells.size();
                 ++offset) {
                base_x += cells.at(offset).value("w", 1);
            }
        }
        *x = base_x;
        *y = base_y;
        return true;
    }
    if (operation.value("op", std::string()) == "clear"
        && operation.contains("rect") && operation.at("rect").is_object()) {
        *x = operation.at("rect").at("x").get<int>();
        *y = operation.at("rect").at("y").get<int>();
        return true;
    }
    return false;
}

inline nlohmann::json leaf_at(
    const nlohmann::json& document,
    const std::string& path) {
    static const std::regex run_pattern(R"(^ops\[(\d+)\](?:\..*)?$)");
    std::smatch match;
    if (std::regex_match(path, match, run_pattern) && document.is_object()
        && document.contains("ops") && document.at("ops").is_array()) {
        const auto& ops = document.at("ops");
        const std::size_t index =
            static_cast<std::size_t>(std::stoul(match[1].str()));
        return index < ops.size() ? ops.at(index) : nlohmann::json(nullptr);
    }
    nlohmann::json cursor = document;
    std::istringstream stream(path);
    std::string token;
    while (std::getline(stream, token, '.')) {
        const auto bracket = token.find('[');
        const std::string key =
            bracket == std::string::npos ? token
                                          : token.substr(0, bracket);
        if (key.empty() || !cursor.is_object() || !cursor.contains(key)) {
            return nlohmann::json(nullptr);
        }
        cursor = cursor.at(key);
        if (bracket != std::string::npos) {
            const std::size_t close = token.find(']', bracket);
            if (close == std::string::npos || !cursor.is_array()) {
                return nlohmann::json(nullptr);
            }
            const std::size_t index = static_cast<std::size_t>(
                std::stoul(token.substr(bracket + 1, close - bracket - 1)));
            if (index >= cursor.size()) {
                return nlohmann::json(nullptr);
            }
            cursor = cursor.at(index);
        }
    }
    return cursor;
}

} // namespace detail

inline std::optional<FirstDifference> find_first_difference(
    const std::string& expected_text,
    const std::string& actual_text,
    const std::vector<std::string>& suppressed) {
    const std::vector<std::string> expected_lines =
        detail::split_lines(expected_text);
    const std::vector<std::string> actual_lines =
        detail::split_lines(actual_text);
    const std::size_t limit =
        std::min(expected_lines.size(), actual_lines.size());
    for (std::size_t index = 0; index < limit; ++index) {
        nlohmann::json expected_frame;
        nlohmann::json actual_frame;
        try {
            expected_frame = nlohmann::json::parse(expected_lines[index]);
            actual_frame = nlohmann::json::parse(actual_lines[index]);
        } catch (const nlohmann::json::exception&) {
            FirstDifference malformed;
            malformed.frame_index = static_cast<int>(index);
            malformed.path = "frame-json";
            malformed.expected_run = expected_lines[index];
            malformed.actual_run = actual_lines[index];
            return malformed;
        }
        for (const auto& field : suppressed) {
            detail::suppress_path(expected_frame, field);
            detail::suppress_path(actual_frame, field);
        }
        if (detail::canonical_frame(expected_frame)
            == detail::canonical_frame(actual_frame)) {
            continue;
        }
        auto path = detail::first_path(expected_frame, actual_frame, "");
        FirstDifference difference;
        difference.frame_index = static_cast<int>(index);
        difference.path = path.value_or("$");
        int cell_x = 0;
        int cell_y = 0;
        difference.has_cell = detail::extract_coordinates(
            expected_frame,
            difference.path,
            &cell_x,
            &cell_y);
        difference.cell_x = cell_x;
        difference.cell_y = cell_y;
        difference.expected_run = detail::leaf_at(
            expected_frame,
            difference.path);
        difference.actual_run = detail::leaf_at(actual_frame, difference.path);
        return difference;
    }
    if (expected_lines.size() == actual_lines.size()) {
        return std::nullopt;
    }
    FirstDifference count;
    count.frame_index = static_cast<int>(limit);
    count.path = "frames";
    count.expected_run =
        limit < expected_lines.size()
            ? nlohmann::json::parse(expected_lines[limit])
            : nlohmann::json(nullptr);
    count.actual_run =
        limit < actual_lines.size()
            ? nlohmann::json::parse(actual_lines[limit])
            : nlohmann::json(nullptr);
    return count;
}

// ---------------------------------------------------------------------------
// Explicit update flow (AVUI-TEST-046/047)
// ---------------------------------------------------------------------------

inline std::string bounded_unified_diff(
    const std::string& old_text,
    const std::string& new_text,
    const std::string& name) {
    // Line-level unified diff (the canonical old/new review evidence). Both
    // sides are canonical JSONL, so a simple longest-common approach is
    // unnecessary: emit the changed line pairs directly.
    std::ostringstream out;
    const std::vector<std::string> old_lines = detail::split_lines(old_text);
    const std::vector<std::string> new_lines = detail::split_lines(new_text);
    const std::size_t shared = std::min(old_lines.size(), new_lines.size());
    out << "--- old-" << name << "\n+++ new-" << name << "\n";
    out << "@@ -1," << old_lines.size() << " +1," << new_lines.size() << " @@\n";
    std::size_t emitted = 0;
    for (std::size_t index = 0; index < shared; ++index) {
        if (old_lines[index] == new_lines[index]) {
            continue;
        }
        if (emitted >= static_cast<std::size_t>(kMaxDiffLines)) {
            break;
        }
        out << "-" << old_lines[index] << "\n";
        out << "+" << new_lines[index] << "\n";
        ++emitted;
    }
    for (std::size_t index = shared; index < old_lines.size()
         && emitted < static_cast<std::size_t>(kMaxDiffLines);
         ++index) {
        out << "-" << old_lines[index] << "\n";
        ++emitted;
    }
    for (std::size_t index = shared; index < new_lines.size()
         && emitted < static_cast<std::size_t>(kMaxDiffLines);
         ++index) {
        out << "+" << new_lines[index] << "\n";
        ++emitted;
    }
    if (emitted >= static_cast<std::size_t>(kMaxDiffLines)) {
        out << "... diff truncated at " << kMaxDiffLines << " lines ...\n";
    }
    return out.str();
}

struct GoldenUpdateRecord {
    std::string golden;
    std::string old_digest;
    std::string new_digest;
    bool changed = false;
    std::filesystem::path diff_artifact;
    bool deprecated_alias = false;
};

// Regenerate one golden file through the explicit update flow: snapshot the
// old content, write the new content, record the digest change in the
// manifest, and emit the canonical old/new diff as the review artifact.
inline GoldenUpdateRecord update_golden_file(
    GoldenManifest& manifest,
    const std::string& name,
    const std::string& new_text,
    const std::filesystem::path& artifacts,
    UpdateMode mode) {
    const GoldenEntry* entry = manifest.entry(name);
    if (entry == nullptr) {
        throw GoldenManifestError(
            "golden '" + name + "' is not declared in the manifest; "
            + update_remediation());
    }
    const std::filesystem::path target =
        manifest.corpus_dir() / (name + ".jsonl");
    const std::string old_digest = entry->digest;
    std::string old_text;
    std::error_code error;
    const bool existed = std::filesystem::is_regular_file(target, error);
    if (existed) {
        old_text = read_text_file(target);
        write_text_file(
            previous_snapshot_path(artifacts, name),
            old_text);
        enforce_retention(artifacts, manifest.max_artifact_files());
    }
    write_text_file(target, new_text);
    const std::string new_digest = sha256_file_digest(target);
    const bool changed = !existed || old_digest != new_digest;
    GoldenUpdateRecord record;
    record.golden = name;
    record.old_digest = old_digest;
    record.new_digest = new_digest;
    record.changed = changed;
    record.deprecated_alias = mode == UpdateMode::kDeprecatedAlias;
    if (changed) {
        nlohmann::json document = nlohmann::json{
            {"schema", kUpdateDiffSchema},
            {"golden", name},
            {"old_digest", old_digest},
            {"new_digest", new_digest},
        };
        document["diff"] =
            existed ? nlohmann::json(bounded_unified_diff(old_text, new_text, name))
                    : nlohmann::json(nullptr);
        if (!existed) {
            document["reason"] =
                "no previous content: the golden was newly indexed";
        }
        if (record.deprecated_alias) {
            document["note"] = deprecated_alias_note();
        }
        record.diff_artifact = write_artifact(
            artifacts,
            name + ".update-diff.json",
            document,
            manifest.max_artifact_files());
    }
    manifest.upsert_entry(GoldenEntry{
        name,
        name + ".jsonl",
        kGoldenSchema,
        new_digest,
        entry->artifacts});
    manifest.write();
    enforce_retention(artifacts, manifest.max_artifact_files());
    return record;
}

struct GoldenUpdateReport {
    std::vector<std::string> changed;
    std::vector<std::string> added;
    std::vector<std::string> removed;
    std::vector<std::string> unchanged;
    std::vector<std::filesystem::path> diff_artifacts;
    bool deprecated_alias = false;
};

// Re-index the corpus into the manifest: record digest changes, index new
// files, drop vanished entries (no orphan goldens remain on either side).
inline GoldenUpdateReport update_golden_manifest(
    GoldenManifest& manifest,
    const std::filesystem::path& artifacts,
    UpdateMode mode) {
    GoldenUpdateReport report;
    report.deprecated_alias = mode == UpdateMode::kDeprecatedAlias;
    std::vector<std::string> corpus_names;
    std::error_code error;
    for (const auto& item : std::filesystem::directory_iterator(
             manifest.corpus_dir(),
             error)) {
        const std::string filename = item.path().filename().string();
        if (item.is_regular_file()
            && filename.size() > 6
            && filename.substr(filename.size() - 6) == ".jsonl") {
            corpus_names.push_back(
                filename.substr(0, filename.size() - 6));
        }
    }
    std::sort(corpus_names.begin(), corpus_names.end());
    std::vector<std::string> all(corpus_names);
    for (const auto& [name, value] : manifest.entries()) {
        if (std::find(all.begin(), all.end(), name) == all.end()) {
            all.push_back(name);
        }
    }
    std::sort(all.begin(), all.end());
    for (const auto& name : all) {
        const bool in_corpus =
            std::find(
                corpus_names.begin(),
                corpus_names.end(),
                name)
            != corpus_names.end();
        const GoldenEntry* entry = manifest.entry(name);
        if (!in_corpus) {
            if (entry != nullptr) {
                manifest.erase_entry(name);
                report.removed.push_back(name);
            }
            continue;
        }
        const std::filesystem::path target =
            manifest.corpus_dir() / (name + ".jsonl");
        const std::string new_digest = sha256_file_digest(target);
        const bool changed =
            entry == nullptr || entry->digest != new_digest;
        if (changed) {
            const std::filesystem::path snapshot =
                previous_snapshot_path(artifacts, name);
            std::string diff_text;
            std::string reason;
            bool have_snapshot = false;
            if (std::filesystem::is_regular_file(snapshot, error)) {
                diff_text = bounded_unified_diff(
                    read_text_file(snapshot),
                    read_text_file(target),
                    name);
                have_snapshot = true;
            } else {
                reason =
                    "previous content snapshot unavailable: the golden "
                    "changed outside the explicit update flow";
            }
            nlohmann::json document = nlohmann::json{
                {"schema", kUpdateDiffSchema},
                {"golden", name},
                {"old_digest",
                 entry != nullptr ? entry->digest
                                  : std::string("sha256:") + std::string(64, '0')},
                {"new_digest", new_digest},
                {"diff", have_snapshot ? nlohmann::json(diff_text)
                                      : nlohmann::json(nullptr)},
            };
            if (!have_snapshot) {
                document["reason"] = reason;
            }
            if (report.deprecated_alias) {
                document["note"] = deprecated_alias_note();
            }
            report.diff_artifacts.push_back(
                write_artifact(
                    artifacts,
                    name + ".update-diff.json",
                    document,
                    manifest.max_artifact_files()));
        }
        manifest.upsert_entry(GoldenEntry{
            name,
            name + ".jsonl",
            kGoldenSchema,
            new_digest,
            entry != nullptr
                ? entry->artifacts
                : std::map<std::string, nlohmann::json>{}});
        if (entry == nullptr) {
            report.added.push_back(name);
        } else if (changed) {
            report.changed.push_back(name);
        } else {
            report.unchanged.push_back(name);
        }
    }
    manifest.write();
    enforce_retention(artifacts, manifest.max_artifact_files());
    return report;
}

// Integrity findings: missing files, digest drift, orphan goldens.
inline std::vector<std::string> verify_golden_manifest(
    const GoldenManifest& manifest) {
    std::vector<std::string> failures;
    std::vector<std::string> corpus_names;
    std::error_code error;
    for (const auto& item : std::filesystem::directory_iterator(
             manifest.corpus_dir(),
             error)) {
        const std::string filename = item.path().filename().string();
        if (item.is_regular_file()
            && filename.size() > 6
            && filename.substr(filename.size() - 6) == ".jsonl") {
            corpus_names.push_back(
                filename.substr(0, filename.size() - 6));
        }
    }
    std::sort(corpus_names.begin(), corpus_names.end());
    for (const auto& [name, value] : manifest.entries()) {
        const std::filesystem::path target =
            manifest.corpus_dir() / value.file;
        if (!std::filesystem::is_regular_file(target, error)) {
            failures.push_back(
                name + ": golden file " + value.file + " is missing");
            continue;
        }
        if (sha256_file_digest(target) != value.digest) {
            failures.push_back(
                name + ": golden file " + value.file
                + " digest drifted from the manifest; "
                + update_remediation());
        }
    }
    for (const auto& name : corpus_names) {
        if (manifest.entry(name) == nullptr) {
            failures.push_back(
                name + ": corpus file is not declared in the manifest "
                "(orphan golden); "
                + update_remediation());
        }
    }
    for (const auto& [name, value] : manifest.entries()) {
        if (std::find(
                corpus_names.begin(),
                corpus_names.end(),
                name)
            == corpus_names.end()) {
            failures.push_back(
                name + ": manifest entry has no corpus file");
        }
        for (const auto& [kind, artifact] : value.artifacts) {
            if (!artifact.contains("file") || !artifact.contains("digest")) {
                continue;
            }
            const std::filesystem::path artifact_file =
                manifest.corpus_dir()
                / artifact.at("file").get<std::string>();
            if (!std::filesystem::is_regular_file(artifact_file, error)) {
                failures.push_back(
                    name + ": " + kind + " artifact file is missing");
            } else if (sha256_file_digest(artifact_file)
                       != artifact.at("digest").get<std::string>()) {
                failures.push_back(
                    name + ": " + kind + " artifact digest drifted; "
                    + update_remediation());
            }
        }
    }
    return failures;
}

} // namespace manifest

} // namespace avui::golden

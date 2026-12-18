// Golden manifest tooling tests (AVUI-TEST-046/047): the C++ mirror of
// python/tests/test_golden_manifest.py. The committed manifest must
// round-trip byte-identically (both runtimes read and write it
// identically), normalization is closed, bare-run failures carry
// first-difference evidence, and regeneration goes only through the
// explicit update flow (no orphan goldens, bounded retention).

#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include <gtest/gtest.h>
#include <gtest/gtest-spi.h>

#include "golden_harness.hpp"
#include "golden_manifest.hpp"

namespace {

namespace manifest = avui::golden::manifest;
using manifest::GoldenEntry;
using manifest::GoldenManifest;
using manifest::UpdateMode;

// RAII env-var probe: restores the previous value on scope exit, so the
// update-flow variables never leak into the golden scenario tests that share
// this binary.
class EnvVarGuard {
public:
    EnvVarGuard(const std::string& name, const char* value)
        : name_(name),
          had_previous_(std::getenv(name.c_str()) != nullptr),
          previous_(std::getenv(name.c_str()) != nullptr
                        ? std::getenv(name.c_str())
                        : "") {
        if (value == nullptr) {
            unsetenv(name_.c_str());
        } else {
            setenv(name_.c_str(), value, 1);
        }
    }
    ~EnvVarGuard() {
        if (had_previous_) {
            setenv(name_.c_str(), previous_.c_str(), 1);
        } else {
            unsetenv(name_.c_str());
        }
    }
    EnvVarGuard(const EnvVarGuard&) = delete;
    EnvVarGuard& operator=(const EnvVarGuard&) = delete;

private:
    std::string name_;
    bool had_previous_;
    std::string previous_;
};

class Sandbox {
public:
    Sandbox()
        : root_(std::filesystem::temp_directory_path()
                / ("avui-golden-cpp-" + std::to_string(::getpid()))) {
        std::error_code ignored;
        std::filesystem::remove_all(root_, ignored);
        std::filesystem::create_directories(corpus());
        std::filesystem::create_directories(artifacts());
    }
    ~Sandbox() {
        std::error_code ignored;
        std::filesystem::remove_all(root_, ignored);
    }
    Sandbox(const Sandbox&) = delete;
    Sandbox& operator=(const Sandbox&) = delete;

    const std::filesystem::path& root() const { return root_; }
    std::filesystem::path corpus() const { return root() / "corpus"; }
    std::filesystem::path artifacts() const { return root() / "artifacts"; }
    std::filesystem::path manifest_path() const {
        return root() / "golden_manifest.json";
    }

private:
    std::filesystem::path root_;
};

// Two synthetic canonical frames (the corpus format: one compact JSON
// DisplayList per line). Frame A writes a three-cell run at (0, 0) with
// widths 1/2/1, so cells[2] lands at x = 0 + 1 + 2 = 3.
constexpr const char* kFrameA = R"json({"cursor":{"x":0,"y":0},"epoch":1,"ops":[{"at":{"x":0,"y":0},"cells":[{"cont":false,"g":"a","link":null,"meta":null,"style":{},"w":1},{"cont":false,"g":"b","link":null,"meta":null,"style":{},"w":2},{"cont":false,"g":"c","link":null,"meta":null,"style":{},"w":1}],"op":"run","style":{}}],"schema":"avui.display/v1","seq":1,"size":{"height":3,"width":10},"title":"sandbox"})json";

constexpr const char* kFrameA2 = R"json({"cursor":{"x":0,"y":0},"epoch":1,"ops":[{"at":{"x":0,"y":0},"cells":[{"cont":false,"g":"a","link":null,"meta":null,"style":{},"w":1},{"cont":false,"g":"b","link":null,"meta":null,"style":{},"w":2},{"cont":false,"g":"z","link":null,"meta":null,"style":{},"w":1}],"op":"run","style":{}}],"schema":"avui.display/v1","seq":1,"size":{"height":3,"width":10},"title":"sandbox"})json";

constexpr const char* kFrameB = R"json({"cursor":{"x":0,"y":0},"epoch":1,"ops":[{"op":"clear","rect":{"x":0,"y":0,"width":10,"height":1},"style":{}}],"schema":"avui.display/v1","seq":2,"size":{"height":3,"width":10},"title":"sandbox"})json";

std::string stream_of(std::initializer_list<const char*> frames) {
    std::string out;
    for (const char* frame : frames) {
        out += frame;
        out += '\n';
    }
    return out;
}

std::vector<std::string> list_corpus_names(
    const std::filesystem::path& directory) {
    std::vector<std::string> names;
    std::error_code error;
    for (const auto& item :
         std::filesystem::directory_iterator(directory, error)) {
        const std::string filename = item.path().filename().string();
        if (item.is_regular_file() && filename.size() > 6
            && filename.compare(filename.size() - 6, 6, ".jsonl") == 0) {
            names.push_back(filename.substr(0, filename.size() - 6));
        }
    }
    std::sort(names.begin(), names.end());
    return names;
}

std::size_t count_regular_files(const std::filesystem::path& directory) {
    std::size_t count = 0;
    std::error_code error;
    for (const auto& item :
         std::filesystem::directory_iterator(directory, error)) {
        if (item.is_regular_file()) {
            ++count;
        }
    }
    return count;
}

GoldenManifest sandbox_manifest(
    const std::filesystem::path& manifest_path,
    const std::filesystem::path& corpus_dir,
    const std::vector<std::string>& names,
    const std::vector<std::string>& suppressed = {},
    int max_artifact_files = 8) {
    std::map<std::string, GoldenEntry> entries;
    for (const auto& name : names) {
        entries.emplace(
            name,
            GoldenEntry{
                name,
                name + ".jsonl",
                manifest::kGoldenSchema,
                manifest::sha256_file_digest(corpus_dir / (name + ".jsonl")),
                {}});
    }
    return GoldenManifest(
        manifest_path,
        corpus_dir,
        corpus_dir.string(),
        std::move(entries),
        suppressed,
        max_artifact_files);
}

nlohmann::json valid_manifest_document() {
    return nlohmann::json{
        {"$schema", manifest::kManifestSchema},
        {"corpus", nlohmann::json{{"path", "corpus"}}},
        {"description", "sandbox manifest fixture"},
        {"entries", nlohmann::json::object()},
        {"normalization",
         nlohmann::json{{"suppressed", nlohmann::json::array()}}},
        {"retention", nlohmann::json{{"max_artifact_files", 8}}},
    };
}

void expect_load_error(
    const nlohmann::json& document,
    const std::string& needle) {
    Sandbox sandbox;
    manifest::write_text_file(
        sandbox.manifest_path(),
        manifest::canonical_json(document));
    bool threw = false;
    try {
        GoldenManifest::load_auto(sandbox.manifest_path());
    } catch (const manifest::GoldenManifestError& error) {
        threw = true;
        EXPECT_NE(std::string(error.what()).find(needle), std::string::npos)
            << "unexpected load error: " << error.what();
    }
    EXPECT_TRUE(threw) << "expected a load error mentioning " << needle;
}

// ---------------------------------------------------------------------------
// TEST-046: the committed manifest — closed shape, corpus coverage, and the
// cross-runtime byte-identical round trip.
// ---------------------------------------------------------------------------

TEST(GoldenManifestTooling, CommittedManifestRoundTrips) {
    const GoldenManifest loaded = GoldenManifest::load_default();
    EXPECT_EQ(loaded.entries().size(), 35u);
    EXPECT_EQ(loaded.names(), list_corpus_names(loaded.corpus_dir()));
    for (const auto& [name, entry] : loaded.entries()) {
        EXPECT_EQ(entry.schema, manifest::kGoldenSchema) << name;
        EXPECT_EQ(entry.file, name + ".jsonl") << name;
        EXPECT_EQ(entry.digest.substr(0, 7), "sha256:") << name;
        EXPECT_EQ(entry.artifacts.size(), 0u) << name;
    }
    // The manifest was written by the Python side; the C++ serializer must
    // reproduce it byte for byte.
    EXPECT_EQ(
        loaded.canonical_bytes(),
        manifest::read_text_file(loaded.manifest_path()));
    const std::vector<std::string> failures =
        manifest::verify_golden_manifest(loaded);
    ASSERT_TRUE(failures.empty()) << failures.front();
}

// ---------------------------------------------------------------------------
// TEST-046: closed normalization — only declared fields are suppressed.
// ---------------------------------------------------------------------------

TEST(GoldenManifestTooling, ClosedNormalizationSuppressesDeclaredFieldsOnly) {
    Sandbox sandbox;
    manifest::write_text_file(
        sandbox.corpus() / "alpha.jsonl",
        stream_of({kFrameA, kFrameB}));
    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"alpha"},
        {"seq"});
    golden_manifest.write();
    const GoldenManifest loaded =
        GoldenManifest::load(sandbox.manifest_path(), sandbox.corpus());
    EXPECT_EQ(loaded.suppressed(), std::vector<std::string>{"seq"});
    EXPECT_EQ(
        loaded.canonical_bytes(),
        manifest::read_text_file(sandbox.manifest_path()));

    const std::string expected = stream_of({kFrameA, kFrameB});
    std::string actual = expected;
    const std::size_t seq = actual.find("\"seq\":1");
    ASSERT_NE(seq, std::string::npos);
    actual.replace(seq, 7, "\"seq\":9");

    // Declared suppression: the seq-only change passes.
    EXPECT_FALSE(manifest::find_first_difference(
                      expected, actual, loaded.suppressed())
                     .has_value());
    // Empty suppression (the committed manifest's declaration): strict.
    const auto strict =
        manifest::find_first_difference(expected, actual, {});
    ASSERT_TRUE(strict.has_value());
    EXPECT_EQ(strict->frame_index, 0);
    EXPECT_EQ(strict->path, "seq");
    EXPECT_EQ(strict->expected_run, nlohmann::json(1));
    EXPECT_EQ(strict->actual_run, nlohmann::json(9));
    EXPECT_FALSE(strict->has_cell);
}

// ---------------------------------------------------------------------------
// TEST-047: first-difference evidence — frame, path, cell, whole-run runs.
// ---------------------------------------------------------------------------

TEST(GoldenManifestTooling, FirstDifferenceReportsCellCoordinates) {
    const std::string expected = stream_of({kFrameA, kFrameB});
    const std::string actual = stream_of({kFrameA2, kFrameB});
    const auto difference =
        manifest::find_first_difference(expected, actual, {});
    ASSERT_TRUE(difference.has_value());
    EXPECT_EQ(difference->frame_index, 0);
    EXPECT_EQ(difference->path, "ops[0].cells[2].g");
    ASSERT_TRUE(difference->has_cell);
    EXPECT_EQ(difference->cell_x, 3);
    EXPECT_EQ(difference->cell_y, 0);
    // expected/actual run: the whole ops[0] object, like the Python mirror.
    EXPECT_EQ(
        difference->expected_run,
        nlohmann::json::parse(kFrameA).at("ops").at(0));
    EXPECT_EQ(
        difference->actual_run,
        nlohmann::json::parse(kFrameA2).at("ops").at(0));

    const nlohmann::json document = difference->document("alpha");
    EXPECT_EQ(document.at("schema"), manifest::kFirstDifferenceSchema);
    EXPECT_EQ(document.at("golden"), "alpha");
    EXPECT_EQ(document.at("frame_index"), 0);
    EXPECT_EQ(document.at("path"), "ops[0].cells[2].g");
    EXPECT_EQ(document.at("cell").at("x"), 3);
    EXPECT_EQ(document.at("cell").at("y"), 0);
    EXPECT_EQ(document.at("remediation"), manifest::update_remediation());
    EXPECT_TRUE(std::string(manifest::update_remediation())
                   .find("AVUI_TEST_GOLDEN_UPDATE")
            != std::string::npos);

    Sandbox sandbox;
    const std::filesystem::path artifact = manifest::write_artifact(
        sandbox.artifacts(),
        "alpha.first-difference.json",
        document,
        8);
    EXPECT_TRUE(std::filesystem::is_regular_file(artifact));
    EXPECT_EQ(
        manifest::read_text_file(artifact),
        manifest::canonical_json(document));
}

TEST(GoldenManifestTooling, FirstDifferenceOnFrameCountMismatch) {
    const std::string expected = stream_of({kFrameA, kFrameB});
    const std::string actual = stream_of({kFrameA, kFrameB, kFrameA2});
    const auto difference =
        manifest::find_first_difference(expected, actual, {});
    ASSERT_TRUE(difference.has_value());
    EXPECT_EQ(difference->frame_index, 2);
    EXPECT_EQ(difference->path, "frames");
    EXPECT_FALSE(difference->has_cell);
    EXPECT_TRUE(difference->expected_run.is_null());
    EXPECT_EQ(
        difference->actual_run,
        nlohmann::json::parse(kFrameA2));
}

// ---------------------------------------------------------------------------
// TEST-046/047: the explicit update flow.
// ---------------------------------------------------------------------------

TEST(GoldenManifestTooling, UpdateFlowRecordsDigestChangeAndSnapshot) {
    Sandbox sandbox;
    const std::string old_text = stream_of({kFrameA, kFrameB});
    manifest::write_text_file(sandbox.corpus() / "alpha.jsonl", old_text);
    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"alpha"});
    golden_manifest.write();
    const std::string old_digest = golden_manifest.entry("alpha")->digest;

    const std::string new_text = stream_of({kFrameA2, kFrameB});
    const manifest::GoldenUpdateRecord record = manifest::update_golden_file(
        golden_manifest,
        "alpha",
        new_text,
        sandbox.artifacts(),
        UpdateMode::kExplicit);
    EXPECT_TRUE(record.changed);
    EXPECT_EQ(record.old_digest, old_digest);
    EXPECT_NE(record.new_digest, old_digest);
    EXPECT_EQ(
        golden_manifest.entry("alpha")->digest,
        manifest::sha256_file_digest(sandbox.corpus() / "alpha.jsonl"));
    EXPECT_FALSE(record.deprecated_alias);

    // The manifest on disk carries the new digest and stays consistent.
    const GoldenManifest reloaded =
        GoldenManifest::load(sandbox.manifest_path(), sandbox.corpus());
    EXPECT_EQ(reloaded.entry("alpha")->digest, record.new_digest);
    const std::vector<std::string> failures =
        manifest::verify_golden_manifest(reloaded);
    ASSERT_TRUE(failures.empty()) << failures.front();

    // The old content snapshot + the old/new review diff.
    EXPECT_EQ(
        manifest::read_text_file(
            manifest::previous_snapshot_path(sandbox.artifacts(), "alpha")),
        old_text);
    ASSERT_TRUE(std::filesystem::is_regular_file(record.diff_artifact));
    const nlohmann::json document = nlohmann::json::parse(
        manifest::read_text_file(record.diff_artifact));
    EXPECT_EQ(document.at("schema"), manifest::kUpdateDiffSchema);
    EXPECT_EQ(document.at("golden"), "alpha");
    EXPECT_EQ(document.at("old_digest"), old_digest);
    EXPECT_EQ(document.at("new_digest"), record.new_digest);
    EXPECT_NE(document.at("diff"), nlohmann::json(nullptr));
    EXPECT_FALSE(document.contains("note"));
    const std::string diff = document.at("diff").get<std::string>();
    EXPECT_NE(diff.find("old-alpha"), std::string::npos);
    EXPECT_NE(diff.find("new-alpha"), std::string::npos);
}

TEST(GoldenManifestTooling, UnchangedRegenerationLeavesNoUpdateArtifact) {
    Sandbox sandbox;
    const std::string text = stream_of({kFrameA, kFrameB});
    manifest::write_text_file(sandbox.corpus() / "alpha.jsonl", text);
    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"alpha"});
    golden_manifest.write();
    const manifest::GoldenUpdateRecord record = manifest::update_golden_file(
        golden_manifest,
        "alpha",
        text,
        sandbox.artifacts(),
        UpdateMode::kExplicit);
    EXPECT_FALSE(record.changed);
    EXPECT_TRUE(record.diff_artifact.empty());
    EXPECT_FALSE(std::filesystem::is_regular_file(
        sandbox.artifacts() / "alpha.update-diff.json"));
    // Mirror of write_golden_stream: the previous snapshot is still kept.
    EXPECT_TRUE(std::filesystem::is_regular_file(
        manifest::previous_snapshot_path(sandbox.artifacts(), "alpha")));
}

TEST(GoldenManifestTooling, UpdateFlowRejectsUndeclaredGolden) {
    Sandbox sandbox;
    manifest::write_text_file(
        sandbox.corpus() / "alpha.jsonl",
        stream_of({kFrameA}));
    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"alpha"});
    golden_manifest.write();
    bool threw = false;
    try {
        manifest::update_golden_file(
            golden_manifest,
            "undeclared",
            stream_of({kFrameA}),
            sandbox.artifacts(),
            UpdateMode::kExplicit);
    } catch (const manifest::GoldenManifestError& error) {
        threw = true;
        EXPECT_NE(
            std::string(error.what())
                .find("not declared in the manifest"),
            std::string::npos)
            << error.what();
    }
    EXPECT_TRUE(threw);
}

TEST(GoldenManifestTooling, UpdateManifestReindexesWithoutOrphans) {
    Sandbox sandbox;
    manifest::write_text_file(
        sandbox.corpus() / "alpha.jsonl",
        stream_of({kFrameA}));
    manifest::write_text_file(
        sandbox.corpus() / "beta.jsonl",
        stream_of({kFrameB}));
    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"alpha"});
    golden_manifest.write();

    // beta.jsonl exists on disk but is not declared: the reindex adds it.
    manifest::GoldenUpdateReport report = manifest::update_golden_manifest(
        golden_manifest, sandbox.artifacts(), UpdateMode::kExplicit);
    EXPECT_EQ(report.added, std::vector<std::string>{"beta"});
    EXPECT_TRUE(report.changed.empty());
    EXPECT_TRUE(report.removed.empty());
    EXPECT_NE(golden_manifest.entry("beta"), nullptr);
    std::vector<std::string> failures =
        manifest::verify_golden_manifest(golden_manifest);
    ASSERT_TRUE(failures.empty()) << failures.front();

    // A vanished corpus file drops its entry: no orphan goldens remain.
    std::error_code ignored;
    std::filesystem::remove(sandbox.corpus() / "beta.jsonl", ignored);
    report = manifest::update_golden_manifest(
        golden_manifest, sandbox.artifacts(), UpdateMode::kExplicit);
    EXPECT_EQ(report.removed, std::vector<std::string>{"beta"});
    EXPECT_EQ(golden_manifest.entry("beta"), nullptr);
    failures = manifest::verify_golden_manifest(golden_manifest);
    ASSERT_TRUE(failures.empty()) << failures.front();
}

TEST(GoldenManifestTooling, UpdateModeProbeHonorsExplicitAndLegacyAlias) {
    {
        const EnvVarGuard explicit_probe("AVUI_TEST_GOLDEN_UPDATE", "1");
        const EnvVarGuard legacy_clear("AVUI_UPDATE_GOLDEN", nullptr);
        EXPECT_EQ(manifest::update_requested(), UpdateMode::kExplicit);
    }
    {
        const EnvVarGuard explicit_clear("AVUI_TEST_GOLDEN_UPDATE", nullptr);
        const EnvVarGuard legacy_probe("AVUI_UPDATE_GOLDEN", "1");
        EXPECT_EQ(manifest::update_requested(), UpdateMode::kDeprecatedAlias);
    }
    {
        const EnvVarGuard explicit_clear("AVUI_TEST_GOLDEN_UPDATE", nullptr);
        const EnvVarGuard legacy_clear("AVUI_UPDATE_GOLDEN", nullptr);
        EXPECT_EQ(manifest::update_requested(), UpdateMode::kNone);
    }
}

TEST(GoldenManifestTooling, DeprecatedAliasAnnotatesUpdateArtifact) {
    Sandbox sandbox;
    manifest::write_text_file(
        sandbox.corpus() / "alpha.jsonl",
        stream_of({kFrameA, kFrameB}));
    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"alpha"});
    golden_manifest.write();
    const manifest::GoldenUpdateRecord record = manifest::update_golden_file(
        golden_manifest,
        "alpha",
        stream_of({kFrameA2, kFrameB}),
        sandbox.artifacts(),
        UpdateMode::kDeprecatedAlias);
    EXPECT_TRUE(record.changed);
    EXPECT_TRUE(record.deprecated_alias);
    ASSERT_TRUE(std::filesystem::is_regular_file(record.diff_artifact));
    const nlohmann::json document = nlohmann::json::parse(
        manifest::read_text_file(record.diff_artifact));
    EXPECT_EQ(document.at("note"), manifest::deprecated_alias_note());
    EXPECT_TRUE(std::string(manifest::deprecated_alias_note())
                   .find("deprecated alias")
            != std::string::npos);
}

// ---------------------------------------------------------------------------
// TEST-047: retention stays bounded.
// ---------------------------------------------------------------------------

TEST(GoldenManifestTooling, RetentionIsBounded) {
    Sandbox sandbox;
    for (int i = 0; i < 20; ++i) {
        const auto file = sandbox.artifacts()
            / ("junk-" + std::to_string(i) + ".json");
        manifest::write_text_file(file, "x");
        std::error_code ignored;
        std::filesystem::last_write_time(
            file,
            std::filesystem::file_time_type::clock::now()
                + std::chrono::seconds(i),
            ignored);
    }
    manifest::enforce_retention(sandbox.artifacts(), 8);
    EXPECT_LE(count_regular_files(sandbox.artifacts()), 8u);
    // The oldest files were pruned; the newest survived.
    EXPECT_FALSE(std::filesystem::is_regular_file(
        sandbox.artifacts() / "junk-0.json"));
    EXPECT_TRUE(std::filesystem::is_regular_file(
        sandbox.artifacts() / "junk-19.json"));
}

// ---------------------------------------------------------------------------
// TEST-046/048: closed manifest shape — malformed manifests fail closed,
// sanctioned visual artifacts load, verify, and survive the update flow.
// ---------------------------------------------------------------------------

TEST(GoldenManifestTooling, MalformedManifestsFailClosed) {
    // An out-of-contract visual artifact kind (SVG) is rejected.
    nlohmann::json document = valid_manifest_document();
    document["entries"]["alpha"] = nlohmann::json{
        {"digest", std::string("sha256:") + std::string(64, 'a')},
        {"file", "alpha.jsonl"},
        {"schema", manifest::kGoldenSchema},
    };
    document["entries"]["alpha"]["artifacts"]["svg"] = nlohmann::json{
        {"digest", std::string("sha256:") + std::string(64, 'b')},
        {"file", "alpha.svg"},
        {"schema", "avui.svg/v1"},
    };
    expect_load_error(document, "out of contract");

    // Unknown top-level fields are rejected (closed shape).
    document = valid_manifest_document();
    document["extra"] = 1;
    expect_load_error(document, "unknown top-level field");

    // Missing top-level fields are rejected.
    document = valid_manifest_document();
    document.erase("entries");
    expect_load_error(document, "missing top-level field");

    // A wrong golden schema id is rejected.
    document = valid_manifest_document();
    document["entries"]["alpha"] = nlohmann::json{
        {"digest", std::string("sha256:") + std::string(64, 'a')},
        {"file", "alpha.jsonl"},
        {"schema", "avui.other/v1"},
    };
    expect_load_error(document, "schema must be");

    // A plain-text artifact without a trailing policy is rejected.
    document = valid_manifest_document();
    document["entries"]["alpha"] = nlohmann::json{
        {"digest", std::string("sha256:") + std::string(64, 'a')},
        {"file", "alpha.jsonl"},
        {"schema", manifest::kGoldenSchema},
    };
    document["entries"]["alpha"]["artifacts"]["plain-text"] =
        nlohmann::json{
            {"digest", std::string("sha256:") + std::string(64, 'c')},
            {"file", "alpha.plain-text.json"},
            {"schema", manifest::kPlainTextSchema},
        };
    expect_load_error(document, "trailing");
}

TEST(GoldenManifestTooling, DeclaredArtifactsLoadVerifyAndSurviveUpdates) {
    Sandbox sandbox;
    manifest::write_text_file(
        sandbox.corpus() / "alpha.jsonl",
        stream_of({kFrameA, kFrameB}));
    const std::string plain_text_doc =
        "{\"rows\":[\"ab\"],\"schema\":\"avui.plain-text/v1\","
        "\"trailing\":\"trim\"}\n";
    manifest::write_text_file(
        sandbox.corpus() / "alpha.plain-text.json",
        plain_text_doc);
    const std::string cell_matrix_doc =
        "{\"region\":{\"height\":1,\"width\":2,\"x\":0,\"y\":0},"
        "\"rows\":[[{\"g\":\"a\"}]],\"schema\":\"avui.cell-matrix/v1\"}\n";
    manifest::write_text_file(
        sandbox.corpus() / "alpha.cell-matrix.json",
        cell_matrix_doc);

    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"alpha"});
    GoldenEntry entry = *golden_manifest.entry("alpha");
    entry.artifacts = {
        {"plain-text",
         nlohmann::json{
             {"digest",
              manifest::sha256_file_digest(
                  sandbox.corpus() / "alpha.plain-text.json")},
             {"file", "alpha.plain-text.json"},
             {"schema", manifest::kPlainTextSchema},
             {"trailing", "trim"},
         }},
        {"cell-matrix",
         nlohmann::json{
             {"digest",
              manifest::sha256_file_digest(
                  sandbox.corpus() / "alpha.cell-matrix.json")},
             {"file", "alpha.cell-matrix.json"},
             {"region",
              nlohmann::json{
                  {"height", 1},
                  {"width", 2},
                  {"x", 0},
                  {"y", 0},
              }},
             {"schema", manifest::kCellMatrixSchema},
         }},
    };
    golden_manifest.upsert_entry(entry);
    golden_manifest.write();

    const GoldenManifest loaded =
        GoldenManifest::load_auto(sandbox.manifest_path());
    ASSERT_EQ(loaded.entry("alpha")->artifacts.size(), 2u);
    EXPECT_EQ(
        loaded.canonical_bytes(),
        manifest::read_text_file(sandbox.manifest_path()));
    std::vector<std::string> failures =
        manifest::verify_golden_manifest(loaded);
    ASSERT_TRUE(failures.empty()) << failures.front();

    // The update flow refreshes the digest without dropping artifacts.
    GoldenManifest mutable_manifest = loaded;
    const manifest::GoldenUpdateRecord record = manifest::update_golden_file(
        mutable_manifest,
        "alpha",
        stream_of({kFrameA2, kFrameB}),
        sandbox.artifacts(),
        UpdateMode::kExplicit);
    EXPECT_TRUE(record.changed);
    const GoldenManifest after =
        GoldenManifest::load_auto(sandbox.manifest_path());
    ASSERT_EQ(after.entry("alpha")->artifacts.size(), 2u);

    // Artifact digest drift is an integrity failure.
    manifest::write_text_file(
        sandbox.corpus() / "alpha.plain-text.json",
        "tampered");
    failures = manifest::verify_golden_manifest(after);
    ASSERT_EQ(failures.size(), 1u);
    EXPECT_NE(
        std::string(failures[0]).find("artifact digest drifted"),
        std::string::npos)
        << failures[0];
}

// ---------------------------------------------------------------------------
// TEST-047: the rewired harness — a bare-run failure emits the
// first-difference artifact and names the update flow.
// ---------------------------------------------------------------------------

// EXPECT_FATAL_FAILURE runs its statement inside a local-class helper that
// cannot capture enclosing locals, so the harness is reached through a
// namespace-scope trampoline.
avui::golden::Harness* g_harness = nullptr;

void run_beta_expectation() { g_harness->expect_golden("beta"); }

TEST(GoldenManifestTooling, HarnessBareRunEmitsFirstDifferenceArtifact) {
    Sandbox sandbox;
    manifest::write_text_file(
        sandbox.corpus() / "beta.jsonl",
        stream_of({kFrameA}));
    GoldenManifest golden_manifest = sandbox_manifest(
        sandbox.manifest_path(),
        sandbox.corpus(),
        {"beta"});
    golden_manifest.write();
    const EnvVarGuard manifest_env(
        "AVUI_GOLDEN_MANIFEST",
        sandbox.manifest_path().string().c_str());
    const EnvVarGuard update_clear("AVUI_TEST_GOLDEN_UPDATE", nullptr);
    const EnvVarGuard legacy_clear("AVUI_UPDATE_GOLDEN", nullptr);

    avui::golden::Harness harness{avui::Size{10, 3}};
    auto* label =
        new avui::golden::Label("hello", avui::Point{0, 0}, avui::Style{});
    harness.mount(
        "main/label",
        std::unique_ptr<avui::render::Paintable>(label));
    ASSERT_TRUE(harness.render());

    g_harness = &harness;
    EXPECT_FATAL_FAILURE(
        run_beta_expectation(),
        "first-difference artifact");
    g_harness = nullptr;
    const std::filesystem::path artifact =
        sandbox.artifacts() / "beta.first-difference.json";
    ASSERT_TRUE(std::filesystem::is_regular_file(artifact));
    const nlohmann::json document = nlohmann::json::parse(
        manifest::read_text_file(artifact));
    EXPECT_EQ(document.at("schema"), manifest::kFirstDifferenceSchema);
    EXPECT_EQ(document.at("golden"), "beta");
    EXPECT_TRUE(document.contains("expected_run"));
    EXPECT_TRUE(document.contains("actual_run"));
    EXPECT_EQ(document.at("remediation"), manifest::update_remediation());
}

} // namespace

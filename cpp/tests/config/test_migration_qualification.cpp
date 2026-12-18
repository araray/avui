// Native executor of the neutral AC-21 migration scenario runner
// (AVUI-CLI-005, AVUI-CFG-012, AVUI-MAINT-021..024/026/027, AC-21) —
// B02/M3.
//
// AVUI-TEST-057: the both-runtime case — this native executor and the
// Python executor run one scenario definition over the shared M0 corpus.
//
// Mirrors python/avui/migration_scenarios.py exactly: it runs the M0
// corpus fixtures and the five no-clobber cases through the isolated
// native `config migrate` adapter and produces the machine-readable
// qualification document (avui.ac21-migration-results/v1,
// executor "native"). The live document is compared against the frozen
// results at tests/migration/qualification/avui.ac21-results-native.v1.json.
// Setting AVUI_M3_FREEZE_RESULTS=1 re-freezes the document (used once
// to generate it; determinism is then pinned by the plain run).
//
// The runner executes no fixture content (corpus safety contract).
//
// Not CMake-registered (integration delta I02); manual focused link.
#include <avui/cli/migrate_command.hpp>

#include <avui/config/migration.hpp>

#include <cctype>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

namespace avui::cli {
namespace {

const std::filesystem::path &corpus_dir() {
  static const std::filesystem::path dir =
      std::filesystem::path(AVUI_SOURCE_DIR) / "tests" / "migration";
  return dir;
}

const nlohmann::json &manifest() {
  static const nlohmann::json value = [] {
    std::ifstream stream(corpus_dir() / "avui.migration-corpus.v1.json");
    if (!stream.is_open()) {
      throw std::runtime_error("cannot open migration corpus manifest");
    }
    return nlohmann::json::parse(stream);
  }();
  return value;
}

std::string read_text(const std::filesystem::path &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("cannot read " + path.string());
  }
  return std::string((std::istreambuf_iterator<char>(stream)),
                     std::istreambuf_iterator<char>());
}

void write_text(const std::filesystem::path &path, const std::string &text) {
  std::ofstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("cannot write " + path.string());
  }
  stream << text;
}

nlohmann::json read_json(const std::filesystem::path &path) {
  return nlohmann::json::parse(read_text(path));
}

bool no_temporary_artifacts(const std::filesystem::path &directory) {
  for (const auto &entry : std::filesystem::directory_iterator(directory)) {
    const std::string name = entry.path().filename().string();
    if (name.size() >= 4 && name.rfind(".", 0) == 0 &&
        name.compare(name.size() - 4, 4, ".tmp") == 0) {
      return false;
    }
  }
  return true;
}

bool bool_flag(const nlohmann::json &value, const char *key) {
  return value.contains(key) && value.at(key).is_boolean() &&
         value.at(key).get<bool>();
}

std::filesystem::path default_destination(const std::filesystem::path &source) {
  const std::string lower = [&source] {
    std::string extension = source.extension().string();
    for (char &character : extension) {
      character = static_cast<char>(
          std::tolower(static_cast<unsigned char>(character)));
    }
    return extension;
  }();
  const char *suffix = lower == ".json" ? ".json" : ".yaml";
  return source.parent_path() / (source.stem().string() + ".avui" + suffix);
}

struct FixtureRun {
  int exit_code = 0;
  nlohmann::json payload;
};

FixtureRun run_adapter(const std::vector<std::string> &argv) {
  const ConfigMigrateCommandReport report =
      dispatch_config_migrate_command(argv, {});
  FixtureRun run;
  run.exit_code = report.exit_code;
  if (report.machine.has_value()) {
    run.payload = *report.machine;
  }
  return run;
}

nlohmann::json run_migrate_fixture(const nlohmann::json &entry,
                                   const std::filesystem::path &workdir) {
  const nlohmann::json &expected = entry.at("expected");
  const std::filesystem::path source =
      corpus_dir() / entry.at("path").get<std::string>();
  const std::filesystem::path staged = workdir / source.filename();
  std::filesystem::copy_file(source, staged,
                             std::filesystem::copy_options::overwrite_existing);

  const FixtureRun run = run_adapter(
      {"config", "migrate", staged.string(), "--to", "v1", "--format", "json"});

  nlohmann::json actual = {
      {"exit", run.exit_code},
      {"source_preserved", read_text(staged) == read_text(source)},
      {"no_temporary_artifacts", no_temporary_artifacts(workdir)},
  };

  if (expected.at("outcome") == "migrate") {
    actual["exit_ok"] = run.exit_code == 0 && run.payload.contains("actions");
    if (actual["exit_ok"].get<bool>()) {
      std::vector<std::string> codes;
      for (const auto &action : run.payload.at("actions")) {
        codes.push_back(action.at("code").get<std::string>());
      }
      nlohmann::json codes_json = nlohmann::json::array();
      for (const std::string &code : codes) {
        codes_json.push_back(code);
      }
      bool must_include_ok = true;
      bool must_exclude_ok = true;
      if (expected.contains("action_code_expectations")) {
        for (const auto &code :
             expected.at("action_code_expectations")
                 .value("must_include", nlohmann::json::array())) {
          if (std::find(codes.begin(), codes.end(), code.get<std::string>()) ==
              codes.end()) {
            must_include_ok = false;
          }
        }
        for (const auto &code :
             expected.at("action_code_expectations")
                 .value("must_exclude", nlohmann::json::array())) {
          if (std::find(codes.begin(), codes.end(), code.get<std::string>()) !=
              codes.end()) {
            must_exclude_ok = false;
          }
        }
      }
      actual["dialect"] = run.payload.at("dialect");
      actual["action_codes"] = codes_json;
      actual["manual_actions"] = run.payload.at("summary").at("manual");
      actual["must_include_ok"] = must_include_ok;
      actual["must_exclude_ok"] = must_exclude_ok;

      const bool published = run.payload.contains("output") &&
                             std::filesystem::exists(std::filesystem::path(
                                 run.payload.at("output").get<std::string>()));
      actual["published"] = published;
      if (published) {
        const std::filesystem::path output_path(
            run.payload.at("output").get<std::string>());
        // The native adapter publishes canonical JSON (a YAML 1.2
        // subset), so the published model parses with the JSON front end.
        nlohmann::json model = nlohmann::json::parse(read_text(output_path));
        actual["schema"] = model.at("schema");
        actual["schema_ok"] = model.at("schema") == "avui.app/v1";
        const nlohmann::json frozen = read_json(
            corpus_dir() / expected.at("canonical_output").get<std::string>());
        // The only intended difference from the frozen canonical artifact
        // is the input-path provenance label
        // (application.metadata.legacy_source); normalize it first.
        model.at("application").at("metadata").at("legacy_source") =
            frozen.at("application").at("metadata").at("legacy_source");
        actual["canonical_matches_frozen"] = model == frozen;
        if (expected.contains("report") && !expected.at("report").is_null()) {
          const nlohmann::json frozen_report = read_json(
              corpus_dir() / expected.at("report").get<std::string>());
          nlohmann::json normalized = run.payload;
          normalized.erase("output");
          normalized.erase("ok");
          normalized.erase("validation");
          normalized.erase("dry_run");
          normalized["source"] = frozen_report.at("source");
          actual["report_matches_frozen"] = normalized == frozen_report;
        } else {
          actual["report_matches_frozen"] = nullptr;
        }
      } else {
        actual["schema_ok"] = false;
        actual["canonical_matches_frozen"] = false;
        actual["report_matches_frozen"] = nullptr;
      }
    } else {
      actual["dialect"] = nullptr;
      actual["action_codes"] = nlohmann::json::array();
      actual["manual_actions"] = nullptr;
      actual["must_include_ok"] = false;
      actual["must_exclude_ok"] = false;
      actual["published"] = false;
      actual["schema_ok"] = false;
      actual["canonical_matches_frozen"] = false;
      actual["report_matches_frozen"] = nullptr;
    }
  } else {
    const std::filesystem::path destination = default_destination(staged);
    const nlohmann::json &error = run.payload.at("error");
    bool context_ok = true;
    if (expected.contains("context_expectations")) {
      for (auto iterator = expected.at("context_expectations").begin();
           iterator != expected.at("context_expectations").end(); ++iterator) {
        if (!error.at("context").contains(iterator.key()) ||
            error.at("context").at(iterator.key()) != iterator.value()) {
          context_ok = false;
        }
      }
    }
    actual["exit_rejected"] = run.exit_code == 1;
    actual["error_code"] = error.at("code");
    actual["error_code_ok"] = error.at("code") == expected.at("error_code");
    actual["context_ok"] = context_ok;
    actual["no_output_published"] = !std::filesystem::exists(destination);
  }
  return actual;
}

bool fixture_matches(const nlohmann::json &expected,
                     const nlohmann::json &actual) {
  if (expected.at("outcome") == "migrate") {
    return bool_flag(actual, "exit_ok") &&
           bool_flag(actual, "source_preserved") &&
           bool_flag(actual, "no_temporary_artifacts") &&
           bool_flag(actual, "must_include_ok") &&
           bool_flag(actual, "must_exclude_ok") &&
           bool_flag(actual, "published") && bool_flag(actual, "schema_ok") &&
           bool_flag(actual, "canonical_matches_frozen") &&
           bool_flag(actual, "report_matches_frozen") &&
           actual.at("dialect") == expected.at("dialect");
  }
  return bool_flag(actual, "exit_rejected") &&
         bool_flag(actual, "source_preserved") &&
         bool_flag(actual, "no_temporary_artifacts") &&
         bool_flag(actual, "error_code_ok") &&
         bool_flag(actual, "context_ok") &&
         bool_flag(actual, "no_output_published");
}

nlohmann::json no_clobber_record(const std::string &id, int expected_exit,
                                 int actual_exit, nlohmann::json checks) {
  bool match = actual_exit == expected_exit;
  for (auto iterator = checks.begin(); iterator != checks.end(); ++iterator) {
    match = match && iterator.value().get<bool>();
  }
  return {{"id", id},
          {"expected_exit", expected_exit},
          {"actual_exit", actual_exit},
          {"checks", std::move(checks)},
          {"match", match}};
}

nlohmann::json run_no_clobber_cases(const std::filesystem::path &workdir) {
  const nlohmann::json &fixtures = manifest().at("fixtures");
  const nlohmann::json *migrate_entry = nullptr;
  const nlohmann::json *reject_entry = nullptr;
  for (const auto &entry : fixtures) {
    if (entry.at("id") == "avui2-window-layout") {
      migrate_entry = &entry;
    }
    if (entry.at("id") == "avui2-mixed-versions") {
      reject_entry = &entry;
    }
  }
  const std::filesystem::path migrate_source =
      corpus_dir() / migrate_entry->at("path").get<std::string>();
  const std::filesystem::path staged = workdir / migrate_source.filename();
  std::filesystem::copy_file(migrate_source, staged,
                             std::filesystem::copy_options::overwrite_existing);
  const std::filesystem::path destination = default_destination(staged);
  const std::filesystem::path keep = workdir / "preexisting.out.yaml";
  const std::filesystem::path fresh = workdir / "nc5-fresh";
  std::filesystem::create_directories(fresh);
  const std::string keep_content = "keep me\n";

  nlohmann::json results = nlohmann::json::array();

  // nc1 — default destination already exists.
  write_text(destination, keep_content);
  const std::string before_default = read_text(destination);
  FixtureRun run = run_adapter(
      {"config", "migrate", staged.string(), "--to", "v1", "--format", "json"});
  results.push_back(no_clobber_record(
      "nc1-default-output-collision", 2, run.exit_code,
      {{"structured_refusal",
        run.payload.at("error").at("context").at("reason") == "output-exists"},
       {"destination_unchanged", read_text(destination) == before_default},
       {"source_preserved", read_text(staged) == read_text(migrate_source)},
       {"no_artifacts", no_temporary_artifacts(workdir)}}));
  std::filesystem::remove(destination);

  // nc2 — selected destination is the input file.
  run = run_adapter({"config", "migrate", staged.string(), "--to", "v1",
                     "--out", staged.string()});
  results.push_back(no_clobber_record(
      "nc2-output-equals-input", 2, run.exit_code,
      {{"structured_refusal", run.payload.at("error").at("context").at(
                                  "reason") == "output-equals-input"},
       {"source_preserved", read_text(staged) == read_text(migrate_source)}}));

  // nc3 — explicit --out destination already exists.
  write_text(keep, keep_content);
  const std::string before_keep = read_text(keep);
  run = run_adapter({"config", "migrate", staged.string(), "--to", "v1",
                     "--out", keep.string()});
  results.push_back(no_clobber_record(
      "nc3-explicit-output-collision", 2, run.exit_code,
      {{"structured_refusal",
        run.payload.at("error").at("context").at("reason") == "output-exists"},
       {"preexisting_unchanged", read_text(keep) == before_keep},
       {"source_preserved", read_text(staged) == read_text(migrate_source)}}));

  // nc4 — rejected migration preserves the input byte-for-byte.
  const std::filesystem::path reject_source =
      corpus_dir() / reject_entry->at("path").get<std::string>();
  const std::filesystem::path staged_reject =
      workdir / reject_source.filename();
  std::filesystem::copy_file(reject_source, staged_reject,
                             std::filesystem::copy_options::overwrite_existing);
  const std::filesystem::path reject_destination =
      default_destination(staged_reject);
  const std::filesystem::path nc4_output = workdir / "nc4.out.yaml";
  run = run_adapter({"config", "migrate", staged_reject.string(), "--to", "v1",
                     "--out", nc4_output.string()});
  results.push_back(
      no_clobber_record("nc4-failure-preserves-input", 1, run.exit_code,
                        {{"structured_error_code",
                          run.payload.at("error").at("code") ==
                              reject_entry->at("expected").at("error_code")},
                         {"no_destination_created",
                          !std::filesystem::exists(nc4_output) &&
                              !std::filesystem::exists(reject_destination)},
                         {"source_preserved", read_text(staged_reject) ==
                                                  read_text(reject_source)}}));

  // nc5 — successful migration publishes atomically.
  const std::filesystem::path published = fresh / "published.avui.yaml";
  run = run_adapter({"config", "migrate", staged.string(), "--to", "v1",
                     "--out", published.string()});
  const nlohmann::json frozen = read_json(
      corpus_dir() /
      migrate_entry->at("expected").at("canonical_output").get<std::string>());
  bool output_matches = false;
  bool published_validated = false;
  if (std::filesystem::exists(published)) {
    nlohmann::json model = nlohmann::json::parse(read_text(published));
    published_validated = model.at("schema") == "avui.app/v1";
    model.at("application").at("metadata").at("legacy_source") =
        frozen.at("application").at("metadata").at("legacy_source");
    output_matches = model == frozen;
  }
  results.push_back(no_clobber_record(
      "nc5-atomic-publication", 0, run.exit_code,
      {{"published_validated_v1", published_validated},
       {"output_matches_frozen_modulo_serialization", output_matches},
       {"no_artifacts_beside_destination", no_temporary_artifacts(fresh)},
       {"source_preserved", read_text(staged) == read_text(migrate_source)}}));
  return results;
}

nlohmann::json run_qualification() {
  nlohmann::json fixture_results = nlohmann::json::array();
  for (const auto &entry : manifest().at("fixtures")) {
    const std::filesystem::path workdir =
        std::filesystem::temp_directory_path() /
        ("avui-ac21-native-" + std::to_string(::getpid()) + "-" +
         entry.at("id").get<std::string>());
    std::filesystem::remove_all(workdir);
    std::filesystem::create_directories(workdir);
    const nlohmann::json actual = run_migrate_fixture(entry, workdir);
    const nlohmann::json &expected = entry.at("expected");
    fixture_results.push_back(
        {{"fixture", entry.at("id")},
         {"expected",
          {{"outcome", expected.at("outcome")},
           {"dialect", expected.contains("dialect")
                           ? nlohmann::json(expected.at("dialect"))
                           : nlohmann::json(nullptr)},
           {"exit", expected.at("outcome") == "migrate" ? 0 : 1}}},
         {"actual", actual},
         {"match", fixture_matches(expected, actual)}});
    std::filesystem::remove_all(workdir);
  }
  const std::filesystem::path workdir =
      std::filesystem::temp_directory_path() /
      ("avui-ac21-native-nc-" + std::to_string(::getpid()));
  std::filesystem::remove_all(workdir);
  std::filesystem::create_directories(workdir);
  const nlohmann::json no_clobber = run_no_clobber_cases(workdir);
  std::filesystem::remove_all(workdir);

  bool qualified = true;
  for (const auto &record : fixture_results) {
    qualified = qualified && record.at("match").get<bool>();
  }
  for (const auto &record : no_clobber) {
    qualified = qualified && record.at("match").get<bool>();
  }
  return {{"schema", "avui.ac21-migration-results/v1"},
          {"executor", "native"},
          {"corpus", "avui.migration-corpus.v1.json"},
          {"fixture_results", fixture_results},
          {"no_clobber_results", no_clobber},
          {"qualified", qualified}};
}

const std::filesystem::path &frozen_results_path() {
  static const std::filesystem::path path =
      std::filesystem::path(AVUI_SOURCE_DIR) / "tests" / "cli" /
      "avui.ac21-results-native.v1.json";
  return path;
}

} // namespace

TEST(MigrationQualificationNative, QualifiedResultsMatchFrozenDocument) {
  const nlohmann::json results = run_qualification();
  if (std::getenv("AVUI_M3_FREEZE_RESULTS") != nullptr) {
    std::filesystem::create_directories(frozen_results_path().parent_path());
    write_text(frozen_results_path(), results.dump(2) + "\n");
  }
  const nlohmann::json frozen = read_json(frozen_results_path());
  EXPECT_EQ(results, frozen) << "live native qualification diverged";
  EXPECT_TRUE(results.at("qualified").get<bool>());
}

TEST(MigrationQualificationNative, FrozenResultsCoverEveryCorpusFixture) {
  const nlohmann::json frozen = read_json(frozen_results_path());
  ASSERT_EQ(frozen.at("fixture_results").size(),
            manifest().at("fixtures").size());
  for (std::size_t index = 0; index < manifest().at("fixtures").size();
       ++index) {
    EXPECT_EQ(frozen.at("fixture_results").at(index).at("fixture"),
              manifest().at("fixtures").at(index).at("id"));
  }
  ASSERT_EQ(frozen.at("no_clobber_results").size(),
            manifest().at("no_clobber_cases").size());
  for (std::size_t index = 0; index < manifest().at("no_clobber_cases").size();
       ++index) {
    EXPECT_EQ(frozen.at("no_clobber_results").at(index).at("id"),
              manifest().at("no_clobber_cases").at(index).at("id"));
  }
}

} // namespace avui::cli

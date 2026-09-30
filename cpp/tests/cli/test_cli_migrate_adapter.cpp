// Native executor of the shared `config migrate` CLI command matrix
// (AVUI-CLI-005, AVUI-CFG-012, AC-21) — B02/M3.
//
// Runs every case of tests/cli/avui_cli_migrate_matrix_v1.json against
// the isolated adapter (avui::cli::dispatch_config_migrate_command),
// applying the same expectations as the Python executor
// (python/tests/test_cli_migrate_matrix.py): exit codes, machine JSON
// shapes, human text, destination file effects, no-clobber refusals,
// stdin routing, source immutability, and no leftover artifacts.
//
// The canonical document serialization of the native adapter is JSON
// (a YAML 1.2 subset), so published models are parsed with the JSON
// front end here; the matrix pins the model, not the serialization.
//
// Not CMake-registered (integration delta I02); manual focused link.
#include <avui/cli/migrate_command.hpp>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <system_error>
#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#ifdef _WIN32
int current_process_id() { return _getpid(); }
#else
int current_process_id() { return ::getpid(); }
#endif

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

namespace avui::cli {
namespace {

const nlohmann::json &migrate_matrix() {
  static const nlohmann::json document = [] {
    std::ifstream stream(std::filesystem::path(AVUI_SOURCE_DIR) / "tests" /
                         "cli" / "avui_cli_migrate_matrix_v1.json");
    if (!stream.is_open()) {
      throw std::runtime_error("cannot open avui_cli_migrate_matrix_v1.json");
    }
    nlohmann::json parsed = nlohmann::json::parse(stream);
    if (parsed.at("schema") != "avui.cli-migrate-matrix/v1") {
      throw std::runtime_error("unexpected migrate matrix schema");
    }
    return parsed;
  }();
  return document;
}

std::string read_text(const std::filesystem::path &path) {
  std::ifstream stream(path, std::ios::binary);
  if (!stream) {
    throw std::runtime_error("cannot read " + path.string());
  }
  return std::string((std::istreambuf_iterator<char>(stream)),
                     std::istreambuf_iterator<char>());
}

// Expand {placeholder} spellings the same way the Python executor does.
std::string expand(const std::string &spelling,
                   const std::map<std::string, std::string> &paths) {
  std::string expanded = spelling;
  for (const auto &entry : paths) {
    std::size_t position = expanded.find(entry.first);
    while (position != std::string::npos) {
      expanded.replace(position, entry.first.size(), entry.second);
      position = expanded.find(entry.first, position + entry.second.size());
    }
  }
  return expanded;
}

struct SurfacedOutput {
  int exit_code = 0;
  std::string stdout_text;
  std::string stderr_text;
};

// Mirror avui.cli_migration.surface_report exactly.
SurfacedOutput surface(const ConfigMigrateCommandReport &report,
                       bool json_format) {
  SurfacedOutput surfaced;
  surfaced.exit_code = report.exit_code;
  std::string &out =
      report.report_to_stderr ? surfaced.stderr_text : surfaced.stdout_text;
  if (!report.document_text.empty()) {
    surfaced.stdout_text += report.document_text;
  }
  if (json_format && report.machine.has_value()) {
    out += report.machine->dump(2) + "\n";
  } else if (!json_format) {
    out += report.human;
  }
  return surfaced;
}

bool has_format_json(const std::vector<std::string> &argv) {
  for (std::size_t index = 0; index + 1 < argv.size(); ++index) {
    if (argv[index] == "--format" && argv[index + 1] == "json") {
      return true;
    }
  }
  return false;
}

std::vector<std::string>
expand_argv(const nlohmann::json &case_value,
            const std::map<std::string, std::string> &paths) {
  std::vector<std::string> argv;
  for (const auto &spelling : case_value.at("argv")) {
    argv.push_back(expand(spelling.get<std::string>(), paths));
  }
  return argv;
}

// expectations ----------------------------------------------------------------

void expect_stdout_matches(const nlohmann::json &expected,
                           const std::string &produced, const std::string &id) {
  const std::string kind = expected.at("kind").get<std::string>();
  if (kind == "json") {
    nlohmann::json payload = nlohmann::json::parse(produced);
    EXPECT_EQ(payload.at("schema"), expected.at("schema")) << id;
    if (expected.contains("fields")) {
      for (auto iterator = expected.at("fields").begin();
           iterator != expected.at("fields").end(); ++iterator) {
        ASSERT_TRUE(payload.contains(iterator.key())) << id;
        EXPECT_EQ(payload.at(iterator.key()), iterator.value())
            << id << ": " << iterator.key();
      }
    }
    if (expected.contains("error")) {
      ASSERT_TRUE(payload.contains("error")) << id;
      const nlohmann::json &error = payload.at("error");
      EXPECT_EQ(error.at("code"), expected.at("error").at("code")) << id;
      if (expected.at("error").contains("reason")) {
        EXPECT_EQ(error.at("context").at("reason"),
                  expected.at("error").at("reason"))
            << id;
      }
    }
    if (expected.contains("actions_include")) {
      std::vector<std::string> codes;
      for (const auto &action : payload.at("actions")) {
        codes.push_back(action.at("code").get<std::string>());
      }
      for (const auto &needle : expected.at("actions_include")) {
        EXPECT_TRUE(std::find(codes.begin(), codes.end(),
                              needle.get<std::string>()) != codes.end())
            << id << ": missing " << needle.dump();
      }
    }
    if (expected.contains("actions_exclude")) {
      std::vector<std::string> codes;
      for (const auto &action : payload.at("actions")) {
        codes.push_back(action.at("code").get<std::string>());
      }
      for (const auto &needle : expected.at("actions_exclude")) {
        EXPECT_TRUE(std::find(codes.begin(), codes.end(),
                              needle.get<std::string>()) == codes.end())
            << id << ": forbidden " << needle.dump();
      }
    }
  } else if (kind == "document-model") {
    nlohmann::json model = nlohmann::json::parse(produced);
    EXPECT_TRUE(model.is_object()) << id;
    EXPECT_EQ(model.at("schema"), expected.at("schema")) << id;
  } else {
    for (const auto &needle : expected.at("contains")) {
      EXPECT_TRUE(produced.find(needle.get<std::string>()) != std::string::npos)
          << id << ": missing " << needle.dump();
    }
  }
}

void expect_files_match(const nlohmann::json &files,
                        const std::map<std::string, std::string> &paths,
                        const std::map<std::string, std::string> &before,
                        const std::string &id) {
  if (files.contains("created")) {
    for (const auto &entry : files.at("created")) {
      const std::string path =
          expand(entry.at("path").get<std::string>(), paths);
      std::error_code error;
      EXPECT_TRUE(std::filesystem::exists(path, error)) << id;
      if (entry.contains("schema")) {
        nlohmann::json model = nlohmann::json::parse(read_text(path));
        EXPECT_EQ(model.at("schema"), entry.at("schema")) << id;
      }
      if (entry.contains("not_equal_to")) {
        EXPECT_NE(read_text(path), entry.at("not_equal_to").get<std::string>())
            << id;
      }
    }
  }
  if (files.contains("absent")) {
    for (const auto &spelling : files.at("absent")) {
      std::error_code error;
      EXPECT_FALSE(std::filesystem::exists(
          expand(spelling.get<std::string>(), paths), error))
          << id;
    }
  }
  if (files.contains("unchanged")) {
    for (const auto &spelling : files.at("unchanged")) {
      const std::string path = expand(spelling.get<std::string>(), paths);
      const auto iterator = before.find(path);
      ASSERT_TRUE(iterator != before.end()) << id;
      EXPECT_EQ(read_text(path), iterator->second) << id;
    }
  }
}

} // namespace

TEST(MigrateCommandMatrix, EverySharedCaseMatchesBothExecutorExpectations) {
  const nlohmann::json &matrix = migrate_matrix();
  std::map<std::string, std::string> shared_paths;
  for (const auto &entry : matrix.at("fixtures").items()) {
    shared_paths.emplace("{" + entry.key() + "}", std::string());
  }
  for (const auto &spelling : matrix.at("derived_paths").items()) {
    shared_paths.emplace(spelling.key(), std::string());
  }
  shared_paths.emplace("{missing}", std::string());

  for (const auto &case_value : matrix.at("cases")) {
    const std::string id = case_value.at("id").get<std::string>();
    SCOPED_TRACE(id);
    std::filesystem::path directory =
        std::filesystem::temp_directory_path() /
        ("avui-migrate-matrix-" + std::to_string(current_process_id()) + "-" + id);
    std::filesystem::remove_all(directory);
    std::filesystem::create_directories(directory);

    std::map<std::string, std::string> paths = shared_paths;
    for (const auto &entry : matrix.at("fixtures").items()) {
      const std::filesystem::path target = directory / entry.key();
      std::ofstream stream(target, std::ios::binary);
      stream << entry.value().get<std::string>();
      paths["{" + entry.key() + "}"] = target.string();
    }
    for (const auto &spelling : matrix.at("derived_paths").items()) {
      paths[spelling.key()] =
          (directory / spelling.value().get<std::string>()).string();
    }
    paths["{missing}"] = (directory / "absent.yaml").string();

    for (const auto &spelling :
         case_value.value("precreate", nlohmann::json::array())) {
      std::ofstream stream(expand(spelling.get<std::string>(), paths),
                           std::ios::binary);
      stream << "keep me\n";
    }

    std::map<std::string, std::string> before;
    std::vector<std::string> watched;
    for (const auto &entry : matrix.at("fixtures").items()) {
      if (entry.key().rfind("preexisting.", 0) != 0) {
        watched.push_back(paths["{" + entry.key() + "}"]);
      }
    }
    for (const auto &group : {"created", "absent", "unchanged"}) {
      if (!case_value.contains("files") ||
          !case_value.at("files").contains(group)) {
        continue;
      }
      for (const auto &entry : case_value.at("files").at(group)) {
        watched.push_back(expand(entry.is_string()
                                     ? entry.get<std::string>()
                                     : entry.at("path").get<std::string>(),
                                 paths));
      }
    }
    for (const std::string &path : watched) {
      std::error_code error;
      if (std::filesystem::exists(path, error)) {
        before.emplace(path, read_text(path));
      }
    }

    const std::vector<std::string> argv = expand_argv(case_value, paths);
    const bool stdin_case = case_value.value("stdin", false);
    const std::string stdin_text =
        stdin_case ? matrix.at("stdin_content").get<std::string>() : "";
    const std::function<std::optional<std::string>()> read_stdin =
        [stdin_text]() -> std::optional<std::string> { return stdin_text; };

    const ConfigMigrateCommandReport report =
        dispatch_config_migrate_command(argv, read_stdin);
    const SurfacedOutput produced = surface(report, has_format_json(argv));

    EXPECT_EQ(produced.exit_code, case_value.at("exit").get<int>()) << id;
    const nlohmann::json &expected_stdout = case_value.at("stdout");
    expect_stdout_matches(expected_stdout, produced.stdout_text, id);
    const nlohmann::json &expected_stderr = case_value.at("stderr");
    if (expected_stderr == "empty") {
      EXPECT_EQ(produced.stderr_text, std::string()) << id;
    } else if (expected_stderr.is_object()) {
      for (const auto &needle : expected_stderr.at("contains")) {
        EXPECT_TRUE(produced.stderr_text.find(needle.get<std::string>()) !=
                    std::string::npos)
            << id;
      }
    }
    if (case_value.contains("files")) {
      expect_files_match(case_value.at("files"), paths, before, id);
    }
    // Source immutability: every fixture source must survive byte-for-byte.
    for (const auto &entry : matrix.at("fixtures").items()) {
      if (entry.key().rfind("preexisting.", 0) == 0) {
        continue;
      }
      const std::string path = paths["{" + entry.key() + "}"];
      const auto iterator = before.find(path);
      if (iterator != before.end()) {
        EXPECT_EQ(read_text(path), iterator->second)
            << id << ": fixture " << entry.key() << " mutated";
      }
    }
    // No temporary artifacts beside any destination.
    for (const auto &entry : std::filesystem::directory_iterator(directory)) {
      const std::string name = entry.path().filename().string();
      EXPECT_FALSE(name.rfind(".", 0) == 0 &&
                   name.rfind(".tmp") == name.size() - 4)
          << id << ": leftover artifact " << name;
    }
    std::filesystem::remove_all(directory);
  }
}

TEST(MigrateCommandMatrix, MatrixCoversNoClobberAndStdinRules) {
  const nlohmann::json &matrix = migrate_matrix();
  std::vector<std::string> ids;
  for (const auto &case_value : matrix.at("cases")) {
    ids.push_back(case_value.at("id").get<std::string>());
  }
  const auto contains = [&ids](const std::string &needle) {
    return std::find(ids.begin(), ids.end(), needle) != ids.end();
  };
  EXPECT_TRUE(contains("migrate-no-clobber-default-destination"));
  EXPECT_TRUE(contains("migrate-refuses-out-equals-input"));
  EXPECT_TRUE(
      contains("migrate-stdin-writes-document-to-stdout-and-report-to-stderr"));
  EXPECT_TRUE(contains("migrate-dry-run-publishes-nothing"));
  EXPECT_TRUE(
      contains("migrate-system-monitor-quarantines-shell-and-converts-safe"));
}

TEST(MigrateCommandAdapter, UnreadableSourceIsUsageFault) {
  ConfigMigrateCommandOptions options;
  options.config = "/avui-migrate-adapter-certainly-absent.yaml";
  options.target = "v1";
  const ConfigMigrateCommandReport report = run_config_migrate_command(options);
  EXPECT_EQ(report.exit_code, 2);
}

TEST(MigrateCommandAdapter, InvalidUtf8SourceIsContentFailure) {
  const std::filesystem::path source =
      std::filesystem::temp_directory_path() /
      ("avui-migrate-adapter-bad-" + std::to_string(current_process_id()) + ".yaml");
  {
    std::ofstream stream(source, std::ios::binary);
    stream
        << "components:\n  - {class: LabelComponent, id: t, text: \xff\xfe}\n";
  }
  ConfigMigrateCommandOptions options;
  options.config = source.string();
  options.target = "v1";
  const ConfigMigrateCommandReport report = run_config_migrate_command(options);
  EXPECT_EQ(report.exit_code, 1);
  std::error_code ignored;
  std::filesystem::remove(source, ignored);
}

TEST(MigrateCommandAdapter, ParseAcceptsCommandWordsAndRejectsUnknownOption) {
  const ConfigMigrateCommandParse accepted =
      parse_config_migrate_command({"legacy.yaml", "--to", "v1"});
  EXPECT_TRUE(accepted.ok);
  EXPECT_EQ(accepted.options.config, "legacy.yaml");
  const ConfigMigrateCommandParse rejected =
      parse_config_migrate_command({"legacy.yaml", "--to", "v1", "--wat"});
  EXPECT_FALSE(rejected.ok);
  EXPECT_EQ(rejected.diagnostic, "unknown option '--wat'");
  const ConfigMigrateCommandReport dispatched = dispatch_config_migrate_command(
      {"config", "migrate", "legacy.yaml", "--to", "v1"});
  EXPECT_EQ(dispatched.exit_code,
            2); // unreadable input; parse itself succeeded
}

} // namespace avui::cli

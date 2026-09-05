// Shared C1/C2 CLI command matrix executor (native side).
//
// Runs every case of tests/cli/avui_cli_matrix_v1.json against the stable
// dispatcher entry `avui::cli::dispatch` (B01/C1) with the interactive
// runner hook installed exactly as the integrated executable wires it.
// The Python executor of the same matrix lives at
// python/tests/test_cli_matrix.py. This file is not yet registered in the
// central test manifest; link it per the B01/C2 report instructions.

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include "cli.hpp"

#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <utility>
#include <vector>
#ifndef _WIN32
#include <unistd.h>
#endif

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "."
#endif

int avui_runner_entry(int argc, char **argv);

namespace {

const nlohmann::json &matrix() {
  static const nlohmann::json document = [] {
    std::ifstream stream(std::filesystem::path(AVUI_SOURCE_DIR) / "tests" /
                         "cli" / "avui_cli_matrix_v1.json");
    if (!stream.is_open()) {
      throw std::runtime_error("cannot open avui_cli_matrix_v1.json");
    }
    nlohmann::json parsed = nlohmann::json::parse(stream);
    if (parsed.at("schema") != "avui.cli-matrix/v1") {
      throw std::runtime_error("unexpected matrix schema");
    }
    return parsed;
  }();
  return document;
}

std::vector<std::string> expand_arguments(const nlohmann::json &arguments,
                                          const std::string &config,
                                          const std::string &logfile,
                                          const std::string &missing_dir,
                                          const std::string &world_writable) {
  const std::vector<std::pair<std::string, std::string>> fixtures = {
      {"{config}", config},
      {"{logfile}", logfile},
      {"{missing-dir}", missing_dir},
      {"{world-writable}", world_writable},
  };
  std::vector<std::string> expanded;
  for (const auto &argument : arguments) {
    std::string spelling = argument.get<std::string>();
    for (const auto &fixture : fixtures) {
      const std::size_t position = spelling.find(fixture.first);
      if (position != std::string::npos) {
        spelling.replace(position, fixture.first.size(), fixture.second);
      }
    }
    expanded.push_back(std::move(spelling));
  }
  return expanded;
}

} // namespace

TEST(CliMatrix, EverySharedCaseAgreesWithThePythonExecutor) {
  avui::cli::install_runner_entry(&avui_runner_entry);

  const nlohmann::json &document = matrix();
  std::vector<std::string> failures;

  const std::filesystem::path base =
      std::filesystem::temp_directory_path() /
      ("avui-cli-matrix-" + std::to_string(static_cast<long>(::getpid())));
  std::filesystem::create_directories(base);
  std::string world_writable;
#ifndef _WIN32
  const std::filesystem::path world_writable_path = base / "world-writable";
  std::filesystem::create_directories(world_writable_path);
  std::filesystem::permissions(world_writable_path,
                               std::filesystem::perms::owner_all |
                                   std::filesystem::perms::group_all |
                                   std::filesystem::perms::others_all);
  world_writable = world_writable_path.string();
#endif
  const std::string logfile = (base / "avui.log").string();
  const std::string missing_dir = (base / "missing-dir").string();

  for (const auto &entry : document.at("cases")) {
    const std::string id = entry.at("id").get<std::string>();
    if (entry.value("platform", "") == std::string("posix") &&
        world_writable.empty()) {
      continue;
    }
    const std::filesystem::path config = base / "app.yaml";
    if (entry.contains("document")) {
      const std::string source =
          document.at("documents")
              .at(entry.at("document").get<std::string>())
              .get<std::string>();
      std::ofstream stream(config, std::ios::binary | std::ios::trunc);
      stream << source;
      std::error_code restricted;
      std::filesystem::permissions(config,
                                   std::filesystem::perms::owner_read |
                                       std::filesystem::perms::owner_write,
                                   restricted);
    }
    const std::vector<std::string> arguments =
        expand_arguments(entry.at("argv"), config.string(), logfile,
                         missing_dir, world_writable);

    std::string program = "avui";
    std::vector<std::string> storage;
    storage.push_back(program);
    for (const std::string &argument : arguments) {
      storage.push_back(argument);
    }
    std::vector<char *> argv;
    for (std::string &item : storage) {
      argv.push_back(item.data());
    }

    std::ostringstream stdout_buffer;
    std::ostringstream stderr_buffer;
    std::streambuf *previous_stdout = std::cout.rdbuf(stdout_buffer.rdbuf());
    std::streambuf *previous_stderr = std::cerr.rdbuf(stderr_buffer.rdbuf());
    int exit_code = 0;
    try {
      exit_code =
          avui::cli::dispatch(static_cast<int>(argv.size()), argv.data());
    } catch (const std::exception &error) {
      std::cerr << "dispatch threw: " << error.what() << '\n';
      exit_code = -1;
    }
    std::cout.rdbuf(previous_stdout);
    std::cerr.rdbuf(previous_stderr);
    std::cout.flush();
    std::cerr.flush();
    const std::string captured_stdout = stdout_buffer.str();
    const std::string captured_stderr = stderr_buffer.str();

    const int expected_exit = entry.at("exit").get<int>();
    if (exit_code != expected_exit) {
      failures.push_back(id + ": exit " + std::to_string(exit_code) +
                         " != " + std::to_string(expected_exit) + " stderr='" +
                         captured_stderr + "'");
      continue;
    }

    const nlohmann::json &expected_stdout =
        entry.contains("stdout") ? entry.at("stdout") : nlohmann::json("empty");
    if (expected_stdout == "empty" && !captured_stdout.empty()) {
      failures.push_back(id + ": stdout not empty: '" + captured_stdout + "'");
      continue;
    }
    if (expected_stdout.is_object()) {
      if (captured_stdout.empty()) {
        failures.push_back(id + ": stdout empty");
        continue;
      }
      if (expected_stdout.value("kind", "text") == "json") {
        const nlohmann::json parsed =
            nlohmann::json::parse(captured_stdout, nullptr, false, true);
        if (parsed.is_discarded()) {
          failures.push_back(id + ": stdout is not JSON: '" + captured_stdout +
                             "'");
          continue;
        }
        if (expected_stdout.contains("schema") &&
            parsed.at("schema") != expected_stdout.at("schema")) {
          failures.push_back(id + ": unexpected stdout schema");
          continue;
        }
        if (expected_stdout.contains("ok") &&
            parsed.at("ok").get<bool>() !=
                expected_stdout.at("ok").get<bool>()) {
          failures.push_back(id + ": unexpected stdout ok flag");
          continue;
        }
      }
      if (expected_stdout.contains("contains")) {
        for (const auto &fragment : expected_stdout.at("contains")) {
          if (captured_stdout.find(fragment.get<std::string>()) ==
              std::string::npos) {
            failures.push_back(id + ": stdout missing '" +
                               fragment.get<std::string>() + "'");
          }
        }
      }
    }

    const nlohmann::json &expected_stderr =
        entry.contains("stderr") ? entry.at("stderr") : nlohmann::json("empty");
    if (expected_stderr == "any") {
      // Both runtimes satisfy the exit and stdout contract; stderr is
      // not comparable for this row (recorded in the B01/C2 report).
    } else if (expected_stderr == "empty" && !captured_stderr.empty()) {
      failures.push_back(id + ": stderr not empty: '" + captured_stderr + "'");
      continue;
    }
    if (expected_stderr == "nonempty" && captured_stderr.empty()) {
      failures.push_back(id + ": stderr empty");
      continue;
    }
    if (expected_stderr.is_object()) {
      for (const auto &fragment : expected_stderr.at("contains")) {
        if (captured_stderr.find(fragment.get<std::string>()) ==
            std::string::npos) {
          failures.push_back(id + ": stderr missing '" +
                             fragment.get<std::string>() + "'");
        }
      }
    }

    if (entry.value("logfile", "") == std::string("created") &&
        !std::filesystem::exists(logfile)) {
      failures.push_back(id + ": log file was not created");
    }
  }

  std::error_code cleanup;
  std::filesystem::remove_all(base, cleanup);
  if (!failures.empty()) {
    for (const std::string &failure : failures) {
      ADD_FAILURE() << failure;
    }
  }
}

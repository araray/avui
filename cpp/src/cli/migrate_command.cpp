// CLI command adapter for `config migrate` — see migrate_command.hpp for
// the contract (AVUI-CLI-005, AVUI-CFG-012, AC-21). The option model and
// the observable behavior are shared with the Python adapter
// (python/avui/cli_migration.py) through
// tests/cli/avui_cli_migrate_matrix_v1.json; the central dispatcher
// registration is the I02 integration delta.
#include <avui/cli/migrate_command.hpp>

#include <avui/config/migration.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <system_error>

#ifdef _WIN32
#include <avui/portable/windows.hpp>
#else
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace avui::cli {
namespace {

constexpr int kExitSuccess = 0;
constexpr int kExitContentFailure = 1;
constexpr int kExitUsageFailure = 2;

const char *kUsage =
    "usage: avui config migrate <config> --to <version> [--out PATH] "
    "[--dry-run] [--report PATH] [--force] [--format text|json]";

nlohmann::json cli_usage_record(const std::string &message) {
  return {{"code", "cli.usage"},
          {"message", message},
          {"context", nlohmann::json::object()},
          {"remediation", kUsage}};
}

nlohmann::json refusal_record(const std::string &message,
                              const std::string &reason,
                              const std::string &destination,
                              const std::string &remediation) {
  return {{"code", "config.migration_failed"},
          {"message", message},
          {"context", {{"reason", reason}, {"destination", destination}}},
          {"remediation", remediation}};
}

nlohmann::json validation_failure_record() {
  return {{"code", "config.migration_failed"},
          {"message", "migrated output failed current v1 validation"},
          {"context", nlohmann::json::object()},
          {"remediation",
           "Review the reported diagnostics; the destination was not "
           "modified."}};
}

nlohmann::json error_payload(const std::string &source,
                             const std::string &target, nlohmann::json error) {
  return {{"schema", std::string(config::kMigrationReportSchema)},
          {"ok", false},
          {"source", source},
          {"target", target},
          {"error", std::move(error)}};
}

bool same_path(const std::filesystem::path &left,
               const std::filesystem::path &right) {
  std::error_code error;
  const std::filesystem::path resolved_left =
      std::filesystem::weakly_canonical(left, error);
  const std::filesystem::path resolved_right =
      std::filesystem::weakly_canonical(right, error);
  if (!error && !resolved_left.empty() && !resolved_right.empty()) {
    return resolved_left == resolved_right;
  }
  return left == right;
}

// Bounded UTF-8 acceptance identical to the Python front end: the file
// bytes must decode as UTF-8 before the YAML front end sees them.
bool utf8_valid(const std::string &bytes) {
  std::size_t index = 0;
  while (index < bytes.size()) {
    const unsigned char lead = static_cast<unsigned char>(bytes[index]);
    std::size_t continuation = 0;
    if (lead < 0x80) {
      ++index;
      continue;
    }
    if (lead >= 0xC2 && lead <= 0xDF) {
      continuation = 1;
    } else if (lead >= 0xE0 && lead <= 0xEF) {
      continuation = 2;
    } else if (lead >= 0xF0 && lead <= 0xF4) {
      continuation = 3;
    } else {
      return false;
    }
    if (index + continuation >= bytes.size()) {
      return false;
    }
    for (std::size_t offset = 1; offset <= continuation; ++offset) {
      const unsigned char next =
          static_cast<unsigned char>(bytes[index + offset]);
      if (next < 0x80 || next > 0xBF) {
        return false;
      }
    }
    index += continuation + 1;
  }
  return true;
}

std::optional<std::string> default_read_stdin() {
  std::ostringstream buffer;
  buffer << std::cin.rdbuf();
  return buffer.str();
}

std::string human_report(const nlohmann::json &payload) {
  std::string lines;
  lines += "migrated: " + payload.at("source").get<std::string>() + " -> ";
  if (payload.contains("output") && payload.at("output").is_string()) {
    lines += payload.at("output").get<std::string>();
  } else {
    lines += "-";
  }
  lines += "\n";
  lines += "dialect: " + payload.at("dialect").get<std::string>() + "\n";
  lines += "target: " + payload.at("target").get<std::string>() + "\n";
  lines += "validation: valid\n";
  const nlohmann::json &summary = payload.at("summary");
  lines += "actions: " + summary.at("automatic").dump() + " automatic, " +
           summary.at("manual").dump() + " manual\n";
  for (const nlohmann::json &action : payload.at("actions")) {
    if (!action.at("manual").get<bool>()) {
      continue;
    }
    lines += "manual [" + action.at("confidence").get<std::string>() + "] ";
    const std::string path = action.at("object_path").get<std::string>();
    lines += path.empty() ? "/" : path;
    lines += ": " + action.at("message").get<std::string>() + "\n";
  }
  return lines;
}

std::string canonical_text(const nlohmann::json &value) {
  // The stable serialization shared with the Python adapter and the
  // frozen corpus artifacts: 2-space indent, sorted keys, raw UTF-8,
  // trailing newline.
  return value.dump(2) + "\n";
}

void atomic_write_new(const std::filesystem::path &path,
                      const std::string &contents) {
  const std::filesystem::path parent = path.parent_path();
  if (!parent.empty()) {
    std::filesystem::create_directories(parent);
  }
  static std::atomic<unsigned long long> sequence{0};
#ifdef _WIN32
  // Same contract as the POSIX branch: exclusive create, write, sync, and
  // no-replace publication through a hard link (an existing report is
  // never overwritten).
  const std::filesystem::path temporary =
      parent / ("." + path.filename().string() + "." +
                std::to_string(GetCurrentProcessId()) + "-" +
                std::to_string(sequence.fetch_add(1)) + ".tmp");
  HANDLE handle = INVALID_HANDLE_VALUE;
  for (std::size_t attempt = 0; attempt < 128; ++attempt) {
    handle = CreateFileA(temporary.string().c_str(), GENERIC_WRITE, 0,
                         nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (handle != INVALID_HANDLE_VALUE) {
      break;
    }
    if (GetLastError() != ERROR_FILE_EXISTS) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot create migration report temporary file");
    }
    handle = INVALID_HANDLE_VALUE;
  }
  if (handle == INVALID_HANDLE_VALUE) {
    throw std::runtime_error(
        "cannot allocate a unique migration report temporary file");
  }
  try {
    std::size_t offset = 0;
    while (offset < contents.size()) {
      const DWORD chunk = static_cast<DWORD>(std::min<std::size_t>(
          contents.size() - offset,
          std::numeric_limits<DWORD>::max()));
      DWORD written = 0;
      if (!WriteFile(handle, contents.data() + offset, chunk, &written,
                     nullptr) ||
          written == 0) {
        throw std::system_error(static_cast<int>(GetLastError()),
                                std::system_category(),
                                "cannot write migration report temporary file");
      }
      offset += written;
    }
    if (!FlushFileBuffers(handle)) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot sync migration report temporary file");
    }
    if (!CloseHandle(handle)) {
      handle = INVALID_HANDLE_VALUE;
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot close migration report temporary file");
    }
    handle = INVALID_HANDLE_VALUE;
    if (!CreateHardLinkA(path.string().c_str(), temporary.string().c_str(),
                         nullptr)) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot publish migration report");
    }
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
  } catch (...) {
    if (handle != INVALID_HANDLE_VALUE) {
      CloseHandle(handle);
    }
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw;
  }
#else
  const std::string unique =
      std::to_string(::getpid()) + "-" + std::to_string(sequence.fetch_add(1));
  const std::filesystem::path temporary =
      parent / ("." + path.filename().string() + "." + unique + ".tmp");
  try {
    const int descriptor =
        ::open(temporary.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC,
               static_cast<mode_t>(0600));
    if (descriptor < 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot create migration report temporary file");
    }
    std::size_t offset = 0;
    while (offset < contents.size()) {
      const ssize_t count = ::write(descriptor, contents.data() + offset,
                                    contents.size() - offset);
      if (count < 0 && errno == EINTR) {
        continue;
      }
      if (count <= 0) {
        const int saved = count < 0 ? errno : EIO;
        (void)::close(descriptor);
        throw std::system_error(saved, std::generic_category(),
                                "cannot write migration report temporary file");
      }
      offset += static_cast<std::size_t>(count);
    }
    const int sync_result = ::fsync(descriptor);
    const int sync_error = errno;
    const int close_result = ::close(descriptor);
    if (sync_result != 0 || close_result != 0) {
      throw std::system_error(sync_result != 0 ? sync_error : errno,
                              std::generic_category(),
                              "cannot sync migration report temporary file");
    }
    // No-replace publication: never overwrite an existing report.
    std::error_code link_error;
    std::filesystem::create_hard_link(temporary, path, link_error);
    if (link_error) {
      throw std::system_error(link_error);
    }
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
  } catch (...) {
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw;
  }
#endif
}

// Failure of the inert v1 validation pipeline: the destination was never
// touched, and the exit is a content failure (1).
config::ConfigMigrationError validation_failed() {
  return config::ConfigMigrationError(
      "migrated output failed current v1 validation", "config.migration_failed",
      nlohmann::json::object(),
      "Review the reported diagnostics; the destination was not modified.");
}

// Validate a migrated document through the ordinary inert pipeline
// (strict unknown keys, inspect-only trust, shell disabled) and return
// its canonical normalized model.
nlohmann::json validate_migrated_document(const nlohmann::json &migrated,
                                          const std::string &staging_name) {
  const std::string staged_text = config::migration_canonical_text(migrated);
  auto fail = [](const config::SourceResult &stage) {
    (void)stage;
    throw validation_failed();
  };
  config::SourceResult parsed =
      config::parse_data_source(staged_text, staging_name);
  if (!parsed.document.has_value() || parsed.has_errors()) {
    fail(parsed);
  }
  config::SourceDocument document = std::move(*parsed.document);
  parsed.document.reset();
  auto run_stage = [&fail](config::SourceResult stage,
                           config::SourceDocument &current) {
    if (!stage.document.has_value() || stage.has_errors()) {
      fail(stage);
    }
    current = std::move(*stage.document);
  };
  config::StructuralValidationOptions structural_options;
  structural_options.strict_unknown_keys = true;
  config::SourceResult stage =
      config::validate_app_structure(std::move(document), structural_options);
  config::SourceDocument current;
  run_stage(std::move(stage), current);
  run_stage(config::validate_app_registry(std::move(current)), current);
  run_stage(config::validate_app_references(std::move(current)), current);
  config::SemanticValidationOptions semantic_options;
  semantic_options.strict = false;
  run_stage(
      config::validate_app_semantics(std::move(current), semantic_options),
      current);
  config::SecurityValidationOptions security_options;
  security_options.trust = config::TrustStance::InspectOnly;
  security_options.no_shell = true;
  run_stage(config::validate_app_security(std::move(current), security_options),
            current);
  config::ConstructionPlanOptions construction_options;
  construction_options.strict_unknown_keys = true;
  config::ConstructionResult construction = config::build_app_construction_plan(
      std::move(current), construction_options);
  if (!construction.plan.has_value() || construction.has_errors()) {
    fail(construction.source);
  }
  return config::normalize_app_document(construction);
}

// Load the legacy source exactly like the Python adapter: file read
// failures are exit 2, decoding and content failures are exit 1.
bool load_legacy_source(
    const ConfigMigrateCommandOptions &options,
    const std::function<std::optional<std::string>()> &read_stdin,
    config::SourceResult &loaded, std::string &source_label, int &exit_code,
    std::string &human) {
  std::string text;
  if (options.config == "-") {
    source_label = "<stdin>";
    std::optional<std::string> supplied =
        read_stdin ? read_stdin() : default_read_stdin();
    if (!supplied.has_value()) {
      exit_code = kExitUsageFailure;
      human = "config migrate: cannot read standard input\n";
      return false;
    }
    text = *supplied;
  } else {
    source_label = options.config;
    std::ifstream stream(options.config, std::ios::binary);
    if (!stream) {
      exit_code = kExitUsageFailure;
      human =
          "config migrate: cannot open source for reading: " + options.config +
          "\n";
      return false;
    }
    const std::string bytes((std::istreambuf_iterator<char>(stream)),
                            std::istreambuf_iterator<char>());
    if (!utf8_valid(bytes)) {
      exit_code = kExitContentFailure;
      human =
          "config migrate: source is not valid UTF-8: " + options.config + "\n";
      return false;
    }
    text = bytes;
  }
  loaded = config::parse_data_source(text, source_label);
  if (!loaded.document.has_value() || loaded.has_errors()) {
    std::string lines;
    for (const config::Diagnostic &diagnostic : loaded.diagnostics) {
      if (!lines.empty()) {
        lines += "\n";
      }
      lines += diagnostic.location.file + ":" +
               std::to_string(diagnostic.location.line) + ":" +
               std::to_string(diagnostic.location.column) + ": " +
               std::string(config::to_string(diagnostic.severity)) + " " +
               diagnostic.code + ": " + diagnostic.message;
    }
    lines += "\n";
    exit_code =
        loaded.environment_error ? kExitUsageFailure : kExitContentFailure;
    human = lines;
    return false;
  }
  return true;
}

} // namespace

ConfigMigrateCommandParse
parse_config_migrate_command(const std::vector<std::string> &argv) {
  ConfigMigrateCommandParse parse;
  ConfigMigrateCommandOptions options;
  std::vector<std::string> positionals;
  for (std::size_t index = 0; index < argv.size(); ++index) {
    const std::string &argument = argv[index];
    if (argument == "--to") {
      if (index + 1 >= argv.size()) {
        parse.diagnostic = "--to requires a target version";
        return parse;
      }
      options.target = argv[++index];
    } else if (argument == "--out") {
      if (index + 1 >= argv.size()) {
        parse.diagnostic = "--out requires a destination path";
        return parse;
      }
      options.out = argv[++index];
    } else if (argument == "--report") {
      if (index + 1 >= argv.size()) {
        parse.diagnostic = "--report requires a report path";
        return parse;
      }
      options.report = argv[++index];
    } else if (argument == "--format") {
      if (index + 1 >= argv.size()) {
        parse.diagnostic = "--format requires text or json";
        return parse;
      }
      const std::string spelling = argv[++index];
      if (spelling == "json") {
        options.json_format = true;
      } else if (spelling == "text") {
        options.json_format = false;
      } else {
        parse.diagnostic = "--format accepts exactly text or json";
        return parse;
      }
    } else if (argument == "--dry-run") {
      options.dry_run = true;
    } else if (argument == "--force") {
      options.force = true;
    } else if (!argument.empty() && argument[0] == '-' && argument != "-") {
      parse.diagnostic = "unknown option '" + argument + "'";
      return parse;
    } else {
      positionals.push_back(argument);
    }
  }
  if (positionals.empty()) {
    parse.diagnostic = "config migrate requires a configuration path";
    return parse;
  }
  if (positionals.size() > 1) {
    parse.diagnostic = "unexpected extra argument '" + positionals[1] + "'";
    return parse;
  }
  if (options.target.empty()) {
    parse.diagnostic = "--to is required";
    return parse;
  }
  options.config = positionals[0];
  parse.ok = true;
  parse.options = std::move(options);
  return parse;
}

ConfigMigrateCommandReport run_config_migrate_command(
    const ConfigMigrateCommandOptions &options,
    const std::function<std::optional<std::string>()> &read_stdin) {
  ConfigMigrateCommandReport report;
  const bool from_stdin = options.config == "-";
  if (from_stdin && options.out.has_value() && *options.out == "-") {
    report.exit_code = kExitUsageFailure;
    report.machine = error_payload(
        options.config, options.target,
        cli_usage_record("--out - is refused; choose a real destination path"));
    report.human = "--out - is refused; choose a real destination path\n" +
                   std::string(kUsage) + "\n";
    return report;
  }

  const std::filesystem::path source_path(options.config);
  std::optional<std::filesystem::path> destination;
  if (options.out.has_value()) {
    destination = std::filesystem::path(*options.out);
  } else if (!from_stdin) {
    destination = config::migration_default_destination(source_path);
  }
  if (!from_stdin) {
    if (destination.has_value() && same_path(*destination, source_path)) {
      report.exit_code = kExitUsageFailure;
      report.machine = error_payload(
          options.config, options.target,
          refusal_record("config migrate refuses to overwrite its input",
                         "output-equals-input", destination->string(),
                         "Choose a destination path that differs from the "
                         "input."));
      report.human = "config migrate refuses to overwrite its input\n";
      return report;
    }
    if (options.report.has_value() &&
        same_path(std::filesystem::path(*options.report), source_path)) {
      report.exit_code = kExitUsageFailure;
      report.machine = error_payload(
          options.config, options.target,
          refusal_record("config migrate refuses to overwrite its input",
                         "output-equals-input", *options.report,
                         "Choose a destination path that differs from the "
                         "input."));
      report.human = "config migrate refuses to overwrite its input\n";
      return report;
    }
    if (options.report.has_value()) {
      const std::filesystem::path report_path(*options.report);
      std::error_code exists_error;
      const bool report_exists =
          std::filesystem::exists(report_path, exists_error) && !exists_error;
      if (report_exists && !options.force) {
        report.exit_code = kExitUsageFailure;
        const std::string message =
            "config migrate refuses to overwrite existing report: " +
            report_path.string();
        report.machine = error_payload(
            options.config, options.target,
            refusal_record(message, "report-exists", report_path.string(),
                           "Choose a fresh report path."));
        report.human = message + "\n";
        return report;
      }
    }
  }

  config::SourceResult loaded;
  std::string source_label;
  int load_exit = kExitSuccess;
  std::string load_human;
  if (!load_legacy_source(options, read_stdin, loaded, source_label, load_exit,
                          load_human)) {
    report.exit_code = load_exit;
    report.human = load_human;
    return report;
  }

  // Pure transformation: never mutates the input, never executes
  // document content.
  config::MigrationResult migrated;
  try {
    migrated = config::migrate_legacy_document(loaded.document->value,
                                               source_label, options.target);
  } catch (const config::ConfigMigrationError &error) {
    report.exit_code = kExitContentFailure;
    report.machine = error_payload(source_label, options.target,
                                   {{"code", error.code()},
                                    {"message", std::string(error.what())},
                                    {"context", error.context()},
                                    {"remediation", error.remediation()}});
    report.human = "config migrate: " + std::string(error.what()) +
                   "\n  remediation: " + error.remediation() + "\n";
    return report;
  }

  const bool destination_is_stdout = !destination.has_value();
  std::optional<nlohmann::json> normalized_document;
  try {
    if (destination_is_stdout) {
      // Stdin input without --out: run the full inert pipeline and
      // surface the canonical document on stdout. No file is touched.
      normalized_document =
          validate_migrated_document(migrated.document, source_label);
    } else if (options.dry_run) {
      // Dry run: validate everything, publish nothing.
      (void)validate_migrated_document(migrated.document, source_label);
    } else {
      // No-clobber publication: the destination must be fresh unless
      // --force relaxes it; the input file is never written.
      std::error_code exists_error;
      const bool exists =
          std::filesystem::exists(*destination, exists_error) && !exists_error;
      if (exists && !options.force) {
        report.exit_code = kExitUsageFailure;
        const std::string message =
            "config migrate refuses to overwrite existing output: " +
            destination->string();
        report.machine = error_payload(
            options.config, options.target,
            refusal_record(message, "output-exists", destination->string(),
                           "Choose a fresh destination path."));
        report.human = message + "\n";
        return report;
      }
      if (exists) {
        std::filesystem::remove(*destination);
      }
      (void)config::publish_migrated_document(source_path, migrated.document,
                                              migrated.report, *destination);
    }
  } catch (const config::ConfigMigrationError &) {
    report.exit_code = kExitContentFailure;
    report.machine = error_payload(options.config, options.target,
                                   validation_failure_record());
    report.human =
        "config migrate: migrated output failed current v1 validation\n";
    return report;
  } catch (const std::system_error &error) {
    report.exit_code = kExitUsageFailure;
    report.human = "config migrate: cannot write migrated configuration: " +
                   std::string(error.what()) + "\n";
    return report;
  }

  nlohmann::json payload = migrated.report.to_json();
  if (destination.has_value() && !options.dry_run) {
    payload["output"] = destination->string();
  }
  payload["ok"] = true;
  payload["validation"] = {{"schema", migrated.document.at("schema")},
                           {"ok", true}};
  if (options.dry_run) {
    payload["dry_run"] = true;
  }

  const bool report_to_stderr = destination_is_stdout && !options.report;
  if (options.report.has_value()) {
    const std::filesystem::path report_path(*options.report);
    std::error_code exists_error;
    const bool report_exists =
        std::filesystem::exists(report_path, exists_error) && !exists_error;
    if (report_exists && options.force) {
      std::filesystem::remove(report_path);
    }
    try {
      atomic_write_new(report_path, canonical_text(payload));
    } catch (const std::system_error &error) {
      report.exit_code = kExitUsageFailure;
      report.human = "config migrate: cannot write migration report: " +
                     std::string(error.what()) + "\n";
      return report;
    }
  }

  report.exit_code = kExitSuccess;
  report.machine = std::move(payload);
  report.human = human_report(*report.machine);
  if (destination_is_stdout && normalized_document.has_value()) {
    // The canonical JSON text is the native document serialization
    // (JSON is a YAML 1.2 subset; the Python adapter emits canonical
    // YAML on this path — see the adapter header).
    report.document_text = canonical_text(*normalized_document);
  }
  report.report_to_stderr = report_to_stderr;
  return report;
}

ConfigMigrateCommandReport dispatch_config_migrate_command(
    const std::vector<std::string> &argv,
    const std::function<std::optional<std::string>()> &read_stdin) {
  std::vector<std::string> arguments = argv;
  while (!arguments.empty() &&
         (arguments.front() == "config" || arguments.front() == "migrate")) {
    arguments.erase(arguments.begin());
  }
  const ConfigMigrateCommandParse parse =
      parse_config_migrate_command(arguments);
  if (!parse.ok) {
    ConfigMigrateCommandReport report;
    report.exit_code = kExitUsageFailure;
    report.machine = error_payload("", "", cli_usage_record(parse.diagnostic));
    report.human = parse.diagnostic + "\n" + kUsage + "\n";
    return report;
  }
  return run_config_migrate_command(parse.options, read_stdin);
}

} // namespace avui::cli

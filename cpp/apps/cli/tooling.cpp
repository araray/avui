// Native CLI tooling commands that never execute document content:
// validate/check, version, schema, and doctor (AVUI-CLI-002/007/011/013,
// AVUI-CFG-028). Every config-reading path runs the complete Table 8.8
// pipeline off-terminal through the canonical loader; nothing here starts a
// provider, imports a plugin, or acquires a terminal.
#include <algorithm>
#include <cstddef>
#include <ostream>
#include <set>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

#ifndef _WIN32
#include <sys/stat.h>
#include <unistd.h>
#endif

#include <nlohmann/json.hpp>

#include <avui/config/schema.hpp>
#include <avui/config/validation.hpp>
#include <avui/control/capability_profile.hpp>
#include <avui/i18n/format.hpp>
#include <avui/text/sanitize.hpp>

#include "../avui_doctor.hpp"
#include <iostream>

#include "cli_l10n.hpp"
#include "tooling.hpp"

namespace avui::cli {

using i18n::Argument;
using i18n::MessageArguments;
using l10n::translate;

namespace {

using config::ConstructionResult;
using config::Diagnostic;

constexpr std::string_view kValidationSchema = "avui.validation/v1";
constexpr std::string_view kVersionSchema = "avui.version/v1";
constexpr std::string_view kToolName = "avui";
// ADR-0005 (D-35): artifact versions stay literal 0.0.0 until release
// qualification.
constexpr std::string_view kToolVersion = "0.0.0";

} // namespace

OutputFormat parse_format(std::string_view value) {
  if (value == "text") {
    return OutputFormat::Text;
  }
  if (value == "json") {
    return OutputFormat::Json;
  }
  throw UsageError(translate("cli.format.invalid"));
}

LogLevel parse_log_level(std::string_view value) {
  if (value == "debug") {
    return LogLevel::Debug;
  }
  if (value == "info") {
    return LogLevel::Info;
  }
  if (value == "warning") {
    return LogLevel::Warning;
  }
  if (value == "error") {
    return LogLevel::Error;
  }
  throw UsageError(translate("cli.log_level.invalid"));
}

std::string_view to_string(LogLevel level) noexcept {
  switch (level) {
  case LogLevel::Debug:
    return "debug";
  case LogLevel::Info:
    return "info";
  case LogLevel::Warning:
    return "warning";
  case LogLevel::Error:
    return "error";
  }
  return "info";
}

std::string safe_cli_text(std::string_view value) {
  avui::text::SanitizeOptions options;
  options.control = avui::text::ControlPolicy::Drop;
  std::string safe = avui::text::sanitize(value, options);
  std::replace(safe.begin(), safe.end(), '\n', ' ');
  std::replace(safe.begin(), safe.end(), '\r', ' ');
  return safe;
}

std::string child_pointer(std::string_view parent, std::string_view key) {
  std::string escaped;
  for (const char c : key) {
    if (c == '~') {
      escaped += "~0";
    } else if (c == '/') {
      escaped += "~1";
    } else {
      escaped.push_back(c);
    }
  }
  return std::string(parent) + "/" + escaped;
}

std::string index_pointer(std::string_view parent, std::size_t index) {
  return std::string(parent) + "/" + std::to_string(index);
}

std::set<std::string> trusted_capability_grants() {
  std::set<std::string> grants;
  const nlohmann::json &profiles =
      config::profile_matrix_document().at("profiles");
  if (!profiles.is_object()) {
    return grants;
  }
  for (const auto &profile : profiles) {
    const auto capabilities = profile.find("capabilities");
    if (capabilities == profile.end() || !capabilities->is_object()) {
      continue;
    }
    for (auto capability = capabilities->begin();
         capability != capabilities->end(); ++capability) {
      if (capability.value().is_string() &&
          capability.value().get<std::string>() == "allowlisted") {
        grants.insert(capability.key());
      }
    }
  }
  return grants;
}

config::ConstructionResult load_validated(const DocumentOptions &options,
                                          config::TrustStance trust) {
  const config::TrustStance stance =
      options.trust.has_value() ? *options.trust : trust;
  const std::optional<std::string> &profile = options.profile;

  config::CompositionOptions composition;
  composition.arguments = options.arguments;
  config::StructuralValidationOptions structural;
  structural.strict_unknown_keys = options.strict;
  config::RegistryValidationOptions registry;
  registry.profile_override = profile;
  config::SemanticValidationOptions semantic;
  semantic.strict = options.strict;
  config::SecurityValidationOptions security;
  security.trust = stance;
  security.profile_override = profile;
  security.no_shell = options.no_shell;
  if (stance == config::TrustStance::Trusted) {
    security.granted_capabilities = trusted_capability_grants();
  }
  config::ConstructionPlanOptions construction;
  construction.profile_override = profile;
  construction.strict_unknown_keys = options.strict;

  return config::load_fully_validated_app(
      options.config, std::move(composition), std::move(structural),
      std::move(registry), std::move(semantic), std::move(security),
      std::move(construction));
}

int exit_code_for(const config::ConstructionResult &result) noexcept {
  // AVUI-CLI-003: 0 success, 1 content failures, 2 usage/environment faults.
  if (result.source.environment_error) {
    return kExitUsageFailure;
  }
  return result.has_errors() ? kExitContentFailure : kExitSuccess;
}

void check_plugin_paths(const std::vector<std::filesystem::path> &paths) {
  for (const std::filesystem::path &path : paths) {
    const std::string rendered = safe_cli_text(path.string());
    std::error_code error;
    const std::filesystem::file_status status =
        std::filesystem::status(path, error);
    if (error || !std::filesystem::is_directory(status)) {
      throw UsageError(translate("cli.plugin_path.not_directory",
                                 {{"path", Argument::text(rendered)}}));
    }
#ifndef _WIN32
    struct stat details {};
    if (::stat(path.c_str(), &details) != 0) {
      throw UsageError(translate("cli.plugin_path.metadata_unavailable",
                                 {{"path", Argument::text(rendered)}}));
    }
    if (details.st_uid != ::geteuid()) {
      throw UsageError(translate("cli.plugin_path.not_owned",
                                 {{"path", Argument::text(rendered)}}));
    }
    if ((details.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
      throw UsageError(translate("cli.plugin_path.group_writable",
                                 {{"path", Argument::text(rendered)}}));
    }
#else
    if (config::plugin_path_world_writable(path)) {
      throw UsageError(translate("cli.plugin_path.group_writable",
                                 {{"path", Argument::text(rendered)}}));
    }
#endif
  }
}

void write_diagnostics(const std::vector<config::Diagnostic> &diagnostics,
                       const std::filesystem::path &config,
                       std::ostream &stream, LogSink *log) {
  for (const config::Diagnostic &diagnostic : diagnostics) {
    const std::string file = diagnostic.location.file.empty()
                                 ? config.string()
                                 : diagnostic.location.file;
    stream << file << ':' << diagnostic.location.line << ':'
           << diagnostic.location.column << ": "
           << config::to_string(diagnostic.severity) << ' ' << diagnostic.code
           << ": " << diagnostic.message;
    if (!diagnostic.object_path.empty()) {
      stream << " [" << diagnostic.object_path << ']';
    }
    stream << '\n';
    if (diagnostic.suggestion.has_value()) {
      stream << "  suggestion: " << *diagnostic.suggestion << '\n';
    }
    if (log != nullptr) {
      log->write_diagnostic(
          config::to_string(diagnostic.severity), diagnostic.code,
          diagnostic.message, diagnostic.object_path, file,
          diagnostic.location.line, diagnostic.location.column);
    }
  }
}

namespace {

nlohmann::json validation_report(const ConstructionResult &result,
                                 const std::filesystem::path &config,
                                 config::TrustStance trust) {
  nlohmann::json classification =
      result.source.document.has_value()
          ? config::classify_app_security(*result.source.document).to_json()
          : nlohmann::json{{"executable_artifact", false},
                           {"requested_capabilities", nlohmann::json::array()},
                           {"required_capabilities", nlohmann::json::array()}};
  nlohmann::json diagnostics = nlohmann::json::array();
  for (const Diagnostic &diagnostic : result.source.diagnostics) {
    diagnostics.push_back(diagnostic.to_json());
  }
  return nlohmann::json{{"schema", std::string(kValidationSchema)},
                        {"ok", result.ok()},
                        {"environment_error", result.source.environment_error},
                        {"config", config.string()},
                        {"trust", std::string(config::to_string(trust))},
                        {"classification", std::move(classification)},
                        {"diagnostics", std::move(diagnostics)}};
}

bool wrote_ok(std::ostream &stream) {
  stream.flush();
  return static_cast<bool>(stream);
}

void write_validation_text(const ConstructionResult &result,
                           const std::filesystem::path &config,
                           config::TrustStance trust, std::ostream &stream,
                           LogSink *log) {
  write_diagnostics(result.source.diagnostics, config, stream, log);
  const nlohmann::json classification =
      result.source.document.has_value()
          ? config::classify_app_security(*result.source.document).to_json()
          : nlohmann::json{{"executable_artifact", false}};
  stream << translate("cli.validation.classification",
                      {{"artifact",
                        Argument::text(
                            classification.at("executable_artifact").get<bool>()
                                ? "executable"
                                : "inert")}})
         << '\n';
  const auto write_capabilities = [&](std::string_view key,
                                      const char *populated_id,
                                      const char *empty_id) {
    const auto values = classification.find(std::string(key));
    if (values == classification.end() || !values->is_array() ||
        values->empty()) {
      stream << translate(empty_id) << '\n';
      return;
    }
    std::string joined;
    bool first = true;
    for (const auto &value : *values) {
      if (!first) {
        joined += ", ";
      }
      joined += value.get<std::string>();
      first = false;
    }
    stream << translate(populated_id,
                        {{"capabilities", Argument::text(joined)}})
           << '\n';
  };
  write_capabilities("required_capabilities",
                     "cli.validation.required_capabilities",
                     "cli.validation.required_capabilities_none");
  write_capabilities("requested_capabilities",
                     "cli.validation.requested_capabilities",
                     "cli.validation.requested_capabilities_none");
  stream << translate("cli.validation.verdict",
                      {{"verdict",
                        Argument::text(result.ok() ? "valid" : "invalid")},
                       {"config", Argument::text(config.string())}})
         << '\n';
  (void)trust;
}

} // namespace

namespace {

void stream_count(std::ostream &stream, const char *message_id,
                  std::size_t count) {
  stream << translate(message_id, {{"count", Argument::number(
                                                static_cast<double>(count))}})
         << '\n';
}

} // namespace

int run_validate(const ValidateOptions &options, LogSink *log) {
  check_plugin_paths(options.plugin_paths);
  const config::TrustStance trust = options.document.trust.has_value()
                                        ? *options.document.trust
                                        : config::TrustStance::InspectOnly;
  const ConstructionResult result =
      load_validated(options.document, config::TrustStance::InspectOnly);
  if (options.format == OutputFormat::Json) {
    std::cout
        << validation_report(result, options.document.config, trust).dump(2)
        << '\n';
    if (!wrote_ok(std::cout)) {
      throw EnvironmentError(translate("cli.write.validation_failed"));
    }
  } else {
    write_validation_text(result, options.document.config, trust, std::cout,
                          log);
    if (!wrote_ok(std::cout)) {
      throw EnvironmentError(translate("cli.write.validation_failed"));
    }
  }
  return exit_code_for(result);
}

int run_doctor(const DoctorOptions &options, LogSink * /*log*/) {
  const nlohmann::json report = build_doctor_report(options.plugin_paths);
  write_doctor_report(std::cout, report, options.format == OutputFormat::Json);
  if (!wrote_ok(std::cout)) {
    throw EnvironmentError(translate("cli.write.doctor_failed"));
  }
  return kExitSuccess;
}

namespace {

std::string artifact_identifier(const nlohmann::json &artifact,
                                std::string_view kind) {
  const auto identifier =
      kind == "app" ? artifact.find("x-avui-schema") : artifact.find("schema");
  if (identifier == artifact.end() || !identifier->is_string()) {
    throw UsageError(translate(
        "cli.schema.artifact_identifier_missing",
        {{"kind", Argument::text(std::string(kind))}}));
  }
  return identifier->get<std::string>();
}

std::string_view artifact_json(std::string_view kind) {
  if (kind == "app") {
    return config::app_schema_json();
  }
  if (kind == "profiles") {
    return config::profile_matrix_json();
  }
  return config::lint_catalog_json();
}

const nlohmann::json &artifact_document(std::string_view kind) {
  if (kind == "app") {
    return config::app_schema_document();
  }
  if (kind == "profiles") {
    return config::profile_matrix_document();
  }
  return config::lint_catalog_document();
}

} // namespace

int run_version(const VersionOptions &options, LogSink * /*log*/) {
  nlohmann::json artifacts = nlohmann::json::object();
  for (const std::string_view kind : {"app", "profiles", "lints"}) {
    artifacts[std::string(kind)] =
        artifact_identifier(artifact_document(kind), kind);
  }
  const nlohmann::json report = nlohmann::json{
      {"schema", std::string(kVersionSchema)},
      {"tool",
       {{"name", std::string(kToolName)},
        {"version", std::string(kToolVersion)}}},
      {"artifacts", std::move(artifacts)},
      {"abi", {{"status", "not-published"}, {"version", nullptr}}}};
  if (options.format == OutputFormat::Json) {
    std::cout << report.dump(2) << '\n';
    if (!wrote_ok(std::cout)) {
      throw EnvironmentError(translate("cli.write.version_failed"));
    }
    return kExitSuccess;
  }
  std::cout << translate("cli.version.banner",
                         {{"version", Argument::text(std::string(kToolVersion))}})
            << '\n'
            << translate(
                   "cli.version.application_schema",
                   {{"identifier",
                     Argument::text(
                         report.at("artifacts").at("app").get<std::string>())}})
            << '\n'
            << translate(
                   "cli.version.profile_matrix",
                   {{"identifier",
                     Argument::text(
                         report.at("artifacts").at("profiles").get<std::string>())}})
            << '\n'
            << translate(
                   "cli.version.lint_catalog",
                   {{"identifier",
                     Argument::text(
                         report.at("artifacts").at("lints").get<std::string>())}})
            << '\n'
            << translate("cli.version.abi",
                         {{"status", Argument::text("not-published")}})
            << '\n';
  if (!wrote_ok(std::cout)) {
    throw EnvironmentError(translate("cli.write.version_failed"));
  }
  return kExitSuccess;
}

int run_schema(const SchemaOptions &options, LogSink * /*log*/) {
  if (options.format == OutputFormat::Json) {
    // Byte-for-byte published artifact text, exactly like the Python CLI.
    std::cout << artifact_json(options.kind);
    return wrote_ok(std::cout) ? kExitSuccess : kExitUsageFailure;
  }
  std::cout << translate("cli.schema.kind", {{"kind", Argument::text(options.kind)}})
            << '\n'
            << translate(
                   "cli.schema.identity",
                   {{"identifier",
                     Argument::text(artifact_identifier(
                         artifact_document(options.kind), options.kind))}})
            << '\n';
  if (options.kind == "profiles") {
    const auto profiles = artifact_document(options.kind).find("profiles");
    stream_count(std::cout, "cli.schema.profiles",
                 profiles != artifact_document(options.kind).end() &&
                         profiles->is_object()
                     ? profiles->size()
                     : 0);
  } else if (options.kind == "lints") {
    const auto lints = artifact_document(options.kind).find("lints");
    stream_count(std::cout, "cli.schema.lints",
                 lints != artifact_document(options.kind).end() &&
                         lints->is_array()
                     ? lints->size()
                     : 0);
  }
  return wrote_ok(std::cout) ? kExitSuccess : kExitUsageFailure;
}

} // namespace avui::cli
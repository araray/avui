// Stable native CLI dispatcher foundation
// (AVUI-CLI-001/002/003/007/008/011/013, Table 8.10/8.11 of spec file 07). One
// closed command set with stable exit categories (0 success, 1 content
// failures, 2 usage/environment faults), deterministic text/JSON output, and
// strict stdin/stdout/stderr discipline: stdout carries only command output,
// stderr carries only diagnostics, and
// `--log` mirrors diagnostics into a bounded sanitized file sink.
//
// This module owns dispatch and the inert tooling commands (validate/check,
// config normalize, inspect, version, schema, doctor). It never starts
// providers, imports plugins, or acquires a terminal (AVUI-CFG-025/028); the
// interactive runner entry is reached only through the explicitly installed
// hook below for the `run` and `explain-layout` commands.
#pragma once

#include <string>

#include <avui/core/error.hpp>

#include "cli_l10n.hpp"

namespace avui::cli {

// Exit categories of AVUI-CLI-003.
inline constexpr int kExitSuccess = 0;
inline constexpr int kExitContentFailure = 1;
inline constexpr int kExitUsageFailure = 2;

// Usage/environment fault: unknown command or flag, malformed or missing
// values, unsafe plugin paths. The base Error constructor sanitizes and
// bounds the message; no field is assigned outside the base constructor.
class UsageError : public Error {
public:
  explicit UsageError(const std::string &message)
      : Error(message, usage_options()) {}

private:
  static Options usage_options() {
    Options options;
    options.code = "cli.usage";
    options.category = ErrorCategory::Io;
    options.scope = ErrorScope::Application;
    options.remediation =
        l10n::translate("cli.error.usage_remediation");
    return options;
  }
};

// Environment fault: unwritable output/log targets, filesystem I/O failures.
class EnvironmentError : public Error {
public:
  explicit EnvironmentError(const std::string &message)
      : Error(message, environment_options()) {}

private:
  static Options environment_options() {
    Options options;
    options.code = "cli.environment";
    options.category = ErrorCategory::Io;
    options.scope = ErrorScope::Application;
    options.remediation =
        l10n::translate("cli.error.environment_remediation");
    return options;
  }
};

// Entry point of the executable's interactive runner (apps/avui_run.cpp).
// The dispatcher invokes it only for the `run` and `explain-layout` commands;
// without an installed entry those commands fail with a stable usage fault.
using CommandEntry = int (*)(int argc, char **argv);

void install_runner_entry(CommandEntry entry);

// Stable dispatch entry. Never exits the process and never reads stdin.
int dispatch(int argc, char **argv);

} // namespace avui::cli
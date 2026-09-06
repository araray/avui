// Isolated CLI command adapter for `config migrate` (AVUI-CLI-005,
// AVUI-CFG-012, AC-21) — B02-M3.
//
// Owns the option model, argv parsing, and the no-clobber
// validate-and-publish pipeline of the native `config migrate` command.
// Deliberately isolated from the central dispatcher (cpp/apps/cli/):
// registration on the shared command surface is the I02 integration
// delta; scenario runners drive run_config_migrate_command directly.
//
// Contract anchors: Table 8.10 of docs/specs/07-declarative-cli.md
// §8.6.1 (writes a new file, never mutates its input, reports the
// applied migration chain; --format json required), Table 8.11
// (--format), docs/config_migration.md (default <stem>.avui.yaml
// destination beside the input, existing destination refused, .json
// destination selects JSON), and the AVUI-CLI-003 exit contract
// (0 success, 1 content failures, 2 usage/environment faults).
//
// Input/output/stdin rules (pinned by
// tests/cli/avui_cli_migrate_matrix_v1.json, shared with the Python
// adapter python/avui/cli_migration.py): `-` reads the legacy document
// from stdin (provenance label "<stdin>"); with stdin input and no
// --out the migrated document is written to stdout (canonical text) and
// the report routes to stderr; --report PATH writes the machine report
// under the same no-clobber rule; --force relaxes the no-clobber guard
// for the document and report destinations but never for the input.
//
// The machine payload ("machine" below) is the stable
// avui.migration-report/v1 report on success and a structured error
// record on failure, with the same key set as the Python adapter.
//
// No ambient execution: the transformation is pure, the validation
// pipeline is inert, and no document content is ever executed, imported,
// or evaluated. The canonical document serialization of the native
// migrator is canonical JSON (migration_canonical_text), so a `.yaml`
// destination carries JSON bytes (JSON is a YAML 1.2 subset and parses
// to the identical model); the `.json` destination is byte-identical
// with the Python adapter's JSON output.
#pragma once

#include <functional>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::cli {

struct ConfigMigrateCommandOptions {
  std::string config; // "-" reads stdin
  std::string target;
  std::optional<std::string> out;
  bool dry_run = false;
  std::optional<std::string> report;
  bool force = false;
  bool json_format = false;
};

struct ConfigMigrateCommandParse {
  bool ok = false;
  ConfigMigrateCommandOptions options;
  std::string diagnostic;
};

struct ConfigMigrateCommandReport {
  int exit_code = 0;
  std::optional<nlohmann::json> machine;
  std::string human;
  // Canonical document text when the document's destination is stdout
  // (stdin input without --out); empty otherwise.
  std::string document_text;
  bool report_to_stderr = false;
};

// Parse raw `config migrate` argv (command words already stripped).
ConfigMigrateCommandParse
parse_config_migrate_command(const std::vector<std::string> &argv);

// Execute one parsed invocation. `read_stdin` supplies the stdin text
// for the `-` input form (defaults to reading std::cin).
ConfigMigrateCommandReport run_config_migrate_command(
    const ConfigMigrateCommandOptions &options,
    const std::function<std::optional<std::string>()> &read_stdin = {});

// Parse and run one raw argv; leading `config`/`migrate` command words
// are accepted and ignored.
ConfigMigrateCommandReport dispatch_config_migrate_command(
    const std::vector<std::string> &argv,
    const std::function<std::optional<std::string>()> &read_stdin = {});

} // namespace avui::cli

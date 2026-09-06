// CLI command adapter for `config reload` — AVUI-CLI-006, ADR-0002
// D3/D6/D10, spec file 07 Table 8.10/8.11.
//
// This module is the CLI-facing command model of the explicit-endpoint
// reload client: option parsing (`--control`, `--allow-provider-restart`,
// `--allow-view-rebuild`, `--format`), document loading and the mandatory
// local validation pass (D3), endpoint resolution with no ambient
// discovery (D6), transmission through the injected transport seam, and
// the stable exit mapping with the machine-readable result document (D10).
//
// It is deliberately isolated from the central dispatcher
// (`cpp/apps/cli/`): registration of the `config reload` command in the
// dispatcher and in `python/avui/cli.py` is the batch integrator's
// recorded delta (I02). The transport is the same
// `ConfigReloadTransport` seam the client library defines; the instance
// record resolver (ADR-0002 D6.2 `avui.instance/v1`) is host wiring
// injected here, never a filesystem or environment probe of its own.
#pragma once

#include <functional>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/reload_client.hpp>

namespace avui::cli {

// The operation's published request/result schema identifier (ADR-0002
// D2); the machine-readable report names it so consumers can pin the
// exact document shape.
inline constexpr std::string_view kConfigReloadCommandSchema =
    "avui.control.config.reload/v1";

// Parsed `config reload` command line. The positional document path is
// required (its absence is a usage fault, exit 2 per D10); every other
// flag has a default.
struct ConfigReloadCommandOptions {
  std::string config_path;
  // `--control ADDRESS`. Empty means the flag was not given: resolution
  // then falls to the injected instance-record resolver, and when that
  // yields nothing the command fails at the resolve step (exit 2) —
  // there is no ambient discovery of any kind (D6).
  std::string control_endpoint;
  bool allow_provider_restart = false;
  bool allow_view_rebuild = false;
  bool json_format = false; // `--format json`; default human output
  std::string request_id = "reload-1";
  std::string trace_id = "reload-cli-1";
  // ADR-0002 D6.2: the endpoint recorded in the instance's
  // `avui.instance/v1` state record. Host wiring injects the reader;
  // returning nothing (or leaving this unset) means no valid record and
  // keeps the CLI strictly off any discovery path.
  std::function<std::optional<std::string>()> resolve_instance_record;
};

struct ConfigReloadCommandParse {
  bool ok = false;
  ConfigReloadCommandOptions options;
  std::string usage;      // one-line usage spelling
  std::string diagnostic; // usage-fault text when !ok
};

// Strict Table 8.11 spelling: unknown options are usage faults (exit 2),
// not ignored extensions. `--format` accepts exactly `json` or `text`.
ConfigReloadCommandParse
parse_config_reload_command(const std::vector<std::string> &argv);

struct ConfigReloadCommandReport {
  // The stable D10 exit: 0 applied, 1 content failure or rejected delta
  // (instance unmodified), 2 usage/environment fault.
  int exit_code = 0;
  // `--format json` document: schema-versioned wrapper carrying the
  // decoded `ConfigReloadResult` verbatim plus `traceId` and the
  // resolved endpoint path (D10). Exit-2 outcomes carry a `failure`
  // object naming the failing step and never a partial result.
  nlohmann::json machine;
  // Default human output: one line per applied/rejected change and the
  // final outcome line; exit-2 outcomes name the failing step.
  std::string human;
};

// Default document loader: config source load plus the inert pipeline
// revalidation of the reload binding, i.e. exactly the local pass of
// ADR-0002 D3. Returns nothing and fills `error` on any content failure.
std::optional<nlohmann::json>
load_config_reload_document(const std::string &path, std::string &error);

// Run one `config reload` command end to end. `transport` is the
// explicit-endpoint transport seam; `load_document` loads and canonically
// normalizes the candidate document for the positional path (defaulting
// to `load_config_reload_document`, the inert validation pipeline pass).
// Nothing is transmitted before the local validation pass succeeded (D3).
ConfigReloadCommandReport run_config_reload_command(
    const ConfigReloadCommandOptions &options,
    control::ConfigReloadTransport &transport,
    const std::function<std::optional<nlohmann::json>(const std::string &path,
                                                      std::string &error)>
        &load_document = load_config_reload_document);

// Parse and run in one call. A usage fault (unknown option, missing
// document argument) is an exit-2 report naming the usage error and
// never touches the document loader or the transport (D10).
ConfigReloadCommandReport dispatch_config_reload_command(
    const std::vector<std::string> &argv,
    control::ConfigReloadTransport &transport,
    const std::function<std::optional<nlohmann::json>(const std::string &path,
                                                      std::string &error)>
        &load_document = load_config_reload_document);

} // namespace avui::cli

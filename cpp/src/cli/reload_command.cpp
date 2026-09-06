// CLI command adapter for `config reload` — see reload_command.hpp for
// the contract (AVUI-CLI-006, ADR-0002 D3/D6/D10).
#include <avui/cli/reload_command.hpp>

#include <avui/config/reload_control_binding.hpp>
#include <avui/config/source.hpp>

namespace avui::cli {
namespace {

control::ConfigReloadClientRequest
client_request(const ConfigReloadCommandOptions &options,
               const nlohmann::json &document) {
  control::ConfigReloadClientRequest request;
  const auto application = document.find("application");
  if (application != document.end() && application->is_object()) {
    const auto id = application->find("id");
    if (id != application->end() && id->is_string()) {
      request.app = id->get<std::string>();
    }
  }
  request.document = document;
  request.allow_provider_restart = options.allow_provider_restart;
  request.allow_view_rebuild = options.allow_view_rebuild;
  return request;
}

void render_result(ConfigReloadCommandReport &report,
                   const std::string &endpoint, const std::string &trace_id,
                   const nlohmann::json &result) {
  report.machine = {{"schema", std::string(kConfigReloadCommandSchema)},
                    {"endpoint", endpoint},
                    {"traceId", trace_id},
                    {"result", result}};
  std::string human;
  for (const auto &entry : result.at("applied")) {
    human += "applied " + entry.at("path").get<std::string>() + " (" +
             entry.at("classification").get<std::string>() + ")";
    if (entry.contains("detail") && entry.at("detail").is_string() &&
        !entry.at("detail").get<std::string>().empty()) {
      human += ": " + entry.at("detail").get<std::string>();
    }
    human += "\n";
  }
  for (const auto &entry : result.at("rejected")) {
    human += "rejected " + entry.at("path").get<std::string>() + " (" +
             entry.at("classification").get<std::string>() + ")";
    if (entry.contains("detail") && entry.at("detail").is_string() &&
        !entry.at("detail").get<std::string>().empty()) {
      human += ": " + entry.at("detail").get<std::string>();
    }
    human += "\n";
  }
  human += "outcome: " + result.at("outcome").get<std::string>() +
           " (generation " + result.at("generation").dump() + ")\n";
  report.human = std::move(human);
}

void render_error(ConfigReloadCommandReport &report,
                  const control::ConfigReloadError &error) {
  report.machine = {{"schema", std::string(kConfigReloadCommandSchema)},
                    {"error", error.to_json()}};
  report.human = "reload " + error.code + ": " + error.message + "\n";
}

void render_failure(ConfigReloadCommandReport &report,
                    control::ConfigReloadClientStep step,
                    const std::string &diagnostic) {
  report.machine = {
      {"schema", std::string(kConfigReloadCommandSchema)},
      {"failure",
       {{"step", control::to_string(step)}, {"diagnostic", diagnostic}}}};
  report.human = std::string("reload failed at ") + control::to_string(step) +
                 ": " + diagnostic + "\n";
}

} // namespace

ConfigReloadCommandParse
parse_config_reload_command(const std::vector<std::string> &argv) {
  ConfigReloadCommandParse parse;
  parse.usage = "usage: avui config reload <config> --control <endpoint> "
                "[--format json|text] [--allow-provider-restart] "
                "[--allow-view-rebuild]";
  ConfigReloadCommandOptions options;
  bool have_path = false;
  for (std::size_t index = 0; index < argv.size(); ++index) {
    const std::string &argument = argv[index];
    if (argument == "--control") {
      if (index + 1 >= argv.size()) {
        parse.diagnostic = "--control requires an explicit endpoint address";
        return parse;
      }
      options.control_endpoint = argv[++index];
    } else if (argument == "--format") {
      if (index + 1 >= argv.size()) {
        parse.diagnostic = "--format requires json or text";
        return parse;
      }
      const std::string spelling = argv[++index];
      if (spelling == "json") {
        options.json_format = true;
      } else if (spelling == "text") {
        options.json_format = false;
      } else {
        parse.diagnostic = "--format accepts exactly json or text";
        return parse;
      }
    } else if (argument == "--allow-provider-restart") {
      options.allow_provider_restart = true;
    } else if (argument == "--allow-view-rebuild") {
      options.allow_view_rebuild = true;
    } else if (!argument.empty() && argument[0] == '-') {
      parse.diagnostic = "unknown option '" + argument + "'";
      return parse;
    } else if (!have_path) {
      have_path = true;
      options.config_path = argument;
    } else {
      parse.diagnostic = "unexpected extra argument '" + argument + "'";
      return parse;
    }
  }
  if (!have_path) {
    parse.diagnostic = "config reload requires a configuration document path";
    return parse;
  }
  parse.ok = true;
  parse.options = std::move(options);
  return parse;
}

std::optional<nlohmann::json>
load_config_reload_document(const std::string &path, std::string &error) {
  const config::SourceResult source = config::load_data_source(path);
  if (!source.ok() || !source.document.has_value()) {
    error = "the configuration document could not be loaded: " + path;
    return std::nullopt;
  }
  try {
    // Local pass of ADR-0002 D3: the full inert pipeline revalidation;
    // it executes nothing and yields the canonical form transmitted.
    return config::revalidate_reload_document(source.document->value);
  } catch (const std::exception &failure) {
    error = failure.what();
    return std::nullopt;
  }
}

ConfigReloadCommandReport run_config_reload_command(
    const ConfigReloadCommandOptions &options,
    control::ConfigReloadTransport &transport,
    const std::function<std::optional<nlohmann::json>(
        const std::string &path, std::string &error)> &load_document) {
  ConfigReloadCommandReport report;

  // Resolve (D6/D10): explicit `--control` wins; otherwise the injected
  // instance-record resolver; otherwise exit 2 at resolve. No ambient
  // discovery exists anywhere on this path.
  std::string endpoint = options.control_endpoint;
  if (endpoint.empty() && options.resolve_instance_record) {
    const std::optional<std::string> recorded =
        options.resolve_instance_record();
    if (recorded.has_value()) {
      endpoint = *recorded;
    }
  }
  if (endpoint.empty()) {
    report.exit_code = 2;
    render_failure(report, control::ConfigReloadClientStep::Resolve,
                   "no control endpoint was provided; reload requires an "
                   "explicit --control endpoint or a valid avui.instance/v1 "
                   "instance record");
    return report;
  }

  // Load and locally validate the document (D3): a content failure here
  // is exit 1 and nothing is ever sent.
  std::string load_error;
  std::optional<nlohmann::json> document =
      load_document(options.config_path, load_error);
  if (!document.has_value()) {
    report.exit_code = 1;
    render_failure(report, control::ConfigReloadClientStep::None, load_error);
    return report;
  }

  control::ConfigReloadClientRequest request =
      client_request(options, *document);
  if (request.app.empty()) {
    report.exit_code = 1;
    render_failure(report, control::ConfigReloadClientStep::None,
                   "the configuration document declares no application id");
    return report;
  }

  control::ConfigReloadClientOptions client_options;
  client_options.endpoint = endpoint;
  client_options.request_id = options.request_id;
  client_options.trace_id = options.trace_id;
  // The client re-runs the local pass before transmission (D3); the
  // adapter supplies the same inert pipeline validator.
  client_options.local_validate = [](const nlohmann::json &candidate) {
    (void)config::revalidate_reload_document(candidate);
  };

  const control::ConfigReloadClientResult result =
      control::reload_via_endpoint(transport, request, client_options);
  report.exit_code = result.exit_code;
  if (result.failing_step != control::ConfigReloadClientStep::None) {
    render_failure(report, result.failing_step, result.diagnostic);
    return report;
  }
  if (result.error.has_value()) {
    render_error(report, *result.error);
    return report;
  }
  if (result.result.has_value()) {
    render_result(report, result.resolved_endpoint, result.trace_id,
                  *result.result);
    return report;
  }
  report.exit_code = 2;
  render_failure(report, control::ConfigReloadClientStep::Decode,
                 "the control response carried neither result nor error");
  return report;
}

ConfigReloadCommandReport dispatch_config_reload_command(
    const std::vector<std::string> &argv,
    control::ConfigReloadTransport &transport,
    const std::function<std::optional<nlohmann::json>(
        const std::string &path, std::string &error)> &load_document) {
  // Accept both the bare command argv and the full CLI spellings
  // (`reload ...`, `config reload ...`): the command word carries no
  // option semantics.
  std::vector<std::string> arguments = argv;
  while (!arguments.empty() &&
         (arguments.front() == "config" || arguments.front() == "reload")) {
    arguments.erase(arguments.begin());
  }
  const ConfigReloadCommandParse parse = parse_config_reload_command(arguments);
  if (!parse.ok) {
    ConfigReloadCommandReport report;
    report.exit_code = 2;
    report.machine = {
        {"schema", std::string(kConfigReloadCommandSchema)},
        {"failure", {{"step", "none"}, {"diagnostic", parse.diagnostic}}}};
    report.human = parse.diagnostic + "\n" + parse.usage + "\n";
    return report;
  }
  return run_config_reload_command(parse.options, transport, load_document);
}

} // namespace avui::cli

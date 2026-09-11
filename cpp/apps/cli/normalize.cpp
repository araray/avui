// `config normalize` — canonical document form (AVUI-CFG-029, Table 8.10).
// Mirrors the Python realization (`python/avui/config/normalize.py`): a
// successfully validated and planned document is expanded into the
// deterministic canonical model with schema defaults materialized and plan
// overrides applied; the input file is never mutated.
#include <cstddef>
#include <fstream>
#include <iostream>
#include <optional>
#include <ostream>
#include <set>
#include <string>
#include <utility>

#include <nlohmann/json.hpp>

#include <avui/config/schema.hpp>
#include <avui/config/validation.hpp>
#include <avui/text/sanitize.hpp>

#include "cli_l10n.hpp"
#include "tooling.hpp"

namespace avui::cli {

using json = nlohmann::json;
using i18n::Argument;
using l10n::translate;

namespace {

json resolved_schema(const json &schema, const json &root_schema) {
  const auto reference = schema.find("$ref");
  if (reference == schema.end() || !reference->is_string()) {
    return schema;
  }
  const std::string &spelling = reference->get_ref<const std::string &>();
  if (spelling.rfind("#/$defs/", 0) != 0) {
    return schema;
  }
  const std::string name = spelling.substr(8);
  const auto definitions = root_schema.find("$defs");
  if (definitions != root_schema.end() && definitions->is_object()) {
    const auto resolved = definitions->find(name);
    if (resolved != definitions->end() && resolved->is_object()) {
      return *resolved;
    }
  }
  return schema;
}

json materialize_defaults(const json &value, const json &schema,
                          const json &root_schema) {
  const json rule = resolved_schema(schema, root_schema);
  json result = value;
  if (result.is_object()) {
    const auto properties = rule.find("properties");
    if (properties == rule.end() || !properties->is_object()) {
      return result;
    }
    std::set<std::string> names;
    for (auto member = properties->begin(); member != properties->end();
         ++member) {
      names.insert(member.key());
    }
    for (const std::string &name : names) {
      const json &property_rule = (*properties)[name];
      if (!property_rule.is_object()) {
        continue;
      }
      if (result.find(name) == result.end()) {
        const auto default_value = property_rule.find("default");
        if (default_value != property_rule.end()) {
          result[name] = *default_value;
        }
        continue;
      }
      result[name] =
          materialize_defaults(result[name], property_rule, root_schema);
    }
    return result;
  }
  if (result.is_array()) {
    const auto items = rule.find("items");
    if (items != rule.end() && items->is_object()) {
      json expanded = json::array();
      for (const json &item : result) {
        expanded.push_back(materialize_defaults(item, *items, root_schema));
      }
      result = std::move(expanded);
    }
  }
  return result;
}

std::string pointer_unescape(const std::string &raw) {
  std::string out;
  for (std::size_t index = 0; index < raw.size(); ++index) {
    if (raw[index] == '~' && index + 1 < raw.size() &&
        (raw[index + 1] == '0' || raw[index + 1] == '1')) {
      out.push_back(raw[index + 1] == '0' ? '~' : '/');
      ++index;
      continue;
    }
    out.push_back(raw[index]);
  }
  return out;
}

void set_pointer(json &root, const std::string &object_path,
                 const json &value) {
  if (object_path.empty()) {
    throw UsageError(translate("cli.normalize.root_widget_replacement"));
  }
  std::vector<std::string> segments;
  std::size_t start = object_path.front() == '/' ? 1 : 0;
  while (true) {
    const std::size_t separator = object_path.find('/', start);
    if (separator == std::string::npos) {
      segments.push_back(pointer_unescape(object_path.substr(start)));
      break;
    }
    segments.push_back(
        pointer_unescape(object_path.substr(start, separator - start)));
    start = separator + 1;
  }
  json *current = &root;
  for (std::size_t index = 0; index + 1 < segments.size(); ++index) {
    const std::string &segment = segments[index];
    if (current->is_array()) {
      std::size_t position = 0;
      try {
        position = static_cast<std::size_t>(std::stoul(segment));
      } catch (const std::exception &) {
        throw UsageError(translate(
            "cli.normalize.pointer_non_numeric",
            {{"pointer", Argument::text(object_path)}}));
      }
      current = &(*current)[position];
    } else {
      current = &(*current)[segment];
    }
  }
  const std::string &last = segments.back();
  if (current->is_array()) {
    std::size_t position = 0;
    try {
      position = static_cast<std::size_t>(std::stoul(last));
    } catch (const std::exception &) {
      throw UsageError(translate(
          "cli.normalize.pointer_non_numeric",
          {{"pointer", Argument::text(object_path)}}));
    }
    (*current)[position] = value;
  } else {
    (*current)[last] = value;
  }
}

json normalize_app_document(const config::ConstructionResult &result) {
  if (!result.plan.has_value() || !result.source.document.has_value() ||
      result.has_errors()) {
    throw UsageError(translate("cli.normalize.plan_required"));
  }
  const json &source = result.source.document->value;
  if (!source.is_object()) {
    throw UsageError(translate("cli.normalize.application_required"));
  }
  json normalized = source;
  const json &plan = result.plan->value;
  const auto application = plan.find("application");
  if (application != plan.end() && application->is_object()) {
    normalized["application"] = *application;
  }
  const auto settings = plan.find("effective_settings");
  if (settings != plan.end() && settings->is_object()) {
    normalized["settings"] = *settings;
  }
  const auto widgets = plan.find("widgets");
  if (widgets != plan.end() && widgets->is_array()) {
    for (const json &widget : *widgets) {
      if (!widget.is_object()) {
        continue;
      }
      const auto object_path = widget.find("object_path");
      const auto config = widget.find("config");
      if (object_path != widget.end() && object_path->is_string() &&
          config != widget.end() && config->is_object()) {
        set_pointer(normalized, object_path->get<std::string>(), *config);
      }
    }
  }
  const json &schema = config::app_schema_document();
  json materialized = materialize_defaults(normalized, schema, schema);
  if (!materialized.is_object()) {
    throw UsageError(translate("cli.normalize.application_not_object"));
  }
  return materialized;
}

bool atomic_write(const std::filesystem::path &path,
                  const std::string &contents) {
  const std::filesystem::path temporary =
      path.parent_path() /
      ("." + path.filename().string() + ".avui-normalize.tmp");
  {
    std::ofstream stream(temporary, std::ios::binary | std::ios::trunc);
    if (!stream.is_open()) {
      return false;
    }
    stream.write(contents.data(),
                 static_cast<std::streamsize>(contents.size()));
    stream.flush();
    if (!stream) {
      stream.close();
      std::filesystem::remove(temporary);
      return false;
    }
  }
  std::error_code error;
  std::filesystem::rename(temporary, path, error);
  if (error) {
    std::filesystem::remove(temporary);
    return false;
  }
  return true;
}

void write_diagnostics_stream(const config::ConstructionResult &result,
                              const std::filesystem::path &config,
                              std::ostream &stream) {
  for (const config::Diagnostic &diagnostic : result.source.diagnostics) {
    const std::string file = diagnostic.location.file.empty()
                                 ? config.string()
                                 : diagnostic.location.file;
    stream << file << ':' << diagnostic.location.line << ':'
           << diagnostic.location.column << ": "
           << config::to_string(diagnostic.severity) << ' ' << diagnostic.code
           << ": " << diagnostic.message << '\n';
  }
}

} // namespace

int run_normalize(const NormalizeOptions &options, LogSink * /*log*/) {
  if (options.out.has_value()) {
    std::error_code error;
    const std::filesystem::path out_absolute =
        std::filesystem::weakly_canonical(*options.out, error);
    const std::filesystem::path config_absolute =
        std::filesystem::weakly_canonical(options.config, error);
    if (!error && out_absolute == config_absolute) {
      std::cerr << "avui: " << translate("cli.normalize.refuses_overwrite")
                << '\n';
      return kExitUsageFailure;
    }
  }
  DocumentOptions document;
  document.config = options.config;
  document.trust = config::TrustStance::InspectOnly;
  const config::ConstructionResult result =
      load_validated(document, config::TrustStance::InspectOnly);
  if (!result.ok()) {
    if (options.format == OutputFormat::Json) {
      json diagnostics = json::array();
      for (const config::Diagnostic &diagnostic : result.source.diagnostics) {
        diagnostics.push_back(diagnostic.to_json());
      }
      json classification =
          result.source.document.has_value()
              ? json(config::classify_app_security(*result.source.document)
                         .to_json())
              : json{{"executable_artifact", false}};
      std::cerr << json{{"schema", "avui.validation/v1"},
                        {"ok", false},
                        {"environment_error", result.source.environment_error},
                        {"config", options.config.string()},
                        {"trust", "inspect-only"},
                        {"classification", std::move(classification)},
                        {"diagnostics", std::move(diagnostics)}}
                       .dump(2)
                << '\n';
    } else {
      write_diagnostics_stream(result, options.config, std::cerr);
      std::cerr << translate("cli.validation.verdict",
                             {{"verdict", Argument::text("invalid")},
                              {"config", Argument::text(options.config.string())}})
                << '\n';
    }
    return exit_code_for(result);
  }
  json normalized;
  std::string contents;
  try {
    normalized = normalize_app_document(result);
    contents = normalized.dump(2) + "\n";
  } catch (const UsageError &error) {
    std::cerr << "avui: "
              << translate("cli.normalize.write_failed",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return kExitUsageFailure;
  } catch (const std::exception &error) {
    std::cerr << "avui: "
              << translate("cli.normalize.write_failed",
                           {{"reason", Argument::text(error.what())}})
              << '\n';
    return kExitUsageFailure;
  }
  if (!options.out.has_value()) {
    std::cout << contents;
    if (!std::cout) {
      throw EnvironmentError(translate("cli.normalize.output_write_failed"));
    }
  } else if (!atomic_write(*options.out, contents)) {
    throw EnvironmentError(translate(
        "cli.normalize.write_path_failed",
        {{"path", Argument::text(safe_cli_text(options.out->string()))}}));
  }
  return kExitSuccess;
}

} // namespace avui::cli
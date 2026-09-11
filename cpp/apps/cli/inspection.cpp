// Resolved, off-terminal declarative inspection reports (AVUI-CLI-002/007,
// `avui.inspect/v1`). The report shape mirrors the Python realization
// (`python/avui/config/inspection.py`) field for field: sections, redacted
// document, resolved references, provenance, provider/model/binding graphs,
// control enablement, redacted construction plan, and diagnostics. Nothing
// here invokes a factory, loads a plugin, or touches a terminal.
#include <algorithm>
#include <cstddef>
#include <iterator>
#include <optional>
#include <ostream>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/schema.hpp>
#include <avui/config/validation.hpp>
#include <avui/control/capability_profile.hpp>

#include <iostream>

#include "cli_l10n.hpp"
#include "tooling.hpp"

namespace avui::cli {

using json = nlohmann::json;
using i18n::Argument;
using l10n::translate;

namespace {

constexpr std::string_view kInspectionSchema = "avui.inspect/v1";
constexpr std::string_view kRedacted = "[REDACTED]";
const char *const kSensitiveKeyMarkers[] = {
    "password",   "passwd",  "token",   "secret",
    "credential", "api_key", "api-key", "authorization"};

bool looks_sensitive(const std::string &key) {
  return std::any_of(std::begin(kSensitiveKeyMarkers),
                     std::end(kSensitiveKeyMarkers), [&](const char *marker) {
                       return key.find(marker) != std::string::npos;
                     });
}

json redact(const json &value, const std::string &key) {
  if (!key.empty() && looks_sensitive(key)) {
    if (value.is_string()) {
      const std::string &spelling = value.get_ref<const std::string &>();
      if (spelling.rfind("${secret:", 0) == 0) {
        return value;
      }
    }
    return std::string(kRedacted);
  }
  if (value.is_object()) {
    json out = json::object();
    for (auto member = value.begin(); member != value.end(); ++member) {
      out[member.key()] = redact(member.value(), member.key());
    }
    return out;
  }
  if (value.is_array()) {
    json out = json::array();
    for (const json &item : value) {
      out.push_back(redact(item, ""));
    }
    return out;
  }
  return value;
}

const json *mapping(const json &value) {
  return value.is_object() ? &value : nullptr;
}

json location_to_json(const config::SourceLocation &location) {
  return json{{"file", location.file},
              {"line", location.line},
              {"column", location.column}};
}

json source_fields(const config::SourceDocument &document,
                   const std::string &object_path) {
  json chains = json::array();
  for (const config::SourceLocation &location :
       document.import_chain_for(object_path)) {
    chains.push_back(location_to_json(location));
  }
  return json{{"source", location_to_json(document.location_for(object_path))},
              {"import_chain", std::move(chains)}};
}

std::string longest_symbol(const std::string &body,
                           const std::set<std::string> &names) {
  const std::string *best = nullptr;
  for (const std::string &name : names) {
    const bool exact = body == name;
    const bool prefix = body.size() > name.size() &&
                        body.compare(0, name.size(), name) == 0 &&
                        (body[name.size()] == '.' || body[name.size()] == '/');
    if ((exact || prefix) && (best == nullptr || name.size() > best->size())) {
      best = &name;
    }
  }
  return best != nullptr ? *best : std::string();
}

using WidgetWalk = std::vector<std::pair<const json *, std::string>>;

void walk_widget(const json &widget, const std::string &object_path,
                 WidgetWalk &out) {
  const json *value = mapping(widget);
  if (value == nullptr) {
    return;
  }
  out.emplace_back(value, object_path);
  const auto children = value->find("children");
  if (children != value->end() && children->is_array()) {
    const std::string base = child_pointer(object_path, "children");
    for (std::size_t index = 0; index < children->size(); ++index) {
      walk_widget((*children)[index], index_pointer(base, index), out);
    }
  }
  const auto slots = value->find("slots");
  if (slots != value->end() && slots->is_object()) {
    for (auto slot = slots->begin(); slot != slots->end(); ++slot) {
      walk_widget(
          slot.value(),
          child_pointer(child_pointer(object_path, "slots"), slot.key()), out);
    }
  }
}

WidgetWalk document_widgets(const json &root) {
  WidgetWalk out;
  const json *views = nullptr;
  const json *root_mapping = mapping(root);
  if (root_mapping != nullptr) {
    const auto found = root_mapping->find("views");
    if (found != root_mapping->end()) {
      views = mapping(*found);
    }
  }
  if (views == nullptr) {
    return out;
  }
  for (auto view = views->begin(); view != views->end(); ++view) {
    const json *value = mapping(view.value());
    if (value == nullptr) {
      continue;
    }
    const std::string view_path = child_pointer("/views", view.key());
    const auto children = value->find("children");
    if (children != value->end() && children->is_array()) {
      const std::string base = child_pointer(view_path, "children");
      for (std::size_t index = 0; index < children->size(); ++index) {
        walk_widget((*children)[index], index_pointer(base, index), out);
      }
    }
    const auto slots = value->find("slots");
    if (slots != value->end() && slots->is_object()) {
      for (auto slot = slots->begin(); slot != slots->end(); ++slot) {
        walk_widget(
            slot.value(),
            child_pointer(child_pointer(view_path, "slots"), slot.key()), out);
      }
    }
  }
  return out;
}

json section_report(const config::SourceDocument &document) {
  const json *root = mapping(document.value);
  json out = json::array();
  if (root == nullptr) {
    return out;
  }
  for (auto member = root->begin(); member != root->end(); ++member) {
    const json &value = member.value();
    const std::string object_path = child_pointer("", member.key());
    std::string kind = "scalar";
    std::size_t size = 1;
    if (value.is_object()) {
      kind = "mapping";
      size = value.size();
    } else if (value.is_array()) {
      kind = "sequence";
      size = value.size();
    }
    out.push_back(json{{"name", member.key()},
                       {"kind", kind},
                       {"size", size},
                       {"object_path", object_path},
                       {"source", json(nullptr)}});
    json &entry = out.back();
    entry.update(source_fields(document, object_path));
  }
  return out;
}

struct ReferenceSymbols {
  std::map<std::string, std::set<std::string>> declared;
  std::map<std::string, std::set<std::string>> symbols;
  std::set<std::string> allowed;
};

json reference_entry(const config::SourceDocument &document,
                     const std::string &object_path,
                     const std::string &spelling,
                     const ReferenceSymbols &symbols,
                     const std::optional<std::string> &bare_namespace) {
  std::optional<std::string> name_space = bare_namespace;
  std::string body = spelling;
  if (!bare_namespace.has_value()) {
    const std::size_t separator = spelling.find(':');
    if (separator != std::string::npos) {
      name_space = spelling.substr(0, separator);
      body = spelling.substr(separator + 1);
    }
  }
  std::set<std::string> names;
  const bool permitted = name_space.has_value() &&
                         symbols.allowed.count(*name_space) != 0 &&
                         symbols.symbols.count(*name_space) != 0;
  if (permitted) {
    names = symbols.symbols.at(*name_space);
  }
  std::optional<std::string> target;
  if (permitted) {
    const std::string matched = longest_symbol(body, names);
    if (!matched.empty()) {
      target = matched;
    }
  }
  std::string property_path;
  if (target.has_value()) {
    property_path = body.substr(target->size());
    if (!property_path.empty() &&
        (property_path.front() == '.' || property_path.front() == '/')) {
      property_path.erase(0, 1);
    }
  }
  std::optional<std::string> origin;
  if (target.has_value() && name_space.has_value()) {
    const auto declared = symbols.declared.find(*name_space);
    origin = declared != symbols.declared.end() &&
                     declared->second.count(*target) != 0
                 ? std::optional<std::string>("document")
                 : std::optional<std::string>("registry");
  }
  json entry = json{
      {"object_path", object_path},
      {"spelling", spelling},
      {"namespace", name_space.has_value() ? json(*name_space) : json(nullptr)},
      {"target", target.has_value() ? json(*target) : json(nullptr)},
      {"property_path", property_path},
      {"origin", origin.has_value() ? json(*origin) : json(nullptr)},
      {"resolved", target.has_value()}};
  entry.update(source_fields(document, object_path));
  return entry;
}

void collect_reference(const config::SourceDocument &document,
                       const std::string &object_path, const json &value,
                       const ReferenceSymbols &symbols,
                       const std::optional<std::string> &bare_namespace,
                       std::vector<json> &out) {
  if (value.is_string() && !value.get_ref<const std::string &>().empty()) {
    out.push_back(reference_entry(document, object_path,
                                  value.get_ref<const std::string &>(), symbols,
                                  bare_namespace));
  }
}

json reference_report(const config::SourceDocument &document,
                      const config::DeclarativeCatalog &catalog) {
  const json *root = mapping(document.value);
  ReferenceSymbols symbols;
  symbols.allowed = {"provider", "model",  "transform",
                     "command",  "widget", "theme"};
  auto declarations = [&](const char *section) {
    std::set<std::string> names;
    if (root != nullptr) {
      const auto found = root->find(section);
      if (found != root->end() && found->is_object()) {
        for (auto member = found->begin(); member != found->end(); ++member) {
          names.insert(member.key());
        }
      }
    }
    return names;
  };
  symbols.declared["provider"] = declarations("providers");
  symbols.declared["model"] = declarations("models");
  symbols.declared["transform"] = declarations("transforms");
  symbols.declared["command"] = declarations("commands");
  std::set<std::string> widget_ids;
  for (const auto &entry : document_widgets(root != nullptr ? *root : json())) {
    const auto id = entry.first->find("id");
    if (id != entry.first->end() && id->is_string() &&
        !id->get_ref<const std::string &>().empty()) {
      widget_ids.insert(id->get_ref<const std::string &>());
    }
  }
  symbols.declared["widget"] = std::move(widget_ids);
  std::set<std::string> theme_names;
  if (root != nullptr) {
    const auto themes = root->find("themes");
    if (themes != root->end() && themes->is_array()) {
      for (const json &theme : *themes) {
        const json *value = mapping(theme);
        if (value == nullptr) {
          continue;
        }
        const auto name = value->find("name");
        if (name != value->end() && name->is_string() &&
            !name->get_ref<const std::string &>().empty()) {
          theme_names.insert(name->get_ref<const std::string &>());
        }
      }
    }
  }
  symbols.declared["theme"] = std::move(theme_names);
  symbols.symbols = symbols.declared;
  symbols.symbols["transform"].insert(catalog.transform_types.begin(),
                                      catalog.transform_types.end());
  symbols.symbols["command"].insert(catalog.command_names.begin(),
                                    catalog.command_names.end());

  std::vector<json> out;
  if (root == nullptr) {
    return json::array();
  }
  const auto providers = root->find("providers");
  if (providers != root->end() && providers->is_object()) {
    for (auto member = providers->begin(); member != providers->end();
         ++member) {
      const json *provider = mapping(member.value());
      if (provider == nullptr) {
        continue;
      }
      const auto sources = provider->find("sources");
      if (sources == provider->end() || !sources->is_array()) {
        continue;
      }
      const std::string base =
          child_pointer(child_pointer("/providers", member.key()), "sources");
      for (std::size_t index = 0; index < sources->size(); ++index) {
        collect_reference(document, index_pointer(base, index),
                          (*sources)[index], symbols, std::nullopt, out);
      }
    }
  }
  const auto models = root->find("models");
  if (models != root->end() && models->is_object()) {
    for (auto member = models->begin(); member != models->end(); ++member) {
      const json *model = mapping(member.value());
      if (model == nullptr) {
        continue;
      }
      const auto host = model->find("host");
      if (host != model->end()) {
        collect_reference(
            document,
            child_pointer(child_pointer("/models", member.key()), "host"),
            *host, symbols, std::nullopt, out);
      }
    }
  }
  const auto bindings = root->find("bindings");
  if (bindings != root->end() && bindings->is_array()) {
    for (std::size_t index = 0; index < bindings->size(); ++index) {
      const json *binding = mapping((*bindings)[index]);
      if (binding == nullptr) {
        continue;
      }
      const std::string binding_path = index_pointer("/bindings", index);
      for (const char *field : {"source", "target"}) {
        const auto found = binding->find(field);
        if (found != binding->end()) {
          collect_reference(document, child_pointer(binding_path, field),
                            *found, symbols, std::nullopt, out);
        }
      }
      const auto transforms = binding->find("transform");
      if (transforms != binding->end() && transforms->is_array()) {
        const std::string transform_path =
            child_pointer(binding_path, "transform");
        for (std::size_t transform_index = 0;
             transform_index < transforms->size(); ++transform_index) {
          const json &transform = (*transforms)[transform_index];
          if (transform.is_string()) {
            const std::set<std::string> &known =
                symbols.symbols.at("transform");
            if (known.count(transform.get_ref<const std::string &>()) != 0) {
              collect_reference(document,
                                index_pointer(transform_path, transform_index),
                                transform, symbols,
                                std::optional<std::string>("transform"), out);
            }
          }
        }
      }
    }
  }
  const auto commands = root->find("commands");
  if (commands != root->end() && commands->is_object()) {
    for (auto member = commands->begin(); member != commands->end(); ++member) {
      const json *command = mapping(member.value());
      if (command == nullptr) {
        continue;
      }
      const auto spelling = command->find("command");
      if (spelling != command->end()) {
        collect_reference(
            document,
            child_pointer(child_pointer("/commands", member.key()), "command"),
            *spelling, symbols, std::nullopt, out);
      }
    }
  }
  const auto keymaps = root->find("keymaps");
  if (keymaps != root->end() && keymaps->is_array()) {
    for (std::size_t index = 0; index < keymaps->size(); ++index) {
      const json *keymap = mapping((*keymaps)[index]);
      if (keymap == nullptr) {
        continue;
      }
      const auto spelling = keymap->find("command");
      if (spelling != keymap->end()) {
        collect_reference(
            document,
            child_pointer(index_pointer("/keymaps", index), "command"),
            *spelling, symbols, std::nullopt, out);
      }
    }
  }
  const auto views = root->find("views");
  if (views != root->end() && views->is_object()) {
    for (auto member = views->begin(); member != views->end(); ++member) {
      const json *view = mapping(member.value());
      if (view == nullptr) {
        continue;
      }
      const auto focus = view->find("focus");
      if (focus != view->end()) {
        collect_reference(
            document,
            child_pointer(child_pointer("/views", member.key()), "focus"),
            *focus, symbols, std::optional<std::string>("widget"), out);
      }
    }
  }
  for (const auto &entry : document_widgets(*root)) {
    for (const auto &field :
         {std::pair<const char *, const char *>{"model", "model"},
          {"command", "command"},
          {"theme", "theme"}}) {
      const auto found = entry.first->find(field.first);
      if (found != entry.first->end()) {
        collect_reference(document, child_pointer(entry.second, field.first),
                          *found, symbols,
                          std::optional<std::string>(field.second), out);
      }
    }
  }
  std::sort(out.begin(), out.end(), [](const json &left, const json &right) {
    return left.at("object_path").get<std::string>() <
           right.at("object_path").get<std::string>();
  });
  return out;
}

json graph_report(const config::SourceDocument &document) {
  const json *root = mapping(document.value);
  json providers = json::object();
  json models = json::object();
  if (root != nullptr) {
    const auto declared_providers = root->find("providers");
    if (declared_providers != root->end() && declared_providers->is_object()) {
      providers = *declared_providers;
    }
    const auto declared_models = root->find("models");
    if (declared_models != root->end() && declared_models->is_object()) {
      models = *declared_models;
    }
  }
  json provider_nodes = json::array();
  json provider_edges = json::array();
  std::set<std::string> provider_names;
  if (providers.is_object()) {
    for (auto member = providers.begin(); member != providers.end(); ++member) {
      provider_names.insert(member.key());
    }
  }
  for (const std::string &name : provider_names) {
    const json *value = mapping(providers.at(name));
    std::optional<std::string> type_name;
    if (value != nullptr) {
      const auto type = value->find("type");
      if (type != value->end() && type->is_string()) {
        type_name = type->get<std::string>();
      }
    }
    const std::string object_path = child_pointer("/providers", name);
    json node =
        json{{"id", name},
             {"type", type_name.has_value() ? json(*type_name) : json(nullptr)},
             {"object_path", object_path}};
    node.update(source_fields(document, object_path));
    provider_nodes.push_back(std::move(node));
  }
  for (const std::string &name : provider_names) {
    const json *value = mapping(providers.at(name));
    if (value == nullptr) {
      continue;
    }
    const auto sources = value->find("sources");
    if (sources == value->end() || !sources->is_array()) {
      continue;
    }
    const std::string base =
        child_pointer(child_pointer("/providers", name), "sources");
    for (std::size_t index = 0; index < sources->size(); ++index) {
      const json &spelling = (*sources)[index];
      if (!spelling.is_string()) {
        continue;
      }
      const std::string body = spelling.get_ref<const std::string &>();
      if (body.rfind("provider:", 0) != 0) {
        continue;
      }
      const std::string target = longest_symbol(body.substr(9), provider_names);
      if (target.empty()) {
        continue;
      }
      const std::string object_path = index_pointer(base, index);
      json edge =
          json{{"from", target}, {"to", name}, {"object_path", object_path}};
      edge.update(source_fields(document, object_path));
      provider_edges.push_back(std::move(edge));
    }
  }

  json model_nodes = json::array();
  json model_edges = json::array();
  std::set<std::string> model_names;
  if (models.is_object()) {
    for (auto member = models.begin(); member != models.end(); ++member) {
      model_names.insert(member.key());
    }
  }
  for (const std::string &name : model_names) {
    const json *value = mapping(models.at(name));
    std::optional<std::string> type_name;
    if (value != nullptr) {
      const auto type = value->find("type");
      if (type != value->end() && type->is_string()) {
        type_name = type->get<std::string>();
      }
    }
    const std::string object_path = child_pointer("/models", name);
    json node =
        json{{"id", name},
             {"type", type_name.has_value() ? json(*type_name) : json(nullptr)},
             {"object_path", object_path}};
    node.update(source_fields(document, object_path));
    model_nodes.push_back(std::move(node));
  }
  for (const std::string &name : model_names) {
    const json *value = mapping(models.at(name));
    if (value == nullptr) {
      continue;
    }
    const auto host = value->find("host");
    if (host == value->end() || !host->is_string()) {
      continue;
    }
    const std::string &spelling = host->get_ref<const std::string &>();
    if (spelling.rfind("model:", 0) != 0) {
      continue;
    }
    const std::string target = longest_symbol(spelling.substr(6), model_names);
    if (target.empty()) {
      continue;
    }
    const std::string object_path =
        child_pointer(child_pointer("/models", name), "host");
    json edge =
        json{{"from", target}, {"to", name}, {"object_path", object_path}};
    edge.update(source_fields(document, object_path));
    model_edges.push_back(std::move(edge));
  }

  json binding_edges = json::array();
  if (root != nullptr) {
    const auto bindings = root->find("bindings");
    if (bindings != root->end() && bindings->is_array()) {
      for (std::size_t index = 0; index < bindings->size(); ++index) {
        const json *binding = mapping((*bindings)[index]);
        if (binding == nullptr) {
          continue;
        }
        const std::string object_path = index_pointer("/bindings", index);
        const auto id = binding->find("id");
        const auto source = binding->find("source");
        const auto target = binding->find("target");
        const auto direction = binding->find("direction");
        json transforms = json::array();
        const auto declared_transforms = binding->find("transform");
        if (declared_transforms != binding->end() &&
            declared_transforms->is_array()) {
          transforms = *declared_transforms;
        }
        json edge = json{
            {"id", id != binding->end() && id->is_string()
                       ? json(id->get_ref<const std::string &>())
                       : json("@" + std::to_string(index))},
            {"source", source != binding->end() && source->is_string()
                           ? json(source->get_ref<const std::string &>())
                           : json(nullptr)},
            {"target", target != binding->end() && target->is_string()
                           ? json(target->get_ref<const std::string &>())
                           : json(nullptr)},
            {"direction", direction != binding->end() && direction->is_string()
                              ? json(direction->get_ref<const std::string &>())
                              : json(nullptr)},
            {"transforms", std::move(transforms)},
            {"object_path", object_path}};
        edge.update(source_fields(document, object_path));
        binding_edges.push_back(std::move(edge));
      }
    }
  }

  return json{
      {"providers",
       {{"nodes", std::move(provider_nodes)},
        {"edges", std::move(provider_edges)}}},
      {"models",
       {{"nodes", std::move(model_nodes)}, {"edges", std::move(model_edges)}}},
      {"bindings", {{"edges", std::move(binding_edges)}}}};
}

json provenance_report(const config::SourceDocument &document) {
  json out = json::array();
  for (const auto &entry : document.provenance) {
    json chain = json::array();
    for (const config::SourceLocation &location :
         document.import_chain_for(entry.first)) {
      chain.push_back(location_to_json(location));
    }
    out.push_back(json{
        {"object_path", entry.first},
        {"location", location_to_json(entry.second)},
        {"import_chain", std::move(chain)},
        {"secret_reference", document.secret_paths.count(entry.first) != 0}});
  }
  return out;
}

json build_app_inspection(const config::ConstructionResult &result,
                          const std::filesystem::path &config,
                          config::TrustStance trust) {
  json classification =
      result.source.document.has_value()
          ? json(config::classify_app_security(*result.source.document)
                     .to_json())
          : json{{"executable_artifact", false},
                 {"requested_capabilities", json::array()},
                 {"required_capabilities", json::array()}};
  std::optional<std::string> profile;
  std::optional<json> plan;
  if (result.plan.has_value()) {
    plan = result.plan->to_json();
    const json &application = plan->at("application");
    const auto declared = application.find("profile");
    if (declared != application.end() && declared->is_string()) {
      profile = declared->get<std::string>();
    }
  }
  json report =
      json{{"schema", std::string(kInspectionSchema)},
           {"ok", result.ok()},
           {"environment_error", result.source.environment_error},
           {"config", config.string()},
           {"profile", profile.has_value() ? json(*profile) : json(nullptr)},
           {"trust", std::string(config::to_string(trust))},
           {"classification", std::move(classification)}};
  if (!result.source.document.has_value()) {
    report["sections"] = json::array();
    report["document"] = nullptr;
    report["references"] = json::array();
    report["provenance"] = json::array();
    report["graphs"] = json{
        {"providers", {{"nodes", json::array()}, {"edges", json::array()}}},
        {"models", {{"nodes", json::array()}, {"edges", json::array()}}},
        {"bindings", {{"edges", json::array()}}}};
    report["control"] = json::object();
    report["construction_plan"] = nullptr;
  } else {
    const config::SourceDocument &document = *result.source.document;
    const json resolved = redact(document.value, "");
    report["sections"] = section_report(document);
    report["document"] = resolved;
    report["references"] =
        reference_report(document, config::core_declarative_catalog());
    report["provenance"] = provenance_report(document);
    report["graphs"] = graph_report(document);
    json control_value = json::object();
    const json *root = mapping(resolved);
    if (root != nullptr) {
      const auto control = root->find("control");
      if (control != root->end() && control->is_object()) {
        control_value = *control;
      }
    }
    report["control"] = std::move(control_value);
    report["construction_plan"] =
        plan.has_value() ? json(redact(*plan, "")) : json(nullptr);
  }
  json diagnostics = json::array();
  for (const config::Diagnostic &diagnostic : result.source.diagnostics) {
    diagnostics.push_back(diagnostic.to_json());
  }
  report["diagnostics"] = std::move(diagnostics);
  return report;
}

void write_inspection_text(const json &report,
                           const config::ConstructionResult &result,
                           const std::filesystem::path &config,
                           std::ostream &stream) {
  const json &classification = report.at("classification");
  stream << translate(
                "cli.inspection.header",
                {{"config", Argument::text(report.at("config").get<std::string>())}})
         << '\n'
         << translate("cli.inspection.status",
                      {{"verdict", Argument::text(report.at("ok").get<bool>()
                                                      ? "valid"
                                                      : "invalid")}})
         << '\n';
  const json &profile = report.at("profile");
  stream << translate(
                "cli.inspection.profile",
                {{"profile", Argument::text(profile.is_string()
                                                ? profile.get<std::string>()
                                                : std::string("unresolved"))}})
         << '\n'
         << translate(
                "cli.inspection.trust",
                {{"stance", Argument::text(report.at("trust").get<std::string>())}})
         << '\n'
         << translate("cli.validation.classification",
                      {{"artifact",
                        Argument::text(classification.at("executable_artifact")
                                               .get<bool>()
                                           ? "executable"
                                           : "inert")}})
         << '\n';
  const json &sections = report.at("sections");
  stream << translate(
                "cli.inspection.sections",
                {{"count", Argument::number(static_cast<double>(sections.size()))}})
         << '\n';
  for (const json &section : sections) {
    stream << translate(
                  "cli.inspection.section",
                  {{"name", Argument::text(section.at("name").get<std::string>())},
                   {"kind", Argument::text(section.at("kind").get<std::string>())},
                   {"size", Argument::text(section.at("size").dump())}})
           << '\n';
  }
  const json &references = report.at("references");
  stream << translate(
                "cli.inspection.references",
                {{"count",
                  Argument::number(static_cast<double>(references.size()))}})
         << '\n';
  for (const json &reference : references) {
    const json &target = reference.at("target");
    const json &name_space = reference.at("namespace");
    const std::string &property_path =
        reference.at("property_path").get_ref<const std::string &>();
    const std::string suffix = property_path.empty() ? "" : "." + property_path;
    const std::string target_text =
        (target.is_string() ? target.get<std::string>()
                            : std::string("unresolved")) +
        suffix;
    stream << translate(
                  "cli.inspection.reference",
                  {{"object_path",
                    Argument::text(
                        reference.at("object_path").get<std::string>())},
                   {"spelling",
                    Argument::text(reference.at("spelling").get<std::string>())},
                   {"namespace",
                    Argument::text(name_space.is_string()
                                       ? name_space.get<std::string>()
                                       : std::string("invalid"))},
                   {"target", Argument::text(target_text)}})
           << '\n';
  }
  const json &graphs = report.at("graphs");
  stream << translate(
                "cli.inspection.graph",
                {{"providers",
                  Argument::number(static_cast<double>(
                      graphs.at("providers").at("nodes").size()))},
                 {"provider_edges",
                  Argument::number(static_cast<double>(
                      graphs.at("providers").at("edges").size()))},
                 {"models",
                  Argument::number(static_cast<double>(
                      graphs.at("models").at("nodes").size()))},
                 {"model_edges",
                  Argument::number(static_cast<double>(
                      graphs.at("models").at("edges").size()))},
                 {"bindings",
                  Argument::number(static_cast<double>(
                      graphs.at("bindings").at("edges").size()))}})
         << '\n';
  std::set<std::string> files;
  for (const json &item : report.at("provenance")) {
    const json &location = item.at("location");
    const json &file = location.at("file");
    if (file.is_string() && !file.get_ref<const std::string &>().empty()) {
      files.insert(file.get_ref<const std::string &>());
    }
  }
  stream << translate(
                "cli.inspection.provenance",
                {{"nodes", Argument::number(static_cast<double>(
                               report.at("provenance").size()))},
                 {"files", Argument::number(static_cast<double>(files.size()))}})
         << '\n';
}

bool wrote_ok(std::ostream &stream) {
  stream.flush();
  return static_cast<bool>(stream);
}

} // namespace

int run_inspect(const InspectOptions &options, LogSink *log) {
  check_plugin_paths(options.plugin_paths);
  const config::TrustStance trust = config::TrustStance::InspectOnly;
  const config::ConstructionResult result =
      load_validated(options.document, trust);
  json report = build_app_inspection(result, options.document.config, trust);
  report["capability_profile"] =
      control::current_implementation_capability_profile().to_json();
  if (options.format == OutputFormat::Json) {
    std::cout << report.dump(2) << '\n';
    if (!wrote_ok(std::cout)) {
      throw EnvironmentError(translate("cli.write.inspection_failed"));
    }
  } else {
    write_inspection_text(report, result, options.document.config, std::cout);
    write_diagnostics(result.source.diagnostics, options.document.config,
                      std::cout, log);
    if (!wrote_ok(std::cout)) {
      throw EnvironmentError(translate("cli.write.inspection_failed"));
    }
  }
  return exit_code_for(result);
}

} // namespace avui::cli
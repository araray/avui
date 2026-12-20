// Declarative command/keymap graph construction (AVUI-CFG-009/011/027/028,
// AVUI-CMD-001…004).
#include <avui/config/command_runtime.hpp>

#include <algorithm>
#include <set>
#include <tuple>
#include <utility>

#include <avui/core/state.hpp>
#include <avui/input/keys.hpp>
#include <avui/style/selector.hpp>
#include <avui/text/sanitize.hpp>

namespace avui::config {
namespace {

using json = nlohmann::json;

std::string error_message(std::string_view command_id,
                          std::string_view object_path,
                          std::string_view detail) {
  std::string message = "config.command-construction";
  if (!command_id.empty()) {
    message += ": command '" + std::string(command_id) + "'";
  }
  if (!object_path.empty()) {
    message += " at " + std::string(object_path);
  }
  return message + ": " + std::string(detail);
}

[[noreturn]] void fail(std::string_view command_id,
                       std::string_view object_path, std::string detail) {
  throw CommandConstructionError(std::string(command_id),
                                 std::string(object_path), std::move(detail));
}

std::string child_path(std::string_view base, std::string_view member) {
  return std::string(base) + "/" + std::string(member);
}

std::string command_reference(const json &value, std::string_view command_id,
                              std::string_view path) {
  if (!value.is_string()) {
    fail(command_id, path, "expected a command: reference");
  }
  const std::string reference = value.get<std::string>();
  if (reference.rfind("command:", 0) != 0 || reference.size() == 8) {
    fail(command_id, path, "expected a whole command: reference");
  }
  return reference.substr(8);
}

std::pair<std::string, std::string>
exclusive_state(std::string_view expression) {
  if (expression == "state:available" || expression == "state:unavailable" ||
      expression == "state:loading" || expression == "state:error") {
    return {"availability", std::string(expression.substr(6))};
  }
  if (expression == "state:enabled" || expression == "state:disabled") {
    return {"enablement", std::string(expression.substr(6))};
  }
  if (expression == "state:visible" || expression == "state:hidden" ||
      expression == "state:collapsed") {
    return {"visibility", std::string(expression.substr(6))};
  }
  return {};
}

commands::ContextPredicate state_predicate(std::string_view expression) {
  if (expression == "state:focused") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr;
    };
  }
  if (expression == "state:available") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->availability() == Availability::AVAILABLE;
    };
  }
  if (expression == "state:unavailable") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->availability() == Availability::UNAVAILABLE;
    };
  }
  if (expression == "state:loading") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->availability() == Availability::LOADING;
    };
  }
  if (expression == "state:error") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->availability() == Availability::ERROR;
    };
  }
  if (expression == "state:enabled") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->enablement() == Enablement::ENABLED;
    };
  }
  if (expression == "state:disabled") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->enablement() == Enablement::DISABLED;
    };
  }
  if (expression == "state:visible") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->visibility() == Visibility::VISIBLE;
    };
  }
  if (expression == "state:hidden") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->visibility() == Visibility::HIDDEN;
    };
  }
  if (expression == "state:collapsed") {
    return [](const commands::KeyContext &context) {
      return context.focused != nullptr &&
             context.focused->visibility() == Visibility::COLLAPSED;
    };
  }
  return {};
}

commands::ContextPredicate compile_when(std::string_view expression,
                                        std::string_view path,
                                        const RuntimeCommandServices &services,
                                        std::string &dimension,
                                        std::string &value) {
  if (expression.empty()) {
    return {};
  }
  if (commands::ContextPredicate predicate = state_predicate(expression)) {
    std::tie(dimension, value) = exclusive_state(expression);
    return predicate;
  }
  // Dot and hash introduce theme selectors. Unprefixed expressions retain
  // the focused tag query grammar, including comma conjunctions.
  const auto first = expression.find_first_not_of(" \t\r\n");
  if (first != std::string_view::npos &&
      (expression[first] == '.' || expression[first] == '#')) {
    auto style = avui::style::compile_selector(expression, services.tag_types);
    for (const auto &diagnostic : style.diagnostics) {
      if (diagnostic.severity == tags::DiagSeverity::Error) {
        fail({}, path, diagnostic.message);
      }
      if (services.diagnostic_sink) {
        services.diagnostic_sink(diagnostic.code + ": " + diagnostic.message);
      }
    }
    if (!style.ok()) {
      fail({}, path, "invalid focused selector");
    }
    auto selector = std::make_shared<avui::style::StyleSelector>(
        std::move(*style.selector));
    return [selector](const commands::KeyContext &context) {
      const auto *target = dynamic_cast<const tags::TaggableNode *>(context.focused);
      return target != nullptr && selector->matches(*target);
    };
  }
  tags::CompileResult compiled =
      tags::compile_widget_targeting(expression, services.tag_types);
  for (const tags::Diagnostic &diagnostic : compiled.diagnostics) {
    if (diagnostic.severity == tags::DiagSeverity::Error) {
      fail({}, path, diagnostic.message);
    }
    if (services.diagnostic_sink) {
      services.diagnostic_sink(diagnostic.code + ": " + diagnostic.message);
    }
  }
  if (!compiled.matcher.has_value()) {
    fail({}, path, "selector did not compile to a live matcher");
  }
  auto matcher = std::make_shared<tags::Matcher>(std::move(*compiled.matcher));
  return [matcher = std::move(matcher)](const commands::KeyContext &context) {
    if (context.focused == nullptr) {
      return false;
    }
    const auto *taggable =
        dynamic_cast<const tags::TaggableNode *>(context.focused);
    return taggable != nullptr && matcher->matches(*taggable);
  };
}

void reject_unknown_members(const json &declaration, std::string_view id,
                            std::string_view path) {
  static const std::set<std::string> members = {
      "agent", "args", "capabilities", "command", "description", "title"};
  for (auto member = declaration.begin(); member != declaration.end();
       ++member) {
    if (member.key().rfind("x-", 0) == 0) {
      continue;
    }
    if (members.count(member.key()) == 0) {
      fail(id, child_path(path, member.key()),
           "command declaration has no live adapter for this field");
    }
  }
}

commands::CommandExposure command_exposure(const json &declaration,
                                           std::string_view id,
                                           std::string_view object_path) {
  const auto agent = declaration.find("agent");
  if (agent == declaration.end()) {
    return commands::CommandExposure::local_only();
  }
  const std::string agent_path = child_path(object_path, "agent");
  if (!agent->is_object() || !agent->contains("exposure") ||
      !agent->at("exposure").is_string()) {
    fail(id, agent_path,
         "command agent exposure must be local, safe, or provider");
  }
  for (auto member = agent->begin(); member != agent->end(); ++member) {
    if (member.key() != "exposure" && member.key() != "provider") {
      fail(id, child_path(agent_path, member.key()),
           "command agent declaration contains an unknown field");
    }
  }
  const std::string exposure = agent->at("exposure").get<std::string>();
  if (exposure == "local" || exposure == "safe") {
    if (agent->contains("provider")) {
      fail(id, child_path(agent_path, "provider"),
           "local or safe command exposure cannot name a provider");
    }
    return exposure == "safe" ? commands::CommandExposure::safe()
                              : commands::CommandExposure::local_only();
  }
  if (exposure != "provider" || !agent->contains("provider") ||
      !agent->at("provider").is_string()) {
    fail(id, agent_path, "provider command exposure requires provider:<name>");
  }
  std::string provider = agent->at("provider").get<std::string>();
  if (provider.rfind("provider:", 0) != 0 || provider.size() == 9) {
    fail(id, child_path(agent_path, "provider"),
         "provider command exposure requires provider:<name>");
  }
  provider.erase(0, 9);
  try {
    return commands::CommandExposure::provider(std::move(provider));
  } catch (const commands::CommandError &error) {
    fail(id, agent_path, error.what());
  }
}

} // namespace

CommandConstructionError::CommandConstructionError(std::string command_id,
                                                   std::string object_path,
                                                   std::string detail)
    // Hostile configuration bytes are sanitized, never rejected, so the
    // typed construction failure always surfaces.
    : Error(
          text::sanitize(
              error_message(command_id, object_path, std::move(detail))), [&] {
        Error::Options options;
        options.code = "config.error";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      command_id_(std::move(command_id)), object_path_(std::move(object_path)) {
}

RuntimeCommandGraph::~RuntimeCommandGraph() {
  if (services_.keymap != nullptr) {
    for (auto binding = keymap_bindings_.rbegin();
         binding != keymap_bindings_.rend(); ++binding) {
      services_.keymap->remove_binding(*binding);
    }
  }
  if (services_.commands != nullptr) {
    for (auto alias = registered_aliases_.rbegin();
         alias != registered_aliases_.rend(); ++alias) {
      services_.commands->remove_alias(*alias);
    }
  }
}

std::unique_ptr<RuntimeCommandGraph>
instantiate_command_graph(const ConstructionPlan &plan,
                          RuntimeCommandServices services) {
  if (services.commands == nullptr) {
    fail({}, {}, "a live CommandRegistry is required");
  }
  if (!plan.value.is_object()) {
    fail({}, {}, "construction plan must be an object");
  }
  const auto declarations = plan.value.find("declarations");
  if (declarations == plan.value.end() || !declarations->is_object()) {
    fail({}, "/declarations", "plan declarations must be an object");
  }
  const auto command_declarations = declarations->find("commands");
  if (command_declarations == declarations->end() ||
      !command_declarations->is_object()) {
    fail({}, "/declarations/commands",
         "plan command declarations must be an object");
  }
  const auto order = plan.value.find("command_order");
  if (order == plan.value.end() || !order->is_array()) {
    fail({}, "/command_order", "plan command order must be an array");
  }

  auto graph = std::unique_ptr<RuntimeCommandGraph>(
      new RuntimeCommandGraph(std::move(services)));
  std::set<std::string> constructed;
  for (std::size_t index = 0; index < order->size(); ++index) {
    const std::string order_path = "/command_order/" + std::to_string(index);
    if (!(*order)[index].is_string()) {
      fail({}, order_path, "command order entry must be a string");
    }
    const std::string id = (*order)[index].get<std::string>();
    const auto declaration = command_declarations->find(id);
    if (declaration == command_declarations->end()) {
      fail(id, order_path, "command order names no declaration");
    }
    if (!constructed.insert(id).second) {
      fail(id, order_path, "duplicate command order entry");
    }
    const std::string object_path = "/declarations/commands/" + id;
    if (!declaration->is_object() || !declaration->contains("command")) {
      fail(id, object_path, "command declaration requires command");
    }
    reject_unknown_members(*declaration, id, object_path);
    const std::string target = command_reference(
        declaration->at("command"), id, child_path(object_path, "command"));
    json args = declaration->value("args", json::object());
    if (!args.is_object()) {
      fail(id, child_path(object_path, "args"),
           "fixed command arguments must be an object");
    }

    commands::CommandRegistry::AliasTargetResolver target_resolver;
    if (const auto widget = args.find("widget"); widget != args.end()) {
      if (!widget->is_string()) {
        fail(id, child_path(child_path(object_path, "args"), "widget"),
             "widget command target must be a string");
      }
      std::string widget_id = widget->get<std::string>();
      if (widget_id.rfind("widget:", 0) == 0) {
        widget_id.erase(0, 7);
      }
      if (graph->services_.widgets == nullptr ||
          graph->services_.widgets->find(widget_id) == nullptr) {
        fail(id, child_path(child_path(object_path, "args"), "widget"),
             "widget command target does not name a live widget");
      }
      RuntimeWidgetForest *forest = graph->services_.widgets;
      target_resolver = [forest, widget_id = std::move(widget_id)] {
        return static_cast<const events::Node *>(forest->find(widget_id));
      };
      args.erase(widget);
    }
    for (const std::string member : {"title", "description"}) {
      if (declaration->contains(member) &&
          !declaration->at(member).is_string()) {
        fail(id, child_path(object_path, member),
             "command metadata must be a string");
      }
    }
    const std::string title = declaration->value("title", id);
    const std::string description = declaration->value("description", "");
    commands::CommandExposure exposure =
        command_exposure(*declaration, id, object_path);
    std::vector<std::string> capabilities;
    if (const auto selected = declaration->find("capabilities");
        selected != declaration->end()) {
      if (!selected->is_array() ||
          std::any_of(selected->begin(), selected->end(),
                      [](const json &item) { return !item.is_string(); })) {
        fail(id, child_path(object_path, "capabilities"),
             "command capabilities must be a string array");
      }
      capabilities = selected->get<std::vector<std::string>>();
    }
    if (!graph->services_.commands->register_alias(
            id, target, std::move(args), std::move(target_resolver), title,
            description, std::move(exposure), std::move(capabilities))) {
      fail(id, object_path, "command alias ID is invalid or already declared");
    }
    graph->registered_aliases_.push_back(id);
    graph->command_order_.push_back(id);
  }
  if (constructed.size() != command_declarations->size()) {
    for (auto command = command_declarations->begin();
         command != command_declarations->end(); ++command) {
      if (constructed.count(command.key()) == 0) {
        fail(command.key(), "/declarations/commands/" + command.key(),
             "command declaration is absent from command_order");
      }
    }
  }
  for (const std::string &id : graph->command_order_) {
    std::string error;
    if (!graph->services_.commands->validate_alias(id, error)) {
      fail(id, "/declarations/commands/" + id, std::move(error));
    }
  }

  const auto keymaps = declarations->find("keymaps");
  if (keymaps == declarations->end() || !keymaps->is_array()) {
    fail({}, "/declarations/keymaps",
         "plan keymap declarations must be an array");
  }
  if (!keymaps->empty() && graph->services_.keymap == nullptr) {
    fail({}, "/declarations/keymaps", "a live Keymap is required");
  }
  for (std::size_t index = 0; index < keymaps->size(); ++index) {
    const json &declaration = (*keymaps)[index];
    const std::string path = "/declarations/keymaps/" + std::to_string(index);
    if (!declaration.is_object() || !declaration.contains("key") ||
        !declaration.at("key").is_string() ||
        !declaration.contains("command")) {
      fail({}, path, "keymap declaration requires key and command");
    }
    static const std::set<std::string> members = {"command", "key", "when"};
    for (auto member = declaration.begin(); member != declaration.end();
         ++member) {
      if (member.key().rfind("x-", 0) != 0 &&
          members.count(member.key()) == 0) {
        fail({}, child_path(path, member.key()),
             "keymap declaration has no live adapter for this field");
      }
    }
    commands::KeyBinding binding;
    binding.layer = commands::KeymapLayer::Application;
    try {
      binding.chord =
          input::parse_key_chord(declaration.at("key").get<std::string>());
    } catch (const input::KeyError &error) {
      fail({}, child_path(path, "key"), error.what());
    }
    binding.command = command_reference(declaration.at("command"), {},
                                        child_path(path, "command"));
    if (!graph->services_.commands->is_alias(binding.command) &&
        !graph->services_.commands->is_registered(binding.command)) {
      fail(binding.command, child_path(path, "command"),
           "reference is not a live command or declarative alias");
    }
    binding.provenance = path;
    if (const auto when = declaration.find("when"); when != declaration.end()) {
      if (!when->is_string()) {
        fail({}, child_path(path, "when"), "keymap selector must be a string");
      }
      binding.when =
          compile_when(when->get_ref<const std::string &>(),
                       child_path(path, "when"), graph->services_,
                       binding.exclusive_dimension, binding.exclusive_value);
    }
    const auto id =
        graph->services_.keymap->add_binding_tracked(std::move(binding));
    if (!id.has_value()) {
      const std::string key = declaration.at("key").get<std::string>();
      if (commands::Keymap::is_emergency(input::parse_key_chord(key))) {
        fail({}, child_path(path, "key"),
             "reserved emergency chord cannot be rebound");
      }
      const auto &conflicts = graph->services_.keymap->conflicts();
      fail({}, child_path(path, "key"),
           conflicts.empty() ? "keymap binding was rejected"
                             : conflicts.back().message());
    }
    graph->keymap_bindings_.push_back(*id);
  }
  return graph;
}

} // namespace avui::config

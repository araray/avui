// commands/commands.hpp implementation (§5.6.7, AVUI-CMD-001/002).
#include <avui/commands/commands.hpp>

#include <algorithm>
#include <set>

namespace avui::commands {

bool valid_command_id(std::string_view id) {
  // Dotted lowercase segments, same discipline as Schema 5.3 event types.
  if (id.empty() || id.front() == '.' || id.back() == '.') {
    return false;
  }
  if (id.find('.') == std::string_view::npos) {
    return false; // namespaced: at least one dot
  }
  for (const char c : id) {
    const bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                    c == '_' || c == '.';
    if (!ok) {
      return false;
    }
  }
  return id.find("..") == std::string_view::npos;
}

bool valid_command_alias_id(std::string_view id) {
  if (id.empty() || id.size() > 128 ||
      !((id.front() >= 'A' && id.front() <= 'Z') ||
        (id.front() >= 'a' && id.front() <= 'z'))) {
    return false;
  }
  for (const char byte : id) {
    const bool valid = (byte >= 'A' && byte <= 'Z') ||
                       (byte >= 'a' && byte <= 'z') ||
                       (byte >= '0' && byte <= '9') || byte == '.' ||
                       byte == '_' || byte == '/' || byte == '-';
    if (!valid) {
      return false;
    }
  }
  return true;
}

bool valid_capability_id(std::string_view id) {
  if (id.empty() || id.size() > 32 || id.front() == '.' || id.back() == '.' ||
      id.find("..") != std::string_view::npos) {
    return false;
  }
  for (const char byte : id) {
    const bool valid = (byte >= 'a' && byte <= 'z') ||
                       (byte >= '0' && byte <= '9') || byte == '.' ||
                       byte == '_' || byte == '-';
    if (!valid) {
      return false;
    }
  }
  return true;
}

namespace {

[[noreturn]] void fail_arg(const std::string &field, const std::string &what) {
  throw CommandError("command argument '" + field + "': " + what);
}

bool kind_matches(ArgKind kind, const nlohmann::json &value) {
  switch (kind) {
  case ArgKind::String:
    return value.is_string();
  case ArgKind::Integer:
    return value.is_number_integer();
  case ArgKind::Number:
    return value.is_number();
  case ArgKind::Boolean:
    return value.is_boolean();
  case ArgKind::Object:
    return value.is_object();
  case ArgKind::Array:
    return value.is_array();
  case ArgKind::Any:
    return true;
  }
  return false;
}

const char *kind_name(ArgKind kind) {
  switch (kind) {
  case ArgKind::String:
    return "string";
  case ArgKind::Integer:
    return "integer";
  case ArgKind::Number:
    return "number";
  case ArgKind::Boolean:
    return "boolean";
  case ArgKind::Object:
    return "object";
  case ArgKind::Array:
    return "array";
  case ArgKind::Any:
    return "any";
  }
  return "any";
}

} // namespace

void validate_args(const std::vector<ArgField> &schema,
                   const nlohmann::json &args) {
  if (schema.empty()) {
    if (!args.is_null() && !(args.is_object() && args.empty())) {
      throw CommandError("command takes no arguments");
    }
    return;
  }
  if (!args.is_object()) {
    throw CommandError("command arguments must be a JSON object");
  }
  for (const auto &item : args.items()) {
    const std::string &key = item.key();
    const nlohmann::json &value = item.value();
    const auto it =
        std::find_if(schema.begin(), schema.end(),
                     [&](const ArgField &f) { return f.name == key; });
    if (it == schema.end()) {
      fail_arg(key, "unknown argument");
    }
    if (!kind_matches(it->kind, value)) {
      fail_arg(key, std::string("expected ") + kind_name(it->kind));
    }
  }
  for (const ArgField &f : schema) {
    if (f.required && !args.contains(f.name)) {
      fail_arg(f.name, "required argument missing");
    }
  }
}

CommandResult CommandResult::completed(nlohmann::json value) {
  CommandResult r;
  r.status = CommandStatus::Completed;
  r.value = std::move(value);
  return r;
}
CommandResult CommandResult::failed(std::string error) {
  CommandResult r;
  r.status = CommandStatus::Failed;
  r.error = std::move(error);
  return r;
}
CommandResult CommandResult::pending() {
  CommandResult r;
  r.status = CommandStatus::Pending;
  return r;
}

const char *to_string(CommandExposureKind value) noexcept {
  switch (value) {
  case CommandExposureKind::Local:
    return "local";
  case CommandExposureKind::Safe:
    return "safe";
  case CommandExposureKind::Provider:
    return "provider";
  }
  return "local";
}

void CommandExposure::validate() const {
  switch (kind) {
  case CommandExposureKind::Local:
  case CommandExposureKind::Safe:
    if (!provider_id.empty()) {
      throw CommandError(
          "local/safe command exposure must not name a provider");
    }
    return;
  case CommandExposureKind::Provider:
    if (!valid_command_alias_id(provider_id)) {
      throw CommandError(
          "provider command exposure requires a valid provider ID");
    }
    return;
  }
  throw CommandError("command exposure kind is invalid");
}

CommandExposure CommandExposure::local_only() { return {}; }

CommandExposure CommandExposure::safe() {
  CommandExposure result;
  result.kind = CommandExposureKind::Safe;
  return result;
}

CommandExposure CommandExposure::provider(std::string provider_id) {
  CommandExposure result;
  result.kind = CommandExposureKind::Provider;
  result.provider_id = std::move(provider_id);
  result.validate();
  return result;
}

bool CommandRegistry::register_command(std::string id, std::string title,
                                       std::vector<ArgField> arg_schema,
                                       CommandExposure exposure,
                                       std::vector<std::string> capabilities) {
  const std::set<std::string> unique_capabilities(capabilities.begin(),
                                                  capabilities.end());
  if (!valid_command_id(id) || is_registered(id) || capabilities.size() > 64 ||
      unique_capabilities.size() != capabilities.size() ||
      std::any_of(
          capabilities.begin(), capabilities.end(),
          [](const std::string &item) { return !valid_capability_id(item); })) {
    return false;
  }
  try {
    exposure.validate();
  } catch (const CommandError &) {
    return false;
  }
  const std::string admission_id = id;
  const std::vector<ArgField> admission_schema = arg_schema;
  const CommandExposure admission_exposure = exposure;
  commands_.push_back(Metadata{std::move(id), std::move(title),
                               std::move(arg_schema), std::move(exposure),
                               std::move(capabilities)});
  {
    std::lock_guard<std::mutex> lock(admission_mutex_);
    admission_commands_.insert_or_assign(
        admission_id, AdmissionCommand{admission_schema, admission_exposure});
  }
  return true;
}

bool CommandRegistry::is_registered(std::string_view id) const {
  return lookup(id) != nullptr;
}

const CommandRegistry::Metadata *
CommandRegistry::lookup(std::string_view id) const {
  for (const Metadata &m : commands_) {
    if (m.id == id) {
      return &m;
    }
  }
  return nullptr;
}

const CommandRegistry::AliasEntry *
CommandRegistry::lookup_alias_entry(std::string_view id) const {
  const auto found =
      std::find_if(aliases_.begin(), aliases_.end(),
                   [id](const auto &alias) { return alias.metadata.id == id; });
  return found == aliases_.end() ? nullptr : &*found;
}

bool CommandRegistry::register_alias(std::string id, std::string target,
                                     nlohmann::json fixed_args,
                                     AliasTargetResolver target_resolver,
                                     std::string title, std::string description,
                                     CommandExposure exposure,
                                     std::vector<std::string> capabilities) {
  const std::set<std::string> unique_capabilities(capabilities.begin(),
                                                  capabilities.end());
  if (!valid_command_alias_id(id) || target.empty() || is_alias(id) ||
      (!fixed_args.is_null() && !fixed_args.is_object()) ||
      capabilities.size() > 64 ||
      unique_capabilities.size() != capabilities.size() ||
      std::any_of(
          capabilities.begin(), capabilities.end(),
          [](const std::string &item) { return !valid_capability_id(item); })) {
    return false;
  }
  try {
    exposure.validate();
  } catch (const CommandError &) {
    return false;
  }
  if (fixed_args.is_null()) {
    fixed_args = nlohmann::json::object();
  }
  const std::string admission_id = id;
  const std::string admission_target = target;
  const nlohmann::json admission_args = fixed_args;
  const CommandExposure admission_exposure = exposure;
  aliases_.push_back(AliasEntry{
      AliasMetadata{std::move(id), std::move(target), std::move(title),
                    std::move(description), std::move(fixed_args),
                    std::move(exposure), std::move(capabilities)},
      std::move(target_resolver)});
  {
    std::lock_guard<std::mutex> lock(admission_mutex_);
    admission_aliases_.insert_or_assign(
        admission_id,
        AdmissionAlias{admission_target, admission_args, admission_exposure});
  }
  return true;
}

bool CommandRegistry::remove_alias(std::string_view id) {
  const auto found =
      std::find_if(aliases_.begin(), aliases_.end(),
                   [id](const auto &alias) { return alias.metadata.id == id; });
  if (found == aliases_.end()) {
    return false;
  }
  {
    std::lock_guard<std::mutex> lock(admission_mutex_);
    admission_aliases_.erase(std::string(id));
  }
  aliases_.erase(found);
  return true;
}

bool CommandRegistry::is_alias(std::string_view id) const {
  return lookup_alias_entry(id) != nullptr;
}

const CommandRegistry::AliasMetadata *
CommandRegistry::alias_metadata(std::string_view id) const {
  const AliasEntry *alias = lookup_alias_entry(id);
  return alias == nullptr ? nullptr : &alias->metadata;
}

std::vector<CommandRegistry::AliasMetadata>
CommandRegistry::alias_metadata() const {
  std::vector<AliasMetadata> output;
  output.reserve(aliases_.size());
  for (const AliasEntry &alias : aliases_) {
    output.push_back(alias.metadata);
  }
  return output;
}

std::optional<CommandRegistry::ResolvedInvocation>
CommandRegistry::resolve_invocation(std::string_view id, nlohmann::json args,
                                    CommandContext context,
                                    std::string &error) const {
  std::vector<const AliasEntry *> chain;
  std::set<std::string> visited;
  std::string target(id);
  while (const AliasEntry *alias = lookup_alias_entry(target)) {
    if (!visited.insert(target).second) {
      error = "declarative command alias cycle at '" + target + "'";
      return std::nullopt;
    }
    chain.push_back(alias);
    target = alias->metadata.target;
    if (chain.size() > aliases_.size()) {
      error = "declarative command alias chain exceeds its bound";
      return std::nullopt;
    }
  }
  if (lookup(target) == nullptr) {
    error = "unregistered command '" + target + "'";
    return std::nullopt;
  }

  if (!chain.empty()) {
    if (!args.is_null() && !args.is_object()) {
      error = "declarative command invocation arguments must be an "
              "object";
      return std::nullopt;
    }
    nlohmann::json merged = nlohmann::json::object();
    // Inner declarations provide defaults; outer declarations override
    // them, and invocation-time arguments are the final override.
    for (auto alias = chain.rbegin(); alias != chain.rend(); ++alias) {
      merged.update((*alias)->metadata.fixed_args);
      if ((*alias)->target_resolver) {
        const events::Node *resolved = (*alias)->target_resolver();
        if (resolved == nullptr) {
          error = "declarative command alias '" + (*alias)->metadata.id +
                  "' target is unavailable";
          return std::nullopt;
        }
        context.target = resolved;
      }
    }
    if (args.is_object()) {
      merged.update(args);
    }
    args = std::move(merged);
  }
  return ResolvedInvocation{std::move(target), std::move(args),
                            std::move(context)};
}

bool CommandRegistry::validate_alias(std::string_view id,
                                     std::string &error) const {
  if (!is_alias(id)) {
    error = "no declarative command alias '" + std::string(id) + "'";
    return false;
  }
  auto resolved = resolve_invocation(id, nullptr, CommandContext{}, error);
  if (!resolved.has_value()) {
    return false;
  }
  try {
    validate_args(lookup(resolved->command_id)->arg_schema, resolved->args);
  } catch (const CommandError &exception) {
    error = exception.what();
    return false;
  }
  error.clear();
  return true;
}

bool CommandRegistry::validate_invocation(std::string_view id,
                                          const nlohmann::json &args,
                                          std::string &error) const {
  auto resolved = resolve_invocation(id, args, CommandContext{}, error);
  if (!resolved.has_value()) {
    return false;
  }
  try {
    validate_args(lookup(resolved->command_id)->arg_schema, resolved->args);
  } catch (const CommandError &exception) {
    error = exception.what();
    return false;
  }
  error.clear();
  return true;
}

std::vector<std::string>
CommandRegistry::effective_capabilities(std::string_view id) const {
  std::vector<std::string> output;
  std::set<std::string> visited;
  std::string target(id);
  while (const AliasEntry *alias = lookup_alias_entry(target)) {
    if (!visited.insert(target).second) {
      throw CommandError("declarative command alias cycle at '" + target + "'");
    }
    for (const std::string &capability : alias->metadata.capabilities) {
      if (std::find(output.begin(), output.end(), capability) == output.end()) {
        output.push_back(capability);
      }
    }
    target = alias->metadata.target;
    if (visited.size() > aliases_.size()) {
      throw CommandError("declarative command alias chain exceeds its bound");
    }
  }
  const Metadata *metadata = lookup(target);
  if (metadata == nullptr) {
    throw CommandError("unregistered command '" + target + "'");
  }
  for (const std::string &capability : metadata->capabilities) {
    if (std::find(output.begin(), output.end(), capability) == output.end()) {
      output.push_back(capability);
    }
  }
  return output;
}

CommandInvocationPlan
CommandRegistry::prepare_invocation(std::string_view id,
                                    const nlohmann::json &args) const {
  std::string error;
  auto resolved = resolve_invocation(id, args, CommandContext{}, error);
  if (!resolved.has_value()) {
    throw CommandError(error);
  }
  const Metadata *metadata = lookup(resolved->command_id);
  validate_args(metadata->arg_schema, resolved->args);
  nlohmann::json effective =
      resolved->args.is_null() ? nlohmann::json::object() : resolved->args;
  if (!effective.is_object()) {
    throw CommandError("command arguments must be a JSON object");
  }
  nlohmann::json redacted = effective;
  for (const ArgField &field : metadata->arg_schema) {
    if (field.sensitive && redacted.contains(field.name)) {
      redacted[field.name] = "[REDACTED]";
    }
  }
  return CommandInvocationPlan{std::move(effective), std::move(redacted),
                               effective_capabilities(id)};
}

bool CommandRegistry::set_agent_exposure(std::string_view id,
                                         CommandExposure exposure) {
  try {
    exposure.validate();
  } catch (const CommandError &) {
    return false;
  }
  const auto alias = std::find_if(
      aliases_.begin(), aliases_.end(),
      [id](const AliasEntry &entry) { return entry.metadata.id == id; });
  if (alias != aliases_.end()) {
    {
      std::lock_guard<std::mutex> lock(admission_mutex_);
      const auto found = admission_aliases_.find(std::string(id));
      if (found == admission_aliases_.end()) {
        return false;
      }
      found->second.exposure = exposure;
    }
    alias->metadata.exposure = std::move(exposure);
    return true;
  }
  const auto command = std::find_if(
      commands_.begin(), commands_.end(),
      [id](const Metadata &metadata) { return metadata.id == id; });
  if (command == commands_.end()) {
    return false;
  }
  {
    std::lock_guard<std::mutex> lock(admission_mutex_);
    const auto found = admission_commands_.find(std::string(id));
    if (found == admission_commands_.end()) {
      return false;
    }
    found->second.exposure = exposure;
  }
  command->exposure = std::move(exposure);
  return true;
}

AgentInvocationPlan
CommandRegistry::prepare_agent_invocation(std::string_view id,
                                          const nlohmann::json &args) const {
  std::lock_guard<std::mutex> lock(admission_mutex_);
  const std::string public_id(id);
  const auto public_alias = admission_aliases_.find(public_id);
  const auto public_command = admission_commands_.find(public_id);
  if (public_alias == admission_aliases_.end() &&
      public_command == admission_commands_.end()) {
    throw CommandError("unregistered command '" + public_id + "'");
  }
  const CommandExposure exposure = public_alias != admission_aliases_.end()
                                       ? public_alias->second.exposure
                                       : public_command->second.exposure;
  exposure.validate();
  if (exposure.kind == CommandExposureKind::Local) {
    throw CommandError("command '" + public_id + "' is not agent-exposable");
  }

  std::vector<const AdmissionAlias *> chain;
  std::set<std::string> visited;
  std::string target = public_id;
  for (;;) {
    const auto alias = admission_aliases_.find(target);
    if (alias == admission_aliases_.end()) {
      break;
    }
    if (!visited.insert(target).second) {
      throw CommandError("declarative command alias cycle at '" + target + "'");
    }
    chain.push_back(&alias->second);
    target = alias->second.target;
    if (chain.size() > admission_aliases_.size()) {
      throw CommandError("declarative command alias chain exceeds its bound");
    }
  }
  const auto command = admission_commands_.find(target);
  if (command == admission_commands_.end()) {
    throw CommandError("unregistered command '" + target + "'");
  }

  nlohmann::json effective = args;
  if (!chain.empty()) {
    if (!effective.is_null() && !effective.is_object()) {
      throw CommandError(
          "declarative command invocation arguments must be an object");
    }
    nlohmann::json merged = nlohmann::json::object();
    for (auto alias = chain.rbegin(); alias != chain.rend(); ++alias) {
      merged.update((*alias)->fixed_args);
    }
    if (effective.is_object()) {
      merged.update(effective);
    }
    effective = std::move(merged);
  }
  validate_args(command->second.arg_schema, effective);
  nlohmann::json redacted = effective;
  if (redacted.is_null()) {
    redacted = nlohmann::json::object();
  }
  for (const ArgField &field : command->second.arg_schema) {
    if (field.sensitive && redacted.contains(field.name)) {
      redacted[field.name] = "[REDACTED]";
    }
  }
  return AgentInvocationPlan{exposure, std::move(effective),
                             std::move(redacted)};
}

std::uint64_t CommandRegistry::add_handler(std::string command_id,
                                           HandlerTier tier,
                                           std::string scope_id,
                                           EnabledPredicate enabled,
                                           CommandHandler handler,
                                           DisabledReason disabled_reason) {
  if (!handler) {
    throw CommandError("command handler must be callable");
  }
  const std::uint64_t id = next_handler_id_++;
  handlers_.emplace_back(std::move(command_id),
                         HandlerEntry{id, tier, std::move(scope_id),
                                      std::move(enabled), std::move(handler),
                                      std::move(disabled_reason)});
  return id;
}

bool CommandRegistry::remove_handler(std::uint64_t handler_id) {
  const auto it = std::find_if(handlers_.begin(), handlers_.end(),
                               [handler_id](const auto &entry) {
                                 return entry.second.id == handler_id;
                               });
  if (it == handlers_.end()) {
    return false;
  }
  handlers_.erase(it);
  return true;
}

bool CommandRegistry::tier_matches(const HandlerEntry &h,
                                   const CommandContext &ctx) const {
  if (!h.scope_id.empty()) {
    switch (h.tier) {
    case HandlerTier::Application:
      break; // application-global: no scope narrowing
    case HandlerTier::ViewScope:
      if (h.scope_id != ctx.view_id && h.scope_id != ctx.scope_id) {
        return false;
      }
      break;
    case HandlerTier::WidgetLocal:
      if (ctx.target == nullptr || h.scope_id != ctx.target->id()) {
        return false;
      }
      break;
    }
  }
  return true;
}

bool CommandRegistry::is_enabled(std::string_view id,
                                 const CommandContext &ctx) const {
  return query_enablement(id, ctx).enabled;
}

EnablementResult
CommandRegistry::query_enablement(std::string_view id,
                                  const CommandContext &ctx) const {
  std::string error;
  auto resolved = resolve_invocation(id, nullptr, ctx, error);
  if (!resolved.has_value()) {
    return {false, error.empty() ? "command is unregistered" : error};
  }
  // Precedence application-global → view/scope → widget-local (§5.6.7);
  // predicates only — handlers never execute here (AVUI-CMD-002).
  static constexpr HandlerTier order[] = {HandlerTier::Application,
                                          HandlerTier::ViewScope,
                                          HandlerTier::WidgetLocal};
  bool has_handler = false;
  bool has_scope_match = false;
  std::string reason;
  const auto handlers = handlers_;
  for (const HandlerTier tier : order) {
    for (const auto &[cmd, h] : handlers) {
      if (cmd != resolved->command_id || h.tier != tier) {
        continue;
      }
      has_handler = true;
      if (!tier_matches(h, resolved->context)) {
        continue;
      }
      has_scope_match = true;
      try {
        if (!h.enabled || h.enabled(resolved->context)) {
          return {true, {}};
        }
        if (reason.empty() && h.disabled_reason) {
          reason = h.disabled_reason(resolved->context);
        }
      } catch (const std::exception &) {
        if (reason.empty()) {
          reason = "enablement check failed";
        }
      } catch (...) {
        if (reason.empty()) {
          reason = "enablement check failed";
        }
      }
    }
  }
  if (!reason.empty()) {
    return {false, std::move(reason)};
  }
  if (!has_handler) {
    return {false, "no handler registered"};
  }
  if (!has_scope_match) {
    return {false, "wrong focus scope"};
  }
  return {false, "command unavailable"};
}

Event CommandRegistry::emit_command_event(std::string type,
                                          std::string_view command_id,
                                          const std::string &correlation_id,
                                          nlohmann::json extra) {
  nlohmann::json payload = {{"command", std::string(command_id)},
                            {"correlation", correlation_id}};
  if (!extra.is_null()) {
    payload.update(extra);
  }
  Event e = emitter_.emit(std::move(type), std::move(payload), std::nullopt,
                          EventPhase::Direct, {}, correlation_id);
  const auto sink = sink_;
  if (sink) {
    sink(e);
  }
  const auto observers = observers_;
  for (const auto &[observer_id, observer] : observers) {
    (void)observer_id;
    observer(e);
  }
  return e;
}

std::uint64_t
CommandRegistry::add_observer(std::function<void(const Event &)> observer) {
  if (!observer) {
    throw CommandError("command observer must be callable");
  }
  const std::uint64_t id = next_observer_id_++;
  observers_.emplace_back(id, std::move(observer));
  return id;
}

bool CommandRegistry::remove_observer(std::uint64_t observer_id) {
  for (auto it = observers_.begin(); it != observers_.end(); ++it) {
    if (it->first == observer_id) {
      observers_.erase(it);
      return true;
    }
  }
  return false;
}

CommandResult CommandRegistry::invoke(std::string_view id, nlohmann::json args,
                                      CommandContext ctx) {
  CommandResult result;
  const std::string public_id(id);
  std::string resolution_error;
  auto resolved =
      resolve_invocation(id, std::move(args), std::move(ctx), resolution_error);
  if (!resolved.has_value()) {
    result.status = CommandStatus::Unknown;
    result.error = std::move(resolution_error);
    return result;
  }
  const Metadata *meta = lookup(resolved->command_id);
  ctx = std::move(resolved->context);

  // Correlation/trace ID: inherited from the triggering context or
  // assigned deterministically from the registry's own domain.
  if (ctx.trace_id.empty()) {
    ctx.trace_id = "cmd-" + std::to_string(++correlation_counter_);
  }
  const std::string correlation = ctx.trace_id;
  result.correlation_id = correlation;
  ctx.args = std::move(resolved->args);

  try {
    validate_args(meta->arg_schema, ctx.args);
  } catch (const CommandError &ex) {
    result.status = CommandStatus::Failed;
    result.error = ex.what();
    emit_command_event("command.failed", public_id, correlation,
                       {{"error", result.error}});
    return result;
  }

  // First enabled handler in precedence order wins (§5.6.7).
  static constexpr HandlerTier order[] = {HandlerTier::Application,
                                          HandlerTier::ViewScope,
                                          HandlerTier::WidgetLocal};
  const auto handlers = handlers_;
  const HandlerEntry *selected = nullptr;
  for (const HandlerTier tier : order) {
    for (const auto &[cmd, h] : handlers) {
      if (cmd != resolved->command_id || h.tier != tier ||
          !tier_matches(h, ctx)) {
        continue;
      }
      if (!h.enabled || h.enabled(ctx)) {
        selected = &h;
        break;
      }
    }
    if (selected != nullptr) {
      break;
    }
  }
  if (selected == nullptr) {
    result.status = CommandStatus::Disabled;
    result.error = "no enabled handler for '" + public_id + "'";
    return result; // no command.invoked: nothing was invoked
  }

  // Record a redacted projection while the handler keeps the original
  // typed values. Target privacy is authoritative even when compatible
  // metadata was pre-registered without a sensitivity annotation.
  nlohmann::json recorded_args = ctx.args;
  for (const ArgField &field : meta->arg_schema) {
    if (field.sensitive && recorded_args.contains(field.name)) {
      recorded_args[field.name] = "[REDACTED]";
    }
  }
  if (ctx.target != nullptr && ctx.target->redacts_text_input() &&
      recorded_args.contains("text")) {
    recorded_args["text"] = "[REDACTED]";
  }
  emit_command_event("command.invoked", public_id, correlation,
                     {{"args", std::move(recorded_args)}});

  CommandResult handler_result;
  try {
    handler_result = selected->handler(ctx);
  } catch (const std::exception &ex) {
    handler_result = CommandResult::failed(ex.what());
  } catch (...) {
    handler_result = CommandResult::failed("unknown handler exception");
  }
  handler_result.correlation_id = correlation;

  switch (handler_result.status) {
  case CommandStatus::Completed:
    emit_command_event("command.completed", public_id, correlation,
                       {{"result", handler_result.value}});
    break;
  case CommandStatus::Pending:
    pending_.push_back(PendingInvocation{public_id, correlation, {}});
    break;
  case CommandStatus::Cancelled:
    emit_command_event("command.cancelled", public_id, correlation,
                       {{"reason", handler_result.error}});
    break;
  default:
    emit_command_event("command.failed", public_id, correlation,
                       {{"error", handler_result.error}});
    break;
  }
  return handler_result;
}

bool CommandRegistry::observe_pending(
    const std::string &correlation_id,
    std::function<void(const CommandResult &)> observer) {
  if (!observer) {
    throw CommandError("pending command observer must be callable");
  }
  const auto found = std::find_if(
      pending_.begin(), pending_.end(), [&](const PendingInvocation &pending) {
        return pending.correlation_id == correlation_id;
      });
  if (found == pending_.end() || found->observer) {
    return false;
  }
  found->observer = std::move(observer);
  return true;
}

bool CommandRegistry::complete(const std::string &correlation_id,
                               CommandResult result) {
  const auto it = std::find_if(pending_.begin(), pending_.end(),
                               [&](const PendingInvocation &p) {
                                 return p.correlation_id == correlation_id;
                               });
  if (it == pending_.end()) {
    return false;
  }
  const std::string id = it->command_id;
  auto observer = std::move(it->observer);
  pending_.erase(it);
  result.correlation_id = correlation_id;
  if (result.status == CommandStatus::Completed) {
    emit_command_event("command.completed", id, correlation_id,
                       {{"result", result.value}});
  } else {
    emit_command_event("command.failed", id, correlation_id,
                       {{"error", result.error}});
  }
  if (observer) {
    try {
      observer(result);
    } catch (...) {
    }
  }
  return true;
}

bool CommandRegistry::cancel(const std::string &correlation_id,
                             std::string reason) {
  const auto it = std::find_if(pending_.begin(), pending_.end(),
                               [&](const PendingInvocation &p) {
                                 return p.correlation_id == correlation_id;
                               });
  if (it == pending_.end()) {
    return false;
  }
  const std::string id = it->command_id;
  auto observer = std::move(it->observer);
  pending_.erase(it);
  CommandResult result;
  result.status = CommandStatus::Cancelled;
  result.error = reason;
  result.correlation_id = correlation_id;
  emit_command_event("command.cancelled", id, correlation_id,
                     {{"reason", reason}});
  if (observer) {
    try {
      observer(result);
    } catch (...) {
    }
  }
  return true;
}

} // namespace avui::commands

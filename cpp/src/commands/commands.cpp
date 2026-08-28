// commands/commands.hpp implementation (§5.6.7, AVUI-CMD-001/002).
#include <avui/commands/commands.hpp>

#include <algorithm>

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

namespace {

[[noreturn]] void fail_arg(const std::string& field, const std::string& what) {
    throw CommandError("command argument '" + field + "': " + what);
}

bool kind_matches(ArgKind kind, const nlohmann::json& value) {
    switch (kind) {
    case ArgKind::String: return value.is_string();
    case ArgKind::Integer: return value.is_number_integer();
    case ArgKind::Number: return value.is_number();
    case ArgKind::Boolean: return value.is_boolean();
    case ArgKind::Object: return value.is_object();
    case ArgKind::Array: return value.is_array();
    case ArgKind::Any: return true;
    }
    return false;
}

const char* kind_name(ArgKind kind) {
    switch (kind) {
    case ArgKind::String: return "string";
    case ArgKind::Integer: return "integer";
    case ArgKind::Number: return "number";
    case ArgKind::Boolean: return "boolean";
    case ArgKind::Object: return "object";
    case ArgKind::Array: return "array";
    case ArgKind::Any: return "any";
    }
    return "any";
}

} // namespace

void validate_args(const std::vector<ArgField>& schema,
                   const nlohmann::json& args) {
    if (schema.empty()) {
        if (!args.is_null() && !(args.is_object() && args.empty())) {
            throw CommandError("command takes no arguments");
        }
        return;
    }
    if (!args.is_object()) {
        throw CommandError("command arguments must be a JSON object");
    }
    for (const auto& [key, value] : args.items()) {
        const auto it =
            std::find_if(schema.begin(), schema.end(),
                         [&](const ArgField& f) { return f.name == key; });
        if (it == schema.end()) {
            fail_arg(key, "unknown argument");
        }
        if (!kind_matches(it->kind, value)) {
            fail_arg(key, std::string("expected ") + kind_name(it->kind));
        }
    }
    for (const ArgField& f : schema) {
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

bool CommandRegistry::register_command(std::string id, std::string title,
                                       std::vector<ArgField> arg_schema) {
    if (!valid_command_id(id) || is_registered(id)) {
        return false;
    }
    commands_.push_back(
        Metadata{std::move(id), std::move(title), std::move(arg_schema)});
    return true;
}

bool CommandRegistry::is_registered(std::string_view id) const {
    return lookup(id) != nullptr;
}

const CommandRegistry::Metadata*
CommandRegistry::lookup(std::string_view id) const {
    for (const Metadata& m : commands_) {
        if (m.id == id) {
            return &m;
        }
    }
    return nullptr;
}

std::uint64_t CommandRegistry::add_handler(std::string command_id,
                                           HandlerTier tier,
                                           std::string scope_id,
                                           EnabledPredicate enabled,
                                           CommandHandler handler) {
    const std::uint64_t id = next_handler_id_++;
    handlers_.emplace_back(std::move(command_id),
                           HandlerEntry{id, tier, std::move(scope_id),
                                        std::move(enabled),
                                        std::move(handler)});
    return id;
}

bool CommandRegistry::remove_handler(std::uint64_t handler_id) {
    const auto it = std::find_if(
        handlers_.begin(), handlers_.end(), [handler_id](const auto& entry) {
            return entry.second.id == handler_id;
        });
    if (it == handlers_.end()) {
        return false;
    }
    handlers_.erase(it);
    return true;
}

bool CommandRegistry::tier_matches(const HandlerEntry& h,
                                   const CommandContext& ctx) const {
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
                                 const CommandContext& ctx) const {
    if (!is_registered(id)) {
        return false;
    }
    // Precedence application-global → view/scope → widget-local (§5.6.7);
    // predicates only — handlers never execute here (AVUI-CMD-002).
    static constexpr HandlerTier order[] = {HandlerTier::Application,
                                            HandlerTier::ViewScope,
                                            HandlerTier::WidgetLocal};
    for (const HandlerTier tier : order) {
        for (const auto& [cmd, h] : handlers_) {
            if (cmd != id || h.tier != tier || !tier_matches(h, ctx)) {
                continue;
            }
            if (!h.enabled || h.enabled(ctx)) {
                return true;
            }
        }
    }
    return false;
}

Event CommandRegistry::emit_command_event(std::string type,
                                          std::string_view command_id,
                                          const std::string& correlation_id,
                                          nlohmann::json extra) {
    nlohmann::json payload = {{"command", std::string(command_id)},
                              {"correlation", correlation_id}};
    if (!extra.is_null()) {
        payload.update(extra);
    }
    Event e = emitter_.emit(std::move(type), std::move(payload), std::nullopt,
                            EventPhase::Direct);
    e.trace_id = correlation_id; // correlation/trace ID (AVUI-CMD-001)
    if (sink_) {
        sink_(e);
    }
    for (const auto& [observer_id, observer] : observers_) {
        (void)observer_id;
        observer(e);
    }
    return e;
}

std::uint64_t CommandRegistry::add_observer(
    std::function<void(const Event&)> observer) {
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
    const Metadata* meta = lookup(id);
    if (meta == nullptr) {
        result.status = CommandStatus::Unknown;
        result.error = "unregistered command '" + std::string(id) + "'";
        return result;
    }

    // Correlation/trace ID: inherited from the triggering context or
    // assigned deterministically from the registry's own domain.
    if (ctx.trace_id.empty()) {
        ctx.trace_id = "cmd-" + std::to_string(++correlation_counter_);
    }
    const std::string correlation = ctx.trace_id;
    result.correlation_id = correlation;
    ctx.args = std::move(args);

    try {
        validate_args(meta->arg_schema, ctx.args);
    } catch (const CommandError& ex) {
        result.status = CommandStatus::Failed;
        result.error = ex.what();
        emit_command_event("command.failed", id, correlation,
                           {{"error", result.error}});
        return result;
    }

    // First enabled handler in precedence order wins (§5.6.7).
    static constexpr HandlerTier order[] = {HandlerTier::Application,
                                            HandlerTier::ViewScope,
                                            HandlerTier::WidgetLocal};
    const HandlerEntry* selected = nullptr;
    for (const HandlerTier tier : order) {
        for (const auto& [cmd, h] : handlers_) {
            if (cmd != id || h.tier != tier || !tier_matches(h, ctx)) {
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
        result.error = "no enabled handler for '" + std::string(id) + "'";
        return result; // no command.invoked: nothing was invoked
    }

    // Record a redacted projection while the handler keeps the original
    // typed values. Target privacy is authoritative even when compatible
    // metadata was pre-registered without a sensitivity annotation.
    nlohmann::json recorded_args = ctx.args;
    for (const ArgField& field : meta->arg_schema) {
        if (field.sensitive && recorded_args.contains(field.name)) {
            recorded_args[field.name] = "[REDACTED]";
        }
    }
    if (ctx.target != nullptr && ctx.target->redacts_text_input() &&
        recorded_args.contains("text")) {
        recorded_args["text"] = "[REDACTED]";
    }
    emit_command_event("command.invoked", id, correlation,
                       {{"args", std::move(recorded_args)}});

    CommandResult handler_result;
    try {
        handler_result = selected->handler(ctx);
    } catch (const std::exception& ex) {
        handler_result = CommandResult::failed(ex.what());
    } catch (...) {
        handler_result = CommandResult::failed("unknown handler exception");
    }
    handler_result.correlation_id = correlation;

    switch (handler_result.status) {
    case CommandStatus::Completed:
        emit_command_event("command.completed", id, correlation,
                           {{"result", handler_result.value}});
        break;
    case CommandStatus::Pending:
        pending_.push_back(PendingInvocation{std::string(id), correlation});
        break;
    case CommandStatus::Cancelled:
        emit_command_event("command.cancelled", id, correlation,
                           {{"reason", handler_result.error}});
        break;
    default:
        emit_command_event("command.failed", id, correlation,
                           {{"error", handler_result.error}});
        break;
    }
    return handler_result;
}

bool CommandRegistry::complete(const std::string& correlation_id,
                               CommandResult result) {
    const auto it = std::find_if(pending_.begin(), pending_.end(),
                                 [&](const PendingInvocation& p) {
                                     return p.correlation_id == correlation_id;
                                 });
    if (it == pending_.end()) {
        return false;
    }
    const std::string id = it->command_id;
    pending_.erase(it);
    if (result.status == CommandStatus::Completed) {
        emit_command_event("command.completed", id, correlation_id,
                           {{"result", result.value}});
    } else {
        emit_command_event("command.failed", id, correlation_id,
                           {{"error", result.error}});
    }
    return true;
}

bool CommandRegistry::cancel(const std::string& correlation_id,
                             std::string reason) {
    const auto it = std::find_if(pending_.begin(), pending_.end(),
                                 [&](const PendingInvocation& p) {
                                     return p.correlation_id == correlation_id;
                                 });
    if (it == pending_.end()) {
        return false;
    }
    const std::string id = it->command_id;
    pending_.erase(it);
    emit_command_event("command.cancelled", id, correlation_id,
                       {{"reason", std::move(reason)}});
    return true;
}

} // namespace avui::commands

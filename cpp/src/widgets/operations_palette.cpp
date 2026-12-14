// Composed operations catalog for CommandPalette — AVUI-AGT-023.
#include <avui/widgets/operations_palette.hpp>

#include <algorithm>
#include <optional>
#include <set>
#include <stdexcept>
#include <utility>

#include <avui/data/manager.hpp>
#include <avui/data/provider.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/core/address.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/choice_surfaces.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaximumOperationsCapabilities = 64;
constexpr std::size_t kMaximumOperationsSessionGrants = 1'024;
constexpr std::size_t kMaximumOperationsScopedGrants = 4'096;
constexpr std::size_t kMaximumOperationsIdentityBytes = 256;
constexpr std::size_t kMaximumOperationsDiagnosticBytes = 1'024;
constexpr std::size_t kMaximumOperationsDiagnosticScanBytes = 4'096;

bool bounded_identity(std::string_view value, bool empty = false) {
    return (empty || !value.empty()) &&
           value.size() <= kMaximumOperationsIdentityBytes &&
           value.find('\0') == std::string_view::npos &&
           text::is_valid_utf8(value);
}

std::string bounded_safe_diagnostic(std::string_view value) {
    const std::string_view prefix = value.substr(
        0, std::min(value.size(), kMaximumOperationsDiagnosticScanBytes));
    std::string output = text::sanitize(prefix);
    std::replace(output.begin(), output.end(), '\n', ' ');
    if (output.empty()) {
        return "operations palette callback failed";
    }
    if (output.size() <= kMaximumOperationsDiagnosticBytes) {
        return output;
    }
    constexpr std::string_view marker = "\xe2\x80\xa6";
    output.resize(kMaximumOperationsDiagnosticBytes - marker.size());
    while (!output.empty() && !text::is_valid_utf8(output)) {
        output.pop_back();
    }
    output.append(marker);
    return output;
}

class CatalogNode final : public tags::TaggableNode {
  public:
    CatalogNode(std::string id, std::string type,
                std::vector<tags::TagAssignment> assignments,
                const Widget* widget = nullptr)
        : id_(std::move(id)),
          type_(std::move(type)),
          assignments_(std::move(assignments)),
          widget_(widget) {}

    std::string_view id() const override { return id_; }
    std::string_view type_name() const override { return type_; }
    const std::vector<tags::TagAssignment>& tag_assignments() const override {
        return assignments_;
    }
    bool pseudo_state(std::string_view name) const override {
        if (widget_ != nullptr) {
            return widget_->pseudo_state(name);
        }
        return states_.count(std::string(name)) != 0;
    }
    const tags::TaggableNode* parent() const override { return nullptr; }
    std::size_t child_count() const override { return 0; }
    const tags::TaggableNode* child(std::size_t) const override {
        return nullptr;
    }

    void add_state(std::string state) { states_.insert(std::move(state)); }

  private:
    std::string id_;
    std::string type_;
    std::vector<tags::TagAssignment> assignments_;
    const Widget* widget_ = nullptr;
    std::set<std::string> states_;
};

void add_tag(std::vector<tags::TagAssignment>& output, std::string text,
             tags::Provenance provenance) {
    const tags::Tag tag = tags::Tag::parse(text, "operations-palette");
    const auto duplicate =
        std::find_if(output.begin(), output.end(), [&](const auto& item) {
            return item.tag == tag && item.provenance == provenance;
        });
    if (duplicate == output.end()) {
        output.push_back({tag, provenance});
    }
}

void add_search_words(std::vector<tags::TagAssignment>& output,
                      std::string_view value, tags::Provenance provenance) {
    std::string word;
    const auto flush = [&] {
        if (!word.empty() && word.size() <= tags::kMaxSegmentLength) {
            add_tag(output, word, provenance);
        }
        word.clear();
    };
    for (char character : value) {
        const bool allowed = (character >= 'a' && character <= 'z') ||
                             (character >= 'A' && character <= 'Z') ||
                             (character >= '0' && character <= '9') ||
                             character == '-' || character == '_' ||
                             character == '.';
        if (!allowed) {
            flush();
            continue;
        }
        if (word.size() < tags::kMaxSegmentLength) {
            word.push_back(character);
        }
    }
    flush();
}

const char* arg_kind(commands::ArgKind kind) noexcept {
    switch (kind) {
    case commands::ArgKind::String: return "string";
    case commands::ArgKind::Integer: return "integer";
    case commands::ArgKind::Number: return "number";
    case commands::ArgKind::Boolean: return "boolean";
    case commands::ArgKind::Object: return "object";
    case commands::ArgKind::Array: return "array";
    case commands::ArgKind::Any: return "any";
    }
    return "any";
}

nlohmann::json argument_schema(const std::vector<commands::ArgField>& fields) {
    nlohmann::json output = nlohmann::json::array();
    for (const commands::ArgField& field : fields) {
        output.push_back({{"name", field.name},
                          {"kind", arg_kind(field.kind)},
                          {"required", field.required},
                          {"sensitive", field.sensitive}});
    }
    return output;
}

std::string provider_reason(data::ProviderState state) {
    switch (state) {
    case data::ProviderState::FAILED: return "provider failed";
    case data::ProviderState::STOPPED: return "provider stopped";
    case data::ProviderState::STOPPING: return "provider is stopping";
    default: return {};
    }
}

std::string widget_reason(const Widget& widget) {
    if (widget.visibility() != Visibility::VISIBLE) {
        return "widget is not visible";
    }
    if (widget.enablement() == Enablement::DISABLED) {
        return "widget is disabled";
    }
    switch (widget.availability()) {
    case Availability::UNAVAILABLE: return "widget is unavailable";
    case Availability::ERROR: return "widget is in error";
    case Availability::LOADING: return "widget is loading";
    case Availability::AVAILABLE: return {};
    }
    return {};
}

struct Candidate {
    std::string public_id;
    CatalogNode node;
    nlohmann::json record;
};

bool append_if_matching(OperationsPaletteProjection& projection,
                        Candidate candidate,
                        const std::optional<tags::Matcher>& matcher,
                        std::size_t maximum) {
    if (matcher.has_value() && !matcher->matches(candidate.node)) {
        return false;
    }
    if (projection.records.size() >= maximum) {
        projection.truncated = true;
        ++projection.overflow_count;
        return false;
    }
    projection.records.push_back(std::move(candidate.record));
    return true;
}

} // namespace

struct OperationsPaletteCommandPolicyState {
    commands::CommandRegistry* commands = nullptr;
    control::ApprovalRegistry* approvals = nullptr;
    control::AuditLog* audit = nullptr;
    std::string app_address;
    std::set<std::string> configured_grants;
    std::set<std::string> session_grants;
    std::set<std::pair<std::string, std::string>> scoped_grants;
    std::set<std::string> pending_approvals;
    OperationsPaletteCommandPolicy::SessionIdProvider session_id;
    std::uint64_t counter = 0;
    bool closed = false;
};

namespace {

struct PendingPaletteInvocation {
    std::string command_id;
    nlohmann::json arguments;
    commands::CommandContext context;
    commands::CommandInvocationPlan plan;
    std::string trace_id;
    std::string approval_prefix;
    std::string target;
    std::set<std::string> approved_once;
    std::size_t approval_sequence = 0;
};

std::string selected_session_id(
    const OperationsPaletteCommandPolicyState& state) {
    const std::string selected =
        state.session_id ? state.session_id() : "local-agent-session";
    if (!bounded_identity(selected)) {
        throw std::invalid_argument(
            "operations policy session ID must be bounded text");
    }
    return selected;
}

std::string command_status(commands::CommandStatus status) {
    switch (status) {
    case commands::CommandStatus::Completed: return "completed";
    case commands::CommandStatus::Failed: return "failed";
    case commands::CommandStatus::Cancelled: return "cancelled";
    case commands::CommandStatus::Pending: return "pending";
    case commands::CommandStatus::Disabled: return "disabled";
    case commands::CommandStatus::Unknown: return "unknown";
    }
    return "failed";
}

control::ApprovalRisk capability_risk(std::string_view capability) {
    static const std::set<std::string> high = {
        "filesystem.write", "fs.write",       "process.execute",
        "process.shell",    "secret.reveal", "secrets.read"};
    if (high.count(std::string(capability)) != 0) {
        return control::ApprovalRisk::High;
    }
    if (capability.rfind("network.", 0) == 0 || capability == "net.access") {
        return control::ApprovalRisk::Moderate;
    }
    return control::ApprovalRisk::Low;
}

OperationsCapabilityStatus capability_status(
    const OperationsPaletteCommandPolicyState& state,
    std::string_view command_id, std::string_view capability) {
    const std::string selected(capability);
    if (state.closed) {
        return {false, "command policy is closed"};
    }
    if (state.configured_grants.count(selected) != 0 ||
        state.session_grants.count(selected) != 0 ||
        state.scoped_grants.count(
            {selected, std::string(command_id)}) != 0) {
        return {true, {}};
    }
    return {false, "requires approval for capability " + selected};
}

void append_audit(OperationsPaletteCommandPolicyState& state,
                  std::string_view trace_id, std::string event,
                  std::string status, std::string_view target,
                  const nlohmann::json& payload,
                  const nlohmann::json& redacted_payload,
                  std::optional<std::string> capability = std::nullopt,
                  std::string capability_result = "granted",
                  std::optional<std::string> approval_ref = std::nullopt,
                  std::optional<std::string> error_code = std::nullopt) {
    if (state.audit == nullptr) {
        throw std::logic_error("operations command policy is closed");
    }
    control::AuditEntry entry;
    entry.session_id = selected_session_id(state);
    entry.adapter = "host";
    entry.client_identity = control::internal_audit_identity();
    entry.trace_id = std::string(trace_id);
    entry.event = std::move(event);
    entry.status = std::move(status);
    entry.payload = payload;
    entry.operation = "command.invoke";
    entry.target = std::string(target);
    if (capability.has_value()) {
        entry.capability_check = control::AuditCapabilityCheck{
            std::move(*capability), std::move(capability_result)};
    }
    entry.approval_ref = std::move(approval_ref);
    entry.error_code = std::move(error_code);
    entry.redacted_payload = redacted_payload;
    (void)state.audit->append(std::move(entry));
}

void audit_result(OperationsPaletteCommandPolicyState& state,
                  const PendingPaletteInvocation& pending,
                  const commands::CommandResult& result) {
    const std::string safe_error = result.error.empty()
                                       ? std::string{}
                                       : bounded_safe_diagnostic(result.error);
    nlohmann::json payload = {
        {"command", pending.command_id},
        {"arguments", pending.plan.effective_args},
        {"capabilities", pending.plan.capabilities},
        {"error", safe_error.empty() ? nlohmann::json(nullptr)
                                     : nlohmann::json(safe_error)}};
    nlohmann::json redacted = payload;
    redacted["arguments"] = pending.plan.redacted_args;
    std::optional<std::string> error_code;
    if (result.status != commands::CommandStatus::Completed &&
        result.status != commands::CommandStatus::Pending) {
        error_code = "command." + command_status(result.status);
    }
    append_audit(state, pending.trace_id, "operation.result",
                 command_status(result.status), pending.target, payload,
                 redacted, std::nullopt, "granted", std::nullopt,
                 std::move(error_code));
}

commands::CommandResult execute_pending(
    const std::shared_ptr<OperationsPaletteCommandPolicyState>& state,
    const std::shared_ptr<PendingPaletteInvocation>& pending) {
    if (state->closed || state->commands == nullptr) {
        commands::CommandResult failed =
            commands::CommandResult::failed("operations command policy is closed");
        failed.correlation_id = pending->trace_id;
        return failed;
    }
    pending->context.trace_id = pending->trace_id;
    commands::CommandResult result = state->commands->invoke(
        pending->command_id, pending->arguments, pending->context);
    if (result.status != commands::CommandStatus::Completed &&
        result.status != commands::CommandStatus::Pending) {
        result.error = bounded_safe_diagnostic(result.error);
    }
    if (result.status == commands::CommandStatus::Pending) {
        const std::weak_ptr<OperationsPaletteCommandPolicyState> weak_state =
            state;
        state->commands->observe_pending(
            pending->trace_id,
            [weak_state, pending](const commands::CommandResult& terminal) {
                const auto selected = weak_state.lock();
                if (selected && !selected->closed) {
                    audit_result(*selected, *pending, terminal);
                }
            });
    } else {
        audit_result(*state, *pending, result);
    }
    return result;
}

void request_next(
    const std::shared_ptr<OperationsPaletteCommandPolicyState>& state,
    const std::shared_ptr<PendingPaletteInvocation>& pending) {
    if (state->closed || state->approvals == nullptr) {
        return;
    }
    std::optional<std::string> next;
    for (const std::string& capability : pending->plan.capabilities) {
        if (pending->approved_once.count(capability) == 0 &&
            !capability_status(*state, pending->command_id, capability).granted) {
            next = capability;
            break;
        }
    }
    if (!next.has_value()) {
        (void)execute_pending(state, pending);
        return;
    }

    ++pending->approval_sequence;
    control::ApprovalRequest request;
    request.identifier = pending->approval_prefix + "_" +
                         std::to_string(pending->approval_sequence);
    request.capability = *next;
    request.operation = "command.invoke";
    request.target = pending->target;
    request.arguments = pending->plan.redacted_args;
    request.origin.kind = control::ApprovalOriginKind::Local;
    request.origin.name = "operations-palette";
    request.risk = capability_risk(*next);
    request.trace_id = pending->trace_id;
    request.consequences = "Command " + pending->command_id + " requires " +
                           *next + ".";
    request.session_id = selected_session_id(*state);
    request.capability_resource = pending->target;
    const control::ApprovalRecord record =
        state->approvals->create(std::move(request));
    const std::string approval_id = record.request.identifier;
    state->pending_approvals.insert(approval_id);
    const std::weak_ptr<OperationsPaletteCommandPolicyState> weak_state = state;
    try {
        state->approvals->set_terminal_sink(
            approval_id,
            [weak_state, pending, approval_id, capability = *next](
                const control::ApprovalRecord& selected) {
                const auto state = weak_state.lock();
                if (!state) {
                    return;
                }
                state->pending_approvals.erase(approval_id);
                if (state->closed || !selected.verdict.has_value()) {
                    commands::CommandResult cancelled;
                    cancelled.status = commands::CommandStatus::Cancelled;
                    cancelled.error = "command approval was withdrawn";
                    cancelled.correlation_id = pending->trace_id;
                    audit_result(*state, *pending, cancelled);
                    return;
                }
                if (selected.verdict != control::ApprovalVerdict::Allow) {
                    commands::CommandResult denied =
                        commands::CommandResult::failed(
                            "operator denied command capability");
                    denied.correlation_id = pending->trace_id;
                    audit_result(*state, *pending, denied);
                    return;
                }
                if (selected.scope == control::ApprovalScope::Session) {
                    if (state->session_grants.size() <
                        kMaximumOperationsSessionGrants) {
                        state->session_grants.insert(capability);
                    } else {
                        pending->approved_once.insert(capability);
                    }
                } else if (selected.scope == control::ApprovalScope::Scoped ||
                           selected.scope ==
                               control::ApprovalScope::Remembered) {
                    if (state->scoped_grants.size() <
                        kMaximumOperationsScopedGrants) {
                        state->scoped_grants.insert(
                            {capability, pending->command_id});
                    } else {
                        pending->approved_once.insert(capability);
                    }
                } else {
                    pending->approved_once.insert(capability);
                }
                try {
                    request_next(state, pending);
                } catch (const std::exception& error) {
                    commands::CommandResult failed =
                        commands::CommandResult::failed(
                            bounded_safe_diagnostic(error.what()));
                    failed.correlation_id = pending->trace_id;
                    audit_result(*state, *pending, failed);
                } catch (...) {
                    commands::CommandResult failed =
                        commands::CommandResult::failed(
                            "operations palette callback failed");
                    failed.correlation_id = pending->trace_id;
                    audit_result(*state, *pending, failed);
                }
            });
    } catch (...) {
        state->pending_approvals.erase(approval_id);
        try {
            state->approvals->withdraw(approval_id);
        } catch (...) {
        }
        throw;
    }
}

} // namespace

OperationsPaletteCommandPolicy::OperationsPaletteCommandPolicy(
    commands::CommandRegistry& commands, std::string app_address,
    control::ApprovalRegistry& approvals, control::AuditLog& audit,
    std::set<std::string> granted_capabilities, SessionIdProvider session_id) {
    if (!avui::validate(app_address) ||
        avui::canonicalize(app_address) != app_address ||
        avui::parse(app_address).object_class() != "app") {
        throw std::invalid_argument(
            "operations policy application address must be canonical");
    }
    if (approvals.app_address() != app_address) {
        throw std::invalid_argument(
            "operations policy approval registry belongs to a different "
            "application");
    }
    if (granted_capabilities.size() > kMaximumOperationsCapabilities) {
        throw std::invalid_argument(
            "operations policy grants exceed their 64-item bound");
    }
    for (const std::string& capability : granted_capabilities) {
        if (!commands::valid_capability_id(capability)) {
            throw std::invalid_argument(
                "operations policy grant is not a capability ID");
        }
    }
    state_ = std::make_shared<OperationsPaletteCommandPolicyState>();
    state_->commands = &commands;
    state_->approvals = &approvals;
    state_->audit = &audit;
    state_->app_address = std::move(app_address);
    state_->configured_grants = std::move(granted_capabilities);
    state_->session_id = std::move(session_id);
}

OperationsPaletteCommandPolicy::~OperationsPaletteCommandPolicy() { close(); }

OperationsCapabilityStatus OperationsPaletteCommandPolicy::capability_status(
    std::string_view command_id, std::string_view capability,
    const commands::CommandContext&) const {
    if (command_id.empty() || command_id.size() > 1'024 ||
        command_id.find('\0') != std::string_view::npos ||
        !text::is_valid_utf8(command_id)) {
        throw std::invalid_argument(
            "operations capability command ID must be bounded valid text");
    }
    if (!commands::valid_capability_id(capability)) {
        throw std::invalid_argument(
            "operations capability must be a bounded capability ID");
    }
    if (!state_) {
        return {false, "command policy is closed"};
    }
    return widgets::capability_status(*state_, command_id, capability);
}

commands::CommandResult OperationsPaletteCommandPolicy::invoke(
    std::string_view command_id, nlohmann::json arguments,
    commands::CommandContext context) {
    if (!state_ || state_->closed || state_->commands == nullptr) {
        return commands::CommandResult::failed(
            "operations command policy is closed");
    }
    if (!context.trace_id.empty() && !bounded_identity(context.trace_id)) {
        return commands::CommandResult::failed(
            "operations command trace ID must be bounded valid text");
    }
    const std::string requested_trace_id = context.trace_id;
    try {
        auto pending = std::make_shared<PendingPaletteInvocation>();
        pending->command_id = std::string(command_id);
        pending->arguments = std::move(arguments);
        pending->context = std::move(context);
        pending->plan = state_->commands->prepare_invocation(
            pending->command_id, pending->arguments);
        ++state_->counter;
        pending->trace_id = pending->context.trace_id.empty()
                                ? "palette-" + std::to_string(state_->counter)
                                : pending->context.trace_id;
        pending->approval_prefix =
            "palette_" + std::to_string(state_->counter);
        pending->target = state_->app_address + "/command/" +
                          avui::encode_segment(pending->command_id);

        std::vector<std::string> unmet;
        for (const std::string& capability : pending->plan.capabilities) {
            if (!widgets::capability_status(*state_, pending->command_id,
                                            capability)
                     .granted) {
                unmet.push_back(capability);
            }
        }
        const nlohmann::json payload = {
            {"command", pending->command_id},
            {"arguments", pending->plan.effective_args},
            {"capabilities", pending->plan.capabilities}};
        nlohmann::json redacted = payload;
        redacted["arguments"] = pending->plan.redacted_args;
        append_audit(*state_, pending->trace_id, "operation.invoke",
                     unmet.empty() ? "started" : "consent-required",
                     pending->target, payload, redacted,
                     unmet.empty() ? std::nullopt
                                   : std::optional<std::string>(unmet.front()),
                     unmet.empty() ? "granted" : "consent-required");
        if (unmet.empty()) {
            return execute_pending(state_, pending);
        }
        request_next(state_, pending);
        commands::CommandResult result = commands::CommandResult::pending();
        result.correlation_id = pending->trace_id;
        return result;
    } catch (const std::exception& error) {
        commands::CommandResult result =
            commands::CommandResult::failed(
                bounded_safe_diagnostic(error.what()));
        result.correlation_id = requested_trace_id;
        return result;
    } catch (...) {
        commands::CommandResult result = commands::CommandResult::failed(
            "operations palette callback failed");
        result.correlation_id = requested_trace_id;
        return result;
    }
}

commands::CommandRegistry*
OperationsPaletteCommandPolicy::commands() const noexcept {
    return state_ ? state_->commands : nullptr;
}

void OperationsPaletteCommandPolicy::close() noexcept {
    if (!state_ || state_->closed) {
        return;
    }
    state_->closed = true;
    control::ApprovalRegistry* approvals = state_->approvals;
    const std::vector<std::string> pending(state_->pending_approvals.begin(),
                                           state_->pending_approvals.end());
    if (approvals != nullptr) {
        for (const std::string& identifier : pending) {
            try {
                approvals->withdraw(identifier);
            } catch (...) {
            }
        }
    }
    state_->pending_approvals.clear();
    state_->commands = nullptr;
    state_->approvals = nullptr;
    state_->audit = nullptr;
    state_->session_grants.clear();
    state_->scoped_grants.clear();
}

const char* to_string(OperationObjectKind kind) noexcept {
    switch (kind) {
    case OperationObjectKind::Command: return "command";
    case OperationObjectKind::Provider: return "provider";
    case OperationObjectKind::Widget: return "widget";
    }
    return "command";
}

OperationsPaletteCatalog::OperationsPaletteCatalog(
    commands::CommandRegistry& commands, const data::ProviderManager* providers,
    const WidgetTree* widgets, OperationsPaletteOptions options,
    OperationsPaletteCommandPolicy* command_policy)
    : commands_(commands),
      providers_(providers),
      widgets_(widgets),
      options_(options),
      command_policy_(command_policy) {
    if (options_.recent_capacity > kMaxOperationsRecentCapacity) {
        throw std::invalid_argument(
            "operations palette recent capacity exceeds 256");
    }
    if (options_.max_items == 0 ||
        options_.max_items > kMaxOperationsCatalogItems) {
        throw std::invalid_argument(
            "operations palette item bound must be in [1,65536]");
    }
    if (command_policy_ != nullptr && command_policy_->commands() != &commands_) {
        throw std::invalid_argument(
            "operations palette policy uses a different command registry");
    }
    observer_id_ =
        commands_.add_observer([this](const Event& event) { observe(event); });
}

OperationsPaletteCatalog::~OperationsPaletteCatalog() {
    if (observer_id_ != 0) {
        commands_.remove_observer(observer_id_);
    }
}

void OperationsPaletteCatalog::observe(const Event& event) {
    if (event.type != "command.invoked" || options_.recent_capacity == 0 ||
        !event.payload.is_object()) {
        return;
    }
    const auto member = event.payload.find("command");
    if (member == event.payload.end() || !member->is_string()) {
        return;
    }
    const std::string command = member->get<std::string>();
    recent_commands_.erase(
        std::remove(recent_commands_.begin(), recent_commands_.end(), command),
        recent_commands_.end());
    recent_commands_.insert(recent_commands_.begin(), command);
    if (recent_commands_.size() > options_.recent_capacity) {
        recent_commands_.resize(options_.recent_capacity);
    }
}

OperationsPaletteProjection OperationsPaletteCatalog::project(
    std::string_view query, const commands::CommandContext& context) const {
    OperationsPaletteProjection projection;
    tags::TypeRegistry types;
    types.register_type("Command");
    types.register_type("Provider");
    types.register_type("Widget");
    if (widgets_ != nullptr) {
        for (const Widget* widget : widgets_->preorder()) {
            types.register_type(std::string(widget->type_name()));
        }
    }

    std::optional<tags::Matcher> matcher;
    if (!query.empty()) {
        tags::CompileResult compiled =
            tags::compile_widget_targeting(query, &types);
        projection.diagnostics = std::move(compiled.diagnostics);
        projection.query_valid = compiled.ok();
        if (!compiled.ok()) {
            return projection;
        }
        matcher = std::move(compiled.matcher);
    }

    std::vector<Candidate> command_candidates;
    const auto make_command =
        [&](std::string id, std::string title, std::string description,
            const std::vector<commands::ArgField>& fields,
            nlohmann::json initial_args, tags::Provenance provenance,
            const std::vector<std::string>& capabilities) {
            std::vector<tags::TagAssignment> assignments;
            add_tag(assignments, "operation:command", provenance);
            add_search_words(assignments, id, provenance);
            add_search_words(assignments, title, provenance);
            add_search_words(assignments, description, provenance);
            for (const std::string& capability : capabilities) {
                add_tag(assignments, "capability:" + capability, provenance);
            }
            const commands::EnablementResult enabled =
                commands_.query_enablement(id, context);
            nlohmann::json unmet = nlohmann::json::array();
            for (const std::string& capability : capabilities) {
                if (command_policy_ == nullptr ||
                    !command_policy_
                         ->capability_status(id, capability, context)
                         .granted) {
                    unmet.push_back(capability);
                }
            }
            const bool policy_unavailable =
                !capabilities.empty() && command_policy_ == nullptr;
            const bool disabled = !enabled.enabled || policy_unavailable;
            CatalogNode node(id, "Command", assignments);
            if (disabled) {
                node.add_state("disabled");
            }
            nlohmann::json tags_json = nlohmann::json::array();
            for (const auto& assignment : assignments) {
                tags_json.push_back(assignment.tag.text());
            }
            nlohmann::json record = {
                {"id", "command:" + id},
                {"kind", "command"},
                {"object_id", id},
                {"name", title.empty() ? id : title},
                {"label",
                 "Command · " + (title.empty() ? id : title) + " [" + id + "]"},
                {"command", id},
                {"command_args", std::move(initial_args)},
                {"argument_schema", argument_schema(fields)},
                {"capabilities", capabilities},
                {"unmet_capabilities", unmet},
                {"capability_warning",
                 unmet.empty()
                     ? std::string{}
                     : "approval required: " +
                           [&] {
                               std::string output;
                               for (const auto& item : unmet) {
                                   if (!output.empty()) {
                                       output += ", ";
                                   }
                                   output += item.get<std::string>();
                               }
                               return output;
                           }()},
                {"disabled", disabled},
                {"disabled_reason",
                 policy_unavailable
                     ? "approval policy unavailable"
                     : (enabled.enabled ? std::string{} : enabled.reason)},
                {"tags", std::move(tags_json)},
                {"provenance", tags::to_string(provenance)},
                {"recent", false},
            };
            command_candidates.push_back(
                Candidate{std::move(id), std::move(node), std::move(record)});
        };

    for (const commands::CommandRegistry::Metadata& metadata :
         commands_.metadata()) {
        if (metadata.exposure.kind == commands::CommandExposureKind::Local) {
            continue;
        }
        make_command(metadata.id, metadata.title, {}, metadata.arg_schema,
                     nlohmann::json::object(), tags::Provenance::Code,
                     metadata.capabilities);
    }
    const std::vector<commands::CommandRegistry::AliasMetadata> aliases =
        commands_.alias_metadata();
    for (const commands::CommandRegistry::AliasMetadata& alias : aliases) {
        if (alias.exposure.kind == commands::CommandExposureKind::Local) {
            continue;
        }
        std::vector<const commands::CommandRegistry::AliasMetadata*> chain;
        std::set<std::string> visited;
        std::string target_id = alias.id;
        bool cycle = false;
        while (true) {
            if (!visited.insert(target_id).second) {
                cycle = true;
                break;
            }
            const auto found = std::find_if(
                aliases.begin(), aliases.end(), [&](const auto& candidate) {
                    return candidate.id == target_id;
                });
            if (found == aliases.end()) {
                break;
            }
            chain.push_back(&*found);
            target_id = found->target;
        }
        const commands::CommandRegistry::Metadata* target =
            cycle ? nullptr : commands_.lookup(target_id);
        nlohmann::json initial_args = nlohmann::json::object();
        for (auto item = chain.rbegin(); item != chain.rend(); ++item) {
            initial_args.update((*item)->fixed_args);
        }
        static const std::vector<commands::ArgField> empty_fields;
        const std::vector<std::string> capabilities =
            target == nullptr ? alias.capabilities
                              : commands_.effective_capabilities(alias.id);
        make_command(alias.id, alias.title, alias.description,
                     target == nullptr ? empty_fields : target->arg_schema,
                     std::move(initial_args), tags::Provenance::Config,
                     capabilities);
    }
    projection.command_count = command_candidates.size();

    std::set<std::string> emitted_commands;
    if (query.empty()) {
        for (const std::string& recent : recent_commands_) {
            const auto found = std::find_if(command_candidates.begin(),
                                            command_candidates.end(),
                                            [&](const Candidate& item) {
                                                return item.public_id == recent;
                                            });
            if (found == command_candidates.end()) {
                continue;
            }
            Candidate copy = *found;
            copy.record["recent"] = true;
            if (append_if_matching(projection, std::move(copy), matcher,
                                   options_.max_items)) {
                emitted_commands.insert(recent);
            }
        }
    }
    for (Candidate& candidate : command_candidates) {
        if (emitted_commands.count(candidate.public_id) != 0) {
            continue;
        }
        append_if_matching(projection, std::move(candidate), matcher,
                           options_.max_items);
    }

    if (providers_ != nullptr) {
        const std::vector<std::string> ids = providers_->provider_ids();
        projection.provider_count = ids.size();
        for (const std::string& id : ids) {
            const data::Provider* provider = providers_->lookup(id);
            if (provider == nullptr) {
                continue;
            }
            std::vector<tags::TagAssignment> assignments;
            add_tag(assignments, "operation:provider", tags::Provenance::Code);
            add_search_words(assignments, id, tags::Provenance::Code);
            add_tag(assignments,
                    "provider-state:" +
                        std::string(data::json_spelling(provider->state())),
                    tags::Provenance::Code);
            CatalogNode node(id, "Provider", assignments);
            if (provider->state() == data::ProviderState::FAILED) {
                node.add_state("error");
            } else if (provider->state() == data::ProviderState::CREATED ||
                       provider->state() == data::ProviderState::STARTING) {
                node.add_state("loading");
            } else if (provider->state() == data::ProviderState::STOPPED ||
                       provider->state() == data::ProviderState::STOPPING) {
                node.add_state("unavailable");
            }
            const std::string reason = provider_reason(provider->state());
            nlohmann::json tags_json = nlohmann::json::array();
            for (const auto& assignment : assignments) {
                tags_json.push_back(assignment.tag.text());
            }
            Candidate candidate{
                id,
                std::move(node),
                {{"id", "provider:" + id},
                 {"kind", "provider"},
                 {"object_id", id},
                 {"name", id},
                 {"label", "Provider · " + id + " [" +
                               data::json_spelling(provider->state()) + "]"},
                 {"disabled", !reason.empty()},
                 {"disabled_reason", reason},
                 {"tags", std::move(tags_json)},
                 {"provenance", "code"},
                 {"recent", false}}};
            append_if_matching(projection, std::move(candidate), matcher,
                               options_.max_items);
        }
    }

    if (widgets_ != nullptr) {
        const std::vector<Widget*> widgets = widgets_->preorder();
        projection.widget_count = widgets.size();
        for (const Widget* widget : widgets) {
            std::vector<tags::TagAssignment> assignments =
                widget->tag_assignments();
            add_tag(assignments, "operation:widget", tags::Provenance::Code);
            add_search_words(assignments, widget->id(),
                             widget->id_provenance());
            add_search_words(assignments, widget->type_name(),
                             tags::Provenance::Code);
            CatalogNode node(std::string(widget->id()),
                             std::string(widget->type_name()), assignments,
                             widget);
            const std::string reason = widget_reason(*widget);
            nlohmann::json tags_json = nlohmann::json::array();
            for (const auto& assignment : assignments) {
                tags_json.push_back(assignment.tag.text());
            }
            const std::string id(widget->id());
            Candidate candidate{
                id,
                std::move(node),
                {{"id", "widget:" + id},
                 {"kind", "widget"},
                 {"object_id", id},
                 {"name", std::string(widget->type_name())},
                 {"label", "Widget · " + id + " [" +
                               std::string(widget->type_name()) + "]"},
                 {"disabled", !reason.empty()},
                 {"disabled_reason", reason},
                 {"tags", std::move(tags_json)},
                 {"provenance", tags::to_string(widget->id_provenance())},
                 {"recent", false}}};
            append_if_matching(projection, std::move(candidate), matcher,
                               options_.max_items);
        }
    }
    return projection;
}

OperationsPaletteProjection OperationsPaletteCatalog::populate(
    data::KeyedListModel& model, std::string_view query,
    const commands::CommandContext& context) const {
    if (model.declared_key() != "id") {
        throw std::invalid_argument(
            "operations palette target model must use the 'id' key field");
    }
    OperationsPaletteProjection projection = project(query, context);
    model.replace_all(projection.records);
    return projection;
}

OperationsPaletteBinding::OperationsPaletteBinding(
    OperationsPaletteCatalog& catalog, CommandPalette& palette,
    ContextProvider context)
    : catalog_(catalog),
      palette_(palette),
      context_(std::move(context)),
      command_policy_(catalog.command_policy()) {
    if (palette_.model_pre_filtered()) {
        throw std::invalid_argument("command palette already has a projector");
    }
    if (palette_.model_refresh_) {
        throw std::invalid_argument(
            "command palette already has a model refresh callback");
    }
    if (command_policy_ != nullptr && palette_.command_invoker_) {
        throw std::invalid_argument(
            "command palette already has a command invoker");
    }
    palette_.set_model_pre_filtered(true);
    try {
        palette_.model_refresh_ = [this] { refresh(); };
        palette_.model_refresh_owner_ = this;
        if (command_policy_ != nullptr) {
            palette_.command_invoker_ =
                [this](std::string_view id, nlohmann::json arguments,
                       commands::CommandContext context) {
                    return command_policy_->invoke(
                        id, std::move(arguments), std::move(context));
                };
            palette_.command_invoker_owner_ = this;
        }
        filter_observer_ = palette_.filter_property().add_observer(
            [this](const std::string&, const std::string&) { refresh(); });
        refresh();
    } catch (...) {
        if (filter_observer_ != 0) {
            palette_.filter_property().remove_observer(filter_observer_);
            filter_observer_ = 0;
        }
        if (palette_.model_refresh_owner_ == this) {
            palette_.model_refresh_ = {};
            palette_.model_refresh_owner_ = nullptr;
        }
        if (palette_.command_invoker_owner_ == this) {
            palette_.command_invoker_ = {};
            palette_.command_invoker_owner_ = nullptr;
        }
        palette_.set_model_pre_filtered(false);
        throw;
    }
}

OperationsPaletteBinding::~OperationsPaletteBinding() {
    if (filter_observer_ != 0) {
        palette_.filter_property().remove_observer(filter_observer_);
    }
    palette_.set_model_pre_filtered(false);
    if (palette_.model_refresh_owner_ == this) {
        palette_.model_refresh_ = {};
        palette_.model_refresh_owner_ = nullptr;
    }
    if (palette_.command_invoker_owner_ == this) {
        palette_.command_invoker_ = {};
        palette_.command_invoker_owner_ = nullptr;
    }
}

const OperationsPaletteProjection& OperationsPaletteBinding::refresh() {
    commands::CommandContext context;
    if (context_) {
        context = context_();
    }
    last_projection_ =
        catalog_.populate(palette_.model(), palette_.filter(), context);
    return last_projection_;
}

} // namespace avui::widgets

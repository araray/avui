#include <avui/widgets/agent_approval.hpp>

#include <algorithm>
#include <exception>
#include <sstream>
#include <utility>

#include <avui/core/address.hpp>
#include <avui/input/keys.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaximumPreviewTitleBytes = 4'096;
constexpr std::size_t kMaximumPreviewBytes = 16 * 1024 * 1024;
constexpr std::int64_t kPresenterRetryMs = 50;

[[noreturn]] void preview_fail(const std::string &detail) {
  throw std::invalid_argument("avui::widgets::approval-preview: " + detail);
}

void bounded_preview_text(std::string_view value, std::string_view field,
                          std::size_t maximum, bool empty = false) {
  if ((!empty && value.empty()) || value.size() > maximum ||
      value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value)) {
    preview_fail(std::string(field) + " must be bounded valid text");
  }
}

WidgetConfig internal_config(std::string id, std::string type,
                             std::string role) {
  WidgetConfig config;
  config.id = std::move(id);
  config.type_name = std::move(type);
  config.style_role = std::move(role);
  return config;
}

std::optional<control::ApprovalScope>
scope_from_string(std::string_view value) noexcept {
  if (value == "once") {
    return control::ApprovalScope::Once;
  }
  if (value == "session") {
    return control::ApprovalScope::Session;
  }
  if (value == "scoped") {
    return control::ApprovalScope::Scoped;
  }
  if (value == "remembered") {
    return control::ApprovalScope::Remembered;
  }
  return std::nullopt;
}

std::string format_origin(const control::ApprovalOrigin &origin) {
  std::ostringstream out;
  out << control::to_string(origin.kind) << ": " << origin.name;
  if (!origin.version.empty()) {
    out << " " << origin.version;
  }
  out << " (adapter=" << origin.adapter;
  if (!origin.transport.empty()) {
    out << ", transport=" << origin.transport;
  }
  out << ", origin=" << origin.transport_origin << ')';
  return out.str();
}

} // namespace

void ApprovalPreview::validate() const {
  if (kind != ApprovalPreviewKind::Text &&
      kind != ApprovalPreviewKind::UnifiedDiff) {
    preview_fail("kind is invalid");
  }
  bounded_preview_text(title, "title", kMaximumPreviewTitleBytes, true);
  bounded_preview_text(content, "content", kMaximumPreviewBytes);
}

WidgetConfig AgentApproval::approval_config(WidgetConfig config) {
  if (config.type_name.empty() || config.type_name == "Widget") {
    config.type_name = "AgentApproval";
  }
  if (config.style_role.empty()) {
    config.style_role = "agent-approval";
  }
  config.focusable = false;
  config.activation_command.clear();
  return config;
}

AgentApproval::AgentApproval(WidgetConfig config)
    : Dialog(approval_config(std::move(config))) {
  set_auto_open(false);
  set_modal(true);
  set_dismiss_policy("reject");
  set_title("Approval required");
  set_actions(nlohmann::json::array({{{"label", "Allow"},
                                      {"command", "approval.allow"},
                                      {"args", nlohmann::json::object()},
                                      {"role", "default"},
                                      {"variant", "primary"}},
                                     {{"label", "Deny"},
                                      {"command", "approval.deny"},
                                      {"args", nlohmann::json::object()},
                                      {"role", "cancel"},
                                      {"variant", "danger"}}}));

  const std::string prefix = std::string(id()) + "/__approval";
  auto content = std::make_unique<Stack>(
      internal_config(prefix + "/content", "Stack", "approval-content"));
  content->set_gap(1);

  auto summary = std::make_unique<TextView>(
      internal_config(prefix + "/summary", "TextView", "approval-summary"));
  summary_view_ = summary.get();
  summary_view_->set_selectable(true);
  content->add_child(std::move(summary));

  auto controls = std::make_unique<Flex>(
      internal_config(prefix + "/controls", "Flex", "approval-controls"));
  controls->set_gap(2);
  auto scope = std::make_unique<Button>(
      internal_config(prefix + "/scope", "Button", "approval-scope"));
  scope_button_ = scope.get();
  scope_button_->set_text("Scope: once");
  scope_button_->set_command("approval.cycle_scope");
  controls->add_child(std::move(scope));
  auto details = std::make_unique<Button>(
      internal_config(prefix + "/details", "Button", "approval-details"));
  details_button_ = details.get();
  details_button_->set_text("Hide details");
  details_button_->set_command("approval.toggle_details");
  controls->add_child(std::move(details));
  content->add_child(std::move(controls));

  auto preview = std::make_unique<TextView>(
      internal_config(prefix + "/preview", "TextView", "approval-preview"));
  preview_view_ = preview.get();
  preview_view_->set_selectable(true);
  content->add_child(std::move(preview));

  auto diff = std::make_unique<AgentDiffView>(
      internal_config(prefix + "/diff", "AgentDiffView", "approval-diff"));
  diff_view_ = diff.get();
  diff_view_->set_visibility(Visibility::COLLAPSED);
  content->add_child(std::move(diff));

  set_body_widget(std::move(content));
  set_close_callback([this](const DialogCloseResult &) {
    if (approvals_ == nullptr || current_approval_id_.empty()) {
      return;
    }
    const auto record = approvals_->find(current_approval_id_);
    if (record.has_value() &&
        record->state == control::ApprovalState::Presented) {
      try {
        approvals_->decide_operator(current_approval_id_,
                                    control::ApprovalVerdict::Deny);
      } catch (const std::exception &error) {
        diagnose_approval(std::string("approval dismissal failed closed: ") +
                          error.what());
      }
    }
  });
}

AgentApproval::~AgentApproval() {
  approval_alive_.reset();
  detach_approval_services_noexcept();
}

std::string AgentApproval::preview_text() const {
  return preview_view_ == nullptr ? std::string{}
                                  : preview_view_->export_text();
}

bool AgentApproval::approval_presented() const {
  if (approvals_ == nullptr || current_approval_id_.empty()) {
    return false;
  }
  const auto record = approvals_->find(current_approval_id_);
  return record.has_value() &&
         record->state == control::ApprovalState::Presented;
}

std::vector<control::ApprovalScope> AgentApproval::available_scopes() const {
  std::vector<control::ApprovalScope> scopes = {control::ApprovalScope::Once,
                                                control::ApprovalScope::Session,
                                                control::ApprovalScope::Scoped};
  if (approvals_ != nullptr && approvals_->remembered_allowed()) {
    scopes.push_back(control::ApprovalScope::Remembered);
  }
  return scopes;
}

void AgentApproval::register_approval_commands() {
  if (approval_commands_ == nullptr) {
    return;
  }
  if (!approval_commands_->is_registered("approval.allow")) {
    approval_commands_->register_command(
        "approval.allow", "Allow presented approval",
        {{"scope", commands::ArgKind::String, false, false}});
  }
  const std::pair<const char *, const char *> commands[] = {
      {"approval.deny", "Deny presented approval"},
      {"approval.cycle_scope", "Cycle approval grant scope"},
      {"approval.toggle_details", "Toggle approval details"},
      {"diff.hunk.next", "Select next diff hunk"},
      {"diff.hunk.previous", "Select previous diff hunk"},
  };
  for (const auto &[identifier, title] : commands) {
    if (!approval_commands_->is_registered(identifier)) {
      approval_commands_->register_command(identifier, title);
    }
  }

  const std::weak_ptr<int> guard = approval_alive_;
  const auto enabled = [this, guard](const commands::CommandContext &) {
    return !guard.expired() && approval_presented();
  };
  const auto disabled = [](const commands::CommandContext &) {
    return std::string("no approval is PRESENTED");
  };
  for (const std::string command :
       {"approval.allow", "approval.deny", "approval.cycle_scope",
        "approval.toggle_details", "diff.hunk.next", "diff.hunk.previous"}) {
    command_handlers_.push_back(approval_commands_->add_handler(
        command, commands::HandlerTier::ViewScope, overlay_root_id(), enabled,
        [this, guard, command](const commands::CommandContext &context) {
          return guard.expired() ? commands::CommandResult::failed(
                                       "agent approval presenter was destroyed")
                                 : handle_approval_command(command, context);
        },
        disabled));
  }
}

void AgentApproval::register_keybindings() {
  if (approval_router_ == nullptr) {
    return;
  }
  const struct {
    input::KeyChord chord;
    const char *command;
  } bindings[] = {
      {input::make_chord("Enter"), "approval.allow"},
      {input::make_chord("Esc"), "approval.deny"},
      {input::make_chord("S", {"ctrl"}), "approval.cycle_scope"},
      {input::make_chord("D", {"ctrl"}), "approval.toggle_details"},
      {input::make_chord("]"), "diff.hunk.next"},
      {input::make_chord("["), "diff.hunk.previous"},
  };
  const std::weak_ptr<int> guard = approval_alive_;
  for (const auto &binding : bindings) {
    commands::KeyBinding value;
    value.layer = commands::KeymapLayer::ModalScope;
    value.chord = binding.chord;
    value.scope = overlay_root_id();
    const std::string command = binding.command;
    value.action = [this, guard, command](const commands::KeyContext &context) {
      if (guard.expired() || approval_commands_ == nullptr) {
        return false;
      }
      commands::CommandContext invocation;
      invocation.target = context.focused;
      invocation.view_id = std::string(context.view_id);
      invocation.scope_id = std::string(context.scope_id);
      const commands::CommandResult result = approval_commands_->invoke(
          command, nlohmann::json::object(), std::move(invocation));
      return result.status == commands::CommandStatus::Completed ||
             result.status == commands::CommandStatus::Pending;
    };
    value.provenance = "avui:agent-approval";
    const auto registration =
        approval_router_->keymap().add_binding_tracked(std::move(value));
    if (registration.has_value()) {
      keybindings_.push_back(*registration);
    } else {
      diagnose_approval("agent-approval key binding conflict for " +
                        binding.chord.canonical());
    }
  }
}

commands::CommandResult AgentApproval::handle_approval_command(
    std::string_view command, const commands::CommandContext &context) {
  if (!approval_presented() || approvals_ == nullptr) {
    return commands::CommandResult::failed("no approval is PRESENTED");
  }
  if (command == "approval.allow") {
    control::ApprovalScope scope = selected_scope_;
    if (context.args.contains("scope")) {
      const auto parsed =
          scope_from_string(context.args.at("scope").get<std::string>());
      if (!parsed.has_value() ||
          (*parsed == control::ApprovalScope::Remembered &&
           !approvals_->remembered_allowed())) {
        return commands::CommandResult::failed(
            "approval scope is not permitted by the trust stance");
      }
      scope = *parsed;
    }
    approvals_->decide_operator(current_approval_id_,
                                control::ApprovalVerdict::Allow, scope);
    return commands::CommandResult::completed(
        {{"verdict", "allow"}, {"scope", control::to_string(scope)}});
  }
  if (command == "approval.deny") {
    approvals_->decide_operator(current_approval_id_,
                                control::ApprovalVerdict::Deny);
    return commands::CommandResult::completed({{"verdict", "deny"}});
  }
  if (command == "approval.cycle_scope") {
    const auto scopes = available_scopes();
    const auto selected =
        std::find(scopes.begin(), scopes.end(), selected_scope_);
    const std::size_t index =
        selected == scopes.end()
            ? 0
            : (static_cast<std::size_t>(selected - scopes.begin()) + 1) %
                  scopes.size();
    selected_scope_ = scopes[index];
    scope_button_->set_text("Scope: " +
                            std::string(control::to_string(selected_scope_)));
    mark_invalidated(InvalidationClass::Semantics);
    return commands::CommandResult::completed(
        {{"scope", control::to_string(selected_scope_)}});
  }
  if (command == "approval.toggle_details") {
    set_details_expanded(!details_expanded_);
    return commands::CommandResult::completed(
        {{"expanded", details_expanded_}});
  }
  if (command == "diff.hunk.next") {
    return details_expanded_ && preview_is_diff_ && diff_view_->next_hunk()
               ? commands::CommandResult::completed()
               : commands::CommandResult::failed("no next preview hunk");
  }
  if (command == "diff.hunk.previous") {
    return details_expanded_ && preview_is_diff_ && diff_view_->previous_hunk()
               ? commands::CommandResult::completed()
               : commands::CommandResult::failed("no previous preview hunk");
  }
  return commands::CommandResult::failed("unknown approval command");
}

void AgentApproval::schedule_reconcile() {
  if (approval_tree_ == nullptr) {
    return;
  }
  const std::weak_ptr<int> guard = approval_alive_;
  if (!approval_tree_->defer_internal(
          [this, guard] {
            if (!guard.expired()) {
              reconcile();
            }
          },
          std::string(id()) + ":approval-reconcile")) {
    diagnose_approval("agent-approval could not queue reconciliation");
  }
}

bool AgentApproval::eligible_to_present() const {
  if (approval_focus_ == nullptr) {
    return false;
  }
  const focus::ScopeConfig *active = approval_focus_->active_scope();
  return active != nullptr && !active->modal;
}

void AgentApproval::reconcile() {
  if (approvals_ == nullptr || !presenter_claimed_) {
    return;
  }
  if (!current_approval_id_.empty()) {
    const auto current = approvals_->find(current_approval_id_);
    if (!current.has_value() || current->terminal()) {
      if (is_open()) {
        dismiss(current.has_value() ? current->request.trace_id : "");
      }
      clear_record();
    } else if (current->state == control::ApprovalState::Presented) {
      update_countdown(*current);
      if (!is_open()) {
        (void)open(current->request.trace_id);
      }
      arm_tick(1'000);
      return;
    }
  }

  const auto pending = approvals_->pending_identifiers();
  if (pending.empty()) {
    cancel_tick();
    return;
  }
  const auto candidate = approvals_->find(pending.front());
  if (!candidate.has_value()) {
    schedule_reconcile();
    return;
  }
  if (candidate->state == control::ApprovalState::Requested) {
    if (!eligible_to_present()) {
      arm_tick(kPresenterRetryMs);
      return;
    }
    select_record(approvals_->present(candidate->request.identifier));
  } else if (candidate->state == control::ApprovalState::Presented) {
    select_record(*candidate);
  }
}

void AgentApproval::select_record(const control::ApprovalRecord &record) {
  current_approval_id_ = record.request.identifier;
  selected_scope_ = control::ApprovalScope::Once;
  details_expanded_ = true;
  render_record(record);
  set_details_expanded(true);
  if (!open(record.request.trace_id)) {
    arm_tick(kPresenterRetryMs);
  } else {
    arm_tick(1'000);
  }
}

void AgentApproval::clear_record() {
  cancel_tick();
  current_approval_id_.clear();
  selected_scope_ = control::ApprovalScope::Once;
  remaining_seconds_ = 0;
  summary_text_.clear();
  preview_is_diff_ = false;
  summary_view_->set_text("");
  preview_view_->set_text("");
  diff_view_->model().clear();
  scope_button_->set_text("Scope: once");
}

void AgentApproval::render_record(const control::ApprovalRecord &record) {
  update_countdown(record);
  render_preview(record);
}

void AgentApproval::update_countdown(const control::ApprovalRecord &record) {
  const std::int64_t now = approval_scheduler_ == nullptr
                               ? record.updated_ms
                               : approval_scheduler_->now_ms();
  const std::int64_t deadline = record.created_ms + record.request.timeout_ms;
  remaining_seconds_ =
      std::max<std::int64_t>(0, (deadline - now + 999) / 1'000);

  const auto &request = record.request;
  std::string risk = control::to_string(request.risk);
  std::transform(risk.begin(), risk.end(), risk.begin(), [](char value) {
    return value >= 'a' && value <= 'z' ? static_cast<char>(value - 'a' + 'A')
                                        : value;
  });
  std::ostringstream out;
  out << '[' << risk << " RISK]\n"
      << "Capability: " << text::sanitize(request.capability) << '\n'
      << "Operation: " << text::sanitize(request.operation) << '\n'
      << "Target: " << text::sanitize(request.target) << '\n'
      << "Consequences: " << text::sanitize(request.consequences) << '\n'
      << "Origin: " << text::sanitize(format_origin(request.origin)) << '\n'
      << "Data leaving this process: " << (request.data_leaving ? "yes" : "no")
      << '\n'
      << "Timeout: " << remaining_seconds_ << "s (default "
      << control::to_string(request.timeout_default) << ")\n"
      << "Grant scope: " << control::to_string(selected_scope_) << '\n'
      << "Arguments (redacted before presentation):\n"
      << request.arguments.dump(2);
  if (request.arguments.contains("argv") &&
      request.arguments.at("argv").is_array()) {
    out << "\nExact argv (redacted values remain marked): "
        << request.arguments.at("argv").dump();
  }
  if (!request.preview_ref.empty()) {
    out << "\nPreview reference: " << text::sanitize(request.preview_ref);
  }
  summary_text_ = out.str();
  summary_view_->set_text(summary_text_);
  set_title("Approval required · " +
            std::string(control::to_string(request.risk)) + " risk");
  scope_button_->set_text("Scope: " +
                          std::string(control::to_string(selected_scope_)));
}

void AgentApproval::render_preview(const control::ApprovalRecord &record) {
  preview_is_diff_ = false;
  diff_view_->model().clear();
  const std::string &reference = record.request.preview_ref;
  if (reference.empty()) {
    preview_view_->set_text(
        "No mutation preview was supplied for this request.");
    set_details_expanded(details_expanded_);
    return;
  }
  if (previews_ == nullptr) {
    preview_view_->set_text(
        "Preview unavailable: no trusted preview resolver is attached.");
    set_details_expanded(details_expanded_);
    return;
  }
  try {
    auto preview = previews_->resolve(reference);
    if (!preview.has_value()) {
      preview_view_->set_text(
          "Preview unavailable: the referenced proposal is not retained.");
    } else {
      preview->validate();
      if (preview->kind == ApprovalPreviewKind::UnifiedDiff) {
        std::string error;
        if (diff_view_->model().load_unified(preview->content, reference,
                                             record.request.trace_id, &error)) {
          preview_is_diff_ = true;
          preview_view_->set_text(preview->title.empty()
                                      ? "Proposed file mutation"
                                      : preview->title);
        } else {
          preview_view_->set_text(
              "Preview unavailable: malformed unified diff.");
        }
      } else {
        preview_view_->set_text(
            (preview->title.empty() ? std::string("Preview") : preview->title) +
            "\n" + preview->content);
      }
    }
  } catch (const std::exception &error) {
    diagnose_approval(std::string("approval preview resolution failed: ") +
                      error.what());
    preview_view_->set_text(
        "Preview unavailable: resolver rejected the referenced proposal.");
  }
  set_details_expanded(details_expanded_);
}

void AgentApproval::set_details_expanded(bool expanded) {
  details_expanded_ = expanded;
  details_button_->set_text(expanded ? "Hide details" : "Show details");
  preview_view_->set_visibility(expanded && !preview_is_diff_
                                    ? Visibility::VISIBLE
                                    : Visibility::COLLAPSED);
  diff_view_->set_visibility(expanded && preview_is_diff_
                                 ? Visibility::VISIBLE
                                 : Visibility::COLLAPSED);
  mark_invalidated(InvalidationClass::Measure);
}

void AgentApproval::arm_tick(std::int64_t delay_ms) {
  if (approval_scheduler_ == nullptr || tick_timer_ != 0) {
    return;
  }
  const std::weak_ptr<int> guard = approval_alive_;
  tick_timer_ = approval_scheduler_->call_later(
      delay_ms,
      [this, guard] {
        if (!guard.expired()) {
          tick_timer_ = 0;
          schedule_reconcile();
        }
      },
      widget_scope());
}

void AgentApproval::cancel_tick() {
  if (approval_scheduler_ != nullptr && tick_timer_ != 0) {
    approval_scheduler_->cancel(tick_timer_);
  }
  tick_timer_ = 0;
}

void AgentApproval::diagnose_approval(std::string message) const {
  if (approval_tree_ != nullptr) {
    approval_tree_->diagnose(std::move(message));
  }
}

void AgentApproval::on_mount() {
  Dialog::on_mount();
  approval_tree_ = tree();
  if (approval_tree_ == nullptr) {
    return;
  }
  approvals_ = approval_tree_->approval_registry();
  previews_ = approval_tree_->approval_preview_service();
  approval_commands_ = approval_tree_->command_registry();
  approval_router_ = approval_tree_->router();
  approval_focus_ = approval_tree_->focus_manager();
  approval_scheduler_ = approval_tree_->scheduler();
  if (approvals_ == nullptr || approval_commands_ == nullptr ||
      approval_focus_ == nullptr || approval_scheduler_ == nullptr) {
    diagnose_approval(
        "agent-approval is inert: approval, command, focus, and scheduler "
        "services are required");
    return;
  }
  presenter_claimed_ = approvals_->claim_presenter(std::string(id()));
  if (!presenter_claimed_) {
    diagnose_approval("agent-approval is inert: another presenter owns "
                      "the approval queue");
    return;
  }
  const std::weak_ptr<int> guard = approval_alive_;
  transition_observer_ = approvals_->add_transition_observer(
      [this, guard](const control::ApprovalRecord &) {
        if (!guard.expired()) {
          schedule_reconcile();
        }
      });
  register_approval_commands();
  register_keybindings();
  schedule_reconcile();
}

void AgentApproval::on_ready() {
  Dialog::on_ready();
  schedule_reconcile();
}

void AgentApproval::detach_approval_services() {
  cancel_tick();
  std::exception_ptr first_error;
  if (approval_commands_ != nullptr) {
    for (const std::uint64_t handler : command_handlers_) {
      try {
        approval_commands_->remove_handler(handler);
      } catch (...) {
        if (!first_error) {
          first_error = std::current_exception();
        }
      }
    }
  }
  command_handlers_.clear();
  if (approval_router_ != nullptr) {
    for (const std::uint64_t binding : keybindings_) {
      try {
        approval_router_->keymap().remove_binding(binding);
      } catch (...) {
        if (!first_error) {
          first_error = std::current_exception();
        }
      }
    }
  }
  keybindings_.clear();
  if (approvals_ != nullptr && transition_observer_ != 0) {
    try {
      approvals_->remove_transition_observer(transition_observer_);
    } catch (...) {
      if (!first_error) {
        first_error = std::current_exception();
      }
    }
  }
  transition_observer_ = 0;
  if (approvals_ != nullptr && presenter_claimed_) {
    try {
      approvals_->release_presenter(id());
    } catch (...) {
      if (!first_error) {
        first_error = std::current_exception();
      }
    }
  }
  presenter_claimed_ = false;
  approvals_ = nullptr;
  previews_ = nullptr;
  approval_commands_ = nullptr;
  approval_router_ = nullptr;
  approval_focus_ = nullptr;
  approval_scheduler_ = nullptr;
  approval_tree_ = nullptr;
  current_approval_id_.clear();
  if (first_error) {
    std::rethrow_exception(first_error);
  }
}

void AgentApproval::detach_approval_services_noexcept() noexcept {
  try {
    detach_approval_services();
  } catch (...) {
  }
}

void AgentApproval::on_unmount() {
  std::exception_ptr first_error;
  try {
    detach_approval_services();
  } catch (...) {
    first_error = std::current_exception();
  }
  try {
    Dialog::on_unmount();
  } catch (...) {
    if (!first_error) {
      first_error = std::current_exception();
    }
  }
  if (first_error) {
    std::rethrow_exception(first_error);
  }
}

void AgentApproval::on_dispose() {
  detach_approval_services_noexcept();
  Dialog::on_dispose();
}

nlohmann::json AgentApproval::inspect() const {
  nlohmann::json out = Dialog::inspect();
  out["approval"] = {
      {"current", current_approval_id_.empty()
                      ? nlohmann::json(nullptr)
                      : nlohmann::json(current_approval_id_)},
      {"presented", approval_presented()},
      {"scope", control::to_string(selected_scope_)},
      {"remembered_scope_offered",
       approvals_ != nullptr && approvals_->remembered_allowed()},
      {"details_expanded", details_expanded_},
      {"preview_kind", preview_is_diff_ ? "unified-diff" : "text"},
      {"remaining_seconds", remaining_seconds_},
      {"presenter_claimed", presenter_claimed_},
  };
  out["accessibility"] = {
      {"role", "alertdialog"},
      {"name", title()},
      {"modal", true},
      {"risk_expressed_as_text", true},
  };
  return out;
}

} // namespace avui::widgets

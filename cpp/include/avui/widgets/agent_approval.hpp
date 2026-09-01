// Agent approval overlay (`agent-approval`) — file 09 §10.3.1,
// AVUI-AGT-003/009…012. The widget is the sole modal presenter for the
// authoritative ApprovalRegistry; it never grants authority on its own.
#pragma once

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/control/approval.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widgets/dialog.hpp>

namespace avui::widgets {

class AgentDiffView;
class Button;
class TextView;

enum class ApprovalPreviewKind : std::uint8_t { Text, UnifiedDiff };

struct ApprovalPreview {
  ApprovalPreviewKind kind = ApprovalPreviewKind::Text;
  std::string title;
  std::string content;

  void validate() const;
};

// Host-owned resolution of a canonical preview reference. Implementations
// may back this with a bounded in-memory proposal store or an ordinary
// control-object resolver. Returning nullopt is an honest unavailable state.
class ApprovalPreviewService {
public:
  virtual ~ApprovalPreviewService() = default;
  virtual std::optional<ApprovalPreview>
  resolve(std::string_view canonical_reference) const = 0;
};

class AgentApproval final : public Dialog {
public:
  explicit AgentApproval(WidgetConfig config);
  ~AgentApproval() override;

  const std::string &current_approval_id() const noexcept {
    return current_approval_id_;
  }
  control::ApprovalScope selected_scope() const noexcept {
    return selected_scope_;
  }
  bool details_expanded() const noexcept { return details_expanded_; }
  std::int64_t remaining_seconds() const noexcept { return remaining_seconds_; }
  const std::string &summary_text() const noexcept { return summary_text_; }
  std::string preview_text() const;
  const AgentDiffView &diff_view() const noexcept { return *diff_view_; }
  AgentDiffView &diff_view() noexcept { return *diff_view_; }
  Button &scope_button() noexcept { return *scope_button_; }
  Button &details_button() noexcept { return *details_button_; }

  nlohmann::json inspect() const override;
  void on_mount() override;
  void on_ready() override;
  void on_unmount() override;
  void on_dispose() override;

protected:
  std::string_view default_accept_command() const noexcept override {
    return "approval.allow";
  }
  std::string_view default_cancel_command() const noexcept override {
    return "approval.deny";
  }

private:
  static WidgetConfig approval_config(WidgetConfig config);
  void register_approval_commands();
  void register_keybindings();
  void schedule_reconcile();
  void reconcile();
  bool eligible_to_present() const;
  void select_record(const control::ApprovalRecord &record);
  void clear_record();
  void render_record(const control::ApprovalRecord &record);
  void render_preview(const control::ApprovalRecord &record);
  void set_details_expanded(bool expanded);
  void update_countdown(const control::ApprovalRecord &record);
  void arm_tick(std::int64_t delay_ms);
  void cancel_tick();
  commands::CommandResult
  handle_approval_command(std::string_view command,
                          const commands::CommandContext &context);
  bool approval_presented() const;
  std::vector<control::ApprovalScope> available_scopes() const;
  void diagnose_approval(std::string message) const;
  void detach_approval_services();
  void detach_approval_services_noexcept() noexcept;

  TextView *summary_view_ = nullptr;
  Button *scope_button_ = nullptr;
  Button *details_button_ = nullptr;
  TextView *preview_view_ = nullptr;
  AgentDiffView *diff_view_ = nullptr;

  WidgetTree *approval_tree_ = nullptr;
  control::ApprovalRegistry *approvals_ = nullptr;
  ApprovalPreviewService *previews_ = nullptr;
  commands::CommandRegistry *approval_commands_ = nullptr;
  events::Router *approval_router_ = nullptr;
  focus::FocusManager *approval_focus_ = nullptr;
  Scheduler *approval_scheduler_ = nullptr;
  std::uint64_t transition_observer_ = 0;
  std::vector<std::uint64_t> command_handlers_;
  std::vector<std::uint64_t> keybindings_;
  Scheduler::TimerId tick_timer_ = 0;
  bool presenter_claimed_ = false;
  bool details_expanded_ = true;
  bool preview_is_diff_ = false;
  control::ApprovalScope selected_scope_ = control::ApprovalScope::Once;
  std::string current_approval_id_;
  std::string summary_text_;
  std::int64_t remaining_seconds_ = 0;
  std::shared_ptr<int> approval_alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets

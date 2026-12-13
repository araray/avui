// Completion menu (`completion-menu`) riding the ChoiceSurface popup
// primitive — AVUI-WID-061.
//
// The widget is a Menu (ChoiceSurfaceKind::Menu), so bounded popup height
// and scrolling come from the shared primitive; this widget owns only
// completion sourcing through the shared completion service (AVUI-WID-060).
// Failures are consumed here, not by the user: a structured deadline or
// provider failure simply leaves the popup closed.
//
// Parity contract with python/avui/widgets/completion_menu.py: identical
// properties (config-eligible, same-value no-op), identical
// guard-before-request subtlety (a synchronous provider fault resolves
// during the request call, before the caller resumes), and the
// `completion.accepted` event layered after `menu.invoked` + dismissal.
#pragma once

#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <string>

#include <nlohmann/json.hpp>

#include <avui/core/error.hpp>
#include <avui/input/completion.hpp>
#include <avui/widget/property.hpp>
#include <avui/widgets/choice_surfaces.hpp>

namespace avui::widgets {

struct CompletionMenuConfig {
    // Empty selects no adapter (requests are refused until one is set).
    std::string completion_adapter;
    std::int64_t completion_budget_ms = input::kDefaultCompletionBudgetMs;
    std::size_t completion_candidates = input::kDefaultCompletionLimit;
};

class CompletionMenu final : public Menu {
  public:
    explicit CompletionMenu(WidgetConfig config,
                           CompletionMenuConfig menu_config = {});
    CompletionMenu(WidgetConfig config, data::KeyedListModel& model,
                   CompletionMenuConfig menu_config = {});
    ~CompletionMenu() override;

    std::shared_ptr<const input::CompletionSession>
    completion_session() const noexcept {
        return session_;
    }
    // Last structured failure consumed by the surface, if any.
    const std::optional<Error>& completion_failure() const noexcept {
        return completion_failure_;
    }

    const std::string& completion_adapter() const {
        return completion_adapter_.get();
    }
    bool set_completion_adapter(std::string name) {
        return completion_adapter_.set(std::move(name));
    }
    std::int64_t completion_budget_ms() const {
        return completion_budget_ms_.get();
    }
    bool set_completion_budget_ms(std::int64_t value) {
        return completion_budget_ms_.set(value);
    }
    std::size_t completion_candidates() const {
        return static_cast<std::size_t>(completion_candidates_.get());
    }
    bool set_completion_candidates(std::int64_t value) {
        return completion_candidates_.set(value);
    }

    // Issue one budgeted completion request (WID-060 consumer flow). Any
    // open popup is dismissed first; the popup reopens only when a fresh
    // result carries candidates. Returns true when the request was issued.
    bool request_completion(std::string query);

    void on_mount() override;
    void on_unmount() override;
    void on_dispose() override;

  protected:
    void on_invoked(const nlohmann::json& key,
                    const std::string& label) override;

  private:
    void finish_completion(const input::CompletionOutcome& outcome);
    void diagnose(std::string message) const;

    Property<std::string> completion_adapter_;
    Property<std::int64_t> completion_budget_ms_;
    Property<std::int64_t> completion_candidates_;
    std::shared_ptr<input::CompletionSession> session_;
    std::optional<std::uint64_t> completion_request_id_;
    std::optional<Error> completion_failure_;
    std::map<std::string, input::CompletionCandidate> completion_by_key_;
    std::shared_ptr<int> menu_alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets

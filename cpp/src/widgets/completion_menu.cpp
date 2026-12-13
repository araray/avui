// Completion menu (AVUI-WID-061) — see completion_menu.hpp.
#include <avui/widgets/completion_menu.hpp>

#include <algorithm>
#include <cctype>
#include <stdexcept>
#include <utility>

#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

bool valid_stable_name(std::string_view value) {
    if (value.empty() || value.size() > 128 ||
        !(std::isalpha(static_cast<unsigned char>(value.front())) ||
          value.front() == '_')) {
        return false;
    }
    return std::all_of(value.begin() + 1, value.end(), [](char item) {
        const auto byte = static_cast<unsigned char>(item);
        return std::isalnum(byte) || item == '_' || item == '-' || item == '.';
    });
}

PropertyDeclaration<std::int64_t> bounded_integer(std::int64_t initial,
                                                  std::int64_t minimum,
                                                  std::int64_t maximum,
                                                  std::string label) {
    PropertyDeclaration<std::int64_t> declaration;
    declaration.initial = initial;
    declaration.invalidation = InvalidationClass::Semantics;
    declaration.config_eligible = true;
    declaration.normalize = [minimum, maximum,
                             label = std::move(label)](std::int64_t value) {
        if (value < minimum || value > maximum) {
            throw PropertyError(label + " must be in [" +
                                std::to_string(minimum) + ", " +
                                std::to_string(maximum) + "]");
        }
        return value;
    };
    return declaration;
}

PropertyDeclaration<std::string> adapter_name(std::string initial) {
    PropertyDeclaration<std::string> declaration;
    declaration.initial = std::move(initial);
    declaration.invalidation = InvalidationClass::Semantics;
    declaration.config_eligible = true;
    declaration.normalize = [](const std::string& value) {
        if (!value.empty() && !valid_stable_name(value)) {
            throw PropertyError(
                "completion adapter name must be empty or a stable name");
        }
        return value;
    };
    return declaration;
}

CompletionMenuConfig validate_menu_config(CompletionMenuConfig config) {
    if (!config.completion_adapter.empty() &&
        !valid_stable_name(config.completion_adapter)) {
        throw std::invalid_argument(
            "completion adapter name must be empty or a stable name");
    }
    if (config.completion_budget_ms < 1 ||
        config.completion_budget_ms > input::kMaxCompletionBudgetMs) {
        throw std::invalid_argument("completion_budget_ms must be in [1, 5000]");
    }
    if (config.completion_candidates < 1 ||
        config.completion_candidates > input::kMaxCompletionLimit) {
        throw std::invalid_argument(
            "completion_candidates must be in [1, 1000]");
    }
    return config;
}

} // namespace

CompletionMenu::CompletionMenu(WidgetConfig config,
                               CompletionMenuConfig menu_config)
    : Menu(std::move(config)),
      completion_adapter_(
          &properties(), "completion_adapter",
          adapter_name(validate_menu_config(menu_config).completion_adapter)),
      completion_budget_ms_(
          &properties(), "completion_budget_ms",
          bounded_integer(menu_config.completion_budget_ms, 1,
                          input::kMaxCompletionBudgetMs,
                          "completion_budget_ms")),
      completion_candidates_(
          &properties(), "completion_candidates",
          bounded_integer(
              static_cast<std::int64_t>(menu_config.completion_candidates),
              1, input::kMaxCompletionLimit, "completion_candidates")) {}

CompletionMenu::CompletionMenu(WidgetConfig config,
                               data::KeyedListModel& model,
                               CompletionMenuConfig menu_config)
    : Menu(std::move(config), model),
      completion_adapter_(
          &properties(), "completion_adapter",
          adapter_name(validate_menu_config(menu_config).completion_adapter)),
      completion_budget_ms_(
          &properties(), "completion_budget_ms",
          bounded_integer(menu_config.completion_budget_ms, 1,
                          input::kMaxCompletionBudgetMs,
                          "completion_budget_ms")),
      completion_candidates_(
          &properties(), "completion_candidates",
          bounded_integer(
              static_cast<std::int64_t>(menu_config.completion_candidates),
              1, input::kMaxCompletionLimit, "completion_candidates")) {}

CompletionMenu::~CompletionMenu() {
    menu_alive_.reset();
}

bool CompletionMenu::request_completion(std::string query) {
    if (popup_open()) {
        dismiss_popup();
    }
    if (session_ == nullptr) {
        diagnose("completion.menu: shared completion service is required");
        return false;
    }
    completion_failure_.reset();
    completion_by_key_.clear();
    model().clear();
    // The guard is recorded before issuing: a synchronous provider fault
    // resolves during session.request, before this method resumes.
    const std::uint64_t expected = session_->peek_next_request_id();
    completion_request_id_ = expected;
    const bool issued =
        session_->request(std::move(query), completion_adapter_.get(),
                           completion_budget_ms_.get(),
                           static_cast<std::size_t>(
                               completion_candidates_.get()));
    if (completion_request_id_ == expected) {
        // No synchronous outcome consumed the guard.
        if (!(issued && session_->pending_request_id() == expected)) {
            completion_request_id_.reset();
        }
    }
    if (!issued && !session_->pending_request_id().has_value()) {
        diagnose("completion.menu: adapter '" + completion_adapter_.get() +
                 "' did not accept the request");
        return false;
    }
    return true;
}

void CompletionMenu::finish_completion(
    const input::CompletionOutcome& outcome) {
    if (!completion_request_id_.has_value() ||
        outcome.request_id != *completion_request_id_) {
        return;
    }
    completion_request_id_.reset();
    if (!outcome.ok) {
        completion_failure_ = outcome.failure;
        std::string digest;
        if (outcome.failure.has_value()) {
            const Error& failure = *outcome.failure;
            digest = !failure.summary().empty() ? failure.summary()
                                                 : failure.what();
        }
        diagnose("completion.menu: " +
                 (digest.empty() ? std::string("completion failed")
                                  : digest));
        return;
    }
    if (outcome.candidates.empty()) {
        return;
    }
    std::vector<nlohmann::json> records;
    std::map<std::string, input::CompletionCandidate> by_key;
    std::size_t index = 0;
    for (const input::CompletionCandidate& candidate :
         outcome.candidates) {
        const std::string key = std::to_string(index);
        records.push_back({{"id", key},
                          {"label", candidate.text},
                          {"detail", candidate.detail}});
        by_key.emplace(key, candidate);
        ++index;
    }
    completion_by_key_ = std::move(by_key);
    model().replace_all(records);
    open_popup();
}

void CompletionMenu::on_mount() {
    Menu::on_mount();
    WidgetTree* owner = tree();
    if (owner == nullptr) {
        return;
    }
    const input::CompletionService* service = owner->completion_service();
    Scheduler* scheduler = owner->scheduler();
    if (service == nullptr || scheduler == nullptr) {
        diagnose("completion.menu: shared completion service and scheduler "
                 "are required");
        return;
    }
    std::weak_ptr<int> guard = menu_alive_;
    input::CompletionSession::Observer observer =
        [this, guard](const input::CompletionOutcome& outcome) {
            if (!guard.expired()) {
                finish_completion(outcome);
            }
        };
    session_ = std::make_shared<input::CompletionSession>(
        *service, std::string(id()), *scheduler, owner->queue(),
        widget_scope(), std::move(observer));
}

void CompletionMenu::on_unmount() {
    Menu::on_unmount();
    if (session_ != nullptr) {
        session_->cancel();
    }
    completion_request_id_.reset();
}

void CompletionMenu::on_dispose() {
    Menu::on_dispose();
    if (session_ != nullptr) {
        session_->close();
        session_.reset();
    }
    completion_by_key_.clear();
}

void CompletionMenu::on_invoked(const nlohmann::json& key,
                               const std::string& label) {
    const std::string key_text =
        key.is_string() ? key.get<std::string>() : key.dump();
    const auto found = completion_by_key_.find(key_text);
    const bool digits =
        !key_text.empty() &&
        std::all_of(key_text.begin(), key_text.end(), [](char item) {
            return std::isdigit(static_cast<unsigned char>(item));
        });
    nlohmann::json index = nullptr;
    if (digits) {
        try {
            index = std::stoull(key_text);
        } catch (const std::exception&) {
            index = nullptr;
        }
    }
    emit_event("completion.accepted",
              {{"key", key},
               {"text", found != completion_by_key_.end()
                            ? nlohmann::json(found->second.text)
                            : nlohmann::json(label)},
               {"detail", found != completion_by_key_.end()
                              ? nlohmann::json(found->second.detail)
                              : nlohmann::json("")},
               {"index", index}});
    completion_by_key_.clear();
}

void CompletionMenu::diagnose(std::string message) const {
    WidgetTree* owner = tree();
    if (owner != nullptr) {
        owner->diagnose(std::move(message));
    }
}

} // namespace avui::widgets

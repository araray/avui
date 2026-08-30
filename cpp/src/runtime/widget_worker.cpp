// Qualified-name custom-widget work delegation — AVUI-WID-034.
#include <avui/runtime/widget_worker.hpp>

#include <algorithm>
#include <cmath>
#include <exception>
#include <mutex>
#include <set>
#include <stdexcept>
#include <utility>

namespace avui {
namespace {

bool identifier(std::string_view value) noexcept {
    if (value.empty()) {
        return false;
    }
    const auto first = static_cast<unsigned char>(value.front());
    if (!((first >= 'a' && first <= 'z') ||
          (first >= 'A' && first <= 'Z') || first == '_')) {
        return false;
    }
    return std::all_of(value.begin() + 1, value.end(), [](char ch) {
        const auto selected = static_cast<unsigned char>(ch);
        return (selected >= 'a' && selected <= 'z') ||
               (selected >= 'A' && selected <= 'Z') ||
               (selected >= '0' && selected <= '9') || selected == '_';
    });
}

bool exact_json(const nlohmann::json& value, std::size_t depth,
                std::size_t& nodes) {
    ++nodes;
    if (nodes > kWidgetWorkerMaxNodes || depth > kWidgetWorkerMaxDepth) {
        return false;
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned() || value.is_string()) {
        return true;
    }
    if (value.is_number_float()) {
        return std::isfinite(value.get<double>());
    }
    if (value.is_array()) {
        for (const auto& item : value) {
            if (!exact_json(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            (void)key;
            if (!exact_json(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    return false;
}

WidgetWorkerSubmission rejected(WidgetWorkerErrorCode error,
                                std::string diagnostic) {
    return {false, 0, error, std::move(diagnostic)};
}

} // namespace

bool valid_widget_worker_qualified_name(std::string_view value) noexcept {
    if (value.empty() || value.size() > 256 ||
        value.find('\0') != std::string_view::npos) {
        return false;
    }
    bool qualified = false;
    std::size_t start = 0;
    while (start < value.size()) {
        std::size_t end = value.find_first_of(".:<>-", start);
        if (end == std::string_view::npos) {
            end = value.size();
        }
        if (!identifier(value.substr(start, end - start))) {
            return false;
        }
        if (end == value.size()) {
            break;
        }
        if (value[end] == '.' && end + 1 < value.size()) {
            qualified = true;
            start = end + 1;
            continue;
        }
        if (value[end] == ':' && end + 2 < value.size() &&
            value[end + 1] == ':') {
            qualified = true;
            start = end + 2;
            continue;
        }
        return false;
    }
    return qualified;
}

WidgetWorkerRegistrationResult
WidgetWorkerRegistry::add_impl(WidgetWorkerRegistration value) {
    if (!valid_widget_worker_qualified_name(value.name_)) {
        return {false, "widget.worker.function: '" + value.name_ +
                           "' is not a bounded qualified name"};
    }
    if (value.origin_.empty() || value.origin_.size() > 4096) {
        return {false, "widget.worker.origin: '" + value.name_ +
                           "' must declare a bounded origin"};
    }
    const auto found = functions_.find(value.name_);
    if (found != functions_.end()) {
        const std::string both =
            "existing origin '" + found->second.origin_ +
            "', incoming origin '" + value.origin_ + "'";
        if (!value.override_existing_) {
            return {false, "widget.worker.duplicate: '" + value.name_ +
                               "' is already registered (" + both + ")"};
        }
        WidgetWorkerRegistrationResult result{
            true, "widget.worker.override: '" + value.name_ +
                      "' registration replaced (" + both + ")"};
        found->second = std::move(value);
        return result;
    }
    functions_.emplace(value.name_, std::move(value));
    return {true, {}};
}

const WidgetWorkerRegistration*
WidgetWorkerRegistry::lookup(std::string_view name) const {
    const auto found = functions_.find(std::string(name));
    return found == functions_.end() ? nullptr : &found->second;
}

std::vector<std::string> WidgetWorkerRegistry::names() const {
    std::vector<std::string> result;
    result.reserve(functions_.size());
    for (const auto& [name, registration] : functions_) {
        (void)registration;
        result.push_back(name);
    }
    return result;
}

const char* to_string(WidgetWorkerErrorCode code) noexcept {
    switch (code) {
    case WidgetWorkerErrorCode::None:            return "none";
    case WidgetWorkerErrorCode::InvalidFunction: return "invalid-function";
    case WidgetWorkerErrorCode::UnknownFunction: return "unknown-function";
    case WidgetWorkerErrorCode::InvalidPayload:  return "invalid-payload";
    case WidgetWorkerErrorCode::Saturated:       return "saturated";
    case WidgetWorkerErrorCode::Closed:          return "closed";
    case WidgetWorkerErrorCode::FunctionFailure: return "function-failure";
    case WidgetWorkerErrorCode::InvalidResult:   return "invalid-result";
    case WidgetWorkerErrorCode::CompletionTimeout:
        return "completion-timeout";
    }
    return "unknown";
}

struct WidgetWorkerFacility::State {
    State(Queue& selected_queue, Scheduler& selected_scheduler)
        : queue(&selected_queue), scheduler(&selected_scheduler) {}

    Queue* queue;
    Scheduler* scheduler;
    mutable std::mutex mutex;
    WidgetWorkerCounters counters;
    std::set<std::uint64_t> outstanding;
    std::map<std::uint64_t, Scheduler::TimerId> deadlines;
    std::uint64_t next_task_id = 0;
    bool active = true;
};

WidgetWorkerFacility::WidgetWorkerFacility(
    Queue& queue, Scheduler& scheduler,
    std::shared_ptr<ThreadExecutor> executor, std::size_t default_threads,
    std::size_t default_queue_capacity, std::int64_t completion_timeout_ms)
    : state_(std::make_shared<State>(queue, scheduler)),
      executor_(std::move(executor)),
      default_threads_(default_threads),
      default_queue_capacity_(default_queue_capacity == 0
                                  ? ThreadExecutor::kDefaultQueueCapacity
                                  : default_queue_capacity),
      completion_timeout_ms_(completion_timeout_ms) {
    if (completion_timeout_ms_ <= 0) {
        throw std::invalid_argument(
            "widget worker completion timeout must be positive");
    }
}

WidgetWorkerFacility::~WidgetWorkerFacility() { close(); }

std::shared_ptr<ThreadExecutor> WidgetWorkerFacility::ensure_executor() {
    if (!executor_) {
        executor_ = std::make_shared<ThreadExecutor>(default_threads_,
                                                     default_queue_capacity_);
        owns_executor_ = true;
    }
    return executor_;
}

bool WidgetWorkerFacility::validate_value(const nlohmann::json& value) {
    std::size_t nodes = 0;
    if (!exact_json(value, 0, nodes)) {
        return false;
    }
    try {
        return value.dump().size() <= kWidgetWorkerMaxValueBytes;
    } catch (const std::exception&) {
        return false;
    }
}

WidgetWorkerSubmission WidgetWorkerFacility::submit(
    std::string function_name, nlohmann::json input,
    CompletionCallback callback, Scope* scope) {
    if (!callback) {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->counters.rejected;
        return rejected(WidgetWorkerErrorCode::InvalidPayload,
                        "widget worker completion callback is required");
    }
    if (!valid_widget_worker_qualified_name(function_name)) {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->counters.rejected;
        return rejected(WidgetWorkerErrorCode::InvalidFunction,
                        "widget worker requires a bounded qualified function "
                        "name; closures and callable objects are not accepted");
    }
    const WidgetWorkerRegistration* registration =
        registry_.lookup(function_name);
    if (registration == nullptr) {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->counters.rejected;
        return rejected(WidgetWorkerErrorCode::UnknownFunction,
                        "unknown widget worker function '" + function_name +
                            "'");
    }
    if (!validate_value(input)) {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->counters.rejected;
        return rejected(WidgetWorkerErrorCode::InvalidPayload,
                        "widget worker input must be bounded exact JSON");
    }
    if (scope != nullptr &&
        (scope->cancel_requested() || scope->torn_down())) {
        std::lock_guard<std::mutex> lock(state_->mutex);
        ++state_->counters.rejected;
        return rejected(WidgetWorkerErrorCode::Closed,
                        "widget worker scope is already cancelled");
    }

    std::uint64_t task_id = 0;
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (!state_->active) {
            ++state_->counters.rejected;
            return rejected(WidgetWorkerErrorCode::Closed,
                            "widget worker facility is closed");
        }
        task_id = ++state_->next_task_id;
        state_->outstanding.insert(task_id);
    }
    const WidgetWorkerFunction function = registration->function();
    const std::weak_ptr<State> weak_state = state_;
    const std::weak_ptr<const void> scope_lifetime =
        scope == nullptr ? std::weak_ptr<const void>{} : scope->lifetime();
    const bool scoped = scope != nullptr;
    CompletionCallback timeout_callback = callback;

    auto task = [weak_state, task_id, function_name, function,
                 input = std::move(input), callback = std::move(callback),
                 scope, scope_lifetime, scoped]() mutable {
        WidgetWorkerCompletion completion;
        completion.task_id = task_id;
        completion.function_name = function_name;
        try {
            completion.result = function(input);
            if (!WidgetWorkerFacility::validate_value(completion.result)) {
                completion.result = nullptr;
                completion.error = WidgetWorkerErrorCode::InvalidResult;
            } else {
                completion.ok = true;
            }
        } catch (...) {
            completion.result = nullptr;
            completion.error = WidgetWorkerErrorCode::FunctionFailure;
        }

        const auto state = weak_state.lock();
        if (!state) {
            return;
        }
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            ++state->counters.completed;
            if (completion.error == WidgetWorkerErrorCode::FunctionFailure) {
                ++state->counters.function_failures;
            } else if (completion.error ==
                       WidgetWorkerErrorCode::InvalidResult) {
                ++state->counters.invalid_results;
            }
            if (!state->active || state->outstanding.count(task_id) == 0) {
                return;
            }
        }

        Message message;
        message.lane = Lane::Provider;
        message.fn = [weak_state, task_id, completion = std::move(completion),
                      callback = std::move(callback), scope, scope_lifetime,
                      scoped]() mutable {
            const auto delivery_state = weak_state.lock();
            if (!delivery_state) {
                return;
            }
            Scheduler::TimerId deadline = 0;
            {
                std::lock_guard<std::mutex> lock(delivery_state->mutex);
                const bool scope_gone = scoped && scope_lifetime.expired();
                const bool scope_cancelled =
                    scoped && !scope_gone && scope->cancel_requested();
                const auto timer = delivery_state->deadlines.find(task_id);
                if (timer != delivery_state->deadlines.end()) {
                    deadline = timer->second;
                    delivery_state->deadlines.erase(timer);
                }
                const bool was_outstanding =
                    delivery_state->outstanding.erase(task_id) != 0;
                if (!was_outstanding || !delivery_state->active || scope_gone ||
                    scope_cancelled) {
                    if (scope_gone || scope_cancelled) {
                        ++delivery_state->counters.cancelled;
                    }
                    if (deadline != 0) {
                        delivery_state->scheduler->cancel(deadline);
                    }
                    return;
                }
            }
            if (deadline != 0) {
                delivery_state->scheduler->cancel(deadline);
            }
            try {
                callback(completion);
                std::lock_guard<std::mutex> lock(delivery_state->mutex);
                ++delivery_state->counters.delivered;
            } catch (...) {
                std::lock_guard<std::mutex> lock(delivery_state->mutex);
                ++delivery_state->counters.callback_failures;
            }
        };
        if (state->queue->post(std::move(message)) == PostResult::Rejected) {
            std::lock_guard<std::mutex> lock(state->mutex);
            ++state->counters.queue_rejected;
        }
    };

    bool accepted = false;
    try {
        accepted = ensure_executor()->try_submit(std::move(task));
    } catch (const std::exception&) {
        accepted = false;
    }
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (!accepted) {
            state_->outstanding.erase(task_id);
            ++state_->counters.rejected;
            return rejected(WidgetWorkerErrorCode::Saturated,
                            "widget worker executor is saturated or stopping");
        }
        ++state_->counters.submitted;
    }
    const Scheduler::TimerId deadline = state_->scheduler->call_later(
        completion_timeout_ms_,
        [weak_state, task_id, function_name,
         callback = std::move(timeout_callback), scope, scope_lifetime,
         scoped]() mutable {
            const auto state = weak_state.lock();
            if (!state) {
                return;
            }
            bool deliver_timeout = false;
            {
                std::lock_guard<std::mutex> lock(state->mutex);
                state->deadlines.erase(task_id);
                if (!state->active || state->outstanding.erase(task_id) == 0) {
                    return;
                }
                const bool scope_gone = scoped && scope_lifetime.expired();
                const bool scope_cancelled =
                    scoped && !scope_gone && scope->cancel_requested();
                if (scope_gone || scope_cancelled) {
                    ++state->counters.cancelled;
                    return;
                }
                ++state->counters.timed_out;
                ++state->counters.late_discarded;
                deliver_timeout = true;
            }
            if (!deliver_timeout) {
                return;
            }
            WidgetWorkerCompletion completion;
            completion.task_id = task_id;
            completion.function_name = function_name;
            completion.error = WidgetWorkerErrorCode::CompletionTimeout;
            try {
                callback(completion);
                std::lock_guard<std::mutex> lock(state->mutex);
                ++state->counters.delivered;
            } catch (...) {
                std::lock_guard<std::mutex> lock(state->mutex);
                ++state->counters.callback_failures;
            }
        }, scope);
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (state_->active && state_->outstanding.count(task_id) != 0) {
            state_->deadlines.emplace(task_id, deadline);
        } else {
            state_->scheduler->cancel(deadline);
        }
    }
    return {true, task_id, WidgetWorkerErrorCode::None, {}};
}

bool WidgetWorkerFacility::cancel(std::uint64_t task_id) {
    if (task_id == 0) {
        return false;
    }
    Scheduler::TimerId deadline = 0;
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (!state_->active || state_->outstanding.erase(task_id) == 0) {
            return false;
        }
        const auto timer = state_->deadlines.find(task_id);
        if (timer != state_->deadlines.end()) {
            deadline = timer->second;
            state_->deadlines.erase(timer);
        }
        ++state_->counters.cancelled;
    }
    if (deadline != 0) {
        state_->scheduler->cancel(deadline);
    }
    return true;
}

void WidgetWorkerFacility::close() {
    std::vector<Scheduler::TimerId> deadlines;
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (!state_->active) {
            return;
        }
        state_->active = false;
        state_->counters.cancelled += state_->outstanding.size();
        state_->outstanding.clear();
        deadlines.reserve(state_->deadlines.size());
        for (const auto& entry : state_->deadlines) {
            deadlines.push_back(entry.second);
        }
        state_->deadlines.clear();
    }
    for (const Scheduler::TimerId deadline : deadlines) {
        state_->scheduler->cancel(deadline);
    }
    if (owns_executor_ && executor_) {
        executor_->shutdown();
    }
}

bool WidgetWorkerFacility::closed() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return !state_->active;
}

WidgetWorkerCounters WidgetWorkerFacility::counters() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    WidgetWorkerCounters selected = state_->counters;
    selected.outstanding = state_->outstanding.size();
    return selected;
}

nlohmann::json WidgetWorkerFacility::inspect() const {
    const WidgetWorkerCounters selected = counters();
    return {{"closed", closed()},
            {"registered_functions", registry_.names()},
            {"submitted", selected.submitted},
            {"rejected", selected.rejected},
            {"completed", selected.completed},
            {"delivered", selected.delivered},
            {"function_failures", selected.function_failures},
            {"invalid_results", selected.invalid_results},
            {"queue_rejected", selected.queue_rejected},
            {"cancelled", selected.cancelled},
            {"callback_failures", selected.callback_failures},
            {"timed_out", selected.timed_out},
            {"late_discarded", selected.late_discarded},
            {"outstanding", selected.outstanding},
            {"completion_timeout_ms", completion_timeout_ms_}};
}

} // namespace avui

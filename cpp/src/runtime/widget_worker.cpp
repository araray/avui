// Qualified-name custom-widget work delegation — AVUI-WID-034; the
// per-call worker lifecycle surface is AVUI-RUN-048/049/050/053/055.
#include <avui/runtime/widget_worker.hpp>

#include <algorithm>
#include <cmath>
#include <exception>
#include <mutex>
#include <set>
#include <stdexcept>
#include <utility>

#include <avui/core/error.hpp>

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

// The thread-local reporter installed around running user code (RUN-051).
// One per worker thread; the RAII guard around `function(input)` saves and
// restores whatever was installed before, so nested facilities compose.
thread_local WorkerProgressReporter tls_progress_reporter;

void noop_progress_report(std::uint64_t, std::uint64_t) noexcept {}

class TlsProgressGuard {
  public:
    TlsProgressGuard() : prior_(tls_progress_reporter) {}
    ~TlsProgressGuard() { tls_progress_reporter = std::move(prior_); }
    TlsProgressGuard(const TlsProgressGuard&) = delete;
    TlsProgressGuard& operator=(const TlsProgressGuard&) = delete;

  private:
    WorkerProgressReporter prior_;
};

// Lowercase schema spellings (identical to the Python ScopeKind values).
const char* scope_kind_name(ScopeKind kind) noexcept {
    switch (kind) {
    case ScopeKind::Application:
        return "application";
    case ScopeKind::View:
        return "view";
    case ScopeKind::Widget:
        return "widget";
    case ScopeKind::Provider:
        return "provider";
    case ScopeKind::Command:
        return "command";
    case ScopeKind::Binding:
        return "binding";
    }
    return "application";
}

} // namespace

const char* to_string(WorkerState state) noexcept {
    switch (state) {
    case WorkerState::Pending:
        return "pending";
    case WorkerState::Running:
        return "running";
    case WorkerState::Completed:
        return "completed";
    case WorkerState::Failed:
        return "failed";
    case WorkerState::Cancelled:
        return "cancelled";
    case WorkerState::Abandoned:
        return "abandoned";
    }
    return "pending";
}

bool worker_transition_allowed(WorkerState prior, WorkerState next) noexcept {
    switch (prior) {
    case WorkerState::Pending:
        return next == WorkerState::Running ||
               next == WorkerState::Cancelled ||
               next == WorkerState::Failed;
    case WorkerState::Running:
        return next == WorkerState::Completed ||
               next == WorkerState::Failed ||
               next == WorkerState::Cancelled;
    case WorkerState::Cancelled:
        return next == WorkerState::Abandoned;
    case WorkerState::Completed:
    case WorkerState::Failed:
    case WorkerState::Abandoned:
        return false;
    }
    return false;
}

bool worker_state_terminal(WorkerState state) noexcept {
    return state == WorkerState::Completed || state == WorkerState::Failed ||
           state == WorkerState::Cancelled ||
           state == WorkerState::Abandoned;
}

std::string truncated_worker_text(std::string_view value,
                                 std::size_t maximum) {
    std::size_t code_points = 0;
    for (const char ch : value) {
        const auto byte = static_cast<unsigned char>(ch);
        if ((byte & 0xC0) != 0x80) {
            ++code_points;
        }
    }
    if (code_points <= maximum) {
        return std::string(value);
    }
    std::string result;
    std::size_t kept = 0;
    for (const char ch : value) {
        const auto byte = static_cast<unsigned char>(ch);
        if ((byte & 0xC0) != 0x80) {
            if (kept == maximum - 3) {
                break;
            }
            ++kept;
        }
        result.push_back(ch);
    }
    result += "\xE2\x80\xA6"; // U+2026 visible truncation marker
    return result;
}

nlohmann::json worker_event_document(
    const WorkerLifecycleRecord& record) {
    return {{"workerId", record.worker_id},
            {"name", record.name},
            {"group", record.group},
            {"scopeKind", record.scope_kind},
            {"scopeName", record.scope_name},
            {"priorState", record.prior_state.has_value()
                               ? nlohmann::json(
                                     to_string(*record.prior_state))
                               : nlohmann::json(nullptr)},
            {"newState", to_string(record.new_state)},
            {"exceptionKind", record.exception_kind}};
}

std::string canonical_worker_event(const WorkerLifecycleRecord& record) {
    return worker_event_document(record).dump();
}

nlohmann::json worker_progress_document(
    const WorkerProgressRecord& record) {
    return {{"workerId", record.worker_id},
            {"name", record.name},
            {"group", record.group},
            {"completed", record.completed},
            {"total", record.total.has_value()
                         ? nlohmann::json(*record.total)
                         : nlohmann::json(nullptr)}};
}

std::string canonical_worker_progress(
    const WorkerProgressRecord& record) {
    return worker_progress_document(record).dump();
}

WorkerProgressReporter current_worker_progress() noexcept {
    if (tls_progress_reporter) {
        return tls_progress_reporter;
    }
    return &noop_progress_report;
}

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
    case WidgetWorkerErrorCode::DeadlineExceeded:
        return "deadline-exceeded";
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
    std::map<std::uint64_t, CompletionCallback> callbacks;
    std::map<std::uint64_t, WidgetWorkerEntry> workers;
    std::map<int, WorkerEventObserver> event_observers;
    int next_observer_id = 0;
    std::uint64_t events_emitted = 0;
    std::uint64_t events_rejected = 0;
    std::uint64_t event_observer_failures = 0;
    std::map<int, WorkerProgressObserver> progress_observers;
    int next_progress_observer_id = 0;
    std::uint64_t progress_reported = 0;
    std::uint64_t progress_emitted = 0;
    std::uint64_t progress_coalesced = 0;
    std::uint64_t progress_rejected = 0;
    std::uint64_t progress_observer_failures = 0;
    // Per-call deadline membership (RUN-052): a timer firing with its
    // task here is a deadline expiry (typed DeadlineExceeded, cooperative
    // cancel request); without it, it is the facility completion
    // timeout.
    std::set<std::uint64_t> per_call_deadline;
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

WorkerLifecycleRecord WidgetWorkerFacility::entry_record(
    const WidgetWorkerEntry& entry, std::optional<WorkerState> prior_state,
    WorkerState new_state, const std::string& exception_kind) {
    WorkerLifecycleRecord record;
    record.worker_id = entry.task_id;
    record.name = entry.name;
    record.group = entry.group;
    if (entry.scope != nullptr) {
        record.scope_kind = scope_kind_name(entry.scope->kind());
        record.scope_name = entry.scope->name();
    }
    record.prior_state = prior_state;
    record.new_state = new_state;
    record.exception_kind = exception_kind;
    return record;
}

void WidgetWorkerFacility::apply_entry_state(
    const std::shared_ptr<State>& state, std::uint64_t task_id,
    WorkerState new_state, const std::string& exception_kind) {
    std::optional<WorkerLifecycleRecord> pending_record;
    std::optional<WorkerLifecycleRecord> record;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        const auto found = state->workers.find(task_id);
        if (found == state->workers.end()) {
            return;
        }
        WidgetWorkerEntry& entry = found->second;
        const WorkerState prior = entry.state;
        if (new_state == prior) {
            if (new_state == WorkerState::Pending && !entry.pending_emitted) {
                entry.pending_emitted = true;
                pending_record =
                    entry_record(entry, std::nullopt, WorkerState::Pending);
            }
        } else if (worker_transition_allowed(prior, new_state)) {
            if (prior == WorkerState::Pending && !entry.pending_emitted) {
                entry.pending_emitted = true;
                pending_record =
                    entry_record(entry, std::nullopt, WorkerState::Pending);
            }
            entry.state = new_state;
            entry.exception_kind = exception_kind;
            record = entry_record(entry, prior, new_state, exception_kind);
        }
    }
    // Posting happens after the state lock is released; per-entry record
    // order is preserved because only the thread that won the transition
    // emits, and the pending/target pair is posted sequentially.
    if (pending_record.has_value()) {
        emit_worker_event(state, *pending_record);
    }
    if (record.has_value()) {
        emit_worker_event(state, *record);
    }
}

void WidgetWorkerFacility::emit_worker_event(
    const std::shared_ptr<State>& state, const WorkerLifecycleRecord& record) {
    Message message;
    message.lane = Lane::Provider;
    message.fn = [state, record]() {
        deliver_worker_event(state, record);
    };
    const PostResult result = state->queue->post(std::move(message));
    std::lock_guard<std::mutex> lock(state->mutex);
    if (result == PostResult::Rejected) {
        ++state->events_rejected;
        return;
    }
    ++state->events_emitted;
}

void WidgetWorkerFacility::deliver_worker_event(
    const std::shared_ptr<State>& state, const WorkerLifecycleRecord& record) {
    std::vector<WorkerEventObserver> observers;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        observers.reserve(state->event_observers.size());
        for (const auto& [token, observer] : state->event_observers) {
            (void)token;
            observers.push_back(observer);
        }
    }
    for (const auto& observer : observers) {
        try {
            observer(record);
        } catch (...) {
            std::lock_guard<std::mutex> lock(state->mutex);
            ++state->event_observer_failures;
        }
    }
}

int WidgetWorkerFacility::add_worker_observer(WorkerEventObserver observer) {
    if (!observer) {
        throw std::invalid_argument("worker event observer must be callable");
    }
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (state_->event_observers.size() >= kMaxWorkerObservers) {
        Error::Options options;
        options.code = "runtime.worker_observer_capacity_exhausted";
        options.retry_safe = true;
        options.context = {{"maximum", kMaxWorkerObservers}};
        options.remediation = "Remove an observer before adding another.";
        throw Error("worker observer capacity is exhausted", options);
    }
    const int token = ++state_->next_observer_id;
    state_->event_observers.emplace(token, std::move(observer));
    return token;
}

bool WidgetWorkerFacility::remove_worker_observer(int token) {
    if (token <= 0) {
        return false;
    }
    std::lock_guard<std::mutex> lock(state_->mutex);
    return state_->event_observers.erase(token) != 0;
}

WorkerEventCounters WidgetWorkerFacility::event_counters() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return {state_->events_emitted, state_->events_rejected,
            state_->event_observer_failures};
}

int WidgetWorkerFacility::add_progress_observer(
    WorkerProgressObserver observer) {
    if (!observer) {
        throw std::invalid_argument(
            "worker progress observer must be callable");
    }
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (state_->progress_observers.size() >= kMaxWorkerObservers) {
        Error::Options options;
        options.code = "runtime.worker_observer_capacity_exhausted";
        options.retry_safe = true;
        options.context = {{"maximum", kMaxWorkerObservers}};
        options.remediation = "Remove an observer before adding another.";
        throw Error("worker observer capacity is exhausted", options);
    }
    const int token = ++state_->next_progress_observer_id;
    state_->progress_observers.emplace(token, std::move(observer));
    return token;
}

bool WidgetWorkerFacility::remove_progress_observer(int token) {
    if (token <= 0) {
        return false;
    }
    std::lock_guard<std::mutex> lock(state_->mutex);
    return state_->progress_observers.erase(token) != 0;
}

WorkerProgressCounters WidgetWorkerFacility::progress_counters() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return {state_->progress_reported, state_->progress_emitted,
            state_->progress_coalesced, state_->progress_rejected,
            state_->progress_observer_failures};
}

bool WidgetWorkerFacility::cancel_requested(std::uint64_t task_id) const {
    if (task_id == 0) {
        return false;
    }
    std::lock_guard<std::mutex> lock(state_->mutex);
    const auto found = state_->workers.find(task_id);
    return found != state_->workers.end() &&
           found->second.cancel_requested;
}

bool WidgetWorkerFacility::report_progress(std::uint64_t task_id,
                                          std::uint64_t completed,
                                          std::uint64_t total) {
    return report_progress(state_, task_id, completed, total);
}

bool WidgetWorkerFacility::report_progress(
    std::shared_ptr<State> state, std::uint64_t task_id,
    std::uint64_t completed, std::uint64_t total) {
    if (task_id == 0 || !state) {
        return false;
    }
    WorkerProgressRecord record;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        const auto found = state->workers.find(task_id);
        if (found == state->workers.end()) {
            return false;
        }
        const WidgetWorkerEntry& entry = found->second;
        if (entry.state != WorkerState::Pending &&
            entry.state != WorkerState::Running) {
            return false;
        }
        record.worker_id = entry.task_id;
        record.name = entry.name;
        record.group = entry.group;
        record.completed = completed;
        record.total = total == 0 ? std::optional<std::uint64_t>()
                                  : std::optional<std::uint64_t>(total);
        ++state->progress_reported;
    }
    Message message;
    message.lane = Lane::Provider;
    message.coalesce_key =
        "worker-progress:" + std::to_string(task_id);
    message.replace_on_coalesce = true;
    message.fn = [state, record]() {
        deliver_progress(state, record);
    };
    const PostResult result = state->queue->post(std::move(message));
    std::lock_guard<std::mutex> lock(state->mutex);
    if (result == PostResult::Accepted) {
        ++state->progress_emitted;
        return true;
    }
    if (result == PostResult::Coalesced) {
        ++state->progress_coalesced;
        return true;
    }
    ++state->progress_rejected;
    return false;
}

void WidgetWorkerFacility::deliver_progress(
    const std::shared_ptr<State>& state,
    const WorkerProgressRecord& record) {
    std::vector<WorkerProgressObserver> observers;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        observers.reserve(state->progress_observers.size());
        for (const auto& [token, observer] : state->progress_observers) {
            (void)token;
            observers.push_back(observer);
        }
    }
    for (const auto& observer : observers) {
        try {
            observer(record);
        } catch (...) {
            std::lock_guard<std::mutex> lock(state->mutex);
            ++state->progress_observer_failures;
        }
    }
}

WidgetWorkerSubmission WidgetWorkerFacility::submit(
    std::string function_name, nlohmann::json input,
    CompletionCallback callback, Scope* scope, std::string group,
    bool exclusive, std::string name,
    std::optional<std::int64_t> deadline_ms,
    ProgressCallback progress_cb) {
    // Per-call deadline validation (RUN-052) precedes every state
    // mutation: nullopt keeps the facility default, 0 explicitly disables
    // the deadline, and every other value must land in
    // (0, kMaxWorkerDeadlineMs].
    if (deadline_ms.has_value() &&
        (*deadline_ms < 0 || *deadline_ms > kMaxWorkerDeadlineMs)) {
        throw std::invalid_argument(
            "widget worker deadline_ms must be 0 (disabled) or at most " +
            std::to_string(kMaxWorkerDeadlineMs));
    }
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
    const std::string selected_group =
        truncated_worker_text(group, kMaxWorkerGroupChars);
    const std::string display_name = truncated_worker_text(
        name.empty() ? function_name : name, kMaxWorkerNameChars);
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
        state_->callbacks.emplace(task_id, std::move(callback));
        WidgetWorkerEntry entry;
        entry.task_id = task_id;
        entry.name = display_name;
        entry.group = selected_group;
        entry.scope = scope;
        state_->workers.emplace(task_id, std::move(entry));
    }
    const WidgetWorkerFunction function = registration->function();
    const std::weak_ptr<State> weak_state = state_;
    const std::weak_ptr<const void> scope_lifetime =
        scope == nullptr ? std::weak_ptr<const void>{} : scope->lifetime();
    const bool scoped = scope != nullptr;

    auto task = [weak_state, task_id, function_name, function,
                 input = std::move(input), scope, scope_lifetime,
                 scoped, progress_cb]() mutable {
        const auto state = weak_state.lock();
        if (!state) {
            return;
        }
        apply_entry_state(state, task_id, WorkerState::Running);
        WidgetWorkerCompletion completion;
        completion.task_id = task_id;
        completion.function_name = function_name;
        try {
            // The worker reporter (RUN-051) is installed only around the
            // user function: reports cross the facility thread-safely and
            // never raise for a rejected or coalesced delivery, and the
            // submitter's progress hook fires only on this worker-thread
            // path, with its exceptions contained and counted.
            TlsProgressGuard progress_guard;
            tls_progress_reporter =
                [state, task_id,
                 progress_cb](std::uint64_t completed,
                                std::uint64_t total) {
                    WidgetWorkerFacility::report_progress(
                        state, task_id, completed, total);
                    if (progress_cb) {
                        try {
                            progress_cb(completed, total);
                        } catch (...) {
                            std::lock_guard<std::mutex> lock(
                                state->mutex);
                            ++state->progress_observer_failures;
                        }
                    }
                };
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
        message.fn = [weak_state, task_id,
                       completion = std::move(completion), scope, scope_lifetime,
                       scoped]() mutable {
            const auto delivery_state = weak_state.lock();
            if (!delivery_state) {
                return;
            }
            Scheduler::TimerId deadline = 0;
            CompletionCallback completion_callback;
            Scheduler* scheduler = nullptr;
            bool should_deliver = false;
            {
                std::lock_guard<std::mutex> lock(delivery_state->mutex);
                const auto timer = delivery_state->deadlines.find(task_id);
                if (timer != delivery_state->deadlines.end()) {
                    deadline = timer->second;
                    delivery_state->deadlines.erase(timer);
                }
                const bool was_outstanding =
                    delivery_state->outstanding.erase(task_id) != 0;
                delivery_state->per_call_deadline.erase(task_id);
                const auto callback_slot =
                    delivery_state->callbacks.find(task_id);
                if (callback_slot != delivery_state->callbacks.end()) {
                    completion_callback = std::move(callback_slot->second);
                    delivery_state->callbacks.erase(callback_slot);
                }
                scheduler = delivery_state->scheduler;
                const bool scope_gone =
                    scoped && scope_lifetime.expired();
                const bool scope_cancelled =
                    scoped && (scope_gone || scope->cancel_requested());
                if (was_outstanding && scope_cancelled) {
                    ++delivery_state->counters.cancelled;
                }
                should_deliver = was_outstanding && delivery_state->active &&
                                 !scope_cancelled && completion_callback;
            }
            if (deadline != 0 && scheduler != nullptr) {
                scheduler->cancel(deadline);
            }
            if (completion.ok) {
                apply_entry_state(
                    delivery_state, task_id,
                    should_deliver ? WorkerState::Completed
                                   : WorkerState::Cancelled);
            } else if (should_deliver) {
                apply_entry_state(delivery_state, task_id, WorkerState::Failed,
                                 "error");
            } else {
                apply_entry_state(delivery_state, task_id,
                                  WorkerState::Cancelled);
            }
            if (!should_deliver || !completion_callback) {
                return;
            }
            try {
                completion_callback(completion);
                std::lock_guard<std::mutex> lock(delivery_state->mutex);
                ++delivery_state->counters.delivered;
            } catch (...) {
                std::lock_guard<std::mutex> lock(delivery_state->mutex);
                ++delivery_state->counters.callback_failures;
            }
        };
        if (state->queue->post(std::move(message)) ==
            PostResult::Rejected) {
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
            state_->callbacks.erase(task_id);
            state_->workers.erase(task_id);
            ++state_->counters.rejected;
            return rejected(WidgetWorkerErrorCode::Saturated,
                            "widget worker executor is saturated or stopping");
        }
        ++state_->counters.submitted;
    }
    apply_entry_state(state_, task_id, WorkerState::Pending);
    if (exclusive && !selected_group.empty()) {
        std::vector<std::uint64_t> predecessor_ids;
        {
            std::lock_guard<std::mutex> lock(state_->mutex);
            for (const auto& [candidate_id, other] : state_->workers) {
                if (candidate_id != task_id &&
                    other.group == selected_group &&
                    !worker_state_terminal(other.state) &&
                    ((other.scope == nullptr && scope == nullptr) ||
                     other.scope == scope)) {
                    predecessor_ids.push_back(candidate_id);
                }
            }
        }
        for (const std::uint64_t predecessor_id : predecessor_ids) {
            (void)cancel(predecessor_id);
        }
    }
    // Per-call deadline arming (RUN-052): nullopt keeps the facility
    // completion timeout, 0 disables the timer entirely, and a positive
    // value arms the virtual-clock deadline that types its expiry.
    const std::int64_t armed_ms =
        deadline_ms.has_value() ? *deadline_ms : completion_timeout_ms_;
    if (deadline_ms.has_value() && *deadline_ms > 0) {
        std::lock_guard<std::mutex> lock(state_->mutex);
        state_->per_call_deadline.insert(task_id);
    }
    if (armed_ms > 0) {
        Scheduler::TimerId deadline = 0;
        try {
            deadline = state_->scheduler->call_later(
                armed_ms,
                [weak_state, task_id, function_name, scope, scope_lifetime,
                 scoped]() mutable {
                    const auto state = weak_state.lock();
                    if (!state) {
                        return;
                    }
                    CompletionCallback completion_callback;
                    bool scope_cancelled = false;
                    bool deadline_exceeded = false;
                    {
                        std::lock_guard<std::mutex> lock(state->mutex);
                        state->deadlines.erase(task_id);
                        deadline_exceeded =
                            state->per_call_deadline.count(task_id) != 0;
                        state->per_call_deadline.erase(task_id);
                        if (deadline_exceeded) {
                            const auto worker =
                                state->workers.find(task_id);
                            if (worker != state->workers.end()) {
                                // Per-call deadline expiry is a
                                // cooperative cancel request:
                                // still-running user code observes it
                                // through the public probe (RUN-052).
                                worker->second.cancel_requested = true;
                            }
                        }
                        if (!state->active ||
                            state->outstanding.erase(task_id) == 0) {
                            state->callbacks.erase(task_id);
                            return;
                        }
                        const auto callback_slot =
                            state->callbacks.find(task_id);
                        if (callback_slot != state->callbacks.end()) {
                            completion_callback =
                                std::move(callback_slot->second);
                            state->callbacks.erase(callback_slot);
                        }
                        const bool scope_gone =
                            scoped && scope_lifetime.expired();
                        scope_cancelled =
                            scoped && (scope_gone ||
                                       scope->cancel_requested());
                        if (scope_cancelled) {
                            ++state->counters.cancelled;
                        } else if (completion_callback) {
                            ++state->counters.timed_out;
                            ++state->counters.late_discarded;
                        }
                    }
                    if (scope_cancelled) {
                        apply_entry_state(state, task_id,
                                           WorkerState::Cancelled);
                        return;
                    }
                    apply_entry_state(state, task_id, WorkerState::Failed,
                                      "timeout");
                    if (!completion_callback) {
                        return;
                    }
                    WidgetWorkerCompletion completion;
                    completion.task_id = task_id;
                    completion.function_name = function_name;
                    completion.error =
                        deadline_exceeded
                            ? WidgetWorkerErrorCode::DeadlineExceeded
                            : WidgetWorkerErrorCode::CompletionTimeout;
                    try {
                        completion_callback(completion);
                        std::lock_guard<std::mutex> lock(
                            state->mutex);
                        ++state->counters.delivered;
                    } catch (...) {
                        std::lock_guard<std::mutex> lock(
                            state->mutex);
                        ++state->counters.callback_failures;
                    }
                }, scope);
        } catch (...) {
            // Arming failure unwinds the admission before the exception
            // propagates: the entry lands FAILED "error" and is removed,
            // exactly like the Python path.
            {
                std::lock_guard<std::mutex> lock(state_->mutex);
                state_->outstanding.erase(task_id);
                state_->callbacks.erase(task_id);
                state_->per_call_deadline.erase(task_id);
            }
            apply_entry_state(state_, task_id, WorkerState::Failed, "error");
            {
                std::lock_guard<std::mutex> lock(state_->mutex);
                state_->workers.erase(task_id);
            }
            throw;
        }
        {
            std::lock_guard<std::mutex> lock(state_->mutex);
            if (state_->active && state_->outstanding.count(task_id) != 0) {
                state_->deadlines.emplace(task_id, deadline);
            } else {
                state_->scheduler->cancel(deadline);
            }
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
        state_->per_call_deadline.erase(task_id);
        const auto worker = state_->workers.find(task_id);
        if (worker != state_->workers.end()) {
            // cancel() is a cooperative cancel request (RUN-052):
            // still-running user code observes it through the public
            // probe; the thread itself is never force-stopped.
            worker->second.cancel_requested = true;
        }
        state_->callbacks.erase(task_id);
        ++state_->counters.cancelled;
    }
    if (deadline != 0) {
        state_->scheduler->cancel(deadline);
    }
    apply_entry_state(state_, task_id, WorkerState::Cancelled);
    return true;
}

std::size_t WidgetWorkerFacility::cancel_group(const std::string& group,
                                               Scope* scope) {
    if (group.empty()) {
        return 0;
    }
    const std::string selected_group =
        truncated_worker_text(group, kMaxWorkerGroupChars);
    std::vector<std::uint64_t> member_ids;
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        for (const auto& [member_id, entry] : state_->workers) {
            if (entry.group == selected_group &&
                !worker_state_terminal(entry.state) &&
                ((entry.scope == nullptr && scope == nullptr) ||
                 entry.scope == scope)) {
                member_ids.push_back(member_id);
            }
        }
    }
    std::size_t ended = 0;
    for (const std::uint64_t member_id : member_ids) {
        if (cancel(member_id)) {
            ++ended;
        }
    }
    return ended;
}

void WidgetWorkerFacility::close() {
    std::vector<Scheduler::TimerId> deadlines;
    std::vector<std::uint64_t> live_ids;
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (!state_->active) {
            return;
        }
        state_->active = false;
        state_->counters.cancelled += state_->outstanding.size();
        for (auto& [entry_id, entry] : state_->workers) {
            (void)entry_id;
            if (!worker_state_terminal(entry.state)) {
                // close() marks every live entry cooperatively cancelled
                // (RUN-052); the still-running threads observe the flag
                // through the public probe and are never force-stopped.
                entry.cancel_requested = true;
                live_ids.push_back(entry.task_id);
            }
        }
        state_->outstanding.clear();
        state_->per_call_deadline.clear();
        deadlines.reserve(state_->deadlines.size());
        for (const auto& [timer_id, timer] : state_->deadlines) {
            (void)timer_id;
            deadlines.push_back(timer);
        }
        state_->deadlines.clear();
        state_->callbacks.clear();
    }
    for (const std::uint64_t live_id : live_ids) {
        apply_entry_state(state_, live_id, WorkerState::Cancelled);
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

std::optional<WorkerSnapshot> WidgetWorkerFacility::snapshot(
    std::uint64_t task_id) const {
    if (task_id == 0) {
        return std::nullopt;
    }
    std::lock_guard<std::mutex> lock(state_->mutex);
    const auto found = state_->workers.find(task_id);
    if (found == state_->workers.end()) {
        return std::nullopt;
    }
    const WidgetWorkerEntry& entry = found->second;
    WorkerSnapshot projected;
    projected.id = entry.task_id;
    projected.name = entry.name;
    projected.group = entry.group;
    projected.state = entry.state;
    return projected;
}

std::size_t WidgetWorkerFacility::live_worker_count() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    std::size_t live = 0;
    for (const auto& [entry_id, entry] : state_->workers) {
        (void)entry_id;
        if (!worker_state_terminal(entry.state)) {
            ++live;
        }
    }
    return live;
}

nlohmann::json WidgetWorkerFacility::worker_census() const {
    std::lock_guard<std::mutex> lock(state_->mutex);
    nlohmann::json entries = nlohmann::json::array();
    for (const auto& [entry_id, entry] : state_->workers) {
        (void)entry_id;
        if (worker_state_terminal(entry.state)) {
            continue;
        }
        if (entries.size() < kWorkerCensusBound) {
            entries.push_back({{"group", entry.group},
                               {"id", entry.task_id},
                               {"name", entry.name},
                               {"state", to_string(entry.state)}});
        }
    }
    const WidgetWorkerCounters counters = state_->counters;
    const std::size_t outstanding = state_->outstanding.size();
    const std::size_t max_pending =
        executor_ ? executor_->queue_capacity() : default_queue_capacity_;
    return {
        {"config",
         {{"completionTimeoutMs", completion_timeout_ms_},
          {"maxPending", max_pending}}},
        {"counters",
         {{"submitted", counters.submitted},
          {"rejected", counters.rejected},
          {"completed", counters.completed},
          {"delivered", counters.delivered},
          {"functionFailures", counters.function_failures},
          {"invalidResults", counters.invalid_results},
          {"queueRejected", counters.queue_rejected},
          {"cancelled", counters.cancelled},
          {"callbackFailures", counters.callback_failures},
          {"timedOut", counters.timed_out},
          {"lateDiscarded", counters.late_discarded},
          {"outstanding", outstanding}}},
        {"entries", std::move(entries)}};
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

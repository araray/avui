// Qualified-name custom-widget work delegation — file 05 §6.5,
// AVUI-WID-034. Calls cross the widget/runtime boundary as bounded exact JSON
// plus a stable qualified function name; executable callable objects never
// enter configuration, persistence, or task descriptors. Work runs on the
// bounded runtime executor and completion is delivered on queue lane 2.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/executor.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>

namespace avui {

constexpr std::size_t kWidgetWorkerMaxValueBytes = 1024 * 1024;
constexpr std::size_t kWidgetWorkerMaxNodes = 100'000;
constexpr std::size_t kWidgetWorkerMaxDepth = 64;
constexpr std::int64_t kWidgetWorkerDefaultCompletionTimeoutMs = 30000;

// Closed bounds of the per-call identity and census surface (RUN-048/050/055).
// Identity strings truncate with a visible marker; the census bound caps the
// live per-worker projection with a visible truncation flag upstream.
constexpr std::size_t kMaxWorkerNameChars = 256;
constexpr std::size_t kMaxWorkerGroupChars = 64;
constexpr std::size_t kWorkerCensusBound = 256;
constexpr std::size_t kMaxWorkerObservers = 64;

// The monotonic per-call lifecycle of RUN-048 (six states, textual t/12 §2
// mirror). Serialization uses the lowercase schema spellings.
enum class WorkerState : std::uint8_t {
    Pending,
    Running,
    Completed,
    Failed,
    Cancelled,
    Abandoned,
};

const char* to_string(WorkerState state) noexcept;

// Monotonic transition table of RUN-048: Pending admits Running or an
// early Cancelled/Failed; Running admits exactly one terminal; only
// Cancelled can decay to Abandoned (cancellation-grace expiry).
bool worker_transition_allowed(WorkerState prior, WorkerState next) noexcept;
bool worker_state_terminal(WorkerState state) noexcept;

// Bound one identity string by UTF-8 code points with a visible marker.
std::string truncated_worker_text(std::string_view value,
                                 std::size_t maximum);

// A value-copy projection of one tracked call (RUN-048/055). Entries persist
// past their terminal transition so `snapshot` can project the full
// lifecycle; the census counts only live states.
struct WorkerSnapshot {
    std::uint64_t id = 0;
    std::string name;
    std::string group;
    WorkerState state = WorkerState::Pending;
};

// One structured lifecycle transition record (RUN-049). Payload-free by
// construction: identity, scope kind/name, states, and a closed failure-kind
// domain — never a result value or message. `prior_state` is nullopt only
// on the admission record; the exception kind is empty for every state
// except Failed.
struct WorkerLifecycleRecord {
    std::uint64_t worker_id = 0;
    std::string name;
    std::string group;
    std::string scope_kind; // empty for a null scope
    std::string scope_name;
    std::optional<WorkerState> prior_state;
    WorkerState new_state = WorkerState::Pending;
    std::string exception_kind;
};

// Canonical camelCase document projection and its deterministic JSON
// (sorted keys, compact separators, raw UTF-8 — byte-identical to the
// Python realization over the shared corpus).
nlohmann::json worker_event_document(const WorkerLifecycleRecord& record);
std::string canonical_worker_event(const WorkerLifecycleRecord& record);

using WorkerEventObserver =
    std::function<void(const WorkerLifecycleRecord&)>;

// Visible accounting for the bounded observer channel (RUN-049): posted
// records are counted as emitted, lane-overflow posts as overflow, and
// observer exceptions as contained observer failures.
struct WorkerEventCounters {
    std::uint64_t emitted = 0;
    std::uint64_t overflow = 0;
    std::uint64_t observer_failures = 0;
};

using WidgetWorkerFunction =
    nlohmann::json (*)(const nlohmann::json& input);

bool valid_widget_worker_qualified_name(std::string_view value) noexcept;

struct WidgetWorkerRegistrationResult {
    bool ok = false;
    std::string diagnostic;
};

class WidgetWorkerRegistration {
  public:
    const std::string& name() const noexcept { return name_; }
    const std::string& origin() const noexcept { return origin_; }
    WidgetWorkerFunction function() const noexcept { return function_; }
    bool override_existing() const noexcept { return override_existing_; }

  private:
    friend class WidgetWorkerRegistry;
    WidgetWorkerRegistration(std::string name, WidgetWorkerFunction function,
                             std::string origin, bool override_existing)
        : name_(std::move(name)), function_(function),
          origin_(std::move(origin)),
          override_existing_(override_existing) {}

    std::string name_;
    WidgetWorkerFunction function_ = nullptr;
    std::string origin_;
    bool override_existing_ = false;
};

class WidgetWorkerRegistry {
  public:
    // A C++17 non-type template argument admits an actual linked free/static
    // function, not a capturing or non-capturing lambda object. The runtime
    // descriptor still carries only `name` and JSON.
    template <WidgetWorkerFunction Function>
    WidgetWorkerRegistrationResult add(std::string name, std::string origin,
                                       bool override_existing = false) {
        static_assert(Function != nullptr,
                      "widget worker function must not be null");
        return add_impl(WidgetWorkerRegistration(
            std::move(name), Function, std::move(origin), override_existing));
    }
    template <typename Callable>
    WidgetWorkerRegistrationResult add(std::string, Callable&&, std::string,
                                       bool = false) {
        static_assert(
            sizeof(Callable) == 0,
            "widget worker closures/callable objects are rejected; register "
            "an importable free function with registry.add<&function>(name, "
            "origin)");
        return {};
    }
    const WidgetWorkerRegistration* lookup(std::string_view name) const;
    std::vector<std::string> names() const;
    std::size_t size() const noexcept { return functions_.size(); }

  private:
    WidgetWorkerRegistrationResult add_impl(WidgetWorkerRegistration value);
    std::map<std::string, WidgetWorkerRegistration> functions_;
};

enum class WidgetWorkerErrorCode : std::uint8_t {
    None,
    InvalidFunction,
    UnknownFunction,
    InvalidPayload,
    Saturated,
    Closed,
    FunctionFailure,
    InvalidResult,
    CompletionTimeout,
};

const char* to_string(WidgetWorkerErrorCode code) noexcept;

struct WidgetWorkerSubmission {
    bool accepted = false;
    std::uint64_t task_id = 0;
    WidgetWorkerErrorCode error = WidgetWorkerErrorCode::None;
    std::string diagnostic;
};

struct WidgetWorkerCompletion {
    std::uint64_t task_id = 0;
    std::string function_name;
    bool ok = false;
    nlohmann::json result = nullptr;
    WidgetWorkerErrorCode error = WidgetWorkerErrorCode::None;
};

struct WidgetWorkerCounters {
    std::uint64_t submitted = 0;
    std::uint64_t rejected = 0;
    std::uint64_t completed = 0;
    std::uint64_t delivered = 0;
    std::uint64_t function_failures = 0;
    std::uint64_t invalid_results = 0;
    std::uint64_t queue_rejected = 0;
    std::uint64_t cancelled = 0;
    std::uint64_t callback_failures = 0;
    std::uint64_t timed_out = 0;
    std::uint64_t late_discarded = 0;
    std::uint64_t outstanding = 0;
};

// Application-owned and inert until the first accepted submission. A supplied
// executor is borrowed; the lazily created default executor is owned and joined
// by close(). Scope is optional, but passing the widget scope suppresses a late
// completion after cancellation/unmount.
class WidgetWorkerFacility {
  public:
    using CompletionCallback =
        std::function<void(const WidgetWorkerCompletion&)>;

    explicit WidgetWorkerFacility(
        Queue& queue, Scheduler& scheduler,
        std::shared_ptr<ThreadExecutor> executor = nullptr,
        std::size_t default_threads = 0,
        std::size_t default_queue_capacity =
            ThreadExecutor::kDefaultQueueCapacity,
        std::int64_t completion_timeout_ms =
            kWidgetWorkerDefaultCompletionTimeoutMs);
    ~WidgetWorkerFacility();

    WidgetWorkerFacility(const WidgetWorkerFacility&) = delete;
    WidgetWorkerFacility& operator=(const WidgetWorkerFacility&) = delete;

    WidgetWorkerRegistry& registry() { return registry_; }
    const WidgetWorkerRegistry& registry() const { return registry_; }

    WidgetWorkerSubmission submit(std::string function_name,
                                  nlohmann::json input,
                                  CompletionCallback callback,
                                  Scope* scope = nullptr,
                                  std::string group = "",
                                  bool exclusive = false,
                                  std::string name = "");
    bool cancel(std::uint64_t task_id);
    void close();
    bool closed() const;
    WidgetWorkerCounters counters() const;
    nlohmann::json inspect() const;

    // --- per-call worker lifecycle (RUN-048/049/050/053/055) ----------

    // Register one lifecycle-record observer; returns its token. Throws a
    // typed Error when the closed observer bound is exhausted.
    int add_worker_observer(WorkerEventObserver observer);
    // Remove one observer by token; false for unknown tokens.
    bool remove_worker_observer(int token);
    WorkerEventCounters event_counters() const;

    // Project one tracked call's current identity and state; nullopt for
    // unknown ids. Entries persist past their terminal transition.
    std::optional<WorkerSnapshot> snapshot(std::uint64_t task_id) const;

    // End same-group live members of one scope (RUN-050/053). Returns how
    // many members this call ended; unknown or empty groups return 0.
    std::size_t cancel_group(const std::string& group,
                             Scope* scope = nullptr);

    // Live (non-terminal) tracked calls; the census bound caps the entries
    // projection of worker_census().
    std::size_t live_worker_count() const;
    nlohmann::json worker_census() const;

  private:
    struct State;
    struct WidgetWorkerEntry {
        std::uint64_t task_id = 0;
        std::string name;
        std::string group;
        Scope* scope = nullptr; // non-owning; null for unscoped calls
        WorkerState state = WorkerState::Pending;
        std::string exception_kind;
        // Guards the lazy admission record: whichever thread first moves the
        // entry posts the PENDING record first, so a worker thread that
        // starts before submit finishes cannot strand the entry.
        bool pending_emitted = false;
    };

    static WorkerLifecycleRecord entry_record(
        const WidgetWorkerEntry& entry,
        std::optional<WorkerState> prior_state, WorkerState new_state,
        const std::string& exception_kind = "");
    // Apply one validated transition and post its record (RUN-049). Stale
    // or duplicate transitions drop silently; the admission record is
    // emitted lazily by whichever thread first moves the entry.
    static void apply_entry_state(const std::shared_ptr<State>& state,
                                 std::uint64_t task_id,
                                 WorkerState new_state,
                                 const std::string& exception_kind = "");
    // Post one record to the provider lane; observers never run inline.
    static void emit_worker_event(const std::shared_ptr<State>& state,
                                 const WorkerLifecycleRecord& record);
    static void deliver_worker_event(const std::shared_ptr<State>& state,
                                     const WorkerLifecycleRecord& record);

    std::shared_ptr<ThreadExecutor> ensure_executor();
    static bool validate_value(const nlohmann::json& value);

    WidgetWorkerRegistry registry_;
    std::shared_ptr<State> state_;
    std::shared_ptr<ThreadExecutor> executor_;
    std::size_t default_threads_;
    std::size_t default_queue_capacity_;
    std::int64_t completion_timeout_ms_;
    bool owns_executor_ = false;
};

} // namespace avui

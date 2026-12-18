// Application lifecycle core — owns the runtime queue, root scope, scheduler,
// and the ordered startup/shutdown state machine.
// 8-state lifecycle FSM per §4.3.1 (AVUI-RUN-025), sequence-numbered
// app.lifecycle.changed notifications (AVUI-RUN-026), and the fixed
// startup/shutdown step orderings of §4.3.3 (AVUI-RUN-029/030).
//
// Construction touches no terminal; RuntimeSession attaches backend/frame
// actions and performs terminal acquisition only through explicit startup.
#pragma once

#include <avui/core/error.hpp>
#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/runtime/transition.hpp>
#include <avui/runtime/view.hpp>
#include <avui/runtime/widget_worker.hpp>

namespace avui {

class RuntimeSession;
namespace tags {
class SelectionManager;
}

// §4.3.1 application lifecycle states (uppercase names per spec).
enum class AppState : std::uint8_t {
    CREATED,
    VALIDATING,
    STARTING,
    RUNNING,
    SUSPENDED,
    STOPPING,
    FAILED,
    TERMINATED,
};

const char* to_string(AppState state);

// Typed lifecycle error (AVUI-RUN-025): carries the current state, the
// attempted operation, and the application identity.
class LifecycleError : public Error {
public:
    LifecycleError(AppState current, std::string operation, std::string app_id);

    AppState current_state() const { return current_; }
    const std::string& operation() const { return operation_; }
    const std::string& app_id() const { return app_id_; }

private:
    AppState current_;
    std::string operation_;
    std::string app_id_;
};

// app.lifecycle.changed payload (AVUI-RUN-026).
struct LifecycleNotification {
    AppState from;
    AppState to;
    std::string reason;
    std::uint64_t sequence; // Application sequence domain
};

class Application {
public:
    // Uses an internal SystemClock.
    explicit Application(std::string app_id);
    // Uses the injected clock (e.g. VirtualClock in tests, AVUI-RUN-037).
    Application(std::string app_id, Clock& clock);

    Application(const Application&) = delete;
    Application& operator=(const Application&) = delete;

    const std::string& app_id() const { return app_id_; }
    AppState state() const { return state_; }

    Queue& queue() { return queue_; }
    WidgetWorkerFacility& widget_workers() { return widget_workers_; }
    const WidgetWorkerFacility& widget_workers() const {
        return widget_workers_;
    }
    Scope& root_scope() { return root_scope_; }
    Scheduler& scheduler() { return scheduler_; }
    TimerFacade& timers() { return timers_; }
    TransitionEngine& transitions() { return transitions_; }
    ViewRegistry& views() { return views_; }
    const ViewRegistry& views() const { return views_; }
    // The injected monotonic clock (AVUI-RUN-037); provider envelopes and
    // runtime-owned events stamp from it. Added for the M3b provider layer.
    Clock& clock() { return clock_; }

    // The Application's sequence domain (AVUI-RUN-033): queue messages and
    // lifecycle notifications share one total order.
    std::uint64_t next_sequence() { return ++sequence_; }

    // --- Lifecycle FSM (AVUI-RUN-025/026) ---

    bool can_transition(AppState to) const;
    // Throws LifecycleError when the edge is not in the §4.3.1 matrix.
    void transition(AppState to, std::string reason);

    using LifecycleObserver = std::function<void(const LifecycleNotification&)>;
    // Observer registration is teardown-owned: diagnostics collectors remove
    // their observer when they are destroyed.
    using LifecycleObserverId = std::uint64_t;
    LifecycleObserverId add_lifecycle_observer(LifecycleObserver observer);
    bool remove_lifecycle_observer(LifecycleObserverId id);

    // --- Startup / shutdown orderings (AVUI-RUN-029/030) ---

    using StepHook = std::function<void(Application&)>;
    using StepHookId = std::uint64_t;

    // Startup: CREATED -> VALIDATING (steps 1-3) -> STARTING (steps 4-10)
    // -> RUNNING (step 11). Must be called from CREATED.
    void run_startup();
    // Called by the backend/frame owner only after stage 10 reports a
    // successful commit. STARTING -> RUNNING is guarded by this marker.
    void confirm_first_frame_committed();
    // Shutdown per §4.3.3. Idempotent: repeated stop requests add no new
    // transitions (AVUI-RUN-026 rule 6). Cleanup errors are aggregated,
    // never fatal to the sequence (AVUI-RUN-031).
    void run_shutdown(std::string reason);

    // Ordered step names for instrumentation/tests.
    static const std::vector<std::string>& startup_step_names();
    static const std::vector<std::string>& shutdown_step_names();

    // Additional behavior appended to a named step (observation or test
    // doubles). The step's default action always runs first.
    StepHookId set_step_hook(std::string step_name, StepHook hook);
    bool remove_step_hook(StepHookId id);

    // Names of steps executed so far, in order.
    const std::vector<std::string>& executed_steps() const { return executed_steps_; }

    // Immutable shutdown reason, recorded at STOPPING entry (§4.3.3 step 1).
    const std::string& shutdown_reason() const { return shutdown_reason_; }
    // Aggregated cleanup errors, reported after restoration (AVUI-RUN-031).
    const std::vector<std::string>& cleanup_errors() const { return cleanup_errors_; }

    // --- Driving the queue (used by RuntimeSession and embedding hosts) ---

    // One cycle: post due timers, then drain one bounded batch.
    std::size_t drain_once();
    // Drain cycles until the queue is empty or `max_messages` is reached.
    std::size_t drain(std::size_t max_messages);

private:
    friend class RuntimeSession;
    friend class tags::SelectionManager;

    bool claim_runtime_session();
    void release_runtime_session();
    bool claim_selection_manager();
    void release_selection_manager();
    void run_step(const std::string& name, const std::function<void(Application&)>& action);
    void execute_startup_steps();
    void teardown_views_and_root(std::string_view context) noexcept;

    std::string app_id_;
    AppState state_ = AppState::CREATED;
    std::atomic<std::uint64_t> sequence_{0};

    SystemClock owned_clock_;
    Clock& clock_;
    Queue queue_;
    Scope root_scope_;
    Scheduler scheduler_;
    TimerFacade timers_;
    TransitionEngine transitions_;
    WidgetWorkerFacility widget_workers_;
    ViewRegistry views_;

    std::vector<std::pair<LifecycleObserverId, LifecycleObserver>> observers_;
    LifecycleObserverId next_lifecycle_observer_id_ = 0;
    struct StepHookEntry {
        StepHookId id = 0;
        StepHook hook;
    };
    std::map<std::string, std::vector<StepHookEntry>> step_hooks_;
    StepHookId next_step_hook_id_ = 0;
    bool runtime_session_bound_ = false;
    bool selection_manager_bound_ = false;
    bool first_frame_committed_ = false;
    std::vector<std::string> executed_steps_;
    std::string shutdown_reason_;
    std::vector<std::string> cleanup_errors_;
};

} // namespace avui

// Backend-neutral single-writer runtime session. This is the executable seam
// joining Application lifecycle, Backend input/wait/restoration, the bounded
// runtime Queue/Scheduler, and FramePipeline commits (AVUI-RUN-003/004/007,
// AVUI-RUN-029/030/033/039; AVUI-BCK-001/002/004).
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <memory>

#include <avui/backend/backend.hpp>
#include <avui/core/error.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/print_above.hpp>
#include <avui/runtime/stdio.hpp>

namespace avui {

class RuntimeSessionError : public Error {
public:
  explicit RuntimeSessionError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.lifecycle_error";
            options.scope = ErrorScope::Property;
            options.remediation = "Perform the operation from a legal lifecycle state.";
            return options;
        }()) {}
};

enum class SuspendFramePolicy : std::uint8_t {
    CommitPending,
    Clear,
};

// Composition hooks for application-owned services that deliberately stay
// outside the backend-neutral runtime layer. `pause` runs only after terminal
// restoration; `reacquired` receives the freshly rediscovered profile; and
// `resume` runs before the mandatory full-repair frame.
struct RuntimeSuspensionHooks {
    std::function<void()> pause;
    std::function<void(const backend::CapabilityProfile&)> reacquired;
    std::function<void()> resume;
};

struct RuntimeSessionConfig {
    // At most one input-lane batch is admitted from the backend per cycle.
    std::size_t max_backend_events_per_cycle = lane_batch_cap(Lane::Input);
    // Bounds event-loop wake latency for decoder timeouts and host shutdown.
    std::int64_t max_idle_wait_ms = 10;
    backend::InputModes input_modes{true, true, backend::MouseMode::Sgr1006,
                                    true};
    SuspendFramePolicy suspend_frame_policy =
        SuspendFramePolicy::CommitPending;
    // AVUI-CMD-007 print-above destinations. An empty write sink
    // writes to the process stdout; an empty failure sink leaves the
    // structured failures counted on the lane only.
    runtime::PrintAboveWriteSink print_above_write_sink;
    runtime::PrintAboveFailureSink print_above_failure_sink;
    // AVUI-PLG-026/027/028: strict development mode. When set, the
    // session installs the terminal-active stdio capture while a
    // non-headless backend owns the terminal — a headless backend never
    // touches the terminal, so the guard is skipped there exactly as in
    // the Python realization. Backend acquisition installs the guard,
    // terminal restoration releases it, and managed suspension releases
    // and reinstalls it around the external activity. Any captured
    // write escalates through the lifecycle lane as a scheduled
    // runtime.strict_stdio_write failure.
    bool strict_stdio = false;
    // Opt into capture without escalation. Strict mode always implies
    // capture. The optional sink runs on the originating iostream thread
    // or descriptor reader and must be thread-safe and nonblocking.
    bool capture_stdio = false;
    std::function<void(const runtime::StdioCaptureRecord&)> stdio_diagnostic_sink{};
};

struct RuntimeCycle {
    std::size_t backend_events = 0;
    std::size_t queue_messages = 0;
    bool frame_attempted = false;
    bool frame_committed = false;
    bool shutdown_requested = false;

    bool did_work() const {
        return backend_events != 0 || queue_messages != 0 || frame_attempted ||
               shutdown_requested;
    }
};

class RuntimeSession {
public:
    using EventHandler = std::function<void(Event&)>;

    // Construction is inert with respect to the terminal. Application,
    // Backend, FramePipeline, and Clock references must outlive the session.
    RuntimeSession(Application& application, backend::Backend& backend,
                   render::FramePipeline& pipeline,
                   RuntimeSessionConfig config = {});
    ~RuntimeSession();

    RuntimeSession(const RuntimeSession&) = delete;
    RuntimeSession& operator=(const RuntimeSession&) = delete;

    // Installs `handler` and returns the previously installed one, so a
    // composition layer (e.g. the testing event tap) can observe the
    // dispatched stream while forwarding to the prior handler, then restore
    // it exactly on close.
    EventHandler set_event_handler(EventHandler handler) {
        EventHandler previous = std::move(event_handler_);
        event_handler_ = std::move(handler);
        return previous;
    }
    void set_suspension_hooks(RuntimeSuspensionHooks hooks) {
        suspension_hooks_ = std::move(hooks);
    }

    // Observability frame-stat consumer (AVUI-OBS-008): invoked on the UI
    // writer after each attempted frame. The sink must never mutate runtime
    // or widget state.
    using FrameMetricsSink = std::function<void(const render::FrameMetrics&)>;
    void set_frame_metrics_sink(FrameMetricsSink sink) {
        frame_metrics_sink_ = std::move(sink);
    }

    // Execute ordered startup through the first successful frame. On any
    // failure after backend acquisition, ordered shutdown/restoration runs
    // before the exception propagates.
    void start();

    // One non-blocking event-loop cycle. Backend events enter lane 1 before
    // dispatch; timers and all lanes drain with Application fairness; at most
    // one frame is attempted afterward. Exceptions trigger restoration.
    RuntimeCycle run_cycle();

    // Explicit blocking host loop. Starts the session when it has not been
    // started yet, so hosts driving run_cycle() directly can switch to the
    // blocking loop without a duplicate-start error. Waiting is delegated to
    // Backend under a runtime-computed bound; no polling sleep or terminal
    // call leaks out.
    void run();

    // True once start() has bound the UI-writer thread.
    bool started() const { return writer_bound_; }

    // Thread-safe host stop request. It enters lane 0 and therefore preempts
    // ordinary work without making the calling thread a terminal writer.
    PostResult request_shutdown(std::string reason);

    // AVUI-CMD-007: emit one bounded line above the live region. Valid
    // only inside a managed suspension; elsewhere it is a no-op with
    // zero terminal writes and exactly one structured failure. The UI
    // writer's accepted lines drain immediately; other threads' lines
    // stay queued until the resume drain.
    bool print_above(std::string_view text);

    // Release terminal ownership around one blocking external activity and
    // return only after capability/size rediscovery and a successful full
    // repair. The operation is UI-writer-only and non-nestable.
    void suspend_for(std::function<void()> external_activity);

    const backend::CapabilityProfile* capabilities() const {
        return capabilities_;
    }
    const backend::InputModes& effective_input_modes() const {
        return effective_input_modes_;
    }
    bool backend_started() const { return backend_started_; }
    bool suspension_in_progress() const { return suspension_in_progress_; }
    // The terminal guard skips headless backends. Its bounded history
    // and counters remain available after restoration.
    bool stdio_capture_active() const;
    std::vector<runtime::StdioCaptureRecord> stdio_diagnostics() const;
    std::uint64_t stdio_writes() const;
    std::uint64_t stdio_diagnostics_dropped() const;

private:
    friend class TerminalSession;

    RuntimeCycle run_cycle_impl();
    std::size_t pump_backend_events();
    std::optional<Event> post_event(Event event);
    std::int64_t next_wait_ms() const;
    void assert_writer(const char* operation) const;
    void prepare_suspend_frame();
    void resume_from_suspension();
    void fail_and_shutdown(const std::string& reason) noexcept;
    // Strict-stdio guard lifecycle (AVUI-PLG-026/027/028). Install runs
    // in the acquire/resume step path after the backend reports its
    // capabilities; release is idempotent and always precedes the
    // backend's own restoration writes.
    void install_stdio_guard();
    void release_stdio_guard() noexcept;
    // Shared state between the guard's violation sink (reader thread) and
    // the posted lifecycle escalation (writer thread): the first
    // violation is retained and raised once.
    struct StdioEscalation;

    Application& app_;
    backend::Backend& backend_;
    render::FramePipeline& pipeline_;
    RuntimeSessionConfig config_;
    EventHandler event_handler_;
    RuntimeSuspensionHooks suspension_hooks_;
    FrameMetricsSink frame_metrics_sink_;
    runtime::print_above_t print_above_;
    std::deque<Event> deferred_events_;
    const backend::CapabilityProfile* capabilities_ = nullptr;
    backend::InputModes effective_input_modes_;
    std::thread::id writer_thread_;
    bool writer_bound_ = false;
    bool backend_touched_ = false;
    bool backend_started_ = false;
    bool suspension_in_progress_ = false;
    bool terminal_released_for_suspension_ = false;
    std::array<Application::StepHookId, 3> step_hooks_{};
    bool application_claimed_ = false;
    std::unique_ptr<runtime::TerminalStdioCapture> stdio_guard_;
    std::shared_ptr<StdioEscalation> stdio_escalation_;
};

} // namespace avui

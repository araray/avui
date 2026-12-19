// Stable native embedding surface — the host-owned runtime context of
// spec file 11 §12.2 (AVUI-CPP-016/017/020/021/022; AVUI-REL-011/012/013
// foundations; AVUI-API-003/004 stable-tier classification).
//
// Host ownership contract (AVUI-CPP-016/017): constructing avui::Runtime is
// side-effect-free — no terminal, thread, signal, locale, stdio, network,
// plugin-scan, or provider-start interaction happens at load or construction
// time. Every host integration point (clock, log sink, worker pool, terminal
// backend factory, secrets, storage root) is an explicit RuntimeOptions
// field; nothing is discovered through globals. The owned worker pool is
// created lazily on the first spawn_worker(), never at construction.
//
// Event-loop contract (AVUI-CPP-020): run_loop() is an explicit blocking
// host loop, run_loop_once() is one bounded cycle for host-driven schedulers,
// and post_to_ui() is the ONLY cross-thread path into UI state — bounded by
// the Table 4.7 lane capacities with the queue's explicit overflow policy
// surfaced as PostResult. No hidden global event loop exists.
//
// Worker contract (AVUI-CPP-021, AVUI-RUN-040): spawn_worker() runs blocking
// work on the bounded executor; completions are delivered on the runtime
// queue (lane 2), never directly on the worker, and worker lifetimes attach
// to the application scope/cancellation tree.
//
// Single-writer contract (AVUI-CPP-022): the terminal acquisition thread is
// the UI writer. run_loop()/run_loop_once() assert writer-thread affinity and
// fail with a structured avui::Error (runtime.writer_affinity) on violation;
// foreign threads hand off exclusively through post_to_ui().
#pragma once

#include <atomic>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
#include <utility>

#include <avui/backend/backend.hpp>
#include <avui/observability/logs.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/session.hpp>
#include <avui/secrets/provider.hpp>

namespace avui {

class Runtime;
class TerminalSession;

// Host diagnostics sink: receives one bounded, sanitized record per emission
// (AVUI-OBS-001 field discipline). AVUI never writes to stdout/stderr outside
// an active TerminalSession (AVUI-CPP-016), so without a sink diagnostics are
// dropped by default. The sink must be thread-safe and must not throw; any
// escaping exception is contained and counted by the runtime.
using LogSink = std::function<void(const observability::LogRecord&)>;

// Terminal acquisition hook. Called exactly once per TerminalSession
// acquisition, on the runtime context (writer) thread; constructing the
// backend object itself must be side-effect-free — terminal modes are
// negotiated by Backend::initialize() during ordered startup. Production
// hosts pass avui::backend::ansi_vt::make_native_terminal_backend; tests and
// headless hosts inject their own Backend through TerminalOptions instead.
using BackendFactory = std::function<std::unique_ptr<backend::Backend>()>;

// Explicit dependency injection for the embedding runtime (AVUI-CPP-017).
// Defaults are inert: no clock injection selects an owned monotonic
// SystemClock, no log sink drops diagnostics, no backend factory makes
// terminal acquisition fail with the structured terminal.unavailable error,
// and no worker executor creates the bounded default pool lazily.
struct RuntimeOptions {
    // Application identity (lifecycle notifications, diagnostics, crash
    // reports). Must be non-empty.
    std::string app_id = "avui.embedded";

    // Injected monotonic clock (AVUI-RUN-037), e.g. VirtualClock in
    // conformance tests. nullptr selects a runtime-owned SystemClock.
    Clock* clock = nullptr;

    // Host log sink; nullptr drops diagnostics (AVUI-CPP-016 default).
    LogSink log_sink;

    // Rebirth test seam. When non-empty it is invoked exactly once per
    // rebirth, on the rebirth (writer) thread, between the two gate
    // phases of Runtime::ensure_live_application() — the one window
    // where the application optional is empty while the rebirth gate is
    // free, which makes the gate-protected foreign paths genuinely
    // observable in that state: post_to_ui() / request_shutdown() answer
    // with the structured runtime.rebirth_in_progress error and a worker
    // completion takes the counted drop+forget path. The hook runs with
    // no runtime lock held: it may call the foreign-thread runtime APIs
    // (they take their own gates) but must not re-enter the writer-thread
    // driving primitives, and it must not throw — a throwing hook is
    // contained, counted (Runtime::rebirth_observer_failures()), and the
    // rebirth completes regardless. Default-empty: production rebirth is
    // unchanged apart from the two-phase gate split.
    std::function<void()> rebirth_observer;

    // Per-cycle event-loop bounds handed to the canonical RuntimeSession
    // (backend event batch cap, bounded idle wait) and the input modes
    // negotiated at acquisition. TerminalOptions may override per session.
    RuntimeSessionConfig session;

    // Frame scheduling/render policy for the session's FramePipeline.
    render::PipelineConfig pipeline;

    // Worker pool (AVUI-RUN-040): a non-null executor is borrowed (the host
    // owns its lifetime and shutdown); otherwise the runtime lazily creates
    // and owns a ThreadExecutor sized by worker_threads /
    // worker_queue_capacity (0 selects the bounded defaults).
    std::shared_ptr<ThreadExecutor> worker_executor;
    std::size_t worker_threads = 0;
    std::size_t worker_queue_capacity = ThreadExecutor::kDefaultQueueCapacity;

    // Default terminal acquisition hook (nullptr -> terminal.unavailable).
    BackendFactory backend_factory;

    // Host-owned secrets and storage integration points. AVUI constructs no
    // hidden provider or filesystem client: a null provider leaves secret
    // references unresolvable, and an absent state directory keeps the
    // runtime from touching the host filesystem.
    std::shared_ptr<secrets::SecretProvider> secret_provider;
    std::optional<std::filesystem::path> state_directory;

    // Throws std::invalid_argument on contradictory or out-of-domain fields.
    void validate() const;
};

// Outcome delivered to the spawn_worker completion callback on the UI writer
// (queue lane 2). `error` is a bounded, sanitized message; `cancelled` means
// cancellation was requested before delivery — cancelled work never invokes
// the completion callback.
struct WorkerOutcome {
    std::uint64_t id = 0;
    bool ok = false;
    std::string error; // empty when ok
};

namespace detail {
struct WorkerState {
    std::atomic<bool> cancelled{false};
    std::atomic<bool> done{false};
};
} // namespace detail

// Handle to one spawn_worker submission. Copyable, thread-safe, and safe to
// outlive the runtime (operations on a dead runtime report not-done/false).
class WorkerHandle {
public:
    WorkerHandle() = default;

    std::uint64_t id() const noexcept { return id_; }
    bool valid() const noexcept { return static_cast<bool>(state_); }
    // True once the task has run (or been dropped) regardless of outcome.
    bool done() const noexcept {
        return state_ && state_->done.load(std::memory_order_acquire);
    }
    // Cooperative cancellation (AVUI-RUN-036): a queued or running task is
    // not preempted, but its completion is never delivered to the UI.
    // Returns false when the task had already finished. Idempotent.
    bool cancel() const noexcept {
        if (!state_) {
            return false;
        }
        const bool was_done = state_->done.load(std::memory_order_acquire);
        state_->cancelled.store(true, std::memory_order_release);
        return !was_done;
    }

private:
    friend class Runtime;
    WorkerHandle(std::shared_ptr<detail::WorkerState> state, std::uint64_t id)
        : state_(std::move(state)), id_(id) {}

    std::shared_ptr<detail::WorkerState> state_;
    std::uint64_t id_ = 0;
};

// The canonical host-owned runtime context (spec file 11 §12.2). Owns the
// Application (queue, scope tree, scheduler, widget-worker facility) and the
// bounded default worker pool; binds the single-writer thread identity at
// terminal acquisition; exposes the four public driving primitives
// run_loop / run_loop_once / post_to_ui / spawn_worker.
//
// The application is held as an optional so a released lifecycle can be
// reborn at the next acquisition: release() still ends the lifecycle
// (TERMINATED), and ensure_live_application() replaces the dead one with a
// fresh Application of the same identity instead of failing.
//
// Threading: post_to_ui(), request_shutdown(), spawn_worker(), cancel() and
// the log sink may run on any thread. run_loop(), run_loop_once(), and
// TerminalSession acquisition run on the single writer thread.
class Runtime {
public:
    // Side-effect-free (AVUI-CPP-017): validates options and wires the
    // Application. Throws std::invalid_argument on invalid options.
    explicit Runtime(RuntimeOptions options = {});
    ~Runtime();

    Runtime(const Runtime&) = delete;
    Runtime& operator=(const Runtime&) = delete;

    const RuntimeOptions& options() const noexcept { return options_; }
    // Writer-thread-only by contract: the returned reference is naked
    // against the rebirth window (app_ is momentarily empty while
    // ensure_live_application() swaps the lifecycle), so foreign-thread
    // callers must go through post_to_ui()/spawn_worker() or
    // ensure_live_application() instead. Every in-repo caller runs on the
    // writer thread (terminal acquisition, replay drain, session teardown).
    Application& application() noexcept { return *app_; }
    // The live application, reborn when the current lifecycle is dead: a
    // TERMINATED or FAILED lifecycle (release() ends TERMINATED) is replaced
    // with a fresh Application carrying the SAME app_id and the SAME
    // injected clock, the worker-scope cleanup re-arms on the fresh root
    // scope, one observability note is emitted, and the per-runtime loop
    // budget resets with the fresh lifecycle; a live lifecycle
    // (CREATED…STOPPING) is returned unchanged. Runs on the UI-writer
    // thread during terminal acquisition. The replacement runs in two
    // app_gate_ phases — reset under the gate, the
    // RuntimeOptions::rebirth_observer seam gate-free in between,
    // re-emplace under the gate — so a foreign post_to_ui() /
    // request_shutdown() / spawn_worker() caller sees, in causal order:
    // the old application, the structured runtime.rebirth_in_progress
    // error inside the seam window, or the reborn one (the optional
    // storage address is stable, so a pre-rebirth queue capture stays
    // valid); a worker completion landing in the window is dropped and
    // forgotten. The empty optional is never dereferenced: every
    // gate-protected path dereferences only after its has_value() check.
    Application& ensure_live_application();
    Clock& clock() noexcept { return *clock_; }

    // --- Single-writer identity (AVUI-CPP-022) ---

    // The writer binds at terminal acquisition. is_writer_thread() is false
    // on every thread until then.
    bool writer_bound() const;
    bool is_writer_thread() const;
    // Throws avui::Error (runtime.writer_affinity) when called off-writer.
    void assert_writer_thread(const char* operation) const;

    // --- Event loop (AVUI-CPP-020) ---

    // Blocking host loop over the canonical RuntimeSession: starts the
    // session on first entry, then cycles until shutdown. Returns 0 on an
    // orderly TERMINATED exit, 1 otherwise. Throws avui::Error
    // (terminal.not_acquired) without an active TerminalSession,
    // (runtime.nested_run_loop) on reentry from a handler, or
    // (runtime.loop_closed) after the loop has already completed; failure
    // paths restore the terminal before propagating (AVUI-REL-011/012).
    int run_loop();

    // One bounded cycle for host-driven schedulers (at most one backend
    // batch, one queue drain budget, one frame). Starts the session on first
    // call. Writer-thread only; same structured-error rules as run_loop()
    // except that calling it after termination surfaces the lifecycle error
    // of the canonical session.
    RuntimeCycle run_loop_once();

    // Thread-safe shutdown request entering queue lane 0 (emergency slot);
    // never makes the calling thread a terminal writer. A request racing
    // the rebirth window of a re-acquisition fails with the structured
    // avui::Error (runtime.rebirth_in_progress) instead of touching the
    // empty storage.
    PostResult request_shutdown(std::string reason);

    // --- Cross-thread handoff (AVUI-CPP-020/022) ---

    // The ONLY foreign-thread path into UI state. Bounded by the Table 4.7
    // lane capacities; the explicit overflow policy is surfaced as the
    // PostResult (Rejected/Coalesced/OverflowCollapsed) plus the queue
    // counters — posting never blocks and never grows unboundedly. A post
    // racing the rebirth window of a re-acquisition fails with the
    // structured avui::Error (runtime.rebirth_in_progress) instead of
    // touching the empty storage.
    PostResult post_to_ui(std::function<void()> fn,
                          Lane lane = Lane::Provider,
                          std::string coalesce_key = {});

    // --- Workers (AVUI-CPP-021, AVUI-RUN-040) ---

    using WorkerTask = std::function<void()>;
    using WorkerCompletion = std::function<void(const WorkerOutcome&)>;

    // Runs `task` on the bounded executor; the optional completion is posted
    // to queue lane 2 and therefore always runs on the UI writer, never on
    // the worker. Task exceptions are contained into WorkerOutcome::error.
    // Throws avui::Error (runtime.worker_saturated, retry_safe) when the
    // bounded submission queue is full — it never blocks the caller — or
    // (runtime.rebirth_in_progress) when the queue capture races the
    // rebirth window. A completion that itself races rebirth is dropped
    // and its worker forgotten: the reborn application neither knows nor
    // needs a pre-rebirth worker's completion (deterministically
    // reachable in tests through the rebirth_observer seam).
    WorkerHandle spawn_worker(WorkerTask task,
                              WorkerCompletion completion = {});

    // Census of outstanding spawn_worker submissions: registered at spawn,
    // forgotten on delivered completion, on the rebirth-window drop, on a
    // cancelled/skipped delivery, or on submission failure. Read-only,
    // thread-safe, and taken under the workers mutex alone.
    std::size_t outstanding_workers() const;

    // --- Diagnostics (AVUI-CPP-016) ---

    // Emit one bounded record to the host log sink (dropped when no sink is
    // configured). Thread-safe; sink exceptions are contained and counted.
    void log(observability::LogCategory category, observability::LogLevel level,
             std::string_view message);

    // Bounded count of host log-sink exceptions contained by log().
    std::uint64_t log_sink_failures() const noexcept {
        return log_sink_failures_.load(std::memory_order_acquire);
    }

    // Bounded count of rebirth-observer exceptions contained by
    // ensure_live_application(); a contained observer failure never leaves
    // the application optional empty past the rebirth.
    std::uint64_t rebirth_observer_failures() const noexcept {
        return rebirth_observer_failures_.load(std::memory_order_acquire);
    }

private:
    friend class TerminalSession;

    // Terminal acquisition protocol (single acquisition owner).
    bool try_acquire_terminal();
    void release_terminal();
    void bind_writer_thread();
    void unbind_writer_thread();
    RuntimeSession* active_session() const;
    void set_active_session(RuntimeSession* session);

    ThreadExecutor& ensure_worker_executor();
    void cancel_all_workers() noexcept;
    void forget_worker(std::uint64_t id);

    RuntimeOptions options_;
    SystemClock owned_clock_;
    Clock* clock_;
    std::optional<Application> app_;
    // Rebirth gate (deadlock-isolated): serializes foreign-thread
    // dereferences of app_ (post_to_ui, request_shutdown, the
    // spawn_worker queue capture, worker completion posts, log) against
    // each rebirth phase of ensure_live_application(). Rebirth acquires
    // it twice — around the reset, then around the re-emplace — and the
    // seam window between the phases leaves the gate FREE while app_ is
    // empty; that window is what makes the has_value() arms of the
    // gate-protected paths (the structured runtime.rebirth_in_progress
    // error and the counted worker-completion drop) genuinely reachable.
    // Held otherwise only across short queue().post() calls; it is
    // acquired with no other runtime mutex held and released before
    // workers_mutex_/worker_lifetime_mutex_ is taken, so no lock cycle
    // can form. Only nesting: app_gate_ -> Queue::mutex_ (a leaf).
    mutable std::mutex app_gate_;

    mutable std::mutex state_mutex_;
    std::thread::id writer_thread_;
    bool writer_bound_ = false;
    bool terminal_acquired_ = false;
    RuntimeSession* active_session_ = nullptr;

    bool in_loop_ = false; // writer-thread only
    bool loop_completed_ = false;

    std::shared_ptr<ThreadExecutor> worker_executor_;
    bool owns_worker_executor_ = false;
    mutable std::mutex workers_mutex_;
    std::map<std::uint64_t, std::shared_ptr<detail::WorkerState>> workers_;
    std::uint64_t next_worker_id_ = 1;
    Scope::CleanupId worker_scope_cleanup_ = 0;
    // Destruction gate for workers on a borrowed executor: a queued task that
    // has not started when the runtime is destroyed skips all runtime state;
    // ~Runtime waits out tasks that already started.
    std::mutex worker_lifetime_mutex_;
    std::condition_variable worker_lifetime_cv_;
    std::size_t in_flight_workers_ = 0;
    bool destroying_ = false;

    mutable std::atomic<std::uint64_t> log_sink_failures_{0};
    mutable std::atomic<std::uint64_t> rebirth_observer_failures_{0};
};

} // namespace avui

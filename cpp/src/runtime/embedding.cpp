#include <avui/runtime/embedding.hpp>

#include <exception>
#include <stdexcept>
#include <utility>

#include <avui/core/error.hpp>

namespace avui {

namespace {

constexpr std::size_t kMaxWorkerErrorBytes = 512;

std::string bounded_worker_error(const char* what) {
    std::string message = what != nullptr ? what : "unknown worker failure";
    if (message.size() > kMaxWorkerErrorBytes) {
        message.resize(kMaxWorkerErrorBytes);
    }
    return message;
}

// A foreign-thread entry point that lost the race against the writer-thread
// rebirth in ensure_live_application(): between the reset and re-emplace
// phases the optional is empty, so the dereference is refused as a
// structured error instead of being undefined behavior. The window is
// transient — the caller may retry once the re-acquisition completes.
[[noreturn]] void throw_rebirth_in_progress(const char* operation) {
    Error::Options options;
    options.code = "runtime.rebirth_in_progress";
    options.category = ErrorCategory::Runtime;
    options.scope = ErrorScope::Application;
    options.context = {{"operation", operation}};
    throw Error(std::string("avui::Runtime::") + operation +
                    " raced the application rebirth window",
                options);
}

} // namespace

void RuntimeOptions::validate() const {
    if (app_id.empty()) {
        throw std::invalid_argument(
            "avui::RuntimeOptions: app_id must not be empty");
    }
    if (worker_executor && worker_threads != 0) {
        throw std::invalid_argument(
            "avui::RuntimeOptions: worker_threads conflicts with an injected "
            "worker_executor");
    }
}

Runtime::Runtime(RuntimeOptions options)
    : options_(std::move(options)),
      clock_(options_.clock != nullptr ? options_.clock
                                       : static_cast<Clock*>(&owned_clock_)),
      app_(std::in_place, options_.app_id, *clock_),
      worker_executor_(options_.worker_executor) {
    options_.validate();
    // Worker lifetimes attach to the application scope/cancellation tree
    // (AVUI-CPP-021): root-scope teardown cancels outstanding workers during
    // ordered shutdown. Registration is inert — no thread is created here.
    worker_scope_cleanup_ = app_->root_scope().on_cleanup(
        [this] { cancel_all_workers(); });
}

Runtime::~Runtime() {
    // Close the gate first: queued tasks that have not started skip all
    // runtime state. Then cancel outstanding workers and drain/join the
    // owned pool before any member the workers reference (queue, registry)
    // is destroyed.
    {
        std::lock_guard<std::mutex> lock(worker_lifetime_mutex_);
        destroying_ = true;
    }
    cancel_all_workers();
    if (owns_worker_executor_ && worker_executor_) {
        worker_executor_->shutdown();
    }
    // Borrowed-executor tasks that already started must leave runtime state
    // before members are destroyed. (Destruction while host tasks run
    // indefinitely on a borrowed executor is a host contract violation; the
    // owned pool always terminates.)
    std::unique_lock<std::mutex> lock(worker_lifetime_mutex_);
    worker_lifetime_cv_.wait(lock, [this] { return in_flight_workers_ == 0; });
    lock.unlock();
    if (worker_scope_cleanup_ != 0) {
        (void)app_->root_scope().remove_cleanup(worker_scope_cleanup_);
        worker_scope_cleanup_ = 0;
    }
}

Application& Runtime::ensure_live_application() {
    const AppState state = app_->state();
    if (state != AppState::TERMINATED && state != AppState::FAILED) {
        return *app_;
    }
    // Rebirth: the dead lifecycle already went through ordered root-scope
    // teardown (release() ends TERMINATED, session failure FAILED), so the
    // old Application can be destroyed and re-created with the same
    // identity and injected clock. The old cleanup id is stale — teardown
    // cleared the dead root scope — so the worker hook re-arms on the
    // fresh one.
    const std::string app_id = options_.app_id;
    worker_scope_cleanup_ = 0;
    {
        // Rebirth phase 1: the gate serializes the reset against the
        // gate-protected foreign paths (post_to_ui, request_shutdown, the
        // spawn_worker queue capture, worker completion posts, log), so the
        // old Application is destroyed with no concurrent dereference. The
        // gate then RELEASES before the fresh Application exists: in the
        // seam window below, app_ is empty while the gate is free, and a
        // foreign path that acquires the gate in that gap observes the
        // emptiness through its has_value() check — post_to_ui() /
        // request_shutdown() answer with the structured
        // runtime.rebirth_in_progress error, a worker completion is
        // dropped and forgotten. A foreign observer therefore sees old
        // application -> structured error -> reborn application, in that
        // causal order; the empty optional itself is never dereferenced
        // (each gate section dereferences only after has_value() passes).
        std::lock_guard<std::mutex> gate(app_gate_);
        app_.reset();
    }
    // Rebirth test seam (RuntimeOptions::rebirth_observer): invoked only
    // here, between the phases — the one window where the empty optional
    // is observable through the gate-protected paths. Default-empty in
    // production, and the body runs on this writer thread with NO runtime
    // lock held, so it may call the foreign-thread runtime APIs (they take
    // their own gates) but must not re-enter the writer-thread driving
    // primitives. A throwing observer is contained and counted — phase 2
    // below runs regardless, so the empty window can never leak out of
    // this function.
    if (options_.rebirth_observer) {
        try {
            options_.rebirth_observer();
        } catch (...) {
            // The rebirth seam must never fault the rebirth itself.
            rebirth_observer_failures_.fetch_add(1, std::memory_order_acq_rel);
        }
    }
    {
        // Rebirth phase 2: re-acquire the gate (nothing else held) and
        // re-emplace in the same optional storage, so pre-rebirth queue
        // captures stay valid. The Application ctor never calls back into
        // Runtime (it only wires members and stores lambdas capturing the
        // Application's own this), so the gate spans the emplace with no
        // re-entry risk.
        std::lock_guard<std::mutex> gate(app_gate_);
        app_.emplace(app_id, *clock_);
        // A fresh lifecycle gets a fresh loop budget (AVUI-CPP-020); safe
        // because rebirth runs on the writer thread, never inside a live
        // loop, and the loop drivers are writer-thread only.
        loop_completed_ = false;
    }
    // app_ presence changes only on this (writer) thread, which is right
    // here, so the re-arm and the rebirth note run outside the gate on the
    // reborn application.
    worker_scope_cleanup_ = app_->root_scope().on_cleanup(
        [this] { cancel_all_workers(); });
    log(observability::LogCategory::Lifecycle, observability::LogLevel::Info,
        "application lifecycle reborn for re-acquisition");
    return *app_;
}

bool Runtime::writer_bound() const {
    std::lock_guard<std::mutex> lock(state_mutex_);
    return writer_bound_;
}

bool Runtime::is_writer_thread() const {
    std::lock_guard<std::mutex> lock(state_mutex_);
    return writer_bound_ && writer_thread_ == std::this_thread::get_id();
}

void Runtime::assert_writer_thread(const char* operation) const {
    if (!is_writer_thread()) {
        Error::Options options;
        options.code = "runtime.writer_affinity";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        options.context = {{"operation", operation},
                           {"writer_bound", writer_bound()}};
        throw Error(std::string("avui::Runtime::") + operation +
                        " called outside the UI-writer thread",
                    options);
    }
}

void Runtime::bind_writer_thread() {
    std::lock_guard<std::mutex> lock(state_mutex_);
    if (writer_bound_ && writer_thread_ != std::this_thread::get_id()) {
        Error::Options options;
        options.code = "runtime.writer_affinity";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        options.context = {{"operation", "terminal acquisition"}};
        throw Error("avui::Runtime: terminal acquisition must happen on the "
                    "UI-writer thread",
                    options);
    }
    writer_thread_ = std::this_thread::get_id();
    writer_bound_ = true;
}

void Runtime::unbind_writer_thread() {
    std::lock_guard<std::mutex> lock(state_mutex_);
    writer_bound_ = false;
    writer_thread_ = std::thread::id{};
}

bool Runtime::try_acquire_terminal() {
    std::lock_guard<std::mutex> lock(state_mutex_);
    if (terminal_acquired_) {
        return false;
    }
    terminal_acquired_ = true;
    return true;
}

void Runtime::release_terminal() {
    std::lock_guard<std::mutex> lock(state_mutex_);
    terminal_acquired_ = false;
    active_session_ = nullptr;
}

RuntimeSession* Runtime::active_session() const {
    std::lock_guard<std::mutex> lock(state_mutex_);
    return active_session_;
}

void Runtime::set_active_session(RuntimeSession* session) {
    std::lock_guard<std::mutex> lock(state_mutex_);
    active_session_ = session;
}

int Runtime::run_loop() {
    if (in_loop_) {
        Error::Options options;
        options.code = "runtime.nested_run_loop";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        throw Error("avui::Runtime::run_loop is not reentrant", options);
    }
    RuntimeSession* session = active_session();
    if (session == nullptr) {
        Error::Options options;
        options.code = "terminal.not_acquired";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Backend;
        throw Error(
            "avui::Runtime::run_loop requires an active TerminalSession",
            options);
    }
    assert_writer_thread("run_loop");
    if (loop_completed_ || app_->state() == AppState::TERMINATED) {
        Error::Options options;
        options.code = "runtime.loop_closed";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        options.lifecycle_state = to_string(app_->state());
        throw Error(
            "avui::Runtime::run_loop called after the loop has closed",
            options);
    }

    in_loop_ = true;
    struct LoopGuard {
        Runtime& runtime;
        ~LoopGuard() { runtime.in_loop_ = false; }
    } guard{*this};

    // RuntimeSession::run() starts the session on first entry and restores
    // the terminal on every failure path before propagating (AVUI-REL-011).
    session->run();
    loop_completed_ = true;
    return app_->state() == AppState::TERMINATED ? 0 : 1;
}

RuntimeCycle Runtime::run_loop_once() {
    if (in_loop_) {
        Error::Options options;
        options.code = "runtime.nested_run_loop";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        throw Error(
            "avui::Runtime::run_loop_once is not reentrant and cannot run "
            "inside run_loop",
            options);
    }
    RuntimeSession* session = active_session();
    if (session == nullptr) {
        Error::Options options;
        options.code = "terminal.not_acquired";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Backend;
        throw Error(
            "avui::Runtime::run_loop_once requires an active TerminalSession",
            options);
    }
    assert_writer_thread("run_loop_once");

    in_loop_ = true;
    struct LoopGuard {
        Runtime& runtime;
        ~LoopGuard() { runtime.in_loop_ = false; }
    } guard{*this};

    if (!session->started()) {
        session->start();
    }
    const RuntimeCycle cycle = session->run_cycle();
    if (app_->state() == AppState::TERMINATED) {
        loop_completed_ = true;
    }
    return cycle;
}

PostResult Runtime::request_shutdown(std::string reason) {
    RuntimeSession* session = active_session();
    if (session != nullptr) {
        return session->request_shutdown(std::move(reason));
    }
    // No session yet: post the same lane-0 emergency shutdown directly.
    Message message;
    message.lane = Lane::Lifecycle;
    message.coalesce_key = "application-shutdown";
    message.emergency = true;
    // Under the rebirth gate: the has_value() check is the emptiness
    // guard. During the rebirth seam window (between the reset and
    // re-emplace phases, gate free) the dereference is refused as the
    // structured rebirth error; otherwise the dereference and the bounded
    // post are serialized against both rebirth phases, so the caller
    // never touches the empty storage.
    std::lock_guard<std::mutex> gate(app_gate_);
    if (!app_.has_value()) {
        throw_rebirth_in_progress("request_shutdown");
    }
    Application* application = &*app_;
    message.fn = [application, reason = std::move(reason)]() mutable {
        application->run_shutdown(std::move(reason));
    };
    return app_->queue().post(std::move(message));
}

PostResult Runtime::post_to_ui(std::function<void()> fn, Lane lane,
                               std::string coalesce_key) {
    if (!fn) {
        throw std::invalid_argument(
            "avui::Runtime::post_to_ui requires a callable");
    }
    Message message;
    message.lane = lane;
    message.coalesce_key = std::move(coalesce_key);
    message.fn = std::move(fn);
    // Under the rebirth gate for the same reason as request_shutdown();
    // queue().post is a bounded enqueue+notify that never re-enters the
    // runtime, so the gate is held only briefly.
    std::lock_guard<std::mutex> gate(app_gate_);
    if (!app_.has_value()) {
        throw_rebirth_in_progress("post_to_ui");
    }
    return app_->queue().post(std::move(message));
}

ThreadExecutor& Runtime::ensure_worker_executor() {
    std::lock_guard<std::mutex> lock(workers_mutex_);
    if (!worker_executor_) {
        worker_executor_ = std::make_shared<ThreadExecutor>(
            options_.worker_threads, options_.worker_queue_capacity);
        owns_worker_executor_ = true;
    }
    return *worker_executor_;
}

void Runtime::cancel_all_workers() noexcept {
    std::lock_guard<std::mutex> lock(workers_mutex_);
    for (const auto& entry : workers_) {
        entry.second->cancelled.store(true, std::memory_order_release);
    }
}

void Runtime::forget_worker(std::uint64_t id) {
    std::lock_guard<std::mutex> lock(workers_mutex_);
    workers_.erase(id);
}

std::size_t Runtime::outstanding_workers() const {
    std::lock_guard<std::mutex> lock(workers_mutex_);
    return workers_.size();
}

WorkerHandle Runtime::spawn_worker(WorkerTask task,
                                   WorkerCompletion completion) {
    if (!task) {
        throw std::invalid_argument(
            "avui::Runtime::spawn_worker requires a task");
    }
    ThreadExecutor& executor = ensure_worker_executor();

    auto state = std::make_shared<detail::WorkerState>();
    std::uint64_t id = 0;
    {
        std::lock_guard<std::mutex> lock(workers_mutex_);
        id = next_worker_id_++;
        workers_.emplace(id, state);
    }

    bool raced_rebirth = false;
    Queue* queue = nullptr;
    {
        // Capture under the rebirth gate so the pointer is never taken from
        // the empty optional. The storage address is stable across
        // rebirths (the optional re-occupies in place), so a queue
        // captured before a later rebirth points at the reborn
        // application's queue — the desired semantic; the completion
        // path below re-checks presence under the gate before posting.
        // workers_mutex_ was released above before the gate is taken: the
        // lock order never nests the two.
        std::lock_guard<std::mutex> gate(app_gate_);
        if (app_.has_value()) {
            queue = &app_->queue();
        } else {
            raced_rebirth = true;
        }
    }
    if (raced_rebirth) {
        // Undo the registration above; the submission never happened. Both
        // outside app_gate_ so workers_mutex_ is never nested with it.
        forget_worker(id);
        throw_rebirth_in_progress("spawn_worker");
    }
    const bool submitted = executor.try_submit(
        [this, state, id, queue, task = std::move(task),
         completion = std::move(completion)]() mutable {
            {
                std::lock_guard<std::mutex> gate(worker_lifetime_mutex_);
                if (destroying_) {
                    // Queued work never runs past runtime destruction.
                    state->cancelled.store(true, std::memory_order_release);
                    state->done.store(true, std::memory_order_release);
                    return;
                }
                ++in_flight_workers_;
            }
            struct InFlightGuard {
                Runtime* runtime;
                ~InFlightGuard() {
                    std::lock_guard<std::mutex> gate(
                        runtime->worker_lifetime_mutex_);
                    --runtime->in_flight_workers_;
                    runtime->worker_lifetime_cv_.notify_all();
                }
            } in_flight{this};

            WorkerOutcome outcome;
            outcome.id = id;
            try {
                task();
                outcome.ok = true;
            } catch (const std::exception& error) {
                outcome.error = bounded_worker_error(error.what());
            } catch (...) {
                outcome.error = "unknown worker failure";
            }
            state->done.store(true, std::memory_order_release);

            // Completions complete on the runtime queue (AVUI-CPP-021),
            // never directly on the worker; cancelled work is never
            // delivered. A shutdown-admission rejection is contained.
            if (!state->cancelled.load(std::memory_order_acquire) &&
                completion) {
                Message message;
                message.lane = Lane::Provider;
                message.coalesce_key = "worker:" + std::to_string(id);
                message.fn = [this, id, completion = std::move(completion),
                              outcome = std::move(outcome)]() mutable {
                    forget_worker(id);
                    completion(outcome);
                };
                // The captured queue address is stable across rebirths,
                // but touching the queue while app_ is empty — the seam
                // window between the reset and re-emplace phases of
                // ensure_live_application() — is undefined. Post only
                // while a live application occupies the storage; a
                // completion racing rebirth is dropped and forgotten
                // below — the reborn app neither knows nor needs a
                // pre-rebirth worker's completion (the bounded, counted
                // drop path; RuntimeOptions::rebirth_observer makes it
                // deterministically reachable in tests). Lock order:
                // app_gate_ is acquired here with no runtime mutex held,
                // and forget_worker (workers_mutex_) runs after its
                // release — app_gate_ never nests inside
                // workers_mutex_/worker_lifetime_mutex_ critical sections
                // or vice versa.
                bool posted = false;
                {
                    std::lock_guard<std::mutex> gate(app_gate_);
                    if (app_.has_value()) {
                        posted = queue->post(std::move(message)) !=
                                 PostResult::Rejected;
                    }
                }
                if (!posted) {
                    forget_worker(id);
                }
            } else {
                forget_worker(id);
            }
        });

    if (!submitted) {
        forget_worker(id);
        Error::Options options;
        options.code = "runtime.worker_saturated";
        options.category = ErrorCategory::Runtime;
        options.scope = ErrorScope::Application;
        options.retry_safe = true;
        options.context = {{"queue_capacity", options_.worker_queue_capacity}};
        throw Error("avui::Runtime::spawn_worker: the bounded worker "
                    "submission queue is full",
                    options);
    }
    return WorkerHandle(std::move(state), id);
}

void Runtime::log(observability::LogCategory category,
                  observability::LogLevel level, std::string_view message) {
    const LogSink& sink = options_.log_sink;
    if (!sink) {
        return;
    }
    try {
        observability::LogRecord record;
        record.category = category;
        record.level = level;
        record.timestamp_ms = clock_->now_ms();
        {
            // The rebirth gate guards the next_sequence() read: a log()
            // racing either rebirth phase is serialized behind it, and a
            // log() inside the seam window (between the phases, gate
            // free) meets the has_value() check and drops the record
            // instead of dereferencing the empty optional — the sink is
            // best-effort by contract (AVUI-CPP-016). The gate is
            // released before the host sink runs, so even a re-entrant
            // sink cannot deadlock, and no log() call site holds the gate
            // already.
            std::lock_guard<std::mutex> gate(app_gate_);
            if (!app_.has_value()) {
                return;
            }
            record.sequence = app_->next_sequence();
        }
        record.message = observability::prepare_message(message);
        sink(record);
    } catch (...) {
        // The host sink must never fault the runtime (AVUI-CPP-016).
        log_sink_failures_.fetch_add(1, std::memory_order_acq_rel);
    }
}

} // namespace avui

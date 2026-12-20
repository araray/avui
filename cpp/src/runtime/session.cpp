#include <avui/runtime/session.hpp>

#include <algorithm>
#include <exception>
#include <memory>
#include <mutex>
#include <utility>

#include <avui/runtime/stdio.hpp>

namespace avui {

RuntimeSession::RuntimeSession(Application& application,
                               backend::Backend& backend,
                               render::FramePipeline& pipeline,
                               RuntimeSessionConfig config)
    : app_(application), backend_(backend), pipeline_(pipeline),
      config_(std::move(config)),
      print_above_(std::move(config_.print_above_write_sink),
                   std::move(config_.print_above_failure_sink)) {
    if (config_.max_backend_events_per_cycle == 0 ||
        config_.max_backend_events_per_cycle > lane_capacity(Lane::Input)) {
        throw std::invalid_argument(
            "avui::RuntimeSession: max_backend_events_per_cycle must be in "
            "[1, input lane capacity]");
    }
    if (config_.max_idle_wait_ms < 0) {
        throw std::invalid_argument(
            "avui::RuntimeSession: max_idle_wait_ms must not be negative");
    }

    if (!app_.claim_runtime_session()) {
        throw RuntimeSessionError(
            "avui::RuntimeSession: Application already has a runtime session");
    }
    application_claimed_ = true;

    try {
        Application* application_ptr = &app_;
        pipeline_.set_sequence_source(
            [application_ptr] { return application_ptr->next_sequence(); });
        app_.views().set_full_damage_sink(
            [this] { pipeline_.invalidate_all(); });

        // Application owns the normative step names/order. The session
        // supplies backend-bearing actions without making Application depend
        // on a terminal implementation.
        step_hooks_[0] =
            app_.set_step_hook("acquire_backend", [this](Application&) {
                backend_touched_ = true;
                capabilities_ = &backend_.initialize();
                backend_started_ = true;
                // The guard takes the descriptors only after the backend's
                // acquisition writes have passed (python parity:
                // _acquire_backend).
                install_stdio_guard();
                effective_input_modes_ =
                    backend_.set_input_modes(config_.input_modes);
            });
        step_hooks_[1] =
            app_.set_step_hook("commit_first_frame", [this](Application& app) {
                pipeline_.invalidate_all();
                const std::optional<render::FrameMetrics> first =
                    pipeline_.render_frame();
                if (!first.has_value() || !first->commit_succeeded) {
                    throw RuntimeSessionError(
                        "avui::RuntimeSession: first frame did not commit");
                }
                if (frame_metrics_sink_) {
                    frame_metrics_sink_(*first);
                }
                app.views().end_frame();
                app.confirm_first_frame_committed();
            });
        step_hooks_[2] =
            app_.set_step_hook("restore_terminal", [this](Application&) {
                // The guard releases the raw descriptors before the backend
                // writes its own restoration sequences: unlike the Python
                // realization (whose capture intercepts only the
                // sys.stdout/sys.stderr objects), the native guard also
                // intercepts the descriptor layer, so a release ordered
                // after the shutdown would swallow the restoration bytes.
                release_stdio_guard();
                if (backend_touched_) {
                    backend_.shutdown();
                    backend_started_ = false;
                }
            });
    } catch (...) {
        app_.views().set_full_damage_sink({});
        for (const Application::StepHookId id : step_hooks_) {
            if (id != 0) {
                (void)app_.remove_step_hook(id);
            }
        }
        app_.release_runtime_session();
        application_claimed_ = false;
        throw;
    }
}

RuntimeSession::~RuntimeSession() {
    release_stdio_guard();
    if (writer_bound_ && app_.state() != AppState::TERMINATED) {
        fail_and_shutdown("runtime session destroyed");
    }
    for (const Application::StepHookId id : step_hooks_) {
        if (id != 0) {
            (void)app_.remove_step_hook(id);
        }
    }
    app_.views().set_full_damage_sink({});
    if (application_claimed_) {
        app_.release_runtime_session();
    }
}

void RuntimeSession::assert_writer(const char* operation) const {
    if (!writer_bound_ || std::this_thread::get_id() != writer_thread_) {
        throw RuntimeSessionError(std::string("avui::RuntimeSession::") +
                                  operation +
                                  " called outside the UI-writer context");
    }
}

void RuntimeSession::start() {
    if (writer_bound_) {
        throw RuntimeSessionError(
            "avui::RuntimeSession::start called more than once");
    }
    writer_thread_ = std::this_thread::get_id();
    writer_bound_ = true;
    try {
        app_.run_startup();
    } catch (...) {
        fail_and_shutdown("startup failure");
        throw;
    }
}

void RuntimeSession::prepare_suspend_frame() {
    if (config_.suspend_frame_policy == SuspendFramePolicy::Clear) {
        const Size size = backend_.size();
        backend_.begin_transaction();
        backend_.clear_region(Rect{0, 0, size.width, size.height}, Style{});
        backend_.hide_cursor();
        if (!backend_.commit()) {
            throw RuntimeSessionError(
                "avui::RuntimeSession: suspend clear did not commit");
        }
        return;
    }
    const auto frame = pipeline_.render_frame_now();
    if (frame.has_value() && !frame->commit_succeeded) {
        throw RuntimeSessionError(
            "avui::RuntimeSession: pending suspend frame did not commit");
    }
    if (frame.has_value() && frame_metrics_sink_) {
        frame_metrics_sink_(*frame);
    }
}

void RuntimeSession::resume_from_suspension() {
    // Queued print-above lines reach the released terminal before the
    // backend re-enters the alternate screen (AVUI-CMD-007).
    print_above_.drain_on_resume();
    backend_touched_ = true;
    capabilities_ = &backend_.initialize();
    backend_started_ = true;
    install_stdio_guard();
    effective_input_modes_ = backend_.set_input_modes(config_.input_modes);
    terminal_released_for_suspension_ = false;

    const auto reacquired = suspension_hooks_.reacquired;
    if (reacquired) {
        reacquired(*capabilities_);
    }
    const auto resume = suspension_hooks_.resume;
    if (resume) {
        resume();
    }

    pipeline_.request_full_repair();
    const std::optional<render::FrameMetrics> repaired =
        pipeline_.render_frame_now();
    if (!repaired.has_value() || !repaired->commit_succeeded) {
        throw RuntimeSessionError(
            "avui::RuntimeSession: resume full repair did not commit");
    }
    if (frame_metrics_sink_) {
        frame_metrics_sink_(*repaired);
    }
    app_.views().end_frame();
    app_.transition(AppState::RUNNING, "managed suspension resumed");
}

void RuntimeSession::suspend_for(
    std::function<void()> external_activity) {
    assert_writer("suspend_for");
    if (!external_activity) {
        throw std::invalid_argument(
            "avui::RuntimeSession::suspend_for requires an activity");
    }
    if (suspension_in_progress_) {
        throw RuntimeSessionError(
            "avui::RuntimeSession: managed suspension is already active");
    }
    if (app_.state() != AppState::RUNNING) {
        throw LifecycleError(app_.state(), "managed suspension", app_.app_id());
    }

    suspension_in_progress_ = true;
    std::exception_ptr primary_error;
    try {
        prepare_suspend_frame();
        terminal_released_for_suspension_ = true;
        // The backend's shutdown writes the leave-alternate-screen
        // sequence through the raw descriptor; release the guard first
        // (python parity: _start_managed_suspension releases in a
        // finally around the shutdown).
        release_stdio_guard();
        backend_.shutdown();
        backend_started_ = false;
        app_.transition(AppState::SUSPENDED, "managed suspension");
        const auto pause = suspension_hooks_.pause;
        if (pause) {
            pause();
        }
        external_activity();
    } catch (...) {
        primary_error = std::current_exception();
    }

    // Lane 0 stays serviceable during managed suspension. If it completed an
    // orderly shutdown, terminal ownership must remain released and there is
    // no application to repair back into RUNNING.
    if (app_.state() == AppState::TERMINATED) {
        terminal_released_for_suspension_ = false;
        backend_started_ = false;
        suspension_in_progress_ = false;
        if (primary_error) {
            std::rethrow_exception(primary_error);
        }
        return;
    }

    if (terminal_released_for_suspension_ ||
        app_.state() == AppState::SUSPENDED) {
        try {
            resume_from_suspension();
        } catch (...) {
            const std::exception_ptr resume_error = std::current_exception();
            suspension_in_progress_ = false;
            fail_and_shutdown("managed suspension resume failure");
            std::rethrow_exception(resume_error);
        }
    }
    suspension_in_progress_ = false;
    if (primary_error) {
        std::rethrow_exception(primary_error);
    }
}

PostResult RuntimeSession::request_shutdown(std::string reason) {
    Message message;
    message.lane = Lane::Lifecycle;
    message.coalesce_key = "application-shutdown";
    message.emergency = true;
    Application* application = &app_;
    message.fn = [application, reason = std::move(reason)]() mutable {
        application->run_shutdown(std::move(reason));
    };
    return app_.queue().post(std::move(message));
}

bool RuntimeSession::print_above(std::string_view text) {
    if (!suspension_in_progress_) {
        print_above_.report_failure(runtime::print_above_wrong_context_failure());
        return false;
    }
    if (!print_above_.emit(text)) {
        return false;
    }
    if (writer_bound_ && std::this_thread::get_id() == writer_thread_) {
        print_above_.drain_on_resume();
    }
    return true;
}

std::optional<Event> RuntimeSession::post_event(Event event) {
    // Backends normalize shape; the runtime owns the final Application
    // sequence/timestamp domain seen by dispatch, recording, and diagnostics.
    event.seq = app_.next_sequence();
    event.ts_ms = app_.clock().now_ms();
    event.validate();

    Message message;
    message.lane = Lane::Input;
    if (event.type == "view.resized") {
        message.coalesce_key =
            "resize:" + event.target.value_or(std::string("application"));
        message.replace_on_coalesce = true;
    }
    EventHandler handler = event_handler_;
    auto shared_event = std::make_shared<Event>(std::move(event));
    message.fn = [handler = std::move(handler), shared_event]() mutable {
        if (handler) {
            handler(*shared_event);
        }
    };
    if (app_.queue().post(std::move(message)) == PostResult::Rejected) {
        return std::move(*shared_event);
    }
    return std::nullopt;
}

std::size_t RuntimeSession::pump_backend_events() {
    std::size_t accepted = 0;
    while (accepted < config_.max_backend_events_per_cycle &&
           app_.queue().depth(Lane::Input) < lane_capacity(Lane::Input)) {
        std::optional<Event> event;
        if (!deferred_events_.empty()) {
            event = std::move(deferred_events_.front());
            deferred_events_.pop_front();
        } else {
            event = backend_.poll_event();
        }
        if (!event.has_value()) {
            break;
        }
        std::optional<Event> rejected = post_event(std::move(*event));
        if (rejected.has_value()) {
            deferred_events_.push_front(std::move(*rejected));
            break;
        }
        ++accepted;
    }
    return accepted;
}

RuntimeCycle RuntimeSession::run_cycle_impl() {
    RuntimeCycle cycle;
    cycle.backend_events = pump_backend_events();
    if (backend_.take_shutdown_request()) {
        cycle.shutdown_requested = true;
        (void)request_shutdown("end of input");
    }

    cycle.queue_messages = app_.drain_once();
    if (app_.state() != AppState::RUNNING) {
        return cycle;
    }

    if (pipeline_.work_pending()) {
        const std::optional<render::FrameMetrics> frame =
            pipeline_.render_frame();
        if (frame.has_value()) {
            cycle.frame_attempted = true;
            cycle.frame_committed = frame->commit_succeeded;
            if (frame_metrics_sink_) {
                frame_metrics_sink_(*frame);
            }
            if (cycle.frame_committed) {
                app_.views().end_frame();
            }
        }
    }
    return cycle;
}

RuntimeCycle RuntimeSession::run_cycle() {
    assert_writer("run_cycle");
    if (app_.state() != AppState::RUNNING) {
        throw LifecycleError(app_.state(), "run cycle", app_.app_id());
    }
    try {
        return run_cycle_impl();
    } catch (...) {
        fail_and_shutdown("runtime failure");
        throw;
    }
}

std::int64_t RuntimeSession::next_wait_ms() const {
    std::int64_t wait = config_.max_idle_wait_ms;
    const std::int64_t now = app_.clock().now_ms();
    const auto include_deadline = [now, &wait](std::int64_t deadline) {
        if (deadline < 0) {
            return;
        }
        const std::int64_t remaining = std::max<std::int64_t>(deadline - now, 0);
        wait = std::min(wait, remaining);
    };
    include_deadline(app_.scheduler().next_deadline_ms());
    include_deadline(pipeline_.next_frame_deadline_ms());
    return wait;
}

void RuntimeSession::fail_and_shutdown(const std::string& reason) noexcept {
    try {
        if (app_.state() != AppState::FAILED &&
            app_.state() != AppState::STOPPING &&
            app_.state() != AppState::TERMINATED &&
            app_.can_transition(AppState::FAILED)) {
            app_.transition(AppState::FAILED, reason);
        }
    } catch (...) {
        // A lifecycle observer is user code. State changes before observers
        // run, so cleanup can and must continue after observer failure.
    }
    try {
        if (app_.state() != AppState::TERMINATED) {
            app_.run_shutdown(reason);
        }
    } catch (...) {
        // run_shutdown aggregates step errors; this final guard covers a
        // hostile lifecycle observer without compromising restoration.
        release_stdio_guard();
        try {
            if (backend_touched_) {
                backend_.shutdown();
                backend_started_ = false;
            }
        } catch (...) {
        }
        try {
            if (app_.state() != AppState::TERMINATED &&
                app_.can_transition(AppState::TERMINATED)) {
                app_.transition(AppState::TERMINATED, reason);
            }
        } catch (...) {
            // transition updates state before notifying observers
        }
    }
}

// Shared escalation state of the strict-stdio guard: the violation sink
// (the guard's reader thread) retains the first violation and schedules
// the lifecycle-lane raise; the posted closure swaps-and-clears it. The
// shared state and the Application are the only captured handles — the
// outliving Application receives the post, and the closure never touches
// this session (python parity: _schedule_stdio_failure's weakref).
struct RuntimeSession::StdioEscalation {
    std::mutex mutex;
    std::optional<avui::Error> pending;
};

bool RuntimeSession::stdio_capture_active() const {
    return stdio_guard_ != nullptr && stdio_guard_->active();
}

std::vector<runtime::StdioCaptureRecord> RuntimeSession::stdio_diagnostics() const {
    if (!stdio_guard_) {
        return {};
    }
    return stdio_guard_->records();
}

std::uint64_t RuntimeSession::stdio_writes() const {
    return stdio_guard_ ? stdio_guard_->captured_writes() : 0;
}

std::uint64_t RuntimeSession::stdio_diagnostics_dropped() const {
    return stdio_guard_ ? stdio_guard_->dropped_records() : 0;
}

void RuntimeSession::install_stdio_guard() {
    if (!config_.capture_stdio && !config_.strict_stdio) {
        return;
    }
    const backend::CapabilityProfile* capabilities = capabilities_;
    if (capabilities == nullptr ||
        capabilities->backend.name == "headless") {
        return;
    }
    if (!stdio_guard_) {
        stdio_escalation_ = std::make_shared<StdioEscalation>();
        runtime::TerminalStdioCapture::Options guard_options;
        guard_options.strict = config_.strict_stdio;
        guard_options.diagnostic_sink = config_.stdio_diagnostic_sink;
        const std::shared_ptr<StdioEscalation> escalation =
            stdio_escalation_;
        Application* application = &app_;
        guard_options.violation_sink =
            [escalation, application](const avui::Error& violation) {
                {
                    std::lock_guard<std::mutex> lock(escalation->mutex);
                    if (!escalation->pending.has_value()) {
                        escalation->pending = violation;
                    }
                }
                Message message;
                message.lane = Lane::Lifecycle;
                message.coalesce_key = "runtime-strict-stdio";
                message.emergency = true;
                message.fn = [escalation]() {
                    std::optional<avui::Error> failure;
                    {
                        std::lock_guard<std::mutex> lock(escalation->mutex);
                        failure = escalation->pending;
                        escalation->pending.reset();
                    }
                    if (failure.has_value()) {
                        throw *failure;
                    }
                };
                (void)application->queue().post(std::move(message));
            };
        stdio_guard_ = std::make_unique<runtime::TerminalStdioCapture>(
            std::move(guard_options));
        stdio_guard_->set_source_attribution(app_.app_id());
    }
    stdio_guard_->activate();
}

void RuntimeSession::release_stdio_guard() noexcept {
    if (stdio_guard_ != nullptr) {
        stdio_guard_->release();
    }
}

void RuntimeSession::run() {
    if (!writer_bound_) {
        start();
    }
    while (app_.state() == AppState::RUNNING) {
        RuntimeCycle cycle = run_cycle();
        if (app_.state() != AppState::RUNNING) {
            break;
        }
        if (!cycle.did_work()) {
            try {
                (void)backend_.wait_for_event(next_wait_ms());
            } catch (...) {
                fail_and_shutdown("backend wait failure");
                throw;
            }
        }
    }
}

} // namespace avui

#include <avui/runtime/terminal_session.hpp>

#include <exception>
#include <string>
#include <utility>

#include <avui/core/error.hpp>
#include <avui/text/sanitize.hpp>

namespace avui {

namespace {

// Structured duplicate-acquisition failure (AVUI-CPP-019): never an
// assertion, abort, or deadlock, and the active session is never touched.
[[noreturn]] void throw_already_acquired(const char* reason) {
    Error::Options options;
    options.code = "terminal.already_acquired";
    options.category = ErrorCategory::Runtime;
    options.scope = ErrorScope::Backend;
    options.retry_safe = true;
    options.context = {{"reason", reason}};
    throw Error("avui::TerminalSession: the terminal already has an active "
                "session",
                options);
}

[[noreturn]] void throw_not_acquired(const char* operation) {
    Error::Options options;
    options.code = "terminal.not_acquired";
    options.category = ErrorCategory::Runtime;
    options.scope = ErrorScope::Backend;
    options.context = {{"operation", operation}};
    throw Error(std::string("avui::TerminalSession::") + operation +
                    " requires an acquired terminal",
                options);
}

const char* exception_type_name(const std::exception& error) {
    if (dynamic_cast<const backend::BackendError*>(&error) != nullptr) {
        return "BackendError";
    }
    if (dynamic_cast<const RuntimeSessionError*>(&error) != nullptr) {
        return "RuntimeSessionError";
    }
    if (dynamic_cast<const LifecycleError*>(&error) != nullptr) {
        return "LifecycleError";
    }
    return "std::exception";
}

[[noreturn]] void throw_unavailable(const std::string& message) {
    Error::Options options;
    options.code = "terminal.unavailable";
    options.category = ErrorCategory::Runtime;
    options.scope = ErrorScope::Backend;
    throw Error(message, options);
}

[[noreturn]] void throw_resize_unsupported() {
    Error::Options options;
    options.code = "terminal.resize_unsupported";
    options.category = ErrorCategory::Runtime;
    options.scope = ErrorScope::Backend;
    options.retry_safe = true;
    throw Error("avui::TerminalSession::resize: the backend does not "
                "support host-driven resize",
                options);
}

[[noreturn]] void throw_acquisition_failed(const std::string& message,
                                           const char* cause_type) {
    Error::Options options;
    options.code = "terminal.acquisition_failed";
    options.category = ErrorCategory::Runtime;
    options.scope = ErrorScope::Backend;
    if (cause_type != nullptr) {
        options.causes = {ErrorCause{cause_type, message}};
    }
    // The underlying message may carry raw control bytes; sanitize so the
    // wrap itself can never fail to raise.
    throw Error(text::sanitize(message), options);
}

} // namespace

TerminalSession::TerminalSession(Runtime& runtime, TerminalOptions options) {
    acquire(runtime, std::move(options));
}

TerminalSession::~TerminalSession() { release(); }

TerminalSession::TerminalSession(TerminalSession&& other) noexcept {
    move_from(other);
}

TerminalSession& TerminalSession::operator=(TerminalSession&& other) noexcept {
    if (this != &other) {
        release();
        move_from(other);
    }
    return *this;
}

void TerminalSession::move_from(TerminalSession& other) noexcept {
    runtime_ = other.runtime_;
    backend_ = other.backend_;
    owned_backend_ = std::move(other.owned_backend_);
    pipeline_ = std::move(other.pipeline_);
    session_ = std::move(other.session_);
    acquired_ = other.acquired_;
    other.runtime_ = nullptr;
    other.backend_ = nullptr;
    other.acquired_ = false;
}

Runtime& TerminalSession::runtime() const {
    if (!acquired_) {
        throw_not_acquired("runtime");
    }
    return *runtime_;
}

RuntimeSession& TerminalSession::session() {
    if (!acquired_) {
        throw_not_acquired("session");
    }
    return *session_;
}

render::FramePipeline& TerminalSession::pipeline() {
    if (!acquired_) {
        throw_not_acquired("pipeline");
    }
    return *pipeline_;
}

void TerminalSession::acquire(Runtime& runtime, TerminalOptions options) {
    if (acquired_) {
        throw_already_acquired("session_already_acquired");
    }
    // Single acquisition owner per runtime (AVUI-CPP-019). Claimed before any
    // backend work so a racing acquisition fails structurally.
    if (!runtime.try_acquire_terminal()) {
        throw_already_acquired("runtime_terminal_acquired");
    }

    try {
        if (options.external_backend != nullptr) {
            backend_ = options.external_backend;
        } else {
            const BackendFactory& factory =
                options.backend_factory
                    ? options.backend_factory
                    : runtime.options().backend_factory;
            if (!factory) {
                throw_unavailable(
                    "avui::TerminalSession: no terminal backend is available; "
                    "inject RuntimeOptions::backend_factory or "
                    "TerminalOptions::external_backend");
            }
            owned_backend_ = factory();
            if (!owned_backend_) {
                throw_unavailable("avui::TerminalSession: the backend factory "
                                  "returned no backend");
            }
            backend_ = owned_backend_.get();
        }

        pipeline_ = std::make_unique<render::FramePipeline>(
            *backend_, runtime.clock(), runtime.options().pipeline);

        RuntimeSessionConfig config = runtime.options().session;
        config.input_modes = options.input_modes;
        if (options.max_backend_events_per_cycle != 0) {
            config.max_backend_events_per_cycle =
                options.max_backend_events_per_cycle;
        }
        if (options.max_idle_wait_ms >= 0) {
            config.max_idle_wait_ms = options.max_idle_wait_ms;
        }
        session_ = std::make_unique<RuntimeSession>(
            runtime.ensure_live_application(), *backend_, *pipeline_,
            config);

        // Acquisition happens from the runtime context thread, which becomes
        // the single UI writer (AVUI-CPP-022).
        runtime.bind_writer_thread();

        // Ordered startup: terminal acquisition through the first committed
        // frame. On any failure after backend acquisition, RuntimeSession
        // runs ordered shutdown/restoration before the exception propagates
        // (AVUI-REL-011/012).
        session_->start();
    } catch (...) {
        // Restoration precedes every diagnostic and the propagated error
        // (AVUI-REL-012): tear down in reverse order first, then release the
        // runtime claim, then report.
        const std::exception_ptr failure = std::current_exception();
        session_.reset();
        pipeline_.reset();
        owned_backend_.reset();
        backend_ = nullptr;
        runtime.release_terminal();
        runtime.unbind_writer_thread();
        runtime.log(observability::LogCategory::Backend,
                    observability::LogLevel::Error,
                    "terminal session acquisition failed after restoration");

        try {
            std::rethrow_exception(failure);
        } catch (const Error& error) {
            // Errors already scoped to the terminal domain keep their
            // identity; every other failure — including the re-rooted
            // runtime/backend/session errors, plain std::exception before
            // the avui::Error re-rooting — surfaces as the structured
            // acquisition failure with its cause attached.
            if (error.code().rfind("terminal.", 0) == 0) {
                throw;
            }
            throw_acquisition_failed(error.what(),
                                     exception_type_name(error));
        } catch (const std::exception& error) {
            throw_acquisition_failed(error.what(),
                                     exception_type_name(error));
        } catch (...) {
            throw_acquisition_failed(
                "avui::TerminalSession: acquisition failed", "unknown");
        }
    }

    runtime.set_active_session(session_.get());
    runtime_ = &runtime;
    acquired_ = true;
    runtime.log(observability::LogCategory::Backend,
                observability::LogLevel::Info, "terminal session acquired");
}

void TerminalSession::release() noexcept {
    if (!acquired_) {
        return; // idempotent (AVUI-CPP-018)
    }
    acquired_ = false;
    // Orderly shutdown first: a live application ends TERMINATED through the
    // §4.3.3 steps (including terminal restoration), never spuriously FAILED.
    if (session_ != nullptr && runtime_ != nullptr) {
        const AppState state = runtime_->application().state();
        if (state == AppState::RUNNING || state == AppState::SUSPENDED) {
            try {
                runtime_->application().run_shutdown(
                    "terminal session released");
            } catch (...) {
                // ~RuntimeSession below force-restores on this path.
            }
        }
    }
    // ~RuntimeSession restores the terminal on any still-live path; it is
    // noexcept on every path.
    session_.reset();
    pipeline_.reset();
    owned_backend_.reset();
    backend_ = nullptr;
    Runtime* runtime = runtime_;
    runtime_ = nullptr;
    if (runtime != nullptr) {
        runtime->release_terminal();
        runtime->unbind_writer_thread();
    }
}

Size TerminalSession::resize(Size new_size) {
    if (!acquired_) {
        throw_not_acquired("resize");
    }
    const Size old = backend_->size();
    if (!backend_->resize(new_size)) {
        throw_resize_unsupported();
    }
    // The Backend contract has no push_event seam, so the notification takes
    // the same intake the session pump funnels into — the identical shape
    // the testing harness injects for a scripted resize (harness.cpp).
    Event event;
    event.type = "view.resized";
    const backend::CapabilityProfile* profile = session_->capabilities();
    event.source = "backend:" +
                    (profile != nullptr ? profile->backend.name
                                        : std::string("headless"));
    event.phase = EventPhase::Direct;
    nlohmann::json payload = nlohmann::json::object();
    nlohmann::json old_json = nlohmann::json::object();
    old_json["width"] = old.width;
    old_json["height"] = old.height;
    payload["old"] = old_json;
    nlohmann::json new_json = nlohmann::json::object();
    new_json["width"] = new_size.width;
    new_json["height"] = new_size.height;
    payload["new"] = new_json;
    event.payload = std::move(payload);
    std::optional<Event> rejected = session_->post_event(std::move(event));
    if (rejected.has_value()) {
        session_->deferred_events_.push_front(std::move(*rejected));
    }
    // Bounded settle (the harness settle bounds): pump any backend or
    // deferred input, drain the notification, stop once a full pass moves
    // nothing.
    for (int round = 0; round < 16; ++round) {
        const std::size_t pumped = session_->pump_backend_events();
        const std::size_t drained = runtime_->application().drain_once();
        if (pumped == 0 && drained == 0 && backend_->pending_events() == 0) {
            break;
        }
    }
    return backend_->size();
}

void TerminalSession::suspend_for(std::function<void()> external_activity) {
    session().suspend_for(std::move(external_activity));
}

} // namespace avui

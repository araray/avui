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

#include <avui/backend/backend.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>

namespace avui {

class RuntimeSessionError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

struct RuntimeSessionConfig {
    // At most one input-lane batch is admitted from the backend per cycle.
    std::size_t max_backend_events_per_cycle = lane_batch_cap(Lane::Input);
    // Bounds event-loop wake latency for decoder timeouts and host shutdown.
    std::int64_t max_idle_wait_ms = 10;
    backend::InputModes input_modes{true, true, backend::MouseMode::Sgr1006,
                                    true};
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

    void set_event_handler(EventHandler handler) {
        event_handler_ = std::move(handler);
    }

    // Execute ordered startup through the first successful frame. On any
    // failure after backend acquisition, ordered shutdown/restoration runs
    // before the exception propagates.
    void start();

    // One non-blocking event-loop cycle. Backend events enter lane 1 before
    // dispatch; timers and all lanes drain with Application fairness; at most
    // one frame is attempted afterward. Exceptions trigger restoration.
    RuntimeCycle run_cycle();

    // Explicit blocking host loop. Waiting is delegated to Backend under a
    // runtime-computed bound; no polling sleep or terminal call leaks out.
    void run();

    // Thread-safe host stop request. It enters lane 0 and therefore preempts
    // ordinary work without making the calling thread a terminal writer.
    PostResult request_shutdown(std::string reason);

    const backend::CapabilityProfile* capabilities() const {
        return capabilities_;
    }
    const backend::InputModes& effective_input_modes() const {
        return effective_input_modes_;
    }
    bool backend_started() const { return backend_started_; }

private:
    RuntimeCycle run_cycle_impl();
    std::size_t pump_backend_events();
    std::optional<Event> post_event(Event event);
    std::int64_t next_wait_ms() const;
    void assert_writer(const char* operation) const;
    void fail_and_shutdown(const std::string& reason) noexcept;

    Application& app_;
    backend::Backend& backend_;
    render::FramePipeline& pipeline_;
    RuntimeSessionConfig config_;
    EventHandler event_handler_;
    std::deque<Event> deferred_events_;
    const backend::CapabilityProfile* capabilities_ = nullptr;
    backend::InputModes effective_input_modes_;
    std::thread::id writer_thread_;
    bool writer_bound_ = false;
    bool backend_touched_ = false;
    bool backend_started_ = false;
    std::array<Application::StepHookId, 3> step_hooks_{};
    bool application_claimed_ = false;
};

} // namespace avui

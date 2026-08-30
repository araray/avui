// Configurable staged interrupt policy shared by ordinary foreground commands
// and the agent-REPL profile (AVUI-RUN-032, AVUI-AGT-016/017).
//
// The controller is backend-neutral. Ctrl+C / Ctrl+\ reach it through semantic
// commands after normalized input routing; terminal adapters translate native
// SIGINT/SIGQUIT/control notifications into those same input events. A caller
// registers the Scope(s) currently owning foreground work, supplies a real
// confirmation surface, and supplies the orderly RuntimeSession shutdown seam.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>

#include <avui/runtime/application.hpp>

namespace avui {

struct InterruptPolicyConfig {
    bool enabled = true;
    std::int64_t double_press_window_ms = 1000;
    std::string idle_hint =
        "nothing to interrupt; press again within 1 s to force-quit";
    std::string confirmation_prompt =
        "Force-quit AVUI? The current session will be shut down.";
    // Ctrl+\\ / SIGQUIT is the last-resort path. If no confirmation surface
    // can be reached, still request the orderly shutdown/grace sequence.
    bool last_resort_shutdown_when_confirmation_unavailable = true;
};

enum class InterruptOutcome : std::uint8_t {
    Disabled,
    ForegroundCancelled,
    IdleHint,
    ConfirmationRequested,
    ConfirmationPending,
    ConfirmationUnavailable,
    ShutdownRequested,
    ShutdownRejected,
};

const char* to_string(InterruptOutcome outcome) noexcept;

struct InterruptCounters {
    std::uint64_t interrupt_requests = 0;
    std::uint64_t foreground_scopes_cancelled = 0;
    std::uint64_t idle_hints = 0;
    std::uint64_t confirmations_requested = 0;
    std::uint64_t confirmations_unavailable = 0;
    std::uint64_t shutdown_requests = 0;
    std::uint64_t callback_failures = 0;
};

struct InterruptHooks {
    using ConfirmationResolution = std::function<void(bool)>;

    // Non-blocking UI projection of the exact idle hint.
    std::function<void(const std::string&)> status_hint;
    // Present a real modal confirmation. false means no confirmation surface
    // could be reached. Resolution may arrive on any thread.
    std::function<bool(const std::string&, ConfirmationResolution)>
        request_confirmation;
    // Thread-safe enqueue of the ordinary shutdown sequence. true means the
    // request was accepted or coalesced, false means it was rejected.
    std::function<bool(const std::string&)> request_shutdown;
    std::function<void(const std::string&)> diagnostic;
};

class InterruptController {
  public:
    // Opaque shared state is public only so the translation unit's
    // thread-safe resolution helpers can name it; it is not constructible
    // through the public API.
    struct State;
    using ForegroundId = std::uint64_t;
    using CancelledCallback = std::function<void()>;

    InterruptController(Application& application,
                        InterruptPolicyConfig config = {},
                        InterruptHooks hooks = {});
    ~InterruptController();

    InterruptController(const InterruptController&) = delete;
    InterruptController& operator=(const InterruptController&) = delete;

    // Registers one currently-running agent turn or foreground command.
    // Several scopes may be active; one interrupt cancels all of them. The
    // optional callback is where the agent profile marks its transcript block
    // CANCELLED. The scope must be a live, uncancelled descendant owned by the
    // same application.
    ForegroundId register_foreground(Scope& scope, std::string label,
                                     CancelledCallback cancelled = {});
    bool unregister_foreground(ForegroundId id);
    std::size_t foreground_count();

    // First call cancels foreground scope(s), or shows the idle hint. A second
    // call inside the configured monotonic window requests confirmation.
    InterruptOutcome interrupt();
    // Ctrl+\\ / SIGQUIT path: request confirmation immediately. When
    // last_resort is true, an unreachable dialog falls back to the orderly
    // shutdown/grace sequence rather than rendering or tearing down in a
    // signal handler.
    InterruptOutcome request_force_quit(bool last_resort = false);

    void reset_window();
    bool confirmation_pending() const;
    InterruptCounters counters() const;
    const InterruptPolicyConfig& config() const noexcept { return config_; }

  private:
    std::shared_ptr<State> state_;
    Application& application_;
    InterruptPolicyConfig config_;
};

} // namespace avui

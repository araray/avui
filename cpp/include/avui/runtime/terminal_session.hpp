// Scoped terminal acquisition — spec file 11 §12.2.2 (AVUI-CPP-018/019;
// AVUI-REL-011/012 restoration ordering).
//
// Terminal control is an explicit, scoped resource. avui::TerminalSession is
// a move-only RAII object: construction (or acquire() on a default
// session) negotiates terminal modes through the Backend — from the runtime
// context thread, which thereby becomes the single UI writer — and binds the
// session to exactly one avui::Runtime. Destruction, or the idempotent
// release(), restores the prior terminal state through the ordered §4.3.3
// shutdown of the canonical RuntimeSession on every exit path, including
// exceptions and partial startup failure, and restoration always completes
// before any error or diagnostic leaves the runtime (AVUI-REL-012).
//
// A Runtime admits exactly one active TerminalSession (AVUI-CPP-019): a
// second acquisition fails with a structured avui::Error carrying code
// terminal.already_acquired — never an assertion, abort, or deadlock — and
// leaves the active session fully intact.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <utility>

#include <avui/backend/backend.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/embedding.hpp>
#include <avui/runtime/session.hpp>

namespace avui {

// Per-acquisition options. Construction and detect() are side-effect-free:
// no terminal, environment-handle, locale, or stdio interaction happens here;
// capability discovery runs inside Backend::initialize() during ordered
// startup. Fields left default inherit the Runtime's RuntimeOptions::session
// bounds.
struct TerminalOptions {
    // Input modes negotiated against the discovered capability profile
    // (§5.1.1). Defaults: bracketed paste + focus events + SGR 1006 mouse +
    // kitty keyboard enhancement requested, unsupported modes drop out.
    backend::InputModes input_modes{true, true, backend::MouseMode::Sgr1006,
                                    true};
    // Per-cycle backend event batch bound (0 inherits the runtime default).
    std::size_t max_backend_events_per_cycle = 0;
    // Bounded idle wait in ms (negative inherits the runtime default).
    std::int64_t max_idle_wait_ms = -1;

    // Per-session acquisition hook overriding RuntimeOptions::backend_factory.
    BackendFactory backend_factory;
    // Borrowed pre-constructed backend (test/headless hosts). Must outlive
    // the session; the session never takes ownership. When set, the
    // factories above are ignored.
    backend::Backend* external_backend = nullptr;

    // Pure defaults, explicitly free of side effects (AVUI-CPP-016/017): the
    // host may call detect() before trusting the library with the terminal.
    static TerminalOptions detect() noexcept { return {}; }
};

// Move-only RAII terminal session bound to one Runtime (AVUI-CPP-018).
class TerminalSession {
public:
    // Empty session; acquire() later. Never touches the terminal.
    TerminalSession() = default;
    // Acquires the terminal through the runtime's backend (or the injected
    // options backend/factory) and binds this thread as the UI writer.
    // Throws avui::Error: terminal.already_acquired (runtime busy),
    // terminal.unavailable (no backend source), or
    // terminal.acquisition_failed (startup failure after full restoration).
    TerminalSession(Runtime& runtime,
                    TerminalOptions options = TerminalOptions::detect());
    // Restores the terminal (idempotent release); noexcept.
    ~TerminalSession();

    TerminalSession(TerminalSession&& other) noexcept;
    // Releases the current acquisition (restoring the terminal) before
    // taking over `other`'s.
    TerminalSession& operator=(TerminalSession&& other) noexcept;

    TerminalSession(const TerminalSession&) = delete;
    TerminalSession& operator=(const TerminalSession&) = delete;

    bool acquired() const noexcept { return acquired_; }
    // The bound runtime; throws avui::Error (terminal.not_acquired) when
    // empty.
    Runtime& runtime() const;
    // The canonical backend-neutral session (event dispatch, suspension,
    // shutdown requests); throws avui::Error (terminal.not_acquired) when
    // empty.
    RuntimeSession& session();
    // The frame pipeline hosts mount Paintable roots into; throws avui::Error
    // (terminal.not_acquired) when empty.
    render::FramePipeline& pipeline();
    // Discovered capability profile; nullptr until acquisition completes.
    const backend::CapabilityProfile* capabilities() const noexcept {
        return acquired_ ? session_->capabilities() : nullptr;
    }

    // Acquisition on a default-constructed (or released) session. Same
    // structured-error contract as the acquiring constructor; on failure the
    // session stays empty and the terminal remains untouched or restored.
    void acquire(Runtime& runtime,
                 TerminalOptions options = TerminalOptions::detect());

    // Idempotent (AVUI-CPP-018): repeated calls are no-ops. The first call
    // runs ordered §4.3.3 shutdown and terminal restoration to completion
    // before returning; afterwards the host owns stdout again. Release ends
    // the application's lifecycle (TERMINATED): the next acquisition on the
    // same runtime rebirths a fresh Application with the same identity
    // (Runtime::ensure_live_application) and acquires cleanly.
    void release() noexcept;

    // Host-driven resize through the session's backend (AVUI-BCK-011): the
    // backend adopts the new cell dimensions, the runtime is notified with
    // the same view.resized event a self-resizing terminal would produce, and
    // one bounded settle pass drains the notification before returning.
    // Returns the effective post-resize size. Throws avui::Error
    // (terminal.not_acquired) when empty, and
    // (terminal.resize_unsupported, retry_safe) when the backend declines
    // host-driven resize.
    Size resize(Size new_size);

    // Managed suspension (§4.1.6): releases terminal ownership around one
    // blocking external activity and returns only after capability/size
    // rediscovery plus a successful full-repair frame. UI-writer only.
    void suspend_for(std::function<void()> external_activity);

private:
    void move_from(TerminalSession& other) noexcept;

    Runtime* runtime_ = nullptr;
    backend::Backend* backend_ = nullptr;
    std::unique_ptr<backend::Backend> owned_backend_;
    std::unique_ptr<render::FramePipeline> pipeline_;
    std::unique_ptr<RuntimeSession> session_;
    bool acquired_ = false;
};

} // namespace avui

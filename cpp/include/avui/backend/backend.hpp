// AVUI Backend — the adapter contract of §5.1.1 (AVUI-BCK-004). A Backend
// is the only component that performs terminal I/O, and it is driven
// exclusively by the single-writer runtime context (P-1). Widgets,
// containers, layout, and style resolution never see this interface or any
// backend handle (AVUI-BCK-005); the interface is owned by the runtime and
// the frame pipeline.
//
// Error reporting is typed (AVUI-BCK-013): recoverable output errors are
// reported by commit() returning false (the affected region is invalidated
// and retried on the next frame; the failed frame never becomes the
// committed canvas, AVUI-REN-012); repeated failure, an impossible size, or
// loss of the terminal throws BackendError with kind Fatal and enters the
// application lifecycle as FAILED.
#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/backend/capabilities.hpp>
#include <avui/core/error.hpp>
#include <avui/core/geometry.hpp>
#include <avui/render/cell.hpp>
#include <avui/render/display_list.hpp>
#include <avui/runtime/event.hpp>

namespace avui::backend {

// Recoverable output error vs. fatal loss of the terminal (AVUI-BCK-013).
enum class BackendErrorKind : std::uint8_t { Recoverable, Fatal };

// Typed backend error. Carries the operation name and capability context;
// messages never contain raw control sequences (AVUI-BCK-013).
class BackendError : public Error {
public:
    BackendError(BackendErrorKind kind, std::string operation,
                 std::string detail)
        : Error(operation + ": " + detail, [&] {
            Error::Options options;
            options.code = "io.backend_error";
            options.category = ErrorCategory::Io;
            options.scope = ErrorScope::Backend;
            options.remediation = "Inspect backend capabilities and retry with a supported mode.";
            return options;
        }()), kind_(kind),
          operation_(std::move(operation)) {}

    BackendErrorKind kind() const noexcept { return kind_; }
    const std::string& operation() const noexcept { return operation_; }

private:
    BackendErrorKind kind_;
    std::string operation_;
};

// Optional input modes, each negotiated against the capability profile
// (§5.1.1): bracketed paste, focus events, mouse modes, progressive
// keyboard enhancement (§5.1.8, AVUI-BCK-012).
struct InputModes {
    bool bracketed_paste = false;
    bool focus_events = false;
    MouseMode mouse = MouseMode::None;
    bool keyboard_enhancement = false; // kitty progressive enhancement
};

inline bool operator==(const InputModes& a, const InputModes& b) {
    return a.bracketed_paste == b.bracketed_paste &&
           a.focus_events == b.focus_events && a.mouse == b.mouse &&
           a.keyboard_enhancement == b.keyboard_enhancement;
}
inline bool operator!=(const InputModes& a, const InputModes& b) {
    return !(a == b);
}

class Backend {
public:
    virtual ~Backend() = default;

    // Acquire terminal modes, run discovery (§5.1.3), and return the initial
    // immutable capability profile (Schema 5.1).
    virtual const CapabilityProfile& initialize() = 0;
    // Idempotent terminal release honoring the restoration contract
    // (AVUI-BCK-002). initialize() may reacquire the same backend instance
    // after release for managed suspension (AVUI-RUN-006).
    virtual void shutdown() = 0;

    // Current terminal dimensions in cells.
    virtual Size size() const = 0;

    // Host-driven resize request (AVUI-BCK-011): true when the backend adopted
    // the new cell dimensions. Real terminals resize themselves and notify the
    // runtime through a view.resized event, so the base default is the
    // truthful decline of a backend without host-driven resize.
    virtual bool resize(Size new_size) { (void)new_size; return false; }

    // Pollable stream of normalized input events (Schema 5.3). Raw escape
    // decoding happens in the normalization layer (§5.6.5, M2); backends
    // deliver already-normalized records. Returns std::nullopt when empty.
    virtual std::optional<Event> poll_event() = 0;
    virtual std::size_t pending_events() const = 0;
    // Bounded event-loop wait. Returns true when input, disconnect, or a
    // platform notification may be ready; false on timeout. The backend may
    // return spuriously, and must never wait longer than timeout_ms.
    virtual bool wait_for_event(std::int64_t timeout_ms) = 0;
    // End-of-input/disconnect is a lifecycle intent rather than a fabricated
    // Event: the runtime consumes it and posts its lane-0 shutdown request.
    virtual bool take_shutdown_request() = 0;

    // Backend-local cache invalidation (AVUI-PORT-012): true when external
    // terminal damage (a signal-posed stop/continue) requires one full
    // repaint. The render pipeline takes the request at the next frame;
    // backends without local caches keep the truthful default.
    virtual bool full_damage_requested() const noexcept { return false; }
    virtual bool take_full_damage_request() { return false; }

    // Output transaction (AVUI-BCK-004): exactly one per frame, bracketed by
    // begin_transaction()/commit() with a single flush. Runs carry absolute
    // positions; no relative cursor motion (§5.2.7).
    virtual void begin_transaction() = 0;
    virtual void write_run(Point at, const Style& style,
                           const std::vector<Cell>& cells) = 0;
    virtual void clear_region(Rect rect, const Style& style) = 0;
    // Cursor request for this frame (position, shape, visibility); staged
    // until commit. Call hide_cursor() for an invisible frame cursor.
    virtual void set_cursor(const Cursor& cursor) = 0;
    virtual void hide_cursor() = 0;
    // Single flush. Returns false on a recoverable output error
    // (AVUI-BCK-013): the frame is NOT recorded as committed. Throws
    // BackendError{Fatal} on terminal loss.
    virtual bool commit() = 0;

    // Terminal title; silently dropped (and counted) when the profile does
    // not advertise output.title (Table 5.1).
    virtual void set_title(const std::string& title) = 0;

    // Bounded fire-and-forget clipboard write (AVUI-BCK-020): true only when
    // the profile advertises output.clipboard and the bounded payload was
    // handed to the transport; a decline is counted by the backend, writes
    // zero bytes, and is never fatal. The base default is the truthful
    // decline of a backend with no clipboard producer.
    virtual bool write_clipboard(std::string_view) { return false; }

    // Request optional input modes; returns the effective set after
    // negotiation against the capability profile (unsupported modes drop
    // out; nothing here may hang or fail).
    virtual InputModes set_input_modes(const InputModes& requested) = 0;

    // The immutable per-frame capability profile (AVUI-BCK-006).
    virtual const CapabilityProfile& capabilities() const = 0;
};

} // namespace avui::backend

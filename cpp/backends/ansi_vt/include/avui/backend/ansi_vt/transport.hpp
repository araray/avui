// Terminal transport used by the direct ANSI/VT backend. This interface is
// deliberately free of file descriptors, termios records, signal constants,
// and terminfo handles: platform adapters own those details (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <string>
#include <string_view>

#include <avui/backend/capabilities.hpp>
#include <avui/core/geometry.hpp>

namespace avui::backend::ansi_vt {

enum class ReadStatus : std::uint8_t { Data, WouldBlock, EndOfInput };
enum class TerminalControl : std::uint8_t { None, Interrupt, Quit };
// Signal-posed job-control observation (AVUI-PORT-012): POSIX maps
// SIGTSTP/SIGCONT here; Windows and inert transports never report one.
enum class TerminalSuspension : std::uint8_t { None, Stop, Continue };

struct ReadResult {
    ReadStatus status = ReadStatus::WouldBlock;
    std::string bytes;
};

// One acquired terminal stream. Construction is inert; acquire() is the only
// terminal-mode entry point and release() is idempotent and noexcept so it can
// run during exception unwinding and partial-startup rollback (AVUI-BCK-001/2).
class TerminalTransport {
public:
    virtual ~TerminalTransport() = default;

    virtual void acquire() = 0;
    // Restore canonical input/echo while retaining the output stream long
    // enough for the backend to restore cursor visibility in fixed order.
    virtual void restore_input() noexcept = 0;
    virtual void release() noexcept = 0;
    virtual bool acquired() const noexcept = 0;

    // Stable capability-profile identity for the concrete platform adapter.
    // No native handle or platform constant crosses this seam.
    virtual std::string_view backend_name() const noexcept {
        return "ansi-vt";
    }
    virtual std::string_view discovery_source() const noexcept {
        return "terminfo";
    }
    virtual std::string_view terminal_cache_key() const noexcept { return {}; }

    virtual Size query_size() const = 0;
    virtual TerminfoHints terminfo_hints() const = 0;

    // Non-blocking input. `max_bytes` must be positive and bounds the returned
    // chunk. Terminal loss is reported as BackendError{Fatal}.
    virtual ReadResult read(std::size_t max_bytes) = 0;

    // Wait until input may be read, bounded by timeout_ms. Startup probes use
    // this narrower wait so unrelated resize notifications cannot spin them.
    virtual bool wait_readable(std::int64_t timeout_ms) = 0;
    // Runtime wait includes platform activity such as the resize self-pipe.
    virtual bool wait_for_activity(std::int64_t timeout_ms) = 0;

    // Write one logical flush completely. false means a recoverable would-
    // block condition; terminal loss throws BackendError{Fatal}.
    virtual bool write_all(std::string_view bytes) = 0;

    // Drain/coalesce the signal-safe resize notification source. Dimensions
    // are deliberately re-read later by query_size(), after backend debounce.
    virtual bool consume_resize_notification() = 0;

    // Drain at most one signal-safe terminal control notification. POSIX
    // maps SIGINT/SIGQUIT and Windows maps Console control events here; the
    // shared backend turns them into normalized Ctrl+C/Ctrl+\\ input events
    // before RuntimeSession admits them to lane 1 (AVUI-RUN-032).
    virtual TerminalControl consume_control_notification() {
        return TerminalControl::None;
    }

    // Console-event transports may need the effective negotiated modes to
    // translate native mouse/focus records into the same VT byte stream used
    // by the shared normalizer. Byte-stream transports need no extra work.
    virtual void input_modes_changed(bool focus_events, MouseMode mouse) {
        (void)focus_events;
        (void)mouse;
    }

    // Bytes discarded by a bounded native-input staging buffer. This stays
    // zero for transports that feed the normalizer directly.
    virtual std::uint64_t input_bytes_dropped() const noexcept { return 0; }

    // Signal-posed suspension observation (AVUI-PORT-012). consume drains at
    // most one SIGTSTP/SIGCONT self-pipe byte; complete_background_stop runs
    // on the runtime's own thread after restore_input — it hands SIGTSTP to
    // the default disposition and the process stops inside the call; and
    // reenter_negotiated_input re-applies raw attributes after the continue.
    // The default no-op keeps fake transports, Windows, and signal-disabled
    // embeddings inert; only the POSIX transport overrides them.
    virtual TerminalSuspension consume_suspend_notification() {
        return TerminalSuspension::None;
    }
    virtual void complete_background_stop() {}
    virtual void reenter_negotiated_input() {}
};

// Production transport for the current platform. The factory is inert; no
// terminal state changes until acquire(). POSIX supplies termios/self-pipe
// handling; Windows supplies Console VT modes/events and bounded waits.
// The allow_terminal_signals overload (AVUI-PORT-012) gates the POSIX
// SIGTSTP/SIGCONT pair; the Windows transport has no job control and
// ignores the flag.
std::unique_ptr<TerminalTransport> make_native_terminal_transport();
std::unique_ptr<TerminalTransport>
make_native_terminal_transport(bool allow_terminal_signals);

// Explicit POSIX factory retained for embedding/tests on POSIX systems.
#ifndef _WIN32
std::unique_ptr<TerminalTransport> make_posix_terminal_transport();
#endif

// In-memory transport for tests, tools, and byte capture (AVUI-BCK-004):
// a fixed size, bounded all-or-nothing writes, no input, and the default
// sane capability evidence. The typed surface — MemoryTransport,
// MemoryTransportConfig, and the config-taking factory overload — lives
// in avui/backend/ansi_vt/memory_transport.hpp.
std::unique_ptr<TerminalTransport> make_memory_transport();

} // namespace avui::backend::ansi_vt

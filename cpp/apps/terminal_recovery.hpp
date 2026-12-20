// Emergency terminal restoration and the explicit terminal-reset tool
// (AVUI-REL-013/014; AVUI-REL-011/012 exit matrix).
//
// The scoped TerminalSession/RuntimeSession layer (B05 E1) is the single
// restoration owner for orderly exits. This module is deliberately
// subordinate: it covers only the paths where in-process restoration cannot
// run — a fatal-signal abort during rendering, a teardown that never
// returns (stuck plugin/worker/transport), or a lost host — plus the
// standalone repair command for a terminal left corrupted by any of them.
//
// The emergency signal handlers obey AVUI-REL-013: they touch only
// async-signal-safe facilities. The restoration payload is one write(2) of
// a constant sequence to a remembered descriptor; everything else is
// deferred to the ordinary runtime shutdown. Handlers are removed at
// shutdown (AVUI-REL-013) and the previous dispositions are restored.
#pragma once

#include <chrono>
#include <cstddef>
#include <string>

namespace avui::cli::recovery {

// The canonical emergency sequence written by the handlers and by the reset
// tool: leave the alternate screen, disable bracketed paste/focus/mouse and
// the kitty keyboard enhancement, end synchronized output, restore autowrap
// and SGR state, then cursor visibility — the same fixed order the backend
// uses, so an emergency restore can never disagree with it.
extern const char kEmergencyRestoreBytes[];
extern const std::size_t kEmergencyRestoreBytesLength;

// Exit code when the watchdog fires because orderly teardown never finished
// (shutdown ceiling overran with the process still alive). Distinct from
// signal deaths (128+signal).
inline constexpr int kEmergencyWatchdogExitCode = 70;

// Watchdog default: shutdown grace (3 s) + the Table 15.15 graceful-shutdown
// ceiling (2 s) + scheduling margin.
inline constexpr std::chrono::milliseconds kEmergencyWatchdogGrace{10'000};

struct EmergencyRestoreOptions {
  // Borrowed descriptor. POSIX installation holds its own close-on-exec
  // duplicate so subsequent stdout redirection cannot steal the reset.
  int output_fd = -1;
  // Non-positive disables the watchdog entirely.
  std::chrono::milliseconds watchdog_grace = kEmergencyWatchdogGrace;
};

// Installs the emergency restoration handlers for the fatal-signal set
// (SIGABRT, SIGBUS, SIGFPE, SIGILL, SIGSEGV), the termination set (SIGHUP,
// SIGINT, SIGQUIT, SIGTERM), and the watchdog. Returns false when a handler
// or output descriptor could not be acquired. Failure rolls back every
// installed handler and closes the owned descriptor.
bool install_emergency_terminal_restore(const EmergencyRestoreOptions &options);

// Restores the captured previous dispositions for every installed handler
// and disarms the watchdog. Idempotent; never throws. Must run before
// ordinary process exit so AVUI-REL-013 ("removed at shutdown") holds on
// every non-emergency path.
void remove_emergency_terminal_restore();

// True while the emergency handlers are installed.
bool emergency_restore_installed();

// Arms the single-shot watchdog: when an orderly teardown is still running
// after the grace period, the terminal sequence is written and the process
// exits with kEmergencyWatchdogExitCode. Arm/disarm around each exit path
// (the AVUI-REL-015 ceiling enforcement of last resort).
bool arm_emergency_watchdog();
void disarm_emergency_watchdog();

struct TerminalResetResult {
  bool ok = false;
  bool output_is_terminal = false;
  bool input_is_terminal = false;
  std::string detail;
};

// Explicit terminal-reset tool core (AVUI-REL-014): repairs a terminal left
// in raw/hidden/alternate-screen state when in-process restoration failed
// or was never reached. Idempotent and side-effect-bounded: sane termios on
// each descriptor that is a terminal, then the full restoration sequence
// plus a newline on the output descriptor. Never throws; touches nothing
// when neither descriptor is a terminal (it reports that instead).
TerminalResetResult reset_terminal_fds(int input_fd, int output_fd);

} // namespace avui::cli::recovery

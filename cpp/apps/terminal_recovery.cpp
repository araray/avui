#include "terminal_recovery.hpp"

#include <cerrno>
#include <csignal>
#include <cstring>

#ifdef _WIN32
#include <io.h>
#else
#include <fcntl.h>
#include <sys/ioctl.h>
#include <sys/time.h>
#include <termios.h>
#include <unistd.h>
#endif

namespace avui::cli::recovery {
// The anonymous namespace is opened inside the !_WIN32 guard below: every
// definition it holds is POSIX-only, and its closing brace lives in the
// same guarded region (this file's Windows branches were compile-deferred
// until the 2026-09-30 MSVC bring-up, which caught the imbalance).
#ifndef _WIN32
namespace {

// The watched sets: fatal signals restore-then-re-raise; termination
// signals restore-then-exit. SIGALRM (the watchdog) has its own slot.
constexpr int kWatchedSignals[] = {SIGABRT, SIGBUS, SIGFPE,  SIGILL, SIGSEGV,
                                   SIGHUP,  SIGINT, SIGQUIT, SIGTERM};
constexpr std::size_t kWatchedSignalCount =
    sizeof(kWatchedSignals) / sizeof(kWatchedSignals[0]);

struct sigaction g_previous[kWatchedSignalCount] = {};
struct sigaction g_previous_watchdog = {};
bool g_watchdog_installed = false;
EmergencyRestoreOptions g_options;
bool g_installed = false;
volatile std::sig_atomic_t g_watchdog_armed = 0;

// Called outside signal context on both partial installation and removal.
// Restore the old handlers before releasing their emergency output channel.
void release_emergency_handlers(std::size_t installed_count) {
  if (g_watchdog_installed) {
    (void)::sigaction(SIGALRM, &g_previous_watchdog, nullptr);
    g_watchdog_installed = false;
  }
  while (installed_count > 0) {
    --installed_count;
    (void)::sigaction(kWatchedSignals[installed_count],
                      &g_previous[installed_count], nullptr);
  }
  if (g_options.output_fd >= 0) {
    (void)::close(g_options.output_fd);
    g_options.output_fd = -1;
  }
}

// The only signal-context work (AVUI-REL-013): one write(2) of constant
// bytes to the descriptor captured at install time.
void emergency_write_restore_sequence() {
  if (g_options.output_fd >= 0) {
    const ssize_t ignored = ::write(g_options.output_fd, kEmergencyRestoreBytes,
                                    kEmergencyRestoreBytesLength);
    (void)ignored;
  }
}

// Fatal-signal path: best-effort restoration, then the previous disposition
// (normally SIG_DFL) takes the process down with the correct wait status so
// crash-report and core-dump policies keep working (AVUI-REL-011).
void fatal_signal_handler(int signal_number) {
  const int saved_errno = errno;
  emergency_write_restore_sequence();
  for (std::size_t i = 0; i < kWatchedSignalCount; ++i) {
    if (kWatchedSignals[i] == signal_number) {
      (void)::sigaction(signal_number, &g_previous[i], nullptr);
      break;
    }
  }
  ::raise(signal_number);
  errno = saved_errno;
}

// SIGHUP/SIGINT/SIGQUIT/SIGTERM outside an owned session mean "leave now":
// restore the terminal and exit with the conventional 128+signal status.
void termination_signal_handler(int signal_number) {
  emergency_write_restore_sequence();
  ::_exit(128 + signal_number);
}

// Watchdog: orderly teardown exceeded the ceiling. Abandon it, restore the
// terminal, and leave a distinct exit code for diagnostics (AVUI-REL-015).
void watchdog_signal_handler(int) {
  if (g_watchdog_armed == 0) {
    return;
  }
  emergency_write_restore_sequence();
  ::_exit(kEmergencyWatchdogExitCode);
}

bool is_terminal_fd(int fd) { return fd >= 0 && ::isatty(fd) == 1; }

} // namespace
#endif // !_WIN32

// Definitions for the header-declared constants (the handlers and the reset
// tool share exactly this payload).
const char kEmergencyRestoreBytes[] =
    "\x1b[?1049l\x1b[?2004l\x1b[?1004l\x1b[?1000l"
    "\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[<u\x1b[?2026l"
    "\x1b[?7h\x1b[0m\x1b[?25h";
const std::size_t kEmergencyRestoreBytesLength =
    sizeof(kEmergencyRestoreBytes) - 1;

#ifndef _WIN32
bool install_emergency_terminal_restore(
    const EmergencyRestoreOptions &options) {
  if (g_installed) {
    remove_emergency_terminal_restore();
  }
  g_options = options;
  // The stdio guard may subsequently redirect descriptor 1 to a pipe.
  // Keep the original terminal open without leaking it to child programs.
  if (options.output_fd >= 0) {
    g_options.output_fd = ::fcntl(options.output_fd, F_DUPFD_CLOEXEC, 3);
    if (g_options.output_fd < 0) {
      return false;
    }
  }

  struct sigaction fatal_action{};
  fatal_action.sa_handler = fatal_signal_handler;
  ::sigemptyset(&fatal_action.sa_mask);
  // No SA_RESTART: during teardown a signal must break blocking calls
  // instead of silently resuming a stuck transport.
  fatal_action.sa_flags = 0;
  for (std::size_t i = 0; i < kWatchedSignalCount; ++i) {
    if (kWatchedSignals[i] == SIGINT || kWatchedSignals[i] == SIGHUP ||
        kWatchedSignals[i] == SIGQUIT || kWatchedSignals[i] == SIGTERM) {
      // Termination set: leave now with restoration first. While a
      // session owns the terminal the transport owns SIGINT (it saves
      // this disposition and chains back to it on release).
      struct sigaction terminate_action = fatal_action;
      terminate_action.sa_handler = termination_signal_handler;
      if (::sigaction(kWatchedSignals[i], &terminate_action, &g_previous[i]) <
          0) {
        release_emergency_handlers(i);
        return false;
      }
      continue;
    }
    if (::sigaction(kWatchedSignals[i], &fatal_action, &g_previous[i]) < 0) {
      release_emergency_handlers(i);
      return false;
    }
  }
  if (g_options.watchdog_grace.count() > 0) {
    struct sigaction watchdog_action{};
    watchdog_action.sa_handler = watchdog_signal_handler;
    ::sigemptyset(&watchdog_action.sa_mask);
    watchdog_action.sa_flags = 0;
    if (::sigaction(SIGALRM, &watchdog_action, &g_previous_watchdog) < 0) {
      release_emergency_handlers(kWatchedSignalCount);
      return false;
    }
    g_watchdog_installed = true;
  }
  g_installed = true;
  return true;
}

void remove_emergency_terminal_restore() {
  if (!g_installed) {
    return;
  }
  disarm_emergency_watchdog();
  release_emergency_handlers(kWatchedSignalCount);
  g_installed = false;
}

bool emergency_restore_installed() { return g_installed; }

bool arm_emergency_watchdog() {
  if (!g_installed || g_options.watchdog_grace.count() <= 0) {
    return false;
  }
  struct itimerval timer{};
  timer.it_value.tv_sec =
      static_cast<time_t>(g_options.watchdog_grace.count() / 1000);
  timer.it_value.tv_usec = static_cast<suseconds_t>(
      (g_options.watchdog_grace.count() % 1000) * 1000);
  g_watchdog_armed = 1;
  if (::setitimer(ITIMER_REAL, &timer, nullptr) < 0) {
    g_watchdog_armed = 0;
    return false;
  }
  return true;
}

void disarm_emergency_watchdog() {
  g_watchdog_armed = 0;
  struct itimerval disable{};
  (void)::setitimer(ITIMER_REAL, &disable, nullptr);
}
#else
// Windows execution is deferred (AVUI-PORT tiers): the Console API owner
// installs control handlers; the runner never installs POSIX handlers there.
bool install_emergency_terminal_restore(const EmergencyRestoreOptions &) {
  return false;
}
void remove_emergency_terminal_restore() {}
bool emergency_restore_installed() { return false; }
bool arm_emergency_watchdog() { return false; }
void disarm_emergency_watchdog() {}
#endif // !_WIN32

TerminalResetResult reset_terminal_fds(int input_fd, int output_fd) {
  TerminalResetResult result;
#ifdef _WIN32
  // Best effort on Windows: the VT sequences are emitted; console modes
  // stay with the Console API owner (there is no termios to restore).
  result.output_is_terminal = false;
  result.input_is_terminal = false;
  if (output_fd < 0) {
    result.detail = "no output descriptor";
    return result;
  }
  const int written =
      ::_write(output_fd, kEmergencyRestoreBytes,
               static_cast<unsigned>(kEmergencyRestoreBytesLength));
  result.ok = written >= 0;
  result.detail = result.ok ? "reset sequences emitted" : "write failed";
  return result;
#else
  const bool input_terminal = is_terminal_fd(input_fd);
  const bool output_terminal = is_terminal_fd(output_fd);
  result.input_is_terminal = input_terminal;
  result.output_is_terminal = output_terminal;
  if (!input_terminal && !output_terminal) {
    result.detail = "descriptors are not a terminal; nothing to reset";
    return result;
  }

  if (input_terminal) {
    struct termios sane{};
    if (::tcgetattr(input_fd, &sane) != 0) {
      result.detail = std::string("tcgetattr failed: ") + std::strerror(errno);
      return result;
    }
    // stty-sane equivalent applied over the live attributes so line
    // speed/parity survive (the tool must never make things worse).
    sane.c_iflag = static_cast<tcflag_t>(
        (sane.c_iflag &
         ~(IGNBRK | PARMRK | INPCK | ISTRIP | INLCR | IGNCR | IXOFF)) |
        (BRKINT | ICRNL | IMAXBEL | IXON));
    sane.c_oflag =
        static_cast<tcflag_t>((sane.c_oflag & ~ONLRET) | (OPOST | ONLCR));
    sane.c_lflag = static_cast<tcflag_t>(ISIG | ICANON | ECHO | ECHOE | ECHOK |
                                         ECHOCTL | ECHOKE | IEXTEN);
    sane.c_cflag = static_cast<tcflag_t>(
        (sane.c_cflag & ~static_cast<tcflag_t>(CSIZE)) | CS8 | CREAD);
    sane.c_cc[VINTR] = 0x03;
    sane.c_cc[VQUIT] = 0x1c;
    sane.c_cc[VERASE] = 0x7f;
    sane.c_cc[VKILL] = 0x15;
    sane.c_cc[VEOF] = 0x04;
    sane.c_cc[VSTART] = 0x11;
    sane.c_cc[VSTOP] = 0x13;
    sane.c_cc[VSUSP] = 0x1a;
    sane.c_cc[VMIN] = 1;
    sane.c_cc[VTIME] = 0;
    if (::tcsetattr(input_fd, TCSANOW, &sane) != 0) {
      result.detail = std::string("tcsetattr failed: ") + std::strerror(errno);
      return result;
    }
  }
  if (output_fd >= 0) {
    const ssize_t written = ::write(output_fd, kEmergencyRestoreBytes,
                                    kEmergencyRestoreBytesLength);
    if (written < 0) {
      result.detail =
          std::string("reset write failed: ") + std::strerror(errno);
      return result;
    }
    const ssize_t newline = ::write(output_fd, "\n", 1);
    if (newline < 0) {
      result.detail =
          std::string("reset write failed: ") + std::strerror(errno);
      return result;
    }
  }
  result.ok = true;
  result.detail = input_terminal && output_terminal
                      ? "termios and terminal modes restored"
                      : "partial reset (one descriptor is not a terminal)";
  return result;
#endif
}

} // namespace avui::cli::recovery

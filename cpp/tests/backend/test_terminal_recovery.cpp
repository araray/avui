// B06 R2 — emergency restoration and terminal-reset tool tests
// (AVUI-REL-013/014). Subprocess helpers prove the async-signal-safe
// emergency path end to end: the restoration bytes are emitted before the
// process dies, the watchdog bounds a stuck teardown, and the handlers are
// removed at shutdown so dispositions return to the host (AVUI-REL-013).
// The in-process emergency path deliberately does not restore raw termios
// (tcsetattr is not async-signal-safe); the explicit reset tool is the
// documented follow-up and its contract is tested directly on a PTY.
// Terminal-recovery signal/restore evidence runs against a real POSIX pseudo-terminal; the Windows equivalents are the ConPTY/backend
// suites of the ansi_vt target, so this file is POSIX-only.
#if !defined(_WIN32)

#include <gtest/gtest.h>

#include <chrono>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>

#include <fcntl.h>
#include <pty.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

#include "terminal_recovery.hpp"

#ifndef AVUI_EMERGENCY_HELPER
#define AVUI_EMERGENCY_HELPER "./avui_emergency_helper"
#endif

namespace avui::cli::recovery {
namespace {

class PtyPair {
public:
  explicit PtyPair(unsigned short columns = 40, unsigned short rows = 12) {
    struct winsize size{};
    size.ws_col = columns;
    size.ws_row = rows;
    if (::openpty(&master_, &slave_, nullptr, nullptr, &size) < 0) {
      throw std::runtime_error("openpty failed");
    }
  }
  ~PtyPair() {
    if (master_ >= 0) {
      ::close(master_);
    }
    if (slave_ >= 0) {
      ::close(slave_);
    }
  }
  PtyPair(const PtyPair &) = delete;
  PtyPair &operator=(const PtyPair &) = delete;
  int master() const { return master_; }
  int slave() const { return slave_; }

private:
  int master_ = -1;
  int slave_ = -1;
};

std::string drain_master(int fd) {
  const int flags = ::fcntl(fd, F_GETFL);
  (void)::fcntl(fd, F_SETFL, flags | O_NONBLOCK);
  std::string output;
  char buffer[4096];
  while (true) {
    const ssize_t count = ::read(fd, buffer, sizeof(buffer));
    if (count > 0) {
      output.append(buffer, static_cast<std::size_t>(count));
    } else if (count < 0 && errno == EINTR) {
      continue;
    } else {
      break;
    }
  }
  (void)::fcntl(fd, F_SETFL, flags);
  return output;
}

// Puts the slave into deliberately broken modes so the tests can prove the
// reset tool repairs them (the emergency handler leaves termios alone by
// construction: it is async-signal-safe only).
void corrupt_terminal_modes(int slave_fd, const struct termios &sane) {
  struct termios broken = sane;
  broken.c_lflag &= static_cast<tcflag_t>(~(ECHO | ICANON | ISIG | IEXTEN));
  broken.c_iflag &= static_cast<tcflag_t>(~(ICRNL | IXON | BRKINT));
  broken.c_oflag &= static_cast<tcflag_t>(~OPOST);
  broken.c_cc[VMIN] = 0;
  ASSERT_EQ(::tcsetattr(slave_fd, TCSANOW, &broken), 0);
}

void expect_termios_sane(int slave_fd, const struct termios &sane) {
  struct termios after{};
  ASSERT_EQ(::tcgetattr(slave_fd, &after), 0);
  EXPECT_EQ(after.c_lflag & (ECHO | ICANON | ISIG),
            sane.c_lflag & (ECHO | ICANON | ISIG));
  EXPECT_EQ(after.c_iflag & (ICRNL | IXON), sane.c_iflag & (ICRNL | IXON));
  EXPECT_EQ(after.c_oflag & OPOST, sane.c_oflag & OPOST);
  EXPECT_EQ(after.c_cc[VMIN], 1);
  EXPECT_EQ(after.c_cc[VTIME], 0);
}

struct HelperRun {
  int status = -1;
  std::string output;
};

// Spawns the emergency helper with stdin/stdout/stderr on the PTY slave and
// waits for it to finish. The helper installs the handlers itself.
HelperRun run_helper(const char *mode, PtyPair &pty, int grace_ms = -1) {
  const pid_t pid = ::fork();
  if (pid < 0) {
    return {-1, "fork failed"};
  }
  if (pid == 0) {
    ::dup2(pty.slave(), 0);
    ::dup2(pty.slave(), 1);
    ::dup2(pty.slave(), 2);
    if (grace_ms >= 0) {
      char grace[16];
      (void)::snprintf(grace, sizeof(grace), "%d", grace_ms);
      ::execl(AVUI_EMERGENCY_HELPER, AVUI_EMERGENCY_HELPER, mode, "1", grace,
              static_cast<char *>(nullptr));
    } else {
      ::execl(AVUI_EMERGENCY_HELPER, AVUI_EMERGENCY_HELPER, mode, "1",
              static_cast<char *>(nullptr));
    }
    ::_exit(127);
  }
  int status = -1;
  ::waitpid(pid, &status, 0);
  return {status, drain_master(pty.master())};
}

TEST(EmergencyRestore, InstallRemoveIsIdempotentAndRestoresDispositions) {
  struct sigaction original{};
  ASSERT_EQ(::sigaction(SIGSEGV, nullptr, &original), 0);

  EmergencyRestoreOptions options;
  options.output_fd = -1;
  options.watchdog_grace = std::chrono::milliseconds(0);
  EXPECT_TRUE(install_emergency_terminal_restore(options));
  EXPECT_TRUE(emergency_restore_installed());

  // Installing twice keeps exactly one layer; removal restores the host's
  // previous dispositions (AVUI-REL-013: removed at shutdown).
  EXPECT_TRUE(install_emergency_terminal_restore(options));
  EXPECT_TRUE(emergency_restore_installed());
  remove_emergency_terminal_restore();
  EXPECT_FALSE(emergency_restore_installed());
  remove_emergency_terminal_restore(); // idempotent
  EXPECT_FALSE(emergency_restore_installed());

  struct sigaction restored{};
  ASSERT_EQ(::sigaction(SIGSEGV, nullptr, &restored), 0);
  EXPECT_EQ(std::memcmp(&original.sa_handler, &restored.sa_handler,
                        sizeof(original.sa_handler)),
            0);
}

TEST(EmergencyRestore, WatchdogCannotBeArmedWithoutInstall) {
  disarm_emergency_watchdog();
  EXPECT_FALSE(arm_emergency_watchdog());
}

TEST(EmergencyRestore, FatalSignalsRestoreTerminalBeforeDeath) {
  // SIGSEGV and SIGABRT with a corrupted terminal: the emergency handler
  // emits the canonical restoration bytes before the process dies with the
  // correct signal status (AVUI-REL-011 emergency path, AVUI-REL-013).
  for (const char *mode : {"segv", "abort"}) {
    SCOPED_TRACE(mode);
    PtyPair pty;
    struct termios sane{};
    ASSERT_EQ(::tcgetattr(pty.slave(), &sane), 0);
    ASSERT_EQ(::write(pty.master(), "\x1b[?1049h", 7), 7);
    corrupt_terminal_modes(pty.slave(), sane);

    const HelperRun run = run_helper(mode, pty);
    EXPECT_TRUE(WIFSIGNALED(run.status));
    EXPECT_EQ(WTERMSIG(run.status),
              std::string(mode) == "segv" ? SIGSEGV : SIGABRT);
    EXPECT_NE(run.output.find("\x1b[?1049l"), std::string::npos);
    EXPECT_NE(run.output.find("\x1b[?25h"), std::string::npos);

    // The process is gone; in-process restoration cannot run. The
    // explicit reset tool is the documented repair (AVUI-REL-014).
    const TerminalResetResult reset =
        reset_terminal_fds(pty.slave(), pty.slave());
    EXPECT_TRUE(reset.ok);
    expect_termios_sane(pty.slave(), sane);
  }
}

TEST(EmergencyRestore, TerminationSignalsRestoreAndExitConventionally) {
  for (const char *mode : {"term", "int"}) {
    SCOPED_TRACE(mode);
    PtyPair pty;
    ASSERT_EQ(::write(pty.master(), "\x1b[?1049h", 7), 7);
    const HelperRun run = run_helper(mode, pty);
    EXPECT_TRUE(WIFEXITED(run.status));
    EXPECT_EQ(WEXITSTATUS(run.status),
              128 + (std::string(mode) == "term" ? SIGTERM : SIGINT));
    EXPECT_NE(run.output.find("\x1b[?1049l"), std::string::npos);
  }
}

TEST(EmergencyRestore, RemovedHandlersRestoreDefaultDisposition) {
  PtyPair pty;
  const HelperRun run = run_helper("remove", pty);
  EXPECT_TRUE(WIFSIGNALED(run.status));
  EXPECT_EQ(WTERMSIG(run.status), SIGSEGV);
  // No emergency bytes: the handlers were removed before the raise, so the
  // default disposition acted (AVUI-REL-013 removal contract).
  EXPECT_EQ(run.output.find("\x1b[?1049l"), std::string::npos);
}

TEST(EmergencyRestore, WatchdogBoundsStuckTeardown) {
  PtyPair pty;
  const auto started = std::chrono::steady_clock::now();
  const HelperRun run = run_helper("watchdog", pty, 300);
  const auto elapsed = std::chrono::steady_clock::now() - started;
  EXPECT_TRUE(WIFEXITED(run.status));
  EXPECT_EQ(WEXITSTATUS(run.status), kEmergencyWatchdogExitCode);
  // The stuck teardown was abandoned promptly, not after the 30 s stall.
  EXPECT_LT(elapsed, std::chrono::seconds(10));
  EXPECT_NE(run.output.find("\x1b[?1049l"), std::string::npos);
}

TEST(TerminalReset, RepairsCorruptedTermiosAndEmitsSequences) {
  PtyPair pty(41, 12);
  struct termios before{};
  ASSERT_EQ(::tcgetattr(pty.slave(), &before), 0);

  corrupt_terminal_modes(pty.slave(), before);
  ASSERT_EQ(::write(pty.master(), "\x1b[?1049h\x1b[?25l", 14), 14);

  const TerminalResetResult result =
      reset_terminal_fds(pty.slave(), pty.slave());
  EXPECT_TRUE(result.ok);
  EXPECT_TRUE(result.input_is_terminal);
  EXPECT_TRUE(result.output_is_terminal);

  expect_termios_sane(pty.slave(), before);

  const std::string output = drain_master(pty.master());
  EXPECT_NE(output.find("\x1b[?1049l"), std::string::npos);
  const std::size_t visible = output.find("\x1b[?25h");
  ASSERT_NE(visible, std::string::npos);
  // The tool finishes the restore with a newline (the terminal's own ONLCR
  // may expand it) and the fixture's earlier input can still echo afterwards,
  // so require a newline after the cursor-visible sequence rather than a
  // specific final byte.
  EXPECT_NE(output.find('\n', visible), std::string::npos);
}

TEST(TerminalReset, ResetIsIdempotent) {
  PtyPair pty;
  EXPECT_TRUE(reset_terminal_fds(pty.slave(), pty.slave()).ok);
  EXPECT_TRUE(reset_terminal_fds(pty.slave(), pty.slave()).ok);
  struct termios after{};
  ASSERT_EQ(::tcgetattr(pty.slave(), &after), 0);
  EXPECT_NE(after.c_lflag & ICANON, 0);
  EXPECT_NE(after.c_lflag & ECHO, 0);
}

TEST(TerminalReset, NonTerminalDescriptorsAreReportedUntouched) {
  int fds[2] = {-1, -1};
  ASSERT_EQ(::pipe(fds), 0);
  const TerminalResetResult result = reset_terminal_fds(fds[0], fds[1]);
  EXPECT_FALSE(result.ok);
  EXPECT_FALSE(result.input_is_terminal);
  EXPECT_FALSE(result.output_is_terminal);
  EXPECT_NE(result.detail.find("not a terminal"), std::string::npos);
  ::close(fds[0]);
  ::close(fds[1]);
}

TEST(TerminalReset, MasterDescriptorStillEmitsSequences) {
  PtyPair pty;
  const TerminalResetResult result =
      reset_terminal_fds(pty.master(), pty.slave());
  EXPECT_TRUE(result.ok);
  EXPECT_TRUE(result.output_is_terminal);
  // On Linux a PTY master passes isatty (it shares the slave's line
  // discipline), so the sane-termios step applies harmlessly to the same
  // terminal.
  EXPECT_TRUE(result.input_is_terminal);
  EXPECT_NE(drain_master(pty.master()).find("\x1b[?1049l"), std::string::npos);
}

#ifdef AVUI_RUNNER_BINARY
// Reads the PTY master until `marker` has been observed or the budget runs
// out, leaving the descriptor's flags as they were.
std::string read_until(int fd, std::string_view marker,
                       std::chrono::milliseconds budget) {
  const int flags = ::fcntl(fd, F_GETFL);
  (void)::fcntl(fd, F_SETFL, flags | O_NONBLOCK);
  std::string output;
  const auto deadline = std::chrono::steady_clock::now() + budget;
  while (std::chrono::steady_clock::now() < deadline) {
    char buffer[4096];
    const ssize_t count = ::read(fd, buffer, sizeof(buffer));
    if (count > 0) {
      output.append(buffer, static_cast<std::size_t>(count));
      if (output.find(marker) != std::string::npos) {
        break;
      }
      continue;
    }
    if (count == 0) {
      break;
    }
    if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(3));
  }
  (void)::fcntl(fd, F_SETFL, flags);
  return output;
}

// AVUI-REL-014: the *shipped runner* — not the helper — installs the
// emergency restoration handler. Driven end to end: the runner acquires the
// real terminal, a SIGTERM that no orderly path will process arrives, and the
// handler restores the terminal and exits with the conventional 128+signal
// status before the process dies.
void check_runner_termination(bool strict) {
  std::error_code make_error;
  const std::filesystem::path directory =
      std::filesystem::temp_directory_path() /
      ("avui-r2-runner-" + std::to_string(::getpid()));
  std::filesystem::create_directories(directory, make_error);
  ASSERT_FALSE(make_error) << make_error.message();
  ::chmod(directory.c_str(), 0700);
  const std::filesystem::path config = directory / "runner.app.yaml";
  {
    std::ofstream stream(config);
    ASSERT_TRUE(stream.good());
    stream << "schema: avui.app/v1\n"
              "application:\n"
              "  name: AVUI R2 Runner\n"
              "  id: com.example.avui-r2-runner\n"
              "  profile: core\n"
              "providers:\n"
              "  greeting:\n"
              "    type: static\n"
              "    value: hello\n"
              "    stale_after: 3600\n"
              "bindings:\n"
              "  - id: greeting-text\n"
              "    source: provider:greeting\n"
              "    target: widget:greeting.text\n"
              "commands:\n"
              "  quit:\n"
              "    command: command:app.quit\n"
              "keymaps:\n"
              "  - key: Ctrl+X\n"
              "    command: command:quit\n"
              "views:\n"
              "  main:\n"
              "    focus: quit\n"
              "    children:\n"
              "      - type: stack\n"
              "        id: root\n"
              "        children:\n"
              "          - type: label\n"
              "            id: greeting\n"
              "            text: Loading...\n"
              "          - type: button\n"
              "            id: quit\n"
              "            text: Quit\n"
              "            command: command:quit\n";
  }
  ::chmod(config.c_str(), 0600);

  PtyPair pty(60, 16);
  const pid_t pid = ::fork();
  ASSERT_GE(pid, 0);
  if (pid == 0) {
    (void)::setsid();
    (void)::dup2(pty.slave(), 0);
    (void)::dup2(pty.slave(), 1);
    (void)::dup2(pty.slave(), 2);
    ::setenv("TERM", "xterm-256color", 1);
    ::execl(AVUI_RUNNER_BINARY, AVUI_RUNNER_BINARY, "run", config.c_str(),
            "--trust", "trusted", "--no-persist",
            strict ? "--strict-stdio" : nullptr, static_cast<char *>(nullptr));
    ::_exit(127);
  }

  // The alternate-screen escape precedes stdio capture. Wait until the
  // UI actually paints, so the signal always exercises redirected stdout.
  const std::string startup =
      read_until(pty.master(), "Quit", std::chrono::seconds(20));

  ASSERT_EQ(::kill(pid, SIGTERM), 0);
  int status = -1;
  ASSERT_EQ(::waitpid(pid, &status, 0), pid);
  const std::string stream = startup + drain_master(pty.master());

  EXPECT_NE(startup.find("\x1b[?1049h"), std::string::npos);
  EXPECT_NE(startup.find("Quit"), std::string::npos) << startup;
  EXPECT_TRUE(WIFEXITED(status));
  EXPECT_EQ(WEXITSTATUS(status), 128 + SIGTERM);
  EXPECT_NE(stream.find("\x1b[?1049l"), std::string::npos);
  EXPECT_NE(stream.find("\x1b[?25h"), std::string::npos);

  std::filesystem::remove_all(directory, make_error);
}

TEST(EmergencyRestore, OwnsOneEmergencyChannelThroughRemoval) {
  int channel[2];
  ASSERT_EQ(::pipe(channel), 0);
  ASSERT_EQ(::fcntl(channel[0], F_SETFL, O_NONBLOCK), 0);
  EmergencyRestoreOptions options;
  options.output_fd = channel[1];
  EXPECT_TRUE(install_emergency_terminal_restore(options));
  EXPECT_TRUE(install_emergency_terminal_restore(options));
  EXPECT_NE(::fcntl(channel[1], F_GETFD), -1);
  ::close(channel[1]);
  char byte;
  // The guard owns a duplicate, so the reader cannot observe EOF yet.
  EXPECT_EQ(::read(channel[0], &byte, 1), -1);
  EXPECT_TRUE(errno == EAGAIN || errno == EWOULDBLOCK);
  remove_emergency_terminal_restore();
  EXPECT_EQ(::read(channel[0], &byte, 1), 0);
  ::close(channel[0]);
  // A stale descriptor must fail before changing any dispositions.
  EXPECT_FALSE(install_emergency_terminal_restore(options));
  EXPECT_FALSE(emergency_restore_installed());
  remove_emergency_terminal_restore();
}

TEST(EmergencyRestore, ShippedRunnerRestoresTerminalOnTermination) {
  check_runner_termination(false);
}

TEST(EmergencyRestore, StrictRunnerRestoresTerminalOnTermination) {
  check_runner_termination(true);
}
#endif // AVUI_RUNNER_BINARY

} // namespace
} // namespace avui::cli::recovery

#endif // !_WIN32

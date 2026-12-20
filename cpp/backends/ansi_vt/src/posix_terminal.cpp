#include "posix_terminal.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstring>
#include <limits>
#include <mutex>
#include <string>
#include <utility>

#include <fcntl.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <termios.h>
#include <unistd.h>

#include <avui/backend/backend.hpp>

namespace avui::backend::ansi_vt {
namespace {

constexpr std::size_t kMaxPhysicalTerminals = 32;
struct SignalSlot {
    bool used = false;
    dev_t device = 0;
    ino_t inode = 0;
};

std::mutex g_signal_mutex;
std::array<SignalSlot, kMaxPhysicalTerminals> g_signal_slots{};
volatile std::sig_atomic_t g_resize_write_fds[kMaxPhysicalTerminals] = {
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
};
volatile std::sig_atomic_t g_control_write_fds[kMaxPhysicalTerminals] = {
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
};
// PORT-012: -1 marks a slot whose transport disallowed the suspension pair;
// the handler then skips it and the pair stays inert.
volatile std::sig_atomic_t g_suspend_write_fds[kMaxPhysicalTerminals] = {
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
    -1, -1, -1, -1, -1, -1, -1, -1,
};
std::size_t g_signal_slot_count = 0;
struct sigaction g_previous_sigwinch {};
struct sigaction g_previous_sigint {};
struct sigaction g_previous_sigquit {};
struct sigaction g_previous_sigtstp {};
struct sigaction g_previous_sigcont {};
bool g_sigwinch_installed = false;
bool g_control_signals_installed = false;
bool g_suspend_signals_installed = false;

void resize_signal_handler(int) {
    const int saved_errno = errno;
    const unsigned char byte = 1;
    for (std::size_t i = 0; i < kMaxPhysicalTerminals; ++i) {
        const int fd = static_cast<int>(g_resize_write_fds[i]);
        if (fd >= 0) {
            const ssize_t ignored = ::write(fd, &byte, 1);
            (void)ignored;
        }
    }
    errno = saved_errno;
}

void control_signal_handler(int signal_number) {
    const int saved_errno = errno;
    const unsigned char byte = signal_number == SIGINT ? 1U : 2U;
    for (std::size_t i = 0; i < kMaxPhysicalTerminals; ++i) {
        const int fd = static_cast<int>(g_control_write_fds[i]);
        if (fd >= 0) {
            const ssize_t ignored = ::write(fd, &byte, 1);
            (void)ignored;
        }
    }
    errno = saved_errno;
}

void suspend_signal_handler(int signal_number) {
    // Signal-context work is bounded to one self-pipe byte (AVUI-PORT-012):
    // the runtime's own thread performs the termios restoration and the
    // renegotiation after waking on the pipe.
    const int saved_errno = errno;
    const unsigned char byte = signal_number == SIGTSTP ? 1U : 2U;
    for (std::size_t i = 0; i < kMaxPhysicalTerminals; ++i) {
        const int fd = static_cast<int>(g_suspend_write_fds[i]);
        if (fd >= 0) {
            const ssize_t ignored = ::write(fd, &byte, 1);
            (void)ignored;
        }
    }
    errno = saved_errno;
}

// Hand SIGTSTP to the default disposition and stop until SIGCONT. Split from
// the transport so tests can seam the process-wide stop; the handler is
// reinstalled on resume so the pair keeps working across stop/continue
// cycles (AVUI-PORT-012).
void complete_posix_background_stop() {
    struct sigaction previous {};
    if (::sigaction(SIGTSTP, nullptr, &previous) < 0) {
        return;
    }
    struct sigaction stop_action {};
    stop_action.sa_handler = SIG_DFL;
    ::sigemptyset(&stop_action.sa_mask);
    if (::sigaction(SIGTSTP, &stop_action, nullptr) < 0) {
        return;
    }
    // The process stops inside this raise and resumes on SIGCONT, at which
    // point the installed handler has already queued the continue byte.
    (void)::raise(SIGTSTP);
    (void)::sigaction(SIGTSTP, &previous, nullptr);
}

// PORT-012 test seam: the transport's complete_background_stop() goes
// through this pointer so an in-process test can swap the process-wide
// stop for a recording hook without ever really stopping.
PosixBackgroundStopHook g_complete_background_stop =
    &complete_posix_background_stop;

std::string error_detail(const char* context, int error_number) {
    return std::string(context) + " failed (errno " +
           std::to_string(error_number) + ")";
}

void set_fd_flag(int fd, int command, int flag) {
    const int current = ::fcntl(fd, command);
    if (current < 0) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           error_detail("fcntl get", errno));
    }
    if (::fcntl(fd, command == F_GETFL ? F_SETFL : F_SETFD, current | flag) <
        0) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           error_detail("fcntl set", errno));
    }
}

void make_self_pipe(int (&fds)[2]) {
    if (::pipe(fds) < 0) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           error_detail("self-pipe creation", errno));
    }
    try {
        set_fd_flag(fds[0], F_GETFL, O_NONBLOCK);
        set_fd_flag(fds[1], F_GETFL, O_NONBLOCK);
        set_fd_flag(fds[0], F_GETFD, FD_CLOEXEC);
        set_fd_flag(fds[1], F_GETFD, FD_CLOEXEC);
    } catch (...) {
        ::close(fds[0]);
        ::close(fds[1]);
        fds[0] = -1;
        fds[1] = -1;
        throw;
    }
}

std::pair<dev_t, ino_t> terminal_identity(int fd) {
    struct stat info {};
    if (::fstat(fd, &info) < 0) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           error_detail("terminal identity", errno));
    }
    return {info.st_rdev, info.st_ino};
}

std::size_t register_signal_pipes(int resize_write_fd, int control_write_fd,
                                  int suspend_write_fd, int terminal_fd) {
    const auto identity = terminal_identity(terminal_fd);
    std::lock_guard<std::mutex> lock(g_signal_mutex);

    for (const SignalSlot& slot : g_signal_slots) {
        if (slot.used && slot.device == identity.first &&
            slot.inode == identity.second) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "physical terminal is already acquired");
        }
    }

    std::size_t index = kMaxPhysicalTerminals;
    for (std::size_t i = 0; i < kMaxPhysicalTerminals; ++i) {
        if (!g_signal_slots[i].used) {
            index = i;
            break;
        }
    }
    if (index == kMaxPhysicalTerminals) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "too many acquired physical terminals");
    }

    if (!g_sigwinch_installed) {
        struct sigaction action {};
        action.sa_handler = resize_signal_handler;
        ::sigemptyset(&action.sa_mask);
        action.sa_flags = SA_RESTART;
        if (::sigaction(SIGWINCH, &action, &g_previous_sigwinch) < 0) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("SIGWINCH handler install", errno));
        }
        g_sigwinch_installed = true;
    }

    if (!g_control_signals_installed) {
        struct sigaction action {};
        action.sa_handler = control_signal_handler;
        ::sigemptyset(&action.sa_mask);
        action.sa_flags = SA_RESTART;
        if (::sigaction(SIGINT, &action, &g_previous_sigint) < 0) {
            const int install_error = errno;
            if (g_signal_slot_count == 0 && g_sigwinch_installed) {
                (void)::sigaction(SIGWINCH, &g_previous_sigwinch, nullptr);
                g_sigwinch_installed = false;
            }
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("SIGINT handler install",
                                            install_error));
        }
        if (::sigaction(SIGQUIT, &action, &g_previous_sigquit) < 0) {
            const int install_error = errno;
            (void)::sigaction(SIGINT, &g_previous_sigint, nullptr);
            if (g_signal_slot_count == 0 && g_sigwinch_installed) {
                (void)::sigaction(SIGWINCH, &g_previous_sigwinch, nullptr);
                g_sigwinch_installed = false;
            }
            throw BackendError(
                BackendErrorKind::Fatal, "initialize",
                error_detail("SIGQUIT handler install", install_error));
        }
        g_control_signals_installed = true;
    }

    // PORT-012: the suspension pair installs only for transports that
    // allow terminal signals; a -1 write fd keeps the slot inert.
    if (suspend_write_fd >= 0 && !g_suspend_signals_installed) {
        struct sigaction action {};
        action.sa_handler = suspend_signal_handler;
        ::sigemptyset(&action.sa_mask);
        action.sa_flags = SA_RESTART;
        if (::sigaction(SIGTSTP, &action, &g_previous_sigtstp) < 0) {
            const int install_error = errno;
            if (g_signal_slot_count == 0 && g_control_signals_installed) {
                (void)::sigaction(SIGINT, &g_previous_sigint, nullptr);
                (void)::sigaction(SIGQUIT, &g_previous_sigquit, nullptr);
                g_control_signals_installed = false;
            }
            if (g_signal_slot_count == 0 && g_sigwinch_installed) {
                (void)::sigaction(SIGWINCH, &g_previous_sigwinch, nullptr);
                g_sigwinch_installed = false;
            }
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("SIGTSTP handler install",
                                            install_error));
        }
        if (::sigaction(SIGCONT, &action, &g_previous_sigcont) < 0) {
            const int install_error = errno;
            (void)::sigaction(SIGTSTP, &g_previous_sigtstp, nullptr);
            if (g_signal_slot_count == 0 && g_control_signals_installed) {
                (void)::sigaction(SIGINT, &g_previous_sigint, nullptr);
                (void)::sigaction(SIGQUIT, &g_previous_sigquit, nullptr);
                g_control_signals_installed = false;
            }
            if (g_signal_slot_count == 0 && g_sigwinch_installed) {
                (void)::sigaction(SIGWINCH, &g_previous_sigwinch, nullptr);
                g_sigwinch_installed = false;
            }
            throw BackendError(
                BackendErrorKind::Fatal, "initialize",
                error_detail("SIGCONT handler install", install_error));
        }
        g_suspend_signals_installed = true;
    }

    g_signal_slots[index] = SignalSlot{true, identity.first, identity.second};
    g_resize_write_fds[index] =
        static_cast<std::sig_atomic_t>(resize_write_fd);
    g_control_write_fds[index] =
        static_cast<std::sig_atomic_t>(control_write_fd);
    g_suspend_write_fds[index] =
        static_cast<std::sig_atomic_t>(suspend_write_fd);
    ++g_signal_slot_count;
    return index;
}

void unregister_signal_pipes(std::size_t index) noexcept {
    if (index >= kMaxPhysicalTerminals) {
        return;
    }
    std::lock_guard<std::mutex> lock(g_signal_mutex);
    if (!g_signal_slots[index].used) {
        return;
    }

    g_resize_write_fds[index] = -1;
    g_control_write_fds[index] = -1;
    g_suspend_write_fds[index] = -1;
    g_signal_slots[index] = SignalSlot{};
    --g_signal_slot_count;
    if (g_signal_slot_count == 0 && g_sigwinch_installed) {
        (void)::sigaction(SIGWINCH, &g_previous_sigwinch, nullptr);
        g_sigwinch_installed = false;
    }
    if (g_signal_slot_count == 0 && g_control_signals_installed) {
        (void)::sigaction(SIGINT, &g_previous_sigint, nullptr);
        (void)::sigaction(SIGQUIT, &g_previous_sigquit, nullptr);
        g_control_signals_installed = false;
    }
    if (g_signal_slot_count == 0 && g_suspend_signals_installed) {
        (void)::sigaction(SIGTSTP, &g_previous_sigtstp, nullptr);
        (void)::sigaction(SIGCONT, &g_previous_sigcont, nullptr);
        g_suspend_signals_installed = false;
    }
}

class PosixTerminalTransport final : public TerminalTransport {
public:
    PosixTerminalTransport(int input_fd, int output_fd,
                           bool allow_terminal_signals)
        : input_fd_(input_fd), output_fd_(output_fd),
          allow_terminal_signals_(allow_terminal_signals) {}

    ~PosixTerminalTransport() override { release(); }

    void acquire() override {
        if (acquired_) {
            return;
        }
        if (::isatty(input_fd_) != 1 || ::isatty(output_fd_) != 1) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "input and output must both be terminals");
        }
        if (::tcgetattr(input_fd_, &saved_termios_) < 0) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("terminal mode read", errno));
        }
        saved_input_flags_ = ::fcntl(input_fd_, F_GETFL);
        if (saved_input_flags_ < 0) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("input flags read", errno));
        }

        try {
            // Retain the actual terminal across session-level stdout/stderr
            // redirection. The strict guard must see application writes only.
            terminal_output_ = ::fcntl(output_fd_, F_DUPFD_CLOEXEC, 3);
            if (terminal_output_ < 0) {
                throw BackendError(BackendErrorKind::Fatal, "initialize",
                                   error_detail("duplicate terminal output", errno));
            }
            make_self_pipe(resize_pipe_);
            make_self_pipe(control_pipe_);
            if (allow_terminal_signals_) {
                // PORT-012: the suspension pair exists only when allowed;
                // otherwise the slot registers with a -1 write fd and the
                // handlers are never installed.
                make_self_pipe(suspend_pipe_);
            }
            signal_slot_ = register_signal_pipes(
                resize_pipe_[1], control_pipe_[1],
                allow_terminal_signals_ ? suspend_pipe_[1] : -1, input_fd_);

            struct termios raw = saved_termios_;
            raw.c_iflag &= static_cast<tcflag_t>(
                ~(IGNBRK | BRKINT | PARMRK | ISTRIP | INLCR | IGNCR | ICRNL |
                  IXON));
            raw.c_oflag &= static_cast<tcflag_t>(~OPOST);
            raw.c_lflag &=
                static_cast<tcflag_t>(~(ECHO | ECHONL | ICANON | ISIG | IEXTEN));
            raw.c_cflag &= static_cast<tcflag_t>(~(CSIZE | PARENB));
            raw.c_cflag |= CS8;
            // O_NONBLOCK makes reads non-blocking; VMIN=1 keeps a zero-byte
            // read available as a real EOF signal instead of "no input yet".
            raw.c_cc[VMIN] = 1;
            raw.c_cc[VTIME] = 0;
            if (::tcsetattr(input_fd_, TCSAFLUSH, &raw) < 0) {
                throw BackendError(BackendErrorKind::Fatal, "initialize",
                                   error_detail("raw mode entry", errno));
            }
            termios_changed_ = true;

            if (::fcntl(input_fd_, F_SETFL,
                        saved_input_flags_ | O_NONBLOCK) < 0) {
                throw BackendError(BackendErrorKind::Fatal, "initialize",
                                   error_detail("non-blocking input", errno));
            }
            input_flags_changed_ = true;
            acquired_ = true;
        } catch (...) {
            rollback_partial();
            throw;
        }
    }

    void release() noexcept override {
        restore_input();
        rollback_terminal_hooks();
        acquired_ = false;
    }

    void restore_input() noexcept override {
        if (input_flags_changed_) {
            (void)::fcntl(input_fd_, F_SETFL, saved_input_flags_);
            input_flags_changed_ = false;
        }
        if (termios_changed_) {
            (void)::tcsetattr(input_fd_, TCSAFLUSH, &saved_termios_);
            termios_changed_ = false;
        }
    }

    void rollback_terminal_hooks() noexcept {
        if (terminal_output_ >= 0) {
            (void)::close(terminal_output_);
            terminal_output_ = -1;
        }
        if (signal_slot_ < kMaxPhysicalTerminals) {
            unregister_signal_pipes(signal_slot_);
            signal_slot_ = kMaxPhysicalTerminals;
        }
        if (resize_pipe_[0] >= 0) {
            (void)::close(resize_pipe_[0]);
            resize_pipe_[0] = -1;
        }
        if (resize_pipe_[1] >= 0) {
            (void)::close(resize_pipe_[1]);
            resize_pipe_[1] = -1;
        }
        if (control_pipe_[0] >= 0) {
            (void)::close(control_pipe_[0]);
            control_pipe_[0] = -1;
        }
        if (control_pipe_[1] >= 0) {
            (void)::close(control_pipe_[1]);
            control_pipe_[1] = -1;
        }
        if (suspend_pipe_[0] >= 0) {
            (void)::close(suspend_pipe_[0]);
            suspend_pipe_[0] = -1;
        }
        if (suspend_pipe_[1] >= 0) {
            (void)::close(suspend_pipe_[1]);
            suspend_pipe_[1] = -1;
        }
    }

    bool acquired() const noexcept override { return acquired_; }

    Size query_size() const override {
        require_acquired("size");
        struct winsize size {};
        if (::ioctl(terminal_output_, TIOCGWINSZ, &size) < 0 &&
            ::ioctl(input_fd_, TIOCGWINSZ, &size) < 0) {
            throw BackendError(BackendErrorKind::Fatal, "size",
                               error_detail("terminal size query", errno));
        }
        if (size.ws_col == 0 || size.ws_row == 0) {
            throw BackendError(BackendErrorKind::Fatal, "size",
                               "terminal reported an impossible zero size");
        }
        return Size{static_cast<std::int32_t>(size.ws_col),
                    static_cast<std::int32_t>(size.ws_row)};
    }

    TerminfoHints terminfo_hints() const override {
        require_acquired("capability discovery");
        return read_posix_terminfo_hints(terminal_output_);
    }

    ReadResult read(std::size_t max_bytes) override {
        require_acquired("read");
        if (max_bytes == 0) {
            throw BackendError(BackendErrorKind::Fatal, "read",
                               "input chunk bound must be positive");
        }
        std::string bytes(max_bytes, '\0');
        while (true) {
            const ssize_t count = ::read(input_fd_, bytes.data(), bytes.size());
            if (count > 0) {
                bytes.resize(static_cast<std::size_t>(count));
                return ReadResult{ReadStatus::Data, std::move(bytes)};
            }
            if (count == 0) {
                return ReadResult{ReadStatus::EndOfInput, {}};
            }
            if (errno == EINTR) {
                continue;
            }
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                return ReadResult{ReadStatus::WouldBlock, {}};
            }
            if (errno == EIO) {
                return ReadResult{ReadStatus::EndOfInput, {}};
            }
            throw BackendError(BackendErrorKind::Fatal, "read",
                               error_detail("terminal input", errno));
        }
    }

    bool wait_readable(std::int64_t timeout_ms) override {
        return wait_descriptors(timeout_ms, false);
    }

    bool wait_for_activity(std::int64_t timeout_ms) override {
        return wait_descriptors(timeout_ms, true);
    }

    bool write_all(std::string_view bytes) override {
        require_acquired("commit");
        std::size_t offset = 0;
        // One backpressure budget for the entire frame. Preserve the byte
        // offset after short writes, including in the middle of a VT sequence.
        using Clock = std::chrono::steady_clock;
        const auto deadline = Clock::now() + std::chrono::milliseconds(250);
        while (offset < bytes.size()) {
            const ssize_t count =
                ::write(terminal_output_, bytes.data() + offset, bytes.size() - offset);
            if (count > 0) {
                offset += static_cast<std::size_t>(count);
                continue;
            }
            if (count == 0) {
                throw BackendError(BackendErrorKind::Fatal, "commit",
                                   "terminal output closed during flush");
            }
            if (errno == EINTR) {
                if (Clock::now() >= deadline) {
                    return false;
                }
                continue;
            }
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                const auto remaining = std::chrono::ceil<std::chrono::milliseconds>(
                    deadline - Clock::now()).count();
                if (remaining <= 0) {
                    return false;
                }
                pollfd output{terminal_output_, POLLOUT, 0};
                const int ready = ::poll(&output, 1, static_cast<int>(remaining));
                if (ready == 0) {
                    return false;
                }
                if (ready < 0 && errno != EINTR) {
                    throw BackendError(BackendErrorKind::Fatal, "commit",
                                       error_detail("wait for terminal output", errno));
                }
                if (ready > 0 && !(output.revents & POLLOUT)) {
                    throw BackendError(BackendErrorKind::Fatal, "commit",
                                       "terminal closed while waiting to flush");
                }
                continue;
            }
            throw BackendError(BackendErrorKind::Fatal, "commit",
                               error_detail("terminal output", errno));
        }
        return true;
    }

    bool consume_resize_notification() override {
        require_acquired("resize");
        bool observed = false;
        std::array<unsigned char, 64> bytes{};
        while (true) {
            const ssize_t count =
                ::read(resize_pipe_[0], bytes.data(), bytes.size());
            if (count > 0) {
                observed = true;
                continue;
            }
            if (count < 0 && errno == EINTR) {
                continue;
            }
            if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                break;
            }
            if (count == 0) {
                break;
            }
            throw BackendError(BackendErrorKind::Fatal, "resize",
                               error_detail("self-pipe read", errno));
        }
        return observed;
    }

    TerminalControl consume_control_notification() override {
        require_acquired("control signal");
        unsigned char byte = 0;
        while (true) {
            const ssize_t count = ::read(control_pipe_[0], &byte, 1);
            if (count == 1) {
                return byte == 1U ? TerminalControl::Interrupt
                                  : TerminalControl::Quit;
            }
            if (count < 0 && errno == EINTR) {
                continue;
            }
            if ((count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) ||
                count == 0) {
                return TerminalControl::None;
            }
            throw BackendError(BackendErrorKind::Fatal, "control signal",
                               error_detail("control self-pipe read", errno));
        }
    }

    TerminalSuspension consume_suspend_notification() override {
        require_acquired("suspension signal");
        if (suspend_pipe_[0] < 0) {
            return TerminalSuspension::None;
        }
        unsigned char byte = 0;
        while (true) {
            const ssize_t count = ::read(suspend_pipe_[0], &byte, 1);
            if (count == 1) {
                return byte == 1U ? TerminalSuspension::Stop
                                 : TerminalSuspension::Continue;
            }
            if (count < 0 && errno == EINTR) {
                continue;
            }
            if ((count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) ||
                count == 0) {
                return TerminalSuspension::None;
            }
            throw BackendError(BackendErrorKind::Fatal, "suspension signal",
                               error_detail("suspension self-pipe read",
                                            errno));
        }
    }

    void complete_background_stop() override {
        require_acquired("suspension stop");
        g_complete_background_stop();
    }

    void reenter_negotiated_input() override {
        // PORT-012: re-apply the negotiated raw attributes after the
        // continue; the saved records are still the pre-acquisition truth.
        require_acquired("suspension resume");
        struct termios raw = saved_termios_;
        raw.c_iflag &= static_cast<tcflag_t>(
            ~(IGNBRK | BRKINT | PARMRK | ISTRIP | INLCR | IGNCR | ICRNL |
              IXON));
        raw.c_oflag &= static_cast<tcflag_t>(~OPOST);
        raw.c_lflag &= static_cast<tcflag_t>(
            ~(ECHO | ECHONL | ICANON | ISIG | IEXTEN));
        raw.c_cflag &= static_cast<tcflag_t>(~(CSIZE | PARENB));
        raw.c_cflag |= CS8;
        raw.c_cc[VMIN] = 1;
        raw.c_cc[VTIME] = 0;
        if (::tcsetattr(input_fd_, TCSAFLUSH, &raw) < 0 ||
            ::fcntl(input_fd_, F_SETFL,
                    saved_input_flags_ | O_NONBLOCK) < 0) {
            throw BackendError(BackendErrorKind::Fatal, "suspension resume",
                               error_detail("raw mode re-entry", errno));
        }
    }

private:
    bool wait_descriptors(std::int64_t timeout_ms, bool include_resize) {
        require_acquired("wait_for_event");
        if (timeout_ms < 0) {
            throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                               "read wait timeout must not be negative");
        }
        const auto deadline = std::chrono::steady_clock::now() +
                              std::chrono::milliseconds(timeout_ms);
        while (true) {
            const auto now = std::chrono::steady_clock::now();
            const auto remaining =
                std::chrono::duration_cast<std::chrono::milliseconds>(deadline -
                                                                       now)
                    .count();
            const int bounded = static_cast<int>(std::min<std::int64_t>(
                std::max<std::int64_t>(remaining, 0),
                std::numeric_limits<int>::max()));
            std::array<struct pollfd, 4> descriptors{};
            descriptors[0].fd = input_fd_;
            descriptors[0].events = POLLIN;
            descriptors[1].fd = include_resize ? resize_pipe_[0] : -1;
            descriptors[1].events = include_resize ? POLLIN : 0;
            descriptors[2].fd = include_resize ? control_pipe_[0] : -1;
            descriptors[2].events = include_resize ? POLLIN : 0;
            // PORT-012: the suspension self-pipe rides the runtime wait too,
            // so a stop/continue wakes the poll loop exactly like a resize.
            descriptors[3].fd = include_resize ? suspend_pipe_[0] : -1;
            descriptors[3].events = include_resize ? POLLIN : 0;
            const nfds_t count = include_resize ? 4 : 1;
            const int result = ::poll(descriptors.data(), count, bounded);
            if (result > 0) {
                if ((descriptors[0].revents & POLLNVAL) != 0 ||
                    (descriptors[1].revents & POLLNVAL) != 0 ||
                    (descriptors[2].revents & POLLNVAL) != 0 ||
                    (descriptors[3].revents & POLLNVAL) != 0) {
                    throw BackendError(BackendErrorKind::Fatal,
                                       "wait_for_event",
                                       "terminal input descriptor is invalid");
                }
                return (descriptors[0].revents &
                        (POLLIN | POLLHUP | POLLERR)) != 0 ||
                       (descriptors[1].revents &
                        (POLLIN | POLLHUP | POLLERR)) != 0 ||
                       (descriptors[2].revents &
                        (POLLIN | POLLHUP | POLLERR)) != 0 ||
                       (descriptors[3].revents &
                        (POLLIN | POLLHUP | POLLERR)) != 0;
            }
            if (result == 0) {
                return false;
            }
            if (errno != EINTR) {
                throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                                   error_detail("terminal input wait", errno));
            }
        }
    }
    void require_acquired(const char* operation) const {
        if (!acquired_) {
            throw BackendError(BackendErrorKind::Fatal, operation,
                               "terminal transport is not acquired");
        }
    }

    void rollback_partial() noexcept {
        restore_input();
        rollback_terminal_hooks();
    }

    int input_fd_ = -1;
    int output_fd_ = -1;
    int terminal_output_ = -1;
    int saved_input_flags_ = 0;
    struct termios saved_termios_ {};
    int resize_pipe_[2] = {-1, -1};
    int control_pipe_[2] = {-1, -1};
    int suspend_pipe_[2] = {-1, -1};
    std::size_t signal_slot_ = kMaxPhysicalTerminals;
    bool termios_changed_ = false;
    bool input_flags_changed_ = false;
    bool allow_terminal_signals_ = true;
    bool acquired_ = false;
};

} // namespace

std::unique_ptr<TerminalTransport> make_posix_terminal_transport() {
    return make_posix_terminal_transport_for_fds(STDIN_FILENO, STDOUT_FILENO);
}

std::unique_ptr<TerminalTransport> make_native_terminal_transport() {
    return make_posix_terminal_transport();
}

std::unique_ptr<TerminalTransport>
make_native_terminal_transport(bool allow_terminal_signals) {
    return make_posix_terminal_transport_for_fds(STDIN_FILENO,
                                                 STDOUT_FILENO,
                                                 allow_terminal_signals);
}

std::unique_ptr<TerminalTransport> make_posix_terminal_transport_for_fds(
    int input_fd, int output_fd, bool allow_terminal_signals) {
    return std::make_unique<PosixTerminalTransport>(
        input_fd, output_fd, allow_terminal_signals);
}

PosixBackgroundStopHook set_posix_background_stop_hook(PosixBackgroundStopHook hook) {
    return std::exchange(g_complete_background_stop, hook);
}

NativeTerminalInspection
inspect_posix_terminal_fds(int input_fd, int output_fd, EnvHints environment) {
    NativeTerminalInspection inspection;
    inspection.input_is_terminal = ::isatty(input_fd) == 1;
    inspection.output_is_terminal = ::isatty(output_fd) == 1;

    struct winsize terminal_size {};
    if ((inspection.output_is_terminal &&
         ::ioctl(output_fd, TIOCGWINSZ, &terminal_size) == 0) ||
        (inspection.input_is_terminal &&
         ::ioctl(input_fd, TIOCGWINSZ, &terminal_size) == 0)) {
        if (terminal_size.ws_col != 0 && terminal_size.ws_row != 0) {
            inspection.size =
                Size{static_cast<std::int32_t>(terminal_size.ws_col),
                     static_cast<std::int32_t>(terminal_size.ws_row)};
        }
    }

    DiscoveryRequest request;
    request.env = std::move(environment);
    if (inspection.output_is_terminal) {
        request.terminfo = read_posix_terminfo_hints(output_fd);
    }
    request.size = inspection.size;
    request.backend_name = "ansi-vt";
    request.backend_version = "1.0";
    request.platform_source = "terminfo";
    request.terminal_cache_key = request.env.term.value_or("posix-terminal");
    inspection.capabilities = discover_profile(request);

    const bool dumb = request.env.term == std::optional<std::string>{"dumb"};
    inspection.interactive = inspection.input_is_terminal &&
                             inspection.output_is_terminal && !dumb &&
                             inspection.capabilities.output.cursor_control;
    if (!inspection.input_is_terminal || !inspection.output_is_terminal) {
        inspection.detail =
            "standard input and output are not both terminal devices";
    } else if (dumb) {
        inspection.detail = "TERM=dumb disables interactive terminal mode";
    } else if (!inspection.capabilities.output.cursor_control) {
        inspection.detail = "cursor addressing is unavailable";
    } else {
        inspection.detail = "interactive ANSI/VT terminal is available";
    }

    inspection.backends.push_back(
        BackendAvailability{"headless", true, true,
                            "always available without terminal acquisition"});
    inspection.backends.push_back(BackendAvailability{
        "ansi-vt", true, inspection.interactive, inspection.detail});
    return inspection;
}

NativeTerminalInspection inspect_native_terminal_environment() {
    return inspect_posix_terminal_fds(STDIN_FILENO, STDOUT_FILENO,
                                      EnvHints::from_process_env());
}

} // namespace avui::backend::ansi_vt

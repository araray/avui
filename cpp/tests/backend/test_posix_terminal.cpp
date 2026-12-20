#include <gtest/gtest.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstring>
#include <cstdlib>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <fcntl.h>
#include <future>
#include <poll.h>
#include <pty.h>
#include <sys/ioctl.h>
#include <sys/wait.h>
#include <termios.h>
#include <thread>
#include <unistd.h>

#include "posix_terminal.hpp"

#include <avui/backend/ansi_vt.hpp>
#include <avui/backend/backend.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/session.hpp>

namespace avui::backend::ansi_vt {
namespace {

class PtyPair {
public:
    explicit PtyPair(unsigned short columns = 80, unsigned short rows = 24) {
        struct winsize size {};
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

    PtyPair(const PtyPair&) = delete;
    PtyPair& operator=(const PtyPair&) = delete;

    int master() const { return master_; }
    int slave() const { return slave_; }

private:
    int master_ = -1;
    int slave_ = -1;
};

class ScopedTerm {
public:
    explicit ScopedTerm(const char* value) {
        if (const char* previous = std::getenv("TERM")) {
            previous_ = previous;
        }
        ::setenv("TERM", value, 1);
    }

    ~ScopedTerm() {
        if (previous_.has_value()) {
            ::setenv("TERM", previous_->c_str(), 1);
        } else {
            ::unsetenv("TERM");
        }
    }

private:
    std::optional<std::string> previous_;
};

volatile std::sig_atomic_t g_previous_handler_called = 0;
volatile std::sig_atomic_t g_previous_interrupt_called = 0;
volatile std::sig_atomic_t g_previous_quit_called = 0;
volatile std::sig_atomic_t g_previous_stop_called = 0;
volatile std::sig_atomic_t g_previous_continue_called = 0;

void previous_resize_handler(int) { g_previous_handler_called = 1; }
void previous_interrupt_handler(int) { g_previous_interrupt_called = 1; }
void previous_quit_handler(int) { g_previous_quit_called = 1; }
void previous_stop_handler(int) { g_previous_stop_called = 1; }
void previous_continue_handler(int) { g_previous_continue_called = 1; }

// PORT-012 test seam: records the stop handoff without really stopping.
volatile std::sig_atomic_t g_stop_hook_calls = 0;
void recording_stop_hook() { ++g_stop_hook_calls; }

class StopHookGuard {
public:
    explicit StopHookGuard(PosixBackgroundStopHook hook) {
        previous_ = set_posix_background_stop_hook(hook);
    }
    ~StopHookGuard() { (void)set_posix_background_stop_hook(previous_); }
    StopHookGuard(const StopHookGuard&) = delete;
    StopHookGuard& operator=(const StopHookGuard&) = delete;

private:
    PosixBackgroundStopHook previous_ = nullptr;
};

// Bounded marker read: appends until `needle` shows up or the deadline
// passes; never blocks unboundedly and never splits a read on EINTR.
std::string read_bounded(int fd, std::string_view needle, int timeout_ms) {
    const int flags = ::fcntl(fd, F_GETFL);
    if (flags >= 0) {
        (void)::fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    }
    std::string observed;
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::milliseconds(timeout_ms);
    char buffer[4096];
    while (observed.find(needle) == std::string::npos) {
        const auto now = std::chrono::steady_clock::now();
        if (now >= deadline) {
            ADD_FAILURE() << "marker " << needle
                           << " never arrived: " << observed;
            break;
        }
        const ssize_t count = ::read(fd, buffer, sizeof(buffer));
        if (count > 0) {
            observed.append(buffer, static_cast<std::size_t>(count));
            continue;
        }
        if (count < 0 && errno == EINTR) {
            continue;
        }
        if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd descriptor {};
            descriptor.fd = fd;
            descriptor.events = POLLIN;
            const int remaining = static_cast<int>(
                std::chrono::duration_cast<std::chrono::milliseconds>(
                    deadline - now)
                    .count());
            (void)::poll(&descriptor, 1, std::max(remaining, 0));
            continue;
        }
        ADD_FAILURE() << "pty closed before " << needle
                      << " arrived: " << observed;
        break;
    }
    return observed;
}

// Bounded waitpid: polls with WNOHANG until the deadline, then kills. The
// final blocking wait is safe because the child is dead by then.
int reap_bounded(pid_t pid, int timeout_ms) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::milliseconds(timeout_ms);
    while (std::chrono::steady_clock::now() < deadline) {
        int status = 0;
        const pid_t reaped = ::waitpid(pid, &status, WNOHANG);
        if (reaped == pid) {
            return status;
        }
        if (reaped < 0 && errno == ECHILD) {
            return 0;
        }
        struct pollfd idle {};
        (void)::poll(&idle, 0, 2);
    }
    (void)::kill(pid, SIGKILL);
    int status = 0;
    while (::waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    return status;
}

// Forked-relay cleanup: the worker dies first — killing the relay alone
// would orphan the worker's process group and let it linger. SIGCONT
// precedes SIGKILL so a still-stopped worker wakes before the kill.
class ChildCleanup {
public:
    explicit ChildCleanup(pid_t relay_pid) : relay_pid_(relay_pid) {}
    ~ChildCleanup() {
        if (worker_pid_ > 0) {
            for (int signal_number : {SIGCONT, SIGKILL}) {
                if (::killpg(worker_pid_, signal_number) != 0 &&
                    errno == ESRCH) {
                    break;
                }
            }
        }
        if (relay_pid_ > 0) {
            for (int signal_number : {SIGCONT, SIGKILL}) {
                if (::kill(relay_pid_, signal_number) != 0 &&
                    errno == ESRCH) {
                    break;
                }
            }
            int status = 0;
            while (::waitpid(relay_pid_, &status, 0) < 0 && errno == EINTR) {
            }
        }
    }
    ChildCleanup(const ChildCleanup&) = delete;
    ChildCleanup& operator=(const ChildCleanup&) = delete;

    void set_worker_pid(pid_t pid) { worker_pid_ = pid; }
    void disarm() {
        worker_pid_ = 0;
        relay_pid_ = 0;
    }

private:
    pid_t worker_pid_ = 0;
    pid_t relay_pid_ = 0;
};

std::string drain_fd(int fd) {
    const int flags = ::fcntl(fd, F_GETFL);
    if (flags < 0 || ::fcntl(fd, F_SETFL, flags | O_NONBLOCK) < 0) {
        throw std::runtime_error("failed to make PTY master non-blocking");
    }
    std::string output;
    char buffer[4096];
    while (true) {
        const ssize_t count = ::read(fd, buffer, sizeof(buffer));
        if (count > 0) {
            output.append(buffer, static_cast<std::size_t>(count));
        } else if (count < 0 && errno == EINTR) {
            continue;
        } else if (count < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            break;
        } else {
            break;
        }
    }
    return output;
}

// Small VT state machine for the backend's conformance subset: absolute CUP,
// private modes, SGR/cursor-shape ignores, and OSC skipping. It validates the
// resulting terminal state instead of comparing only an opaque byte string.
class TestVtScreen {
public:
    TestVtScreen(int width, int height)
        : width_(width), height_(height),
          cells_(static_cast<std::size_t>(height),
                 std::string(static_cast<std::size_t>(width), ' ')) {}

    void feed(std::string_view bytes) {
        std::size_t offset = 0;
        while (offset < bytes.size()) {
            if (bytes[offset] != '\x1b') {
                const unsigned char byte =
                    static_cast<unsigned char>(bytes[offset++]);
                if (byte >= 0x20 && byte <= 0x7E && x_ >= 0 && x_ < width_ &&
                    y_ >= 0 && y_ < height_) {
                    cells_[static_cast<std::size_t>(y_)]
                          [static_cast<std::size_t>(x_++)] =
                        static_cast<char>(byte);
                }
                continue;
            }
            if (offset + 1 >= bytes.size()) {
                break;
            }
            if (bytes[offset + 1] == '[') {
                std::size_t final = offset + 2;
                while (final < bytes.size()) {
                    const unsigned char byte =
                        static_cast<unsigned char>(bytes[final]);
                    if (byte >= 0x40 && byte <= 0x7E) {
                        break;
                    }
                    ++final;
                }
                if (final >= bytes.size()) {
                    break;
                }
                apply_csi(bytes.substr(offset + 2, final - offset - 2),
                          bytes[final]);
                offset = final + 1;
                continue;
            }
            if (bytes[offset + 1] == ']') {
                const std::size_t end = bytes.find("\x1b\\", offset + 2);
                if (end == std::string_view::npos) {
                    break;
                }
                offset = end + 2;
                continue;
            }
            offset += 2; // DECSC/DECRC and other two-byte controls
        }
    }

    char cell(int x, int y) const {
        return cells_[static_cast<std::size_t>(y)]
                     [static_cast<std::size_t>(x)];
    }
    Point cursor() const { return Point{x_, y_}; }
    bool alternate_screen() const { return alternate_screen_; }
    bool cursor_visible() const { return cursor_visible_; }

private:
    void apply_csi(std::string_view params, char final) {
        if (final == 'H') {
            const std::size_t separator = params.find(';');
            if (separator != std::string_view::npos) {
                y_ = std::stoi(std::string(params.substr(0, separator))) - 1;
                x_ = std::stoi(std::string(params.substr(separator + 1))) - 1;
            }
        } else if ((final == 'h' || final == 'l') && !params.empty() &&
                   params.front() == '?') {
            const std::string mode(params.substr(1));
            if (mode == "1049") {
                alternate_screen_ = final == 'h';
            } else if (mode == "25") {
                cursor_visible_ = final == 'h';
            }
        }
    }

    int width_ = 0;
    int height_ = 0;
    int x_ = 0;
    int y_ = 0;
    bool alternate_screen_ = false;
    bool cursor_visible_ = true;
    std::vector<std::string> cells_;
};

class RuntimeTextRoot final : public ::avui::render::Paintable {
public:
    Size measure(Size available) override { return available; }
    void arrange(Rect final_rect) override { rect_ = final_rect; }
    void paint(::avui::Painter& painter) const override {
        painter.write_text(rect_.origin, "R", Style{});
    }

private:
    Rect rect_;
};

TEST(PosixTerminalTransport, DoctorInspectionIsTypedAndSideEffectFree) {
    ScopedTerm term("xterm-256color");
    PtyPair pty(91, 27);
    struct termios before {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &before), 0);
    const int flags_before = ::fcntl(pty.slave(), F_GETFL);
    ASSERT_GE(flags_before, 0);

    EnvHints environment;
    environment.term = "xterm-256color";
    environment.lang = "C.UTF-8";
    const NativeTerminalInspection inspection = inspect_posix_terminal_fds(
        pty.slave(), pty.slave(), std::move(environment));

    EXPECT_TRUE(inspection.input_is_terminal);
    EXPECT_TRUE(inspection.output_is_terminal);
    EXPECT_TRUE(inspection.interactive);
    EXPECT_EQ(inspection.size, (Size{91, 27}));
    EXPECT_EQ(inspection.capabilities.backend.name, "ansi-vt");
    EXPECT_EQ(inspection.capabilities.size, (Size{91, 27}));
    ASSERT_EQ(inspection.backends.size(), 2u);
    EXPECT_EQ(inspection.backends[0].name, "headless");
    EXPECT_TRUE(inspection.backends[0].usable);
    EXPECT_EQ(inspection.backends[1].name, "ansi-vt");
    EXPECT_TRUE(inspection.backends[1].usable);

    struct termios after {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &after), 0);
    EXPECT_EQ(after.c_iflag, before.c_iflag);
    EXPECT_EQ(after.c_oflag, before.c_oflag);
    EXPECT_EQ(after.c_cflag, before.c_cflag);
    EXPECT_EQ(after.c_lflag, before.c_lflag);
    EXPECT_EQ(after.c_cc[VMIN], before.c_cc[VMIN]);
    EXPECT_EQ(after.c_cc[VTIME], before.c_cc[VTIME]);
    EXPECT_EQ(::fcntl(pty.slave(), F_GETFL), flags_before);
}

TEST(PosixTerminalTransport, AcquireEntersRawModeAndReleaseRestoresExactly) {
    PtyPair pty(97, 31);
    struct termios before {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &before), 0);
    const int flags_before = ::fcntl(pty.slave(), F_GETFL);
    ASSERT_GE(flags_before, 0);

    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    EXPECT_FALSE(terminal->acquired());
    terminal->acquire();
    EXPECT_TRUE(terminal->acquired());
    EXPECT_EQ(terminal->query_size(), (Size{97, 31}));

    struct termios raw {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &raw), 0);
    EXPECT_EQ(raw.c_lflag & (ECHO | ICANON | ISIG | IEXTEN), 0u);
    EXPECT_EQ(raw.c_oflag & OPOST, 0u);
    EXPECT_EQ(raw.c_cc[VMIN], 1);
    EXPECT_EQ(raw.c_cc[VTIME], 0);
    EXPECT_NE(::fcntl(pty.slave(), F_GETFL) & O_NONBLOCK, 0);

    terminal->release();
    terminal->release(); // restoration is idempotent
    EXPECT_FALSE(terminal->acquired());

    struct termios after {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &after), 0);
    EXPECT_EQ(after.c_iflag, before.c_iflag);
    EXPECT_EQ(after.c_oflag, before.c_oflag);
    EXPECT_EQ(after.c_cflag, before.c_cflag);
    EXPECT_EQ(after.c_lflag, before.c_lflag);
    EXPECT_EQ(after.c_cc[VMIN], before.c_cc[VMIN]);
    EXPECT_EQ(after.c_cc[VTIME], before.c_cc[VTIME]);
    EXPECT_EQ(::fcntl(pty.slave(), F_GETFL), flags_before);
}

TEST(PosixTerminalTransport, NonBlockingInputAndCompleteOutputUseThePty) {
    PtyPair pty;
    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    terminal->acquire();

    EXPECT_EQ(terminal->read(64).status, ReadStatus::WouldBlock);
    EXPECT_FALSE(terminal->wait_readable(0));
    ASSERT_EQ(::write(pty.master(), "abc", 3), 3);
    EXPECT_TRUE(terminal->wait_readable(10));
    const ReadResult input = terminal->read(64);
    EXPECT_EQ(input.status, ReadStatus::Data);
    EXPECT_EQ(input.bytes, "abc");

    const std::string output = "\x1b[2;3Hhello";
    EXPECT_TRUE(terminal->write_all(output));
    std::string observed(output.size(), '\0');
    ASSERT_EQ(::read(pty.master(), observed.data(), observed.size()),
              static_cast<ssize_t>(observed.size()));
    EXPECT_EQ(observed, output);
}

TEST(PosixTerminalTransport, SigwinchHandlerOnlyQueuesAndDrainCoalesces) {
    PtyPair pty;
    struct sigaction previous_action {};
    previous_action.sa_handler = previous_resize_handler;
    ::sigemptyset(&previous_action.sa_mask);
    struct sigaction original_action {};
    ASSERT_EQ(::sigaction(SIGWINCH, &previous_action, &original_action), 0);

    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    terminal->acquire();
    EXPECT_FALSE(terminal->consume_resize_notification());
    ASSERT_EQ(::raise(SIGWINCH), 0);
    ASSERT_EQ(::raise(SIGWINCH), 0);
    EXPECT_TRUE(terminal->wait_for_activity(10));
    EXPECT_TRUE(terminal->consume_resize_notification());
    EXPECT_FALSE(terminal->consume_resize_notification());
    EXPECT_EQ(g_previous_handler_called, 0);

    terminal->release();
    ASSERT_EQ(::raise(SIGWINCH), 0);
    EXPECT_EQ(g_previous_handler_called, 1);
    ASSERT_EQ(::sigaction(SIGWINCH, &original_action, nullptr), 0);
    g_previous_handler_called = 0;
}

TEST(PosixTerminalTransport, ControlSignalsQueueInOrderAndRestoreHostHandlers) {
    PtyPair pty;
    struct sigaction interrupt_action {};
    interrupt_action.sa_handler = previous_interrupt_handler;
    ::sigemptyset(&interrupt_action.sa_mask);
    struct sigaction quit_action {};
    quit_action.sa_handler = previous_quit_handler;
    ::sigemptyset(&quit_action.sa_mask);
    struct sigaction original_interrupt {};
    struct sigaction original_quit {};
    ASSERT_EQ(::sigaction(SIGINT, &interrupt_action, &original_interrupt), 0);
    ASSERT_EQ(::sigaction(SIGQUIT, &quit_action, &original_quit), 0);

    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    terminal->acquire();
    EXPECT_EQ(terminal->consume_control_notification(), TerminalControl::None);
    EXPECT_EQ(::raise(SIGINT), 0);
    EXPECT_EQ(::raise(SIGQUIT), 0);
    EXPECT_EQ(::raise(SIGINT), 0);
    EXPECT_TRUE(terminal->wait_for_activity(10));
    EXPECT_EQ(terminal->consume_control_notification(),
              TerminalControl::Interrupt);
    EXPECT_EQ(terminal->consume_control_notification(), TerminalControl::Quit);
    EXPECT_EQ(terminal->consume_control_notification(),
              TerminalControl::Interrupt);
    EXPECT_EQ(terminal->consume_control_notification(), TerminalControl::None);
    EXPECT_EQ(g_previous_interrupt_called, 0);
    EXPECT_EQ(g_previous_quit_called, 0);

    terminal->release();
    EXPECT_EQ(::raise(SIGINT), 0);
    EXPECT_EQ(::raise(SIGQUIT), 0);
    EXPECT_EQ(g_previous_interrupt_called, 1);
    EXPECT_EQ(g_previous_quit_called, 1);
    EXPECT_EQ(::sigaction(SIGINT, &original_interrupt, nullptr), 0);
    EXPECT_EQ(::sigaction(SIGQUIT, &original_quit, nullptr), 0);
    g_previous_interrupt_called = 0;
    g_previous_quit_called = 0;
}

TEST(PosixTerminalTransport, SamePhysicalTerminalCannotBeAcquiredTwice) {
    PtyPair pty;
    auto first =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    auto second =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    first->acquire();
    try {
        second->acquire();
        FAIL() << "duplicate acquisition should fail";
    } catch (const BackendError& error) {
        EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
        EXPECT_EQ(error.operation(), "initialize");
    }
    first->release();
    EXPECT_NO_THROW(second->acquire());
}

TEST(PosixTerminalTransport, TerminfoObservationsStayInsideBackendTarget) {
    ScopedTerm term("xterm-256color");
    PtyPair pty;
    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    terminal->acquire();
    const TerminfoHints hints = terminal->terminfo_hints();
#if AVUI_TEST_HAS_TERMINFO
    EXPECT_TRUE(hints.available);
    ASSERT_TRUE(hints.colors.has_value());
    EXPECT_GE(*hints.colors, 256);
    EXPECT_EQ(hints.cursor_control, std::optional<bool>{true});
#else
    EXPECT_FALSE(hints.available);
#endif
}

TEST(PosixTerminalTransport, BackpressurePreservesBytesAndStallsAreBounded) {
    PtyPair pty;
    auto transport = make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    transport->acquire();
    std::string frame;
    for (int i = 0; i < 4096; ++i) {
        frame += "\x1b[32mPorto Alegre • Arco\x1b[0m";
    }
    auto reader = std::async(std::launch::async, [&] {
        std::string received;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        const auto deadline = std::chrono::steady_clock::now() +
                              std::chrono::seconds(2);
        while (received.size() < frame.size() &&
               std::chrono::steady_clock::now() < deadline) {
            received += drain_fd(pty.master());
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        return received;
    });
    EXPECT_TRUE(transport->write_all(frame));
    EXPECT_EQ(reader.get(), frame);
    EXPECT_FALSE(transport->write_all(frame));
    transport->release();
}

TEST(PosixTerminalTransport, RejectsNonTerminalsBeforeChangingState) {
    int fds[2] = {-1, -1};
    ASSERT_EQ(::pipe(fds), 0);
    auto terminal = make_posix_terminal_transport_for_fds(fds[0], fds[1]);
    EXPECT_THROW(terminal->acquire(), BackendError);
    EXPECT_FALSE(terminal->acquired());
    ::close(fds[0]);
    ::close(fds[1]);
}

TEST(PosixTerminalTransport, RealBackendEndToEndThroughPtyAndVtParser) {
    ScopedTerm term("xterm-256color");
    PtyPair pty(10, 3);
    struct termios before {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &before), 0);

    VirtualClock clock;
    std::uint64_t sequence = 0;
    AnsiVtBackend::Config config;
    EnvHints env;
    env.term = "xterm-256color";
    env.lang = "C.UTF-8";
    config.environment = env;
    config.color_level_override = ColorLevel::TrueColor;
    AnsiVtBackend backend(
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave()), clock,
        [&sequence] { return ++sequence; }, config);
    EXPECT_EQ(backend.initialize().size, (Size{10, 3}));

    TestVtScreen screen(10, 3);
    screen.feed(drain_fd(pty.master()));
    EXPECT_TRUE(screen.alternate_screen());
    EXPECT_FALSE(screen.cursor_visible());

    Style style;
    style.fg = Color::rgb(4, 5, 6);
    Cell h;
    h.grapheme = "h";
    Cell i;
    i.grapheme = "i";
    backend.begin_transaction();
    backend.write_run(Point{2, 1}, style, {h, i});
    backend.set_cursor(Cursor{Point{4, 2}, CursorShape::Bar, true, false});
    ASSERT_TRUE(backend.commit());
    screen.feed(drain_fd(pty.master()));
    EXPECT_EQ(screen.cell(2, 1), 'h');
    EXPECT_EQ(screen.cell(3, 1), 'i');
    EXPECT_EQ(screen.cursor(), (Point{4, 2}));
    EXPECT_TRUE(screen.cursor_visible());

    ASSERT_EQ(::write(pty.master(), "q", 1), 1);
    const auto input = backend.poll_event();
    ASSERT_TRUE(input.has_value());
    EXPECT_EQ(input->type, "input.text");
    EXPECT_EQ(input->payload["text"], "q");

    struct winsize resized {};
    resized.ws_col = 12;
    resized.ws_row = 4;
    ASSERT_EQ(::ioctl(pty.slave(), TIOCSWINSZ, &resized), 0);
    ASSERT_EQ(::raise(SIGWINCH), 0);
    EXPECT_FALSE(backend.poll_event().has_value());
    clock.advance_ms(kResizeDebounceMs);
    const auto resize_event = backend.poll_event();
    ASSERT_TRUE(resize_event.has_value());
    EXPECT_EQ(resize_event->type, "view.resized");
    EXPECT_EQ(backend.size(), (Size{12, 4}));

    backend.shutdown();
    screen.feed(drain_fd(pty.master()));
    EXPECT_FALSE(screen.alternate_screen());
    EXPECT_TRUE(screen.cursor_visible());
    struct termios after {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &after), 0);
    EXPECT_EQ(after.c_iflag, before.c_iflag);
    EXPECT_EQ(after.c_oflag, before.c_oflag);
    EXPECT_EQ(after.c_cflag, before.c_cflag);
    EXPECT_EQ(after.c_lflag, before.c_lflag);
}

// Exercise the same descriptors as the CLI. Passing pty.slave() as the
// output descriptor directly would hide interference between the guard
// and the terminal transport.
class RedirectStdioToPty {
public:
    explicit RedirectStdioToPty(int fd)
        : out_(::dup(STDOUT_FILENO)), err_(::dup(STDERR_FILENO)) {
        if (out_ < 0 || err_ < 0 || ::dup2(fd, STDOUT_FILENO) < 0 ||
            ::dup2(fd, STDERR_FILENO) < 0) {
            restore();
            throw std::runtime_error("failed to redirect test stdio");
        }
    }
    ~RedirectStdioToPty() { restore(); }
    RedirectStdioToPty(const RedirectStdioToPty&) = delete;
    RedirectStdioToPty& operator=(const RedirectStdioToPty&) = delete;

private:
    void restore() noexcept {
        if (out_ >= 0) {
            (void)::dup2(out_, STDOUT_FILENO);
            ::close(out_);
        }
        if (err_ >= 0) {
            (void)::dup2(err_, STDERR_FILENO);
            ::close(err_);
        }
    }
    int out_;
    int err_;
};

AnsiVtBackend make_stdio_backend(PtyPair& pty, VirtualClock& clock, Application& app) {
    AnsiVtBackend::Config config;
    EnvHints env;
    env.term = "xterm-256color";
    env.lang = "C.UTF-8";
    config.environment = env;
    return AnsiVtBackend(
        make_posix_terminal_transport_for_fds(pty.slave(), STDOUT_FILENO),
        clock, [&app] { return app.next_sequence(); }, config);
}

TEST(PosixTerminalTransport, CaptureKeepsDiagnosticsOffScreenWithoutEscalation) {
    ScopedTerm term("xterm-256color");
    PtyPair pty(8, 3);
    VirtualClock clock;
    Application app("pty-capture", clock);
    TestVtScreen screen(8, 3);
    using Record = ::avui::runtime::StdioCaptureRecord;
    std::promise<Record> first_record;
    auto delivered = first_record.get_future();
    std::vector<Record> retained;
    std::string bytes;
    bool wrote = false;
    bool running = false;
    bool released = false;
    {
        RedirectStdioToPty redirect(pty.slave());
        auto backend = make_stdio_backend(pty, clock, app);
        ::avui::render::FramePipeline pipeline(backend, clock);
        RuntimeTextRoot root;
        pipeline.mount_ref("root", &root);
        RuntimeSessionConfig options;
        options.capture_stdio = true;
        options.stdio_diagnostic_sink = [&](const Record& record) {
            if (record.sequence == 0) {
                first_record.set_value(record);
            }
        };
        RuntimeSession session(app, backend, pipeline, options);
        session.start();
        // The descriptor reader delivers complete lines while live and
        // flushes the unterminated tail when restoration closes the pipe.
        constexpr std::string_view stray = "UNROUTED\nPENDING";
        wrote = ::write(STDERR_FILENO, stray.data(), stray.size()) ==
                static_cast<ssize_t>(stray.size());
        const bool received = delivered.wait_for(std::chrono::seconds(3)) ==
                              std::future_status::ready;
        pipeline.invalidate_all();
        clock.advance_ms(50);
        running = received && session.run_cycle().frame_committed &&
                  session.stdio_capture_active() && app.state() == AppState::RUNNING;
        bytes = drain_fd(pty.master());
        (void)session.request_shutdown("done");
        (void)session.run_cycle();
        retained = session.stdio_diagnostics();
        released = !session.stdio_capture_active() && session.stdio_writes() == 2 &&
                   session.stdio_diagnostics_dropped() == 0;
    }
    ASSERT_TRUE(wrote);
    ASSERT_TRUE(running);
    EXPECT_TRUE(released);
    EXPECT_EQ(app.state(), AppState::TERMINATED);
    ASSERT_EQ(retained.size(), 2u);
    EXPECT_EQ(retained.front().text, "UNROUTED");
    EXPECT_EQ(retained.back().text, "PENDING");
    EXPECT_EQ(retained.front().attribution, "pty-capture");
    EXPECT_EQ(delivered.get().stream, ::avui::runtime::StdioStream::Stderr);
    screen.feed(bytes);
    EXPECT_EQ(screen.cell(0, 0), 'R');
    const auto cleanup = drain_fd(pty.master());
    EXPECT_EQ((bytes + cleanup).find("UNROUTED"), std::string::npos);
    EXPECT_EQ((bytes + cleanup).find("PENDING"), std::string::npos);
    screen.feed(cleanup);
    EXPECT_FALSE(screen.alternate_screen());
    EXPECT_TRUE(screen.cursor_visible());
}

TEST(PosixTerminalTransport, StrictStdioOwnFramesPassAndStrayWritesEscalate) {
    ScopedTerm term("xterm-256color");
    for (int descriptor : {STDOUT_FILENO, STDERR_FILENO}) {
        SCOPED_TRACE(descriptor);
        PtyPair pty(8, 3);
        struct termios before {};
        ASSERT_EQ(::tcgetattr(pty.slave(), &before), 0);
        VirtualClock clock;
        Application app("pty-strict", clock);
        TestVtScreen screen(8, 3);
        bool painted = false;
        bool guarded = false;
        bool released = false;
        bool wrote = false;
        std::string bytes;
        std::string code;
        {
            RedirectStdioToPty redirect(pty.slave());
            auto backend = make_stdio_backend(pty, clock, app);
            ::avui::render::FramePipeline pipeline(backend, clock);
            RuntimeTextRoot root;
            pipeline.mount_ref("root", &root);
            RuntimeSessionConfig options;
            options.strict_stdio = true;
            RuntimeSession session(app, backend, pipeline, options);
            session.start();
            guarded = session.stdio_capture_active();
            bytes = drain_fd(pty.master());
            screen.feed(bytes);
            painted = screen.alternate_screen() && screen.cell(0, 0) == 'R';
            // A direct descriptor leak must fail on the application writer
            // thread, without the payload ever reaching the VT parser.
            constexpr std::string_view stray = "UNROUTED\n";
            wrote = ::write(descriptor, stray.data(), stray.size()) ==
                    static_cast<ssize_t>(stray.size());
            const auto deadline = std::chrono::steady_clock::now() +
                                  std::chrono::seconds(3);
            try {
                while (std::chrono::steady_clock::now() < deadline) {
                    if (app.queue().depth(Lane::Lifecycle)) {
                        (void)session.run_cycle();
                    } else {
                        std::this_thread::sleep_for(std::chrono::milliseconds(1));
                    }
                }
            } catch (const ::avui::Error& violation) {
                code = std::string(violation.code());
            }
            released = !session.stdio_capture_active();
        }
        EXPECT_TRUE(guarded);
        EXPECT_TRUE(painted);
        EXPECT_TRUE(wrote);
        EXPECT_EQ(code, "runtime.strict_stdio_write");
        EXPECT_TRUE(released);
        EXPECT_EQ(app.state(), AppState::TERMINATED);
        const auto cleanup = drain_fd(pty.master());
        screen.feed(cleanup);
        EXPECT_EQ((bytes + cleanup).find("UNROUTED"), std::string::npos);
        EXPECT_FALSE(screen.alternate_screen());
        EXPECT_TRUE(screen.cursor_visible());
        struct termios after {};
        ASSERT_EQ(::tcgetattr(pty.slave(), &after), 0);
        EXPECT_EQ(before.c_iflag, after.c_iflag);
        EXPECT_EQ(before.c_oflag, after.c_oflag);
        EXPECT_EQ(before.c_cflag, after.c_cflag);
        EXPECT_EQ(before.c_lflag, after.c_lflag);
    }
}

TEST(PosixTerminalTransport, RuntimeSessionOwnsRealPtyLoopAndRestoration) {
    ScopedTerm term("xterm-256color");
    PtyPair pty(8, 3);
    struct termios before {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &before), 0);

    VirtualClock clock;
    Application app("pty-runtime", clock);
    AnsiVtBackend::Config config;
    EnvHints env;
    env.term = "xterm-256color";
    env.lang = "C.UTF-8";
    config.environment = env;
    AnsiVtBackend backend(
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave()), clock,
        [&app] { return app.next_sequence(); }, config);
    ::avui::render::FramePipeline pipeline(backend, clock);
    RuntimeTextRoot root;
    pipeline.mount_ref("root", &root);
    RuntimeSession session(app, backend, pipeline);
    std::vector<Event> input;
    session.set_event_handler([&](Event& event) {
        input.push_back(event);
        (void)session.request_shutdown("typed quit");
    });

    session.start();
    TestVtScreen screen(8, 3);
    screen.feed(drain_fd(pty.master()));
    EXPECT_TRUE(screen.alternate_screen());
    EXPECT_EQ(screen.cell(0, 0), 'R');

    ASSERT_EQ(::write(pty.master(), "q", 1), 1);
    EXPECT_TRUE(backend.wait_for_event(10));
    EXPECT_EQ(session.run_cycle().backend_events, 1u);
    ASSERT_EQ(input.size(), 1u);
    EXPECT_EQ(input.front().payload["text"], "q");
    EXPECT_EQ(app.state(), AppState::RUNNING);
    EXPECT_EQ(session.run_cycle().queue_messages, 1u);
    EXPECT_EQ(app.state(), AppState::TERMINATED);

    screen.feed(drain_fd(pty.master()));
    EXPECT_FALSE(screen.alternate_screen());
    EXPECT_TRUE(screen.cursor_visible());
    struct termios after {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &after), 0);
    EXPECT_EQ(after.c_iflag, before.c_iflag);
    EXPECT_EQ(after.c_oflag, before.c_oflag);
    EXPECT_EQ(after.c_cflag, before.c_cflag);
    EXPECT_EQ(after.c_lflag, before.c_lflag);
}

TEST(PosixTerminalTransport, SuspendSignalsQueueInOrderAndRestoreHostHandlers) {
    PtyPair pty;
    struct sigaction stop_action {};
    stop_action.sa_handler = previous_stop_handler;
    ::sigemptyset(&stop_action.sa_mask);
    struct sigaction continue_action {};
    continue_action.sa_handler = previous_continue_handler;
    ::sigemptyset(&continue_action.sa_mask);
    struct sigaction original_stop {};
    struct sigaction original_continue {};
    ASSERT_EQ(::sigaction(SIGTSTP, &stop_action, &original_stop), 0);
    ASSERT_EQ(::sigaction(SIGCONT, &continue_action, &original_continue), 0);

    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    terminal->acquire();
    EXPECT_EQ(terminal->consume_suspend_notification(),
              TerminalSuspension::None);
    ASSERT_EQ(::raise(SIGTSTP), 0);
    ASSERT_EQ(::raise(SIGCONT), 0);
    EXPECT_TRUE(terminal->wait_for_activity(20));
    EXPECT_EQ(terminal->consume_suspend_notification(),
              TerminalSuspension::Stop);
    EXPECT_EQ(terminal->consume_suspend_notification(),
              TerminalSuspension::Continue);
    EXPECT_EQ(terminal->consume_suspend_notification(),
              TerminalSuspension::None);
    EXPECT_EQ(g_previous_stop_called, 0);
    EXPECT_EQ(g_previous_continue_called, 0);

    terminal->release();
    ASSERT_EQ(::raise(SIGTSTP), 0);
    ASSERT_EQ(::raise(SIGCONT), 0);
    EXPECT_EQ(g_previous_stop_called, 1);
    EXPECT_EQ(g_previous_continue_called, 1);
    EXPECT_EQ(::sigaction(SIGTSTP, &original_stop, nullptr), 0);
    EXPECT_EQ(::sigaction(SIGCONT, &original_continue, nullptr), 0);
    g_previous_stop_called = 0;
    g_previous_continue_called = 0;
}

TEST(PosixTerminalTransport, AllowTerminalSignalsFalseKeepsThePairInert) {
    // PORT-012: allow_terminal_signals=false registers the slot with a
    // -1 suspend fd, so the pair never installs and host handlers keep
    // firing — the no-side-effect embedding shape.
    PtyPair pty;
    struct sigaction stop_action {};
    stop_action.sa_handler = previous_stop_handler;
    ::sigemptyset(&stop_action.sa_mask);
    struct sigaction continue_action {};
    continue_action.sa_handler = previous_continue_handler;
    ::sigemptyset(&continue_action.sa_mask);
    struct sigaction original_stop {};
    struct sigaction original_continue {};
    ASSERT_EQ(::sigaction(SIGTSTP, &stop_action, &original_stop), 0);
    ASSERT_EQ(::sigaction(SIGCONT, &continue_action, &original_continue), 0);

    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave(),
                                              /*allow_terminal_signals=*/false);
    terminal->acquire();
    ASSERT_EQ(::raise(SIGTSTP), 0);
    ASSERT_EQ(::raise(SIGCONT), 0);
    EXPECT_EQ(g_previous_stop_called, 1);
    EXPECT_EQ(g_previous_continue_called, 1);
    EXPECT_EQ(terminal->consume_suspend_notification(),
              TerminalSuspension::None);
    terminal->release();
    EXPECT_EQ(::sigaction(SIGTSTP, &original_stop, nullptr), 0);
    EXPECT_EQ(::sigaction(SIGCONT, &original_continue, nullptr), 0);
    g_previous_stop_called = 0;
    g_previous_continue_called = 0;
}

TEST(PosixTerminalTransport, ReleasedTransportLeavesSuspensionWithPreviousHandler) {
    PtyPair pty;
    struct sigaction stop_action {};
    stop_action.sa_handler = previous_stop_handler;
    ::sigemptyset(&stop_action.sa_mask);
    struct sigaction original_stop {};
    ASSERT_EQ(::sigaction(SIGTSTP, &stop_action, &original_stop), 0);

    auto terminal =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    terminal->acquire();
    terminal->release();
    ASSERT_EQ(::raise(SIGTSTP), 0);
    EXPECT_EQ(g_previous_stop_called, 1);
    EXPECT_THROW(terminal->consume_suspend_notification(), BackendError);
    EXPECT_EQ(::sigaction(SIGTSTP, &original_stop, nullptr), 0);
    g_previous_stop_called = 0;
}

TEST(PosixTerminalTransport, NonKittyPtyReceivesNoKittyPush) {
    // BCK-016 over a real PTY: without probe evidence the profile stays
    // LEGACY and set_input_modes writes no kitty push or pop, ever.
    ScopedTerm term("xterm-256color");
    PtyPair pty(10, 3);
    VirtualClock clock;
    std::uint64_t sequence = 0;
    AnsiVtBackend::Config config;
    EnvHints env;
    env.term = "xterm-256color";
    env.lang = "C.UTF-8";
    config.environment = env;
    AnsiVtBackend backend(
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave()),
        clock, [&sequence] { return ++sequence; }, config);
    EXPECT_EQ(backend.initialize().input.keyboard_protocol,
              KeyboardProtocol::Legacy);
    (void)drain_fd(pty.master());

    InputModes requested;
    requested.bracketed_paste = true;
    requested.focus_events = true;
    requested.mouse = MouseMode::Sgr1006;
    requested.keyboard_enhancement = true;
    EXPECT_FALSE(backend.set_input_modes(requested).keyboard_enhancement);
    const std::string drained = drain_fd(pty.master());
    EXPECT_NE(drained.find("\x1b[?2004h"), std::string::npos);
    EXPECT_EQ(drained.find("\x1b[>"), std::string::npos);
    EXPECT_EQ(drained.find("\x1b[<u"), std::string::npos);
    backend.shutdown();
}

TEST(PosixTerminalTransport, StopPumpRestoresCookedAndContinueRenegotiates) {
    // AVUI-PORT-012 in-process leg: the stop pump restores cooked modes,
    // hands the stop to the seamed default disposition, and returns before
    // reading input; the continue pump renegotiates raw modes, re-pushes
    // the negotiated set, and requests full damage. The C++ POSIX
    // transport feeds the normalizer directly — there is no Python-style
    // staging buffer, and both restore_input() and the re-entry flush
    // pending input (TCSAFLUSH), so bytes queued across the cycle
    // cannot survive; fresh input is written after the renegotiation.
    // setupterm() reads the process TERM, so the transport's terminfo
    // layer needs xterm-256color in the environment to affirm cursor
    // addressing (the config EnvHints alone do not reach setupterm).
    ScopedTerm term("xterm-256color");
    PtyPair pty(10, 3);
    struct termios cooked_before {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &cooked_before), 0);
    StopHookGuard guard(recording_stop_hook);

    VirtualClock clock;
    std::uint64_t sequence = 0;
    AnsiVtBackend::Config config;
    EnvHints env;
    env.term = "xterm-256color";
    env.lang = "C.UTF-8";
    config.environment = env;
    config.probe_results.enabled = true;
    config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
    AnsiVtBackend backend(
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave()),
        clock, [&sequence] { return ++sequence; }, config);
    EXPECT_EQ(backend.initialize().input.keyboard_protocol,
              KeyboardProtocol::Kitty);
    (void)drain_fd(pty.master());

    InputModes requested;
    requested.bracketed_paste = true;
    requested.focus_events = true;
    requested.mouse = MouseMode::Sgr1006;
    requested.keyboard_enhancement = true;
    EXPECT_TRUE(backend.set_input_modes(requested).keyboard_enhancement);
    const std::string pushed_block = drain_fd(pty.master());
    EXPECT_NE(pushed_block.find("\x1b[>25u"), std::string::npos);

    ASSERT_EQ(::raise(SIGTSTP), 0);
    EXPECT_TRUE(backend.wait_for_event(100));
    EXPECT_FALSE(backend.poll_event().has_value());
    EXPECT_EQ(g_stop_hook_calls, 1);
    struct termios during_stop {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &during_stop), 0);
    EXPECT_EQ(during_stop.c_iflag, cooked_before.c_iflag);
    EXPECT_EQ(during_stop.c_oflag, cooked_before.c_oflag);
    EXPECT_EQ(during_stop.c_cflag, cooked_before.c_cflag);
    EXPECT_EQ(during_stop.c_lflag, cooked_before.c_lflag);
    EXPECT_EQ(during_stop.c_cc[VMIN], cooked_before.c_cc[VMIN]);
    EXPECT_EQ(during_stop.c_cc[VTIME], cooked_before.c_cc[VTIME]);
    EXPECT_EQ(backend.pending_events(), 0u);
    EXPECT_FALSE(backend.take_full_damage_request());

    ASSERT_EQ(::raise(SIGCONT), 0);
    EXPECT_TRUE(backend.wait_for_event(100));
    EXPECT_FALSE(backend.poll_event().has_value());
    EXPECT_TRUE(backend.take_full_damage_request());
    EXPECT_FALSE(backend.take_full_damage_request());
    struct termios renegotiated {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &renegotiated), 0);
    EXPECT_EQ(renegotiated.c_lflag & (ECHO | ICANON | ISIG | IEXTEN), 0u);
    const std::string renegotiated_block = drain_fd(pty.master());
    EXPECT_NE(renegotiated_block.find(pushed_block), std::string::npos);

    ASSERT_EQ(::write(pty.master(), "z", 1), 1);
    const auto first = backend.poll_event();
    ASSERT_TRUE(first.has_value());
    EXPECT_EQ(first->type, "input.text");
    EXPECT_EQ(first->payload["text"], "z");
    EXPECT_FALSE(backend.poll_event().has_value());
    backend.shutdown();
}

[[noreturn]] void worker_stop_continue_session(int slave_fd) {
    // Worker leg of the relay: the relay process already made the pty the
    // controlling terminal. The worker joins its own process group and
    // makes that group the terminal's foreground group: the relay then
    // counts as a same-session parent OUTSIDE the group — the kernel
    // (kernel/exit.c will_become_orphaned_pgrp) only honors
    // default-action stops for groups kept alive by exactly such a
    // parent — while staying foreground keeps the kernel's job-control
    // signals (SIGTTIN/SIGTTOU) away from the worker's own reads and
    // writes. The worker exits without shutdown() on purpose: the
    // renegotiated raw modes must still be in effect when the test
    // parent asserts them, and the forked throwaway process releases
    // nothing anyway.
    try {
        if (::setpgid(0, 0) != 0) {
            ::_exit(1);
        }
        // A background group's tcsetpgrp() would itself raise SIGTTOU and
        // stop the worker before the handoff lands; ignoring the pair lets
        // the call through, and once foreground the worker never sees them.
        ::signal(SIGTTIN, SIG_IGN);
        ::signal(SIGTTOU, SIG_IGN);
        if (::tcsetpgrp(slave_fd, ::getpid()) != 0) {
            ::_exit(1);
        }
        VirtualClock clock;
        std::uint64_t sequence = 0;
        AnsiVtBackend::Config config;
        EnvHints env;
        env.term = "xterm-256color";
        env.lang = "C.UTF-8";
        config.environment = env;
        config.probe_results.enabled = true;
        config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
        AnsiVtBackend backend(
            make_posix_terminal_transport_for_fds(slave_fd, slave_fd),
            clock, [&sequence] { return ++sequence; }, config);
        if (backend.initialize().input.keyboard_protocol !=
            KeyboardProtocol::Kitty) {
            ::_exit(2);
        }
        InputModes requested;
        requested.bracketed_paste = true;
        requested.focus_events = true;
        requested.mouse = MouseMode::Sgr1006;
        requested.keyboard_enhancement = true;
        if (!backend.set_input_modes(requested).keyboard_enhancement) {
            ::_exit(3);
        }
        const std::string ready =
            "CHILD:READY:" + std::to_string(::getpid()) + "\n";
        if (::write(slave_fd, ready.data(), ready.size()) < 0) {
            ::_exit(4);
        }
        const auto deadline = std::chrono::steady_clock::now() +
                             std::chrono::seconds(30);
        bool resumed = false;
        while (std::chrono::steady_clock::now() < deadline) {
            backend.wait_for_event(200);
            backend.poll_event();
            if (backend.take_full_damage_request()) {
                resumed = true;
                break;
            }
        }
        if (!resumed) {
            ::_exit(5);
        }
        backend.begin_transaction();
        Cell damaged;
        damaged.grapheme = "Z";
        backend.write_run(Point{0, 0}, Style{}, {damaged});
        if (!backend.commit()) {
            ::_exit(6);
        }
        const char* marker = "CHILD:DAMAGED\n";
        if (::write(slave_fd, marker, 13) < 0) {
            ::_exit(7);
        }
        ::_exit(0);
    } catch (...) {
        ::_exit(85);
    }
}

[[noreturn]] void stop_continue_relay(int slave_fd) {
    // Relay leg: makes the pty its controlling terminal, ignores SIGTSTP so
    // a group-directed stop can never take the relay down, and stays awake
    // to report the worker's stop and relay its exit status. The worker
    // runs in its own process group, which this same-session parent
    // keeps non-orphaned.
    try {
        // setsid() returns the new session id on success, -1 on failure.
        if (::setsid() == -1) {
            ::_exit(1);
        }
        if (::ioctl(slave_fd, TIOCSCTTY, 0) != 0) {
            ::_exit(1);
        }
        ::signal(SIGTSTP, SIG_IGN);
        const pid_t worker_pid = ::fork();
        if (worker_pid == 0) {
            worker_stop_continue_session(slave_fd);
        }
        if (worker_pid < 0) {
            ::_exit(1);
        }
        while (true) {
            int status = 0;
            if (::waitpid(worker_pid, &status, WUNTRACED) < 0) {
                ::_exit(1);
            }
            if (WIFSTOPPED(status)) {
                const char* stopped = "CHILD:STOPPED\n";
                if (::write(slave_fd, stopped, 13) < 0) {
                    ::_exit(1);
                }
                continue;
            }
            if (WIFEXITED(status)) {
                ::_exit(WEXITSTATUS(status));
            }
            if (WIFSIGNALED(status)) {
                ::_exit(1);
            }
        }
    } catch (...) {
        ::_exit(1);
    }
}

TEST(PosixTerminalTransport, RealPtyStopContinueRestoresCookedAndRenegotiates) {
    // AVUI-PORT-012 acceptance: a forked worker owning the pty as its
    // controlling terminal is really stopped and continued. The middle
    // relay process owns the session, the worker runs in its own process
    // group, and the relay reports the stop, so the parent can assert the
    // state transitions. Cooked modes are restored on stop; the continue
    // renegotiates raw modes, re-pushes the negotiated mode set, and
    // repaints.
    // The forked relay and worker inherit this environment: setupterm()
    // reads the process TERM, so the worker's initialize() needs
    // xterm-256color there to affirm cursor addressing.
    ScopedTerm term("xterm-256color");
    PtyPair pty(10, 3);
    struct termios cooked_before {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &cooked_before), 0);

    const pid_t relay_pid = ::fork();
    ASSERT_GE(relay_pid, 0);
    if (relay_pid == 0) {
        stop_continue_relay(pty.slave());
    }
    ChildCleanup cleanup(relay_pid);

    const std::string pre =
        read_bounded(pty.master(), "CHILD:READY:", 8000);
    EXPECT_NE(pre.find("\x1b[>25u"), std::string::npos);
    const std::size_t marker_at = pre.find("CHILD:READY:");
    ASSERT_NE(marker_at, std::string::npos);
    std::string digits;
    for (std::size_t i = marker_at + std::strlen("CHILD:READY:");
         i < pre.size() && pre[i] >= '0' && pre[i] <= '9'; ++i) {
        digits.push_back(pre[i]);
    }
    ASSERT_FALSE(digits.empty());
    const pid_t worker_pid = static_cast<pid_t>(std::stoi(digits));
    cleanup.set_worker_pid(worker_pid);

    ASSERT_EQ(::killpg(worker_pid, SIGTSTP), 0);
    // Cooked modes restore the ONLCR bit, so the relay's marker arrives
    // with CRLF; match the payload without the newline.
    (void)read_bounded(pty.master(), "CHILD:STOPPED", 8000);
    struct termios during_stop {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &during_stop), 0);
    EXPECT_EQ(during_stop.c_iflag, cooked_before.c_iflag);
    EXPECT_EQ(during_stop.c_oflag, cooked_before.c_oflag);
    EXPECT_EQ(during_stop.c_cflag, cooked_before.c_cflag);
    EXPECT_EQ(during_stop.c_lflag, cooked_before.c_lflag);
    EXPECT_EQ(during_stop.c_cc[VMIN], cooked_before.c_cc[VMIN]);
    EXPECT_EQ(during_stop.c_cc[VTIME], cooked_before.c_cc[VTIME]);
    (void)drain_fd(pty.master());

    ASSERT_EQ(::killpg(worker_pid, SIGCONT), 0);
    const std::string post =
        read_bounded(pty.master(), "CHILD:DAMAGED", 8000);
    EXPECT_NE(post.find("\x1b[>25u"), std::string::npos);
    EXPECT_NE(post.find("\x1b[?2004h"), std::string::npos);
    EXPECT_NE(post.find("Z"), std::string::npos);
    // The worker exits without shutdown() on purpose, so the
    // renegotiated raw modes persist for this race-free assert.
    struct termios raw_after {};
    ASSERT_EQ(::tcgetattr(pty.slave(), &raw_after), 0);
    EXPECT_EQ(raw_after.c_lflag & (ECHO | ICANON | ISIG | IEXTEN), 0u);

    const int status = reap_bounded(relay_pid, 10000);
    ASSERT_TRUE(WIFEXITED(status));
    EXPECT_EQ(WEXITSTATUS(status), 0);
    cleanup.disarm();
}

} // namespace
} // namespace avui::backend::ansi_vt

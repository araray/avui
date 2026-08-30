#include <gtest/gtest.h>

#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <fcntl.h>
#include <pty.h>
#include <sys/ioctl.h>
#include <termios.h>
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

void previous_resize_handler(int) { g_previous_handler_called = 1; }
void previous_interrupt_handler(int) { g_previous_interrupt_called = 1; }
void previous_quit_handler(int) { g_previous_quit_called = 1; }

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

} // namespace
} // namespace avui::backend::ansi_vt

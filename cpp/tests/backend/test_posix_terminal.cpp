#include <gtest/gtest.h>

#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <memory>
#include <optional>
#include <string>

#include <fcntl.h>
#include <pty.h>
#include <termios.h>
#include <unistd.h>

#include "posix_terminal.hpp"

#include <avui/backend/backend.hpp>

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

void previous_resize_handler(int) { g_previous_handler_called = 1; }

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
    ASSERT_EQ(::write(pty.master(), "abc", 3), 3);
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
    EXPECT_TRUE(terminal->consume_resize_notification());
    EXPECT_FALSE(terminal->consume_resize_notification());
    EXPECT_EQ(g_previous_handler_called, 0);

    terminal->release();
    ASSERT_EQ(::raise(SIGWINCH), 0);
    EXPECT_EQ(g_previous_handler_called, 1);
    ASSERT_EQ(::sigaction(SIGWINCH, &original_action, nullptr), 0);
    g_previous_handler_called = 0;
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

} // namespace
} // namespace avui::backend::ansi_vt

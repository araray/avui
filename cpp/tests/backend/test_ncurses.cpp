// Focused PTY/headless-adapter tests for the ncurses/terminfo backend
// (AVUI-CPP-023/025): terminal acquire/restore, transient signal handling,
// clean frames validated through a VT parser, normalized input/resize,
// Unicode and degraded profiles, typed failure paths, and clean absence.
//
// Two build modes:
//   AVUI_TEST_NCURSES_COMPILED=1  links the real backend (ncursesw found)
//   AVUI_TEST_NCURSES_COMPILED=0  links ncurses_stub.cpp (absence contract)
// AVUI_TEST_NCURSES_WITH_ANSI_VT additionally enables the coexistence test
// proving backend selection/fallback leaves the ANSI/VT backend untouched.
#include <gtest/gtest.h>

#include <algorithm>
#include <cerrno>
#include <clocale>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <pty.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <unistd.h>

#include <avui/backend/ncurses.hpp>
#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>

#if AVUI_TEST_NCURSES_COMPILED && AVUI_TEST_NCURSES_WITH_ANSI_VT
#include "posix_terminal.hpp"

#include <avui/backend/ansi_vt.hpp>
#endif

namespace avui::backend::ncurses {
namespace {

class PtyPair {
public:
  explicit PtyPair(unsigned short columns = 80, unsigned short rows = 24) {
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

  void close_master() {
    if (master_ >= 0) {
      ::close(master_);
      master_ = -1;
    }
  }

private:
  int master_ = -1;
  int slave_ = -1;
};

// Borrowed stream pair over dup'ed PTY slave fds; outlives the backend in
// every fixture below (declared first, destroyed last).
class PtyStreams {
public:
  explicit PtyStreams(unsigned short columns = 80, unsigned short rows = 24)
      : pty_(columns, rows) {
    in_ = ::fdopen(::dup(pty_.slave()), "r");
    out_ = ::fdopen(::dup(pty_.slave()), "w");
    if (in_ == nullptr || out_ == nullptr) {
      throw std::runtime_error("fdopen failed");
    }
  }

  ~PtyStreams() {
    std::fclose(in_);
    std::fclose(out_);
  }

  PtyStreams(const PtyStreams &) = delete;
  PtyStreams &operator=(const PtyStreams &) = delete;

  int master() const { return pty_.master(); }
  int slave() const { return pty_.slave(); }
  std::FILE *in() const { return in_; }
  std::FILE *out() const { return out_; }

  // Simulate terminal disconnect; safe against double-close at teardown.
  void close_master() { pty_.close_master(); }

private:
  PtyPair pty_;
  std::FILE *in_ = nullptr;
  std::FILE *out_ = nullptr;
};

[[maybe_unused]] std::string drain_fd(int fd) {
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
    } else {
      break;
    }
  }
  return output;
}

NcursesBackend::Config pty_config(std::string term = "xterm-256color",
                                  std::string lang = "C.UTF-8") {
  NcursesBackend::Config config;
  config.term = std::move(term);
  EnvHints env;
  env.term = config.term;
  env.lang = std::move(lang);
  config.environment = env;
  return config;
}

class ScopedTerm {
public:
  explicit ScopedTerm(const char *value) {
    if (const char *previous = std::getenv("TERM")) {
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

struct TermiosSnapshot {
  struct termios modes{};
  int flags = -1;
};

TermiosSnapshot snapshot_fd(int fd) {
  TermiosSnapshot snapshot;
  EXPECT_EQ(::tcgetattr(fd, &snapshot.modes), 0);
  snapshot.flags = ::fcntl(fd, F_GETFL);
  EXPECT_GE(snapshot.flags, 0);
  return snapshot;
}

void expect_restored(int fd, const TermiosSnapshot &before) {
  const TermiosSnapshot after = snapshot_fd(fd);
  EXPECT_EQ(after.modes.c_iflag, before.modes.c_iflag);
  EXPECT_EQ(after.modes.c_oflag, before.modes.c_oflag);
  EXPECT_EQ(after.modes.c_cflag, before.modes.c_cflag);
  EXPECT_EQ(after.modes.c_lflag, before.modes.c_lflag);
  EXPECT_EQ(after.modes.c_cc[VMIN], before.modes.c_cc[VMIN]);
  EXPECT_EQ(after.modes.c_cc[VTIME], before.modes.c_cc[VTIME]);
  EXPECT_EQ(after.flags, before.flags);
}

#if AVUI_TEST_NCURSES_COMPILED

volatile std::sig_atomic_t g_previous_resize_called = 0;
volatile std::sig_atomic_t g_previous_interrupt_called = 0;

void previous_resize_handler(int) { g_previous_resize_called = 1; }
void previous_interrupt_handler(int) { g_previous_interrupt_called = 1; }

// VT state machine for the backend's conformance subset: absolute and
// relative cursor motion, CR/LF/BS/TAB, erase operations, private modes
// (1049/25/7), SGR ignores, OSC skipping, and UTF-8 wide cells. Anything
// outside the subset is recorded so clean-frame assertions catch it.
class TestVtScreen {
public:
  TestVtScreen(int width, int height)
      : width_(width), height_(height),
        cells_(static_cast<std::size_t>(height),
               std::vector<std::string>(static_cast<std::size_t>(width), " ")) {
  }

  void feed(std::string_view bytes) {
    std::size_t offset = 0;
    while (offset < bytes.size()) {
      const unsigned char head = static_cast<unsigned char>(bytes[offset]);
      if (head == 0x1B) {
        offset = consume_escape(bytes, offset);
        continue;
      }
      if (head == '\r') {
        x_ = 0;
        ++offset;
        continue;
      }
      if (head == '\n' || head == 0x0B || head == 0x0C) {
        if (y_ + 1 < height_) {
          ++y_;
        }
        ++offset;
        continue;
      }
      if (head == '\b') {
        if (x_ > 0) {
          --x_;
        }
        ++offset;
        continue;
      }
      if (head == '\t') {
        x_ = std::min(width_ - 1, (x_ + 8) / 8 * 8);
        ++offset;
        continue;
      }
      if (head < 0x20 || head == 0x7F) {
        ++offset; // C0/DEL controls with no screen effect here
        continue;
      }
      const text::DecodeResult decoded = text::decode_one(bytes, offset);
      if (decoded.status != text::DecodeStatus::Ok) {
        unhandled_.append("invalid-utf8;");
        ++offset;
        continue;
      }
      offset += decoded.length;
      if (x_ < 0 || x_ >= width_ || y_ < 0 || y_ >= height_) {
        continue;
      }
      std::string cluster(
          bytes.substr(offset - decoded.length, decoded.length));
      const std::uint8_t width = text::code_point_width(decoded.code_point);
      if (width == 0 && x_ > 0) {
        // Zero-width code point (combining mark, joiner): extend the
        // preceding cell's cluster without advancing.
        cells_[static_cast<std::size_t>(y_)]
              [static_cast<std::size_t>(x_ - 1)] += cluster;
        continue;
      }
      cells_[static_cast<std::size_t>(y_)][static_cast<std::size_t>(x_)] =
          std::move(cluster);
      if (width == 2 && x_ + 1 < width_) {
        cells_[static_cast<std::size_t>(y_)][static_cast<std::size_t>(x_ + 1)] =
            "";
      }
      x_ += width == 0 ? 1 : width;
    }
  }

  const std::string &cell(int x, int y) const {
    return cells_[static_cast<std::size_t>(y)][static_cast<std::size_t>(x)];
  }
  Point cursor() const { return Point{x_, y_}; }
  bool alternate_screen() const { return alternate_screen_; }
  bool cursor_visible() const { return cursor_visible_; }
  bool saw_unhandled() const { return !unhandled_.empty(); }
  const std::string &unhandled() const { return unhandled_; }

private:
  std::size_t consume_escape(std::string_view bytes, std::size_t offset) {
    if (offset + 1 >= bytes.size()) {
      return offset + 1;
    }
    const char next = bytes[offset + 1];
    if (next == '[') {
      std::size_t final = offset + 2;
      while (final < bytes.size()) {
        const unsigned char byte = static_cast<unsigned char>(bytes[final]);
        if (byte >= 0x40 && byte <= 0x7E) {
          break;
        }
        ++final;
      }
      if (final >= bytes.size()) {
        return bytes.size();
      }
      apply_csi(bytes.substr(offset + 2, final - offset - 2), bytes[final]);
      return final + 1;
    }
    if (next == ']') {
      const std::size_t st = bytes.find("\x1b\\", offset + 2);
      const std::size_t bel = bytes.find('\a', offset + 2);
      if (st == std::string_view::npos && bel == std::string_view::npos) {
        return bytes.size();
      }
      const std::size_t end = st < bel ? st + 2 : bel + 1;
      return end;
    }
    if (next == '(' || next == ')' || next == '#' || next == '%') {
      return offset + 3; // charset/designate sequences
    }
    if (next == 'M') { // reverse index
      if (y_ > 0) {
        --y_;
      }
      return offset + 2;
    }
    // DECSC/DECRC, DECKPAM/DECKPNM, RIS and other two-byte controls.
    return offset + 2;
  }

  static int param(std::string_view params, std::size_t index, int fallback) {
    std::size_t begin = 0;
    for (std::size_t i = 0; i <= index; ++i) {
      const std::size_t end = params.find(';', begin);
      const std::string_view part = params.substr(
          begin,
          end == std::string_view::npos ? std::string_view::npos : end - begin);
      if (i == index) {
        if (part.empty() || part.front() < '0' || part.front() > '9') {
          return fallback;
        }
        return std::stoi(std::string(part));
      }
      if (end == std::string_view::npos) {
        return fallback;
      }
      begin = end + 1;
    }
    return fallback;
  }

  void erase_line(int from, int to) {
    for (int x = from; x < to && x < width_; ++x) {
      cells_[static_cast<std::size_t>(y_)][static_cast<std::size_t>(x)] = " ";
    }
  }

  void apply_csi(std::string_view params, char final) {
    const bool private_mode =
        !params.empty() && (params.front() == '?' || params.front() == '>');
    switch (final) {
    case 'H':
    case 'f':
      y_ = param(params, 0, 1) - 1;
      x_ = param(params, 1, 1) - 1;
      return;
    case 'G':
    case '`':
      x_ = param(params, 0, 1) - 1;
      return;
    case 'd':
      y_ = param(params, 0, 1) - 1;
      return;
    case 'A':
      y_ = std::max(0, y_ - param(params, 0, 1));
      return;
    case 'B':
      y_ = std::min(height_ - 1, y_ + param(params, 0, 1));
      return;
    case 'C':
      x_ = std::min(width_ - 1, x_ + param(params, 0, 1));
      return;
    case 'D':
      x_ = std::max(0, x_ - param(params, 0, 1));
      return;
    case 'E':
      y_ = std::min(height_ - 1, y_ + param(params, 0, 1));
      x_ = 0;
      return;
    case 'F':
      y_ = std::max(0, y_ - param(params, 0, 1));
      x_ = 0;
      return;
    case 'J': {
      const int mode = param(params, 0, 0);
      if (mode == 2 || mode == 3) {
        for (auto &row : cells_) {
          for (auto &cell : row) {
            cell = " ";
          }
        }
      } else if (mode == 0) {
        erase_line(x_, width_);
        for (int y = y_ + 1; y < height_; ++y) {
          for (auto &cell : cells_[static_cast<std::size_t>(y)]) {
            cell = " ";
          }
        }
      }
      return;
    }
    case 'K': {
      const int mode = param(params, 0, 0);
      if (mode == 0) {
        erase_line(x_, width_);
      } else if (mode == 1) {
        erase_line(0, x_ + 1);
      } else {
        erase_line(0, width_);
      }
      return;
    }
    case 'X':
      erase_line(x_, x_ + param(params, 0, 1));
      return;
    case 'm':
    case 'r':
    case 's':
    case 'u':
    case 'q':
    case 't':
      return; // attributes, margins, save/restore, window ops
    case 'h':
    case 'l':
      if (private_mode) {
        const int mode = param(params.substr(1), 0, 0);
        if (mode == 1049) {
          alternate_screen_ = final == 'h';
          if (final == 'h') {
            for (auto &row : cells_) {
              for (auto &cell : row) {
                cell = " ";
              }
            }
            x_ = 0;
            y_ = 0;
          }
        } else if (mode == 25) {
          cursor_visible_ = final == 'h';
        }
        // Other private modes (7, 1000, 2004, ...) do not change
        // cell contents; they are negotiated, not frame data.
      }
      return;
    default:
      unhandled_ += "csi:";
      unhandled_ += final;
      unhandled_ += ';';
      return;
    }
  }

  int width_ = 0;
  int height_ = 0;
  int x_ = 0;
  int y_ = 0;
  bool alternate_screen_ = false;
  bool cursor_visible_ = true;
  std::vector<std::vector<std::string>> cells_;
  std::string unhandled_;
};

TEST(NcursesBackend, AvailabilityInspectionIsSideEffectFree) {
  PtyPair pty;
  const TermiosSnapshot before = snapshot_fd(pty.slave());
  const char *locale_before = std::setlocale(LC_ALL, nullptr);

  const AvailabilityInfo info = inspect_ncurses_availability();
  EXPECT_EQ(info.name, "ncurses");
  EXPECT_TRUE(info.compiled);
  EXPECT_TRUE(ncurses_backend_compiled());
  EXPECT_FALSE(info.detail.empty());
  EXPECT_EQ(info.usable, ::isatty(STDIN_FILENO) == 1 &&
                             ::isatty(STDOUT_FILENO) == 1 &&
                             std::getenv("TERM") != nullptr);

  expect_restored(pty.slave(), before);
  EXPECT_STREQ(std::setlocale(LC_ALL, nullptr), locale_before);
}

TEST(NcursesBackend, AcquireRestoresTerminalExactlyAndReacquires) {
  PtyStreams streams(97, 31);
  const TermiosSnapshot before = snapshot_fd(streams.slave());
  const char *locale_before = std::setlocale(LC_ALL, nullptr);

  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  const CapabilityProfile &profile = backend.initialize();
  EXPECT_TRUE(backend.initialized());
  EXPECT_EQ(profile.backend.name, "ncurses");
  EXPECT_EQ(profile.size, (Size{97, 31}));
  EXPECT_TRUE(profile.output.cursor_control);
  EXPECT_TRUE(profile.unicode.utf8);

  struct termios active{};
  ASSERT_EQ(::tcgetattr(streams.slave(), &active), 0);
  EXPECT_EQ(active.c_lflag & (ECHO | ICANON | ISIG), 0u);
  EXPECT_NE(::fcntl(streams.slave(), F_GETFL) & O_NONBLOCK, 0);
  (void)drain_fd(streams.master());

  backend.shutdown();
  backend.shutdown(); // idempotent (AVUI-BCK-002)
  EXPECT_TRUE(backend.shutdown_called());
  expect_restored(streams.slave(), before);
  EXPECT_STREQ(std::setlocale(LC_ALL, nullptr), locale_before);

  // Managed suspension (AVUI-RUN-006): the same instance reacquires.
  const CapabilityProfile &resumed = backend.initialize();
  EXPECT_EQ(resumed.size, (Size{97, 31}));
  backend.shutdown();
  expect_restored(streams.slave(), before);
}

TEST(NcursesBackend, SignalHandlersAreTransientAndRestored) {
  PtyStreams streams;
  struct sigaction previous_resize{};
  previous_resize.sa_handler = previous_resize_handler;
  ::sigemptyset(&previous_resize.sa_mask);
  struct sigaction previous_interrupt{};
  previous_interrupt.sa_handler = previous_interrupt_handler;
  ::sigemptyset(&previous_interrupt.sa_mask);
  struct sigaction original_resize{};
  struct sigaction original_interrupt{};
  ASSERT_EQ(::sigaction(SIGWINCH, &previous_resize, &original_resize), 0);
  ASSERT_EQ(::sigaction(SIGINT, &previous_interrupt, &original_interrupt), 0);

  {
    VirtualClock clock;
    std::uint64_t sequence = 0;
    NcursesBackend backend(
        streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
        pty_config());
    backend.initialize();
    ASSERT_EQ(::raise(SIGWINCH), 0);
    ASSERT_EQ(::raise(SIGINT), 0);
    EXPECT_TRUE(backend.wait_for_event(50));
    EXPECT_EQ(g_previous_resize_called, 0);
    EXPECT_EQ(g_previous_interrupt_called, 0);
    backend.shutdown();
  }

  ASSERT_EQ(::raise(SIGWINCH), 0);
  ASSERT_EQ(::raise(SIGINT), 0);
  EXPECT_EQ(g_previous_resize_called, 1);
  EXPECT_EQ(g_previous_interrupt_called, 1);
  ASSERT_EQ(::sigaction(SIGWINCH, &original_resize, nullptr), 0);
  ASSERT_EQ(::sigaction(SIGINT, &original_interrupt, nullptr), 0);
  g_previous_resize_called = 0;
  g_previous_interrupt_called = 0;
}

TEST(NcursesBackend, ControlSignalBecomesNormalizedInput) {
  PtyStreams streams;
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  backend.initialize();

  ASSERT_EQ(::raise(SIGINT), 0);
  ASSERT_TRUE(backend.wait_for_event(50));
  const auto event = backend.poll_event();
  ASSERT_TRUE(event.has_value());
  EXPECT_EQ(event->type, "input.key.pressed");
  EXPECT_EQ(event->payload["key"], "Ctrl+C");
  EXPECT_EQ(event->source, "backend:ncurses");
  EXPECT_EQ(event->modifiers, (std::vector<std::string>{"ctrl"}));
  backend.shutdown();
}

TEST(NcursesBackend, DuplicateAcquisitionFails) {
  PtyStreams first_streams;
  PtyStreams second_streams;
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend first(
      first_streams.in(), first_streams.out(), clock,
      [&sequence] { return ++sequence; }, pty_config());
  NcursesBackend second(
      second_streams.in(), second_streams.out(), clock,
      [&sequence] { return ++sequence; }, pty_config());
  first.initialize();
  try {
    second.initialize();
    FAIL() << "concurrent curses screens must be rejected";
  } catch (const BackendError &error) {
    EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
    EXPECT_EQ(error.operation(), "initialize");
  }
  first.shutdown();
  EXPECT_NO_THROW(second.initialize());
  second.shutdown();
}

TEST(NcursesBackend, CleanFrameThroughPtyAndVtParser) {
  PtyStreams streams(10, 3);
  const TermiosSnapshot before = snapshot_fd(streams.slave());
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  ASSERT_EQ(backend.initialize().size, (Size{10, 3}));

  TestVtScreen screen(10, 3);
  screen.feed(drain_fd(streams.master()));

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
  EXPECT_EQ(backend.commits_attempted(), 1u);
  EXPECT_EQ(backend.commits_succeeded(), 1u);

  screen.feed(drain_fd(streams.master()));
  EXPECT_TRUE(screen.alternate_screen());
  EXPECT_EQ(screen.cell(2, 1), "h");
  EXPECT_EQ(screen.cell(3, 1), "i");
  EXPECT_EQ(screen.cell(0, 0), " ");
  EXPECT_EQ(screen.cursor(), (Point{4, 2}));
  EXPECT_TRUE(screen.cursor_visible());
  EXPECT_FALSE(screen.saw_unhandled()) << screen.unhandled();

  // Normalized input: typed text arrives as Schema 5.3 records.
  ASSERT_EQ(::write(streams.master(), "q", 1), 1);
  ASSERT_TRUE(backend.wait_for_event(50));
  const auto input = backend.poll_event();
  ASSERT_TRUE(input.has_value());
  EXPECT_EQ(input->type, "input.text");
  EXPECT_EQ(input->payload["text"], "q");

  // Resize is debounced against the injected clock, then settles into a
  // view.resized record and new dimensions.
  struct winsize resized{};
  resized.ws_col = 12;
  resized.ws_row = 4;
  ASSERT_EQ(::ioctl(streams.slave(), TIOCSWINSZ, &resized), 0);
  ASSERT_EQ(::raise(SIGWINCH), 0);
  EXPECT_FALSE(backend.poll_event().has_value());
  clock.advance_ms(kResizeDebounceMs);
  const auto resize_event = backend.poll_event();
  ASSERT_TRUE(resize_event.has_value());
  EXPECT_EQ(resize_event->type, "view.resized");
  EXPECT_EQ(resize_event->payload["new"]["width"], 12);
  EXPECT_EQ(backend.size(), (Size{12, 4}));

  backend.shutdown();
  screen.feed(drain_fd(streams.master()));
  EXPECT_FALSE(screen.alternate_screen());
  EXPECT_TRUE(screen.cursor_visible());
  EXPECT_FALSE(screen.saw_unhandled()) << screen.unhandled();
  expect_restored(streams.slave(), before);
}

TEST(NcursesBackend, UnicodeWideAndCombiningGlyphs) {
  PtyStreams streams(12, 3);
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  const CapabilityProfile &profile = backend.initialize();
  ASSERT_TRUE(profile.unicode.utf8);

  Cell latin;
  latin.grapheme = "\xC3\xA9"; // é (precomposed)
  Cell combining;
  combining.grapheme = "e\xCC\x81";             // e + U+0301
  Cell wide1 = Cell::wide_lead("\xE4\xB8\x96"); // 世
  Cell cont1 = Cell::wide_continuation();
  Cell wide2 = Cell::wide_lead("\xE7\x95\x8C"); // 界
  Cell cont2 = Cell::wide_continuation();
  Cell emoji = Cell::wide_lead("\xF0\x9F\x99\x82"); // 🙂
  Cell cont3 = Cell::wide_continuation();

  backend.begin_transaction();
  backend.write_run(Point{0, 0}, Style{}, {latin, combining});
  backend.write_run(Point{2, 0}, Style{}, {wide1, cont1, wide2, cont2});
  backend.write_run(Point{6, 0}, Style{}, {emoji, cont3});
  backend.hide_cursor();
  ASSERT_TRUE(backend.commit());

  TestVtScreen screen(12, 3);
  screen.feed(drain_fd(streams.master()));
  EXPECT_EQ(screen.cell(0, 0), "\xC3\xA9");
  EXPECT_EQ(screen.cell(1, 0), "e\xCC\x81");
  EXPECT_EQ(screen.cell(2, 0), "\xE4\xB8\x96");
  EXPECT_EQ(screen.cell(3, 0), "");
  EXPECT_EQ(screen.cell(4, 0), "\xE7\x95\x8C");
  EXPECT_EQ(screen.cell(6, 0), "\xF0\x9F\x99\x82");
  EXPECT_FALSE(screen.saw_unhandled()) << screen.unhandled();
  backend.shutdown();
}

TEST(NcursesBackend, DegradedColorAndGlyphProfiles) {
  // Mono: the degradation ladder drops all color; no color SGR may leak.
  {
    PtyStreams streams(10, 3);
    VirtualClock clock;
    std::uint64_t sequence = 0;
    NcursesBackend::Config config = pty_config();
    config.color_level_override = ColorLevel::Mono;
    NcursesBackend backend(
        streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
        config);
    const CapabilityProfile &profile = backend.initialize();
    ASSERT_EQ(profile.color.level, ColorLevel::Mono);
    (void)drain_fd(streams.master());

    Style style;
    style.fg = Color::rgb(200, 10, 30);
    style.bg = Color::indexed(123);
    Cell cell;
    cell.grapheme = "m";
    backend.begin_transaction();
    backend.write_run(Point{0, 0}, style, {cell});
    backend.hide_cursor();
    ASSERT_TRUE(backend.commit());
    const std::string bytes = drain_fd(streams.master());
    EXPECT_EQ(bytes.find("38;"), std::string::npos) << bytes;
    EXPECT_EQ(bytes.find("48;"), std::string::npos) << bytes;
    TestVtScreen screen(10, 3);
    screen.feed(bytes);
    EXPECT_EQ(screen.cell(0, 0), "m");
    EXPECT_FALSE(screen.saw_unhandled()) << screen.unhandled();
    backend.shutdown();
  }

  // Non-UTF-8 locale: wide/Unicode graphemes degrade to placeholders.
  {
    PtyStreams streams(10, 3);
    VirtualClock clock;
    std::uint64_t sequence = 0;
    NcursesBackend backend(
        streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
        pty_config("xterm-256color", "C"));
    const CapabilityProfile &profile = backend.initialize();
    ASSERT_FALSE(profile.unicode.utf8);
    (void)drain_fd(streams.master());

    backend.begin_transaction();
    backend.write_run(
        Point{0, 0}, Style{},
        {Cell::wide_lead("\xE4\xB8\x96"), Cell::wide_continuation()});
    backend.hide_cursor();
    ASSERT_TRUE(backend.commit());
    TestVtScreen screen(10, 3);
    screen.feed(drain_fd(streams.master()));
    EXPECT_EQ(screen.cell(0, 0), "?");
    EXPECT_FALSE(screen.saw_unhandled()) << screen.unhandled();
    backend.shutdown();
  }
}

TEST(NcursesBackend, TransactionOverflowIsRecoverableThenFatal) {
  PtyStreams streams(10, 3);
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend::Config config = pty_config();
  config.max_transaction_cells = 4;
  config.fatal_after_recoverable_commits = 2;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      config);
  backend.initialize();
  (void)drain_fd(streams.master());

  std::vector<Cell> too_many(5);
  for (Cell &cell : too_many) {
    cell.grapheme = "x";
  }
  backend.begin_transaction();
  backend.write_run(Point{0, 0}, Style{}, too_many);
  backend.hide_cursor();
  EXPECT_FALSE(backend.commit()); // recoverable; frame not committed

  Cell one;
  one.grapheme = "y";
  backend.begin_transaction();
  backend.write_run(Point{0, 0}, Style{}, {one});
  backend.hide_cursor();
  EXPECT_TRUE(backend.commit()); // consecutive-failure counter resets

  backend.begin_transaction();
  backend.write_run(Point{0, 0}, Style{}, too_many);
  backend.hide_cursor();
  EXPECT_FALSE(backend.commit());
  backend.begin_transaction();
  backend.write_run(Point{0, 0}, Style{}, too_many);
  backend.hide_cursor();
  try {
    (void)backend.commit();
    FAIL() << "repeated recoverable failure must turn fatal";
  } catch (const BackendError &error) {
    EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
    EXPECT_EQ(error.operation(), "commit");
  }
  backend.shutdown();
}

TEST(NcursesBackend, TitleAndHyperlinkDropsAreCounted) {
  PtyStreams streams(10, 3);
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  const CapabilityProfile &profile = backend.initialize();
  ASSERT_FALSE(profile.output.title);
  ASSERT_FALSE(profile.output.hyperlinks);
  (void)drain_fd(streams.master());

  backend.set_title("must not reach the terminal");
  Cell linked;
  linked.grapheme = "L";
  linked.link = "https://example.invalid";
  backend.begin_transaction();
  backend.write_run(Point{0, 0}, Style{}, {linked});
  backend.hide_cursor();
  ASSERT_TRUE(backend.commit());
  EXPECT_EQ(backend.titles_dropped(), 1u);
  EXPECT_EQ(backend.hyperlinks_dropped(), 1u);
  const std::string bytes = drain_fd(streams.master());
  EXPECT_EQ(bytes.find("\x1b]"), std::string::npos) << bytes;
  backend.shutdown();
}

TEST(NcursesBackend, FailedInitializeRestoresAndReacquires) {
  PtyStreams streams(10, 3);
  const TermiosSnapshot before = snapshot_fd(streams.slave());
  struct sigaction previous_resize{};
  previous_resize.sa_handler = previous_resize_handler;
  ::sigemptyset(&previous_resize.sa_mask);
  struct sigaction original_resize{};
  ASSERT_EQ(::sigaction(SIGWINCH, &previous_resize, &original_resize), 0);

  {
    VirtualClock clock;
    std::uint64_t sequence = 0;
    NcursesBackend dumb(
        streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
        pty_config("dumb"));
    try {
      (void)dumb.initialize();
      FAIL() << "TERM=dumb lacks cursor addressing and must fail";
    } catch (const BackendError &error) {
      EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
      EXPECT_EQ(error.operation(), "initialize");
    }
  }
  expect_restored(streams.slave(), before);
  ASSERT_EQ(::raise(SIGWINCH), 0);
  EXPECT_EQ(g_previous_resize_called, 1);
  ASSERT_EQ(::sigaction(SIGWINCH, &original_resize, nullptr), 0);
  g_previous_resize_called = 0;

  // A working profile reacquires the same physical terminal afterwards.
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  EXPECT_NO_THROW(backend.initialize());
  backend.shutdown();
  expect_restored(streams.slave(), before);
}

TEST(NcursesBackend, InputModesNegotiateAgainstProfile) {
  PtyStreams streams(10, 3);
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  const CapabilityProfile &profile = backend.initialize();
  (void)drain_fd(streams.master());

  InputModes requested;
  requested.bracketed_paste = true;
  requested.focus_events = true;
  requested.mouse = MouseMode::Sgr1006;
  requested.keyboard_enhancement = true; // never advertised here
  const InputModes effective = backend.set_input_modes(requested);
  EXPECT_EQ(effective.bracketed_paste,
            requested.bracketed_paste && profile.input.bracketed_paste);
  EXPECT_FALSE(effective.keyboard_enhancement);
  const std::string enabled = drain_fd(streams.master());
  if (effective.mouse == MouseMode::Sgr1006) {
    EXPECT_NE(enabled.find("\x1b[?1006h"), std::string::npos) << enabled;
  }
  if (effective.bracketed_paste) {
    EXPECT_NE(enabled.find("\x1b[?2004h"), std::string::npos) << enabled;
  }

  backend.shutdown();
  const std::string leave = drain_fd(streams.master());
  if (effective.mouse != MouseMode::None) {
    EXPECT_NE(leave.find("\x1b[?1006l"), std::string::npos) << leave;
  }
  if (effective.bracketed_paste) {
    EXPECT_NE(leave.find("\x1b[?2004l"), std::string::npos) << leave;
  }
}

TEST(NcursesBackend, EndOfInputRequestsShutdown) {
  PtyStreams streams(10, 3);
  VirtualClock clock;
  std::uint64_t sequence = 0;
  NcursesBackend backend(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  backend.initialize();
  (void)drain_fd(streams.master());

  streams.close_master();
  // The dup'ed slave fds remain valid; reading the input side after the
  // master vanished reports end-of-input (EIO surfaces as Fatal, EOF as
  // the lifecycle intent). Either way the backend never hangs.
  bool saw_shutdown = false;
  bool saw_fatal = false;
  for (int attempt = 0; attempt < 4 && !saw_shutdown && !saw_fatal; ++attempt) {
    try {
      (void)backend.poll_event();
      saw_shutdown = backend.take_shutdown_request();
    } catch (const BackendError &error) {
      saw_fatal = error.kind() == BackendErrorKind::Fatal;
    }
  }
  EXPECT_TRUE(saw_shutdown || saw_fatal);
  backend.shutdown();
}

#if AVUI_TEST_NCURSES_WITH_ANSI_VT
TEST(NcursesBackend, CoexistsWithAnsiVtBackendOnSeparateTerminals) {
  // The ANSI/VT backend reads the process TERM for its terminfo
  // assistance; the ncurses backend takes TERM from its Config.
  ScopedTerm term("xterm-256color");
  PtyStreams curses_streams(10, 3);
  PtyPair vt_pty(10, 3);
  VirtualClock clock;
  std::uint64_t sequence = 0;

  ansi_vt::AnsiVtBackend::Config vt_config;
  EnvHints vt_env;
  vt_env.term = "xterm-256color";
  vt_env.lang = "C.UTF-8";
  vt_config.environment = vt_env;
  ansi_vt::AnsiVtBackend vt_backend(
      ansi_vt::make_posix_terminal_transport_for_fds(vt_pty.slave(),
                                                     vt_pty.slave()),
      clock, [&sequence] { return ++sequence; }, vt_config);
  NcursesBackend curses_backend(
      curses_streams.in(), curses_streams.out(), clock,
      [&sequence] { return ++sequence; }, pty_config());

  ASSERT_EQ(vt_backend.initialize().backend.name, "ansi-vt");
  ASSERT_EQ(curses_backend.initialize().backend.name, "ncurses");

  Cell cell;
  cell.grapheme = "V";
  vt_backend.begin_transaction();
  vt_backend.write_run(Point{0, 0}, Style{}, {cell});
  vt_backend.hide_cursor();
  ASSERT_TRUE(vt_backend.commit());
  cell.grapheme = "C";
  curses_backend.begin_transaction();
  curses_backend.write_run(Point{0, 0}, Style{}, {cell});
  curses_backend.hide_cursor();
  ASSERT_TRUE(curses_backend.commit());

  TestVtScreen vt_screen(10, 3);
  vt_screen.feed(drain_fd(vt_pty.master()));
  EXPECT_EQ(vt_screen.cell(0, 0), "V");
  TestVtScreen curses_screen(10, 3);
  curses_screen.feed(drain_fd(curses_streams.master()));
  EXPECT_EQ(curses_screen.cell(0, 0), "C");

  curses_backend.shutdown();
  // The ANSI/VT backend holds no curses state and keeps working.
  cell.grapheme = "W";
  vt_backend.begin_transaction();
  vt_backend.write_run(Point{0, 0}, Style{}, {cell});
  vt_backend.hide_cursor();
  ASSERT_TRUE(vt_backend.commit());
  vt_screen.feed(drain_fd(vt_pty.master()));
  EXPECT_EQ(vt_screen.cell(0, 0), "W");
  vt_backend.shutdown();
}
#endif

#else // !AVUI_TEST_NCURSES_COMPILED — clean-absence contract

TEST(NcursesBackendStub, AbsenceReportsCleanlyAndNeverTouchesATerminal) {
  EXPECT_FALSE(ncurses_backend_compiled());
  const AvailabilityInfo info = inspect_ncurses_availability();
  EXPECT_EQ(info.name, "ncurses");
  EXPECT_FALSE(info.compiled);
  EXPECT_FALSE(info.usable);
  EXPECT_FALSE(info.detail.empty());

  PtyStreams streams;
  const TermiosSnapshot before = snapshot_fd(streams.slave());
  VirtualClock clock;
  std::uint64_t sequence = 0;
  std::unique_ptr<Backend> backend = make_ncurses_backend();
  ASSERT_NE(backend, nullptr);
  NcursesBackend direct(
      streams.in(), streams.out(), clock, [&sequence] { return ++sequence; },
      pty_config());
  try {
    (void)direct.initialize();
    FAIL() << "stub backend must fail initialize()";
  } catch (const BackendError &error) {
    EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
    EXPECT_EQ(error.operation(), "initialize");
  }
  EXPECT_EQ(direct.capabilities().backend.name, "ncurses");
  direct.shutdown();
  direct.shutdown();
  expect_restored(streams.slave(), before);
}

#endif

} // namespace
} // namespace avui::backend::ncurses

// ncurses/terminfo backend implementation (AVUI-CPP-023/025). Terminal
// ownership is curses': newterm/raw/noecho acquire, endwin/delscreen
// restore; rendering stages ops per transaction and flushes once via
// doupdate(). Signal handlers are transient self-pipe writers installed at
// acquisition and restored at release (AVUI-CPP-016); the process locale is
// never mutated — wide output runs under a thread-local UTF-8 locale_t.
#ifndef _GNU_SOURCE
#define _GNU_SOURCE // uselocale/newlocale/nl_langinfo_l without global locale
#endif

#include <avui/backend/ncurses.hpp>

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <clocale>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <limits>
#include <map>
#include <mutex>
#include <stdexcept>
#include <utility>
#include <variant>

#include <curses.h>
#include <term.h>

#include <fcntl.h>
#include <langinfo.h>
#include <locale.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <avui/text/utf8.hpp>

#if !defined(NCURSES_WIDECHAR) || !NCURSES_WIDECHAR
#error "the ncurses backend requires the wide-character ncursesw build"
#endif

namespace avui::backend::ncurses {
namespace {

// Grapheme clusters are bounded by the text layer; this cap is the backend's
// own defense in depth before handing a cluster to curses (P-7).
constexpr std::size_t kMaxGraphemeCodePoints = 32;

// One active curses screen per process: cur_term/stdscr are process-global,
// so concurrent acquisition is rejected rather than silently interleaved.
std::mutex g_screen_mutex;
bool g_screen_acquired = false;
volatile std::sig_atomic_t g_resize_write_fd = -1;
volatile std::sig_atomic_t g_control_write_fd = -1;
struct sigaction g_previous_sigwinch{};
struct sigaction g_previous_sigint{};
struct sigaction g_previous_sigquit{};

void resize_signal_handler(int) {
  const int saved_errno = errno;
  const int fd = static_cast<int>(g_resize_write_fd);
  if (fd >= 0) {
    const unsigned char byte = 1;
    const ssize_t ignored = ::write(fd, &byte, 1);
    (void)ignored;
  }
  errno = saved_errno;
}

void control_signal_handler(int signal_number) {
  const int saved_errno = errno;
  const int fd = static_cast<int>(g_control_write_fd);
  if (fd >= 0) {
    const unsigned char byte = signal_number == SIGINT ? 1U : 2U;
    const ssize_t ignored = ::write(fd, &byte, 1);
    (void)ignored;
  }
  errno = saved_errno;
}

std::string errno_detail(const char *context, int error_number) {
  return std::string(context) + " failed (errno " +
         std::to_string(error_number) + ")";
}

void install_signal_handler(int signal_number, void (*handler)(int),
                            struct sigaction *previous) {
  struct sigaction action{};
  action.sa_handler = handler;
  ::sigemptyset(&action.sa_mask);
  action.sa_flags = 0;
  if (::sigaction(signal_number, &action, previous) < 0) {
    throw BackendError(BackendErrorKind::Fatal, "initialize",
                       errno_detail("sigaction install", errno));
  }
}

void restore_signal_handler(int signal_number,
                            const struct sigaction *previous) noexcept {
  (void)::sigaction(signal_number, previous, nullptr);
}

void make_self_pipe(int (&fds)[2]) {
  fds[0] = -1;
  fds[1] = -1;
  if (::pipe(fds) < 0) {
    throw BackendError(BackendErrorKind::Fatal, "initialize",
                       errno_detail("self-pipe creation", errno));
  }
  for (int i = 0; i < 2; ++i) {
    const int flags = ::fcntl(fds[i], F_GETFL);
    const int fd_flags = ::fcntl(fds[i], F_GETFD);
    if (flags < 0 || fd_flags < 0 ||
        ::fcntl(fds[i], F_SETFL, flags | O_NONBLOCK) < 0 ||
        ::fcntl(fds[i], F_SETFD, fd_flags | FD_CLOEXEC) < 0) {
      const int saved_errno = errno;
      ::close(fds[0]);
      ::close(fds[1]);
      fds[0] = -1;
      fds[1] = -1;
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         errno_detail("self-pipe flags", saved_errno));
    }
  }
}

void close_self_pipe(int (&fds)[2]) noexcept {
  if (fds[0] >= 0) {
    ::close(fds[0]);
  }
  if (fds[1] >= 0) {
    ::close(fds[1]);
  }
  fds[0] = -1;
  fds[1] = -1;
}

// Drain a non-blocking self-pipe; true when at least one byte was pending.
bool drain_signalled(int fd) {
  if (fd < 0) {
    return false;
  }
  bool signalled = false;
  char buffer[64];
  while (true) {
    const ssize_t count = ::read(fd, buffer, sizeof(buffer));
    if (count > 0) {
      signalled = true;
    } else if (count < 0 && errno == EINTR) {
      continue;
    } else {
      break;
    }
  }
  return signalled;
}

bool fd_is_terminal(int fd) { return fd >= 0 && ::isatty(fd) == 1; }

// Thread-local UTF-8 locale for curses wide output. The process locale is
// never touched (AVUI-CPP-016); uselocale scopes the encoding to the
// calling (single-writer) thread only.
class ScopedLocale {
public:
  explicit ScopedLocale(locale_t locale) : previous_(::uselocale(locale)) {}
  ~ScopedLocale() { (void)::uselocale(previous_); }

  ScopedLocale(const ScopedLocale &) = delete;
  ScopedLocale &operator=(const ScopedLocale &) = delete;

private:
  locale_t previous_;
};

bool codeset_is_utf8(locale_t locale) {
  const char *codeset = ::nl_langinfo_l(CODESET, locale);
  if (codeset == nullptr) {
    return false;
  }
  std::string value(codeset);
  std::transform(value.begin(), value.end(), value.begin(),
                 [](unsigned char c) { return std::tolower(c); });
  value.erase(std::remove(value.begin(), value.end(), '-'), value.end());
  return value == "utf8";
}

// Probe, in order: the process environment locale (when it is already in
// effect for a thread that called uselocale) and the always-available
// C.UTF-8. Returns a null locale_t when no UTF-8 encoding is available.
locale_t probe_utf8_locale() noexcept {
  locale_t locale = ::newlocale(LC_ALL_MASK, "", static_cast<locale_t>(0));
  if (locale != static_cast<locale_t>(0)) {
    if (codeset_is_utf8(locale)) {
      return locale;
    }
    ::freelocale(locale);
  }
  locale = ::newlocale(LC_ALL_MASK, "C.UTF-8", static_cast<locale_t>(0));
  if (locale != static_cast<locale_t>(0) && codeset_is_utf8(locale)) {
    return locale;
  }
  if (locale != static_cast<locale_t>(0)) {
    ::freelocale(locale);
  }
  return static_cast<locale_t>(0);
}

InputModes negotiate_modes(const InputModes &requested,
                           const CapabilityProfile &profile) {
  InputModes effective;
  effective.bracketed_paste =
      requested.bracketed_paste && profile.input.bracketed_paste;
  effective.focus_events = requested.focus_events && profile.input.focus_events;
  if (requested.mouse != MouseMode::None &&
      profile.input.mouse != MouseMode::None) {
    effective.mouse = requested.mouse == profile.input.mouse
                          ? requested.mouse
                          : profile.input.mouse;
  }
  effective.keyboard_enhancement =
      requested.keyboard_enhancement &&
      profile.input.keyboard_protocol == KeyboardProtocol::Kitty;
  return effective;
}

void append_mouse_disable(std::string &output) {
  output += "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l";
}

} // namespace

class NcursesBackend::Impl {
public:
  // Production: stdin/stdout, system clock, local sequence domain.
  explicit Impl(Config config)
      : config_(std::move(config)), input_(::stdin), output_(::stdout),
        clock_(&owned_clock_),
        emitter_([this] { return ++local_seq_; }, *clock_, "backend:ncurses"),
        normalizer_(*clock_, emitter_, config_.normalizer) {
    bind_streams();
  }

  // Injected streams/clock/sequence domain for PTY and headless hosts.
  Impl(std::FILE *input_stream, std::FILE *output_stream, const Clock &clock,
       std::function<std::uint64_t()> seq_source, Config config)
      : config_(std::move(config)), input_(input_stream),
        output_(output_stream), clock_(&clock),
        emitter_(std::move(seq_source), *clock_, "backend:ncurses"),
        normalizer_(*clock_, emitter_, config_.normalizer) {
    bind_streams();
  }

  ~Impl() { shutdown(); }

  Impl(const Impl &) = delete;
  Impl &operator=(const Impl &) = delete;

  void bind_streams() {
    if (input_ == nullptr || output_ == nullptr) {
      throw std::invalid_argument(
          "avui::backend::ncurses: terminal streams must not be null");
    }
    input_fd_ = ::fileno(input_);
    output_fd_ = ::fileno(output_);
    if (input_fd_ < 0 || output_fd_ < 0) {
      throw std::invalid_argument(
          "avui::backend::ncurses: terminal streams lack file "
          "descriptors");
    }
  }

  const CapabilityProfile &initialize() {
    if (initialized_) {
      return profile_;
    }
    const bool reacquiring = shutdown_;
    shutdown_ = false;
    if (reacquiring) {
      normalizer_.reset();
      input_events_.clear();
      resize_deadline_ms_.reset();
      end_of_input_seen_ = false;
      shutdown_requested_ = false;
    }
    validate_config();
    std::lock_guard<std::mutex> lock(g_screen_mutex);
    if (g_screen_acquired) {
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         "another ncurses screen is already active");
    }
    if (!fd_is_terminal(input_fd_) || !fd_is_terminal(output_fd_)) {
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         "interactive mode requires a terminal");
    }

    try {
      acquire_terminal_locked();
      profile_ = discover_profile_locked();
      if (!profile_.output.cursor_control) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "interactive mode requires cursor addressing");
      }
      initialized_ = true;
      return profile_;
    } catch (...) {
      release_terminal_locked();
      shutdown_ = true;
      throw;
    }
  }

  void shutdown() {
    if (shutdown_) {
      return;
    }
    in_transaction_ = false;
    staged_ops_.clear();
    std::lock_guard<std::mutex> lock(g_screen_mutex);
    release_terminal_locked();
    input_modes_ = InputModes{};
    initialized_ = false;
    shutdown_ = true;
  }

  Size size() const { return profile_.size; }
  const CapabilityProfile &capabilities() const { return profile_; }

  void begin_transaction() {
    require_initialized("begin_transaction");
    if (in_transaction_) {
      throw BackendError(BackendErrorKind::Fatal, "begin_transaction",
                         "nested output transactions are forbidden");
    }
    staged_ops_.clear();
    staged_cells_ = 0;
    transaction_overflow_ = false;
    staged_cursor_.reset();
    in_transaction_ = true;
  }

  void write_run(Point at, const Style &style, const std::vector<Cell> &cells) {
    require_transaction("write_run");
    for (std::size_t i = 0; i < cells.size(); ++i) {
      if (!cells[i].well_formed()) {
        throw BackendError(BackendErrorKind::Fatal, "write_run",
                           "malformed cell in output run");
      }
      if (cells[i].width == 2 &&
          (i + 1 >= cells.size() || !cells[i + 1].continuation)) {
        throw BackendError(BackendErrorKind::Fatal, "write_run",
                           "wide cell is missing its continuation");
      }
      if (cells[i].continuation && (i == 0 || cells[i - 1].width != 2)) {
        throw BackendError(BackendErrorKind::Fatal, "write_run",
                           "orphan continuation cell in output run");
      }
    }
    if (cells.empty() || at.y < 0 || at.y >= profile_.size.height) {
      return;
    }
    if (cells.size() > config_.max_transaction_cells - staged_cells_) {
      transaction_overflow_ = true;
      return;
    }
    staged_cells_ += cells.size();
    staged_ops_.push_back(RunOp{at, style, cells});
  }

  void clear_region(Rect rect, const Style &style) {
    require_transaction("clear_region");
    const Rect clip = rect.intersection(
        Rect{0, 0, profile_.size.width, profile_.size.height});
    if (clip.empty()) {
      return;
    }
    const std::size_t cells = static_cast<std::size_t>(clip.size.width) *
                              static_cast<std::size_t>(clip.size.height);
    if (cells > config_.max_transaction_cells - staged_cells_) {
      transaction_overflow_ = true;
      return;
    }
    staged_cells_ += cells;
    staged_ops_.push_back(ClearOp{clip, style});
  }

  void set_cursor(const Cursor &cursor) {
    require_transaction("set_cursor");
    staged_cursor_ = cursor;
  }

  void hide_cursor() {
    require_transaction("hide_cursor");
    staged_cursor_.reset();
  }

  bool commit() {
    require_transaction("commit");
    in_transaction_ = false;
    ++commits_attempted_;

    if (transaction_overflow_) {
      staged_ops_.clear();
      transaction_overflow_ = false;
      staged_cells_ = 0;
      note_recoverable_commit_failure();
      return false;
    }

    bool flushed = false;
    {
      ScopedLocale locale_scope(utf8_locale_);
      for (const StagedOp &op : staged_ops_) {
        if (const auto *run = std::get_if<RunOp>(&op)) {
          replay_run(*run);
        } else {
          replay_clear(std::get<ClearOp>(op));
        }
      }
      staged_ops_.clear();
      staged_cells_ = 0;
      apply_cursor();
      (void)::wnoutrefresh(stdscr);
      flushed = ::doupdate() != ERR;
    }
    if (!flushed) {
      note_recoverable_commit_failure();
      return false;
    }
    consecutive_commit_failures_ = 0;
    ++commits_succeeded_;
    return true;
  }

  void set_title(const std::string &title) {
    require_initialized("set_title");
    (void)title;
    // This backend never advertises output.title: curses has no screen-
    // model-safe title channel, so titles drop out and are counted
    // (AVUI-BCK-006, Table 5.1).
    ++titles_dropped_;
  }

  InputModes set_input_modes(const InputModes &requested) {
    require_initialized("set_input_modes");
    const InputModes effective = negotiate_modes(requested, profile_);
    if (effective == input_modes_) {
      return effective;
    }

    std::string output;
    if (effective.bracketed_paste != input_modes_.bracketed_paste) {
      output += effective.bracketed_paste ? "\x1b[?2004h" : "\x1b[?2004l";
    }
    if (effective.focus_events != input_modes_.focus_events) {
      output += effective.focus_events ? "\x1b[?1004h" : "\x1b[?1004l";
    }
    if (effective.mouse != input_modes_.mouse) {
      append_mouse_disable(output);
      if (effective.mouse == MouseMode::X10) {
        output += "\x1b[?1000h";
      } else if (effective.mouse == MouseMode::Sgr1006) {
        output += "\x1b[?1000h\x1b[?1006h";
      }
    }

    if (!output.empty() && !write_modes(output)) {
      return input_modes_;
    }
    input_modes_ = effective;
    return input_modes_;
  }

  std::optional<Event> poll_event() {
    require_initialized("poll_event");
    pump_input();
    if (input_events_.empty()) {
      return std::nullopt;
    }
    Event event = std::move(input_events_.front());
    input_events_.pop_front();
    return event;
  }

  std::size_t pending_events() const { return input_events_.size(); }

  bool wait_for_event(std::int64_t timeout_ms) {
    require_initialized("wait_for_event");
    if (timeout_ms < 0) {
      throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                         "timeout must not be negative");
    }
    if (!input_events_.empty() || shutdown_requested_) {
      return true;
    }
    struct pollfd fds[3] = {};
    fds[0].fd = input_fd_;
    fds[0].events = POLLIN;
    fds[1].fd = resize_pipe_[0];
    fds[1].events = POLLIN;
    fds[2].fd = control_pipe_[0];
    fds[2].events = POLLIN;
    const int bounded = static_cast<int>(std::min<std::int64_t>(
        timeout_ms, std::numeric_limits<int>::max() - 1));
    const int ready = ::poll(fds, 3, bounded);
    if (ready < 0 && errno == EINTR) {
      return true; // signal activity is a pollable notification
    }
    return ready != 0;
  }

  bool take_shutdown_request() {
    const bool requested = shutdown_requested_;
    shutdown_requested_ = false;
    return requested;
  }

  bool initialized() const noexcept { return initialized_; }
  bool shutdown_called() const noexcept { return shutdown_; }
  const InputModes &input_modes() const noexcept { return input_modes_; }
  std::uint64_t commits_attempted() const noexcept {
    return commits_attempted_;
  }
  std::uint64_t commits_succeeded() const noexcept {
    return commits_succeeded_;
  }
  std::uint64_t titles_dropped() const noexcept { return titles_dropped_; }
  std::uint64_t hyperlinks_dropped() const noexcept {
    return hyperlinks_dropped_;
  }
  std::uint64_t input_events_dropped() const noexcept {
    return input_events_dropped_;
  }
  std::uint64_t cleanup_errors() const noexcept { return cleanup_errors_; }

private:
  struct RunOp {
    Point at;
    Style style;
    std::vector<Cell> cells;
  };
  struct ClearOp {
    Rect rect;
    Style style;
  };
  using StagedOp = std::variant<RunOp, ClearOp>;

  void validate_config() const {
    if (config_.input_chunk_bytes == 0 || config_.max_pending_events == 0 ||
        config_.max_transaction_cells == 0 || config_.max_title_bytes == 0 ||
        config_.fatal_after_recoverable_commits == 0) {
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         "all backend bounds must be positive");
    }
  }

  void require_initialized(const char *operation) const {
    if (!initialized_ || shutdown_) {
      throw BackendError(BackendErrorKind::Fatal, operation,
                         "ncurses backend is not initialized");
    }
  }

  void require_transaction(const char *operation) const {
    require_initialized(operation);
    if (!in_transaction_) {
      throw BackendError(BackendErrorKind::Fatal, operation,
                         "called outside a begin_transaction()/commit() pair");
    }
  }

  // g_screen_mutex is held by the caller (initialize()).
  void acquire_terminal_locked() {
    if (::fcntl(input_fd_, F_GETFL) < 0) {
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         errno_detail("fcntl get", errno));
    }
    saved_input_flags_ = ::fcntl(input_fd_, F_GETFL);
    if (::fcntl(input_fd_, F_SETFL, saved_input_flags_ | O_NONBLOCK) < 0) {
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         errno_detail("fcntl set", errno));
    }
    input_flags_saved_ = true;

    utf8_locale_ = probe_utf8_locale();

    // Preflight the terminfo entry without newterm's stderr diagnostic:
    // setupterm with an error-return pointer never prints.
    TERMINAL *previous = cur_term;
    int error = 0;
    if (::setupterm(config_.term.has_value() ? config_.term->c_str() : nullptr,
                    output_fd_, &error) != OK ||
        error <= 0) {
      if (previous != nullptr) {
        (void)::set_curterm(previous);
      }
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         "terminfo entry for TERM is unavailable");
    }
    TERMINAL *preflight = cur_term;
    if (previous != nullptr) {
      (void)::set_curterm(previous);
    }
    if (preflight != nullptr && preflight != previous) {
      (void)::del_curterm(preflight);
    }

    make_self_pipe(resize_pipe_);
    make_self_pipe(control_pipe_);
    g_resize_write_fd = resize_pipe_[1];
    g_control_write_fd = control_pipe_[1];
    install_signal_handler(SIGWINCH, resize_signal_handler,
                           &g_previous_sigwinch);
    install_signal_handler(SIGINT, control_signal_handler, &g_previous_sigint);
    install_signal_handler(SIGQUIT, control_signal_handler,
                           &g_previous_sigquit);
    signals_installed_ = true;

    screen_ =
        ::newterm(config_.term.has_value() ? config_.term->c_str() : nullptr,
                  output_, input_);
    if (screen_ == nullptr) {
      throw BackendError(BackendErrorKind::Fatal, "initialize",
                         "newterm could not acquire the terminal");
    }
    g_screen_acquired = true;
    (void)::set_term(screen_);
    (void)::raw();
    (void)::noecho();
    (void)::nonl();
    (void)::scrollok(stdscr, FALSE);
    if (::curs_set(0) == ERR) {
      cursor_hide_supported_ = false;
    }
    colors_ok_ = ::has_colors() == TRUE;
    if (colors_ok_) {
      (void)::start_color();
      default_colors_ok_ = ::use_default_colors() == OK;
    }
  }

  TerminfoHints gather_terminfo_hints() const {
    TerminfoHints hints;
    hints.available = true;
    const auto has_string = [](const char *name) {
      char *value = ::tigetstr(const_cast<char *>(name));
      return value != nullptr && value != reinterpret_cast<char *>(-1);
    };
    const auto flag = [](const char *name) {
      const int value = ::tigetflag(const_cast<char *>(name));
      return value >= 0 ? std::optional<bool>{value == 1} : std::nullopt;
    };
    const int colors = ::tigetnum(const_cast<char *>("colors"));
    if (colors >= 0) {
      hints.colors = colors;
    }
    const auto rgb = flag("RGB");
    const auto tc = flag("Tc");
    if (rgb.has_value() || tc.has_value()) {
      hints.truecolor = rgb.value_or(false) || tc.value_or(false);
    }
    hints.cursor_control = has_string("cup");
    hints.cursor_shape = false; // curs_set(2) cannot select bar/underline
    hints.bold = has_string("bold");
    hints.dim = has_string("dim");
    hints.italic = has_string("sitm");
    hints.underline = has_string("smul");
    hints.reverse = has_string("rev");
    hints.blink = has_string("blink");
    hints.strike = false; // curses exposes no strike attribute
    hints.title = false;  // no screen-model-safe title channel
    hints.hyperlinks = false;
    hints.synchronized_output = false; // doupdate() is the single flush
    hints.mouse = has_string("kmous");
    if (hints.mouse.value_or(false)) {
      // We enable SGR 1006 ourselves; the shared normalizer decodes it.
      hints.mouse_mode = MouseMode::Sgr1006;
    }
    hints.utf8 = utf8_locale_ != static_cast<locale_t>(0);
    return hints;
  }

  Size query_size() const {
    struct winsize size{};
    if (::ioctl(input_fd_, TIOCGWINSZ, &size) == 0 && size.ws_col > 0 &&
        size.ws_row > 0) {
      return Size{size.ws_col, size.ws_row};
    }
    if (screen_ != nullptr) {
      return Size{getmaxx(stdscr), getmaxy(stdscr)};
    }
    return Size{80, 24};
  }

  // g_screen_mutex is held by the caller (initialize()).
  CapabilityProfile discover_profile_locked() const {
    DiscoveryRequest request;
    request.env = config_.environment.value_or(EnvHints::from_process_env());
    if (config_.term.has_value() && !config_.environment.has_value()) {
      request.env.term = config_.term;
    }
    request.terminfo = gather_terminfo_hints();
    request.size = query_size();
    request.backend_name = "ncurses";
    request.backend_version = config_.backend_version;
    request.platform_source = "terminfo";
    if (request.env.term.has_value()) {
      request.terminal_cache_key = "ncurses:" + *request.env.term;
    }
    request.color_level_override = config_.color_level_override;
    return discover_profile(request);
  }

  // g_screen_mutex is held by the caller. Idempotent, noexcept-by-catch;
  // every failure is counted, never propagated (AVUI-BCK-002).
  void release_terminal_locked() noexcept {
    if (screen_ != nullptr) {
      (void)::set_term(screen_);
      std::string leave;
      if (input_modes_.bracketed_paste) {
        leave += "\x1b[?2004l";
      }
      if (input_modes_.focus_events) {
        leave += "\x1b[?1004l";
      }
      if (input_modes_.mouse != MouseMode::None) {
        append_mouse_disable(leave);
      }
      if (!leave.empty()) {
        if (std::fwrite(leave.data(), 1, leave.size(), output_) !=
                leave.size() ||
            std::fflush(output_) != 0) {
          ++cleanup_errors_;
        }
      }
      if (cursor_hide_supported_) {
        (void)::curs_set(1);
      }
      if (::endwin() == ERR) {
        ++cleanup_errors_;
      }
      (void)::delscreen(screen_);
      screen_ = nullptr;
      g_screen_acquired = false;
    }
    if (input_flags_saved_) {
      if (::fcntl(input_fd_, F_SETFL, saved_input_flags_) < 0) {
        ++cleanup_errors_;
      }
      input_flags_saved_ = false;
    }
    if (signals_installed_) {
      g_resize_write_fd = -1;
      g_control_write_fd = -1;
      restore_signal_handler(SIGWINCH, &g_previous_sigwinch);
      restore_signal_handler(SIGINT, &g_previous_sigint);
      restore_signal_handler(SIGQUIT, &g_previous_sigquit);
      signals_installed_ = false;
    }
    close_self_pipe(resize_pipe_);
    close_self_pipe(control_pipe_);
    if (utf8_locale_ != static_cast<locale_t>(0)) {
      ::freelocale(utf8_locale_);
      utf8_locale_ = static_cast<locale_t>(0);
    }
    color_pairs_.clear();
    next_color_pair_ = 1;
    colors_ok_ = false;
    default_colors_ok_ = false;
    cursor_hide_supported_ = true;
  }

  bool write_modes(const std::string &bytes) {
    // Input-mode sequences do not touch screen contents, so writing them
    // through the curses output stream cannot corrupt its model.
    return std::fwrite(bytes.data(), 1, bytes.size(), output_) ==
               bytes.size() &&
           std::fflush(output_) == 0;
  }

  short color_number(const std::optional<Color> &color, bool foreground) {
    if (!colors_ok_ || !color.has_value() ||
        color->kind == Color::Kind::Default) {
      if (default_colors_ok_) {
        return -1;
      }
      return static_cast<short>(foreground ? COLOR_WHITE : COLOR_BLACK);
    }
    switch (color->kind) {
    case Color::Kind::Named:
      if (color->index < COLORS) {
        return static_cast<short>(color->index);
      }
      return static_cast<short>(color->index % 8);
    case Color::Kind::Indexed:
      if (COLORS >= 256) {
        return static_cast<short>(color->index);
      }
      break;
    case Color::Kind::Rgb:
      if (COLORS >= 256) {
        return static_cast<short>(
            nearest_xterm_256(color->r, color->g, color->b));
      }
      break;
    default:
      break;
    }
    std::uint8_t r = 0, g = 0, b = 0;
    if (color->kind == Color::Kind::Indexed) {
      xterm_256_rgb(color->index, r, g, b);
    } else {
      r = color->r;
      g = color->g;
      b = color->b;
    }
    const std::uint8_t named = nearest_system_16(r, g, b);
    return static_cast<short>(named < COLORS ? named : named % 8);
  }

  int ensure_color_pair(short foreground, short background) {
    if (!colors_ok_) {
      return 0;
    }
    const std::pair<short, short> key{foreground, background};
    if (const auto found = color_pairs_.find(key);
        found != color_pairs_.end()) {
      return found->second;
    }
    const int limit = std::min(COLOR_PAIRS, 32767);
    if (next_color_pair_ >= limit) {
      return 0;
    }
    const int pair = next_color_pair_++;
    if (::init_pair(static_cast<short>(pair), foreground, background) == ERR) {
      return 0;
    }
    color_pairs_.emplace(key, pair);
    return pair;
  }

  // Attribute/color application honors the capability profile: styles are
  // degraded to color.level first (AVUI-STY-004), and attributes the
  // terminal lacks are dropped rather than mis-rendered.
  void apply_style(const Style &original) {
    const Style style = degrade_style(original, profile_.color.level);
    attr_t attrs = 0;
    if (style.attrs.has(Attr::Bold) && profile_.attributes.bold) {
      attrs |= A_BOLD;
    }
    if (style.attrs.has(Attr::Dim) && profile_.attributes.dim) {
      attrs |= A_DIM;
    }
#ifdef A_ITALIC
    if (style.attrs.has(Attr::Italic) && profile_.attributes.italic) {
      attrs |= A_ITALIC;
    }
#endif
    if (style.attrs.has(Attr::Underline) && profile_.attributes.underline) {
      attrs |= A_UNDERLINE;
    }
    if (style.attrs.has(Attr::Blink) && profile_.attributes.blink) {
      attrs |= A_BLINK;
    }
    if (style.attrs.has(Attr::Reverse) && profile_.attributes.reverse) {
      attrs |= A_REVERSE;
    }
    const int pair = ensure_color_pair(color_number(style.fg, true),
                                       color_number(style.bg, false));
    (void)::wattr_set(stdscr, attrs, static_cast<short>(pair), nullptr);
  }

  // Decode one grapheme cluster into a bounded wchar_t buffer. When no
  // UTF-8 locale is available, non-ASCII clusters degrade to '?' — the
  // same ladder position the ANSI/VT backend reaches through its own
  // degradation rules.
  std::size_t grapheme_wide(const std::string &grapheme,
                            wchar_t (&out)[kMaxGraphemeCodePoints + 1]) {
    const bool utf8 =
        profile_.unicode.utf8 && utf8_locale_ != static_cast<locale_t>(0);
    std::size_t offset = 0;
    std::size_t count = 0;
    while (offset < grapheme.size() && count < kMaxGraphemeCodePoints) {
      const text::DecodeResult decoded = text::decode_one(grapheme, offset);
      if (decoded.status != text::DecodeStatus::Ok) {
        break;
      }
      if (!utf8 && decoded.code_point > 0x7F) {
        out[count++] = L'?';
      } else {
        out[count++] = static_cast<wchar_t>(decoded.code_point);
      }
      offset += decoded.length;
    }
    if (count == 0) {
      out[count++] = L'?';
    }
    out[count] = L'\0';
    return count;
  }

  void replay_run(const RunOp &run) {
    apply_style(run.style);
    for (std::size_t i = 0; i < run.cells.size(); ++i) {
      const Cell &cell = run.cells[i];
      if (cell.continuation) {
        continue;
      }
      if (cell.link.has_value() && !profile_.output.hyperlinks) {
        ++hyperlinks_dropped_;
      }
      const std::int64_t column =
          static_cast<std::int64_t>(run.at.x) + static_cast<std::int64_t>(i);
      const bool fits = column >= 0 && column < profile_.size.width &&
                        (cell.width != 2 || column + 1 < profile_.size.width);
      if (!fits) {
        continue;
      }
      wchar_t wide[kMaxGraphemeCodePoints + 1];
      grapheme_wide(cell.grapheme, wide);
      // The bottom-right corner returns ERR after writing when
      // scrolling is disabled; per-cell errors never fail the frame.
      (void)mvwaddwstr(stdscr, run.at.y, static_cast<int>(column), wide);
    }
  }

  void replay_clear(const ClearOp &clear) {
    apply_style(clear.style);
    const std::wstring blanks(static_cast<std::size_t>(clear.rect.size.width),
                              L' ');
    for (std::int32_t y = clear.rect.top(); y < clear.rect.bottom(); ++y) {
      (void)mvwaddwstr(stdscr, y, clear.rect.left(), blanks.c_str());
    }
  }

  void apply_cursor() {
    const bool visible =
        staged_cursor_.has_value() && staged_cursor_->visible &&
        Rect{0, 0, profile_.size.width, profile_.size.height}.contains(
            staged_cursor_->at);
    if (visible) {
      (void)::wmove(stdscr, staged_cursor_->at.y, staged_cursor_->at.x);
      if (cursor_hide_supported_) {
        (void)::curs_set(1);
      }
    } else if (cursor_hide_supported_) {
      (void)::curs_set(0);
    }
  }

  void note_recoverable_commit_failure() {
    ++consecutive_commit_failures_;
    if (consecutive_commit_failures_ >=
        config_.fatal_after_recoverable_commits) {
      throw BackendError(BackendErrorKind::Fatal, "commit",
                         "repeated output failure for backend " +
                             profile_.backend.name + " profile " +
                             profile_.terminal.profile);
    }
  }

  void enqueue(std::vector<Event> events) {
    for (Event &event : events) {
      if (input_events_.size() >= config_.max_pending_events) {
        ++input_events_dropped_;
        continue;
      }
      input_events_.push_back(std::move(event));
    }
  }

  void enqueue_priority(Event event) {
    if (input_events_.size() >= config_.max_pending_events) {
      input_events_.pop_back();
      ++input_events_dropped_;
    }
    input_events_.push_front(std::move(event));
  }

  void pump_input() {
    // One drained control byte maps to one synthesized input byte;
    // SIGINT/SIGQUIT become Ctrl+C/Ctrl+\ through the same normalizer
    // path as typed input (AVUI-RUN-032).
    unsigned char control_bytes[64];
    while (true) {
      const ssize_t count =
          ::read(control_pipe_[0], control_bytes, sizeof(control_bytes));
      if (count <= 0) {
        break;
      }
      for (ssize_t i = 0; i < count; ++i) {
        const std::string_view byte = control_bytes[i] == 1
                                          ? std::string_view("\x03", 1)
                                          : std::string_view("\x1c", 1);
        input::NormalizeResult signalled = normalizer_.feed(byte);
        for (auto event = signalled.events.rbegin();
             event != signalled.events.rend(); ++event) {
          enqueue_priority(std::move(*event));
        }
      }
    }
    if (drain_signalled(resize_pipe_[0])) {
      resize_deadline_ms_ = clock_->now_ms() + kResizeDebounceMs;
    }
    if (resize_deadline_ms_.has_value() &&
        clock_->now_ms() >= *resize_deadline_ms_) {
      resize_deadline_ms_.reset();
      const Size old_size = profile_.size;
      const Size new_size = query_size();
      if (new_size != old_size) {
        ScopedLocale locale_scope(utf8_locale_);
        (void)::resizeterm(new_size.height, new_size.width);
        (void)::clearok(curscr, TRUE);
        profile_.size = new_size;
        Event resized = emitter_.emit(
            "view.resized",
            {{"old", {{"width", old_size.width}, {"height", old_size.height}}},
             {"new", {{"width", new_size.width}, {"height", new_size.height}}}},
            std::nullopt, EventPhase::Direct);
        enqueue_priority(std::move(resized));
      }
    }

    enqueue(normalizer_.poll_timeouts().events);
    if (end_of_input_seen_ || !input_events_.empty()) {
      return;
    }
    std::string chunk(config_.input_chunk_bytes, '\0');
    while (true) {
      const ssize_t count = ::read(input_fd_, chunk.data(), chunk.size());
      if (count > 0) {
        chunk.resize(static_cast<std::size_t>(count));
        enqueue(normalizer_.feed(chunk).events);
        return;
      }
      if (count == 0) {
        end_of_input_seen_ = true;
        input::NormalizeResult ended = normalizer_.end_of_input();
        enqueue(std::move(ended.events));
        shutdown_requested_ = ended.shutdown_requested;
        return;
      }
      if (errno == EINTR) {
        continue;
      }
      if (errno == EAGAIN || errno == EWOULDBLOCK) {
        return;
      }
      throw BackendError(BackendErrorKind::Fatal, "poll_event",
                         errno_detail("terminal read", errno));
    }
  }

  Config config_;
  SystemClock owned_clock_;
  std::uint64_t local_seq_ = 0;
  std::FILE *input_ = nullptr;
  std::FILE *output_ = nullptr;
  int input_fd_ = -1;
  int output_fd_ = -1;
  const Clock *clock_ = nullptr;
  EventEmitter emitter_;
  input::InputNormalizer normalizer_;
  CapabilityProfile profile_;

  SCREEN *screen_ = nullptr;
  locale_t utf8_locale_ = static_cast<locale_t>(0);
  int resize_pipe_[2] = {-1, -1};
  int control_pipe_[2] = {-1, -1};
  bool signals_installed_ = false;
  bool input_flags_saved_ = false;
  int saved_input_flags_ = 0;
  bool colors_ok_ = false;
  bool default_colors_ok_ = false;
  bool cursor_hide_supported_ = true;
  std::map<std::pair<short, short>, int> color_pairs_;
  int next_color_pair_ = 1;

  bool initialized_ = false;
  bool shutdown_ = false;
  bool in_transaction_ = false;
  bool transaction_overflow_ = false;
  std::vector<StagedOp> staged_ops_;
  std::size_t staged_cells_ = 0;
  std::optional<Cursor> staged_cursor_;
  InputModes input_modes_;

  std::deque<Event> input_events_;
  std::optional<std::int64_t> resize_deadline_ms_;
  bool end_of_input_seen_ = false;
  bool shutdown_requested_ = false;

  std::size_t consecutive_commit_failures_ = 0;
  std::uint64_t commits_attempted_ = 0;
  std::uint64_t commits_succeeded_ = 0;
  std::uint64_t titles_dropped_ = 0;
  std::uint64_t hyperlinks_dropped_ = 0;
  std::uint64_t input_events_dropped_ = 0;
  std::uint64_t cleanup_errors_ = 0;
};

// --- Public facade (forwards to Impl) ---

NcursesBackend::NcursesBackend() : NcursesBackend(Config{}) {}

NcursesBackend::NcursesBackend(Config config)
    : impl_(std::make_unique<Impl>(std::move(config))) {}

NcursesBackend::NcursesBackend(std::FILE *input_stream,
                               std::FILE *output_stream, const Clock &clock,
                               std::function<std::uint64_t()> seq_source,
                               Config config)
    : impl_(std::make_unique<Impl>(input_stream, output_stream, clock,
                                   std::move(seq_source), std::move(config))) {}

NcursesBackend::~NcursesBackend() = default;

const CapabilityProfile &NcursesBackend::initialize() {
  return impl_->initialize();
}
void NcursesBackend::shutdown() { impl_->shutdown(); }
Size NcursesBackend::size() const { return impl_->size(); }
std::optional<Event> NcursesBackend::poll_event() {
  return impl_->poll_event();
}
std::size_t NcursesBackend::pending_events() const {
  return impl_->pending_events();
}
bool NcursesBackend::wait_for_event(std::int64_t timeout_ms) {
  return impl_->wait_for_event(timeout_ms);
}
bool NcursesBackend::take_shutdown_request() {
  return impl_->take_shutdown_request();
}
void NcursesBackend::begin_transaction() { impl_->begin_transaction(); }
void NcursesBackend::write_run(Point at, const Style &style,
                               const std::vector<Cell> &cells) {
  impl_->write_run(at, style, cells);
}
void NcursesBackend::clear_region(Rect rect, const Style &style) {
  impl_->clear_region(rect, style);
}
void NcursesBackend::set_cursor(const Cursor &cursor) {
  impl_->set_cursor(cursor);
}
void NcursesBackend::hide_cursor() { impl_->hide_cursor(); }
bool NcursesBackend::commit() { return impl_->commit(); }
void NcursesBackend::set_title(const std::string &title) {
  impl_->set_title(title);
}
InputModes NcursesBackend::set_input_modes(const InputModes &requested) {
  return impl_->set_input_modes(requested);
}
const CapabilityProfile &NcursesBackend::capabilities() const {
  return impl_->capabilities();
}

bool NcursesBackend::initialized() const noexcept {
  return impl_->initialized();
}
bool NcursesBackend::shutdown_called() const noexcept {
  return impl_->shutdown_called();
}
const InputModes &NcursesBackend::input_modes() const noexcept {
  return impl_->input_modes();
}
std::uint64_t NcursesBackend::commits_attempted() const noexcept {
  return impl_->commits_attempted();
}
std::uint64_t NcursesBackend::commits_succeeded() const noexcept {
  return impl_->commits_succeeded();
}
std::uint64_t NcursesBackend::titles_dropped() const noexcept {
  return impl_->titles_dropped();
}
std::uint64_t NcursesBackend::hyperlinks_dropped() const noexcept {
  return impl_->hyperlinks_dropped();
}
std::uint64_t NcursesBackend::input_events_dropped() const noexcept {
  return impl_->input_events_dropped();
}
std::uint64_t NcursesBackend::cleanup_errors() const noexcept {
  return impl_->cleanup_errors();
}

bool ncurses_backend_compiled() noexcept { return true; }

AvailabilityInfo inspect_ncurses_availability() {
  AvailabilityInfo info;
  info.compiled = true;
  const char *term = std::getenv("TERM");
  if (term == nullptr || *term == '\0') {
    info.usable = false;
    info.detail = "TERM is not set";
    return info;
  }
  info.usable = ::isatty(STDIN_FILENO) == 1 && ::isatty(STDOUT_FILENO) == 1;
  info.detail = info.usable ? "ncurses backend available"
                            : "standard handles are not terminals";
  return info;
}

std::unique_ptr<Backend> make_ncurses_backend() {
  return make_ncurses_backend(NcursesBackend::Config{});
}

std::unique_ptr<Backend> make_ncurses_backend(NcursesBackend::Config config) {
  return std::make_unique<NcursesBackend>(std::move(config));
}

} // namespace avui::backend::ncurses

// AVUI ncurses/terminfo Backend — the optional compatibility backend of
// §12.4.2 (AVUI-CPP-023/025). This is a genuinely separate backend target:
// no core, render, or config target links curses, and no other backend
// requires curses state. Rendering goes through the curses virtual screen
// (write runs stage cells; commit() is the single doupdate() flush), while
// raw input bytes are decoded by the shared §5.6.5 normalization layer like
// every other backend, so normalized events (Schema 5.3) are identical
// across backends.
//
// Build independence (AVUI-CPP-025): the build compiles exactly one of
// ncurses_backend.cpp (ncursesw found; target avui_backend_ncurses) or
// ncurses_stub.cpp (absent; same public surface, initialize() fails typed
// and inspect_ncurses_availability() reports compiled=false). Consumers
// observe absence through inspect_ncurses_availability() — never through
// missing symbols.
//
// POSIX only: ncurses terminal acquisition, the SIGWINCH/SIGINT/SIGQUIT
// self-pipes, and wchar_t-as-UTF-32 wide output assume a POSIX host.
#pragma once

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <memory>
#include <optional>
#include <string>

#include <avui/backend/backend.hpp>
#include <avui/input/normalizer.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::backend::ncurses {

// Availability record for backend selection and `avui doctor` (same shape
// as the ANSI/VT backend's record, declared here so this header never
// depends on another backend's target).
struct AvailabilityInfo {
  std::string name = "ncurses";
  bool compiled = false;
  bool usable = false;
  std::string detail;
};

// True when this process links the compiled ncurses implementation rather
// than the absence stub.
bool ncurses_backend_compiled() noexcept;

// Side-effect-free inspection (AVUI-CLI-011): observes the compile-time
// guard, TERM, and handle terminal-ness only; it never acquires a terminal,
// creates a curses screen, or changes any mode.
AvailabilityInfo inspect_ncurses_availability();

class NcursesBackend final : public Backend {
public:
  struct Config {
    std::string backend_version = "1.0";
    // TERM value passed to newterm(); unset reads the process TERM.
    std::optional<std::string> term;
    std::optional<EnvHints> environment;
    std::optional<ColorLevel> color_level_override;
    input::NormalizerConfig normalizer;
    std::size_t input_chunk_bytes = 4096;
    std::size_t max_pending_events = 4096;
    // Bound on cells staged per transaction (P-7); overflow fails the
    // commit recoverably instead of growing without limit.
    std::size_t max_transaction_cells = std::size_t{1} << 20;
    std::size_t max_title_bytes = 1024;
    std::size_t fatal_after_recoverable_commits = 3;
  };

  NcursesBackend();
  explicit NcursesBackend(Config config);
  // PTY/headless adapter seam: acquire the terminal behind already-open
  // streams (e.g. a PTY slave pair). The streams are borrowed, never
  // closed by the backend, and must outlive it. The clock and sequence
  // source mirror the ANSI/VT backend's injected-domain constructor.
  NcursesBackend(std::FILE *input_stream, std::FILE *output_stream,
                 const Clock &clock, std::function<std::uint64_t()> seq_source,
                 Config config);
  ~NcursesBackend() override;

  NcursesBackend(const NcursesBackend &) = delete;
  NcursesBackend &operator=(const NcursesBackend &) = delete;

  const CapabilityProfile &initialize() override;
  void shutdown() override;
  Size size() const override;
  std::optional<Event> poll_event() override;
  std::size_t pending_events() const override;
  bool wait_for_event(std::int64_t timeout_ms) override;
  bool take_shutdown_request() override;
  void begin_transaction() override;
  void write_run(Point at, const Style &style,
                 const std::vector<Cell> &cells) override;
  void clear_region(Rect rect, const Style &style) override;
  void set_cursor(const Cursor &cursor) override;
  void hide_cursor() override;
  bool commit() override;
  void set_title(const std::string &title) override;
  InputModes set_input_modes(const InputModes &requested) override;
  const CapabilityProfile &capabilities() const override;

  bool initialized() const noexcept;
  bool shutdown_called() const noexcept;
  const InputModes &input_modes() const noexcept;
  std::uint64_t commits_attempted() const noexcept;
  std::uint64_t commits_succeeded() const noexcept;
  std::uint64_t titles_dropped() const noexcept;
  std::uint64_t hyperlinks_dropped() const noexcept;
  std::uint64_t input_events_dropped() const noexcept;
  std::uint64_t cleanup_errors() const noexcept;

private:
  class Impl;
  std::unique_ptr<Impl> impl_;
};

// Production ncurses/terminfo backend for this process (stdin/stdout). The
// factory is inert: no terminal state changes until initialize().
std::unique_ptr<Backend> make_ncurses_backend();
std::unique_ptr<Backend> make_ncurses_backend(NcursesBackend::Config config);

} // namespace avui::backend::ncurses

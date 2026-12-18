// B06 R2 — terminal and process exit recovery matrix (AVUI-REL-011..015 and
// the terminal portions of the TEST acceptance rows). Every row drives the
// real ANSI/VT backend over a pseudo-terminal with a VT parser, mirroring the
// B05 N1 PTY harness. The emergency-only paths (fatal signals, watchdog,
// standalone reset) live in test_terminal_recovery.cpp; this file covers
// every exit path where the in-process restoration owner — the B05 E1
// RuntimeSession/TerminalSession layer — runs, plus the graceful-shutdown
// ceiling measurement of Table 15.15.
// AVUI-REL-020: exit-path rows restore on failure paths, idempotently.
// The 24-case exit-recovery matrix runs against a real POSIX pseudo-terminal; the Windows equivalents are the ConPTY/backend
// suites of the ansi_vt target, so this file is POSIX-only.
#if !defined(_WIN32)

#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <fcntl.h>
#include <pty.h>
#include <termios.h>
#include <unistd.h>

#include "posix_terminal.hpp"

#include <avui/backend/ansi_vt.hpp>
#include <avui/backend/backend.hpp>
#include <avui/core/error.hpp>
#include <avui/persistence/crash_report.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/interrupt.hpp>
#include <avui/runtime/session.hpp>
#include <avui/runtime/terminal_session.hpp>

namespace avui::backend::ansi_vt {
namespace {

// Table 15.15: graceful shutdown after cancellation grace (AVUI-REL-015).
constexpr std::chrono::milliseconds kShutdownCeiling{2000};

// Local ceiling evidence: microsecond resolution, because every measured
// teardown on this host completes in well under a millisecond and a rounded
// 0 ms reading would hide the real margin.
void record_shutdown_timing(const char *property,
                            std::chrono::steady_clock::duration elapsed) {
  ::testing::Test::RecordProperty(
      std::string(property),
      static_cast<std::int64_t>(
          std::chrono::duration_cast<std::chrono::microseconds>(elapsed)
              .count()));
}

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

// Minimal VT parser for the restoration subset: alternate screen and cursor
// visibility state after the fixed restore sequence. Mirrors the
// conformance-subset parser used by the backend transport tests.
// Terminfo observation (setupterm) reads the process environment, so every
// fixture pins TERM for its lifetime exactly like the transport tests.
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
  ScopedTerm(const ScopedTerm &) = delete;
  ScopedTerm &operator=(const ScopedTerm &) = delete;

private:
  std::optional<std::string> previous_;
};

class RestoreScreen {
public:
  void feed(std::string_view bytes) {
    std::size_t offset = 0;
    while (offset < bytes.size()) {
      if (bytes[offset] != '\x1b') {
        ++offset;
        continue;
      }
      if (offset + 1 >= bytes.size()) {
        break;
      }
      if (bytes[offset + 1] != '[') {
        offset += 2; // two-byte escapes and OSC introducers
        continue;
      }
      std::size_t final_byte = offset + 2;
      while (final_byte < bytes.size()) {
        const unsigned char raw = static_cast<unsigned char>(bytes[final_byte]);
        if (raw >= 0x40 && raw <= 0x7E) {
          break;
        }
        ++final_byte;
      }
      if (final_byte >= bytes.size()) {
        break;
      }
      const std::string params(
          bytes.substr(offset + 2, final_byte - offset - 2));
      const char final_char = bytes[final_byte];
      if ((final_char == 'h' || final_char == 'l') && !params.empty() &&
          params.front() == '?') {
        const std::string mode = params.substr(1);
        if (mode == "1049") {
          alternate_screen_ = final_char == 'h';
        } else if (mode == "25") {
          cursor_visible_ = final_char == 'h';
        }
      }
      offset = final_byte + 1;
    }
  }

  bool alternate_screen() const { return alternate_screen_; }
  bool cursor_visible() const { return cursor_visible_; }

private:
  bool alternate_screen_ = false;
  bool cursor_visible_ = true;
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

void expect_terminal_restored(RestoreScreen &screen, int master_fd,
                              int slave_fd, const struct termios &sane) {
  screen.feed(drain_master(master_fd));
  EXPECT_FALSE(screen.alternate_screen());
  EXPECT_TRUE(screen.cursor_visible());
  struct termios after{};
  ASSERT_EQ(::tcgetattr(slave_fd, &after), 0);
  EXPECT_EQ(after.c_lflag & (ECHO | ICANON | ISIG),
            sane.c_lflag & (ECHO | ICANON | ISIG));
}

class TextRoot final : public ::avui::render::Paintable {
public:
  Size measure(Size available) override { return available; }
  void arrange(Rect final_rect) override { rect_ = final_rect; }
  void paint(::avui::Painter &painter) const override {
    painter.write_text(rect_.origin, "R", Style{});
  }

private:
  Rect rect_;
};

// A Backend forwarding shim whose wait never reports activity: the
// transport-level stall simulation. The runtime's bounded wait plus the
// lane-0 shutdown request must still terminate the session in time.
// (AnsiVtBackend is final, so the stall is expressed one level up, exactly
// where a host would hang.)
class NeverSignallingBackend final : public avui::backend::Backend {
public:
  explicit NeverSignallingBackend(std::unique_ptr<AnsiVtBackend> inner)
      : inner_(std::move(inner)) {}

  const CapabilityProfile &initialize() override {
    return inner_->initialize();
  }
  void shutdown() override { inner_->shutdown(); }
  Size size() const override { return inner_->size(); }
  std::optional<Event> poll_event() override { return inner_->poll_event(); }
  std::size_t pending_events() const override {
    return inner_->pending_events();
  }
  bool wait_for_event(std::int64_t timeout_ms) override {
    (void)timeout_ms;
    return false; // a stuck transport never reports activity
  }
  bool take_shutdown_request() override {
    return inner_->take_shutdown_request();
  }
  void begin_transaction() override { inner_->begin_transaction(); }
  void write_run(Point at, const Style &style,
                 const std::vector<Cell> &cells) override {
    inner_->write_run(at, style, cells);
  }
  void clear_region(Rect rect, const Style &style) override {
    inner_->clear_region(rect, style);
  }
  void set_cursor(const Cursor &cursor) override { inner_->set_cursor(cursor); }
  void hide_cursor() override { inner_->hide_cursor(); }
  bool commit() override { return inner_->commit(); }
  void set_title(const std::string &title) override {
    inner_->set_title(title);
  }
  InputModes set_input_modes(const InputModes &requested) override {
    return inner_->set_input_modes(requested);
  }
  const CapabilityProfile &capabilities() const override {
    return inner_->capabilities();
  }

  AnsiVtBackend &inner() noexcept { return *inner_; }

private:
  std::unique_ptr<AnsiVtBackend> inner_;
};

// TerminalTransport seam injection for the failure rows the shared backend
// cannot be made to produce from a healthy PTY: a fatal read failure and a
// partial acquire (mode changes already applied when startup aborts). In
// both cases the failure is raised from the transport, exactly where the
// platform adapter raises it, so the backend's rollback path is the one
// under test. Everything else delegates to the real POSIX transport.
class InjectingTransport final : public TerminalTransport {
public:
  explicit InjectingTransport(std::unique_ptr<TerminalTransport> inner)
      : inner_(std::move(inner)) {}

  void acquire() override {
    inner_->acquire();
    if (fail_acquire_after_acquire) {
      throw std::runtime_error("injected partial acquire failure");
    }
  }
  void restore_input() noexcept override { inner_->restore_input(); }
  void release() noexcept override { inner_->release(); }
  bool acquired() const noexcept override { return inner_->acquired(); }
  std::string_view backend_name() const noexcept override {
    return inner_->backend_name();
  }
  std::string_view discovery_source() const noexcept override {
    return inner_->discovery_source();
  }
  std::string_view terminal_cache_key() const noexcept override {
    return inner_->terminal_cache_key();
  }
  Size query_size() const override { return inner_->query_size(); }
  TerminfoHints terminfo_hints() const override {
    return inner_->terminfo_hints();
  }
  ReadResult read(std::size_t max_bytes) override {
    if (fail_read) {
      throw BackendError(BackendErrorKind::Fatal, "read",
                         "injected read failure");
    }
    return inner_->read(max_bytes);
  }
  bool wait_readable(std::int64_t timeout_ms) override {
    return inner_->wait_readable(timeout_ms);
  }
  bool wait_for_activity(std::int64_t timeout_ms) override {
    return inner_->wait_for_activity(timeout_ms);
  }
  bool write_all(std::string_view bytes) override {
    return inner_->write_all(bytes);
  }
  bool consume_resize_notification() override {
    return inner_->consume_resize_notification();
  }
  TerminalControl consume_control_notification() override {
    return inner_->consume_control_notification();
  }
  void input_modes_changed(bool focus_events, MouseMode mouse) override {
    inner_->input_modes_changed(focus_events, mouse);
  }
  std::uint64_t input_bytes_dropped() const noexcept override {
    return inner_->input_bytes_dropped();
  }

  bool fail_read = false;
  bool fail_acquire_after_acquire = false;

private:
  std::unique_ptr<TerminalTransport> inner_;
};

enum class TransportInjection { None, StuckWait, FailRead, FailAcquire };

// Shared fixture: real ANSI/VT backend over a PTY bound to one Runtime via
// the E1 TerminalSession acquisition owner.
struct MatrixFixture {
  PtyPair pty;
  ScopedTerm term_;
  avui::RuntimeOptions options;
  AnsiVtBackend::Config config;
  TextRoot root;
  std::unique_ptr<avui::Runtime> runtime;
  std::unique_ptr<AnsiVtBackend> ansi_owned;
  AnsiVtBackend *ansi = nullptr;
  std::unique_ptr<NeverSignallingBackend> stuck;
  InjectingTransport *injecting = nullptr;
  avui::TerminalOptions terminal_options;
  RestoreScreen screen;
  struct termios sane{};

  explicit MatrixFixture(
      TransportInjection injection = TransportInjection::None)
      : term_("xterm-256color") {
    options.app_id = "test.exit-matrix";
    options.log_sink = [this](const avui::observability::LogRecord &record) {
      log.push_back(std::string(record.message));
    };
    EnvHints env;
    env.term = "xterm-256color";
    env.lang = "C.UTF-8";
    config.environment = env;
    runtime = std::make_unique<avui::Runtime>(options);
    std::unique_ptr<TerminalTransport> transport =
        make_posix_terminal_transport_for_fds(pty.slave(), pty.slave());
    if (injection == TransportInjection::FailRead ||
        injection == TransportInjection::FailAcquire) {
      auto wrapper = std::make_unique<InjectingTransport>(std::move(transport));
      wrapper->fail_read = injection == TransportInjection::FailRead;
      wrapper->fail_acquire_after_acquire =
          injection == TransportInjection::FailAcquire;
      injecting = wrapper.get();
      transport = std::move(wrapper);
    }
    ansi_owned = std::make_unique<AnsiVtBackend>(
        std::move(transport), runtime->clock(),
        [this] { return runtime->application().next_sequence(); }, config);
    ansi = ansi_owned.get();
    if (injection == TransportInjection::StuckWait) {
      stuck = std::make_unique<NeverSignallingBackend>(std::move(ansi_owned));
      terminal_options.external_backend = stuck.get();
    } else {
      terminal_options.external_backend = ansi;
    }
    (void)::tcgetattr(pty.slave(), &sane);
  }

  // Assertions always observe the real backend, never the stall shim.
  AnsiVtBackend *backend() const noexcept { return ansi; }

  std::unique_ptr<avui::TerminalSession> acquire() {
    auto terminal =
        std::make_unique<avui::TerminalSession>(*runtime, terminal_options);
    terminal->pipeline().mount_ref("root", &root);
    return terminal;
  }

  // Bounded cycles until the application leaves RUNNING or the budget is
  // exhausted. Never blocks on the backend wait path.
  void pump(int max_cycles = 64) {
    for (int i = 0; i < max_cycles &&
                    runtime->application().state() == avui::AppState::RUNNING;
         ++i) {
      (void)runtime->run_loop_once();
    }
  }

  std::vector<std::string> log;
};

TEST(ExitMatrix, NormalHostExitRestoresWithinShutdownCeiling) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();

  const auto started = std::chrono::steady_clock::now();
  EXPECT_NE(fx.runtime->request_shutdown("host normal exit"),
            avui::PostResult::Rejected);
  fx.pump();
  ASSERT_EQ(fx.runtime->application().state(), avui::AppState::TERMINATED);
  terminal->release(); // ordered shutdown + terminal restoration
  const auto elapsed = std::chrono::steady_clock::now() - started;
  record_shutdown_timing("graceful_shutdown_us", elapsed);

  // AVUI-REL-015: graceful shutdown completes within the Table 15.15
  // ceiling after cancellation is requested.
  // AVUI-PERF-008: the same ceiling is the local perf gate.
  EXPECT_LT(elapsed, kShutdownCeiling);
  EXPECT_TRUE(fx.backend()->shutdown_called());
  EXPECT_EQ(fx.runtime->application().shutdown_reason(), "host normal exit");
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
}

TEST(ExitMatrix, UserQuitThroughInputEventRestoresWithinCeiling) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
  avui::RuntimeSession &session = terminal->session();
  session.set_event_handler([&session](avui::Event &) {
    (void)session.request_shutdown("typed quit");
  });

  const auto started = std::chrono::steady_clock::now();
  ASSERT_EQ(::write(fx.pty.master(), "q", 1), 1);
  ASSERT_TRUE(fx.backend()->wait_for_event(1000));
  fx.pump();
  terminal->release();
  const auto elapsed = std::chrono::steady_clock::now() - started;

  EXPECT_EQ(fx.runtime->application().state(), avui::AppState::TERMINATED);
  EXPECT_LT(elapsed, kShutdownCeiling);
  record_shutdown_timing("user_quit_shutdown_us", elapsed);
  EXPECT_TRUE(fx.backend()->shutdown_called());
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
}

TEST(ExitMatrix, SignalControlEventAndDoubleInterruptShutDownOrderly) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
  avui::RuntimeSession &session = terminal->session();

  avui::InterruptHooks hooks;
  hooks.request_confirmation =
      [](const std::string &,
         avui::InterruptHooks::ConfirmationResolution resolve) {
        resolve(true);
        return true;
      };
  hooks.request_shutdown = [&session](const std::string &reason) {
    return session.request_shutdown(reason) != avui::PostResult::Rejected;
  };
  avui::InterruptController controller(fx.runtime->application(), {},
                                       std::move(hooks));
  avui::Scope &foreground = fx.runtime->application().root_scope().create_child(
      avui::ScopeKind::Command, "foreground work");
  (void)controller.register_foreground(foreground, "agent turn");

  std::vector<avui::InterruptOutcome> outcomes;
  session.set_event_handler(
      [&](avui::Event &) { outcomes.push_back(controller.interrupt()); });

  // First terminal SIGINT: queued as a control notification by the
  // transport's async-signal-safe handler, normalized to Ctrl+C, then
  // routed through the staged interrupt policy — cancel the foreground
  // scope, never tear anything down from the signal context
  // (AVUI-REL-013).
  ASSERT_EQ(::raise(SIGINT), 0);
  fx.pump();
  ASSERT_FALSE(outcomes.empty());
  EXPECT_EQ(outcomes.front(), avui::InterruptOutcome::ForegroundCancelled);
  EXPECT_TRUE(foreground.cancel_requested());
  EXPECT_EQ(fx.runtime->application().state(), avui::AppState::RUNNING);
  fx.screen.feed(drain_master(fx.pty.master()));
  EXPECT_TRUE(fx.screen.alternate_screen()); // rendering uncorrupted

  // Second Ctrl+C inside the double-press window: confirmation resolves
  // through the ordinary UI surface and the orderly shutdown/grace
  // sequence runs (never a signal-context teardown).
  const auto started = std::chrono::steady_clock::now();
  ASSERT_EQ(::raise(SIGINT), 0);
  fx.pump();
  ASSERT_EQ(outcomes.back(), avui::InterruptOutcome::ConfirmationRequested);
  EXPECT_EQ(controller.counters().shutdown_requests, 1u);
  fx.pump();
  ASSERT_EQ(fx.runtime->application().state(), avui::AppState::TERMINATED);
  terminal->release();
  const auto elapsed = std::chrono::steady_clock::now() - started;
  EXPECT_LT(elapsed, kShutdownCeiling);
  record_shutdown_timing("double_interrupt_shutdown_us", elapsed);
  EXPECT_TRUE(fx.backend()->shutdown_called());
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
  EXPECT_EQ(controller.counters().interrupt_requests, 2u);
  EXPECT_EQ(controller.counters().foreground_scopes_cancelled, 1u);
}

TEST(ExitMatrix, EventHandlerExceptionRestoresBeforePropagation) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
  terminal->session().set_event_handler([](avui::Event &) {
    throw std::runtime_error("injected handler failure");
  });

  ASSERT_EQ(::write(fx.pty.master(), "q", 1), 1);
  ASSERT_TRUE(fx.backend()->wait_for_event(1000));
  bool propagated = false;
  try {
    (void)fx.runtime->run_loop_once();
    FAIL() << "the handler exception must propagate";
  } catch (const std::runtime_error &) {
    propagated = true;
  }
  ASSERT_TRUE(propagated);

  // Restoration ran inside the ordered failure shutdown, before the
  // exception was allowed to reach the host (AVUI-REL-011/012).
  EXPECT_TRUE(fx.backend()->shutdown_called());
  EXPECT_NE(fx.runtime->application().state(), avui::AppState::RUNNING);
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);

  terminal->release(); // idempotent after the failure path
  EXPECT_TRUE(fx.backend()->shutdown_called());
}

TEST(ExitMatrix, BackendWriteFailureMidFrameRestoresAndCleanupContinues) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
  avui::RuntimeSession &session = terminal->session();
  session.set_event_handler([&fx, &terminal](avui::Event &) {
    fx.pty.close_master(); // the host loses the terminal mid-session
    terminal->pipeline().request_full_repair(); // force a real write
  });

  ASSERT_EQ(::write(fx.pty.master(), "q", 1), 1);
  bool propagated = false;
  try {
    (void)fx.runtime->run_loop_once();
  } catch (const BackendError &error) {
    propagated = true;
    EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
    EXPECT_EQ(error.operation(), std::string("commit"));
  }
  ASSERT_TRUE(propagated);

  // Restoration was attempted even though every write fails, and a
  // restoration failure never aborted the remaining cleanup
  // (AVUI-REL-012): the transport released, the application ended, and
  // the runtime claim is free again.
  EXPECT_GE(fx.backend()->cleanup_errors(), 1u);
  EXPECT_TRUE(fx.backend()->shutdown_called());
  EXPECT_NE(fx.runtime->application().state(), avui::AppState::RUNNING);
  // With the master gone, even termios queries on the slave fail — that is
  // the terminal-loss condition itself; the contract is that the cleanup
  // completed anyway (transport released, no hang, structured error).
  terminal->release(); // idempotent after the failed-restoration path
  EXPECT_TRUE(fx.backend()->shutdown_called());
}

TEST(ExitMatrix, TerminalLossDuringReadEndsOrderlyWithinCeiling) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();

  const auto started = std::chrono::steady_clock::now();
  fx.pty.close_master(); // terminal loss with no pending input
  fx.pump();
  ASSERT_EQ(fx.runtime->application().state(), avui::AppState::TERMINATED);
  terminal->release();
  const auto elapsed = std::chrono::steady_clock::now() - started;

  // EOF on input becomes an ordinary "end of input" shutdown; restoration
  // (with failing writes) stays bounded and ordered (AVUI-REL-011/015).
  EXPECT_LT(elapsed, kShutdownCeiling);
  record_shutdown_timing("terminal_loss_shutdown_us", elapsed);
  EXPECT_TRUE(fx.backend()->shutdown_called());
  EXPECT_GE(fx.backend()->cleanup_errors(), 1u);
  EXPECT_EQ(fx.runtime->application().shutdown_reason(), "end of input");
}

TEST(ExitMatrix, HostLossDestructionRestoresTerminal) {
  MatrixFixture fx;
  avui::AppState observed = avui::AppState::CREATED;
  {
    std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
    observed = fx.runtime->application().state();
    // Host loss: no shutdown request, no exception — plain destruction.
  }
  EXPECT_EQ(observed, avui::AppState::RUNNING);
  EXPECT_EQ(fx.runtime->application().state(), avui::AppState::TERMINATED);
  EXPECT_EQ(fx.runtime->application().shutdown_reason(),
            "terminal session released");
  EXPECT_TRUE(fx.backend()->shutdown_called());
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
}

TEST(ExitMatrix, StuckTransportNeverExtendsTheShutdownCeiling) {
  MatrixFixture fx(TransportInjection::StuckWait);
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();

  std::thread shutdown_thread([&fx] {
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    (void)fx.runtime->request_shutdown("host abandons the stuck wait");
  });
  const auto started = std::chrono::steady_clock::now();
  // run_loop waits only with the runtime-computed bound; a transport that
  // never signals activity cannot make the loop miss the shutdown request
  // (the emergency watchdog covers the truly-stuck teardown case).
  EXPECT_EQ(fx.runtime->run_loop(), 0);
  const auto elapsed = std::chrono::steady_clock::now() - started;
  shutdown_thread.join();

  EXPECT_EQ(fx.runtime->application().state(), avui::AppState::TERMINATED);
  EXPECT_LT(elapsed, kShutdownCeiling);
  terminal->release();
  EXPECT_TRUE(fx.backend()->shutdown_called());
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
}

TEST(ExitMatrix, CrashReportWrittenAfterRestoration) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
  avui::RuntimeSession &session = terminal->session();
  session.set_event_handler([&fx, &terminal](avui::Event &) {
    fx.pty.close_master();
    terminal->pipeline().request_full_repair();
  });

  ASSERT_EQ(::write(fx.pty.master(), "q", 1), 1);
  try {
    (void)fx.runtime->run_loop_once();
    FAIL() << "fatal commit failure must propagate";
  } catch (const BackendError &) {
  }
  // Restoration first, crash report afterwards (AVUI-REL-012 ordering).
  ASSERT_TRUE(fx.backend()->shutdown_called());

  avui::persistence::CrashReportContext context;
  context.application_id = fx.runtime->application().app_id();
  context.lifecycle_state = avui::to_string(fx.runtime->application().state());
  context.terminal_profile = "ansi-vt";
  context.recent_events.push_back(
      {{"type", "diagnostic"}, {"summary", "terminal loss during commit"}});
  const std::runtime_error failure("terminal loss during commit");
  const auto report = avui::persistence::build_crash_report(context, failure);
  // A fresh directory: write_crash_report secures the parent directory of
  // the target, which /tmp itself must never be.
  std::error_code make_error;
  const std::filesystem::path directory =
      std::filesystem::temp_directory_path() /
      ("avui-exit-matrix-crash-" + std::to_string(::getpid()));
  std::filesystem::create_directories(directory, make_error);
  ASSERT_FALSE(make_error) << make_error.message();
  const std::filesystem::path path = directory / "crash.json";
  const auto written = avui::persistence::write_crash_report(path, report);
  const auto loaded = avui::persistence::load_crash_report(written);
  EXPECT_EQ(loaded.at("schema"), avui::persistence::kCrashReportSchema);
  EXPECT_EQ(loaded.at("lifecycleState"),
            std::string(avui::to_string(fx.runtime->application().state())));
  (void)::unlink(written.c_str());
  std::filesystem::remove_all(directory, make_error);
}

// AVUI-REL-011 (unhandled application exception reaching the application
// boundary): a fatal failure raised *from a callback the runtime invokes* —
// here the frame-metrics sink — must not be contained by the callback seam.
// It escalates as a runtime failure, the ordered shutdown restores the
// terminal, and only then does the exception reach the host (AVUI-REL-012).
TEST(ExitMatrix, FatalCallbackFailureRestoresBeforePropagation) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
  terminal->session().set_frame_metrics_sink(
      [](const avui::render::FrameMetrics &) {
        throw std::runtime_error("injected fatal callback failure");
      });
  terminal->pipeline().request_full_repair();

  bool propagated = false;
  try {
    (void)fx.runtime->run_loop_once();
    FAIL() << "the fatal callback failure must propagate";
  } catch (const std::runtime_error &) {
    propagated = true;
  }
  ASSERT_TRUE(propagated);

  EXPECT_TRUE(fx.backend()->shutdown_called());
  EXPECT_NE(fx.runtime->application().state(), avui::AppState::RUNNING);
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
}

// AVUI-REL-011 (partial backend initialization failure): modes were already
// applied when startup aborted, so the backend's startup rollback must emit
// the restoration sequence and release the transport before the acquisition
// error reaches the host.
TEST(ExitMatrix, PartialBackendInitializationFailureRestoresTerminal) {
  MatrixFixture fx(TransportInjection::FailAcquire);
  ASSERT_NE(fx.injecting, nullptr);

  bool failed = false;
  try {
    std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
    FAIL() << "partial backend initialization must fail";
  } catch (const avui::Error &error) {
    failed = true;
    EXPECT_EQ(error.code(), "terminal.acquisition_failed");
  }
  ASSERT_TRUE(failed);

  // Modes were applied by the real acquire() before the injected failure;
  // the rollback put them back and left the alternate screen.
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
  EXPECT_TRUE(fx.backend()->shutdown_called());
  EXPECT_FALSE(fx.backend()->initialized());
}

// AVUI-REL-011 (backend input failure): a fatal read failure is a backend
// boundary failure, so the ordered shutdown restores the terminal and the
// structured error propagates with its operation intact.
TEST(ExitMatrix, BackendReadFailureRestoresThenPropagatesFatal) {
  MatrixFixture fx(TransportInjection::FailRead);
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();
  ASSERT_NE(fx.injecting, nullptr);
  fx.injecting->fail_read = true;

  bool propagated = false;
  try {
    (void)fx.runtime->run_loop_once();
    FAIL() << "a fatal read failure must propagate";
  } catch (const BackendError &error) {
    propagated = true;
    EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
    EXPECT_EQ(error.operation(), std::string("read"));
  }
  ASSERT_TRUE(propagated);

  EXPECT_TRUE(fx.backend()->shutdown_called());
  EXPECT_NE(fx.runtime->application().state(), avui::AppState::RUNNING);
  expect_terminal_restored(fx.screen, fx.pty.master(), fx.pty.slave(), fx.sane);
}

// AVUI-REL-012/015 (diagnostics ordering + ceiling): on the shared terminal
// the shutdown step order is normative — restoration runs before the terminal
// is handed back — and the whole teardown stays inside the Table 15.15
// ceiling. The executed-step order is the product's own record of it.
TEST(ExitMatrix, ShutdownStepOrderRestoresWithinCeiling) {
  MatrixFixture fx;
  std::unique_ptr<avui::TerminalSession> terminal = fx.acquire();

  const auto started = std::chrono::steady_clock::now();
  terminal->release();
  const auto elapsed = std::chrono::steady_clock::now() - started;
  record_shutdown_timing("release_shutdown_us", elapsed);
  EXPECT_LT(elapsed, kShutdownCeiling);

  const std::vector<std::string> &steps =
      fx.runtime->application().executed_steps();
  const auto index_of = [&steps](const std::string &name) {
    return std::find(steps.begin(), steps.end(), name);
  };
  const auto restore = index_of("restore_terminal");
  const auto terminated = index_of("mark_terminated");
  ASSERT_NE(restore, steps.end());
  ASSERT_NE(terminated, steps.end());
  // Restoration precedes the point at which the process would report exit,
  // and no shutdown step runs after the terminal is restored except the
  // bookkeeping that cannot emit terminal output.
  EXPECT_LT(restore, terminated);
  EXPECT_TRUE(fx.backend()->shutdown_called());
}

} // namespace
} // namespace avui::backend::ansi_vt

#endif // !_WIN32

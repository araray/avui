// Terminal-active stdio capture and strict guard (AVUI-PLG-026/027/028;
// spec file 13 §14.3.7, restoration priority per spec file 14 §15.1.3).
//
// While a backend owns the terminal in raw/alternate-screen mode, framework
// code never writes to stdout/stderr (AVUI-PLG-026): diagnostics flow to the
// injected diagnostics sink, never the terminal. This module is the opt-in
// native enforcement half:
//
// * **Capture (AVUI-PLG-027).** While installed, the guard intercepts writes
//   to the process stdout/stderr at both layers that can reach the raw file
//   descriptors: the C++ iostream layer (std::cout/std::cerr through
//   capturing stream buffers) and the descriptor layer (dup2 redirection of
//   fds 1/2 onto per-stream capture pipes drained by dedicated reader
//   threads, so `printf`, `fwrite`, and foreign-thread raw `write` calls are
//   also intercepted). Every intercepted write is sanitized (escape/OSC
//   stripped, ill-formed UTF-8 replaced), split into bounded single-line
//   records carrying the stream, the intercepting layer, the current source
//   attribution, and a monotonic sequence number, retained over a bounded
//   ring with visible overflow counters, and routed to the injected
//   diagnostics sink. Nothing intercepted ever reaches the raw descriptors,
//   so a stray write cannot corrupt the frame or desynchronize damage
//   tracking.
// * **Strict development mode (AVUI-PLG-028).** Any stray write is escalated
//   to a structured error. Writers through the iostream layer receive the
//   error synchronously at the write call (the Python-realization semantics);
//   writers through the raw descriptor layer cannot receive a C++ exception,
//   so the structured violation is delivered to the injected violation sink
//   from the reader thread and retained over a bounded list — the
//   process-fatal decision then belongs to the runtime, never to the guard.
// * **Nesting, idempotence, guaranteed restoration.** Activation is
//   nesting-aware and idempotent for the same guard; a second concurrent
//   guard is rejected with the stable conflict code. Restoration is
//   transactional on activation failure (partial installation rolls back in
//   reverse order) and unconditional on release and destruction; the raw
//   descriptors are restored before any post-release diagnostics are
//   delivered, so a restoration failure never aborts remaining cleanup and
//   diagnostic output never interleaves with raw-mode bytes.
//
// Parity contract with python/avui/runtime/stdio.py (AVUI-PY-008): identical
// stable codes (`runtime.strict_stdio_write`,
// `runtime.stdio_capture_conflict`), identical violation context/remediation
// spellings, identical bounded-record discipline (4 KiB per record, 256
// retained records, excess counted), and the same process-wide single-ownership
// rule.
//
// Backend-neutral: the guard is told nothing about backends; the runtime
// installs it after the backend acquires the terminal and releases it before
// the backend restores it (managed suspension releases and reinstalls the
// guard around external activity). No CMake, backend, or application-host
// files are owned by this module.
#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/core/error.hpp>

namespace avui::runtime {

// Stable codes (Python `avui.runtime.stdio` parity plus the native
// activation-failure code; all lowercase-dotted per the B00 error contract).
inline constexpr std::string_view kStrictStdioWriteCode =
    "runtime.strict_stdio_write";
inline constexpr std::string_view kStdioCaptureConflictCode =
    "runtime.stdio_capture_conflict";
inline constexpr std::string_view kStdioCaptureFailedCode =
    "runtime.stdio_capture_failed";

// Closed bounds (Python parity: 4 KiB per record, 256 retained records).
inline constexpr std::size_t kMaxStdioRecordBytes = 4096;
inline constexpr std::size_t kDefaultMaxStdioRecords = 256;
inline constexpr std::size_t kDefaultMaxStdioViolations = 64;
inline constexpr std::size_t kMaxAttributionBytes = 128;
inline constexpr std::string_view kUnattributedSource = "unattributed";

enum class StdioStream : std::uint8_t { Stdout, Stderr };
enum class StdioOrigin : std::uint8_t { Iostream, FileDescriptor };

const char *stdio_stream_name(StdioStream stream) noexcept;
bool stdio_stream_from_string(const std::string &text,
                              StdioStream &out) noexcept;
const char *stdio_origin_name(StdioOrigin origin) noexcept;
bool stdio_origin_from_string(const std::string &text,
                              StdioOrigin &out) noexcept;

// One intercepted write, already sanitized, bounded, and split to one line.
struct StdioCaptureRecord {
  std::uint64_t sequence = 0;
  StdioStream stream = StdioStream::Stdout;
  StdioOrigin origin = StdioOrigin::FileDescriptor;
  std::string attribution; // bounded sanitized source label
  std::string text;        // bounded sanitized single line
};

// The one terminal-active stdio guard. Construct per runtime session; at most
// one guard may be active per process (Python parity). All ingestion and
// counter methods are thread-safe; `activate`/`release` are recursive-mutex
// serialized and nest only from the same guard.
class TerminalStdioCapture {
public:
  struct Options {
    // AVUI-PLG-028: escalate every stray write to a structured error.
    bool strict = false;
    // Injected diagnostics sink for `stdio.write` records; must not
    // block. A failing sink is contained as a counted dropped record.
    std::function<void(const StdioCaptureRecord &)> diagnostic_sink;
    // Injected sink for strict-mode descriptor-layer violations (the
    // writer cannot receive the throw); the runtime decides fatality.
    std::function<void(const avui::Error &)> violation_sink;
    std::size_t max_records = kDefaultMaxStdioRecords;
    std::size_t max_record_bytes = kMaxStdioRecordBytes;
    std::size_t max_violations = kDefaultMaxStdioViolations;
    // Failure-injection seam for activation rollback tests: invoked with
    // the completed activation step (1 = iostream layer installed,
    // 2 = descriptor layer installed). Production leaves it empty.
    std::function<void(int)> activation_fault;
  };

  TerminalStdioCapture();
  explicit TerminalStdioCapture(Options options);
  ~TerminalStdioCapture() noexcept;

  TerminalStdioCapture(const TerminalStdioCapture &) = delete;
  TerminalStdioCapture &operator=(const TerminalStdioCapture &) = delete;

  // Nesting-aware, transactional activation. Nested activation of the same
  // guard is idempotent (depth only); a different guard is rejected with
  // `runtime.stdio_capture_conflict`. On any failure everything already
  // installed is rolled back in reverse order before the structured
  // `runtime.stdio_capture_failed` error (or the injected fault) propagates.
  void activate();

  // Nesting-aware release; full restoration happens at depth zero and is
  // guaranteed: the raw descriptors are restored before the final drained
  // records/violations reach the injected sinks. Idempotent and noexcept;
  // every failure during restoration is contained and counted.
  void release() noexcept;

  bool active() const noexcept;
  int depth() const noexcept;

  // Source attribution for subsequently captured writes (spec file 13
  // §14.3.7: each write is attributed to its source). Bounded sanitized
  // single line; empty resets to `unattributed`. The label is read when a
  // record is accepted: synchronous for the iostream layer (the writing
  // thread), drain-time for the descriptor layer (the reader thread), so
  // interleaved foreign-writer attribution is bounded-approximate there.
  void set_source_attribution(std::string_view label);
  std::string source_attribution() const;

  // Snapshot of the bounded retained records (oldest first, bounded by
  // `max_records`; overflow is counted, never silently dropped).
  std::vector<StdioCaptureRecord> records() const;

  // Snapshot of the bounded retained strict-mode violations.
  std::vector<avui::Error> violations() const;

  std::uint64_t captured_writes() const;
  std::uint64_t dropped_records() const;
  std::uint64_t dropped_bytes() const;
  std::uint64_t strict_violations() const;
  std::uint64_t violations_dropped() const;
  std::uint64_t sink_failures() const;
  // Visible count of best-effort-contained restoration failures (a
  // restoration failure never aborts remaining cleanup, spec file 14
  // §15.1.3).
  std::uint64_t restoration_failures() const;

private:
  struct State;
  class CapturingStreambuf;
  class DescriptorInterceptor;

  // Common sanitize/bound/retain/route path; returns the strict violation
  // for the iostream layer to throw at the writer (nullopt when not
  // strict). The descriptor layer forwards a returned violation to
  // `deliver_violation` on its reader thread.
  std::optional<avui::Error>
  accept_record(StdioStream stream, StdioOrigin origin, std::string &&raw);
  avui::Error build_violation(StdioStream stream, StdioOrigin origin) const;
  void deliver_violation(const avui::Error &violation);
  void flush_streams_contained() noexcept;
  void note_restoration_failure();

  Options options_;
  mutable std::mutex state_mutex_;
  std::string attribution_{std::string(kUnattributedSource)};
  std::deque<StdioCaptureRecord> records_;
  std::deque<avui::Error> violations_;
  std::uint64_t sequence_ = 0;
  std::uint64_t captured_writes_ = 0;
  std::uint64_t dropped_records_ = 0;
  std::uint64_t dropped_bytes_ = 0;
  std::uint64_t strict_violations_ = 0;
  std::uint64_t violations_dropped_ = 0;
  std::uint64_t sink_failures_ = 0;
  std::uint64_t restoration_failures_ = 0;
  bool sink_active_ = false;

  // Activation state (recursive-mutex serialized).
  mutable std::recursive_mutex activation_mutex_;
  bool iostream_installed_ = false;
  int depth_ = 0;
  std::streambuf *original_cout_ = nullptr;
  std::streambuf *original_cerr_ = nullptr;
  // Strict mode adds `badbit` to the stream exception masks so the
  // structured violation reaches the writing thread instead of being
  // swallowed into the stream state (AVUI-PLG-028).
  std::ios_base::iostate original_cout_mask_ = std::ios_base::goodbit;
  std::ios_base::iostate original_cerr_mask_ = std::ios_base::goodbit;
  std::unique_ptr<CapturingStreambuf> stdout_buf_;
  std::unique_ptr<CapturingStreambuf> stderr_buf_;
  std::unique_ptr<DescriptorInterceptor> stdout_fd_;
  std::unique_ptr<DescriptorInterceptor> stderr_fd_;
};

} // namespace avui::runtime

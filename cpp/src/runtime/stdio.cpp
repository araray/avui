// Terminal-active stdio capture and strict guard — implementation.
// See avui/runtime/stdio.hpp for the contract. POSIX descriptor mechanics;
// the Windows branch uses the shape-identical WinCRT calls and its platform
// execution remains deferred (injectable seam: the same guard contract is
// exercised on POSIX).
#include <avui/runtime/stdio.hpp>

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <streambuf>
#include <thread>
#include <utility>

#include <avui/observability/fields.hpp>
#include <avui/text/sanitize.hpp>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#define AVUI_STDIO_FD_READ ::_read
#define AVUI_STDIO_IS_EINTR(e) ((e) == EINTR)
#else
#include <unistd.h>
#define AVUI_STDIO_FD_READ ::read
#define AVUI_STDIO_IS_EINTR(e) ((e) == EINTR)
#endif

namespace avui::runtime {

namespace {

using observability::sanitize_single_line;
using observability::truncate_utf8;

// Process-wide single-ownership slot (Python `_ACTIVE_CAPTURE` parity).
std::mutex g_capture_mutex;
TerminalStdioCapture *g_active_capture = nullptr;

inline int fd_number(StdioStream stream) noexcept {
  return stream == StdioStream::Stdout ? 1 : 2;
}

inline std::FILE *c_stream(StdioStream stream) noexcept {
  return stream == StdioStream::Stdout ? stdout : stderr;
}

#ifdef _WIN32
int fd_dup(int fd) { return ::_dup(fd); }
int fd_dup2(int old_fd, int new_fd) { return ::_dup2(old_fd, new_fd); }
int fd_close(int fd) { return ::_close(fd); }
bool fd_pipe(int fds[2]) { return ::_pipe(fds, 8192, _O_BINARY) == 0; }
#else
int fd_dup(int fd) { return ::dup(fd); }
int fd_dup2(int old_fd, int new_fd) { return ::dup2(old_fd, new_fd); }
int fd_close(int fd) { return ::close(fd); }
bool fd_pipe(int fds[2]) { return ::pipe(fds) == 0; }
#endif

constexpr std::string_view kStrictStdioRemediation =
    "Use a host-owned diagnostic sink or suspend terminal ownership "
    "before writing to standard streams.";
constexpr std::string_view kCaptureConflictRemediation =
    "Run only one terminal-owning runtime per process.";
constexpr std::string_view kCaptureFailedRemediation =
    "Check process standard-stream availability and retry terminal capture.";

} // namespace

const char *stdio_stream_name(StdioStream stream) noexcept {
  return stream == StdioStream::Stdout ? "stdout" : "stderr";
}

bool stdio_stream_from_string(const std::string &text,
                              StdioStream &out) noexcept {
  if (text == "stdout") {
    out = StdioStream::Stdout;
    return true;
  }
  if (text == "stderr") {
    out = StdioStream::Stderr;
    return true;
  }
  return false;
}

const char *stdio_origin_name(StdioOrigin origin) noexcept {
  return origin == StdioOrigin::Iostream ? "iostream" : "file-descriptor";
}

bool stdio_origin_from_string(const std::string &text,
                              StdioOrigin &out) noexcept {
  if (text == "iostream") {
    out = StdioOrigin::Iostream;
    return true;
  }
  if (text == "file-descriptor") {
    out = StdioOrigin::FileDescriptor;
    return true;
  }
  return false;
}

// ---------------------------------------------------------------------------
// CapturingStreambuf — the C++ iostream interception layer.
// ---------------------------------------------------------------------------

class TerminalStdioCapture::CapturingStreambuf : public std::streambuf {
public:
  CapturingStreambuf(TerminalStdioCapture &owner, StdioStream stream,
                     std::size_t max_bytes)
      : owner_(owner), stream_(stream), max_bytes_(max_bytes) {}

  ~CapturingStreambuf() override { flush_pending_contained(); }

  // Contained drain used by release before the raw descriptors are
  // restored; a strict violation is delivered to the violation sink rather
  // than thrown (release is noexcept). Strict writes never buffer, so the
  // pending path is exercised by the non-strict mode only.
  void flush_pending_contained() noexcept {
    try {
      std::string raw = take_pending();
      if (!raw.empty()) {
        std::optional<avui::Error> violation = owner_.accept_record(
            stream_, StdioOrigin::Iostream, std::move(raw));
        if (violation.has_value()) {
          owner_.deliver_violation(*violation);
        }
      }
    } catch (...) {
      // Guaranteed restoration: a flush failure never aborts cleanup.
    }
  }

protected:
  int_type overflow(int_type ch) override {
    if (traits_type::eq_int_type(ch, traits_type::eof())) {
      return traits_type::not_eof(ch);
    }
    const char c = traits_type::to_char_type(ch);
    if (owner_.options_.strict) {
      escalate(std::string(1, c));
    }
    append(c);
    return ch;
  }

  std::streamsize xsputn(const char *data, std::streamsize count) override {
    if (count <= 0) {
      return 0;
    }
    if (owner_.options_.strict) {
      // Escalate at the write call with the full write text (Python
      // `sys.stdout.write` granularity).
      escalate(std::string(data, static_cast<std::size_t>(count)));
    }
    for (std::streamsize index = 0; index < count; ++index) {
      append(data[index]);
    }
    return count;
  }

  int sync() override {
    flush_pending_contained();
    return 0;
  }

private:
  void append(char c) {
    if (c == '\n') {
      flush_pending_contained();
      return;
    }
    std::string forced;
    {
      std::lock_guard<std::mutex> lock(pending_mutex_);
      if (pending_.size() >= max_bytes_) {
        // Force one bounded record so hostile output cannot grow the
        // pending buffer without limit.
        forced = std::move(pending_);
        pending_.clear();
      }
      pending_.push_back(c);
    }
    if (!forced.empty()) {
      std::optional<avui::Error> violation = owner_.accept_record(
          stream_, StdioOrigin::Iostream, std::move(forced));
      (void)violation; // non-strict here; strict escalates earlier
    }
  }

  std::string take_pending() noexcept {
    std::lock_guard<std::mutex> lock(pending_mutex_);
    std::string raw = std::move(pending_);
    pending_.clear();
    return raw;
  }

  // Build the strict violation for the accumulated write and throw it at
  // the writing thread (AVUI-PLG-028).
  [[noreturn]] void escalate(std::string &&raw) {
    std::optional<avui::Error> violation =
        owner_.accept_record(stream_, StdioOrigin::Iostream, std::move(raw));
    throw violation.has_value()
        ? *violation
        : owner_.build_violation(stream_, StdioOrigin::Iostream);
  }

  TerminalStdioCapture &owner_;
  StdioStream stream_;
  std::size_t max_bytes_;
  std::mutex pending_mutex_;
  std::string pending_;
};

// ---------------------------------------------------------------------------
// DescriptorInterceptor — the raw fd interception layer (fd 1 / fd 2).
// ---------------------------------------------------------------------------

class TerminalStdioCapture::DescriptorInterceptor {
public:
  DescriptorInterceptor(TerminalStdioCapture &owner, StdioStream stream)
      : owner_(owner), stream_(stream) {}

  ~DescriptorInterceptor() { uninstall(); }

  // Transactional install: on any failure every partial step is undone
  // before the structured activation failure propagates.
  void install() {
    const int fd = fd_number(stream_);
    saved_fd_ = fd_dup(fd);
    if (saved_fd_ < 0) {
      throw avui::Error("stdio capture failed to save the " +
                            std::string(stdio_stream_name(stream_)) +
                            " descriptor",
                        activation_options());
    }
    int fds[2] = {-1, -1};
    if (!fd_pipe(fds)) {
      fd_close(saved_fd_);
      saved_fd_ = -1;
      throw avui::Error("stdio capture failed to create the capture pipe for " +
                            std::string(stdio_stream_name(stream_)),
                        activation_options());
    }
    pipe_read_ = fds[0];
    pipe_write_ = fds[1];
    if (fd_dup2(pipe_write_, fd) < 0) {
      rollback_pipe();
      throw avui::Error("stdio capture failed to redirect the " +
                            std::string(stdio_stream_name(stream_)) +
                            " descriptor",
                        activation_options());
    }
    fd_close(pipe_write_);
    pipe_write_ = -1;
    try {
      reader_ = std::thread([this] { run(); });
    } catch (...) {
      // Roll the descriptor layer back; the reader never started.
      restore_fd();
      fd_close(pipe_read_);
      pipe_read_ = -1;
      throw;
    }
    installed_ = true;
  }

  // Unconditional, contained restoration: flush the C stream while the
  // capture still owns the descriptor, restore the raw descriptor, join
  // the reader (it drains the pipe to EOF), then close the read end.
  void uninstall() noexcept {
    if (!installed_ && saved_fd_ < 0 && pipe_read_ < 0) {
      return;
    }
    std::fflush(c_stream(stream_));
    restore_fd();
    installed_ = false;
    if (reader_.joinable()) {
      reader_.join();
    }
    if (pipe_read_ >= 0) {
      if (fd_close(pipe_read_) < 0) {
        owner_.note_restoration_failure();
      }
      pipe_read_ = -1;
    }
  }

private:
  static avui::Error::Options activation_options() {
    avui::Error::Options options;
    options.code = std::string(kStdioCaptureFailedCode);
    options.category = ErrorCategory::Io;
    options.scope = ErrorScope::Backend;
    options.remediation = std::string(kCaptureFailedRemediation);
    return options;
  }

  void rollback_pipe() noexcept {
    if (pipe_write_ >= 0) {
      fd_close(pipe_write_);
      pipe_write_ = -1;
    }
    if (pipe_read_ >= 0) {
      fd_close(pipe_read_);
      pipe_read_ = -1;
    }
  }

  void restore_fd() noexcept {
    if (saved_fd_ < 0) {
      return;
    }
    if (fd_dup2(saved_fd_, fd_number(stream_)) < 0) {
      owner_.note_restoration_failure();
    }
    if (fd_close(saved_fd_) < 0) {
      owner_.note_restoration_failure();
    }
    saved_fd_ = -1;
  }

  // Reader loop: drain the capture pipe until EOF, split into lines, and
  // route each line through the shared record path. Strict violations are
  // delivered on this thread (the original writer cannot receive a throw).
  void run() {
    std::string pending;
    char buffer[4096];
    for (;;) {
      const long received = static_cast<long>(
          AVUI_STDIO_FD_READ(pipe_read_, buffer, sizeof(buffer)));
      if (received > 0) {
        pending.append(buffer, static_cast<std::size_t>(received));
        std::size_t start = 0;
        for (;;) {
          const std::size_t position = pending.find('\n', start);
          if (position == std::string::npos) {
            break;
          }
          std::string line = pending.substr(start, position - start);
          start = position + 1;
          route(std::move(line));
        }
        pending.erase(0, start);
        if (pending.size() > owner_.options_.max_record_bytes * 2) {
          std::string chunk =
              pending.substr(0, owner_.options_.max_record_bytes);
          pending.erase(0, owner_.options_.max_record_bytes);
          route(std::move(chunk));
        }
      } else if (received == 0) {
        break;
      } else if (AVUI_STDIO_IS_EINTR(errno)) {
        continue;
      } else {
        break;
      }
    }
    if (!pending.empty()) {
      route(std::move(pending));
    }
  }

  void route(std::string &&line) {
    if (line.empty()) {
      return;
    }
    std::optional<avui::Error> violation = owner_.accept_record(
        stream_, StdioOrigin::FileDescriptor, std::move(line));
    if (violation.has_value()) {
      owner_.deliver_violation(*violation);
    }
  }

  TerminalStdioCapture &owner_;
  StdioStream stream_;
  int saved_fd_ = -1;
  int pipe_read_ = -1;
  int pipe_write_ = -1;
  std::thread reader_;
  bool installed_ = false;
};

// ---------------------------------------------------------------------------
// TerminalStdioCapture
// ---------------------------------------------------------------------------

TerminalStdioCapture::TerminalStdioCapture()
    : TerminalStdioCapture(Options{}) {}

TerminalStdioCapture::TerminalStdioCapture(Options options)
    : options_(std::move(options)) {
  if (options_.max_records == 0 || options_.max_record_bytes == 0 ||
      options_.max_violations == 0) {
    throw std::invalid_argument("stdio capture bounds must be positive");
  }
}

TerminalStdioCapture::~TerminalStdioCapture() noexcept { release(); }

void TerminalStdioCapture::activate() {
  std::lock_guard<std::recursive_mutex> lock(activation_mutex_);
  if (depth_ > 0) {
    depth_ += 1; // nested activation of the same guard is idempotent
    return;
  }
  {
    std::lock_guard<std::mutex> global(g_capture_mutex);
    if (g_active_capture != nullptr && g_active_capture != this) {
      avui::Error::Options options;
      options.code = std::string(kStdioCaptureConflictCode);
      options.scope = ErrorScope::Backend;
      options.context = {{"streams", {"stdout", "stderr"}}};
      options.remediation = std::string(kCaptureConflictRemediation);
      throw avui::Error(
          "another terminal stdio capture already owns the process "
          "standard streams",
          options);
    }
  }

  try {
    flush_streams_contained(); // pre-capture bytes reach the real terminal
    stdout_buf_ = std::make_unique<CapturingStreambuf>(
        *this, StdioStream::Stdout, options_.max_record_bytes);
    stderr_buf_ = std::make_unique<CapturingStreambuf>(
        *this, StdioStream::Stderr, options_.max_record_bytes);
    original_cout_ = std::cout.rdbuf(stdout_buf_.get());
    original_cerr_ = std::cerr.rdbuf(stderr_buf_.get());
    iostream_installed_ = true;
    if (options_.strict) {
      original_cout_mask_ = std::cout.exceptions();
      original_cerr_mask_ = std::cerr.exceptions();
      std::cout.exceptions(original_cout_mask_ | std::ios_base::badbit);
      std::cerr.exceptions(original_cerr_mask_ | std::ios_base::badbit);
    }
    if (options_.activation_fault) {
      options_.activation_fault(1);
    }

    stdout_fd_ =
        std::make_unique<DescriptorInterceptor>(*this, StdioStream::Stdout);
    stdout_fd_->install();
    stderr_fd_ =
        std::make_unique<DescriptorInterceptor>(*this, StdioStream::Stderr);
    stderr_fd_->install();
    if (options_.activation_fault) {
      options_.activation_fault(2);
    }
  } catch (...) {
    // Transactional rollback in reverse installation order.
    try {
      if (iostream_installed_) {
        std::cout.flush();
        std::cerr.flush();
      }
    } catch (...) {
    }
    stdout_fd_.reset();
    stderr_fd_.reset();
    if (iostream_installed_) {
      if (options_.strict) {
        try {
          std::cout.exceptions(original_cout_mask_);
          std::cerr.exceptions(original_cerr_mask_);
        } catch (...) {
        }
      }
      if (original_cout_ != nullptr) {
        std::cout.rdbuf(original_cout_);
      }
      if (original_cerr_ != nullptr) {
        std::cerr.rdbuf(original_cerr_);
      }
      iostream_installed_ = false;
    }
    original_cout_ = nullptr;
    original_cerr_ = nullptr;
    stdout_buf_.reset();
    stderr_buf_.reset();
    try {
      throw;
    } catch (const avui::Error &error) {
      // Errors already scoped to the stdio capture domain keep their
      // identity; every other failure — including the re-rooted runtime
      // and backend errors, plain std::exception before the avui::Error
      // re-rooting — surfaces as the structured capture failure.
      const std::string_view code(error.code());
      if (code == kStdioCaptureFailedCode ||
          code == kStdioCaptureConflictCode) {
        throw;
      }
      avui::Error::Options options;
      options.code = std::string(kStdioCaptureFailedCode);
      options.category = ErrorCategory::Io;
      options.scope = ErrorScope::Backend;
      options.remediation = std::string(kCaptureFailedRemediation);
      throw avui::Error("stdio capture activation failed; the "
                        "process streams were restored",
                        options);
    } catch (const std::exception &) {
      avui::Error::Options options;
      options.code = std::string(kStdioCaptureFailedCode);
      options.category = ErrorCategory::Io;
      options.scope = ErrorScope::Backend;
      options.remediation = std::string(kCaptureFailedRemediation);
      throw avui::Error("stdio capture activation failed; the "
                        "process streams were restored",
                        options);
    }
  }

  depth_ = 1;
  std::lock_guard<std::mutex> global(g_capture_mutex);
  g_active_capture = this;
}

void TerminalStdioCapture::release() noexcept {
  std::lock_guard<std::recursive_mutex> lock(activation_mutex_);
  if (depth_ == 0) {
    return;
  }
  depth_ -= 1;
  if (depth_ > 0) {
    return;
  }

  // Fixed restoration order: flush while the capture still owns the
  // streams, restore the iostream layer, restore the raw descriptors,
  // then release the process-wide slot. Every step is contained.
  flush_streams_contained();
  if (stdout_buf_) {
    stdout_buf_->flush_pending_contained();
  }
  if (stderr_buf_) {
    stderr_buf_->flush_pending_contained();
  }
  if (iostream_installed_) {
    try {
      std::cout.flush();
      std::cerr.flush();
    } catch (...) {
    }
    if (options_.strict) {
      try {
        std::cout.exceptions(original_cout_mask_);
        std::cerr.exceptions(original_cerr_mask_);
      } catch (...) {
      }
    }
    if (original_cout_ != nullptr) {
      std::cout.rdbuf(original_cout_);
    }
    if (original_cerr_ != nullptr) {
      std::cerr.rdbuf(original_cerr_);
    }
    iostream_installed_ = false;
  }
  original_cout_ = nullptr;
  original_cerr_ = nullptr;
  stdout_buf_.reset();
  stderr_buf_.reset();
  stdout_fd_.reset();
  stderr_fd_.reset();
  std::lock_guard<std::mutex> global(g_capture_mutex);
  if (g_active_capture == this) {
    g_active_capture = nullptr;
  }
}

bool TerminalStdioCapture::active() const noexcept {
  std::lock_guard<std::recursive_mutex> lock(activation_mutex_);
  return depth_ > 0;
}

int TerminalStdioCapture::depth() const noexcept {
  std::lock_guard<std::recursive_mutex> lock(activation_mutex_);
  return depth_;
}

void TerminalStdioCapture::set_source_attribution(std::string_view label) {
  std::lock_guard<std::mutex> lock(state_mutex_);
  if (label.empty()) {
    attribution_ = std::string(kUnattributedSource);
    return;
  }
  attribution_ = sanitize_single_line(label, kMaxAttributionBytes,
                                      "stdio source attribution");
}

std::string TerminalStdioCapture::source_attribution() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return attribution_;
}

std::vector<StdioCaptureRecord> TerminalStdioCapture::records() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return std::vector<StdioCaptureRecord>(records_.begin(), records_.end());
}

std::vector<avui::Error> TerminalStdioCapture::violations() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return std::vector<avui::Error>(violations_.begin(), violations_.end());
}

std::uint64_t TerminalStdioCapture::captured_writes() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return captured_writes_;
}

std::uint64_t TerminalStdioCapture::dropped_records() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return dropped_records_;
}

std::uint64_t TerminalStdioCapture::dropped_bytes() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return dropped_bytes_;
}

std::uint64_t TerminalStdioCapture::strict_violations() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return strict_violations_;
}

std::uint64_t TerminalStdioCapture::violations_dropped() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return violations_dropped_;
}

std::uint64_t TerminalStdioCapture::sink_failures() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return sink_failures_;
}

std::uint64_t TerminalStdioCapture::restoration_failures() const {
  std::lock_guard<std::mutex> lock(state_mutex_);
  return restoration_failures_;
}

void TerminalStdioCapture::note_restoration_failure() {
  std::lock_guard<std::mutex> lock(state_mutex_);
  restoration_failures_ += 1;
}

avui::Error TerminalStdioCapture::build_violation(StdioStream stream,
                                                  StdioOrigin origin) const {
  avui::Error::Options options;
  options.code = std::string(kStrictStdioWriteCode);
  options.scope = ErrorScope::Property;
  options.context = {
      {"stream", std::string(stdio_stream_name(stream))},
      {"origin", std::string(stdio_origin_name(origin))},
  };
  options.remediation = std::string(kStrictStdioRemediation);
  return avui::Error("stray write to " +
                         std::string(stdio_stream_name(stream)) +
                         " while terminal mode is active",
                     options);
}

std::optional<avui::Error>
TerminalStdioCapture::accept_record(StdioStream stream, StdioOrigin origin,
                                    std::string &&raw) {
  // A diagnostic callback can itself invoke an iostream. Retain that
  // record without recursively calling the same sink. Other writers
  // (including the two descriptor readers) remain independent.
  static thread_local const TerminalStdioCapture *delivering = nullptr;
  // Sanitize the untrusted bytes first (escape/OSC stripped, ill-formed
  // UTF-8 replaced), then split into lines and bound each record.
  const std::string sanitized = text::sanitize(raw);
  std::vector<StdioCaptureRecord> to_deliver;
  std::optional<avui::Error> violation;
  {
    std::lock_guard<std::mutex> lock(state_mutex_);
    captured_writes_ += 1;
    std::size_t start = 0;
    for (;;) {
      const std::size_t position = sanitized.find('\n', start);
      const std::string line = position == std::string::npos
                                   ? sanitized.substr(start)
                                   : sanitized.substr(start, position - start);
      start = position == std::string::npos ? sanitized.size() : position + 1;
      if (!line.empty()) {
        StdioCaptureRecord record;
        record.sequence = sequence_++;
        record.stream = stream;
        record.origin = origin;
        record.attribution = attribution_;
        record.text = truncate_utf8(line, options_.max_record_bytes);
        if (records_.size() >= options_.max_records) {
          dropped_records_ += 1;
          dropped_bytes_ += record.text.size();
        } else {
          records_.push_back(record);
          if (delivering != this && options_.diagnostic_sink) {
            to_deliver.push_back(std::move(record));
          }
        }
      }
      if (position == std::string::npos) {
        break;
      }
    }
    if (options_.strict) {
      strict_violations_ += 1;
      violation = build_violation(stream, origin);
      if (violations_.size() >= options_.max_violations) {
        violations_.pop_front();
        violations_dropped_ += 1;
      }
      violations_.push_back(*violation);
    }
  }
  if (!to_deliver.empty()) {
    const auto *previous = std::exchange(delivering, this);
    try {
      for (const StdioCaptureRecord &record : to_deliver) {
        options_.diagnostic_sink(record);
      }
    } catch (...) {
      std::lock_guard<std::mutex> lock(state_mutex_);
      sink_failures_ += 1;
    }
    delivering = previous;
  }
  return violation;
}

void TerminalStdioCapture::deliver_violation(const avui::Error &violation) {
  if (!options_.violation_sink) {
    return;
  }
  try {
    options_.violation_sink(violation);
  } catch (...) {
    std::lock_guard<std::mutex> lock(state_mutex_);
    sink_failures_ += 1;
  }
}

void TerminalStdioCapture::flush_streams_contained() noexcept {
  try {
    std::cout.flush();
  } catch (...) {
  }
  try {
    std::cerr.flush();
  } catch (...) {
  }
  std::fflush(nullptr);
}

} // namespace avui::runtime

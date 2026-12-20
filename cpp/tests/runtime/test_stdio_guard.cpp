// Focused conformance tests for the terminal-active stdio capture guard and
// strict development mode (AVUI-PLG-026/027/028; spec file 13 §14.3.7,
// spec file 14 §15.1.3 restoration priority).
// AVUI-PLG-027: stray writes are attributed and routed to diagnostics.
// AVUI-PLG-028: strict mode escalates any stray write to an error.
//
// This file is NOT CMake-registered (integrator-owned central list); it is
// built and run with the manual focused-test link (see the P6 worklog
// report): compile this file together with cpp/src/runtime/stdio.cpp against
// the prebuilt base libavui_core.a with gtest and pthread.
// This suite exercises the fd dup2 capture layer of the stdio guard,
// whose Windows branch is compile-deferred (AVUI-PLG-026); it is
// POSIX-only until that branch lands.
#if !defined(_WIN32)

#include <avui/runtime/stdio.hpp>

#include <gtest/gtest.h>

#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace {

using namespace avui;
using avui::runtime::StdioCaptureRecord;
using avui::runtime::StdioOrigin;
using avui::runtime::StdioStream;
using avui::runtime::TerminalStdioCapture;

// Redirects fds 1/2 onto a private temp file standing in for the terminal,
// so a test can prove byte-exactly what reached the raw descriptors.
// `restore()` puts the real descriptors back so gtest failure output is
// visible while the temp file stays available for content assertions.
class FakeTerminal {
public:
  FakeTerminal() {
    char pattern[] = "/tmp/avui_stdio_guard_XXXXXX";
    file_fd_ = ::mkstemp(pattern);
    path_ = pattern;
    real_out_ = ::dup(1);
    real_err_ = ::dup(2);
    ::dup2(file_fd_, 1);
    ::dup2(file_fd_, 2);
  }

  ~FakeTerminal() { restore(); }

  void restore() {
    if (restored_) {
      return;
    }
    restored_ = true;
    ::dup2(real_out_, 1);
    ::dup2(real_err_, 2);
    ::close(real_out_);
    ::close(real_err_);
    real_out_ = -1;
    real_err_ = -1;
  }

  std::string content() {
    std::string out;
    char buffer[4096];
    ::lseek(file_fd_, 0, SEEK_SET);
    for (;;) {
      const long received =
          static_cast<long>(::read(file_fd_, buffer, sizeof(buffer)));
      if (received <= 0) {
        break;
      }
      out.append(buffer, static_cast<std::size_t>(received));
    }
    ::lseek(file_fd_, 0, SEEK_END);
    return out;
  }

  // True when fd 1/2 currently point at the regular fake-terminal file
  // (restored) rather than at the guard's capture pipe.
  static bool descriptors_restored() {
    struct ::stat out_stat = {};
    struct ::stat err_stat = {};
    if (::fstat(1, &out_stat) != 0 || ::fstat(2, &err_stat) != 0) {
      return false;
    }
    return S_ISREG(out_stat.st_mode) && S_ISREG(err_stat.st_mode);
  }

private:
  int real_out_ = -1;
  int real_err_ = -1;
  int file_fd_ = -1;
  std::string path_;
  bool restored_ = false;
};

std::function<void(const StdioCaptureRecord &)>
collecting_sink(std::vector<StdioCaptureRecord> &into) {
  return [&into](const StdioCaptureRecord &record) { into.push_back(record); };
}

TEST(StdioGuardTest, DescriptorWritesAreCapturedAndNeverReachTheTerminal) {
  FakeTerminal terminal;
  std::vector<StdioCaptureRecord> delivered;
  TerminalStdioCapture::Options options;
  options.diagnostic_sink = collecting_sink(delivered);
  TerminalStdioCapture guard(options);

  guard.activate();
  ASSERT_TRUE(guard.active());
  std::fprintf(stdout, "stdout leak one\n");
  std::fprintf(stderr, "stderr leak one\n");
  ASSERT_EQ(::write(1, "raw stdout write\n", 17), 17);
  guard.release();

  // Restoration precedes post-release diagnostics: the marker write lands
  // on the raw descriptor untouched.
  const bool restored_after_release = FakeTerminal::descriptors_restored();
  std::fprintf(stdout, "after release\n");
  std::fflush(stdout);
  terminal.restore();

  EXPECT_TRUE(restored_after_release);
  EXPECT_EQ(terminal.content(), "after release\n");
  EXPECT_FALSE(guard.active());
  EXPECT_EQ(guard.captured_writes(), 3u);
  ASSERT_EQ(delivered.size(), 3u);
  ASSERT_EQ(guard.records().size(), 3u);

  // Record arrival order depends on C-stream buffering and on which
  // reader thread wins; assert the set deterministically.
  std::vector<std::pair<std::string, StdioStream>> seen;
  for (const StdioCaptureRecord &record : guard.records()) {
    seen.emplace_back(record.text, record.stream);
    EXPECT_EQ(record.origin, StdioOrigin::FileDescriptor);
    EXPECT_EQ(record.attribution, "unattributed");
  }
  std::sort(seen.begin(), seen.end());
  const std::vector<std::pair<std::string, StdioStream>> expected = {
      {"raw stdout write", StdioStream::Stdout},
      {"stderr leak one", StdioStream::Stderr},
      {"stdout leak one", StdioStream::Stdout},
  };
  EXPECT_EQ(seen, expected);
}

TEST(StdioGuardTest, IostreamWritesAreCapturedWithPendingFlushAtRelease) {
  FakeTerminal terminal;
  TerminalStdioCapture guard;
  guard.activate();

  std::cout << "cout leak\n";
  std::cerr << "cerr leak"; // no newline: pending until release
  guard.release();
  terminal.restore();

  EXPECT_EQ(terminal.content(), "");
  ASSERT_EQ(guard.records().size(), 2u);
  EXPECT_EQ(guard.records()[0].stream, StdioStream::Stdout);
  EXPECT_EQ(guard.records()[0].origin, StdioOrigin::Iostream);
  EXPECT_EQ(guard.records()[0].text, "cout leak");
  EXPECT_EQ(guard.records()[1].stream, StdioStream::Stderr);
  EXPECT_EQ(guard.records()[1].origin, StdioOrigin::Iostream);
  EXPECT_EQ(guard.records()[1].text, "cerr leak");
}

TEST(StdioGuardTest, SanitizesHostileOutputBytes) {
  FakeTerminal terminal;
  TerminalStdioCapture guard;
  guard.activate();
  const char hostile_bytes[] =
      "\x1b]0;evil\x07plain \xff\xfe\x00utf8\n\x1b[31mred\n";
  const std::string hostile(hostile_bytes, sizeof(hostile_bytes) - 1);
  ASSERT_EQ(hostile.size(), 32u);
  ASSERT_EQ(::write(2, hostile.data(), hostile.size()),
            static_cast<long>(hostile.size()));
  guard.release();
  terminal.restore();

  EXPECT_EQ(terminal.content(), "");
  ASSERT_EQ(guard.records().size(), 2u);
  for (const StdioCaptureRecord &record : guard.records()) {
    // No escape byte, no OSC payload, no control byte survives.
    EXPECT_EQ(record.text.find("\x1b"), std::string::npos);
    EXPECT_EQ(record.text.find("evil"), std::string::npos);
    EXPECT_EQ(record.text.find(std::string(1, '\0')), std::string::npos);
  }
  EXPECT_NE(guard.records()[0].text.find("plain"), std::string::npos);
  EXPECT_NE(guard.records()[0].text.find("\xEF\xBF\xBD"), std::string::npos);
  EXPECT_NE(guard.records()[0].text.find("utf8"), std::string::npos);
  EXPECT_NE(guard.records()[1].text.find("red"), std::string::npos);
}

TEST(StdioGuardTest, HugeOutputIsBoundedWithVisibleOverflow) {
  FakeTerminal terminal;
  TerminalStdioCapture guard;
  guard.activate();
  // 2 MiB in one raw descriptor write with no newlines.
  const std::string huge(2 * 1024 * 1024, 'h');
  ASSERT_EQ(::write(1, huge.data(), huge.size()),
            static_cast<long>(huge.size()));
  guard.release();
  terminal.restore();

  EXPECT_EQ(terminal.content(), "");
  // The closed 256-record ring is full; the rest is visible overflow.
  EXPECT_EQ(guard.records().size(), 256u);
  EXPECT_GT(guard.dropped_records(), 0u);
  EXPECT_GT(guard.dropped_bytes(), 0u);
  for (const StdioCaptureRecord &record : guard.records()) {
    EXPECT_LE(record.text.size(), avui::runtime::kMaxStdioRecordBytes);
    EXPECT_EQ(record.text, std::string(record.text.size(), 'h'));
  }
  // Sequence numbers stay strictly increasing across the flood.
  for (std::size_t index = 1; index < guard.records().size(); ++index) {
    EXPECT_GT(guard.records()[index].sequence,
              guard.records()[index - 1].sequence);
  }
}

TEST(StdioGuardTest, HostileStdioThreadIsCapturedAndCounted) {
  FakeTerminal terminal;
  TerminalStdioCapture guard;
  guard.activate();

  std::thread hostile([]() {
    for (int index = 0; index < 64; ++index) {
      std::fprintf(stderr, "hostile %d\n", index);
    }
  });
  hostile.join(); // quiesce foreign writers before release
  for (int index = 0; index < 64; ++index) {
    std::fprintf(stdout, "owner %d\n", index);
  }
  guard.release();
  terminal.restore();

  EXPECT_EQ(terminal.content(), "");
  EXPECT_EQ(guard.captured_writes(), 128u);
  std::size_t stderr_records = 0;
  std::size_t stdout_records = 0;
  for (const StdioCaptureRecord &record : guard.records()) {
    if (record.stream == StdioStream::Stderr) {
      stderr_records += 1;
    } else {
      stdout_records += 1;
    }
  }
  EXPECT_EQ(stderr_records, 64u);
  EXPECT_EQ(stdout_records, 64u);
}

TEST(StdioGuardTest, StrictIostreamWriteEscalatesAtTheWriteCall) {
  FakeTerminal terminal;
  TerminalStdioCapture::Options options;
  options.strict = true;
  TerminalStdioCapture guard(options);
  guard.activate();

  bool stdout_escalated = false;
  Error stdout_violation = Error("placeholder");
  try {
    std::cout << "strict leak\n";
  } catch (const Error &violation) {
    stdout_escalated = true;
    stdout_violation = violation;
  }
  std::cout.clear();

  bool stderr_escalated = false;
  Error stderr_violation = Error("placeholder");
  try {
    std::cerr << "strict stderr leak\n";
  } catch (const Error &violation) {
    stderr_escalated = true;
    stderr_violation = violation;
  }
  std::cerr.clear();

  EXPECT_EQ(terminal.content(), "");
  EXPECT_EQ(guard.strict_violations(), 2u);
  ASSERT_EQ(guard.violations().size(), 2u);
  guard.release();
  terminal.restore();

  ASSERT_TRUE(stdout_escalated) << "expected the strict stdio violation";
  EXPECT_EQ(std::string(stdout_violation.code()), "runtime.strict_stdio_write");
  EXPECT_EQ(stdout_violation.context().at("stream"), "stdout");
  EXPECT_EQ(stdout_violation.context().at("origin"), "iostream");
  EXPECT_EQ(std::string(stdout_violation.remediation()),
            "Use a host-owned diagnostic sink or suspend terminal ownership "
            "before writing to standard streams.");
  ASSERT_TRUE(stderr_escalated) << "expected the strict stdio violation";
  EXPECT_EQ(std::string(stderr_violation.code()), "runtime.strict_stdio_write");
  EXPECT_EQ(stderr_violation.context().at("stream"), "stderr");
  EXPECT_EQ(terminal.content(), "");
}

TEST(StdioGuardTest, StrictDescriptorWriteDeliversViolationThroughSink) {
  FakeTerminal terminal;
  std::vector<Error> sink_violations;
  TerminalStdioCapture::Options options;
  options.strict = true;
  options.violation_sink = [&sink_violations](const Error &violation) {
    sink_violations.push_back(violation);
  };
  TerminalStdioCapture guard(options);
  guard.activate();

  std::fprintf(stderr, "strict fd leak\n");
  guard.release(); // joins the reader thread: violations are now stable
  terminal.restore();

  EXPECT_EQ(terminal.content(), "");
  EXPECT_EQ(guard.strict_violations(), 1u);
  ASSERT_EQ(sink_violations.size(), 1u);
  EXPECT_EQ(std::string(sink_violations[0].code()),
            "runtime.strict_stdio_write");
  EXPECT_EQ(sink_violations[0].context().at("stream"), "stderr");
  EXPECT_EQ(sink_violations[0].context().at("origin"), "file-descriptor");
  ASSERT_EQ(guard.violations().size(), 1u);
}

TEST(StdioGuardTest, NestedActivationIsIdempotentAndReleaseIsCounted) {
  FakeTerminal terminal;
  TerminalStdioCapture guard;
  guard.activate();
  ASSERT_EQ(guard.depth(), 1);
  guard.activate();
  ASSERT_EQ(guard.depth(), 2);
  std::fprintf(stdout, "nested capture\n");
  guard.release();
  EXPECT_EQ(guard.depth(), 1);
  EXPECT_TRUE(guard.active());
  std::fprintf(stdout, "still captured\n");
  guard.release();
  // Idempotent extra release: no-op.
  guard.release();
  const bool restored_after_release = FakeTerminal::descriptors_restored();
  std::fprintf(stdout, "after full release\n");
  std::fflush(stdout);
  terminal.restore();

  EXPECT_TRUE(restored_after_release);
  EXPECT_EQ(guard.depth(), 0);
  EXPECT_EQ(terminal.content(), "after full release\n");
  ASSERT_EQ(guard.records().size(), 2u);
  EXPECT_EQ(guard.records()[0].text, "nested capture");
  EXPECT_EQ(guard.records()[1].text, "still captured");
}

TEST(StdioGuardTest, DestructorRestoresTheTerminalWhenReleaseIsForgotten) {
  FakeTerminal terminal;
  {
    TerminalStdioCapture guard;
    guard.activate();
    std::fprintf(stdout, "forgotten release\n");
  }
  const bool restored_after_scope = FakeTerminal::descriptors_restored();
  std::fprintf(stdout, "restored by destructor\n");
  std::fflush(stdout);
  terminal.restore();
  EXPECT_TRUE(restored_after_scope);
  EXPECT_EQ(terminal.content(), "restored by destructor\n");
}

TEST(StdioGuardTest, SecondConcurrentGuardIsRejectedWithStableCode) {
  FakeTerminal terminal;
  TerminalStdioCapture first;
  TerminalStdioCapture second;
  first.activate();
  bool rejected = false;
  Error conflict = Error("placeholder");
  try {
    second.activate();
  } catch (const Error &error) {
    rejected = true;
    conflict = error;
  }
  EXPECT_TRUE(first.active());
  first.release();
  // The slot is released with the owner: the second guard can now install.
  second.activate();
  std::fprintf(stderr, "second owner\n");
  second.release();
  terminal.restore();

  ASSERT_TRUE(rejected) << "expected the capture conflict";
  EXPECT_EQ(std::string(conflict.code()), "runtime.stdio_capture_conflict");
  EXPECT_EQ(conflict.context().at("streams")[0], "stdout");
  EXPECT_EQ(conflict.context().at("streams")[1], "stderr");
  EXPECT_FALSE(second.active());
  ASSERT_EQ(second.records().size(), 1u);
  EXPECT_EQ(second.records()[0].text, "second owner");
}

TEST(StdioGuardTest, PartialInstallationRollsBackTransactionally) {
  // Fault after the iostream layer is installed (step 1).
  {
    FakeTerminal terminal;
    TerminalStdioCapture::Options options;
    options.activation_fault = [](int step) {
      if (step == 1) {
        throw std::runtime_error("injected fault");
      }
    };
    TerminalStdioCapture guard(options);
    bool rejected = false;
    try {
      guard.activate();
    } catch (const Error &) {
      rejected = true;
    }
    const bool restored_after_fault = FakeTerminal::descriptors_restored();
    std::fprintf(stdout, "after rollback one\n");
    std::fflush(stdout);
    terminal.restore();
    ASSERT_TRUE(rejected) << "expected the activation failure";
    EXPECT_FALSE(guard.active());
    EXPECT_TRUE(restored_after_fault);
    EXPECT_EQ(terminal.content(), "after rollback one\n");
    // The slot is free again: a clean retry succeeds.
    TerminalStdioCapture retry;
    retry.activate();
    std::fprintf(stdout, "retry one\n");
    retry.release();
    EXPECT_EQ(retry.records().size(), 1u);
  }
  // Fault after the descriptor layer is installed (step 2): the rollback
  // must restore the raw descriptors and join the reader threads.
  {
    FakeTerminal terminal;
    TerminalStdioCapture::Options options;
    options.activation_fault = [](int step) {
      if (step == 2) {
        throw std::runtime_error("injected fault");
      }
    };
    TerminalStdioCapture guard(options);
    bool rejected = false;
    try {
      guard.activate();
    } catch (const Error &) {
      rejected = true;
    }
    const bool restored_after_fault = FakeTerminal::descriptors_restored();
    std::fprintf(stdout, "after rollback two\n");
    std::fflush(stdout);
    terminal.restore();
    ASSERT_TRUE(rejected) << "expected the activation failure";
    EXPECT_FALSE(guard.active());
    EXPECT_TRUE(restored_after_fault);
    EXPECT_EQ(terminal.content(), "after rollback two\n");
    TerminalStdioCapture retry;
    retry.activate();
    std::fprintf(stdout, "retry two\n");
    retry.release();
    EXPECT_EQ(retry.records().size(), 1u);
  }
}

TEST(StdioGuardTest, RestorationIsCompleteWhenReleaseReturns) {
  FakeTerminal terminal;
  std::vector<StdioCaptureRecord> delivered;
  TerminalStdioCapture::Options options;
  options.diagnostic_sink = collecting_sink(delivered);
  TerminalStdioCapture guard(options);
  guard.activate();
  std::fprintf(stdout, "diagnostic ordering\n");
  std::fprintf(stderr, "second stream\n");
  guard.release();
  // Post-release diagnostics print after restoration, never interleaved
  // with captured bytes.
  const bool restored_after_release = FakeTerminal::descriptors_restored();
  std::fprintf(stderr, "post release\n");
  std::fflush(stderr);
  terminal.restore();

  EXPECT_EQ(delivered.size(), 2u);
  EXPECT_TRUE(restored_after_release);
  EXPECT_EQ(terminal.content(), "post release\n");
  EXPECT_EQ(guard.captured_writes(), 2u);
}

TEST(StdioGuardTest, SourceAttributionFlowsIntoRecords) {
  FakeTerminal terminal;
  TerminalStdioCapture guard;
  guard.activate();
  // The iostream layer attributes synchronously at the writing thread, so
  // this ordering is deterministic.
  guard.set_source_attribution("plugin:com.acme.sparkline");
  std::cout << "attributed write\n";
  guard.set_source_attribution("");
  std::cerr << "reset write\n";
  guard.release();
  terminal.restore();

  ASSERT_EQ(guard.records().size(), 2u);
  EXPECT_EQ(guard.records()[0].attribution, "plugin:com.acme.sparkline");
  EXPECT_EQ(guard.records()[1].attribution, "unattributed");
}

TEST(StdioGuardTest, ReentrantSinkWriteIsRetainedWithoutRedelivery) {
  FakeTerminal terminal;
  TerminalStdioCapture::Options options;
  int calls = 0;
  options.diagnostic_sink = [&](const StdioCaptureRecord &) {
    if (++calls == 1) {
      std::cerr << "nested write\n";
    }
  };
  TerminalStdioCapture guard(options);
  guard.activate();
  std::cout << "first write\n";
  std::cout << "second write\n";
  guard.release();
  terminal.restore();

  EXPECT_EQ(calls, 2);
  const auto retained = guard.records();
  ASSERT_EQ(retained.size(), 3u);
  EXPECT_EQ(retained[0].text, "first write");
  EXPECT_EQ(retained[1].text, "nested write");
  EXPECT_EQ(retained[2].text, "second write");
  EXPECT_EQ(terminal.content(), "");
}

TEST(StdioGuardTest, FailingDiagnosticSinkIsCountedNotPropagated) {
  FakeTerminal terminal;
  TerminalStdioCapture::Options options;
  options.diagnostic_sink = [](const StdioCaptureRecord &) {
    throw std::runtime_error("sink down");
  };
  TerminalStdioCapture guard(options);
  guard.activate();
  std::fprintf(stdout, "captured anyway\n");
  guard.release();
  terminal.restore();

  EXPECT_EQ(guard.captured_writes(), 1u);
  EXPECT_EQ(guard.sink_failures(), 1u);
  // The record is still retained for later inspection.
  ASSERT_EQ(guard.records().size(), 1u);
  EXPECT_EQ(guard.records()[0].text, "captured anyway");
  EXPECT_EQ(terminal.content(), "");
}

TEST(StdioGuardTest, ClosedStreamAndBoundedRecordGrammars) {
  EXPECT_STREQ(avui::runtime::stdio_stream_name(StdioStream::Stdout), "stdout");
  EXPECT_STREQ(avui::runtime::stdio_stream_name(StdioStream::Stderr), "stderr");
  EXPECT_STREQ(avui::runtime::stdio_origin_name(StdioOrigin::Iostream),
               "iostream");
  EXPECT_STREQ(avui::runtime::stdio_origin_name(StdioOrigin::FileDescriptor),
               "file-descriptor");
  StdioStream stream = StdioStream::Stderr;
  ASSERT_TRUE(avui::runtime::stdio_stream_from_string("stdout", stream));
  EXPECT_EQ(stream, StdioStream::Stdout);
  StdioOrigin origin = StdioOrigin::Iostream;
  ASSERT_TRUE(
      avui::runtime::stdio_origin_from_string("file-descriptor", origin));
  EXPECT_EQ(origin, StdioOrigin::FileDescriptor);
  EXPECT_FALSE(avui::runtime::stdio_stream_from_string("stdlog", stream));
  EXPECT_FALSE(avui::runtime::stdio_origin_from_string("pipe", origin));
}

TEST(StdioGuardTest, ZeroBoundConfigurationIsRejected) {
  TerminalStdioCapture::Options options;
  options.max_records = 0;
  bool rejected = false;
  try {
    TerminalStdioCapture guard(options);
    (void)guard;
  } catch (const std::invalid_argument &) {
    rejected = true;
  }
  EXPECT_TRUE(rejected);
}

} // namespace

#endif // !_WIN32

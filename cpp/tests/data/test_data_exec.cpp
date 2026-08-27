// Process execution layer tests — file 06 §7.3 (AVUI-DAT-012…016, 020).
// Real POSIX processes; small and robust (echo/printf/ls/sleep/head).
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <string>
#include <thread>
#include <vector>

#include <avui/data/exec.hpp>

namespace avui::data::test {
namespace {

std::int64_t r_now() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

ExecResult run(ExecSpec spec) {
    return run_process(spec, std::make_shared<ProcessCancellation>());
}

// --- execution forms (§7.3.1, AVUI-DAT-012) ---

TEST(Exec, ArgvExecutesWithoutShell) {
    ExecSpec spec;
    spec.argv = {"/bin/echo", "hello"};
    const ExecResult r = run(spec);
    ASSERT_EQ(r.outcome, ExecOutcome::Exited);
    EXPECT_EQ(r.exit_code, 0);
    EXPECT_EQ(r.stdout_bytes, "hello\n");
    EXPECT_TRUE(r.ok(spec));
}

TEST(Exec, MetacharactersInArgvAreLiteral) {
    // The no-shell guarantee (AVUI-DAT-012): $, *, ;, |, redirections are
    // passed to the program untouched.
    ExecSpec spec;
    spec.argv = {"/bin/echo", "$HOME", "*", ";", "|", ">", "`id`"};
    const ExecResult r = run(spec);
    ASSERT_EQ(r.outcome, ExecOutcome::Exited);
    EXPECT_EQ(r.stdout_bytes, "$HOME * ; | > `id`\n");
}

TEST(Exec, ShlexTokenizesCmdStrings) {
    std::vector<std::string> out;
    TokenizeError error;
    // Single quotes are fully literal in POSIX: the backslash survives.
    ASSERT_TRUE(shlex_split("printf '%s\\n' \"a b\" c\\ d", out, error));
    EXPECT_EQ(out,
              (std::vector<std::string>{"printf", "%s\\n", "a b", "c d"}));
    ASSERT_TRUE(shlex_split("  a  'b c' d ", out, error));
    EXPECT_EQ(out, (std::vector<std::string>{"a", "b c", "d"}));
}

TEST(Exec, ShlexRejectsShellConstructs) {
    // AVUI-DAT-012: pipes, redirections, expansions in a cmd string are
    // syntax errors, not shell features.
    std::vector<std::string> out;
    TokenizeError error;
    for (const char* bad :
         {"ls | grep x", "a > b", "a < b", "a; b", "a & b", "$(id)", "`id`",
          "sh -c (x)", "unterminated 'quote", "unterminated \"quote"}) {
        EXPECT_FALSE(shlex_split(bad, out, error)) << bad;
    }
    // Quoted metacharacters are literal, not constructs.
    ASSERT_TRUE(shlex_split("echo 'a|b'", out, error));
    EXPECT_EQ(out, (std::vector<std::string>{"echo", "a|b"}));
    ASSERT_TRUE(shlex_split("sh -c '(x)'", out, error));
}

TEST(Exec, ShlexQuoteRoundTrip) {
    EXPECT_EQ(shlex_quote("plain-1.txt"), "plain-1.txt");
    EXPECT_EQ(shlex_quote(""), "''");
    EXPECT_EQ(shlex_quote("it's"), "'it'\\''s'");
}

TEST(Exec, ShellTrueRoutesThroughSh) {
    // The trusted escape hatch (AVUI-CFG-001): only here do shell
    // constructs work.
    ExecSpec spec;
    spec.shell = true;
    spec.shell_command = "echo hi | tr a-z A-Z";
    const ExecResult r = run(spec);
    ASSERT_EQ(r.outcome, ExecOutcome::Exited);
    EXPECT_EQ(r.stdout_bytes, "HI\n");
}

// --- process management (§7.3.2) ---

TEST(Exec, SpawnFailureIsStructured) {
    ExecSpec spec;
    spec.argv = {"/nonexistent/binary-xyz"};
    const ExecResult r = run(spec);
    EXPECT_EQ(r.outcome, ExecOutcome::SpawnFailed);
    EXPECT_FALSE(r.error.empty());
}

TEST(Exec, NonOkExitCodeClassifies) {
    ExecSpec spec;
    spec.argv = {"/bin/false"};
    const ExecResult r = run(spec);
    ASSERT_EQ(r.outcome, ExecOutcome::Exited);
    EXPECT_EQ(r.exit_code, 1);
    EXPECT_FALSE(r.ok(spec));
    // Declared ok codes reclassify (§7.3.1 ok_exit_codes).
    spec.ok_exit_codes = {0, 1};
    EXPECT_TRUE(r.ok(spec));
}

TEST(Exec, StderrCaptureKeepsTwoKiBHead) {
    // DS:DATA-016: structured error records carry the first 2 KiB of
    // captured stderr.
    ExecSpec spec;
    spec.shell = true;
    spec.shell_command = "i=0; while [ $i -lt 400 ]; do echo 0123456789 >&2; i=$((i+1)); done; exit 3";
    const ExecResult r = run(spec);
    ASSERT_EQ(r.outcome, ExecOutcome::Exited);
    EXPECT_EQ(r.exit_code, 3);
    EXPECT_EQ(r.stderr_head.size(), ExecSpec::kStderrHeadBytes);
    EXPECT_EQ(r.stderr_head.substr(0, 11), "0123456789\n");
}

TEST(Exec, StderrDispositions) {
    // AVUI-DAT-015: capture (default) / log / merge / ignore.
    ExecSpec spec;
    spec.argv = {"/bin/ls", "/nonexistent-path-xyz"};

    spec.stderr_mode = StderrDisposition::Capture;
    ExecResult r = run(spec);
    EXPECT_NE(r.stderr_head.find("nonexistent-path-xyz"), std::string::npos);
    EXPECT_TRUE(r.stdout_bytes.empty());

    spec.stderr_mode = StderrDisposition::Merge;
    r = run(spec);
    EXPECT_TRUE(r.stderr_head.empty());
    EXPECT_NE(r.stdout_bytes.find("nonexistent-path-xyz"), std::string::npos);

    spec.stderr_mode = StderrDisposition::Ignore;
    r = run(spec);
    EXPECT_TRUE(r.stderr_head.empty());
    EXPECT_TRUE(r.stdout_bytes.empty());

    spec.stderr_mode = StderrDisposition::Log;
    std::string logged;
    r = run_process(spec, std::make_shared<ProcessCancellation>(), {},
                    [&logged](std::string_view chunk) { logged += chunk; });
    EXPECT_NE(logged.find("nonexistent-path-xyz"), std::string::npos);
}

TEST(Exec, TimeoutRunsTheGraceSequence) {
    // AVUI-DAT-014: timeout targets the process tree with TERM → grace →
    // KILL. The child here IGNORES TERM, so KILL must land within grace.
    ExecSpec spec;
    spec.shell = true;
    spec.shell_command = "trap '' TERM; while :; do sleep 1; done";
    spec.timeout_ms = 300;
    spec.kill_grace_ms = 300;
    const std::int64_t start = r_now();
    const ExecResult r = run(spec);
    const std::int64_t elapsed = r_now() - start;
    EXPECT_EQ(r.outcome, ExecOutcome::Timeout);
    EXPECT_FALSE(r.error.empty());
    EXPECT_LT(elapsed, 3000) << "grace sequence took too long";
}

TEST(Exec, CancellationTerminatesTheTree) {
    // Cancellation reports cancellation, not failure (AVUI-RUN-036).
    ExecSpec spec;
    spec.shell = true;
    spec.shell_command = "sleep 30 & sleep 30; wait"; // a small tree
    spec.timeout_ms = 60000;
    auto cancel = std::make_shared<ProcessCancellation>();
    std::atomic<bool> done{false};
    ExecResult result;
    std::thread worker([&] {
        result = run_process(spec, cancel);
        done = true;
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(200));
    cancel->request();
    worker.join();
    EXPECT_EQ(result.outcome, ExecOutcome::Cancelled);
    EXPECT_LT(result.duration_ms, 10000);
}

TEST(Exec, MaxOutputTruncates) {
    // AVUI-DAT-013 / DS:DATA-011: exceeding max_output terminates the tree
    // with a truncation error rather than consuming memory.
    ExecSpec spec;
    spec.argv = {"/usr/bin/head", "-c", "10000000", "/dev/zero"};
    spec.max_output = 65536;
    const ExecResult r = run(spec);
    EXPECT_EQ(r.outcome, ExecOutcome::Truncated);
    EXPECT_LE(r.stdout_bytes.size(), 65536u + 65536u); // bounded (+ one read)
    EXPECT_NE(r.error.find("max_output"), std::string::npos);
}

TEST(Exec, EnvMergeAndClear) {
    ExecSpec spec;
    spec.argv = {"/usr/bin/env"};
    spec.env = {{"AVUI_TEST_SENTINEL", "xyz"}};
    ExecResult r = run(spec);
    EXPECT_NE(r.stdout_bytes.find("AVUI_TEST_SENTINEL=xyz"),
              std::string::npos);

    spec.env_clear = true;
    r = run(spec);
    // Empty base + the one declared variable, nothing inherited.
    EXPECT_EQ(r.stdout_bytes, "AVUI_TEST_SENTINEL=xyz\n");
}

TEST(Exec, StreamingChunkSinkSeesIncrementalOutput) {
    ExecSpec spec;
    spec.argv = {"/bin/echo", "chunked"};
    std::string chunks;
    const ExecResult r = run_process(
        spec, std::make_shared<ProcessCancellation>(),
        [&chunks](std::string_view c) { chunks += c; }, {});
    EXPECT_EQ(r.exit_code, 0);
    EXPECT_EQ(chunks, "chunked\n");
}

// --- sandbox hooks (§7.3.6, AVUI-DAT-020) ---

TEST(Exec, SandboxHookWrapsTheResolvedCommandLine) {
    SandboxHookRegistry hooks;
    hooks.register_hook("force-echo",
                        [](ExecSpec& spec, std::string&) {
                            spec.argv = {"/bin/echo", "wrapped"};
                            spec.shell = false;
                            return true;
                        });
    ExecSpec spec;
    spec.argv = {"/bin/false"};
    std::string error;
    ASSERT_TRUE(hooks.apply("force-echo", spec, error));
    const ExecResult r = run(spec);
    EXPECT_EQ(r.stdout_bytes, "wrapped\n");
    // Unknown hooks classify as spawn failures (declaration validation).
    EXPECT_FALSE(hooks.apply("not-registered", spec, error));
    EXPECT_NE(error.find("not-registered"), std::string::npos);
    // A failing hook is a spawn failure under §7.3.2.
    hooks.register_hook("broken", [](ExecSpec&, std::string& e) {
        e = "hook exploded";
        return false;
    });
    EXPECT_FALSE(hooks.apply("broken", spec, error));
}

} // namespace
} // namespace avui::data::test

// Command/process execution layer — file 06 §7.3 (AVUI-DAT-012…016, 020;
// AVUI-CFG-001/002).
//
// Execution forms (§7.3.1), in descending order of preference:
//   1. argv list — the default: exec-style invocation with NO shell
//      intermediary, ever (AVUI-DAT-012).
//   2. cmd string — tokenized with POSIX-shell lexical rules
//      (shlex.split(posix=True) semantics) at parse time and then executed
//      exactly like argv, WITHOUT a shell; pipes, redirections, and
//      expansions in the string are syntax errors, not shell features.
//   3. shell: true — the explicit trusted escape hatch: the string is routed
//      through `sh -c` (POSIX), flagged in diagnostics, and marks the
//      containing configuration document as an executable artifact
//      (AVUI-CFG-001). Validation-time rejection under non-owner-writable
//      documents / --no-shell (AVUI-CFG-002) is owned by the M4 loader; this
//      layer records the warning surface.
//
// Process management (§7.3.2): the framework manages process TREES, not
// processes. On POSIX each child starts in its own session (own process
// group); timeout/cancellation targets the group with kill_signal →
// kill_grace (default 2.0 s) → SIGKILL. On Windows each suspended child is
// assigned to a kill-on-close Job Object before it can run, and cancellation
// or timeout terminates the whole job atomically (AVUI-DAT-014). Output is read
// incrementally into bounded storage; exceeding max_output (default 8 MiB)
// terminates the tree and yields a truncation error (AVUI-DAT-013,
// DS:DATA-011). Child stderr supports capture (default) / log / merge /
// ignore and is NEVER written to the terminal (AVUI-DAT-015, DS:DATA-017).
// Failed executions produce structured error records: exit code or signal,
// the first 2 KiB of captured stderr, duration, provider address
// (DS:DATA-016).
//
// Execution runs on a bounded executor (AVUI-RUN-040), never on the
// UI-writer context; completions are posted to lane 2 by the caller.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace avui::data {

// --- cmd-string tokenization (§7.3.1 form 2, AVUI-DAT-012) ---

// POSIX-shell lexical rules (shlex.split(posix=True) analogue): whitespace
// separates words; single quotes are literal; double quotes preserve with
// backslash escapes of $ ` " \ and newline; a backslash outside quotes
// escapes the next byte. Unlike a shell, the result is NEVER re-expanded.
struct TokenizeError {
    std::string message;
    std::size_t position = 0; // byte offset into the input
};

// Tokenize a `cmd` string. Shell metacharacter constructs — pipes `|`,
// redirections `<` `>`, separators `&` `;`, subshells `(` `)`, expansions
// `$` and backticks — appearing UNQUOTED are syntax errors (AVUI-DAT-012:
// they are validation errors, not shell features). Returns false and fills
// `error` on failure.
bool shlex_split(std::string_view cmd, std::vector<std::string>& out,
                 TokenizeError& error);

// shlex.quote analogue (§7.3.3 rule 2): single-quote wrapping with the
// '\'' idiom; used ONLY under an explicit `shell: true` declaration and
// flagged in diagnostics as shell-quoted.
std::string shlex_quote(std::string_view value);

// --- execution declaration (§7.3.1/§7.3.2) ---

enum class StderrDisposition : std::uint8_t {
    Capture, // default: retained for diagnostics (2 KiB head in errors)
    Log,     // forwarded to the structured log sink (file-13 seam)
    Merge,   // folded into stdout before parsing
    Ignore,  // discarded at the OS level
};

bool stderr_disposition_from_string(std::string_view s,
                                    StderrDisposition& out) noexcept;
const char* to_string(StderrDisposition d) noexcept;

struct ExecSpec {
    // Exactly one of argv / shell_command is populated (forms 1/2 resolve
    // to argv at declaration time; form 3 stays a string for `sh -c`).
    std::vector<std::string> argv;
    bool shell = false;            // trusted escape hatch (AVUI-CFG-001)
    std::string shell_command;     // only when shell == true
    bool shell_quoted = false;     // argv params were shlex-quoted into the
                                   // command line (§7.3.3 rule 2; diagnostic)

    std::string cwd;               // empty = inherited
    std::map<std::string, std::string> env; // merged over inherited env
    bool env_clear = false;        // start from an empty environment

    std::uint64_t max_output = kDefaultMaxOutput; // DS:DATA-011
    StderrDisposition stderr_mode = StderrDisposition::Capture;
    std::vector<int> ok_exit_codes{0};

    std::int64_t timeout_ms = 30000;  // per-run limit (Table 7.9)
    int kill_signal = 15;             // SIGTERM (replaces TERM where supported)
    std::int64_t kill_grace_ms = 2000; // TERM → grace → KILL (AVUI-DAT-014)

    static constexpr std::uint64_t kDefaultMaxOutput = 8u * 1024u * 1024u;
    // Structured error records carry the first 2 KiB of stderr (DS:DATA-016).
    static constexpr std::size_t kStderrHeadBytes = 2048;
};

// --- execution result (§7.3.2 error records, DS:DATA-016) ---

enum class ExecOutcome : std::uint8_t {
    Exited,      // process exited; exit_code valid
    SpawnFailed, // fork/exec/sandbox-hook failure (§7.3.6 classification)
    Timeout,     // timeout_ms expired; tree killed via the grace sequence
    Truncated,   // max_output exceeded; tree killed (DS:DATA-011)
    Cancelled,   // cancellation requested (rebind/overlap-kill/stop):
                 // reported as cancellation, NOT failure (AVUI-RUN-036)
};

const char* to_string(ExecOutcome o) noexcept;

struct ExecResult {
    ExecOutcome outcome = ExecOutcome::Exited;
    int exit_code = -1;
    int term_signal = 0;      // terminating signal when the leader died by
                              // signal (informational; tree kill is ours)
    std::string stdout_bytes; // bounded by max_output
    std::string stderr_head;  // first 2 KiB of captured stderr
    std::int64_t duration_ms = 0; // monotonic
    std::string error;        // spawn-failure / truncation detail

    // Success classification: exited with a declared ok exit code.
    bool ok(const ExecSpec& spec) const;
};

// Cooperative cancellation of a running process tree. The executing worker
// observes request() (≤ 10 ms granularity) and runs the §7.3.2 grace
// sequence; callers never block on it.
class ProcessCancellation {
  public:
    void request() { requested_.store(true, std::memory_order_relaxed); }
    bool requested() const { return requested_.load(std::memory_order_relaxed); }

  private:
    std::atomic<bool> requested_{false};
};

// Streaming chunk sink (command-stream): invoked from the WORKER thread as
// stdout bytes arrive. Implementations must be thread-safe (queue posts
// are) and never block the worker for long.
using OutputChunkSink = std::function<void(std::string_view chunk)>;

// Structured-log sink for stderr disposition `log` (file-13 seam); invoked
// from the worker thread with bounded chunks.
using StderrLogSink = std::function<void(std::string_view chunk)>;

// Execute a process tree synchronously (call from a bounded executor
// worker — AVUI-RUN-040/AVUI-DAT-013). POSIX implementation: the child is
// executed without a shell in an owned process tree; the parent reads pipes
// incrementally, enforcing timeout/max_output/cancellation against the whole
// POSIX process group or Windows Job Object. `on_stdout_chunk`, when set,
// receives stdout incrementally (streaming providers); stdout_bytes still
// accumulates up to max_output.
ExecResult run_process(const ExecSpec& spec,
                       const std::shared_ptr<ProcessCancellation>& cancel,
                       const OutputChunkSink& on_stdout_chunk = {},
                       const StderrLogSink& stderr_log = {});

// --- sandbox integration hooks (§7.3.6, AVUI-DAT-020) ---
//
// A defined integration point, NOT a security guarantee: a hook receives
// the resolved argv, environment, and working directory and produces the
// actual command line executed (e.g. wrapping in bwrap). The framework
// validates the declaration (registered hook name), passes execution
// parameters through, and records hook use in diagnostics; it does NOT
// assert that the hook confines anything (the normative sandboxing claims
// are owned by spec file 14). A hook that fails to produce a command line
// classifies as a spawn failure under §7.3.2.
class SandboxHookRegistry {
  public:
    // name → wrapper. The wrapper transforms the execution declaration;
    // returning false fills `error` and classifies as a spawn failure.
    using WrapFn = std::function<bool(ExecSpec& spec, std::string& error)>;

    // Registration is closed and deterministic: names use the same stable
    // lowercase grammar as declarative hook references, empty wrappers are
    // rejected, and replacement must be explicit.
    void register_hook(std::string name, WrapFn fn, bool replace = false);
    bool has(std::string_view name) const;
    // Returns an owned wrapper suitable for asynchronous execution. Empty
    // means unregistered; copying avoids retaining the registry by pointer on
    // a worker that may outlive its embedding scope.
    WrapFn lookup(std::string_view name) const;
    // Applies the named hook; false = spawn failure classification.
    bool apply(std::string_view name, ExecSpec& spec, std::string& error) const;
    std::vector<std::string> names() const; // sorted (deterministic)

  private:
    std::map<std::string, WrapFn> hooks_;
};

} // namespace avui::data

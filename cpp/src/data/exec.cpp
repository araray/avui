// Process execution layer implementation — file 06 §7.3
// (AVUI-DAT-012…016, 020). POSIX (Linux); Windows Job Objects are a
// documented TODO stub (AVUI-DAT-014).
#include <avui/data/exec.hpp>

#include <algorithm>
#include <chrono>
#include <cstring>
#include <utility>

#ifndef _WIN32
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <poll.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

namespace avui::data {

const char* to_string(StderrDisposition d) noexcept {
    switch (d) {
    case StderrDisposition::Capture: return "capture";
    case StderrDisposition::Log:     return "log";
    case StderrDisposition::Merge:   return "merge";
    case StderrDisposition::Ignore:  return "ignore";
    }
    return "unknown";
}

bool stderr_disposition_from_string(std::string_view s,
                                    StderrDisposition& out) noexcept {
    static constexpr std::pair<std::string_view, StderrDisposition> kNames[] = {
        {"capture", StderrDisposition::Capture},
        {"log", StderrDisposition::Log},
        {"merge", StderrDisposition::Merge},
        {"ignore", StderrDisposition::Ignore},
    };
    for (const auto& [name, d] : kNames) {
        if (s == name) {
            out = d;
            return true;
        }
    }
    return false;
}

const char* to_string(ExecOutcome o) noexcept {
    switch (o) {
    case ExecOutcome::Exited:      return "exited";
    case ExecOutcome::SpawnFailed: return "spawn-failed";
    case ExecOutcome::Timeout:     return "timeout";
    case ExecOutcome::Truncated:   return "truncated";
    case ExecOutcome::Cancelled:   return "cancelled";
    }
    return "unknown";
}

bool ExecResult::ok(const ExecSpec& spec) const {
    if (outcome != ExecOutcome::Exited) {
        return false;
    }
    return std::find(spec.ok_exit_codes.begin(), spec.ok_exit_codes.end(),
                     exit_code) != spec.ok_exit_codes.end();
}

// --- shlex tokenization (§7.3.1 form 2, AVUI-DAT-012) ---

namespace {

// Unquoted shell metacharacter constructs are syntax errors in a `cmd`
// string (AVUI-DAT-012): pipes, redirections, command separators,
// subshells, and expansions. Quoted or backslash-escaped they are literal.
bool is_shell_metachar(char c) noexcept {
    switch (c) {
    case '|': case '&': case ';': case '<': case '>':
    case '(': case ')': case '$': case '`':
        return true;
    default:
        return false;
    }
}

} // namespace

bool shlex_split(std::string_view cmd, std::vector<std::string>& out,
                 TokenizeError& error) {
    out.clear();
    std::string word;
    bool have_word = false;
    std::size_t i = 0;
    const std::size_t n = cmd.size();

    const auto fail = [&error](std::string msg, std::size_t pos) {
        error.message = std::move(msg);
        error.position = pos;
        return false;
    };
    const auto flush = [&]() {
        if (have_word) {
            out.push_back(std::move(word));
            word.clear();
            have_word = false;
        }
    };

    while (i < n) {
        const char c = cmd[i];
        if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
            flush();
            ++i;
            continue;
        }
        have_word = true;
        if (c == '\\') {
            // Backslash escapes the next byte outside quotes; a backslash
            // before a newline is a line continuation (drops both).
            if (i + 1 >= n) {
                return fail("trailing backslash", i);
            }
            if (cmd[i + 1] != '\n') {
                word.push_back(cmd[i + 1]);
            }
            i += 2;
            continue;
        }
        if (c == '\'') {
            const std::size_t close = cmd.find('\'', i + 1);
            if (close == std::string_view::npos) {
                return fail("unterminated single quote", i);
            }
            word.append(cmd.substr(i + 1, close - i - 1));
            i = close + 1;
            continue;
        }
        if (c == '"') {
            // POSIX double quotes: backslash escapes only $ ` " \ newline.
            bool closed = false;
            std::size_t j = i + 1;
            while (j < n) {
                const char d = cmd[j];
                if (d == '"') {
                    closed = true;
                    ++j;
                    break;
                }
                if (d == '\\' && j + 1 < n &&
                    (cmd[j + 1] == '$' || cmd[j + 1] == '`' ||
                     cmd[j + 1] == '"' || cmd[j + 1] == '\\')) {
                    word.push_back(cmd[j + 1]);
                    j += 2;
                    continue;
                }
                if (d == '\\' && j + 1 < n && cmd[j + 1] == '\n') {
                    j += 2; // line continuation
                    continue;
                }
                word.push_back(d);
                ++j;
            }
            if (!closed) {
                return fail("unterminated double quote", i);
            }
            i = j;
            continue;
        }
        if (is_shell_metachar(c)) {
            return fail(std::string("shell metacharacter '") + c +
                            "' is a syntax error in a cmd string "
                            "(AVUI-DAT-012: no shell is ever invoked)",
                        i);
        }
        word.push_back(c);
        ++i;
    }
    flush();
    return true;
}

std::string shlex_quote(std::string_view value) {
    // shlex.quote: an empty string quotes to "''"; a string containing only
    // shell-safe characters passes through.
    if (value.empty()) {
        return "''";
    }
    const bool safe = value.find_first_not_of(
                          "abcdefghijklmnopqrstuvwxyz"
                          "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                          "0123456789_@%+=:,./-") == std::string_view::npos;
    if (safe) {
        return std::string(value);
    }
    std::string out = "'";
    for (const char c : value) {
        if (c == '\'') {
            out += "'\\''";
        } else {
            out.push_back(c);
        }
    }
    out += "'";
    return out;
}

// --- sandbox hooks (§7.3.6, AVUI-DAT-020) ---

void SandboxHookRegistry::register_hook(std::string name, WrapFn fn) {
    hooks_[std::move(name)] = std::move(fn);
}

bool SandboxHookRegistry::has(std::string_view name) const {
    return hooks_.find(std::string(name)) != hooks_.end();
}

bool SandboxHookRegistry::apply(std::string_view name, ExecSpec& spec,
                                std::string& error) const {
    const auto it = hooks_.find(std::string(name));
    if (it == hooks_.end()) {
        // Declaration validation failure (AVUI-DAT-020): the hook must be
        // registered; an unknown hook is a spawn failure at run time.
        error = "sandbox hook '" + std::string(name) + "' is not registered";
        return false;
    }
    return it->second(spec, error);
}

std::vector<std::string> SandboxHookRegistry::names() const {
    std::vector<std::string> out;
    out.reserve(hooks_.size());
    for (const auto& [name, unused] : hooks_) {
        (void)unused;
        out.push_back(name);
    }
    return out;
}

// --- process execution (§7.3.2) ---

#ifndef _WIN32

namespace {

int close_fd(int fd) {
    if (fd >= 0) {
        return ::close(fd);
    }
    return 0;
}

struct PipePair {
    int read = -1;
    int write = -1;
    bool open() { return ::pipe2(fds(), O_CLOEXEC) == 0; }
    int* fds() { return &read; }
    void close_read() { close_fd(read); read = -1; }
    void close_write() { close_fd(write); write = -1; }
    void close_all() { close_read(); close_write(); }
    ~PipePair() { close_all(); }
};

std::int64_t steady_now_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

// The §7.3.2 grace sequence against the process GROUP (AVUI-DAT-014):
// kill_signal → kill_grace → SIGKILL, then reap the leader.
void kill_tree(pid_t leader, int kill_signal, std::int64_t grace_ms) {
    const pid_t group = -leader; // the child is its own session leader
    ::kill(group, kill_signal);
    const std::int64_t deadline = steady_now_ms() + grace_ms;
    int status = 0;
    while (::waitpid(leader, &status, WNOHANG) == 0) {
        if (steady_now_ms() >= deadline) {
            ::kill(group, SIGKILL);
            break;
        }
        ::usleep(5000); // 5 ms reap polling inside the grace window
    }
    // Ensure the leader is reaped even if the grace branch killed it.
    while (::waitpid(leader, &status, 0) < 0 && errno == EINTR) {
    }
}

// Resolve argv[0] against PATH when it carries no slash (execve does no
// PATH search). Done in the PARENT, before fork: the child of a
// multithreaded process may only call async-signal-safe functions. A name
// that resolves nowhere is passed through unchanged so the exec failure
// surfaces through the status pipe as a structured spawn failure.
std::string resolve_executable(const std::string& program) {
    if (program.find('/') != std::string::npos) {
        return program;
    }
    const char* path = ::getenv("PATH");
    if (path == nullptr) {
        return program;
    }
    std::string_view rest(path);
    while (!rest.empty()) {
        const std::size_t colon = rest.find(':');
        const std::string_view dir = rest.substr(0, colon);
        rest = colon == std::string_view::npos
                   ? std::string_view{}
                   : rest.substr(colon + 1);
        if (dir.empty()) {
            continue;
        }
        std::string candidate = std::string(dir) + "/" + program;
        if (::access(candidate.c_str(), X_OK) == 0) {
            return candidate;
        }
    }
    return program;
}

} // namespace

ExecResult run_process(const ExecSpec& spec,
                       const std::shared_ptr<ProcessCancellation>& cancel,
                       const OutputChunkSink& on_stdout_chunk,
                       const StderrLogSink& stderr_log) {
    ExecResult result;
    const std::int64_t start_ms = steady_now_ms();

    // Resolve the actual argv (form 3 routes through `sh -c`, §7.3.1).
    std::vector<std::string> argv = spec.argv;
    if (spec.shell) {
        argv = {"/bin/sh", "-c", spec.shell_command};
    }
    if (argv.empty() || argv.front().empty()) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = "empty argv";
        return result;
    }
    argv.front() = resolve_executable(argv.front());

    // Build execve argument/environment arrays BEFORE fork: the child of a
    // multithreaded process may only call async-signal-safe functions
    // before exec (setsid/chdir/dup2/execve/write/_exit below).
    std::vector<char*> argv_c;
    argv_c.reserve(argv.size() + 1);
    for (const std::string& a : argv) {
        argv_c.push_back(const_cast<char*>(a.c_str()));
    }
    argv_c.push_back(nullptr);

    std::vector<std::string> env_storage;
    if (!spec.env_clear) {
        for (char** e = environ; e != nullptr && *e != nullptr; ++e) {
            const std::string entry(*e);
            const std::size_t eq = entry.find('=');
            const std::string key =
                eq == std::string::npos ? entry : entry.substr(0, eq);
            if (spec.env.find(key) == spec.env.end()) {
                env_storage.push_back(entry);
            }
        }
    }
    for (const auto& [key, value] : spec.env) {
        env_storage.push_back(key + "=" + value);
    }
    std::vector<char*> envp_c;
    envp_c.reserve(env_storage.size() + 1);
    for (const std::string& e : env_storage) {
        envp_c.push_back(const_cast<char*>(e.c_str()));
    }
    envp_c.push_back(nullptr);

    const bool capture_stderr = spec.stderr_mode == StderrDisposition::Capture ||
                                spec.stderr_mode == StderrDisposition::Log;
    PipePair out_pipe, err_pipe, status_pipe;
    if (!out_pipe.open() || (capture_stderr && !err_pipe.open()) ||
        !status_pipe.open()) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = std::string("pipe: ") + std::strerror(errno);
        return result;
    }

    const pid_t pid = ::fork();
    if (pid < 0) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = std::string("fork: ") + std::strerror(errno);
        return result;
    }
    if (pid == 0) {
        // Child: own session (own process group, AVUI-DAT-014) so the
        // grace sequence targets the whole tree.
        ::setsid();
        if (!spec.cwd.empty() && ::chdir(spec.cwd.c_str()) != 0) {
            const int e = errno;
            (void)!::write(status_pipe.write, &e, sizeof(e));
            ::_exit(127);
        }
        ::dup2(out_pipe.write, STDOUT_FILENO);
        switch (spec.stderr_mode) {
        case StderrDisposition::Capture:
        case StderrDisposition::Log:
            ::dup2(err_pipe.write, STDERR_FILENO);
            break;
        case StderrDisposition::Merge:
            // Folded into stdout before parsing (§7.3.2).
            ::dup2(out_pipe.write, STDERR_FILENO);
            break;
        case StderrDisposition::Ignore: {
            const int devnull = ::open("/dev/null", O_WRONLY);
            if (devnull >= 0) {
                ::dup2(devnull, STDERR_FILENO);
            }
            break;
        }
        }
        // Never write child stderr to the terminal (AVUI-DAT-015).
        out_pipe.close_all();
        err_pipe.close_all();
        status_pipe.close_read();
        // status_pipe.write stays open with O_CLOEXEC: a successful exec
        // closes it (parent reads EOF); a failed exec reports errno.
        ::execve(argv_c[0], argv_c.data(), envp_c.data());
        const int e = errno;
        (void)!::write(status_pipe.write, &e, sizeof(e));
        ::_exit(127);
    }

    // Parent: incremental bounded reads with poll(); enforce timeout,
    // max_output, and cancellation with the grace sequence.
    out_pipe.close_write();
    err_pipe.close_write();
    status_pipe.close_write();

    const std::int64_t deadline_ms =
        spec.timeout_ms > 0 ? start_ms + spec.timeout_ms
                            : std::numeric_limits<std::int64_t>::max();
    bool out_open = true;
    bool err_open = capture_stderr;
    bool status_open = true;
    bool killed = false;
    int status = 0;

    while (out_open || err_open || status_open) {
        if (!killed) {
            if (cancel != nullptr && cancel->requested()) {
                killed = true;
                result.outcome = ExecOutcome::Cancelled;
                kill_tree(pid, spec.kill_signal, spec.kill_grace_ms);
                break;
            }
            if (steady_now_ms() >= deadline_ms) {
                killed = true;
                result.outcome = ExecOutcome::Timeout;
                result.error = "timeout after " +
                               std::to_string(spec.timeout_ms) + " ms";
                kill_tree(pid, spec.kill_signal, spec.kill_grace_ms);
                break;
            }
        }

        struct pollfd fds[3];
        nfds_t nfds = 0;
        int out_idx = -1, err_idx = -1, status_idx = -1;
        if (out_open) {
            out_idx = static_cast<int>(nfds);
            fds[nfds++] = {out_pipe.read, POLLIN, 0};
        }
        if (err_open) {
            err_idx = static_cast<int>(nfds);
            fds[nfds++] = {err_pipe.read, POLLIN, 0};
        }
        if (status_open) {
            status_idx = static_cast<int>(nfds);
            fds[nfds++] = {status_pipe.read, POLLIN, 0};
        }
        // 10 ms slice: cancellation/timeout granularity (worker context,
        // never the UI thread).
        const int ready = ::poll(fds, nfds, 10);
        if (ready < 0) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        if (ready == 0) {
            continue;
        }

        char buf[65536];
        if (status_idx >= 0 && (fds[status_idx].revents & (POLLIN | POLLHUP)) != 0) {
            int child_errno = 0;
            const ssize_t got =
                ::read(status_pipe.read, &child_errno, sizeof(child_errno));
            if (got == 0) {
                status_open = false; // exec succeeded (CLOEXEC closed it)
            } else if (got < 0) {
                if (errno != EINTR) {
                    status_open = false; // read error: stop supervising it
                }
            } else if (got == static_cast<ssize_t>(sizeof(child_errno))) {
                status_open = false;
                result.outcome = ExecOutcome::SpawnFailed;
                result.error = "exec: " + std::string(std::strerror(child_errno));
                // Reap the failed child; drain nothing further.
                out_open = false;
                err_open = false;
                kill_tree(pid, SIGKILL, 0);
                break;
            }
        }
        if (out_idx >= 0 && (fds[out_idx].revents & (POLLIN | POLLHUP)) != 0) {
            const ssize_t got = ::read(out_pipe.read, buf, sizeof(buf));
            if (got <= 0) {
                out_open = false;
            } else {
                if (on_stdout_chunk) {
                    on_stdout_chunk(std::string_view(buf, static_cast<std::size_t>(got)));
                }
                // Bounded accumulation (AVUI-DAT-013, DS:DATA-011).
                if (result.stdout_bytes.size() +
                        static_cast<std::uint64_t>(got) >
                    spec.max_output) {
                    killed = true;
                    result.outcome = ExecOutcome::Truncated;
                    result.error = "output exceeded max_output (" +
                                   std::to_string(spec.max_output) + " bytes)";
                    kill_tree(pid, spec.kill_signal, spec.kill_grace_ms);
                    break;
                }
                result.stdout_bytes.append(buf, static_cast<std::size_t>(got));
            }
        }
        if (err_idx >= 0 && (fds[err_idx].revents & (POLLIN | POLLHUP)) != 0) {
            const ssize_t got = ::read(err_pipe.read, buf, sizeof(buf));
            if (got <= 0) {
                err_open = false;
            } else {
                if (stderr_log) {
                    stderr_log(std::string_view(buf, static_cast<std::size_t>(got)));
                }
                // The error record keeps the first 2 KiB (DS:DATA-016);
                // the rest is drained and discarded so the child never
                // blocks on a full pipe.
                if (result.stderr_head.size() < ExecSpec::kStderrHeadBytes) {
                    const std::size_t room =
                        ExecSpec::kStderrHeadBytes - result.stderr_head.size();
                    result.stderr_head.append(
                        buf, std::min<std::size_t>(
                                 room, static_cast<std::size_t>(got)));
                }
            }
        }
    }

    out_pipe.close_all();
    err_pipe.close_all();
    status_pipe.close_all();

    if (result.outcome == ExecOutcome::Exited && !killed) {
        while (::waitpid(pid, &status, 0) < 0 && errno == EINTR) {
        }
        if (WIFEXITED(status)) {
            result.exit_code = WEXITSTATUS(status);
        } else if (WIFSIGNALED(status)) {
            result.term_signal = WTERMSIG(status);
            result.exit_code = 128 + result.term_signal;
        }
    }
    result.duration_ms = steady_now_ms() - start_ms;
    return result;
}

#else // _WIN32 — TODO stub (AVUI-DAT-014: Job Objects)

ExecResult run_process(const ExecSpec&, const std::shared_ptr<ProcessCancellation>&,
                       const OutputChunkSink&, const StderrLogSink&) {
    // TODO(AVUI-DAT-014, Windows): assign each child to a Job Object
    // configured to kill the tree on close; termination via the job object
    // so descendants are included; where job assignment is unavailable, the
    // documented fallback is tree enumeration + termination with the
    // limitation recorded in diagnostics.
    ExecResult result;
    result.outcome = ExecOutcome::SpawnFailed;
    result.error = "process execution not implemented on this platform "
                   "(TODO AVUI-DAT-014: Windows Job Objects)";
    return result;
}

#endif

} // namespace avui::data

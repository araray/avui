// Process execution layer implementation — file 06 §7.3
// (AVUI-DAT-012…016, 020). POSIX sessions and Windows Job Objects provide
// equivalent bounded process-tree ownership (AVUI-DAT-014).
#ifdef _WIN32
#if !defined(_WIN32_WINNT) || _WIN32_WINNT < 0x0601
#undef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#endif
#include <avui/data/exec.hpp>

#include <algorithm>
#include <chrono>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <utility>

#ifndef _WIN32
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <poll.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#else
#include <avui/portable/windows.hpp>
#endif

#include "i18n_messages.hpp"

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

namespace {

bool valid_sandbox_hook_registry_name(std::string_view name) noexcept {
    if (name.empty() || name.front() < 'a' || name.front() > 'z' ||
        name.back() == '-') {
        return false;
    }
    bool previous_hyphen = false;
    for (const char character : name) {
        const bool lower = character >= 'a' && character <= 'z';
        const bool digit = character >= '0' && character <= '9';
        if (!lower && !digit && character != '-') {
            return false;
        }
        if (character == '-' && previous_hyphen) {
            return false;
        }
        previous_hyphen = character == '-';
    }
    return true;
}

} // namespace

void SandboxHookRegistry::register_hook(std::string name, WrapFn fn,
                                        bool replace) {
    if (!valid_sandbox_hook_registry_name(name)) {
        throw std::invalid_argument(
            "sandbox hook name must be a stable lowercase name");
    }
    if (!fn) {
        throw std::invalid_argument("sandbox hook must be callable");
    }
    const auto existing = hooks_.find(name);
    if (existing != hooks_.end()) {
        if (!replace) {
            throw std::invalid_argument("sandbox hook '" + name +
                                        "' is already registered");
        }
        existing->second = std::move(fn);
        return;
    }
    hooks_.emplace(std::move(name), std::move(fn));
}

bool SandboxHookRegistry::has(std::string_view name) const {
    return hooks_.find(std::string(name)) != hooks_.end();
}

SandboxHookRegistry::WrapFn
SandboxHookRegistry::lookup(std::string_view name) const {
    const auto it = hooks_.find(std::string(name));
    return it == hooks_.end() ? WrapFn{} : it->second;
}

bool SandboxHookRegistry::apply(std::string_view name, ExecSpec& spec,
                                std::string& error) const {
    const WrapFn hook = lookup(name);
    if (!hook) {
        // Declaration validation failure (AVUI-DAT-020): the hook must be
        // registered; an unknown hook is a spawn failure at run time.
        error = "sandbox hook '" + std::string(name) + "' is not registered";
        return false;
    }
    // Own the selected wrapper through delivery. A hook may explicitly
    // replace its registration; that replacement becomes visible only to the
    // next lookup and cannot destroy the currently executing std::function.
    return hook(spec, error);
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
                result.error = l10n::translate(
                    "data.command.timeout",
                    {{"timeout_ms", i18n::Argument::number(
                                        static_cast<double>(spec.timeout_ms))}});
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
                    result.error = l10n::translate(
                        "data.command.output_exceeded",
                        {{"max_output", i18n::Argument::number(
                                            static_cast<double>(
                                                spec.max_output))}});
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

#else // _WIN32 — Job Object process-tree ownership (AVUI-DAT-014)

namespace {

class WinHandle {
  public:
    WinHandle() = default;
    explicit WinHandle(HANDLE handle) : handle_(handle) {}
    ~WinHandle() { reset(); }

    WinHandle(const WinHandle&) = delete;
    WinHandle& operator=(const WinHandle&) = delete;

    WinHandle(WinHandle&& other) noexcept : handle_(other.release()) {}
    WinHandle& operator=(WinHandle&& other) noexcept {
        if (this != &other) {
            reset(other.release());
        }
        return *this;
    }

    bool valid() const noexcept {
        return handle_ != nullptr && handle_ != INVALID_HANDLE_VALUE;
    }
    HANDLE get() const noexcept { return handle_; }
    HANDLE release() noexcept {
        HANDLE value = handle_;
        handle_ = nullptr;
        return value;
    }
    void reset(HANDLE value = nullptr) noexcept {
        if (valid()) {
            ::CloseHandle(handle_);
        }
        handle_ = value;
    }

  private:
    HANDLE handle_ = nullptr;
};

std::int64_t steady_now_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

std::string win_error(std::string_view operation,
                      DWORD code = ::GetLastError()) {
    return std::string(operation) + " failed (Win32 error " +
           std::to_string(code) + ")";
}

bool utf8_to_wide(std::string_view input, std::wstring& output,
                  std::string& error, std::string_view field) {
    output.clear();
    if (input.empty()) {
        return true;
    }
    if (input.size() >
        static_cast<std::size_t>(std::numeric_limits<int>::max())) {
        error =
            std::string(field) + " exceeds the Windows UTF-8 conversion bound";
        return false;
    }
    const int bytes = static_cast<int>(input.size());
    const int required = ::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
                                               input.data(), bytes, nullptr, 0);
    if (required <= 0) {
        error = std::string(field) + " is not valid UTF-8";
        return false;
    }
    output.resize(static_cast<std::size_t>(required));
    if (::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, input.data(),
                              bytes, output.data(), required) != required) {
        error = win_error("MultiByteToWideChar");
        output.clear();
        return false;
    }
    return true;
}

// Microsoft C-runtime command-line quoting. This preserves one declared argv
// element as exactly one child argv element, including empty strings and runs
// of backslashes before quotes (AVUI-DAT-012).
std::wstring quote_windows_argument(std::wstring_view argument) {
    if (!argument.empty() &&
        argument.find_first_of(L" \t\n\v\"") == std::wstring_view::npos) {
        return std::wstring(argument);
    }
    std::wstring quoted(1, L'"');
    std::size_t backslashes = 0;
    for (const wchar_t character : argument) {
        if (character == L'\\') {
            ++backslashes;
            continue;
        }
        if (character == L'"') {
            quoted.append(backslashes * 2 + 1, L'\\');
            quoted.push_back(L'"');
        } else {
            quoted.append(backslashes, L'\\');
            quoted.push_back(character);
        }
        backslashes = 0;
    }
    quoted.append(backslashes * 2, L'\\');
    quoted.push_back(L'"');
    return quoted;
}

bool command_line_for(const ExecSpec& spec, std::wstring& command_line,
                      std::string& error) {
    command_line.clear();
    if (spec.shell) {
        DWORD required = ::GetEnvironmentVariableW(L"COMSPEC", nullptr, 0);
        std::wstring shell = L"cmd.exe";
        if (required > 1) {
            std::wstring value(static_cast<std::size_t>(required), L'\0');
            const DWORD copied =
                ::GetEnvironmentVariableW(L"COMSPEC", value.data(), required);
            if (copied != 0 && copied < required) {
                value.resize(copied);
                shell = std::move(value);
            }
        }
        std::wstring source;
        if (!utf8_to_wide(spec.shell_command, source, error, "shell command")) {
            return false;
        }
        // `shell: true` is the explicit escape hatch: cmd.exe owns parsing of
        // the raw command between the outer /S /C quotes.
        command_line =
            quote_windows_argument(shell) + L" /D /S /C \"" + source + L"\"";
        return true;
    }
    if (spec.argv.empty() || spec.argv.front().empty()) {
        error = "empty argv";
        return false;
    }
    for (std::size_t index = 0; index < spec.argv.size(); ++index) {
        std::wstring argument;
        if (!utf8_to_wide(spec.argv[index], argument, error,
                          "argv[" + std::to_string(index) + "]")) {
            return false;
        }
        if (!command_line.empty()) {
            command_line.push_back(L' ');
        }
        command_line += quote_windows_argument(argument);
    }
    return true;
}

struct WideCaseLess {
    bool operator()(const std::wstring& left,
                    const std::wstring& right) const noexcept {
        return ::CompareStringOrdinal(
                   left.data(), static_cast<int>(left.size()), right.data(),
                   static_cast<int>(right.size()), TRUE) == CSTR_LESS_THAN;
    }
};

bool environment_for(const ExecSpec& spec, std::vector<wchar_t>& block,
                     std::string& error) {
    std::map<std::wstring, std::wstring, WideCaseLess> values;
    if (!spec.env_clear) {
        LPWCH inherited = ::GetEnvironmentStringsW();
        if (inherited == nullptr) {
            error = win_error("GetEnvironmentStringsW");
            return false;
        }
        for (const wchar_t* entry = inherited; *entry != L'\0';) {
            const std::wstring item(entry);
            const std::size_t separator =
                item.find(L'=', !item.empty() && item.front() == L'=' ? 1 : 0);
            if (separator != std::wstring::npos) {
                values[item.substr(0, separator)] = item.substr(separator + 1);
            }
            entry += item.size() + 1;
        }
        ::FreeEnvironmentStringsW(inherited);
    }
    for (const auto& [key, value] : spec.env) {
        if (key.empty() || key.find('=') != std::string::npos) {
            error = "environment variable names must be non-empty and contain "
                    "no '='";
            return false;
        }
        std::wstring wide_key;
        std::wstring wide_value;
        if (!utf8_to_wide(key, wide_key, error, "environment variable name") ||
            !utf8_to_wide(value, wide_value, error,
                          "environment variable value")) {
            return false;
        }
        values[std::move(wide_key)] = std::move(wide_value);
    }

    block.clear();
    for (const auto& [key, value] : values) {
        block.insert(block.end(), key.begin(), key.end());
        block.push_back(L'=');
        block.insert(block.end(), value.begin(), value.end());
        block.push_back(L'\0');
    }
    if (block.empty()) {
        block.push_back(L'\0');
    }
    block.push_back(L'\0');
    return true;
}

bool make_pipe(WinHandle& read, WinHandle& write, std::string& error) {
    SECURITY_ATTRIBUTES security{};
    security.nLength = sizeof(security);
    security.bInheritHandle = TRUE;
    HANDLE read_handle = nullptr;
    HANDLE write_handle = nullptr;
    if (!::CreatePipe(&read_handle, &write_handle, &security, 0)) {
        error = win_error("CreatePipe");
        return false;
    }
    read.reset(read_handle);
    write.reset(write_handle);
    if (!::SetHandleInformation(read.get(), HANDLE_FLAG_INHERIT, 0)) {
        error = win_error("SetHandleInformation");
        return false;
    }
    return true;
}

enum class PipeState { Open, Closed, Failed };

template <typename ChunkFn>
PipeState drain_pipe(WinHandle& pipe, ChunkFn&& consume, std::string& error) {
    for (;;) {
        DWORD available = 0;
        if (!::PeekNamedPipe(pipe.get(), nullptr, 0, nullptr, &available,
                             nullptr)) {
            const DWORD code = ::GetLastError();
            if (code == ERROR_BROKEN_PIPE) {
                pipe.reset();
                return PipeState::Closed;
            }
            error = win_error("PeekNamedPipe", code);
            return PipeState::Failed;
        }
        if (available == 0) {
            return PipeState::Open;
        }
        char buffer[65536];
        const DWORD wanted =
            std::min<DWORD>(available, static_cast<DWORD>(sizeof(buffer)));
        DWORD received = 0;
        if (!::ReadFile(pipe.get(), buffer, wanted, &received, nullptr)) {
            const DWORD code = ::GetLastError();
            if (code == ERROR_BROKEN_PIPE) {
                pipe.reset();
                return PipeState::Closed;
            }
            error = win_error("ReadFile", code);
            return PipeState::Failed;
        }
        if (received == 0) {
            pipe.reset();
            return PipeState::Closed;
        }
        if (!consume(std::string_view(buffer, received))) {
            return PipeState::Failed;
        }
    }
}

} // namespace

ExecResult run_process(const ExecSpec& spec,
                       const std::shared_ptr<ProcessCancellation>& cancel,
                       const OutputChunkSink& on_stdout_chunk,
                       const StderrLogSink& stderr_log) {
    ExecResult result;
    const std::int64_t start_ms = steady_now_ms();
    (void)spec.kill_signal; // Windows termination is atomic at the Job Object.

    std::wstring command_line;
    std::vector<wchar_t> environment;
    std::wstring cwd;
    if (!command_line_for(spec, command_line, result.error) ||
        !environment_for(spec, environment, result.error) ||
        (!spec.cwd.empty() &&
         !utf8_to_wide(spec.cwd, cwd, result.error, "working directory"))) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }

    const bool capture_stderr =
        spec.stderr_mode == StderrDisposition::Capture ||
        spec.stderr_mode == StderrDisposition::Log;
    WinHandle stdout_read, stdout_write, stderr_read, stderr_write;
    if (!make_pipe(stdout_read, stdout_write, result.error) ||
        (capture_stderr &&
         !make_pipe(stderr_read, stderr_write, result.error))) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }

    SECURITY_ATTRIBUTES inheritable{};
    inheritable.nLength = sizeof(inheritable);
    inheritable.bInheritHandle = TRUE;
    WinHandle null_input(
        ::CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                      &inheritable, OPEN_EXISTING, 0, nullptr));
    WinHandle null_error;
    if (spec.stderr_mode == StderrDisposition::Ignore) {
        null_error.reset(::CreateFileW(
            L"NUL", GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
            &inheritable, OPEN_EXISTING, 0, nullptr));
    }
    if (!null_input.valid() || (spec.stderr_mode == StderrDisposition::Ignore &&
                                !null_error.valid())) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = win_error("CreateFileW(NUL)");
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }

    HANDLE stderr_target = stderr_write.get();
    if (spec.stderr_mode == StderrDisposition::Merge) {
        stderr_target = stdout_write.get();
    } else if (spec.stderr_mode == StderrDisposition::Ignore) {
        stderr_target = null_error.get();
    }
    std::vector<HANDLE> inherited_handles;
    for (HANDLE candidate :
         {null_input.get(), stdout_write.get(), stderr_target}) {
        if (std::find(inherited_handles.begin(), inherited_handles.end(),
                      candidate) == inherited_handles.end()) {
            inherited_handles.push_back(candidate);
        }
    }

    SIZE_T attribute_bytes = 0;
    (void)::InitializeProcThreadAttributeList(nullptr, 1, 0, &attribute_bytes);
    std::vector<unsigned char> attribute_storage(attribute_bytes);
    auto* attributes =
        reinterpret_cast<PPROC_THREAD_ATTRIBUTE_LIST>(attribute_storage.data());
    bool attributes_initialized = false;
    if (attribute_bytes == 0 ||
        !(attributes_initialized =
              ::InitializeProcThreadAttributeList(attributes, 1, 0,
                                                  &attribute_bytes) != FALSE) ||
        !::UpdateProcThreadAttribute(
            attributes, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
            inherited_handles.data(), inherited_handles.size() * sizeof(HANDLE),
            nullptr, nullptr)) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = win_error("process handle-list setup");
        result.duration_ms = steady_now_ms() - start_ms;
        if (attributes_initialized) {
            ::DeleteProcThreadAttributeList(attributes);
        }
        return result;
    }

    STARTUPINFOEXW startup{};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = null_input.get();
    startup.StartupInfo.hStdOutput = stdout_write.get();
    startup.StartupInfo.hStdError = stderr_target;
    startup.lpAttributeList = attributes;

    WinHandle job(::CreateJobObjectW(nullptr, nullptr));
    if (!job.valid()) {
        ::DeleteProcThreadAttributeList(attributes);
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = win_error("CreateJobObjectW");
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags =
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!::SetInformationJobObject(job.get(), JobObjectExtendedLimitInformation,
                                   &limits, sizeof(limits))) {
        ::DeleteProcThreadAttributeList(attributes);
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = win_error("SetInformationJobObject");
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }

    PROCESS_INFORMATION process_info{};
    const DWORD creation_flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT |
                                 CREATE_NO_WINDOW |
                                 EXTENDED_STARTUPINFO_PRESENT;
    const BOOL created = ::CreateProcessW(
        nullptr, command_line.data(), nullptr, nullptr, TRUE, creation_flags,
        environment.data(), cwd.empty() ? nullptr : cwd.c_str(),
        &startup.StartupInfo, &process_info);
    const DWORD create_error = created ? ERROR_SUCCESS : ::GetLastError();
    ::DeleteProcThreadAttributeList(attributes);
    if (!created) {
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = win_error("CreateProcessW", create_error);
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }

    WinHandle process(process_info.hProcess);
    WinHandle thread(process_info.hThread);
    if (!::AssignProcessToJobObject(job.get(), process.get())) {
        const DWORD code = ::GetLastError();
        (void)::TerminateProcess(process.get(), 1);
        (void)::WaitForSingleObject(process.get(), INFINITE);
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = win_error("AssignProcessToJobObject", code);
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }
    if (::ResumeThread(thread.get()) == static_cast<DWORD>(-1)) {
        const DWORD code = ::GetLastError();
        (void)::TerminateJobObject(job.get(), 1);
        (void)::WaitForSingleObject(process.get(), INFINITE);
        result.outcome = ExecOutcome::SpawnFailed;
        result.error = win_error("ResumeThread", code);
        result.duration_ms = steady_now_ms() - start_ms;
        return result;
    }
    thread.reset();
    stdout_write.reset();
    stderr_write.reset();
    null_error.reset();
    null_input.reset();

    const std::int64_t deadline_ms =
        spec.timeout_ms > 0 ? start_ms + spec.timeout_ms
                            : std::numeric_limits<std::int64_t>::max();
    bool process_done = false;
    bool killed = false;
    const auto terminate_tree = [&] {
        (void)::TerminateJobObject(job.get(), 1);
        (void)::WaitForSingleObject(process.get(), INFINITE);
        process_done = true;
    };

    while (stdout_read.valid() || stderr_read.valid() || !process_done) {
        if (!killed && cancel != nullptr && cancel->requested()) {
            killed = true;
            result.outcome = ExecOutcome::Cancelled;
            terminate_tree();
        } else if (!killed && steady_now_ms() >= deadline_ms) {
            killed = true;
            result.outcome = ExecOutcome::Timeout;
            result.error = l10n::translate(
                "data.command.timeout",
                {{"timeout_ms", i18n::Argument::number(
                                    static_cast<double>(spec.timeout_ms))}});
            terminate_tree();
        }

        if (stdout_read.valid()) {
            const PipeState state = drain_pipe(
                stdout_read,
                [&](std::string_view chunk) {
                    if (on_stdout_chunk) {
                        on_stdout_chunk(chunk);
                    }
                    if (chunk.size() >
                        spec.max_output -
                            std::min<std::uint64_t>(result.stdout_bytes.size(),
                                                    spec.max_output)) {
                        killed = true;
                        result.outcome = ExecOutcome::Truncated;
                        result.error = l10n::translate(
                            "data.command.output_exceeded",
                            {{"max_output", i18n::Argument::number(
                                                static_cast<double>(
                                                    spec.max_output))}});
                        terminate_tree();
                        return false;
                    }
                    result.stdout_bytes.append(chunk.data(), chunk.size());
                    return true;
                },
                result.error);
            if (state == PipeState::Failed && !killed) {
                killed = true;
                result.outcome = ExecOutcome::SpawnFailed;
                terminate_tree();
            }
        }
        if (stderr_read.valid()) {
            const PipeState state = drain_pipe(
                stderr_read,
                [&](std::string_view chunk) {
                    if (stderr_log) {
                        stderr_log(chunk);
                    }
                    const std::size_t room =
                        ExecSpec::kStderrHeadBytes -
                        std::min(result.stderr_head.size(),
                                 ExecSpec::kStderrHeadBytes);
                    result.stderr_head.append(chunk.data(),
                                              std::min(room, chunk.size()));
                    return true;
                },
                result.error);
            if (state == PipeState::Failed && !killed) {
                killed = true;
                result.outcome = ExecOutcome::SpawnFailed;
                terminate_tree();
            }
        }
        if (!process_done) {
            const DWORD waited = ::WaitForSingleObject(process.get(), 10);
            if (waited == WAIT_OBJECT_0) {
                process_done = true;
            } else if (waited == WAIT_FAILED) {
                killed = true;
                result.outcome = ExecOutcome::SpawnFailed;
                result.error = win_error("WaitForSingleObject");
                terminate_tree();
            }
        } else if (stdout_read.valid() || stderr_read.valid()) {
            ::Sleep(1);
        }
    }

    if (result.outcome == ExecOutcome::Exited && !killed) {
        DWORD exit_code = 0;
        if (::GetExitCodeProcess(process.get(), &exit_code)) {
            result.exit_code = static_cast<int>(exit_code);
        } else {
            result.outcome = ExecOutcome::SpawnFailed;
            result.error = win_error("GetExitCodeProcess");
        }
    }
    result.duration_ms = steady_now_ms() - start_ms;
    return result;
}

#endif

} // namespace avui::data

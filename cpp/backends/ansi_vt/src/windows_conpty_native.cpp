// Native hosted-child ConPTY transport for AVUI-BCK-009. The direct AVUI
// runner never selects this path; only an explicit hosted session owns HPCON.
#include <avui/backend/windows_conpty.hpp>

#include "windows_conpty_state.hpp"

#if !defined(_WIN32_WINNT) || _WIN32_WINNT < 0x0A00
#undef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <algorithm>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <map>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

namespace avui::backend::ansi_vt {
namespace {

constexpr DWORD_PTR kProcThreadAttributePseudoConsole = 0x00020016;
constexpr std::size_t kMaximumCommandLineCharacters = 32767;
constexpr DWORD kMaximumPipeChunk = 64 * 1024;

using PseudoConsoleHandle = HANDLE;
using CreatePseudoConsoleFn = HRESULT(WINAPI*)(COORD, HANDLE, HANDLE, DWORD,
                                               PseudoConsoleHandle*);
using ResizePseudoConsoleFn = HRESULT(WINAPI*)(PseudoConsoleHandle, COORD);
using ClosePseudoConsoleFn = void(WINAPI*)(PseudoConsoleHandle);

template <typename Function>
Function load_function(HMODULE module, const char* name) noexcept {
    const FARPROC address = ::GetProcAddress(module, name);
    Function function = nullptr;
    static_assert(sizeof(function) == sizeof(address),
                  "Windows function pointers must match FARPROC size");
    std::memcpy(&function, &address, sizeof(function));
    return function;
}

std::string win_error(std::string_view operation,
                      DWORD code = ::GetLastError()) {
    return std::string(operation) + " failed (Win32 error " +
           std::to_string(code) + ")";
}

std::string hresult_error(std::string_view operation, HRESULT result) {
    return std::string(operation) + " failed (HRESULT " +
           std::to_string(static_cast<std::uint32_t>(result)) + ")";
}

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
        HANDLE handle = handle_;
        handle_ = nullptr;
        return handle;
    }
    void reset(HANDLE handle = nullptr) noexcept {
        if (valid()) {
            (void)::CloseHandle(handle_);
        }
        handle_ = handle;
    }

private:
    HANDLE handle_ = nullptr;
};

class EnvironmentStrings {
public:
    EnvironmentStrings() : value_(::GetEnvironmentStringsW()) {}
    ~EnvironmentStrings() {
        if (value_ != nullptr) {
            (void)::FreeEnvironmentStringsW(value_);
        }
    }

    EnvironmentStrings(const EnvironmentStrings&) = delete;
    EnvironmentStrings& operator=(const EnvironmentStrings&) = delete;

    LPWCH get() const noexcept { return value_; }

private:
    LPWCH value_ = nullptr;
};

class ProcThreadAttributes {
public:
    ProcThreadAttributes() = default;
    ~ProcThreadAttributes() {
        if (initialized_) {
            ::DeleteProcThreadAttributeList(list());
        }
    }

    ProcThreadAttributes(const ProcThreadAttributes&) = delete;
    ProcThreadAttributes& operator=(const ProcThreadAttributes&) = delete;

    void initialize(PseudoConsoleHandle pseudo_console) {
        SIZE_T bytes = 0;
        (void)::InitializeProcThreadAttributeList(nullptr, 1, 0, &bytes);
        if (bytes == 0) {
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      win_error("ConPTY attribute-list size"));
        }
        storage_.resize(bytes);
        if (!::InitializeProcThreadAttributeList(list(), 1, 0, &bytes)) {
            throw HostedTerminalError(
                HostedTerminalErrorKind::SpawnFailed, "initialize",
                win_error("ConPTY attribute-list initialization"));
        }
        initialized_ = true;
        if (!::UpdateProcThreadAttribute(
                list(), 0, kProcThreadAttributePseudoConsole, pseudo_console,
                sizeof(PseudoConsoleHandle), nullptr, nullptr)) {
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      win_error("ConPTY process attribute"));
        }
    }

    PPROC_THREAD_ATTRIBUTE_LIST list() noexcept {
        return reinterpret_cast<PPROC_THREAD_ATTRIBUTE_LIST>(storage_.data());
    }

private:
    std::vector<unsigned char> storage_;
    bool initialized_ = false;
};

struct PseudoConsoleApi {
    CreatePseudoConsoleFn create = nullptr;
    ResizePseudoConsoleFn resize = nullptr;
    ClosePseudoConsoleFn close = nullptr;

    static PseudoConsoleApi load() {
        const HMODULE kernel = ::GetModuleHandleW(L"kernel32.dll");
        if (kernel == nullptr) {
            throw HostedTerminalError(HostedTerminalErrorKind::Unavailable,
                                      "initialize",
                                      win_error("GetModuleHandleW"));
        }
        PseudoConsoleApi api;
        api.create =
            load_function<CreatePseudoConsoleFn>(kernel, "CreatePseudoConsole");
        api.resize =
            load_function<ResizePseudoConsoleFn>(kernel, "ResizePseudoConsole");
        api.close =
            load_function<ClosePseudoConsoleFn>(kernel, "ClosePseudoConsole");
        if (api.create == nullptr || api.resize == nullptr ||
            api.close == nullptr) {
            throw HostedTerminalError(
                HostedTerminalErrorKind::Unavailable, "initialize",
                "ConPTY requires Windows 10 version 1809 or newer");
        }
        return api;
    }
};

std::wstring utf8_to_wide(std::string_view input, std::string_view field) {
    if (input.empty()) {
        return {};
    }
    if (input.size() >
        static_cast<std::size_t>(std::numeric_limits<int>::max())) {
        throw HostedTerminalError(
            HostedTerminalErrorKind::InvalidArgument, "configure",
            std::string(field) + " exceeds the Windows conversion bound");
    }
    const int bytes = static_cast<int>(input.size());
    const int required = ::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
                                               input.data(), bytes, nullptr, 0);
    if (required <= 0) {
        throw HostedTerminalError(HostedTerminalErrorKind::InvalidArgument,
                                  "configure",
                                  std::string(field) + " is not valid UTF-8");
    }
    std::wstring result(static_cast<std::size_t>(required), L'\0');
    if (::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, input.data(),
                              bytes, result.data(), required) != required) {
        throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                  "initialize",
                                  win_error("MultiByteToWideChar"));
    }
    return result;
}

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

std::wstring command_line_for(const HostedTerminalSpec& spec) {
    std::wstring command_line;
    for (std::size_t index = 0; index < spec.argv.size(); ++index) {
        if (!command_line.empty()) {
            command_line.push_back(L' ');
        }
        command_line += quote_windows_argument(utf8_to_wide(
            spec.argv[index], "argv[" + std::to_string(index) + "]"));
        if (command_line.size() >= kMaximumCommandLineCharacters) {
            throw HostedTerminalError(
                HostedTerminalErrorKind::InvalidArgument, "configure",
                "hosted terminal command line exceeds 32766 characters");
        }
    }
    return command_line;
}

struct WideCaseLess {
    bool operator()(const std::wstring& left,
                    const std::wstring& right) const noexcept {
        return ::CompareStringOrdinal(
                   left.data(), static_cast<int>(left.size()), right.data(),
                   static_cast<int>(right.size()), TRUE) == CSTR_LESS_THAN;
    }
};

std::vector<wchar_t> environment_for(const HostedTerminalSpec& spec) {
    std::map<std::wstring, std::wstring, WideCaseLess> values;
    if (!spec.env_clear) {
        EnvironmentStrings inherited;
        if (inherited.get() == nullptr) {
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      win_error("GetEnvironmentStringsW"));
        }
        for (const wchar_t* entry = inherited.get(); *entry != L'\0';) {
            const std::wstring item(entry);
            const std::size_t separator =
                item.find(L'=', !item.empty() && item.front() == L'=' ? 1 : 0);
            if (separator != std::wstring::npos) {
                values[item.substr(0, separator)] = item.substr(separator + 1);
            }
            entry += item.size() + 1;
        }
    }
    for (const auto& [key, value] : spec.env) {
        values[utf8_to_wide(key, "environment name")] =
            utf8_to_wide(value, "environment value");
    }

    std::vector<wchar_t> block;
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
    return block;
}

std::pair<WinHandle, WinHandle> make_pipe(std::string_view operation) {
    HANDLE read = nullptr;
    HANDLE write = nullptr;
    if (!::CreatePipe(&read, &write, nullptr, 0)) {
        throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                  "initialize", win_error(operation));
    }
    return {WinHandle(read), WinHandle(write)};
}

class NativeConptySession final : public HostedTerminalSession {
public:
    explicit NativeConptySession(HostedTerminalSpec spec)
        : spec_(std::move(spec)),
          buffers_(spec_.max_pending_input_bytes,
                   spec_.max_pending_output_bytes) {}

    ~NativeConptySession() override { close(); }

    NativeConptySession(const NativeConptySession&) = delete;
    NativeConptySession& operator=(const NativeConptySession&) = delete;

    void start() {
        validate_hosted_terminal_spec(spec_);
        api_ = PseudoConsoleApi::load();
        std::wstring command_line = command_line_for(spec_);
        std::vector<wchar_t> environment = environment_for(spec_);
        const std::wstring cwd = utf8_to_wide(spec_.cwd, "working directory");

        auto [pseudo_input, host_input] =
            make_pipe("ConPTY input pipe creation");
        auto [host_output, pseudo_output] =
            make_pipe("ConPTY output pipe creation");

        const COORD initial{
            static_cast<SHORT>(spec_.initial_size.width),
            static_cast<SHORT>(spec_.initial_size.height),
        };
        PseudoConsoleHandle pseudo = nullptr;
        const HRESULT created = api_.create(initial, pseudo_input.get(),
                                            pseudo_output.get(), 0, &pseudo);
        if (FAILED(created)) {
            const HostedTerminalErrorKind kind =
                created == E_NOTIMPL ||
                        created == HRESULT_FROM_WIN32(ERROR_NOT_SUPPORTED)
                    ? HostedTerminalErrorKind::Unavailable
                    : HostedTerminalErrorKind::SpawnFailed;
            throw HostedTerminalError(
                kind, "initialize",
                hresult_error("CreatePseudoConsole", created));
        }
        {
            std::lock_guard<std::mutex> lock(control_mutex_);
            pseudo_console_ = pseudo;
        }
        // ConPTY retained its ends. Only the host-facing ends survive here.
        pseudo_input.reset();
        pseudo_output.reset();
        input_write_ = std::move(host_input);
        output_read_ = std::move(host_output);

        ProcThreadAttributes attributes;
        attributes.initialize(pseudo_console_);

        WinHandle job(::CreateJobObjectW(nullptr, nullptr));
        if (!job.valid()) {
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      win_error("CreateJobObjectW"));
        }
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
        limits.BasicLimitInformation.LimitFlags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if (!::SetInformationJobObject(job.get(),
                                       JobObjectExtendedLimitInformation,
                                       &limits, sizeof(limits))) {
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      win_error("SetInformationJobObject"));
        }

        STARTUPINFOEXW startup{};
        startup.StartupInfo.cb = sizeof(startup);
        startup.lpAttributeList = attributes.list();
        PROCESS_INFORMATION process_info{};
        const DWORD flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT |
                            EXTENDED_STARTUPINFO_PRESENT;
        if (!::CreateProcessW(nullptr, command_line.data(), nullptr, nullptr,
                              FALSE, flags, environment.data(),
                              cwd.empty() ? nullptr : cwd.c_str(),
                              &startup.StartupInfo, &process_info)) {
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      win_error("CreateProcessW"));
        }
        WinHandle process(process_info.hProcess);
        WinHandle thread(process_info.hThread);
        if (!::AssignProcessToJobObject(job.get(), process.get())) {
            const DWORD code = ::GetLastError();
            (void)::TerminateProcess(process.get(), 1);
            (void)::WaitForSingleObject(process.get(), INFINITE);
            throw HostedTerminalError(
                HostedTerminalErrorKind::SpawnFailed, "initialize",
                win_error("AssignProcessToJobObject", code));
        }

        {
            std::lock_guard<std::mutex> lock(control_mutex_);
            job_ = std::move(job);
            process_ = std::move(process);
            running_ = true;
        }

        try {
            output_thread_ = std::thread([this] { output_loop(); });
            input_thread_ = std::thread([this] { input_loop(); });
            monitor_thread_ = std::thread([this] { monitor_loop(); });
        } catch (const std::exception& error) {
            buffers_.mark_output_failure(
                std::string("ConPTY worker creation failed: ") + error.what());
            terminate();
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      "ConPTY worker creation failed");
        }

        if (::ResumeThread(thread.get()) == static_cast<DWORD>(-1)) {
            const DWORD code = ::GetLastError();
            buffers_.mark_output_failure(win_error("ResumeThread", code));
            terminate();
            throw HostedTerminalError(HostedTerminalErrorKind::SpawnFailed,
                                      "initialize",
                                      win_error("ResumeThread", code));
        }
        thread.reset();
    }

    bool write_input(std::string_view bytes) override {
        {
            std::lock_guard<std::mutex> lock(control_mutex_);
            if (closed_ || !running_) {
                throw HostedTerminalError(
                    HostedTerminalErrorKind::InvalidState, "write_input",
                    "hosted terminal process is not running");
            }
        }
        return buffers_.enqueue_input(bytes);
    }

    void close_input() override { buffers_.close_input(false); }

    HostedTerminalRead read_output(std::size_t max_bytes) override {
        return buffers_.read_output(max_bytes);
    }

    bool wait_for_activity(std::int64_t timeout_ms) override {
        return buffers_.wait_for_activity(timeout_ms);
    }

    void resize(Size size) override {
        if (size.width <= 0 || size.height <= 0 || size.width > 32767 ||
            size.height > 32767) {
            throw HostedTerminalError(
                HostedTerminalErrorKind::InvalidArgument, "resize",
                "hosted terminal size must fit positive Console coordinates");
        }
        std::lock_guard<std::mutex> lock(control_mutex_);
        if (closed_ || !running_ || pseudo_console_ == nullptr) {
            throw HostedTerminalError(HostedTerminalErrorKind::InvalidState,
                                      "resize",
                                      "hosted terminal process is not running");
        }
        const COORD requested{static_cast<SHORT>(size.width),
                              static_cast<SHORT>(size.height)};
        const HRESULT result = api_.resize(pseudo_console_, requested);
        if (FAILED(result)) {
            throw HostedTerminalError(
                HostedTerminalErrorKind::IoFailed, "resize",
                hresult_error("ResizePseudoConsole", result));
        }
    }

    bool running() const noexcept override {
        std::lock_guard<std::mutex> lock(control_mutex_);
        return running_ && !closed_;
    }

    std::optional<std::uint32_t> exit_code() const noexcept override {
        std::lock_guard<std::mutex> lock(control_mutex_);
        return exit_code_;
    }

    std::uint64_t input_bytes_rejected() const noexcept override {
        return buffers_.input_bytes_rejected();
    }

    void terminate() noexcept override {
        buffers_.close_input(true);
        std::lock_guard<std::mutex> lock(control_mutex_);
        if (running_ && job_.valid()) {
            if (!::TerminateJobObject(job_.get(), 1)) {
                // Kill-on-close preserves owned-tree termination if the
                // explicit Job Object termination request is rejected.
                job_.reset();
            }
        }
    }

    void close() noexcept override {
        {
            std::unique_lock<std::mutex> lock(control_mutex_);
            if (closed_) {
                return;
            }
            if (closing_) {
                closed_ready_.wait(lock, [this] { return closed_; });
                return;
            }
            closing_ = true;
        }

        terminate();
        if (monitor_thread_.joinable()) {
            monitor_thread_.join();
        } else {
            HANDLE process = nullptr;
            {
                std::lock_guard<std::mutex> lock(control_mutex_);
                process = process_.get();
            }
            if (process != nullptr) {
                (void)::WaitForSingleObject(process, INFINITE);
                record_exit_code();
            }
            if (!output_thread_.joinable()) {
                // A startup failure before the reader existed must not let
                // ClosePseudoConsole block on an undrained output pipe.
                output_read_.reset();
                input_write_.reset();
            }
            close_pseudo_console();
        }
        buffers_.close_input(true);
        if (input_thread_.joinable()) {
            input_thread_.join();
        }
        if (output_thread_.joinable()) {
            output_thread_.join();
        }
        close_pseudo_console();

        {
            std::lock_guard<std::mutex> lock(control_mutex_);
            input_write_.reset();
            output_read_.reset();
            process_.reset();
            job_.reset();
            running_ = false;
            closed_ = true;
            closing_ = false;
        }
        closed_ready_.notify_all();
    }

private:
    void record_exit_code() noexcept {
        std::lock_guard<std::mutex> lock(control_mutex_);
        if (!process_.valid()) {
            running_ = false;
            return;
        }
        DWORD code = 0;
        if (::GetExitCodeProcess(process_.get(), &code)) {
            exit_code_ = static_cast<std::uint32_t>(code);
        } else {
            try {
                buffers_.mark_output_failure(win_error("GetExitCodeProcess"));
            } catch (...) {
                buffers_.mark_output_failure({});
            }
        }
        running_ = false;
    }

    void close_pseudo_console() noexcept {
        PseudoConsoleHandle pseudo = nullptr;
        {
            std::lock_guard<std::mutex> lock(control_mutex_);
            pseudo = pseudo_console_;
            pseudo_console_ = nullptr;
        }
        if (pseudo != nullptr && api_.close != nullptr) {
            api_.close(pseudo);
        }
    }

    void terminate_after_io_failure(std::string error) noexcept {
        buffers_.mark_output_failure(std::move(error));
        terminate();
    }

    void terminate_after_exception(std::string_view context,
                                   const std::exception& error) noexcept {
        try {
            terminate_after_io_failure(std::string(context) + error.what());
        } catch (...) {
            buffers_.mark_output_failure({});
            terminate();
        }
    }

    void terminate_after_win32_failure(std::string_view operation,
                                       DWORD code) noexcept {
        try {
            terminate_after_io_failure(win_error(operation, code));
        } catch (...) {
            buffers_.mark_output_failure({});
            terminate();
        }
    }

    void input_loop() noexcept {
        try {
            while (const std::optional<std::string> bytes =
                       buffers_.wait_take_input()) {
                std::size_t offset = 0;
                while (offset < bytes->size()) {
                    const DWORD wanted =
                        static_cast<DWORD>(std::min<std::size_t>(
                            bytes->size() - offset, kMaximumPipeChunk));
                    DWORD written = 0;
                    if (!::WriteFile(input_write_.get(), bytes->data() + offset,
                                     wanted, &written, nullptr) ||
                        written == 0) {
                        const DWORD code = ::GetLastError();
                        if (running()) {
                            terminate_after_win32_failure("ConPTY input write",
                                                          code);
                        }
                        input_write_.reset();
                        return;
                    }
                    offset += written;
                }
            }
        } catch (const std::exception& error) {
            terminate_after_exception("ConPTY input worker failed: ", error);
        } catch (...) {
            terminate_after_io_failure("ConPTY input worker failed");
        }
        input_write_.reset();
    }

    void output_loop() noexcept {
        try {
            char bytes[kMaximumPipeChunk];
            for (;;) {
                DWORD received = 0;
                if (!::ReadFile(output_read_.get(), bytes,
                                static_cast<DWORD>(sizeof(bytes)), &received,
                                nullptr)) {
                    const DWORD code = ::GetLastError();
                    if (code != ERROR_BROKEN_PIPE && code != ERROR_HANDLE_EOF &&
                        running()) {
                        terminate_after_win32_failure("ConPTY output read",
                                                      code);
                    }
                    break;
                }
                if (received == 0) {
                    break;
                }
                if (!buffers_.append_output(
                        std::string_view(bytes, received))) {
                    terminate();
                    break;
                }
            }
        } catch (const std::exception& error) {
            terminate_after_exception("ConPTY output worker failed: ", error);
        } catch (...) {
            terminate_after_io_failure("ConPTY output worker failed");
        }
        output_read_.reset();
        buffers_.mark_output_eof();
    }

    void monitor_loop() noexcept {
        HANDLE process = nullptr;
        {
            std::lock_guard<std::mutex> lock(control_mutex_);
            process = process_.get();
        }
        if (process != nullptr) {
            const DWORD result = ::WaitForSingleObject(process, INFINITE);
            if (result == WAIT_OBJECT_0) {
                record_exit_code();
            } else {
                terminate_after_win32_failure("ConPTY process wait",
                                              ::GetLastError());
                std::lock_guard<std::mutex> lock(control_mutex_);
                running_ = false;
            }
        }
        buffers_.close_input(true);
        close_pseudo_console();
    }

    HostedTerminalSpec spec_;
    HostedTerminalBuffers buffers_;
    PseudoConsoleApi api_;

    mutable std::mutex control_mutex_;
    std::condition_variable closed_ready_;
    WinHandle job_;
    WinHandle process_;
    WinHandle input_write_;
    WinHandle output_read_;
    PseudoConsoleHandle pseudo_console_ = nullptr;
    std::thread input_thread_;
    std::thread output_thread_;
    std::thread monitor_thread_;
    std::optional<std::uint32_t> exit_code_;
    bool running_ = false;
    bool closing_ = false;
    bool closed_ = false;
};

} // namespace

std::unique_ptr<HostedTerminalSession>
make_conpty_hosted_terminal(HostedTerminalSpec spec) {
    auto session = std::make_unique<NativeConptySession>(std::move(spec));
    session->start();
    return session;
}

} // namespace avui::backend::ansi_vt

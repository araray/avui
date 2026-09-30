// Native Win32 isolated-View process boundary — AVUI-RUN-017.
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

#include <avui/runtime/worker_process.hpp>

#include <avui/portable/windows.hpp>

#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstdlib>
#include <limits>
#include <map>
#include <memory>
#include <string_view>
#include <utility>

namespace avui {
namespace {

constexpr DWORD kChildExitCode = 1;
constexpr std::size_t kReadBytes = 64u * 1024u;

std::string win_error(std::string_view operation,
                      DWORD code = ::GetLastError()) {
    return std::string(operation) + " failed (Win32 error " +
           std::to_string(code) + ")";
}

class WinHandle {
public:
    WinHandle() = default;
    explicit WinHandle(HANDLE value) : value_(value) {}
    ~WinHandle() { reset(); }
    WinHandle(const WinHandle&) = delete;
    WinHandle& operator=(const WinHandle&) = delete;
    WinHandle(WinHandle&& other) noexcept : value_(other.release()) {}
    WinHandle& operator=(WinHandle&& other) noexcept {
        if (this != &other) {
            reset(other.release());
        }
        return *this;
    }
    bool valid() const noexcept {
        return value_ != nullptr && value_ != INVALID_HANDLE_VALUE;
    }
    HANDLE get() const noexcept { return value_; }
    HANDLE release() noexcept {
        HANDLE selected = value_;
        value_ = nullptr;
        return selected;
    }
    void reset(HANDLE value = nullptr) noexcept {
        if (valid()) {
            (void)::CloseHandle(value_);
        }
        value_ = value;
    }

private:
    HANDLE value_ = nullptr;
};

bool utf8_to_wide(std::string_view input, std::wstring& output,
                  std::string_view field) {
    output.clear();
    if (input.empty()) {
        return true;
    }
    if (input.size() >
        static_cast<std::size_t>(std::numeric_limits<int>::max())) {
        throw ViewWorkerProcessError(std::string(field) +
                                     " exceeds Windows conversion bound");
    }
    const int length = static_cast<int>(input.size());
    const int required = ::MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, input.data(), length, nullptr, 0);
    if (required <= 0) {
        throw ViewWorkerProcessError(std::string(field) +
                                     " is not valid UTF-8");
    }
    output.resize(static_cast<std::size_t>(required));
    if (::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, input.data(),
                              length, output.data(), required) != required) {
        throw ViewWorkerProcessError(win_error("MultiByteToWideChar"));
    }
    return true;
}

std::string wide_to_utf8(std::wstring_view input, std::string_view field) {
    if (input.empty()) {
        return {};
    }
    if (input.size() >
        static_cast<std::size_t>(std::numeric_limits<int>::max())) {
        throw ViewWorkerProcessError(std::string(field) +
                                     " exceeds Windows conversion bound");
    }
    const int length = static_cast<int>(input.size());
    const int required =
        ::WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, input.data(),
                              length, nullptr, 0, nullptr, nullptr);
    if (required <= 0) {
        throw ViewWorkerProcessError(std::string(field) +
                                     " is not valid Unicode");
    }
    std::string output(static_cast<std::size_t>(required), '\0');
    if (::WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, input.data(),
                              length, output.data(), required, nullptr,
                              nullptr) != required) {
        throw ViewWorkerProcessError(win_error("WideCharToMultiByte"));
    }
    return output;
}

std::wstring quote_argument(std::wstring_view argument) {
    if (!argument.empty() &&
        argument.find_first_of(L" \t\n\v\"") == std::wstring_view::npos) {
        return std::wstring(argument);
    }
    std::wstring output(1, L'"');
    std::size_t backslashes = 0;
    for (const wchar_t character : argument) {
        if (character == L'\\') {
            ++backslashes;
        } else if (character == L'"') {
            output.append(backslashes * 2 + 1, L'\\');
            output.push_back(L'"');
            backslashes = 0;
        } else {
            output.append(backslashes, L'\\');
            output.push_back(character);
            backslashes = 0;
        }
    }
    output.append(backslashes * 2, L'\\');
    output.push_back(L'"');
    return output;
}

std::vector<wchar_t> command_line_for(const ViewWorkerConfig& config) {
    if (config.argv.empty() || config.argv.front().empty()) {
        throw ViewWorkerProcessError("invalid worker argv");
    }
    std::wstring command_line;
    for (std::size_t index = 0; index < config.argv.size(); ++index) {
        std::wstring argument;
        (void)utf8_to_wide(config.argv[index], argument, "worker argument");
        if (!command_line.empty()) {
            command_line.push_back(L' ');
        }
        command_line += quote_argument(argument);
    }
    if (command_line.size() + 1 > 32'766u) {
        throw ViewWorkerProcessError(
            "worker command line exceeds Windows bound");
    }
    std::vector<wchar_t> mutable_line(command_line.begin(), command_line.end());
    mutable_line.push_back(L'\0');
    return mutable_line;
}

struct WideCaseLess {
    bool operator()(const std::wstring& left,
                    const std::wstring& right) const noexcept {
        return ::CompareStringOrdinal(
                   left.data(), static_cast<int>(left.size()), right.data(),
                   static_cast<int>(right.size()), TRUE) == CSTR_LESS_THAN;
    }
};

bool wide_equal(std::wstring_view left, std::wstring_view right) noexcept {
    return ::CompareStringOrdinal(left.data(), static_cast<int>(left.size()),
                                  right.data(), static_cast<int>(right.size()),
                                  TRUE) == CSTR_EQUAL;
}

std::vector<wchar_t> environment_for(const ViewWorkerConfig& config,
                                     HANDLE child_read, HANDLE child_write) {
    std::map<std::wstring, std::wstring, WideCaseLess> values;
    LPWCH inherited = ::GetEnvironmentStringsW();
    if (inherited == nullptr) {
        throw ViewWorkerProcessError(win_error("GetEnvironmentStringsW"));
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

    const std::wstring reserved[] = {
        L"AVUI_WORKER_IPC_READ_HANDLE", L"AVUI_WORKER_IPC_WRITE_HANDLE",
        L"AVUI_WORKER_PARENT_PID",      L"AVUI_WORKER_VIEW_ID",
        L"AVUI_WORKER_PEER_ID",
    };
    for (const auto& [key, value] : config.env) {
        std::wstring wide_key;
        std::wstring wide_value;
        (void)utf8_to_wide(key, wide_key, "worker environment name");
        (void)utf8_to_wide(value, wide_value, "worker environment value");
        if (std::any_of(std::begin(reserved), std::end(reserved),
                        [&](const std::wstring& candidate) {
                            return wide_equal(wide_key, candidate);
                        })) {
            throw ViewWorkerProcessError(
                "worker environment overrides a reserved AVUI process field");
        }
        values[std::move(wide_key)] = std::move(wide_value);
    }
    std::wstring view_id;
    std::wstring peer_id;
    (void)utf8_to_wide(config.view_id, view_id, "worker View ID");
    (void)utf8_to_wide(config.peer_id, peer_id, "worker peer ID");
    values[L"AVUI_WORKER_IPC_READ_HANDLE"] =
        std::to_wstring(reinterpret_cast<std::uintptr_t>(child_read));
    values[L"AVUI_WORKER_IPC_WRITE_HANDLE"] =
        std::to_wstring(reinterpret_cast<std::uintptr_t>(child_write));
    values[L"AVUI_WORKER_PARENT_PID"] =
        std::to_wstring(::GetCurrentProcessId());
    values[L"AVUI_WORKER_VIEW_ID"] = std::move(view_id);
    values[L"AVUI_WORKER_PEER_ID"] = std::move(peer_id);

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

void make_pipe(WinHandle& read, WinHandle& write, bool parent_reads) {
    SECURITY_ATTRIBUTES security{};
    security.nLength = sizeof(security);
    security.bInheritHandle = TRUE;
    HANDLE read_handle = nullptr;
    HANDLE write_handle = nullptr;
    if (!::CreatePipe(&read_handle, &write_handle, &security, 0)) {
        throw ViewWorkerProcessError(win_error("CreatePipe"));
    }
    read.reset(read_handle);
    write.reset(write_handle);
    const HANDLE parent = parent_reads ? read.get() : write.get();
    if (!::SetHandleInformation(parent, HANDLE_FLAG_INHERIT, 0)) {
        throw ViewWorkerProcessError(win_error("SetHandleInformation"));
    }
}

WinHandle make_null(DWORD access) {
    SECURITY_ATTRIBUTES security{};
    security.nLength = sizeof(security);
    security.bInheritHandle = TRUE;
    WinHandle selected(::CreateFileW(L"NUL", access,
                                     FILE_SHARE_READ | FILE_SHARE_WRITE,
                                     &security, OPEN_EXISTING, 0, nullptr));
    if (!selected.valid()) {
        throw ViewWorkerProcessError(win_error("CreateFileW(NUL)"));
    }
    return selected;
}

class ProcThreadAttributes {
public:
    explicit ProcThreadAttributes(std::vector<HANDLE> handles)
        : handles_(std::move(handles)) {
        SIZE_T required = 0;
        (void)::InitializeProcThreadAttributeList(nullptr, 1, 0, &required);
        if (required == 0) {
            throw ViewWorkerProcessError(
                win_error("InitializeProcThreadAttributeList"));
        }
        storage_.resize(required);
        list_ = reinterpret_cast<PPROC_THREAD_ATTRIBUTE_LIST>(storage_.data());
        if (!::InitializeProcThreadAttributeList(list_, 1, 0, &required) ||
            !::UpdateProcThreadAttribute(
                list_, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles_.data(),
                handles_.size() * sizeof(HANDLE), nullptr, nullptr)) {
            const DWORD code = ::GetLastError();
            if (list_ != nullptr) {
                ::DeleteProcThreadAttributeList(list_);
                list_ = nullptr;
            }
            throw ViewWorkerProcessError(
                win_error("process handle-list setup", code));
        }
    }
    ~ProcThreadAttributes() {
        if (list_ != nullptr) {
            ::DeleteProcThreadAttributeList(list_);
        }
    }
    ProcThreadAttributes(const ProcThreadAttributes&) = delete;
    ProcThreadAttributes& operator=(const ProcThreadAttributes&) = delete;
    PPROC_THREAD_ATTRIBUTE_LIST get() const noexcept { return list_; }

private:
    std::vector<HANDLE> handles_;
    std::vector<unsigned char> storage_;
    PPROC_THREAD_ATTRIBUTE_LIST list_ = nullptr;
};

class NativeWindowsWorkerProcess final : public WindowsViewWorkerOwnedProcess {
public:
    NativeWindowsWorkerProcess(DWORD process_id, WinHandle read,
                               WinHandle write, WinHandle process,
                               WinHandle job)
        : process_id_(process_id), read_(std::move(read)),
          write_(std::move(write)), process_(std::move(process)),
          job_(std::move(job)) {}

    std::int64_t pid() const noexcept override { return process_id_; }

    WindowsWorkerRead read(std::size_t max_bytes) override {
        if (max_bytes == 0 || max_bytes > MAXDWORD) {
            throw ViewWorkerProcessError("invalid Windows worker read bound");
        }
        DWORD available = 0;
        if (!::PeekNamedPipe(read_.get(), nullptr, 0, nullptr, &available,
                             nullptr)) {
            const DWORD code = ::GetLastError();
            if (code == ERROR_BROKEN_PIPE || code == ERROR_HANDLE_EOF) {
                return {WindowsWorkerReadStatus::EndOfStream, {}};
            }
            throw ViewWorkerProcessError(win_error("PeekNamedPipe", code));
        }
        if (available == 0) {
            return {WindowsWorkerReadStatus::WouldBlock, {}};
        }
        const DWORD wanted =
            std::min<DWORD>(available, static_cast<DWORD>(max_bytes));
        std::vector<std::uint8_t> buffer(wanted);
        DWORD received = 0;
        if (!::ReadFile(read_.get(), buffer.data(), wanted, &received,
                        nullptr)) {
            const DWORD code = ::GetLastError();
            if (code == ERROR_BROKEN_PIPE || code == ERROR_HANDLE_EOF) {
                return {WindowsWorkerReadStatus::EndOfStream, {}};
            }
            throw ViewWorkerProcessError(win_error("ReadFile", code));
        }
        if (received == 0) {
            return {WindowsWorkerReadStatus::EndOfStream, {}};
        }
        buffer.resize(received);
        return {WindowsWorkerReadStatus::Data, std::move(buffer)};
    }

    void write(const std::vector<std::uint8_t>& data) override {
        std::size_t offset = 0;
        while (offset < data.size()) {
            const DWORD wanted = static_cast<DWORD>(
                std::min<std::size_t>(data.size() - offset, MAXDWORD));
            DWORD written = 0;
            if (!::WriteFile(write_.get(), data.data() + offset, wanted,
                             &written, nullptr) ||
                written == 0) {
                throw ViewWorkerProcessError(win_error("WriteFile"));
            }
            offset += written;
        }
    }

    bool wait(std::uint32_t timeout_ms) override {
        const DWORD result = ::WaitForSingleObject(process_.get(), timeout_ms);
        if (result == WAIT_OBJECT_0) {
            return true;
        }
        if (result == WAIT_TIMEOUT) {
            return false;
        }
        throw ViewWorkerProcessError(win_error("WaitForSingleObject"));
    }

    int exit_code() override {
        DWORD selected = STILL_ACTIVE;
        if (!::GetExitCodeProcess(process_.get(), &selected) ||
            selected == STILL_ACTIVE) {
            throw ViewWorkerProcessError(win_error("GetExitCodeProcess"));
        }
        return selected > static_cast<DWORD>(std::numeric_limits<int>::max())
                   ? -1
                   : static_cast<int>(selected);
    }

    void terminate_process() noexcept override {
        if (process_.valid()) {
            (void)::TerminateProcess(process_.get(), kChildExitCode);
        }
    }

    void terminate_job() noexcept override {
        if (job_.valid()) {
            (void)::TerminateJobObject(job_.get(), kChildExitCode);
        }
    }

private:
    DWORD process_id_ = 0;
    WinHandle read_;
    WinHandle write_;
    WinHandle process_;
    WinHandle job_;
};

std::unique_ptr<WindowsViewWorkerOwnedProcess>
spawn_native_windows_worker(const ViewWorkerConfig& config) {
    WinHandle child_read;
    WinHandle parent_write;
    WinHandle parent_read;
    WinHandle child_write;
    make_pipe(child_read, parent_write, false);
    make_pipe(parent_read, child_write, true);
    WinHandle null_input = make_null(GENERIC_READ);
    WinHandle null_output = make_null(GENERIC_WRITE);
    std::vector<HANDLE> inherited;
    for (HANDLE candidate : {child_read.get(), child_write.get(),
                             null_input.get(), null_output.get()}) {
        if (std::find(inherited.begin(), inherited.end(), candidate) ==
            inherited.end()) {
            inherited.push_back(candidate);
        }
    }
    ProcThreadAttributes attributes(std::move(inherited));
    std::vector<wchar_t> command_line = command_line_for(config);
    std::vector<wchar_t> environment =
        environment_for(config, child_read.get(), child_write.get());
    std::wstring cwd;
    (void)utf8_to_wide(config.cwd, cwd, "worker working directory");

    WinHandle job(::CreateJobObjectW(nullptr, nullptr));
    if (!job.valid()) {
        throw ViewWorkerProcessError(win_error("CreateJobObjectW"));
    }
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags =
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!::SetInformationJobObject(job.get(), JobObjectExtendedLimitInformation,
                                   &limits, sizeof(limits))) {
        throw ViewWorkerProcessError(win_error("SetInformationJobObject"));
    }

    STARTUPINFOEXW startup{};
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = null_input.get();
    startup.StartupInfo.hStdOutput = null_output.get();
    startup.StartupInfo.hStdError = null_output.get();
    startup.lpAttributeList = attributes.get();
    PROCESS_INFORMATION information{};
    const DWORD flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT |
                        CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT;
    if (!::CreateProcessW(nullptr, command_line.data(), nullptr, nullptr, TRUE,
                          flags, environment.data(),
                          cwd.empty() ? nullptr : cwd.c_str(),
                          &startup.StartupInfo, &information)) {
        throw ViewWorkerProcessError(win_error("CreateProcessW"));
    }
    WinHandle process(information.hProcess);
    WinHandle thread(information.hThread);
    if (!::AssignProcessToJobObject(job.get(), process.get())) {
        const DWORD code = ::GetLastError();
        (void)::TerminateProcess(process.get(), kChildExitCode);
        (void)::WaitForSingleObject(process.get(), INFINITE);
        throw ViewWorkerProcessError(
            win_error("AssignProcessToJobObject", code));
    }
    if (::ResumeThread(thread.get()) == static_cast<DWORD>(-1)) {
        const DWORD code = ::GetLastError();
        (void)::TerminateJobObject(job.get(), kChildExitCode);
        (void)::WaitForSingleObject(process.get(), INFINITE);
        throw ViewWorkerProcessError(win_error("ResumeThread", code));
    }
    thread.reset();
    child_read.reset();
    child_write.reset();
    null_input.reset();
    null_output.reset();
    return std::make_unique<NativeWindowsWorkerProcess>(
        information.dwProcessId, std::move(parent_read),
        std::move(parent_write), std::move(process), std::move(job));
}

std::wstring require_environment(const wchar_t* name) {
    const DWORD required = ::GetEnvironmentVariableW(name, nullptr, 0);
    if (required <= 1) {
        throw ViewWorkerProcessError(
            "missing Windows worker process environment");
    }
    std::wstring selected(required, L'\0');
    const DWORD copied =
        ::GetEnvironmentVariableW(name, selected.data(), required);
    if (copied == 0 || copied >= required) {
        throw ViewWorkerProcessError(
            "invalid Windows worker process environment");
    }
    selected.resize(copied);
    return selected;
}

std::uint64_t parse_positive(const std::wstring& value) {
    errno = 0;
    wchar_t* end = nullptr;
    const unsigned long long selected = std::wcstoull(value.c_str(), &end, 10);
    if (errno != 0 || end == value.c_str() || *end != L'\0' || selected == 0) {
        throw ViewWorkerProcessError(
            "invalid Windows worker process environment");
    }
    return static_cast<std::uint64_t>(selected);
}

} // namespace

WindowsViewWorkerLauncher make_native_windows_view_worker_launcher() {
    return [](const ViewWorkerConfig& config) {
        return spawn_native_windows_worker(config);
    };
}

WindowsViewWorkerChildConnection::WindowsViewWorkerChildConnection(
    void* read_handle, void* write_handle, std::int64_t parent_pid,
    std::string view_id, std::string peer_id, std::size_t max_frame)
    : read_handle_(read_handle), write_handle_(write_handle),
      parent_pid_(parent_pid), view_id_(std::move(view_id)),
      peer_id_(std::move(peer_id)), max_frame_(max_frame), decoder_(max_frame) {
}

WindowsViewWorkerChildConnection
WindowsViewWorkerChildConnection::from_environment(std::size_t max_frame) {
    const std::uint64_t read_value =
        parse_positive(require_environment(L"AVUI_WORKER_IPC_READ_HANDLE"));
    const std::uint64_t write_value =
        parse_positive(require_environment(L"AVUI_WORKER_IPC_WRITE_HANDLE"));
    const std::uint64_t parent_pid =
        parse_positive(require_environment(L"AVUI_WORKER_PARENT_PID"));
    if (read_value > std::numeric_limits<std::uintptr_t>::max() ||
        write_value > std::numeric_limits<std::uintptr_t>::max() ||
        parent_pid > static_cast<std::uint64_t>(
                         std::numeric_limits<std::int64_t>::max())) {
        throw ViewWorkerProcessError(
            "invalid Windows worker process environment");
    }
    HANDLE read =
        reinterpret_cast<HANDLE>(static_cast<std::uintptr_t>(read_value));
    HANDLE write =
        reinterpret_cast<HANDLE>(static_cast<std::uintptr_t>(write_value));
    if (read == nullptr || write == nullptr ||
        ::GetFileType(read) != FILE_TYPE_PIPE ||
        ::GetFileType(write) != FILE_TYPE_PIPE) {
        throw ViewWorkerProcessError("invalid Windows worker pipe handles");
    }
    return WindowsViewWorkerChildConnection(
        read, write, static_cast<std::int64_t>(parent_pid),
        wide_to_utf8(require_environment(L"AVUI_WORKER_VIEW_ID"),
                     "worker View ID"),
        wide_to_utf8(require_environment(L"AVUI_WORKER_PEER_ID"),
                     "worker peer ID"),
        max_frame);
}

WindowsViewWorkerChildConnection::~WindowsViewWorkerChildConnection() {
    close();
}

WindowsViewWorkerChildConnection::WindowsViewWorkerChildConnection(
    WindowsViewWorkerChildConnection&& other) noexcept
    : read_handle_(other.read_handle_), write_handle_(other.write_handle_),
      parent_pid_(other.parent_pid_), view_id_(std::move(other.view_id_)),
      peer_id_(std::move(other.peer_id_)), max_frame_(other.max_frame_),
      decoder_(std::move(other.decoder_)) {
    other.read_handle_ = nullptr;
    other.write_handle_ = nullptr;
}

WindowsViewWorkerChildConnection& WindowsViewWorkerChildConnection::operator=(
    WindowsViewWorkerChildConnection&& other) noexcept {
    if (this != &other) {
        close();
        read_handle_ = other.read_handle_;
        write_handle_ = other.write_handle_;
        parent_pid_ = other.parent_pid_;
        view_id_ = std::move(other.view_id_);
        peer_id_ = std::move(other.peer_id_);
        max_frame_ = other.max_frame_;
        decoder_ = std::move(other.decoder_);
        other.read_handle_ = nullptr;
        other.write_handle_ = nullptr;
    }
    return *this;
}

bool WindowsViewWorkerChildConnection::closed() const noexcept {
    return read_handle_ == nullptr || write_handle_ == nullptr;
}

void WindowsViewWorkerChildConnection::send(IpcFrame frame) {
    if (closed()) {
        throw ViewWorkerProcessError("Windows worker channel is closed");
    }
    const std::vector<std::uint8_t> encoded =
        encode_ipc_frame(frame, max_frame_);
    std::size_t offset = 0;
    while (offset < encoded.size()) {
        const DWORD wanted = static_cast<DWORD>(
            std::min<std::size_t>(encoded.size() - offset, MAXDWORD));
        DWORD written = 0;
        if (!::WriteFile(static_cast<HANDLE>(write_handle_),
                         encoded.data() + offset, wanted, &written, nullptr) ||
            written == 0) {
            throw ViewWorkerProcessError(win_error("WriteFile"));
        }
        offset += written;
    }
}

std::optional<IpcDecodeBatch> WindowsViewWorkerChildConnection::receive() {
    while (!closed()) {
        std::vector<std::uint8_t> buffer(kReadBytes);
        DWORD received = 0;
        if (!::ReadFile(static_cast<HANDLE>(read_handle_), buffer.data(),
                        static_cast<DWORD>(buffer.size()), &received,
                        nullptr)) {
            const DWORD code = ::GetLastError();
            if (code == ERROR_BROKEN_PIPE || code == ERROR_HANDLE_EOF) {
                close();
                return std::nullopt;
            }
            throw ViewWorkerProcessError(win_error("ReadFile", code));
        }
        if (received == 0) {
            close();
            return std::nullopt;
        }
        buffer.resize(received);
        IpcDecodeBatch batch = decoder_.feed(buffer);
        if (!batch.frames.empty() || !batch.errors.empty()) {
            return batch;
        }
    }
    return std::nullopt;
}

void WindowsViewWorkerChildConnection::close() noexcept {
    if (read_handle_ != nullptr) {
        (void)::CloseHandle(static_cast<HANDLE>(read_handle_));
        read_handle_ = nullptr;
    }
    if (write_handle_ != nullptr) {
        (void)::CloseHandle(static_cast<HANDLE>(write_handle_));
        write_handle_ = nullptr;
    }
}

} // namespace avui

#endif

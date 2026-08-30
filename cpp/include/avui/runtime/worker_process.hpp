// Isolated-View process transports — AVUI-RUN-017/018/022/023.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/runtime/ipc.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/worker_supervisor.hpp>

namespace avui {

class ViewWorkerProcessError : public ViewWorkerSupervisorError {
public:
    using ViewWorkerSupervisorError::ViewWorkerSupervisorError;
};

struct ViewWorkerProcessOptions {
    std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame;
    std::size_t outbound_capacity = IpcDeliveryQueue::kDefaultCapacity;
    std::size_t read_chunk_bytes = 64u * 1024u;
};

enum class WindowsWorkerReadStatus : std::uint8_t {
    Data,
    WouldBlock,
    EndOfStream,
};

struct WindowsWorkerRead {
    WindowsWorkerReadStatus status = WindowsWorkerReadStatus::WouldBlock;
    std::vector<std::uint8_t> data;
};

// Platform-neutral ownership seam. The real Win32 implementation and
// deterministic tests both enter the same bounded transport core through it.
class WindowsViewWorkerOwnedProcess {
public:
    virtual ~WindowsViewWorkerOwnedProcess() = default;
    virtual std::int64_t pid() const noexcept = 0;
    virtual WindowsWorkerRead read(std::size_t max_bytes) = 0;
    virtual void write(const std::vector<std::uint8_t>& data) = 0;
    virtual bool wait(std::uint32_t timeout_ms) = 0;
    virtual int exit_code() = 0;
    virtual void terminate_process() noexcept = 0;
    virtual void terminate_job() noexcept = 0;
};

using WindowsViewWorkerLauncher =
    std::function<std::unique_ptr<WindowsViewWorkerOwnedProcess>(
        const ViewWorkerConfig&)>;

// Uses the injected launcher in portable tests. On Windows, omitting it
// selects suspended CreateProcessW + an explicit handle list + Job ownership.
ViewWorkerSupervisor::Spawner
make_windows_view_worker_spawner(Queue& queue,
                                 ViewWorkerProcessOptions options = {},
                                 WindowsViewWorkerLauncher launcher = {});

#ifndef _WIN32

inline constexpr int kViewWorkerIpcFd = 3;
inline constexpr const char* kViewWorkerIpcFdEnv = "AVUI_WORKER_IPC_FD";
inline constexpr const char* kViewWorkerParentPidEnv = "AVUI_WORKER_PARENT_PID";
inline constexpr const char* kViewWorkerViewIdEnv = "AVUI_WORKER_VIEW_ID";
inline constexpr const char* kViewWorkerPeerIdEnv = "AVUI_WORKER_PEER_ID";

ViewWorkerSupervisor::Spawner
make_posix_view_worker_spawner(Queue& queue,
                               ViewWorkerProcessOptions options = {});

class ViewWorkerChildConnection {
public:
    static ViewWorkerChildConnection
    from_environment(std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame);

    ~ViewWorkerChildConnection();
    ViewWorkerChildConnection(ViewWorkerChildConnection&& other) noexcept;
    ViewWorkerChildConnection&
    operator=(ViewWorkerChildConnection&& other) noexcept;

    ViewWorkerChildConnection(const ViewWorkerChildConnection&) = delete;
    ViewWorkerChildConnection&
    operator=(const ViewWorkerChildConnection&) = delete;

    std::int64_t parent_pid() const noexcept { return parent_pid_; }
    const std::string& view_id() const noexcept { return view_id_; }
    const std::string& peer_id() const noexcept { return peer_id_; }
    bool closed() const noexcept { return descriptor_ < 0; }

    void send(IpcFrame frame);
    std::optional<IpcDecodeBatch> receive();
    void close() noexcept;

private:
    ViewWorkerChildConnection(int descriptor, std::int64_t parent_pid,
                              std::string view_id, std::string peer_id,
                              std::size_t max_frame);

    int descriptor_ = -1;
    std::int64_t parent_pid_ = 0;
    std::string view_id_;
    std::string peer_id_;
    std::size_t max_frame_ = IpcFrameDecoder::kDefaultMaxFrame;
    IpcFrameDecoder decoder_;
};

#else

inline constexpr const char* kWindowsViewWorkerIpcReadHandleEnv =
    "AVUI_WORKER_IPC_READ_HANDLE";
inline constexpr const char* kWindowsViewWorkerIpcWriteHandleEnv =
    "AVUI_WORKER_IPC_WRITE_HANDLE";
inline constexpr const char* kWindowsViewWorkerParentPidEnv =
    "AVUI_WORKER_PARENT_PID";
inline constexpr const char* kWindowsViewWorkerViewIdEnv =
    "AVUI_WORKER_VIEW_ID";
inline constexpr const char* kWindowsViewWorkerPeerIdEnv =
    "AVUI_WORKER_PEER_ID";

class WindowsViewWorkerChildConnection {
public:
    static WindowsViewWorkerChildConnection
    from_environment(std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame);

    ~WindowsViewWorkerChildConnection();
    WindowsViewWorkerChildConnection(
        WindowsViewWorkerChildConnection&& other) noexcept;
    WindowsViewWorkerChildConnection&
    operator=(WindowsViewWorkerChildConnection&& other) noexcept;

    WindowsViewWorkerChildConnection(const WindowsViewWorkerChildConnection&) =
        delete;
    WindowsViewWorkerChildConnection&
    operator=(const WindowsViewWorkerChildConnection&) = delete;

    std::int64_t parent_pid() const noexcept { return parent_pid_; }
    const std::string& view_id() const noexcept { return view_id_; }
    const std::string& peer_id() const noexcept { return peer_id_; }
    bool closed() const noexcept;

    void send(IpcFrame frame);
    std::optional<IpcDecodeBatch> receive();
    void close() noexcept;

private:
    WindowsViewWorkerChildConnection(void* read_handle, void* write_handle,
                                     std::int64_t parent_pid,
                                     std::string view_id, std::string peer_id,
                                     std::size_t max_frame);

    void* read_handle_ = nullptr;
    void* write_handle_ = nullptr;
    std::int64_t parent_pid_ = 0;
    std::string view_id_;
    std::string peer_id_;
    std::size_t max_frame_ = IpcFrameDecoder::kDefaultMaxFrame;
    IpcFrameDecoder decoder_;
};

#endif

} // namespace avui

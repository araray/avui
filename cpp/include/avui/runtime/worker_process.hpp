// POSIX isolated-View process transport — AVUI-RUN-017/018/022/023.
#pragma once

#ifndef _WIN32

#include <cstddef>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>

#include <avui/runtime/ipc.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/worker_supervisor.hpp>

namespace avui {

inline constexpr int kViewWorkerIpcFd = 3;
inline constexpr const char* kViewWorkerIpcFdEnv = "AVUI_WORKER_IPC_FD";
inline constexpr const char* kViewWorkerParentPidEnv =
    "AVUI_WORKER_PARENT_PID";
inline constexpr const char* kViewWorkerViewIdEnv = "AVUI_WORKER_VIEW_ID";
inline constexpr const char* kViewWorkerPeerIdEnv = "AVUI_WORKER_PEER_ID";

class ViewWorkerProcessError : public ViewWorkerSupervisorError {
public:
    using ViewWorkerSupervisorError::ViewWorkerSupervisorError;
};

struct ViewWorkerProcessOptions {
    std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame;
    std::size_t outbound_capacity = IpcDeliveryQueue::kDefaultCapacity;
    std::size_t read_chunk_bytes = 64u * 1024u;
};

// Creates workers with posix_spawnp, a private full-duplex socketpair,
// /dev/null standard streams, a fresh process group, and close-from file
// actions so no other parent descriptor (including terminal handles) crosses
// the boundary. Queue must outlive every transport created by the spawner.
ViewWorkerSupervisor::Spawner
make_posix_view_worker_spawner(Queue& queue,
                               ViewWorkerProcessOptions options = {});

// Worker-side blocking Schema 4.1 endpoint. Construction validates the fixed
// inherited channel, arms PR_SET_PDEATHSIG on Linux, and closes the parent-
// death race by checking the expected parent pid after prctl. EOF means the
// parent is gone and receive() returns nullopt.
class ViewWorkerChildConnection {
public:
    static ViewWorkerChildConnection from_environment(
        std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame);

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

} // namespace avui

#endif

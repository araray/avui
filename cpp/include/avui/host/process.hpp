// POSIX process transport for the out-of-process `avui-host` binding —
// spec file 11 §12.3.3 (AVUI-ABI-015/016, AVUI-RUN-024).
//
// The embedding side spawns `avui-host` with spawn-equivalent semantics:
// an anonymous framed channel (a socketpair on fd 3, or the child's
// stdin/stdout pipes), its own process group for process-tree ownership,
// every other descriptor closed across exec (no terminal handle crosses
// the channel — in the socketpair mode the child inherits stdio because it
// *is* the terminal owner under AVUI-RUN-024; in the stdio mode the child's
// terminal acquisition is its own explicit /dev/tty decision), and a
// dedicated waiter thread that always reaps the child (no zombies).
//
// The child side boots its channel from the launch environment and pairs
// pipe-EOF parent-death detection with PR_SET_PDEATHSIG on Linux.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include <avui/host/client.hpp>
#include <avui/host/server.hpp>

namespace avui::host {

class HostProcessError : public Error {
public:
  explicit HostProcessError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.host_process_error";
            options.scope = ErrorScope::Application;
            return options;
        }()) {}
};

#ifndef _WIN32

// Launch environment of the child (set by the spawner, read by the
// channel bootstrap). Reserved: a caller-provided value is rejected.
inline constexpr int kHostIpcFd = 3;
inline constexpr const char *kHostChannelModeEnv = "AVUI_HOST_CHANNEL";
inline constexpr const char *kHostIpcFdEnv = "AVUI_HOST_IPC_FD";
inline constexpr const char *kHostParentPidEnv = "AVUI_HOST_PARENT_PID";
inline constexpr const char *kHostPeerIdEnv = "AVUI_HOST_PEER_ID";

// Framed channel placement for the spawned child.
enum class HostChannelMode : std::uint8_t {
  // Socketpair on fd 3 (kHostIpcFd); the child keeps stdin/stdout/stderr
  // as the terminal it owns.
  SocketpairFd,
  // The framed protocol runs on the child's stdin/stdout pipes; stderr is
  // /dev/null unless `inherit_stderr` is set.
  StdioPipes,
};

struct HostProcessConfig {
  // argv[0] is the `avui-host` executable; required.
  std::vector<std::string> argv;
  std::map<std::string, std::string> env;
  std::string cwd;
  HostChannelMode channel = HostChannelMode::SocketpairFd;
  bool inherit_stderr = false;
  std::size_t read_chunk_bytes = 64u * 1024u;

  void validate() const;
};

// Spawner for HostClient: launches the child and returns the framed
// transport. Throws HostProcessError on any setup or spawn failure (the
// partially spawned child is always killed and reaped first).
HostSpawner make_posix_host_spawner(Queue &queue, HostProcessConfig process);

// Child-side bootstrap: builds the server channel from the launch
// environment (kHostChannelModeEnv selects the fd-3 socketpair or the
// stdio pipes), validates the channel descriptor is present and not a
// terminal, and — on Linux — installs PR_SET_PDEATHSIG and verifies the
// parent still matches kHostParentPidEnv. Throws HostProcessError on an
// invalid environment or channel.
std::unique_ptr<HostServerChannel> host_server_channel_from_environment(
    Queue &queue, std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame,
    std::size_t outbound_capacity = IpcDeliveryQueue::kDefaultCapacity);

#endif

} // namespace avui::host

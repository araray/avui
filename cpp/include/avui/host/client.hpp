// Embedding side of the out-of-process `avui-host` binding — spec file 11
// §12.3.3 (AVUI-ABI-015/016, AVUI-RUN-024).
//
// The embedding library spawns `avui-host` as a child process (or connects
// an equivalent transport), performs the Schema 4.1 HELLO/WELCOME version
// and capability negotiation before any operation envelope is exchanged,
// and then exchanges `avui.control/v1` envelopes in HOST_OP frames only
// (AVUI-CTL-011: no parallel interface). Failure isolation is the point of
// the mode: a crashed, killed, hung, or protocol-violating host produces
// the deterministic `host.lost` fan-out — every outstanding and every
// subsequent operation completes with the structured io/host.lost error —
// while the embedding process state stays unaffected. host.lost is
// session-terminal ([file 16, Table 17.16]); reconnect is not normative and
// this client never attempts it.
//
// Threading: all HostClient methods run on the owner thread that drains the
// injected Queue. Transports post inbound events onto that queue and never
// invoke callbacks synchronously before start() returns.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/host/protocol.hpp>
#include <avui/runtime/ipc.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::host {

// Bounds and identity for one host connection. `client_id` is the framed
// peer identity (HELLO `peer_id`); `capabilities` requests framed-envelope
// features and control-plane grants ("grant:*", see protocol.hpp).
struct HostClientConfig {
  std::string client_id = "host-client";
  std::vector<std::string> capabilities;

  std::int64_t heartbeat_period_ms = 5'000;
  std::uint32_t missed_heartbeat_limit = 2;
  std::int64_t handshake_timeout_ms = 60'000;
  // Orderly close: the channel is shut (EOF — the host's shutdown trigger
  // per AVUI-ABI-016), then terminate/kill escalation bounds the wait.
  std::int64_t shutdown_grace_ms = 3'000;
  std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame;
  std::size_t max_envelope_bytes = control::kDefaultMaxEnvelopeBytes;
  std::size_t max_outstanding_operations = 64;

  void validate() const;
};

enum class HostClientState : std::uint8_t {
  Created,     // constructed; start() not yet called
  Handshaking, // HELLO sent; WELCOME pending
  Ready,       // negotiated; operations admitted
  Closing,     // graceful close in progress (EOF sent, exit pending)
  Lost,        // host.lost fan-out delivered; session-terminal
  Closed,      // orderly close completed
};

const char *to_string(HostClientState state) noexcept;

struct HostClientExit {
  int exit_code = -1;
  int term_signal = 0;
  // True when the transport reached end-of-stream (peer closed) rather
  // than a reaped process status.
  bool channel_closed = false;
};

// Transport seam. The production POSIX child-process transport lives in
// avui/host/process.hpp; deterministic tests inject scripted transports.
// Implementations post the callbacks onto the owner Queue, never invoke
// them synchronously, and their destructor joins/invalidates every callback
// source before returning (a destroyed transport is always reaped — no
// zombies).
class HostTransport {
public:
  virtual ~HostTransport() = default;
  // Child process id, or 0 for a non-process transport.
  virtual std::int64_t pid() const noexcept = 0;
  virtual IpcEnqueueResult send(IpcFrame frame) = 0;
  // Graceful stop: shut the channel so the peer observes EOF (the
  // normative host shutdown trigger) while inbound draining continues.
  virtual void close_channel() noexcept = 0;
  // Terminate escalation after the shutdown grace elapses.
  virtual void request_terminate() noexcept = 0;
  // Final escalation; must leave no zombie behind.
  virtual void force_kill() noexcept = 0;
};

struct HostTransportCallbacks {
  std::function<void(IpcFrame)> on_frame;
  std::function<void(IpcDecodeError)> on_decode_error;
  std::function<void(HostClientExit)> on_exit;
};

using HostSpawner = std::function<std::unique_ptr<HostTransport>(
    const HostClientConfig &, HostTransportCallbacks)>;

struct HostClientCounters {
  std::uint64_t operations_submitted = 0;
  std::uint64_t operations_completed = 0;
  std::uint64_t operations_lost = 0;
  std::uint64_t operations_rejected = 0;
  std::uint64_t malformed_frames = 0;
  std::uint64_t heartbeats_sent = 0;
  std::uint64_t heartbeats_missed = 0;
};

class HostClient {
public:
  using Completion = std::function<void(HostOperationResult)>;
  using EventCallback = std::function<void(nlohmann::json payload)>;
  using StateCallback =
      std::function<void(HostClientState state, const std::string &reason)>;

  HostClient(Queue &queue, Scheduler &scheduler, const Clock &clock,
             HostClientConfig config, HostSpawner spawner);
  // Force-kills and reaps a still-running transport. No zombie survives
  // destruction.
  ~HostClient();

  HostClient(const HostClient &) = delete;
  HostClient &operator=(const HostClient &) = delete;

  // Spawns the transport and sends HELLO; the handshake timeout arms.
  // Throws HostClientError when the spawner fails.
  void start();

  // Queue-mediated operation submission. Returns false (nothing retained,
  // no completion) when the client is not Ready or the bounded outstanding
  // table is full. After loss, submissions are accepted and completed
  // asynchronously with the structured io/host.lost error (AVUI-ABI-016).
  bool submit(control::ControlEnvelope envelope, Completion completion);

  // Framed EVENT of the existing display/input protocol (payload is the
  // versioned event document, `$schema` required). False when not Ready.
  bool send_event(nlohmann::json payload);

  // Orderly close: EOF to the host, then terminate/kill escalation at
  // shutdown-grace intervals until the exit arrives. Idempotent.
  void close(std::string reason);

  HostClientState state() const noexcept { return state_; }
  const HostClientConfig &config() const noexcept { return config_; }
  // Negotiated parameters; present once Ready.
  const std::optional<IpcWelcome> &welcome() const noexcept { return welcome_; }
  std::size_t outstanding_operations() const noexcept {
    return pending_.size();
  }
  // The host child process id (0 for non-process transports / before
  // start).
  std::int64_t transport_pid() const noexcept {
    return transport_ ? transport_->pid() : 0;
  }
  HostClientCounters counters() const noexcept { return counters_; }

  // Observers. `on_event` receives inbound EVENT payloads;
  // `on_state_change` fires on every state transition (the Lost transition
  // carries the host.lost reason and follows the outstanding fan-out).
  void set_event_callback(EventCallback callback) {
    on_event_ = std::move(callback);
  }
  void set_state_callback(StateCallback callback) {
    on_state_change_ = std::move(callback);
  }

private:
  struct Pending {
    std::string trace_id;
    Completion completion;
  };

  void handle_frame(IpcFrame frame);
  void handle_decode_error(IpcDecodeError error);
  void handle_exit(HostClientExit exit);
  void handle_hello_phase_frame(const IpcFrame &frame);
  void handle_welcome(const IpcFrame &frame);
  void handle_host_op(const IpcFrame &frame);
  void handle_ping(const IpcFrame &frame);
  void handle_pong(const IpcFrame &frame);
  void heartbeat_tick();
  void handshake_expired();
  void terminate_escalation();
  void kill_escalation();
  void deliver_async(Completion completion, HostOperationResult outcome);
  void declare_lost(std::string reason);
  void transition(HostClientState next, const std::string &reason);
  bool send(IpcFrame frame);
  void cancel_timer(Scheduler::TimerId &timer);
  void cancel_timers();

  Queue *queue_;
  Scheduler *scheduler_;
  const Clock *clock_;
  HostClientConfig config_;
  HostSpawner spawner_;
  std::unique_ptr<HostTransport> transport_;
  HostClientState state_ = HostClientState::Created;
  std::optional<IpcWelcome> welcome_;
  std::map<std::string, Pending> pending_;
  std::uint64_t next_nonce_ = 1;
  std::optional<std::uint64_t> pending_nonce_;
  std::uint32_t missed_heartbeats_ = 0;
  Scheduler::TimerId heartbeat_timer_ = 0;
  Scheduler::TimerId handshake_timer_ = 0;
  Scheduler::TimerId terminate_timer_ = 0;
  Scheduler::TimerId kill_timer_ = 0;
  HostClientCounters counters_;
  EventCallback on_event_;
  StateCallback on_state_change_;
  std::optional<std::string> lost_reason_;
  std::shared_ptr<std::uint8_t> lifetime_ = std::make_shared<std::uint8_t>(0);
};

class HostClientError : public Error {
public:
  explicit HostClientError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.host_client_error";
            options.scope = ErrorScope::Application;
            return options;
        }()) {}
};

} // namespace avui::host

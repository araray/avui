// The `avui-host` side of the out-of-process binding — spec file 11
// §12.3.3 (AVUI-ABI-015/016, AVUI-RUN-024, AVUI-CTL-011).
//
// HostServer serves exactly one host-client connection for the lifetime of
// the process. It speaks the Schema 4.1 framed envelope verbatim — HELLO/
// WELCOME negotiation first, HOST_OP frames carrying `avui.control/v1`
// operation envelopes afterwards — and routes every operation through the
// neutral ControlDispatcher with the session identity it owns: the client
// supplies identity in HELLO, but `sessionId`/`capabilityToken` on incoming
// envelopes are overwritten with the server-bound session, so the wire
// carries no self-asserted authority (AVUI-CTL-011: same envelope, same
// capability checks, differing only in transport and trust stance).
//
// Loss semantics: transport closure (the embedding side died or closed)
// disconnects the control session and reports through on_shutdown — the
// host application then runs its ordered shutdown and restores any owned
// terminal within the worker-join shutdown grace (AVUI-ABI-016). Fatal
// framing errors and a heartbeat-dead client converge on the same path.
// Malformed frames follow the Schema 4.1 rules exactly: counted, answered
// with an ERROR frame while usable, never applied.
//
// Threading: all HostServer methods and transport callbacks run on the
// queue's drain thread (the host UI writer).
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/dispatcher.hpp>
#include <avui/control/session.hpp>
#include <avui/core/error.hpp>
#include <avui/host/protocol.hpp>
#include <avui/runtime/ipc.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::host {

struct HostServerConfig {
  // Address of the served application ("avui://app/<id>"); the host
  // session is scoped to it. Required.
  std::string app_address;
  // Run identifier carried in WELCOME. Required.
  std::string run_id;
  // Framed-envelope protocol version offered in WELCOME.
  IpcProtocolVersion protocol = kHostProtocolVersion;
  // Offered capability set: framed-envelope features plus the "grant:*"
  // strings the host session may be activated with. Defaults to the full
  // grant offer (the host client is the application author; the stance is
  // the same-user local trust of [file 10, §11.7.3]).
  std::vector<std::string> offered_capabilities = host_all_grant_capabilities();
  // Recorded on the control session as its negotiated protocol versions.
  std::vector<std::string> negotiated_versions = {"1.0"};

  std::int64_t heartbeat_period_ms = 5'000;
  std::uint32_t missed_heartbeat_limit = 2;
  std::int64_t handshake_timeout_ms = 60'000;
  std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame;
  std::size_t max_envelope_bytes = control::kDefaultMaxEnvelopeBytes;
  std::size_t max_outstanding_operations = 64;

  // WELCOME payload fields (unused by the host mode today; carried for
  // Schema 4.1 completeness).
  nlohmann::json view_spec = nlohmann::json::object();
  nlohmann::json config_subset = nlohmann::json::object();
  std::string theme_digest;

  // A deployment may restrict the server surface before normal grants and
  // approval flows run. Absent preserves the full embedded dispatcher.
  std::optional<std::set<std::string>> allowed_methods;

  void validate() const;
};

enum class HostServerState : std::uint8_t {
  Created,       // no channel attached
  AwaitingHello, // channel attached; HELLO pending
  Ready,         // negotiated; operations admitted
  Closed,        // terminal; the host process is expected to shut down
};

const char *to_string(HostServerState state) noexcept;

struct HostServerChannelCallbacks {
  std::function<void(IpcFrame)> on_frame;
  std::function<void(IpcDecodeError)> on_decode_error;
  // End-of-stream / channel loss. Exactly once.
  std::function<void()> on_closed;
};

// Server-side transport seam over one framed duplex channel. The POSIX
// channel bootstrap lives in avui/host/process.hpp; tests inject scripted
// channels. Contract: implementations must not read, decode, or emit any
// callback before start() is called; callbacks are posted onto the owner
// queue and never invoked synchronously; the destructor joins/invalidates
// every callback source.
class HostServerChannel {
public:
  virtual ~HostServerChannel() = default;
  virtual void set_callbacks(HostServerChannelCallbacks callbacks) = 0;
  virtual void start() = 0;
  virtual IpcEnqueueResult send(IpcFrame frame) = 0;
  virtual void close() noexcept = 0;
};

struct HostServerCallbacks {
  // The host must run its ordered shutdown now (terminal restoration is
  // the application's ordered-shutdown duty). Fired on transport closure,
  // fatal peer violations, and client heartbeat loss.
  std::function<void(const std::string &reason)> on_shutdown;
  // Inbound EVENT payloads of the display/input protocol.
  std::function<void(nlohmann::json payload)> on_event;
};

struct HostServerCounters {
  std::uint64_t frames_received = 0;
  std::uint64_t operations_submitted = 0;
  std::uint64_t operations_completed = 0;
  std::uint64_t operations_rejected = 0;
  std::uint64_t malformed_frames = 0;
  std::uint64_t heartbeats_sent = 0;
  std::uint64_t heartbeats_missed = 0;
};

class HostServerError : public Error {
public:
  explicit HostServerError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.host_server_error";
            options.scope = ErrorScope::Application;
            return options;
        }()) {}
};

class HostServer {
public:
  HostServer(Queue &queue, Scheduler &scheduler, const Clock &clock,
             control::ControlDispatcher &dispatcher, HostServerConfig config,
             HostServerCallbacks callbacks,
             control::SessionRegistry *sessions = nullptr);
  ~HostServer();

  HostServer(const HostServer &) = delete;
  HostServer &operator=(const HostServer &) = delete;

  // Attaches the single host-client channel. Exactly once per server;
  // host.lost is session-terminal, so a served connection is never
  // replaced or reconnected.
  void attach(std::unique_ptr<HostServerChannel> channel);

  // Server-initiated EVENT frame of the display/input protocol. False
  // when not Ready or the channel applies backpressure.
  bool send_event(nlohmann::json payload);

  // Local teardown: disconnects the control session and closes the
  // channel. Does not invoke on_shutdown — the caller is already
  // shutting down. Idempotent.
  void close(std::string reason);

  HostServerState state() const noexcept { return state_; }
  const HostServerConfig &config() const noexcept { return config_; }
  // The control session identifier once the handshake completed.
  const std::optional<std::string> &session_id() const noexcept {
    return session_id_;
  }
  // The negotiated peer identity once the handshake completed.
  const std::optional<IpcHello> &peer() const noexcept { return peer_; }
  HostServerCounters counters() const noexcept { return counters_; }

private:
  void handle_frame(IpcFrame frame);
  void handle_hello(const IpcFrame &frame);
  void handle_host_op(const IpcFrame &frame);
  void handle_decode_error(IpcDecodeError error);
  void handle_channel_closed();
  void heartbeat_tick();
  void handshake_expired();
  void activate_session(const IpcHello &hello);
  void disconnect_session(std::string_view reason);
  void fail_connection(std::string reason);
  void send_failure_outcome(const control::ControlEnvelope &envelope,
                            control::ControlErrorCode code,
                            std::string category, bool retryable,
                            std::string message);
  bool send(IpcFrame frame);
  void cancel_timer(Scheduler::TimerId &timer);
  void cancel_timers();
  std::string next_trace_id();

  Queue *queue_;
  Scheduler *scheduler_;
  const Clock *clock_;
  control::ControlDispatcher *dispatcher_;
  control::SessionRegistry *sessions_;
  HostServerConfig config_;
  HostServerCallbacks callbacks_;
  std::unique_ptr<HostServerChannel> channel_;
  HostServerState state_ = HostServerState::Created;
  std::optional<IpcHello> peer_;
  std::optional<std::string> session_id_;
  std::optional<std::string> session_token_;
  std::set<std::string> outstanding_ids_;
  std::uint64_t next_nonce_ = 1;
  std::optional<std::uint64_t> pending_nonce_;
  std::uint32_t missed_heartbeats_ = 0;
  std::uint64_t next_trace_ = 1;
  Scheduler::TimerId handshake_timer_ = 0;
  Scheduler::TimerId heartbeat_timer_ = 0;
  HostServerCounters counters_;
  std::shared_ptr<std::uint8_t> lifetime_ = std::make_shared<std::uint8_t>(0);
};

} // namespace avui::host

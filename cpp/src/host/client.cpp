// Embedding side of the out-of-process `avui-host` binding — spec file 11
// §12.3.3 (AVUI-ABI-015/016, AVUI-RUN-024).

#include <avui/host/client.hpp>

#include <algorithm>
#include <utility>

#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

namespace avui::host {
namespace {

std::int64_t current_pid() noexcept {
#ifdef _WIN32
  return static_cast<std::int64_t>(::_getpid());
#else
  return static_cast<std::int64_t>(::getpid());
#endif
}

constexpr std::size_t kMaxClientIdBytes = 256;

} // namespace

const char *to_string(HostClientState state) noexcept {
  switch (state) {
  case HostClientState::Created:
    return "created";
  case HostClientState::Handshaking:
    return "handshaking";
  case HostClientState::Ready:
    return "ready";
  case HostClientState::Closing:
    return "closing";
  case HostClientState::Lost:
    return "lost";
  case HostClientState::Closed:
    return "closed";
  }
  return "?";
}

void HostClientConfig::validate() const {
  if (client_id.empty() || client_id.size() > kMaxClientIdBytes) {
    throw HostClientError("host client id is empty or out of domain");
  }
  if (heartbeat_period_ms <= 0 || missed_heartbeat_limit == 0) {
    throw HostClientError("host heartbeat policy is out of domain");
  }
  if (handshake_timeout_ms <= 0) {
    throw HostClientError("host handshake timeout is out of domain");
  }
  if (shutdown_grace_ms < 0) {
    throw HostClientError("host shutdown grace is out of domain");
  }
  if (max_outstanding_operations == 0) {
    throw HostClientError("host outstanding bound is out of domain");
  }
  // Constructor validation of the shared primitives doubles as bound
  // validation for the frame/envelope ceilings.
  (void)IpcFrameDecoder(max_frame);
  if (max_envelope_bytes == 0) {
    throw HostClientError("host envelope bound is out of domain");
  }
}

HostClient::HostClient(Queue &queue, Scheduler &scheduler, const Clock &clock,
                       HostClientConfig config, HostSpawner spawner)
    : queue_(&queue), scheduler_(&scheduler), clock_(&clock),
      config_(std::move(config)), spawner_(std::move(spawner)) {
  config_.validate();
  if (!spawner_) {
    throw HostClientError("host client requires a spawner");
  }
}

HostClient::~HostClient() {
  cancel_timers();
  if (transport_) {
    transport_->force_kill();
    transport_.reset();
  }
}

void HostClient::start() {
  if (state_ != HostClientState::Created) {
    throw HostClientError("host client start() requires the created state");
  }
  const std::weak_ptr<std::uint8_t> lifetime = lifetime_;
  HostTransportCallbacks callbacks;
  callbacks.on_frame = [lifetime, this](IpcFrame frame) {
    if (!lifetime.expired()) {
      handle_frame(std::move(frame));
    }
  };
  callbacks.on_decode_error = [lifetime, this](IpcDecodeError error) {
    if (!lifetime.expired()) {
      handle_decode_error(error);
    }
  };
  callbacks.on_exit = [lifetime, this](HostClientExit exit) {
    if (!lifetime.expired()) {
      handle_exit(exit);
    }
  };
  try {
    transport_ = spawner_(config_, std::move(callbacks));
  } catch (const std::exception &error) {
    throw HostClientError(std::string("host spawn failed: ") + error.what());
  }
  if (!transport_) {
    throw HostClientError("host spawn failed: empty transport");
  }

  transition(HostClientState::Handshaking, "spawned");
  IpcHello hello;
  hello.role = IpcPeerRole::HostClient;
  hello.peer_id = config_.client_id;
  hello.pid = current_pid();
  hello.protocol = kHostProtocolVersion;
  hello.capabilities = config_.capabilities;
  // This implementation speaks the JSON payload codec; the capability is
  // always offered so negotiation has a common safe codec (AVUI-RUN-020).
  if (std::find(hello.capabilities.begin(), hello.capabilities.end(),
                "codec:json") == hello.capabilities.end()) {
    hello.capabilities.emplace_back("codec:json");
  }
  IpcFrame frame;
  frame.type = IpcMessageType::Hello;
  frame.payload = encode_ipc_json(ipc_hello_to_json(hello));
  if (!send(std::move(frame))) {
    declare_lost("host channel refused the HELLO frame");
    return;
  }
  const std::weak_ptr<std::uint8_t> guard = lifetime_;
  handshake_timer_ =
      scheduler_->call_later(config_.handshake_timeout_ms, [guard, this] {
        if (!guard.expired()) {
          handshake_expired();
        }
      });
}

bool HostClient::submit(control::ControlEnvelope envelope,
                        Completion completion) {
  if (state_ == HostClientState::Lost || lost_reason_.has_value()) {
    // The deterministic loss fan-out covers subsequent operations too
    // (AVUI-ABI-016): accept and complete with io/host.lost.
    ++counters_.operations_lost;
    HostOperationResult outcome;
    outcome.id = envelope.id;
    outcome.trace_id = envelope.trace_id;
    outcome.error = host_lost_error(*lost_reason_);
    deliver_async(std::move(completion), std::move(outcome));
    return true;
  }
  if (state_ != HostClientState::Ready) {
    ++counters_.operations_rejected;
    return false;
  }
  if (pending_.size() >= config_.max_outstanding_operations ||
      pending_.find(envelope.id) != pending_.end()) {
    ++counters_.operations_rejected;
    return false;
  }
  IpcFrame frame;
  frame.type = IpcMessageType::HostOp;
  frame.payload = encode_host_op_request(envelope, config_.max_envelope_bytes);
  if (!send(std::move(frame))) {
    ++counters_.operations_rejected;
    return false;
  }
  ++counters_.operations_submitted;
  pending_.emplace(envelope.id,
                   Pending{envelope.trace_id, std::move(completion)});
  return true;
}

bool HostClient::send_event(nlohmann::json payload) {
  if (state_ != HostClientState::Ready) {
    return false;
  }
  IpcFrame frame;
  frame.type = IpcMessageType::Event;
  frame.payload = encode_ipc_json(payload);
  return send(std::move(frame));
}

void HostClient::close(std::string reason) {
  switch (state_) {
  case HostClientState::Closed:
  case HostClientState::Closing:
    return;
  case HostClientState::Created:
    transition(HostClientState::Closed, reason);
    return;
  case HostClientState::Lost:
    if (transport_) {
      transport_->force_kill();
    }
    return;
  case HostClientState::Ready:
  case HostClientState::Handshaking:
    break;
  }
  cancel_timer(heartbeat_timer_);
  cancel_timer(handshake_timer_);
  pending_nonce_.reset();
  transition(HostClientState::Closing, reason);
  // Orderly close is the normative shutdown trigger (AVUI-ABI-016): the
  // host observes transport closure and restores what it owns within the
  // shutdown grace. Terminate/kill escalation bounds a host that does
  // not.
  if (transport_) {
    transport_->close_channel();
  }
  const std::weak_ptr<std::uint8_t> guard = lifetime_;
  terminate_timer_ =
      scheduler_->call_later(config_.shutdown_grace_ms, [guard, this] {
        if (!guard.expired()) {
          terminate_escalation();
        }
      });
  kill_timer_ =
      scheduler_->call_later(2 * config_.shutdown_grace_ms, [guard, this] {
        if (!guard.expired()) {
          kill_escalation();
        }
      });
  // Undelivered operations of an orderly close complete as cancelled
  // loss: the host is gone from this client's perspective either way.
  std::map<std::string, Pending> pending;
  pending.swap(pending_);
  for (auto &[id, entry] : pending) {
    ++counters_.operations_lost;
    HostOperationResult outcome;
    outcome.id = id;
    outcome.trace_id = entry.trace_id;
    outcome.error = host_lost_error("client closed the host connection");
    try {
      entry.completion(std::move(outcome));
    } catch (...) {
    }
  }
}

void HostClient::handle_frame(IpcFrame frame) {
  if (state_ == HostClientState::Handshaking) {
    handle_hello_phase_frame(frame);
    return;
  }
  if (state_ != HostClientState::Ready) {
    return;
  }
  switch (frame.type) {
  case IpcMessageType::HostOp:
    handle_host_op(frame);
    return;
  case IpcMessageType::Ping:
    handle_ping(frame);
    return;
  case IpcMessageType::Pong:
    handle_pong(frame);
    return;
  case IpcMessageType::Event: {
    try {
      nlohmann::json payload = decode_ipc_json(frame.payload);
      if (on_event_) {
        on_event_(std::move(payload));
      }
    } catch (const IpcCodecError &) {
      ++counters_.malformed_frames;
    }
    return;
  }
  case IpcMessageType::Error:
    // The host counted a malformed frame of ours; the connection stays
    // usable. Nothing to answer.
    ++counters_.malformed_frames;
    return;
  default:
    declare_lost("protocol violation: unexpected frame type " +
                 std::to_string(static_cast<unsigned>(frame.type)));
    return;
  }
}

void HostClient::handle_hello_phase_frame(const IpcFrame &frame) {
  if (frame.type == IpcMessageType::Welcome) {
    handle_welcome(frame);
    return;
  }
  if (frame.type == IpcMessageType::Error) {
    std::string detail = "host rejected the handshake";
    try {
      const nlohmann::json payload = decode_ipc_json(frame.payload);
      const auto message = payload.find("message");
      if (message != payload.end() && message->is_string()) {
        detail += ": " + message->get<std::string>();
      }
    } catch (const IpcCodecError &) {
    }
    declare_lost(detail);
    return;
  }
  declare_lost("protocol violation: expected WELCOME");
}

void HostClient::handle_welcome(const IpcFrame &frame) {
  IpcWelcome welcome;
  try {
    welcome = ipc_welcome_from_json(decode_ipc_json(frame.payload));
  } catch (const IpcCodecError &) {
    declare_lost("protocol violation: malformed WELCOME payload");
    return;
  }
  if (welcome.protocol.major != kHostProtocolVersion.major) {
    declare_lost("protocol violation: WELCOME accepted a foreign major");
    return;
  }
  if (welcome.codec != IpcPayloadCodec::Json) {
    // The client offers JSON only; a host negotiating anything else
    // cannot carry Schema 11.1 envelopes for this implementation.
    declare_lost("protocol violation: WELCOME negotiated a foreign codec");
    return;
  }
  welcome_ = std::move(welcome);
  cancel_timer(handshake_timer_);
  transition(HostClientState::Ready, "negotiated");
  const std::weak_ptr<std::uint8_t> guard = lifetime_;
  heartbeat_timer_ =
      scheduler_->call_every(config_.heartbeat_period_ms, [guard, this] {
        if (!guard.expired()) {
          heartbeat_tick();
        }
      });
}

void HostClient::handle_host_op(const IpcFrame &frame) {
  HostOperationResult outcome;
  try {
    outcome = decode_host_op_outcome(frame.payload, config_.max_envelope_bytes);
  } catch (const control::ControlEnvelopeError &) {
    ++counters_.malformed_frames;
    return;
  }
  const auto found = pending_.find(outcome.id);
  if (found == pending_.end()) {
    ++counters_.malformed_frames;
    return;
  }
  const bool terminal = host_outcome_is_terminal(outcome);
  if (terminal) {
    Pending pending = std::move(found->second);
    pending_.erase(found);
    ++counters_.operations_completed;
    try {
      pending.completion(std::move(outcome));
    } catch (...) {
    }
    return;
  }
  // Stream/consent notification: the operation stays registered and its
  // completion remains live for the terminal outcome.
  try {
    found->second.completion(std::move(outcome));
  } catch (...) {
  }
}

void HostClient::handle_ping(const IpcFrame &frame) {
  std::uint64_t nonce = 0;
  try {
    nonce = decode_host_heartbeat_nonce(frame);
  } catch (const IpcCodecError &) {
    ++counters_.malformed_frames;
    return;
  }
  (void)send(
      make_host_heartbeat_frame(IpcMessageType::Pong, nonce, clock_->now_ms()));
}

void HostClient::handle_pong(const IpcFrame &frame) {
  std::uint64_t nonce = 0;
  try {
    nonce = decode_host_heartbeat_nonce(frame);
  } catch (const IpcCodecError &) {
    ++counters_.malformed_frames;
    return;
  }
  if (!pending_nonce_.has_value()) {
    return;
  }
  if (nonce > *pending_nonce_) {
    declare_lost("protocol violation: PONG nonce mismatch");
    return;
  }
  missed_heartbeats_ = 0;
  if (nonce == *pending_nonce_) {
    pending_nonce_.reset();
  }
}

void HostClient::handle_decode_error(IpcDecodeError error) {
  ++counters_.malformed_frames;
  if (error.fatal) {
    declare_lost(std::string("unrecoverable framing error: ") +
                 to_string(error.code));
    return;
  }
  // Recoverable malformed frames are counted and answered with an ERROR
  // frame while the connection remains usable (AVUI-RUN-023).
  (void)send(make_ipc_error_frame(error));
}

void HostClient::handle_exit(HostClientExit exit) {
  cancel_timer(terminate_timer_);
  cancel_timer(kill_timer_);
  if (state_ == HostClientState::Closing) {
    transition(HostClientState::Closed, "host exited");
    return;
  }
  if (state_ == HostClientState::Lost || state_ == HostClientState::Closed) {
    return;
  }
  std::string reason = "host channel closed";
  if (!exit.channel_closed) {
    reason = "host process exited";
    if (exit.term_signal != 0) {
      reason += " on signal " + std::to_string(exit.term_signal);
    } else if (exit.exit_code >= 0) {
      reason += " with code " + std::to_string(exit.exit_code);
    }
  }
  declare_lost(reason);
}

void HostClient::heartbeat_tick() {
  if (pending_nonce_.has_value()) {
    ++missed_heartbeats_;
    ++counters_.heartbeats_missed;
    if (missed_heartbeats_ >= config_.missed_heartbeat_limit) {
      declare_lost("host heartbeat lost");
      return;
    }
  }
  const std::uint64_t nonce = next_nonce_++;
  pending_nonce_ = nonce;
  ++counters_.heartbeats_sent;
  if (!send(make_host_heartbeat_frame(IpcMessageType::Ping, nonce,
                                      clock_->now_ms()))) {
    declare_lost("host channel refused the heartbeat");
  }
}

void HostClient::handshake_expired() {
  declare_lost("host handshake timed out");
}

void HostClient::terminate_escalation() {
  if (transport_) {
    transport_->request_terminate();
  }
}

void HostClient::kill_escalation() {
  if (transport_) {
    transport_->force_kill();
  }
}

void HostClient::deliver_async(Completion completion,
                               HostOperationResult outcome) {
  // Completion delivery is queue-mediated like every other cross-context
  // handoff; a queue in shutdown admission runs the completion inline so
  // the structured result is never dropped silently.
  Message message;
  message.lane = Lane::Provider;
  message.fn = [completion = std::move(completion),
                outcome = std::move(outcome)]() mutable {
    try {
      completion(std::move(outcome));
    } catch (...) {
    }
  };
  // A rejecting queue (shutdown admission) must not swallow the outcome:
  // run the completion inline on this owner thread instead.
  const std::function<void()> fallback = message.fn;
  if (queue_->post(std::move(message)) == PostResult::Rejected) {
    fallback();
  }
}

void HostClient::declare_lost(std::string reason) {
  if (lost_reason_.has_value()) {
    return;
  }
  lost_reason_ = reason;
  cancel_timer(handshake_timer_);
  cancel_timer(heartbeat_timer_);
  cancel_timer(terminate_timer_);
  cancel_timer(kill_timer_);
  // Fan-out precedes the state notification so observers see drained
  // pendings when the Lost transition is reported.
  std::map<std::string, Pending> pending;
  pending.swap(pending_);
  for (auto &[id, entry] : pending) {
    ++counters_.operations_lost;
    HostOperationResult outcome;
    outcome.id = id;
    outcome.trace_id = entry.trace_id;
    outcome.error = host_lost_error(reason);
    try {
      entry.completion(std::move(outcome));
    } catch (...) {
    }
  }
  transition(HostClientState::Lost, reason);
  if (transport_) {
    transport_->force_kill();
  }
}

void HostClient::transition(HostClientState next, const std::string &reason) {
  if (state_ == next) {
    return;
  }
  state_ = next;
  if (on_state_change_) {
    try {
      on_state_change_(next, reason);
    } catch (...) {
    }
  }
}

bool HostClient::send(IpcFrame frame) {
  if (!transport_) {
    return false;
  }
  return transport_->send(std::move(frame)) != IpcEnqueueResult::Backpressure;
}

void HostClient::cancel_timer(Scheduler::TimerId &timer) {
  if (timer != 0) {
    scheduler_->cancel(timer);
    timer = 0;
  }
}

void HostClient::cancel_timers() {
  cancel_timer(heartbeat_timer_);
  cancel_timer(handshake_timer_);
  cancel_timer(terminate_timer_);
  cancel_timer(kill_timer_);
}

} // namespace avui::host

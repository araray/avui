// The `avui-host` side of the out-of-process binding — spec file 11
// §12.3.3 (AVUI-ABI-015/016, AVUI-RUN-024, AVUI-CTL-011).

#include <avui/host/server.hpp>

#include <utility>

namespace avui::host {
namespace {

constexpr std::size_t kMaxPeerIdBytes = 256;

IpcFrame make_handshake_error_frame(std::string_view message) {
  const nlohmann::json payload = {{"$schema", "avui.ipc.error/v1"},
                                  {"source", "host"},
                                  {"kind", "handshake"},
                                  {"message", std::string(message)},
                                  {"traceback_digest", nullptr},
                                  {"fatal", true}};
  return {0, IpcMessageType::Error, encode_ipc_json(payload)};
}

} // namespace

const char *to_string(HostServerState state) noexcept {
  switch (state) {
  case HostServerState::Created:
    return "created";
  case HostServerState::AwaitingHello:
    return "awaiting-hello";
  case HostServerState::Ready:
    return "ready";
  case HostServerState::Closed:
    return "closed";
  }
  return "?";
}

void HostServerConfig::validate() const {
  if (app_address.rfind("avui://app/", 0) != 0 ||
      app_address.size() == std::string("avui://app/").size()) {
    throw HostServerError("host server requires an avui://app/ address");
  }
  if (run_id.empty()) {
    throw HostServerError("host server requires a run id");
  }
  if (heartbeat_period_ms <= 0 || missed_heartbeat_limit == 0) {
    throw HostServerError("host heartbeat policy is out of domain");
  }
  if (handshake_timeout_ms <= 0) {
    throw HostServerError("host handshake timeout is out of domain");
  }
  if (max_outstanding_operations == 0 || max_envelope_bytes == 0) {
    throw HostServerError("host server bounds are out of domain");
  }
  (void)IpcFrameDecoder(max_frame);
}

HostServer::HostServer(Queue &queue, Scheduler &scheduler, const Clock &clock,
                       control::ControlDispatcher &dispatcher,
                       HostServerConfig config, HostServerCallbacks callbacks,
                       control::SessionRegistry *sessions)
    : queue_(&queue), scheduler_(&scheduler), clock_(&clock),
      dispatcher_(&dispatcher), sessions_(sessions), config_(std::move(config)),
      callbacks_(std::move(callbacks)) {
  config_.validate();
}

HostServer::~HostServer() {
  cancel_timers();
  disconnect_session("host server destroyed");
  if (channel_) {
    channel_->close();
    channel_.reset();
  }
}

void HostServer::attach(std::unique_ptr<HostServerChannel> channel) {
  if (state_ != HostServerState::Created) {
    throw HostServerError("host server serves exactly one connection");
  }
  if (!channel) {
    throw HostServerError("host server requires a channel");
  }
  channel_ = std::move(channel);
  const std::weak_ptr<std::uint8_t> lifetime = lifetime_;
  HostServerChannelCallbacks channel_callbacks;
  channel_callbacks.on_frame = [lifetime, this](IpcFrame frame) {
    if (!lifetime.expired()) {
      handle_frame(std::move(frame));
    }
  };
  channel_callbacks.on_decode_error = [lifetime, this](IpcDecodeError error) {
    if (!lifetime.expired()) {
      handle_decode_error(error);
    }
  };
  channel_callbacks.on_closed = [lifetime, this] {
    if (!lifetime.expired()) {
      handle_channel_closed();
    }
  };
  channel_->set_callbacks(std::move(channel_callbacks));
  state_ = HostServerState::AwaitingHello;
  channel_->start();
  const std::weak_ptr<std::uint8_t> guard = lifetime_;
  handshake_timer_ =
      scheduler_->call_later(config_.handshake_timeout_ms, [guard, this] {
        if (!guard.expired()) {
          handshake_expired();
        }
      });
}

bool HostServer::send_event(nlohmann::json payload) {
  if (state_ != HostServerState::Ready) {
    return false;
  }
  IpcFrame frame;
  frame.type = IpcMessageType::Event;
  frame.payload = encode_ipc_json(payload);
  return send(std::move(frame));
}

void HostServer::close(std::string reason) {
  if (state_ == HostServerState::Closed) {
    return;
  }
  cancel_timers();
  disconnect_session(reason);
  state_ = HostServerState::Closed;
  if (channel_) {
    channel_->close();
  }
}

void HostServer::handle_frame(IpcFrame frame) {
  ++counters_.frames_received;
  if (state_ == HostServerState::AwaitingHello) {
    if (frame.type != IpcMessageType::Hello) {
      ++counters_.malformed_frames;
      (void)send(make_handshake_error_frame("expected HELLO"));
      fail_connection("protocol violation: expected HELLO");
      return;
    }
    handle_hello(frame);
    return;
  }
  if (state_ != HostServerState::Ready) {
    return;
  }
  switch (frame.type) {
  case IpcMessageType::HostOp:
    handle_host_op(frame);
    return;
  case IpcMessageType::Ping: {
    std::uint64_t nonce = 0;
    try {
      nonce = decode_host_heartbeat_nonce(frame);
    } catch (const IpcCodecError &) {
      ++counters_.malformed_frames;
      (void)send(make_ipc_error_frame({IpcErrorCode::InvalidPayload, false}));
      return;
    }
    (void)send(make_host_heartbeat_frame(IpcMessageType::Pong, nonce,
                                         clock_->now_ms()));
    return;
  }
  case IpcMessageType::Pong: {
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
      fail_connection("protocol violation: PONG nonce mismatch");
      return;
    }
    missed_heartbeats_ = 0;
    if (nonce == *pending_nonce_) {
      pending_nonce_.reset();
    }
    return;
  }
  case IpcMessageType::Event: {
    try {
      nlohmann::json payload = decode_ipc_json(frame.payload);
      if (callbacks_.on_event) {
        callbacks_.on_event(std::move(payload));
      }
    } catch (const IpcCodecError &) {
      ++counters_.malformed_frames;
    }
    return;
  }
  case IpcMessageType::Error:
    // The peer counted a malformed frame of ours; connection usable.
    ++counters_.malformed_frames;
    return;
  default:
    // Frame types outside the host-mode exchange are counted and
    // answered, never applied (AVUI-RUN-023); the connection stays up.
    ++counters_.malformed_frames;
    (void)send(make_ipc_error_frame({IpcErrorCode::UnknownType, false}));
    return;
  }
}

void HostServer::handle_hello(const IpcFrame &frame) {
  IpcHello hello;
  try {
    hello = ipc_hello_from_json(decode_ipc_json(frame.payload));
  } catch (const IpcCodecError &) {
    ++counters_.malformed_frames;
    (void)send(make_handshake_error_frame("malformed HELLO payload"));
    fail_connection("protocol violation: malformed HELLO");
    return;
  }
  if (hello.role != IpcPeerRole::HostClient) {
    (void)send(
        make_handshake_error_frame("host mode requires the host-client role"));
    fail_connection("protocol violation: foreign peer role");
    return;
  }
  IpcHandshakeConfig handshake;
  handshake.protocol = config_.protocol;
  handshake.codecs = {IpcPayloadCodec::Json};
  handshake.capabilities = config_.offered_capabilities;
  handshake.run_id = config_.run_id;
  handshake.view_spec = config_.view_spec;
  handshake.config_subset = config_.config_subset;
  // The WELCOME codec requires a non-empty digest; the host mode has no
  // resolved theme of its own, so an unset digest negotiates as "none".
  handshake.theme_digest =
      config_.theme_digest.empty() ? "none" : config_.theme_digest;
  IpcWelcome welcome;
  try {
    welcome = negotiate_ipc_hello(hello, handshake);
  } catch (const IpcHandshakeError &error) {
    (void)send(make_handshake_error_frame(error.what()));
    fail_connection(std::string("handshake rejected: ") + error.what());
    return;
  }
  peer_ = hello;
  IpcFrame response;
  response.type = IpcMessageType::Welcome;
  response.payload = encode_ipc_json(ipc_welcome_to_json(welcome));
  if (!send(std::move(response))) {
    fail_connection("host channel refused the WELCOME frame");
    return;
  }
  cancel_timer(handshake_timer_);
  activate_session(hello);
  if (state_ == HostServerState::Closed) {
    return; // session setup rejected the connection
  }
  state_ = HostServerState::Ready;
  const std::weak_ptr<std::uint8_t> guard = lifetime_;
  heartbeat_timer_ =
      scheduler_->call_every(config_.heartbeat_period_ms, [guard, this] {
        if (!guard.expired()) {
          heartbeat_tick();
        }
      });
}

void HostServer::handle_host_op(const IpcFrame &frame) {
  control::ControlEnvelope envelope;
  try {
    envelope =
        decode_host_op_request(frame.payload, config_.max_envelope_bytes);
  } catch (const control::ControlEnvelopeError &) {
    // Undecodable payloads are counted and answered with an ERROR frame
    // while the connection remains usable; nothing is applied
    // (AVUI-RUN-023, AVUI-ABI-015: no permissive parsing).
    ++counters_.malformed_frames;
    (void)send(make_ipc_error_frame({IpcErrorCode::InvalidPayload, false}));
    return;
  }
  if (config_.allowed_methods &&
      config_.allowed_methods->count(envelope.method) == 0) {
    ++counters_.operations_rejected;
    send_failure_outcome(envelope, control::ControlErrorCode::CapabilityDenied,
                         "capability", false,
                         "method is outside the configured host surface");
    return;
  }
  if (outstanding_ids_.size() >= config_.max_outstanding_operations) {
    ++counters_.operations_rejected;
    send_failure_outcome(envelope, control::ControlErrorCode::OperationTimeout,
                         "protocol", true,
                         "host operation admission is saturated");
    return;
  }
  // Server-side identity binding: the wire carries no self-asserted
  // session authority (AVUI-CTL-011).
  if (session_id_.has_value()) {
    envelope.session_id = *session_id_;
    envelope.capability_token = session_token_;
  }
  const std::string operation_id = envelope.id;
  const std::string trace_id = envelope.trace_id;
  outstanding_ids_.insert(operation_id);
  ++counters_.operations_submitted;
  const std::weak_ptr<std::uint8_t> guard = lifetime_;
  control::ControlDispatcher::Completion completion =
      [guard, this, operation_id](control::ControlOutcome outcome) {
        if (guard.expired()) {
          return;
        }
        // Stream/consent notifications keep the operation outstanding;
        // terminal outcomes retire it.
        bool terminal = true;
        if (outcome.error.has_value()) {
          terminal =
              outcome.error->code != control::ControlErrorCode::ConsentRequired;
        } else if (outcome.result.has_value() && outcome.result->is_object() &&
                   outcome.result->contains("subscriptionId")) {
          terminal = false;
        }
        if (terminal && outstanding_ids_.erase(operation_id) != 0) {
          ++counters_.operations_completed;
        }
        IpcFrame response;
        response.type = IpcMessageType::HostOp;
        try {
          response.payload =
              encode_host_op_outcome(outcome, config_.max_envelope_bytes);
        } catch (const control::ControlEnvelopeError &) {
          fail_connection("host outcome could not be encoded");
          return;
        }
        if (!send(std::move(response))) {
          fail_connection("host channel applied backpressure to an "
                          "operation outcome");
        }
      };
  bool accepted = false;
  try {
    accepted = dispatcher_->submit(std::move(envelope), std::move(completion));
  } catch (const control::ControlEnvelopeError &error) {
    outstanding_ids_.erase(operation_id);
    ++counters_.operations_rejected;
    control::ControlEnvelope echo;
    echo.id = operation_id;
    echo.method = "unknown";
    echo.target = config_.app_address;
    echo.trace_id = trace_id;
    send_failure_outcome(echo, error.code(), "protocol", false, error.what());
    return;
  }
  if (!accepted) {
    outstanding_ids_.erase(operation_id);
    ++counters_.operations_rejected;
    control::ControlEnvelope echo;
    echo.id = operation_id;
    echo.method = "unknown";
    echo.target = config_.app_address;
    echo.trace_id = trace_id;
    send_failure_outcome(echo, control::ControlErrorCode::OperationTimeout,
                         "protocol", true,
                         "host dispatch queue applied backpressure");
  }
}

void HostServer::handle_decode_error(IpcDecodeError error) {
  ++counters_.malformed_frames;
  if (error.fatal) {
    fail_connection(std::string("unrecoverable framing error: ") +
                    to_string(error.code));
    return;
  }
  (void)send(make_ipc_error_frame(error));
}

void HostServer::handle_channel_closed() {
  if (state_ == HostServerState::Closed) {
    return;
  }
  cancel_timers();
  disconnect_session("transport closed");
  state_ = HostServerState::Closed;
  if (callbacks_.on_shutdown) {
    // AVUI-ABI-016: transport closure is the normative shutdown
    // trigger; the application restores any owned terminal within the
    // worker-join shutdown grace.
    try {
      callbacks_.on_shutdown("transport closed");
    } catch (...) {
    }
  }
}

void HostServer::heartbeat_tick() {
  if (pending_nonce_.has_value()) {
    ++missed_heartbeats_;
    ++counters_.heartbeats_missed;
    if (missed_heartbeats_ >= config_.missed_heartbeat_limit) {
      fail_connection("client heartbeat lost");
      return;
    }
  }
  const std::uint64_t nonce = next_nonce_++;
  pending_nonce_ = nonce;
  ++counters_.heartbeats_sent;
  if (!send(make_host_heartbeat_frame(IpcMessageType::Ping, nonce,
                                      clock_->now_ms()))) {
    fail_connection("host channel refused the heartbeat");
  }
}

void HostServer::handshake_expired() {
  fail_connection("host handshake timed out");
}

void HostServer::activate_session(const IpcHello &hello) {
  if (sessions_ == nullptr) {
    return;
  }
  std::string identifier =
      hello.peer_id.empty() ? "host-client" : hello.peer_id;
  if (identifier.size() > kMaxPeerIdBytes) {
    identifier.resize(kMaxPeerIdBytes);
  }
  identifier = "host-" + identifier;
  control::ClientIdentity identity;
  identity.name = hello.peer_id.empty() ? "host-client" : hello.peer_id;
  identity.version = to_string(hello.protocol);
  identity.transport = "host";
  identity.origin = "same-user";
  const std::string trace = next_trace_id();
  try {
    sessions_->connect(identifier, control::SessionAdapter::Host, identity,
                       trace);
    sessions_->authenticate(identifier, trace);
    const control::SessionActivation activation = sessions_->activate(
        identifier, config_.negotiated_versions,
        host_grants_from_capabilities(hello.capabilities,
                                      config_.offered_capabilities),
        trace);
    session_id_ = identifier;
    session_token_ = activation.token.value;
  } catch (const std::exception &error) {
    (void)send(make_handshake_error_frame(error.what()));
    fail_connection(std::string("host session setup failed: ") + error.what());
  }
}

void HostServer::disconnect_session(std::string_view reason) {
  if (sessions_ == nullptr || !session_id_.has_value()) {
    return;
  }
  const std::string identifier = *session_id_;
  session_id_.reset();
  session_token_.reset();
  try {
    sessions_->disconnect(identifier, next_trace_id(), std::string(reason));
  } catch (...) {
  }
}

void HostServer::fail_connection(std::string reason) {
  if (state_ == HostServerState::Closed) {
    return;
  }
  cancel_timers();
  disconnect_session(reason);
  state_ = HostServerState::Closed;
  if (channel_) {
    channel_->close();
  }
  if (callbacks_.on_shutdown) {
    try {
      callbacks_.on_shutdown(reason);
    } catch (...) {
    }
  }
}

void HostServer::send_failure_outcome(const control::ControlEnvelope &envelope,
                                      control::ControlErrorCode code,
                                      std::string category, bool retryable,
                                      std::string message) {
  control::StructuredControlError error;
  error.code = code;
  error.category = std::move(category);
  error.retryable = retryable;
  error.message = std::move(message);
  IpcFrame response;
  response.type = IpcMessageType::HostOp;
  try {
    response.payload = encode_host_op_outcome(
        control::ControlOutcome::failure(envelope, std::move(error)),
        config_.max_envelope_bytes);
  } catch (const control::ControlEnvelopeError &) {
    fail_connection("host failure outcome could not be encoded");
    return;
  }
  if (!send(std::move(response))) {
    fail_connection("host channel applied backpressure to an outcome");
  }
}

bool HostServer::send(IpcFrame frame) {
  if (!channel_ || state_ == HostServerState::Closed) {
    return false;
  }
  return channel_->send(std::move(frame)) != IpcEnqueueResult::Backpressure;
}

void HostServer::cancel_timer(Scheduler::TimerId &timer) {
  if (timer != 0) {
    scheduler_->cancel(timer);
    timer = 0;
  }
}

void HostServer::cancel_timers() {
  cancel_timer(handshake_timer_);
  cancel_timer(heartbeat_timer_);
}

std::string HostServer::next_trace_id() {
  return "host-trace-" + std::to_string(next_trace_++);
}

} // namespace avui::host

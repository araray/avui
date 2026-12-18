// AHP wire transports over the host/client adapter cores (AVUI-AHP-013, the
// AHP rows of AVUI-CTL-019/020).
//
// Transport matrix (file 10, Table 11.9):
//
// - embedded host / local client (default local deployment): JSON-RPC over a
//   same-user IPC / message-port stream with a peer-credential check at
//   accept; no network listener is ever opened. The framing is a 4-byte
//   big-endian length prefix; the platform binding is declared through
//   ahp_ipc_platform_transport() for the capability profile;
// - remote host / client: JSON-RPC over WebSocket with TLS mandatory (wss)
//   and authentication at the upgrade request — before negotiation.
//
// Network, TLS, and credential services are injected seams; this header owns
// the framing codecs, the bounded upgrade-request parsing, and the
// JSON-RPC ↔ adapter-core routing (initialize/subscribe/action/goodbye on
// the host, ahp.message dispatch on the client). Disconnects converge on the
// AHP core's reconnect-grace and C1 teardown paths (AVUI-AHP-014,
// AVUI-CTL-020). The byte-stream/TLS/credential seam shapes and the
// WebSocket codec deliberately mirror avui/mcp/transport.hpp — the two
// adapters must stay independently removable — with wire behavior pinned
// byte-for-byte by the shared corpora under tests/ahp and tests/mcp.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/ahp/channel.hpp>
#include <avui/ahp/client.hpp>
#include <avui/ahp/host.hpp>
#include <avui/ahp/version.hpp>
#include <avui/control/session.hpp>
#include <avui/core/error.hpp>

namespace avui::ahp {

class AhpTransportError : public Error {
public:
  explicit AhpTransportError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "protocol.error";
            options.category = ErrorCategory::Protocol;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the protocol value or state before retrying.";
            return options;
        }()) {}
};

// ---------------------------------------------------------------------------
// Injected service seams (mirror the MCP row; see the header comment)
// ---------------------------------------------------------------------------

class AhpByteStream {
public:
  virtual ~AhpByteStream() = default;
  virtual std::size_t read(char *buffer, std::size_t size) = 0;
  virtual void write(std::string_view bytes) = 0;
  virtual void close() = 0;
  virtual bool at_eof() const = 0;
  virtual bool tls_secured() const = 0;
  virtual std::string peer_description() const = 0;
};

class AhpStreamListener {
public:
  virtual ~AhpStreamListener() = default;
  virtual std::shared_ptr<AhpByteStream> accept() = 0;
  virtual void close() = 0;
  virtual std::string listen_description() const = 0;
};

class AhpTlsTerminator {
public:
  virtual ~AhpTlsTerminator() = default;
  virtual std::shared_ptr<AhpByteStream>
  wrap_server(std::shared_ptr<AhpByteStream> stream) = 0;
  virtual std::shared_ptr<AhpByteStream>
  wrap_client(std::shared_ptr<AhpByteStream> stream,
              std::string_view server_name) = 0;
};

// Server-row credential service: maps upgrade-request credentials to a
// neutral client identity before any AHP message is routed (authentication
// before negotiation, AVUI-CTL-020).
class AhpCredentialVerifier {
public:
  virtual ~AhpCredentialVerifier() = default;
  virtual std::optional<control::ClientIdentity>
  verify(const std::map<std::string, std::string> &headers,
         std::string_view peer_description) const = 0;
};

// Client-row credential service: resolves the Authorization header from the
// secret store at send time; the transport never stores or logs it.
class AhpClientCredentials {
public:
  virtual ~AhpClientCredentials() = default;
  virtual std::string authorization_header() = 0;
};

// Local-row same-user check (Table 11.9, AHP embedded host): verifies the
// IPC peer runs as the expected user (SO_PEERCRED on POSIX). Injected so the
// platform binding is replaceable; mismatches are refused, never waived.
class AhpPeerCredentialCheck {
public:
  virtual ~AhpPeerCredentialCheck() = default;
  virtual bool same_user(const AhpByteStream &stream) const = 0;
};

// The platform binding of the local row, recorded in the capability profile
// (AVUI-AHP-013 declares platform-specific IPC differences there).
std::string ahp_ipc_platform_transport();

// ---------------------------------------------------------------------------
// Bounds
// ---------------------------------------------------------------------------

struct AhpTransportLimits {
  std::size_t max_frame_bytes = 256u * 1024u;
  std::size_t max_message_bytes = 256u * 1024u;
  std::size_t max_header_bytes = 8u * 1024u;
  std::size_t max_connections = 8;
  std::uint32_t max_requests_per_window = 64;
  std::int64_t request_window_ms = 1'000;
  std::int64_t idle_timeout_ms = 60'000;
  std::size_t max_pending_output_bytes = 512u * 1024u;

  void validate() const;
};

// ---------------------------------------------------------------------------
// WebSocket framing codec (RFC 6455 subset; behavior pinned by tests/ahp)
// ---------------------------------------------------------------------------

enum class AhpWsRole : std::uint8_t { Server, Client };

enum class AhpWsEventKind : std::uint8_t { Message, Ping, Pong, Close };

struct AhpWsEvent {
  AhpWsEventKind kind = AhpWsEventKind::Message;
  std::string payload;
  std::uint16_t close_code = 1000;
  std::string close_reason;
};

class AhpWsError : public AhpTransportError {
public:
  AhpWsError(std::uint16_t close_code, const std::string &message)
      : AhpTransportError(message), close_code_(close_code) {}
  std::uint16_t close_code() const noexcept { return close_code_; }

private:
  std::uint16_t close_code_;
};

class AhpWsCodec {
public:
  explicit AhpWsCodec(AhpWsRole role, std::size_t max_frame_bytes,
                      std::size_t max_message_bytes);

  std::vector<AhpWsEvent> feed(std::string_view bytes);
  std::string encode_text(std::string_view payload) const;
  std::string encode_pong(std::string_view payload) const;
  std::string encode_close(std::uint16_t code, std::string_view reason) const;

  bool message_in_progress() const noexcept { return !fragmented_.empty(); }

private:
  std::string encode_frame(std::uint8_t opcode, bool fin,
                           std::string_view payload) const;

  AhpWsRole role_;
  std::size_t max_frame_bytes_;
  std::size_t max_message_bytes_;
  std::string buffer_;
  std::string fragmented_;
  std::uint8_t fragmented_opcode_ = 0;
};

std::string ahp_websocket_accept_key(std::string_view sec_websocket_key);

// ---------------------------------------------------------------------------
// Local row framing: 4-byte big-endian length-prefixed JSON documents
// ---------------------------------------------------------------------------

class AhpIpcFraming {
public:
  explicit AhpIpcFraming(std::size_t max_frame_bytes);

  // Complete payloads harvested from the stream bytes. Throws
  // AhpTransportError("message-too-large" / "malformed-frame").
  std::vector<std::string> feed(std::string_view bytes);
  std::string encode(std::string_view payload) const;

private:
  std::size_t max_frame_bytes_;
  std::string buffer_;
};

// ---------------------------------------------------------------------------
// JSON-RPC vocabulary (corpus-pinned by tests/ahp/transport_frames_v1.json)
// ---------------------------------------------------------------------------

inline constexpr std::string_view kAhpRpcInitialize = "ahp.initialize";
inline constexpr std::string_view kAhpRpcSubscribe = "ahp.subscribe";
inline constexpr std::string_view kAhpRpcUnsubscribe = "ahp.unsubscribe";
inline constexpr std::string_view kAhpRpcAction = "ahp.action";
inline constexpr std::string_view kAhpRpcGoodbye = "ahp.goodbye";
inline constexpr std::string_view kAhpRpcMessage = "ahp.message";

// ---------------------------------------------------------------------------
// Host-side transports
// ---------------------------------------------------------------------------

// Issues the channel-scoped grants the session is activated with after a
// successful negotiation (Table 11.9, channel-scoped grants at initialize).
using AhpGrantIssuer = std::function<std::vector<control::CapabilityGrant>(
    const control::ClientIdentity &, const std::string &client_id)>;

// Operator-visible connection projection row: who is connected, from where,
// over which transport (never carries secrets).
struct AhpConnectionView {
  std::string peer_key;
  std::string client_id;
  std::string state;     // "authenticating" | "negotiating" | "connected"
  std::string transport; // "wss" | "ipc"
  std::string origin;
  std::string identity_name;

  nlohmann::json to_json() const;
};

namespace detail {
class AhpHostPeerRouter;
} // namespace detail

// Remote host row: JSON-RPC over WebSocket, TLS mandatory. Construction
// requires the TLS terminator and the credential verifier; accepted
// plaintext streams are closed unread; authentication completes at the
// upgrade request, before initialize (AVUI-CTL-020). Socket close enters
// the core's reconnect grace; a new initialize for the same client id
// inside the grace window rides the ordered reconnect path; grace
// exhaustion is swept through the ordinary C1 teardown (AVUI-AHP-014).
class AhpWssHostTransport {
public:
  AhpWssHostTransport(AhpHostCore &core,
                      std::shared_ptr<AhpStreamListener> listener,
                      std::shared_ptr<AhpTlsTerminator> tls,
                      std::shared_ptr<AhpCredentialVerifier> authenticator,
                      std::string origin, AhpGrantIssuer grant_issuer = {},
                      AhpTransportLimits limits = {});
  ~AhpWssHostTransport();

  const std::string &origin() const noexcept { return origin_; }

  void poll(std::int64_t now_ms);
  // Idempotent: every peer is disconnected through the core's ordinary
  // teardown and every stream closes.
  void close();
  bool closed() const noexcept { return closed_; }

  std::vector<AhpConnectionView> connections() const;
  std::size_t connection_count() const;

private:
  struct Connection;

  AhpHostCore &core_;
  std::shared_ptr<AhpStreamListener> listener_;
  std::shared_ptr<AhpTlsTerminator> tls_;
  std::shared_ptr<AhpCredentialVerifier> authenticator_;
  std::string origin_;
  AhpTransportLimits limits_;
  std::unique_ptr<detail::AhpHostPeerRouter> router_;
  std::vector<std::unique_ptr<Connection>> connections_;
  std::uint64_t next_connection_ = 0;
  bool closed_ = false;

  friend class detail::AhpHostPeerRouter;
  void accept_pending(std::int64_t now_ms);
  void service(Connection &connection, std::int64_t now_ms);
  void drop_connection(std::size_t index, std::int64_t now_ms,
                       const std::string &reason);
};

// Local host row: JSON-RPC over a same-user IPC/message-port listener
// (AF_UNIX or platform message port; never a network socket). The peer
// credential check runs at accept; refusal closes the stream unread.
class AhpIpcHostTransport {
public:
  AhpIpcHostTransport(AhpHostCore &core,
                      std::shared_ptr<AhpStreamListener> listener,
                      std::shared_ptr<AhpPeerCredentialCheck> peer_check,
                      std::string origin = "same-user",
                      AhpGrantIssuer grant_issuer = {},
                      AhpTransportLimits limits = {});
  ~AhpIpcHostTransport();

  void poll(std::int64_t now_ms);
  void close();
  bool closed() const noexcept { return closed_; }

  std::vector<AhpConnectionView> connections() const;
  std::size_t connection_count() const;

private:
  struct Connection;

  AhpHostCore &core_;
  std::shared_ptr<AhpStreamListener> listener_;
  std::shared_ptr<AhpPeerCredentialCheck> peer_check_;
  std::string origin_;
  AhpTransportLimits limits_;
  std::unique_ptr<detail::AhpHostPeerRouter> router_;
  std::vector<std::unique_ptr<Connection>> connections_;
  std::uint64_t next_connection_ = 0;
  bool closed_ = false;

  friend class detail::AhpHostPeerRouter;
  void accept_pending(std::int64_t now_ms);
  void service(Connection &connection, std::int64_t now_ms);
  void drop_connection(std::size_t index, std::int64_t now_ms,
                       const std::string &reason);
};

// ---------------------------------------------------------------------------
// Client-side transports
// ---------------------------------------------------------------------------

// Injected dial seam for client rows.
class AhpStreamConnector {
public:
  virtual ~AhpStreamConnector() = default;
  virtual std::shared_ptr<AhpByteStream> connect(std::string_view host,
                                                 std::uint16_t port) = 0;
  virtual std::shared_ptr<AhpByteStream>
  connect_local(std::string_view endpoint) = 0;
};

// Drives the client side of the JSON-RPC vocabulary into AhpClientCore:
// initialize (SemVer negotiation through open_host_session), ahp.message
// dispatch (snapshot/action/catch-up/rejection/degradation), action
// proposals as write-ahead ahp.action requests, and ordered reconnect with
// per-channel last-accepted heads presented at initialize.
class AhpClientWire {
public:
  // `send` delivers one outbound JSON-RPC document; `now_ms` and trace ids
  // come from the caller.
  AhpClientWire(AhpClientCore &core, control::ClientIdentity host_identity,
                std::vector<control::CapabilityGrant> grants,
                std::function<void(const nlohmann::json &)> send);

  // Begin the initialize exchange: sends ahp.initialize declaring the
  // client's supported range and the per-channel last-accepted heads.
  void begin_open(std::string trace_id);
  bool open_started() const noexcept { return open_started_; }
  // Feed one inbound document. Completes open_host_session on the
  // initialize result; dispatches ahp.message notifications into the core.
  void handle(const nlohmann::json &document, std::string trace_id);
  const std::optional<AhpClientOpenResult> &open_result() const noexcept {
    return open_result_;
  }

  // Write-ahead optimistic action: returns false when the core refused the
  // proposal (unknown/degraded channel, pending bound full).
  bool propose(std::string_view channel, std::string kind,
               nlohmann::json payload, std::string trace_id);
  void send_goodbye(std::string trace_id);

  // ahp.channel-degraded notifications surfaced for the transcript.
  const std::vector<std::string> &degraded_channels() const noexcept {
    return degraded_channels_;
  }

private:
  nlohmann::json request(std::string_view method, nlohmann::json params);

  AhpClientCore &core_;
  control::ClientIdentity host_identity_;
  std::vector<control::CapabilityGrant> grants_;
  std::function<void(const nlohmann::json &)> send_;
  std::uint64_t next_request_ = 0;
  bool open_started_ = false;
  std::optional<std::uint64_t> open_id_;
  std::optional<AhpClientOpenResult> open_result_;
  std::vector<std::string> degraded_channels_;
};

// Remote client row: wss only — the endpoint URL must use the wss:// scheme
// and the dialed stream must report tls_secured() (AVUI-CTL-020).
class AhpWssClientTransport {
public:
  AhpWssClientTransport(AhpClientCore &core, std::string endpoint_url,
                        std::shared_ptr<AhpStreamConnector> connector,
                        std::shared_ptr<AhpTlsTerminator> tls,
                        std::shared_ptr<AhpClientCredentials> credentials,
                        std::vector<control::CapabilityGrant> grants,
                        AhpTransportLimits limits = {});

  // Connects, performs the WebSocket upgrade with the credential header,
  // and begins initialize. Throws AhpTransportError on transport/auth
  // failure (authentication before negotiation).
  void begin_open(std::string trace_id);
  // Services inbound frames; returns true once open_result() is set.
  bool poll();
  const std::optional<AhpClientOpenResult> &open_result() const;
  AhpClientWire &wire() noexcept { return *wire_; }

  bool propose(std::string_view channel, std::string kind,
               nlohmann::json payload, std::string trace_id);
  void close(std::string reason = "client closed");
  bool closed() const noexcept { return closed_; }
  // Operator-visible origin of the remote host (never secrets).
  const std::string &origin_label() const noexcept { return origin_label_; }

private:
  void send_json(const nlohmann::json &document);

  AhpClientCore &core_;
  std::string endpoint_url_;
  std::string origin_label_;
  std::string host_;
  std::uint16_t port_ = 443;
  std::string path_ = "/ahp";
  std::shared_ptr<AhpStreamConnector> connector_;
  std::shared_ptr<AhpTlsTerminator> tls_;
  std::shared_ptr<AhpClientCredentials> credentials_;
  AhpTransportLimits limits_;
  std::shared_ptr<AhpByteStream> stream_;
  std::unique_ptr<AhpWsCodec> codec_;
  std::unique_ptr<AhpClientWire> wire_;
  std::string input_buffer_;
  std::string handshake_key_;
  std::string pending_trace_;
  bool upgraded_ = false;
  bool closed_ = false;
};

// Local client row: same-user IPC/message-port, no TLS and no network.
class AhpIpcClientTransport {
public:
  AhpIpcClientTransport(AhpClientCore &core, std::string endpoint,
                        std::shared_ptr<AhpStreamConnector> connector,
                        std::vector<control::CapabilityGrant> grants,
                        AhpTransportLimits limits = {});

  void begin_open(std::string trace_id);
  bool poll();
  const std::optional<AhpClientOpenResult> &open_result() const;
  AhpClientWire &wire() noexcept { return *wire_; }

  bool propose(std::string_view channel, std::string kind,
               nlohmann::json payload, std::string trace_id);
  void close(std::string reason = "client closed");
  bool closed() const noexcept { return closed_; }
  const std::string &origin_label() const noexcept { return origin_label_; }

private:
  void send_json(const nlohmann::json &document);

  AhpClientCore &core_;
  std::string endpoint_;
  std::string origin_label_;
  std::shared_ptr<AhpStreamConnector> connector_;
  AhpTransportLimits limits_;
  std::shared_ptr<AhpByteStream> stream_;
  std::unique_ptr<AhpIpcFraming> framing_;
  std::unique_ptr<AhpClientWire> wire_;
  bool closed_ = false;
};

} // namespace avui::ahp

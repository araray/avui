// MCP wire transports over the projection core (AVUI-MCP-013, the MCP rows
// of AVUI-CTL-019/020).
//
// Transport matrix (file 10, Table 11.9):
//
// - local server (default): newline-delimited JSON-RPC over stdio of a
//   spawned child process; same-user implicit authentication with the
//   spawned binary path verified by the parent; no socket is ever opened;
// - remote server: Streamable HTTP (POST for requests, GET for the
//   server-initiated event stream) with authentication before negotiation
//   and TLS mandatory; WebSocket only when the selected MCP profile
//   justifies it — the justification is required at construction and
//   advertised so the capability profile can record it;
// - remote client: Streamable HTTP to the external server over TLS, with
//   credentials resolved through the injected secret provider (never config
//   literals, never logged).
//
// Every network/TLS/credential service is injected: this header defines only
// the byte-stream/listener/TLS/credential seams plus the framing codecs, the
// bounded HTTP/1.1 request parser, and the transport state machines that
// drive McpServerCore / McpClientCore. Disconnects converge on the C1
// cleanup path through McpServerCore::close_peer (AVUI-CTL-014/020).
#pragma once

#include <cstdint>
#include <deque>
#include <filesystem>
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

#include <avui/control/adapter_host.hpp>
#include <avui/control/session.hpp>
#include <avui/core/error.hpp>

namespace avui::mcp {

class McpServerCore;

class McpTransportError : public Error {
public:
  explicit McpTransportError(std::string message)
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
// Injected service seams
// ---------------------------------------------------------------------------

// One ordered byte stream: a socket, a TLS-wrapped socket, a stdio pipe, or
// a test fake. read() is non-blocking: 0 means "no data available now";
// at_eof() distinguishes orderly peer close. tls_secured() reports the
// property asserted by the injected TLS service — remote transports refuse
// plaintext streams (AVUI-CTL-020).
class TransportByteStream {
public:
  virtual ~TransportByteStream() = default;
  virtual std::size_t read(char *buffer, std::size_t size) = 0;
  virtual void write(std::string_view bytes) = 0;
  virtual void close() = 0;
  virtual bool at_eof() const = 0;
  virtual bool tls_secured() const = 0;
  // Operator-visible origin (address, credential identity class); never
  // carries secrets.
  virtual std::string peer_description() const = 0;
};

class TransportListener {
public:
  virtual ~TransportListener() = default;
  // nullptr when no connection is pending.
  virtual std::shared_ptr<TransportByteStream> accept() = 0;
  virtual void close() = 0;
  virtual std::string listen_description() const = 0;
};

// Injected TLS service (AVUI-CTL-020): wraps accepted/dialed streams. A null
// terminator is only admissible for tests; the remote transports require the
// resulting streams to report tls_secured().
class TlsTerminator {
public:
  virtual ~TlsTerminator() = default;
  virtual std::shared_ptr<TransportByteStream>
  wrap_server(std::shared_ptr<TransportByteStream> stream) = 0;
  virtual std::shared_ptr<TransportByteStream>
  wrap_client(std::shared_ptr<TransportByteStream> stream,
              std::string_view server_name) = 0;
  virtual std::string identity_label() const = 0;
};

// Injected credential service for server rows: maps request credentials
// (Authorization header) to a neutral client identity, or nullopt to refuse.
// Authentication completes before any MCP message is routed — before
// negotiation (AVUI-CTL-020).
class PeerCredentialVerifier {
public:
  virtual ~PeerCredentialVerifier() = default;
  virtual std::optional<control::ClientIdentity>
  verify(const std::map<std::string, std::string> &headers,
         std::string_view peer_description) const = 0;
};

// Injected credential service for the client row: resolves the Authorization
// header from the secret store at send time. The transport never persists or
// logs the value (AVUI-CTL-020, secrets never in config/logs).
class ClientCredentialProvider {
public:
  virtual ~ClientCredentialProvider() = default;
  virtual std::string authorization_header() = 0;
};

// ---------------------------------------------------------------------------
// Bounds
// ---------------------------------------------------------------------------

struct McpTransportLimits {
  std::size_t max_message_bytes = 256u * 1024u;
  std::size_t max_header_bytes = 8u * 1024u;
  std::size_t max_body_bytes = 256u * 1024u;
  std::size_t max_frame_bytes = 256u * 1024u;
  std::size_t max_connections = 8;
  std::uint32_t max_requests_per_window = 64;
  std::int64_t request_window_ms = 1'000;
  std::int64_t idle_timeout_ms = 60'000;
  // Backpressure: a connection stops being read while its pending output
  // exceeds the high-water mark.
  std::size_t max_pending_output_bytes = 512u * 1024u;

  void validate() const;
};

// ---------------------------------------------------------------------------
// WebSocket framing codec (RFC 6455 server/client subset)
// ---------------------------------------------------------------------------

enum class WsRole : std::uint8_t { Server, Client };

enum class WsEventKind : std::uint8_t { Message, Ping, Pong, Close };

struct WsInboundEvent {
  WsEventKind kind = WsEventKind::Message;
  std::string payload;
  std::uint16_t close_code = 1000;
  std::string close_reason;
};

// Protocol violations carry the close code the peer must receive (1002
// protocol, 1009 too-large).
class WebSocketError : public McpTransportError {
public:
  WebSocketError(std::uint16_t close_code, const std::string &message)
      : McpTransportError(message), close_code_(close_code) {}
  std::uint16_t close_code() const noexcept { return close_code_; }

private:
  std::uint16_t close_code_;
};

// Incremental frame decoder / message reassembler. The server role requires
// masked incoming frames and sends unmasked; the client role is the mirror.
// Control frames are bounded by the RFC (125 bytes, never fragmented); ping
// is answered automatically with pong. Fragmented messages are reassembled
// under the message ceiling.
class WebSocketCodec {
public:
  explicit WebSocketCodec(WsRole role, std::size_t max_frame_bytes,
                          std::size_t max_message_bytes);

  std::vector<WsInboundEvent> feed(std::string_view bytes);
  std::string encode_text(std::string_view payload) const;
  std::string encode_ping(std::string_view payload) const;
  std::string encode_pong(std::string_view payload) const;
  std::string encode_close(std::uint16_t code, std::string_view reason) const;

  bool message_in_progress() const noexcept { return !fragmented_.empty(); }

private:
  struct Frame {
    bool fin = false;
    std::uint8_t opcode = 0;
    std::string payload;
  };

  Frame decode_frame(); // throws WebSocketError; consumes from buffer_
  std::string encode_frame(std::uint8_t opcode, bool fin,
                           std::string_view payload) const;

  WsRole role_;
  std::size_t max_frame_bytes_;
  std::size_t max_message_bytes_;
  std::string buffer_;
  std::string fragmented_;
  std::uint8_t fragmented_opcode_ = 0;
};

// Sec-WebSocket-Accept for the upgrade handshake (SHA-1 + Base64 of key+GUID
// per RFC 6455 §1.3). Exposed for the corpus-pinned handshake tests.
std::string websocket_accept_key(std::string_view sec_websocket_key);

// ---------------------------------------------------------------------------
// HTTP/1.1 request head parsing (Streamable HTTP, bounded)
// ---------------------------------------------------------------------------

struct HttpRequestHead {
  std::string method;
  std::string target;
  std::map<std::string, std::string> headers; // names case-folded
};

// Strict parse of the request head up to the CRLFCRLF terminator.
// `head` must not include the body. Throws McpTransportError with
// "malformed-request", "headers-too-large", or "unsupported-encoding".
HttpRequestHead parse_http_request_head(std::string_view head,
                                        std::size_t max_header_bytes);

// Content-Length value; throws "unsupported-encoding" for transfer-coding
// requests and "malformed-request" for an invalid/absent length.
std::size_t http_content_length(const HttpRequestHead &head);

std::string encode_http_response(
    int status, std::string_view reason,
    const std::vector<std::pair<std::string, std::string>> &headers,
    std::string_view body);

// ---------------------------------------------------------------------------
// Local row: stdio server transport (default; no socket)
// ---------------------------------------------------------------------------

// Verified same-user spawned binary path (Table 11.9, MCP server local row):
// the resolved canonical path must live under an allowed prefix, be a
// regular file owned by the current effective user, and not be group- or
// world-writable. Returns false on any failure instead of partially
// trusting the path.
bool verify_spawned_server_binary(const std::filesystem::path &binary,
                                  const std::filesystem::path &allowed_prefix);

// Newline-delimited JSON-RPC over the child process's stdin/stdout. Blank
// lines are ignored; a line exceeding the message ceiling fails the
// transport (the parent closes the pipes, which the C1 seam observes as the
// ordinary disconnect path). Responses and out-of-request completions
// (consent-gated calls, progress) are written as NDJSON lines.
class McpStdioServerTransport {
public:
  McpStdioServerTransport(McpServerCore &core, control::ClientIdentity identity,
                          std::shared_ptr<TransportByteStream> input,
                          std::shared_ptr<TransportByteStream> output,
                          McpTransportLimits limits = {});

  const std::string &peer_id() const noexcept { return peer_id_; }
  // Operator-visible origin label: same-user stdio, client identity, and no
  // socket. Never contains secrets.
  std::string origin_label() const;

  // Opens the one neutral session for the stdio peer.
  void open();
  // Services available input, dispatches complete lines, writes responses,
  // and drains out-of-request completions. Returns false once the input
  // reached EOF (pipe closed → session torn down via close_peer).
  bool poll();
  // Idempotent; tears the session down through the core.
  void close(std::string reason = "stdio closed");
  bool closed() const noexcept { return closed_; }

private:
  void dispatch_line(std::string_view line);
  void flush_ready();
  void fail_oversized();

  McpServerCore &core_;
  control::ClientIdentity identity_;
  std::shared_ptr<TransportByteStream> input_;
  std::shared_ptr<TransportByteStream> output_;
  McpTransportLimits limits_;
  std::string peer_id_;
  std::string pending_;
  bool opened_ = false;
  bool closed_ = false;
};

// ---------------------------------------------------------------------------
// Remote rows: Streamable HTTP server (+ justified WebSocket exception)
// ---------------------------------------------------------------------------

struct McpHttpServerConfig {
  std::string path = "/mcp";
  // Operator-visible endpoint label, e.g. "https://cpanel.example:8443/mcp";
  // shown as the connection origin and recorded on the peer identity.
  std::string origin;
  // WebSocket is the documented exception, never a parallel default
  // (AVUI-MCP-013): enabling it requires the selected profile's
  // justification, which is advertised for the capability profile record.
  bool allow_websocket = false;
  std::string websocket_profile_justification;

  void validate() const;
};

// One row of the operator-visible connection projection: who is connected,
// from where, over which transport, since when.
struct McpConnectionView {
  std::string peer_id;
  std::string state;     // "authenticating" | "connected" | "streaming"
  std::string transport; // "streamable-http" | "websocket"
  std::string origin;
  std::string identity_name;
  std::uint32_t requests_in_window = 0;

  nlohmann::json to_json() const;
};

// Streamable HTTP server transport. Construction requires both the TLS
// terminator and the credential verifier — a remote row without either is
// not constructible (AVUI-CTL-020). Accepted plaintext streams are closed
// unread. Authentication completes at the request head, before any MCP
// message is routed (before negotiation). POST carries one JSON-RPC message
// per request; GET opens the server-initiated event stream
// (text/event-stream) that take_ready() completions are flushed to. A GET
// Upgrade to WebSocket is honored only with the profile justification.
class McpStreamableHttpServerTransport {
public:
  McpStreamableHttpServerTransport(
      McpServerCore &core, std::shared_ptr<TransportListener> listener,
      std::shared_ptr<TlsTerminator> tls,
      std::shared_ptr<PeerCredentialVerifier> authenticator,
      McpHttpServerConfig config, McpTransportLimits limits = {});

  const McpHttpServerConfig &config() const noexcept { return config_; }
  // The advertised transport record for the capability profile:
  // "streamable-http" plus, when justified, the WebSocket exception and its
  // justification.
  std::vector<std::string> advertised_transports() const;

  // Accepts pending connections (bounded), services reads/writes, enforces
  // rate and idle bounds, and flushes out-of-request completions. `now_ms`
  // comes from the caller's clock.
  void poll(std::int64_t now_ms);
  // Idempotent: every connection closes into the core's ordinary teardown.
  void close();
  bool closed() const noexcept { return closed_; }

  std::vector<McpConnectionView> connections() const;
  std::size_t connection_count() const;

private:
  struct Connection {
    std::string peer_id;
    std::shared_ptr<TransportByteStream> stream;
    std::optional<control::ClientIdentity> identity;
    std::string transport = "streamable-http";
    std::string input_buffer;
    std::string output_buffer;
    bool websocket = false;
    bool sse = false;
    bool closing = false;
    bool oversized = false;
    std::int64_t last_activity_ms = 0;
    std::int64_t window_start_ms = 0;
    std::uint32_t requests_in_window = 0;
    std::unique_ptr<WebSocketCodec> codec;
  };

  void accept_pending(std::int64_t now_ms);
  void service_http(Connection &connection, std::int64_t now_ms);
  void service_websocket(Connection &connection, std::int64_t now_ms);
  void handle_request(Connection &connection, const HttpRequestHead &head,
                      std::string_view body, std::int64_t now_ms);
  void handle_post(Connection &connection, const HttpRequestHead &head,
                   std::string_view body);
  void handle_get_stream(Connection &connection, const HttpRequestHead &head);
  void handle_upgrade(Connection &connection, const HttpRequestHead &head);
  void route_message(Connection &connection, std::string_view payload);
  bool check_rate(Connection &connection, std::int64_t now_ms);
  void enqueue(Connection &connection, std::string bytes);
  void flush_output(Connection &connection);
  void begin_close(Connection &connection);
  void drop_connection(std::size_t index, const std::string &reason);
  void flush_ready();

  McpServerCore &core_;
  std::shared_ptr<TransportListener> listener_;
  std::shared_ptr<TlsTerminator> tls_;
  std::shared_ptr<PeerCredentialVerifier> authenticator_;
  McpHttpServerConfig config_;
  McpTransportLimits limits_;
  std::vector<std::unique_ptr<Connection>> connections_;
  std::uint64_t next_connection_ = 0;
  bool closed_ = false;
};

// ---------------------------------------------------------------------------
// Remote row: Streamable HTTP client transport
// ---------------------------------------------------------------------------

// Injected dial service for the client row: opens a TLS-secured stream to
// the authority. Kept narrow so hosts plug their own HTTP/TLS stack.
class TransportConnector {
public:
  virtual ~TransportConnector() = default;
  virtual std::shared_ptr<TransportByteStream> connect(std::string_view host,
                                                       std::uint16_t port) = 0;
};

// Streamable HTTP client for McpClientCore's McpTransport callable. The
// endpoint must be https:// — a remote MCP client relationship never crosses
// a network boundary without TLS (Table 11.9). Each call performs one POST
// with one JSON-RPC message and returns the JSON response body; transport,
// authentication, and size failures raise McpTransportError, which the core
// surfaces through the provider lifecycle (AVUI-MCP-010).
class McpStreamableHttpClientTransport {
public:
  McpStreamableHttpClientTransport(
      std::string endpoint_url, std::shared_ptr<TransportConnector> connector,
      std::shared_ptr<ClientCredentialProvider> credentials,
      McpTransportLimits limits = {});

  nlohmann::json operator()(const nlohmann::json &request);

  // Server origin for palette/inspector provenance labels (never secrets).
  const std::string &origin_label() const noexcept { return origin_label_; }
  const std::string &path() const noexcept { return path_; }

private:
  std::string endpoint_url_;
  std::string origin_label_;
  std::string host_;
  std::uint16_t port_ = 443;
  std::string path_ = "/mcp";
  std::shared_ptr<TransportConnector> connector_;
  std::shared_ptr<ClientCredentialProvider> credentials_;
  McpTransportLimits limits_;
};

} // namespace avui::mcp

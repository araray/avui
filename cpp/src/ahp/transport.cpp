#include <avui/ahp/transport.hpp>

#include <algorithm>
#include <array>
#include <cctype>
#include <cstring>

namespace avui::ahp {

namespace {

// SHA-1 (RFC 3174) for the WebSocket accept key only.
class Sha1 {
public:
  Sha1() { reset(); }

  void reset() {
    state_ = {0x67452301u, 0xEFCDAB89u, 0x98BADCFEu, 0x10325476u, 0xC3D2E1F0u};
    length_bytes_ = 0;
    block_used_ = 0;
  }

  void update(const std::uint8_t *data, std::size_t size) {
    length_bytes_ += size;
    while (size > 0) {
      const std::size_t take = std::min(size, block_.size() - block_used_);
      std::memcpy(block_.data() + block_used_, data, take);
      block_used_ += take;
      data += take;
      size -= take;
      if (block_used_ == block_.size()) {
        process_block();
        block_used_ = 0;
      }
    }
  }

  std::array<std::uint8_t, 20> finish() {
    const std::uint64_t bit_length = length_bytes_ * 8u;
    const std::uint8_t pad = 0x80;
    update(&pad, 1);
    const std::uint8_t zero = 0;
    while (block_used_ != 56)
      update(&zero, 1);
    std::array<std::uint8_t, 8> length_block{};
    for (std::size_t index = 0; index < 8; ++index)
      length_block[index] =
          static_cast<std::uint8_t>(bit_length >> (56 - index * 8));
    update(length_block.data(), length_block.size());
    std::array<std::uint8_t, 20> digest{};
    for (std::size_t index = 0; index < state_.size(); ++index) {
      digest[index * 4] = static_cast<std::uint8_t>(state_[index] >> 24);
      digest[index * 4 + 1] = static_cast<std::uint8_t>(state_[index] >> 16);
      digest[index * 4 + 2] = static_cast<std::uint8_t>(state_[index] >> 8);
      digest[index * 4 + 3] = static_cast<std::uint8_t>(state_[index]);
    }
    return digest;
  }

private:
  static std::uint32_t rotate(std::uint32_t value, std::uint32_t bits) {
    return (value << bits) | (value >> (32 - bits));
  }

  void process_block() {
    std::array<std::uint32_t, 80> words{};
    for (std::size_t index = 0; index < 16; ++index) {
      words[index] = (static_cast<std::uint32_t>(block_[index * 4]) << 24) |
                     (static_cast<std::uint32_t>(block_[index * 4 + 1]) << 16) |
                     (static_cast<std::uint32_t>(block_[index * 4 + 2]) << 8) |
                     static_cast<std::uint32_t>(block_[index * 4 + 3]);
    }
    for (std::size_t index = 16; index < 80; ++index)
      words[index] = rotate(words[index - 3] ^ words[index - 8] ^
                                words[index - 14] ^ words[index - 16],
                            1);
    std::uint32_t a = state_[0];
    std::uint32_t b = state_[1];
    std::uint32_t c = state_[2];
    std::uint32_t d = state_[3];
    std::uint32_t e = state_[4];
    for (std::size_t index = 0; index < 80; ++index) {
      std::uint32_t f = 0;
      std::uint32_t k = 0;
      if (index < 20) {
        f = (b & c) | ((~b) & d);
        k = 0x5A827999u;
      } else if (index < 40) {
        f = b ^ c ^ d;
        k = 0x6ED9EBA1u;
      } else if (index < 60) {
        f = (b & c) | (b & d) | (c & d);
        k = 0x8F1BBCDCu;
      } else {
        f = b ^ c ^ d;
        k = 0xCA62C1D6u;
      }
      const std::uint32_t next = rotate(a, 5) + f + e + k + words[index];
      e = d;
      d = c;
      c = rotate(b, 30);
      b = a;
      a = next;
    }
    state_[0] += a;
    state_[1] += b;
    state_[2] += c;
    state_[3] += d;
    state_[4] += e;
  }

  std::array<std::uint32_t, 5> state_{};
  std::array<std::uint8_t, 64> block_{};
  std::uint64_t length_bytes_ = 0;
  std::size_t block_used_ = 0;
};

std::string base64_encode(const std::uint8_t *data, std::size_t size) {
  static constexpr char kAlphabet[] =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string output;
  output.reserve(((size + 2) / 3) * 4);
  for (std::size_t index = 0; index < size; index += 3) {
    const std::uint32_t group =
        (static_cast<std::uint32_t>(data[index]) << 16) |
        (index + 1 < size ? (static_cast<std::uint32_t>(data[index + 1]) << 8)
                          : 0u) |
        (index + 2 < size ? static_cast<std::uint32_t>(data[index + 2]) : 0u);
    output.push_back(kAlphabet[(group >> 18) & 63]);
    output.push_back(kAlphabet[(group >> 12) & 63]);
    output.push_back(index + 1 < size ? kAlphabet[(group >> 6) & 63] : '=');
    output.push_back(index + 2 < size ? kAlphabet[group & 63] : '=');
  }
  return output;
}

std::string fold_ascii(std::string_view text) {
  std::string folded(text);
  std::transform(folded.begin(), folded.end(), folded.begin(),
                 [](unsigned char value) { return std::tolower(value); });
  return folded;
}

// Bounded HTTP/1.1 head for the WebSocket upgrade request (the only HTTP
// the AHP remote row speaks).
struct UpgradeHead {
  std::string method;
  std::string target;
  std::map<std::string, std::string> headers;
};

UpgradeHead parse_upgrade_head(std::string_view head,
                               std::size_t max_header_bytes) {
  if (head.size() > max_header_bytes)
    throw AhpTransportError("headers-too-large");
  const std::size_t line_end = head.find("\r\n");
  if (line_end == std::string_view::npos)
    throw AhpTransportError("malformed-request");
  const std::string_view request_line = head.substr(0, line_end);
  const std::size_t first_space = request_line.find(' ');
  const std::size_t last_space = request_line.rfind(' ');
  if (first_space == std::string_view::npos || first_space == last_space)
    throw AhpTransportError("malformed-request");
  UpgradeHead parsed;
  parsed.method = std::string(request_line.substr(0, first_space));
  parsed.target = std::string(
      request_line.substr(first_space + 1, last_space - first_space - 1));
  if (parsed.method != "GET" || parsed.target.empty() ||
      request_line.substr(last_space + 1) != "HTTP/1.1")
    throw AhpTransportError("malformed-request");
  std::size_t offset = line_end + 2;
  while (offset < head.size()) {
    const std::size_t end = head.find("\r\n", offset);
    if (end == std::string_view::npos)
      throw AhpTransportError("malformed-request");
    const std::string_view line = head.substr(offset, end - offset);
    offset = end + 2;
    if (line.empty())
      break;
    const std::size_t colon = line.find(':');
    if (colon == std::string_view::npos || colon == 0)
      throw AhpTransportError("malformed-request");
    std::string_view value = line.substr(colon + 1);
    while (!value.empty() && (value.front() == ' ' || value.front() == '\t'))
      value.remove_prefix(1);
    while (!value.empty() && (value.back() == ' ' || value.back() == '\t'))
      value.remove_suffix(1);
    parsed.headers[fold_ascii(line.substr(0, colon))] = std::string(value);
  }
  return parsed;
}

std::string http_error_response(int status, std::string_view reason) {
  const std::string body(reason);
  return "HTTP/1.1 " + std::to_string(status) + " " + std::string(reason) +
         "\r\nContent-Length: " + std::to_string(body.size()) +
         "\r\nConnection: close\r\n\r\n" + body;
}

// JSON-RPC error codes pinned by tests/ahp/transport_frames_v1.json.
constexpr int kInvalidRequest = -32600;
constexpr int kMethodNotFound = -32601;
constexpr int kInvalidParams = -32602;
constexpr int kServerError = -32000;

nlohmann::json rpc_error(const nlohmann::json &id, int code,
                         const std::string &message) {
  return {{"jsonrpc", "2.0"},
          {"id", id},
          {"error", {{"code", code}, {"message", message}}}};
}

nlohmann::json rpc_result(const nlohmann::json &id, nlohmann::json result) {
  return {{"jsonrpc", "2.0"}, {"id", id}, {"result", std::move(result)}};
}

std::optional<std::uint64_t> json_uint(const nlohmann::json &object,
                                       const char *key) {
  const auto found = object.find(key);
  if (found == object.end() || !found->is_number_unsigned())
    return std::nullopt;
  return found->get<std::uint64_t>();
}

control::ClientIdentity client_identity_from(const nlohmann::json &params,
                                             std::string transport,
                                             std::string origin) {
  control::ClientIdentity identity;
  const auto client = params.find("client");
  if (client != params.end() && client->is_object()) {
    identity.name = client->value("name", "");
    identity.version = client->value("version", "");
  }
  identity.transport = std::move(transport);
  identity.origin = std::move(origin);
  identity.validate();
  return identity;
}

} // namespace

// ---------------------------------------------------------------------------
// Bounds
// ---------------------------------------------------------------------------

void AhpTransportLimits::validate() const {
  if (max_frame_bytes == 0 || max_message_bytes == 0 || max_header_bytes == 0)
    throw AhpTransportError("AHP transport byte ceilings must be positive");
  if (max_frame_bytes > max_message_bytes)
    throw AhpTransportError("AHP frame ceiling exceeds the message ceiling");
  if (max_connections == 0)
    throw AhpTransportError("AHP transport connection bound must be positive");
  if (max_requests_per_window == 0 || request_window_ms <= 0)
    throw AhpTransportError("AHP transport rate window must be positive");
  if (idle_timeout_ms <= 0)
    throw AhpTransportError("AHP transport idle timeout must be positive");
}

std::string ahp_ipc_platform_transport() {
#if defined(_WIN32)
  return "windows-message-port";
#elif defined(__unix__) || defined(__APPLE__)
  return "unix-domain-socket";
#else
  return "unsupported";
#endif
}

// ---------------------------------------------------------------------------
// WebSocket codec
// ---------------------------------------------------------------------------

AhpWsCodec::AhpWsCodec(AhpWsRole role, std::size_t max_frame_bytes,
                       std::size_t max_message_bytes)
    : role_(role), max_frame_bytes_(max_frame_bytes),
      max_message_bytes_(max_message_bytes) {
  if (max_frame_bytes == 0 || max_message_bytes == 0 ||
      max_frame_bytes > max_message_bytes)
    throw AhpTransportError("invalid AHP WebSocket codec bounds");
}

std::vector<AhpWsEvent> AhpWsCodec::feed(std::string_view bytes) {
  buffer_.append(bytes);
  if (buffer_.size() > max_frame_bytes_ + 14)
    throw AhpWsError(1009, "websocket frame exceeds the frame ceiling");
  std::vector<AhpWsEvent> events;
  for (;;) {
    const std::size_t available = buffer_.size();
    if (available < 2)
      break;
    const bool fin = (buffer_[0] & 0x80) != 0;
    const std::uint8_t rsv = buffer_[0] & 0x70;
    const std::uint8_t opcode = buffer_[0] & 0x0F;
    const bool masked = (buffer_[1] & 0x80) != 0;
    const std::uint64_t length_tag = buffer_[1] & 0x7F;
    if (rsv != 0)
      throw AhpWsError(1002, "websocket frame sets reserved bits");
    if (masked != (role_ == AhpWsRole::Server))
      throw AhpWsError(1002, role_ == AhpWsRole::Server
                                 ? "client frame is not masked"
                                 : "server frame is masked");
    std::size_t header = 2;
    std::uint64_t payload_length = length_tag;
    if (length_tag == 126) {
      if (available < header + 2)
        break;
      payload_length = (static_cast<std::uint8_t>(buffer_[2]) << 8) |
                       static_cast<std::uint8_t>(buffer_[3]);
      header += 2;
    } else if (length_tag == 127) {
      if (available < header + 8)
        break;
      payload_length = 0;
      for (std::size_t index = 0; index < 8; ++index)
        payload_length = (payload_length << 8) |
                         static_cast<std::uint8_t>(buffer_[2 + index]);
      if (payload_length & (1ull << 63))
        throw AhpWsError(1002, "websocket 64-bit length sets high bit");
    }
    if (payload_length > max_frame_bytes_)
      throw AhpWsError(1009, "websocket frame exceeds the frame ceiling");
    if (masked)
      header += 4;
    if (available < header + payload_length)
      break;
    std::string payload = buffer_.substr(header, payload_length);
    if (masked) {
      const std::size_t key_offset = header - 4;
      for (std::size_t index = 0; index < payload.size(); ++index)
        payload[index] = static_cast<char>(
            static_cast<std::uint8_t>(payload[index]) ^
            static_cast<std::uint8_t>(buffer_[key_offset + index % 4]));
    }
    buffer_.erase(0, header + payload_length);

    const bool control = (opcode & 0x8) != 0;
    if (control && (!fin || payload_length > 125))
      throw AhpWsError(1002, "websocket control frame is fragmented");
    switch (opcode) {
    case 0x0:
      if (fragmented_opcode_ == 0)
        throw AhpWsError(1002, "websocket continuation without start");
      if (fragmented_.size() + payload.size() > max_message_bytes_)
        throw AhpWsError(1009, "websocket message exceeds the message ceiling");
      fragmented_.append(payload);
      if (fin) {
        AhpWsEvent event;
        event.kind = AhpWsEventKind::Message;
        event.payload = std::move(fragmented_);
        fragmented_.clear();
        fragmented_opcode_ = 0;
        events.push_back(std::move(event));
      }
      break;
    case 0x1:
    case 0x2:
      if (fragmented_opcode_ != 0)
        throw AhpWsError(1002, "websocket message interleaves frames");
      if (payload.size() > max_message_bytes_)
        throw AhpWsError(1009, "websocket message exceeds the message ceiling");
      if (!fin) {
        fragmented_ = std::move(payload);
        fragmented_opcode_ = opcode;
      } else {
        AhpWsEvent event;
        event.kind = AhpWsEventKind::Message;
        event.payload = std::move(payload);
        events.push_back(std::move(event));
      }
      break;
    case 0x8: {
      if (payload.size() == 1)
        throw AhpWsError(1002, "websocket close carries a lone byte");
      AhpWsEvent event;
      event.kind = AhpWsEventKind::Close;
      if (payload.size() >= 2) {
        event.close_code = (static_cast<std::uint8_t>(payload[0]) << 8) |
                           static_cast<std::uint8_t>(payload[1]);
        event.close_reason = payload.substr(2);
      }
      events.push_back(std::move(event));
      break;
    }
    case 0x9: {
      AhpWsEvent event;
      event.kind = AhpWsEventKind::Ping;
      event.payload = std::move(payload);
      events.push_back(std::move(event));
      break;
    }
    case 0xA: {
      AhpWsEvent event;
      event.kind = AhpWsEventKind::Pong;
      event.payload = std::move(payload);
      events.push_back(std::move(event));
      break;
    }
    default:
      throw AhpWsError(1002, "websocket opcode is reserved");
    }
  }
  return events;
}

std::string AhpWsCodec::encode_frame(std::uint8_t opcode, bool fin,
                                     std::string_view payload) const {
  std::string frame;
  frame.push_back(static_cast<char>((fin ? 0x80 : 0x00) | (opcode & 0x0F)));
  const bool mask = role_ == AhpWsRole::Client;
  const std::size_t length = payload.size();
  if (length < 126) {
    frame.push_back(
        static_cast<char>((mask ? 0x80 : 0x00) | static_cast<char>(length)));
  } else if (length <= 0xFFFF) {
    frame.push_back(static_cast<char>((mask ? 0x80 : 0x00) | 126));
    frame.push_back(static_cast<char>(length >> 8));
    frame.push_back(static_cast<char>(length & 0xFF));
  } else {
    frame.push_back(static_cast<char>((mask ? 0x80 : 0x00) | 127));
    for (int shift = 56; shift >= 0; shift -= 8)
      frame.push_back(static_cast<char>((length >> shift) & 0xFF));
  }
  if (mask) {
    static thread_local std::uint32_t counter = 0x85EBCA6Bu;
    counter ^= counter << 13;
    counter ^= counter >> 17;
    counter ^= counter << 5;
    const std::array<std::uint8_t, 4> key = {
        static_cast<std::uint8_t>(counter >> 24),
        static_cast<std::uint8_t>(counter >> 16),
        static_cast<std::uint8_t>(counter >> 8),
        static_cast<std::uint8_t>(counter)};
    frame.append(reinterpret_cast<const char *>(key.data()), key.size());
    for (std::size_t index = 0; index < payload.size(); ++index)
      frame.push_back(static_cast<char>(
          static_cast<std::uint8_t>(payload[index]) ^ key[index % 4]));
  } else {
    frame.append(payload);
  }
  return frame;
}

std::string AhpWsCodec::encode_text(std::string_view payload) const {
  return encode_frame(0x1, true, payload);
}

std::string AhpWsCodec::encode_pong(std::string_view payload) const {
  return encode_frame(0xA, true, payload);
}

std::string AhpWsCodec::encode_close(std::uint16_t code,
                                     std::string_view reason) const {
  std::string payload;
  payload.push_back(static_cast<char>(code >> 8));
  payload.push_back(static_cast<char>(code & 0xFF));
  payload.append(reason.substr(0, 123));
  return encode_frame(0x8, true, payload);
}

std::string ahp_websocket_accept_key(std::string_view sec_websocket_key) {
  static constexpr std::string_view kGuid =
      "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
  Sha1 sha1;
  const std::string combined =
      std::string(sec_websocket_key) + std::string(kGuid);
  sha1.update(reinterpret_cast<const std::uint8_t *>(combined.data()),
              combined.size());
  const auto digest = sha1.finish();
  return base64_encode(digest.data(), digest.size());
}

// ---------------------------------------------------------------------------
// IPC framing
// ---------------------------------------------------------------------------

AhpIpcFraming::AhpIpcFraming(std::size_t max_frame_bytes)
    : max_frame_bytes_(max_frame_bytes) {
  if (max_frame_bytes == 0)
    throw AhpTransportError("AHP IPC frame ceiling must be positive");
}

std::vector<std::string> AhpIpcFraming::feed(std::string_view bytes) {
  buffer_.append(bytes);
  if (buffer_.size() > max_frame_bytes_ + 4)
    throw AhpTransportError("message-too-large");
  std::vector<std::string> messages;
  for (;;) {
    if (buffer_.size() < 4)
      break;
    const std::uint32_t declared =
        (static_cast<std::uint8_t>(buffer_[0]) << 24) |
        (static_cast<std::uint8_t>(buffer_[1]) << 16) |
        (static_cast<std::uint8_t>(buffer_[2]) << 8) |
        static_cast<std::uint8_t>(buffer_[3]);
    if (declared == 0)
      throw AhpTransportError("malformed-frame");
    if (declared > max_frame_bytes_)
      throw AhpTransportError("message-too-large");
    if (buffer_.size() < 4 + declared)
      break;
    messages.push_back(buffer_.substr(4, declared));
    buffer_.erase(0, 4 + declared);
  }
  return messages;
}

std::string AhpIpcFraming::encode(std::string_view payload) const {
  if (payload.empty() || payload.size() > max_frame_bytes_)
    throw AhpTransportError("message-too-large");
  const std::uint32_t length = static_cast<std::uint32_t>(payload.size());
  std::string frame;
  frame.push_back(static_cast<char>(length >> 24));
  frame.push_back(static_cast<char>((length >> 16) & 0xFF));
  frame.push_back(static_cast<char>((length >> 8) & 0xFF));
  frame.push_back(static_cast<char>(length & 0xFF));
  frame.append(payload);
  return frame;
}

// ---------------------------------------------------------------------------
// Host-side peer router (shared by the wss and IPC host rows)
// ---------------------------------------------------------------------------

namespace detail {

// Routes bounded JSON-RPC documents into AhpHostCore and renders the core's
// PeerMessage sink stream as ahp.message notifications. Transport-specific
// code supplies the per-peer send callback and the connection origin.
class AhpHostPeerRouter {
public:
  using Sender = std::function<void(const nlohmann::json &)>;

  AhpHostPeerRouter(AhpHostCore &core, AhpGrantIssuer grant_issuer,
                    std::string origin, std::string transport_label)
      : core_(core), grant_issuer_(std::move(grant_issuer)),
        origin_(std::move(origin)),
        transport_label_(std::move(transport_label)) {
    core_.set_peer_sink(
        [this](const std::string &client_id, nlohmann::json message) {
          const auto link = by_client_.find(client_id);
          if (link == by_client_.end())
            return;
          const auto sender = senders_.find(link->second);
          if (sender == senders_.end())
            return;
          sender->second({{"jsonrpc", "2.0"},
                          {"method", std::string(kAhpRpcMessage)},
                          {"params", std::move(message)}});
        });
  }

  void attach(const std::string &peer_key, Sender sender,
              std::optional<control::ClientIdentity> verified_identity,
              std::string peer_origin) {
    Link link;
    link.verified_identity = std::move(verified_identity);
    link.peer_origin = std::move(peer_origin);
    links_.emplace(peer_key, std::move(link));
    senders_.emplace(peer_key, std::move(sender));
  }

  // Stream loss: an initialized peer enters the core's reconnect grace.
  void detach(const std::string &peer_key, std::int64_t now_ms,
              const std::string &reason) {
    const auto link = links_.find(peer_key);
    if (link != links_.end() && link->second.initialized) {
      core_.peer_transport_lost(link->second.client_id, now_ms,
                                "transport-" + peer_key, reason);
      by_client_.erase(link->second.client_id);
    }
    if (link != links_.end())
      links_.erase(link);
    senders_.erase(peer_key);
  }

  void detach_all(std::int64_t now_ms, const std::string &reason) {
    while (!links_.empty())
      detach(links_.begin()->first, now_ms, reason);
  }

  std::optional<std::string> client_id_of(const std::string &peer_key) const {
    const auto link = links_.find(peer_key);
    if (link == links_.end() || !link->second.initialized)
      return std::nullopt;
    return link->second.client_id;
  }

  std::optional<nlohmann::json> handle(const std::string &peer_key,
                                       const nlohmann::json &document,
                                       std::int64_t now_ms) {
    if (!document.is_object()) {
      return rpc_error(nullptr, kInvalidRequest, "invalid-request");
    }
    if (document.value("jsonrpc", "") != "2.0" ||
        !document.contains("method") || !document["method"].is_string()) {
      return rpc_error(document.value("id", nlohmann::json(nullptr)),
                       kInvalidRequest, "invalid-request");
    }
    const std::string method = document["method"].get<std::string>();
    const nlohmann::json id = document.value("id", nlohmann::json(nullptr));
    const bool notification = !document.contains("id");
    const nlohmann::json params = document.contains("params")
                                      ? document["params"]
                                      : nlohmann::json::object();
    if (!params.is_object())
      return rpc_error(id, kInvalidParams, "invalid-params");

    if (method == kAhpRpcGoodbye) {
      handle_goodbye(peer_key);
      return std::nullopt;
    }
    if (notification)
      return std::nullopt; // unknown notifications are bounded drops
    try {
      if (method == kAhpRpcInitialize)
        return handle_initialize(peer_key, id, params, now_ms);
      if (method == kAhpRpcSubscribe)
        return handle_subscribe(peer_key, id, params);
      if (method == kAhpRpcUnsubscribe)
        return handle_unsubscribe(peer_key, id, params);
      if (method == kAhpRpcAction)
        return handle_action(peer_key, id, params);
      return rpc_error(id, kMethodNotFound, "method-not-found");
    } catch (const AhpError &failure) {
      return rpc_error(id, kInvalidParams, failure.what());
    } catch (const control::AdapterHostError &failure) {
      return rpc_error(id, kServerError, failure.what());
    } catch (const avui::Error &failure) {
      // Re-rooted domain errors (SessionError, ControlEnvelopeError, ...)
      // were std::invalid_argument before the avui::Error re-rooting
      // and answered kInvalidParams; keep that reply contract.
      return rpc_error(id, kInvalidParams, failure.what());
    } catch (const std::invalid_argument &failure) {
      return rpc_error(id, kInvalidParams, failure.what());
    }
  }

private:
  struct Link {
    std::optional<control::ClientIdentity> verified_identity;
    std::optional<control::ClientIdentity> session_identity;
    std::string peer_origin;
    std::string client_id;
    bool initialized = false;
  };

  Link &require_link(const std::string &peer_key) {
    const auto found = links_.find(peer_key);
    if (found == links_.end())
      throw AhpTransportError("unknown transport peer");
    return found->second;
  }

  Link &require_initialized(const std::string &peer_key) {
    Link &link = require_link(peer_key);
    if (!link.initialized)
      throw AhpError("initialize must be the first request");
    return link;
  }

  void handle_goodbye(const std::string &peer_key) {
    auto found = links_.find(peer_key);
    if (found == links_.end() || !found->second.initialized)
      return;
    const std::string client_id = found->second.client_id;
    by_client_.erase(client_id);
    found->second.initialized = false;
    core_.disconnect_peer(client_id, "transport-" + peer_key, "peer goodbye");
  }

  nlohmann::json handle_initialize(const std::string &peer_key,
                                   const nlohmann::json &id,
                                   const nlohmann::json &params,
                                   std::int64_t now_ms) {
    Link &link = require_link(peer_key);
    if (link.initialized)
      return rpc_error(id, kInvalidRequest, "already initialized");
    const std::string client_id = params.value("clientId", "");
    const auto supported = params.find("supported");
    if (client_id.empty() || supported == params.end() ||
        !supported->is_object())
      return rpc_error(id, kInvalidParams, "invalid-params");
    const VersionRange range = VersionRange::parse(
        supported->value("minimum", ""), supported->value("maximum", ""));

    // Reconnect inside grace rides the ordered reconnect path for the same
    // C1 session; a fresh peer negotiates a new session.
    bool in_grace = false;
    for (const AhpPeerView &view : core_.peers()) {
      if (view.client_id == client_id && view.in_grace) {
        in_grace = true;
        break;
      }
    }

    const std::string trace_id = "transport-" + peer_key;
    AhpNegotiationResult result;
    if (in_grace) {
      result = core_.reconnect_peer(client_id, range, now_ms, trace_id);
    } else {
      control::ClientIdentity identity =
          link.verified_identity.has_value()
              ? *link.verified_identity
              : client_identity_from(params, transport_label_,
                                     origin_ + " " + link.peer_origin);
      identity.transport = transport_label_;
      if (identity.origin.empty())
        identity.origin = origin_ + " " + link.peer_origin;
      identity.validate();
      link.session_identity = identity;
      result = core_.connect_peer(AhpPeerHello{identity, client_id, range},
                                  trace_id);
    }
    if (!result.accepted) {
      nlohmann::json error = nlohmann::json::object();
      if (result.error.has_value())
        error = {{"code", result.error->code},
                 {"message", result.error->message},
                 {"retryable", result.error->retryable}};
      return rpc_result(id, {{"accepted", false}, {"error", error}});
    }
    if (!in_grace) {
      std::vector<control::CapabilityGrant> grants;
      if (grant_issuer_)
        grants = grant_issuer_(
            link.session_identity.value_or(control::ClientIdentity{}),
            client_id);
      core_.activate_peer(client_id, std::move(grants), trace_id);
    }
    link.client_id = client_id;
    link.initialized = true;
    by_client_[client_id] = peer_key;
    nlohmann::json channels = nlohmann::json::array();
    for (const AhpChannelDeclaration &channel : result.channels)
      channels.push_back(channel.to_json());
    return rpc_result(
        id, {{"accepted", true},
             {"negotiatedVersion", result.negotiated_version.has_value()
                                       ? result.negotiated_version->to_string()
                                       : ""},
             {"sessionId", result.session_id},
             {"channels", std::move(channels)}});
  }

  nlohmann::json handle_subscribe(const std::string &peer_key,
                                  const nlohmann::json &id,
                                  const nlohmann::json &params) {
    Link &link = require_initialized(peer_key);
    const std::string channel = params.value("channel", "");
    const auto last_accepted = json_uint(params, "lastAccepted");
    if (channel.empty() || !last_accepted.has_value())
      return rpc_error(id, kInvalidParams, "invalid-params");
    const ChannelCatchUp catch_up =
        core_.subscribe_peer(link.client_id, channel, *last_accepted);
    return rpc_result(id, {{"catchUp", catch_up.to_json()}});
  }

  nlohmann::json handle_unsubscribe(const std::string &peer_key,
                                    const nlohmann::json &id,
                                    const nlohmann::json &params) {
    Link &link = require_initialized(peer_key);
    const std::string channel = params.value("channel", "");
    if (channel.empty())
      return rpc_error(id, kInvalidParams, "invalid-params");
    core_.unsubscribe_peer(link.client_id, channel);
    return rpc_result(id, nlohmann::json::object());
  }

  nlohmann::json handle_action(const std::string &peer_key,
                               const nlohmann::json &id,
                               const nlohmann::json &params) {
    Link &link = require_initialized(peer_key);
    const std::string channel = params.value("channel", "");
    const std::string kind = params.value("kind", "");
    const auto ordinal = json_uint(params, "ordinal");
    const auto base_sequence = json_uint(params, "baseSequence");
    const auto payload = params.find("payload");
    if (channel.empty() || kind.empty() || !ordinal.has_value() ||
        !base_sequence.has_value() || payload == params.end() ||
        !payload->is_object())
      return rpc_error(id, kInvalidParams, "invalid-params");
    const std::string trace_id = params.value("traceId", "");
    const AhpHostCore::SubmitOutcome outcome = core_.submit_peer_action(
        link.client_id, channel, kind, *payload, *ordinal, *base_sequence,
        trace_id.empty() ? "transport-" + peer_key : trace_id);
    nlohmann::json result = {{"accepted", outcome.accepted},
                             {"duplicate", outcome.duplicate},
                             {"sequence", outcome.sequence}};
    if (!outcome.accepted && !outcome.duplicate)
      result["error"] = {{"code", outcome.error.code},
                         {"message", outcome.error.message},
                         {"retryable", outcome.error.retryable}};
    return rpc_result(id, std::move(result));
  }

  AhpHostCore &core_;
  AhpGrantIssuer grant_issuer_;
  std::string origin_;
  std::string transport_label_;
  std::map<std::string, Link> links_;
  std::map<std::string, Sender> senders_;
  std::map<std::string, std::string> by_client_;
};

} // namespace detail

// ---------------------------------------------------------------------------
// wss host row
// ---------------------------------------------------------------------------

nlohmann::json AhpConnectionView::to_json() const {
  return {{"peer_key", peer_key}, {"client_id", client_id},
          {"state", state},       {"transport", transport},
          {"origin", origin},     {"identity", identity_name}};
}

struct AhpWssHostTransport::Connection {
  std::string peer_key;
  std::shared_ptr<AhpByteStream> stream;
  std::optional<control::ClientIdentity> identity;
  std::string input_buffer;
  std::string output_buffer;
  bool upgraded = false;
  bool closing = false;
  std::int64_t last_activity_ms = 0;
  std::int64_t window_start_ms = 0;
  std::uint32_t requests_in_window = 0;
  std::unique_ptr<AhpWsCodec> codec;
};

AhpWssHostTransport::AhpWssHostTransport(
    AhpHostCore &core, std::shared_ptr<AhpStreamListener> listener,
    std::shared_ptr<AhpTlsTerminator> tls,
    std::shared_ptr<AhpCredentialVerifier> authenticator, std::string origin,
    AhpGrantIssuer grant_issuer, AhpTransportLimits limits)
    : core_(core), listener_(std::move(listener)), tls_(std::move(tls)),
      authenticator_(std::move(authenticator)), origin_(std::move(origin)),
      limits_(limits) {
  limits_.validate();
  if (origin_.empty())
    throw AhpTransportError("AHP wss origin label is required");
  if (!listener_)
    throw AhpTransportError("AHP wss transport requires a listener");
  if (!tls_)
    throw AhpTransportError("AHP remote rows require TLS (AVUI-CTL-020)");
  if (!authenticator_)
    throw AhpTransportError(
        "AHP remote rows require credential verification (AVUI-CTL-020)");
  router_ = std::make_unique<detail::AhpHostPeerRouter>(
      core_, std::move(grant_issuer), origin_, "wss");
}

AhpWssHostTransport::~AhpWssHostTransport() { close(); }

void AhpWssHostTransport::accept_pending(std::int64_t now_ms) {
  while (connections_.size() < limits_.max_connections) {
    std::shared_ptr<AhpByteStream> accepted = listener_->accept();
    if (!accepted)
      break;
    std::shared_ptr<AhpByteStream> secured =
        tls_->wrap_server(std::move(accepted));
    if (!secured || !secured->tls_secured()) {
      if (secured)
        secured->close();
      continue;
    }
    auto connection = std::make_unique<Connection>();
    connection->peer_key = "wss-" + std::to_string(++next_connection_);
    connection->stream = std::move(secured);
    connection->last_activity_ms = now_ms;
    connection->window_start_ms = now_ms;
    connections_.push_back(std::move(connection));
  }
}

void AhpWssHostTransport::service(Connection &connection, std::int64_t now_ms) {
  if (now_ms - connection.window_start_ms >= limits_.request_window_ms) {
    connection.window_start_ms = now_ms;
    connection.requests_in_window = 0;
  }
  if (!connection.upgraded) {
    const std::size_t head_end = connection.input_buffer.find("\r\n\r\n");
    if (head_end == std::string_view::npos) {
      if (connection.input_buffer.size() > limits_.max_header_bytes)
        throw AhpTransportError("headers-too-large");
      return;
    }
    const UpgradeHead head = parse_upgrade_head(
        std::string_view(connection.input_buffer).substr(0, head_end + 2),
        limits_.max_header_bytes);
    connection.input_buffer.erase(0, head_end + 4);
    const auto key = head.headers.find("sec-websocket-key");
    const auto upgrade = head.headers.find("upgrade");
    if (key == head.headers.end() || upgrade == head.headers.end() ||
        fold_ascii(upgrade->second) != "websocket") {
      connection.output_buffer += http_error_response(400, "Bad Request");
      connection.closing = true;
      return;
    }
    // Authentication before negotiation (AVUI-CTL-020).
    auto identity = authenticator_->verify(
        head.headers, connection.stream->peer_description());
    if (!identity.has_value()) {
      connection.output_buffer += http_error_response(401, "Unauthorized");
      connection.closing = true;
      return;
    }
    identity->transport = "wss";
    identity->origin = origin_ + " " + connection.stream->peer_description();
    identity->validate();
    connection.identity = std::move(*identity);
    connection.output_buffer +=
        "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\nSec-WebSocket-Accept: " +
        ahp_websocket_accept_key(key->second) + "\r\n\r\n";
    connection.upgraded = true;
    connection.codec = std::make_unique<AhpWsCodec>(
        AhpWsRole::Server, limits_.max_frame_bytes, limits_.max_message_bytes);
    const std::string peer_key = connection.peer_key;
    router_->attach(
        peer_key,
        [this, peer_key](const nlohmann::json &message) {
          if (closed_)
            return;
          for (const auto &candidate : connections_) {
            if (candidate->peer_key == peer_key && candidate->codec) {
              candidate->output_buffer +=
                  candidate->codec->encode_text(message.dump());
              return;
            }
          }
        },
        connection.identity, connection.stream->peer_description());
  }
  if (!connection.upgraded)
    return;
  const auto events = connection.codec->feed(connection.input_buffer);
  connection.input_buffer.clear();
  for (const auto &event : events) {
    switch (event.kind) {
    case AhpWsEventKind::Message: {
      if (++connection.requests_in_window > limits_.max_requests_per_window) {
        connection.output_buffer +=
            connection.codec->encode_close(1008, "rate limit exceeded");
        connection.closing = true;
        return;
      }
      nlohmann::json document;
      try {
        document = nlohmann::json::parse(event.payload);
      } catch (const nlohmann::json::exception &) {
        connection.output_buffer += connection.codec->encode_text(
            rpc_error(nullptr, kInvalidRequest, "invalid-request").dump());
        continue;
      }
      const auto response =
          router_->handle(connection.peer_key, document, now_ms);
      if (response.has_value())
        connection.output_buffer +=
            connection.codec->encode_text(response->dump());
      break;
    }
    case AhpWsEventKind::Ping:
      connection.output_buffer += connection.codec->encode_pong(event.payload);
      break;
    case AhpWsEventKind::Pong:
      break;
    case AhpWsEventKind::Close:
      connection.output_buffer +=
          connection.codec->encode_close(event.close_code, "");
      connection.closing = true;
      return;
    }
  }
}

void AhpWssHostTransport::drop_connection(std::size_t index,
                                          std::int64_t now_ms,
                                          const std::string &reason) {
  auto connection = std::move(connections_[index]);
  connections_.erase(connections_.begin() + static_cast<long>(index));
  router_->detach(connection->peer_key, now_ms, reason);
  connection->stream->close();
}

void AhpWssHostTransport::poll(std::int64_t now_ms) {
  if (closed_)
    return;
  core_.sweep_grace(now_ms);
  accept_pending(now_ms);
  for (std::size_t index = 0; index < connections_.size();) {
    Connection &connection = *connections_[index];
    bool drop = false;
    std::string reason = "connection closed";
    try {
      if (connection.output_buffer.size() <= limits_.max_pending_output_bytes) {
        std::array<char, 4096> chunk{};
        for (;;) {
          const std::size_t count =
              connection.stream->read(chunk.data(), chunk.size());
          if (count == 0)
            break;
          connection.last_activity_ms = now_ms;
          connection.input_buffer.append(chunk.data(), count);
        }
      }
      if (connection.input_buffer.size() > limits_.max_message_bytes) {
        reason = "message exceeds the message ceiling";
        drop = true;
      } else {
        service(connection, now_ms);
        if (!connection.output_buffer.empty()) {
          connection.stream->write(connection.output_buffer);
          connection.output_buffer.clear();
        }
      }
    } catch (const AhpWsError &failure) {
      try {
        connection.stream->write(connection.codec->encode_close(
            failure.close_code(), failure.what()));
      } catch (...) {
      }
      reason = failure.what();
      drop = true;
    } catch (const AhpTransportError &failure) {
      reason = failure.what();
      drop = true;
    }
    if (!drop && connection.stream->at_eof()) {
      reason = "transport eof";
      drop = true;
    }
    if (!drop &&
        now_ms - connection.last_activity_ms > limits_.idle_timeout_ms) {
      reason = "idle timeout";
      drop = true;
    }
    if (!drop && connection.closing)
      drop = true;
    if (drop)
      drop_connection(index, now_ms, reason);
    else
      ++index;
  }
}

void AhpWssHostTransport::close() {
  if (closed_)
    return;
  closed_ = true;
  for (std::size_t index = connections_.size(); index > 0; --index) {
    auto &connection = connections_[index - 1];
    const auto client_id = router_->client_id_of(connection->peer_key);
    if (client_id.has_value()) {
      router_->detach(connection->peer_key, 0, "transport closing");
      core_.disconnect_peer(*client_id, "transport-close", "transport closed");
    }
    connection->stream->close();
  }
  connections_.clear();
  core_.set_peer_sink({});
  listener_->close();
}

std::vector<AhpConnectionView> AhpWssHostTransport::connections() const {
  std::vector<AhpConnectionView> views;
  views.reserve(connections_.size());
  for (const auto &connection : connections_) {
    AhpConnectionView view;
    view.peer_key = connection->peer_key;
    view.state =
        connection->identity.has_value() ? "connected" : "authenticating";
    if (connection->identity.has_value())
      view.identity_name = connection->identity->name;
    const auto client_id = router_->client_id_of(connection->peer_key);
    if (client_id.has_value())
      view.client_id = *client_id;
    else if (view.state == "connected")
      view.state = "negotiating";
    view.transport = "wss";
    view.origin = origin_ + " " + connection->stream->peer_description();
    views.push_back(std::move(view));
  }
  return views;
}

std::size_t AhpWssHostTransport::connection_count() const {
  return connections_.size();
}

// ---------------------------------------------------------------------------
// IPC host row
// ---------------------------------------------------------------------------

struct AhpIpcHostTransport::Connection {
  std::string peer_key;
  std::shared_ptr<AhpByteStream> stream;
  std::string output_buffer;
  bool closing = false;
  std::int64_t last_activity_ms = 0;
  std::int64_t window_start_ms = 0;
  std::uint32_t requests_in_window = 0;
  std::unique_ptr<AhpIpcFraming> framing;
};

AhpIpcHostTransport::AhpIpcHostTransport(
    AhpHostCore &core, std::shared_ptr<AhpStreamListener> listener,
    std::shared_ptr<AhpPeerCredentialCheck> peer_check, std::string origin,
    AhpGrantIssuer grant_issuer, AhpTransportLimits limits)
    : core_(core), listener_(std::move(listener)),
      peer_check_(std::move(peer_check)), origin_(std::move(origin)),
      limits_(limits) {
  limits_.validate();
  if (origin_.empty())
    throw AhpTransportError("AHP IPC origin label is required");
  if (!listener_)
    throw AhpTransportError("AHP IPC transport requires a listener");
  if (!peer_check_)
    throw AhpTransportError(
        "AHP local rows require a same-user peer credential check");
  router_ = std::make_unique<detail::AhpHostPeerRouter>(
      core_, std::move(grant_issuer), origin_, "ipc");
}

AhpIpcHostTransport::~AhpIpcHostTransport() { close(); }

void AhpIpcHostTransport::accept_pending(std::int64_t now_ms) {
  while (connections_.size() < limits_.max_connections) {
    std::shared_ptr<AhpByteStream> accepted = listener_->accept();
    if (!accepted)
      break;
    // Same-user peer credential check before any byte is read (Table 11.9).
    if (!peer_check_->same_user(*accepted)) {
      accepted->close();
      continue;
    }
    auto connection = std::make_unique<Connection>();
    connection->peer_key = "ipc-" + std::to_string(++next_connection_);
    connection->framing =
        std::make_unique<AhpIpcFraming>(limits_.max_message_bytes);
    connection->last_activity_ms = now_ms;
    connection->window_start_ms = now_ms;
    const std::string peer_key = connection->peer_key;
    const std::string origin = origin_ + " " + accepted->peer_description();
    connection->stream = std::move(accepted);
    router_->attach(
        peer_key,
        [this, peer_key](const nlohmann::json &message) {
          if (closed_)
            return;
          for (const auto &candidate : connections_) {
            if (candidate->peer_key == peer_key && candidate->framing) {
              candidate->output_buffer +=
                  candidate->framing->encode(message.dump());
              return;
            }
          }
        },
        std::nullopt, origin);
    connections_.push_back(std::move(connection));
  }
}

void AhpIpcHostTransport::service(Connection &connection, std::int64_t now_ms) {
  if (now_ms - connection.window_start_ms >= limits_.request_window_ms) {
    connection.window_start_ms = now_ms;
    connection.requests_in_window = 0;
  }
  std::array<char, 4096> chunk{};
  for (;;) {
    const std::size_t count =
        connection.stream->read(chunk.data(), chunk.size());
    if (count == 0)
      break;
    connection.last_activity_ms = now_ms;
    const std::vector<std::string> messages =
        connection.framing->feed(std::string_view(chunk.data(), count));
    for (const std::string &payload : messages) {
      if (++connection.requests_in_window > limits_.max_requests_per_window) {
        connection.closing = true;
        return;
      }
      nlohmann::json document;
      try {
        document = nlohmann::json::parse(payload);
      } catch (const nlohmann::json::exception &) {
        connection.output_buffer += connection.framing->encode(
            rpc_error(nullptr, kInvalidRequest, "invalid-request").dump());
        continue;
      }
      const auto response =
          router_->handle(connection.peer_key, document, now_ms);
      if (response.has_value())
        connection.output_buffer +=
            connection.framing->encode(response->dump());
    }
  }
  if (!connection.output_buffer.empty() &&
      connection.output_buffer.size() <= limits_.max_pending_output_bytes) {
    connection.stream->write(connection.output_buffer);
    connection.output_buffer.clear();
  }
}

void AhpIpcHostTransport::drop_connection(std::size_t index,
                                          std::int64_t now_ms,
                                          const std::string &reason) {
  auto connection = std::move(connections_[index]);
  connections_.erase(connections_.begin() + static_cast<long>(index));
  router_->detach(connection->peer_key, now_ms, reason);
  connection->stream->close();
}

void AhpIpcHostTransport::poll(std::int64_t now_ms) {
  if (closed_)
    return;
  core_.sweep_grace(now_ms);
  accept_pending(now_ms);
  for (std::size_t index = 0; index < connections_.size();) {
    Connection &connection = *connections_[index];
    bool drop = false;
    std::string reason = "connection closed";
    try {
      service(connection, now_ms);
    } catch (const AhpTransportError &failure) {
      reason = failure.what();
      drop = true;
    }
    if (!drop && connection.stream->at_eof()) {
      reason = "transport eof";
      drop = true;
    }
    if (!drop &&
        now_ms - connection.last_activity_ms > limits_.idle_timeout_ms) {
      reason = "idle timeout";
      drop = true;
    }
    if (!drop && connection.closing)
      drop = true;
    if (drop)
      drop_connection(index, now_ms, reason);
    else
      ++index;
  }
}

void AhpIpcHostTransport::close() {
  if (closed_)
    return;
  closed_ = true;
  for (std::size_t index = connections_.size(); index > 0; --index) {
    auto &connection = connections_[index - 1];
    const auto client_id = router_->client_id_of(connection->peer_key);
    if (client_id.has_value()) {
      router_->detach(connection->peer_key, 0, "transport closing");
      core_.disconnect_peer(*client_id, "transport-close", "transport closed");
    }
    connection->stream->close();
  }
  connections_.clear();
  core_.set_peer_sink({});
  listener_->close();
}

std::vector<AhpConnectionView> AhpIpcHostTransport::connections() const {
  std::vector<AhpConnectionView> views;
  views.reserve(connections_.size());
  for (const auto &connection : connections_) {
    AhpConnectionView view;
    view.peer_key = connection->peer_key;
    const auto client_id = router_->client_id_of(connection->peer_key);
    view.state = client_id.has_value() ? "connected" : "negotiating";
    if (client_id.has_value())
      view.client_id = *client_id;
    view.transport = "ipc";
    view.origin = origin_ + " " + connection->stream->peer_description();
    views.push_back(std::move(view));
  }
  return views;
}

std::size_t AhpIpcHostTransport::connection_count() const {
  return connections_.size();
}

// ---------------------------------------------------------------------------
// Client wire (shared JSON-RPC driver for the wss and IPC client rows)
// ---------------------------------------------------------------------------

AhpClientWire::AhpClientWire(AhpClientCore &core,
                             control::ClientIdentity host_identity,
                             std::vector<control::CapabilityGrant> grants,
                             std::function<void(const nlohmann::json &)> send)
    : core_(core), host_identity_(std::move(host_identity)),
      grants_(std::move(grants)), send_(std::move(send)) {
  host_identity_.validate();
  if (!send_)
    throw AhpTransportError("AHP client wire requires a send callback");
}

nlohmann::json AhpClientWire::request(std::string_view method,
                                      nlohmann::json params) {
  ++next_request_;
  return {{"jsonrpc", "2.0"},
          {"id", next_request_},
          {"method", std::string(method)},
          {"params", std::move(params)}};
}

void AhpClientWire::begin_open(std::string trace_id) {
  if (open_started_)
    throw AhpTransportError("AHP client open already started");
  open_started_ = true;
  nlohmann::json last_accepted = nlohmann::json::object();
  for (const auto &[uri, sequence] : core_.last_accepted_sequences())
    last_accepted[uri] = sequence;
  control::ClientIdentity own;
  own.name = "avui-ahp-client";
  own.version = "1.0";
  own.transport = host_identity_.transport;
  own.origin = "same-user";
  const nlohmann::json document =
      request(kAhpRpcInitialize,
              {{"client", {{"name", own.name}, {"version", own.version}}},
               {"clientId", core_.own_client_id()},
               {"supported",
                {{"minimum", std::string(kAhpProtocolVersion)},
                 {"maximum", std::string(kAhpProtocolVersion)}}},
               {"lastAccepted", std::move(last_accepted)},
               {"traceId", std::move(trace_id)}});
  open_id_ = next_request_;
  send_(document);
}

void AhpClientWire::handle(const nlohmann::json &document,
                           std::string trace_id) {
  if (!document.is_object())
    return;
  const auto id = document.find("id");
  if (id != document.end() && open_id_.has_value() &&
      id->is_number_unsigned() && id->get<std::uint64_t>() == *open_id_ &&
      !open_result_.has_value()) {
    AhpClientOpenResult result;
    const auto error = document.find("error");
    if (error != document.end()) {
      result.accepted = false;
      result.error = control::StructuredControlError{};
      result.error->code = control::ControlErrorCode::ValidationFailed;
      result.error->message = error->value("message", "initialize failed");
      open_result_ = result;
      return;
    }
    const nlohmann::json &payload = document["result"];
    if (!payload.value("accepted", false)) {
      result.accepted = false;
      result.error = control::StructuredControlError{};
      result.error->code = control::ControlErrorCode::UnsupportedVersion;
      result.error->message = payload.value("error", nlohmann::json::object())
                                  .value("message", "negotiation failed");
      open_result_ = result;
      return;
    }
    AhpHostHello hello;
    if (const auto negotiated =
            SemanticVersion::parse(payload.value("negotiatedVersion", "")))
      hello.supported = VersionRange::pinned(*negotiated);
    for (const nlohmann::json &channel :
         payload.value("channels", nlohmann::json::array())) {
      AhpChannelDeclaration declaration;
      declaration.uri = channel.value("uri", "");
      declaration.stability_index =
          channel.value("stabilityIndex", std::uint32_t{0});
      declaration.degraded = channel.value("degraded", false);
      hello.channels.push_back(std::move(declaration));
    }
    open_result_ = core_.open_host_session(host_identity_, hello, grants_,
                                           std::move(trace_id));
    // Snapshot catch-up on join (§11.5.3): subscribe every attached channel
    // at its last-accepted head.
    if (open_result_->accepted) {
      for (const auto &[uri, head] : core_.last_accepted_sequences()) {
        send_(request(kAhpRpcSubscribe,
                      {{"channel", uri}, {"lastAccepted", head}}));
      }
    }
    return;
  }
  // Subscribe responses carry the channel catch-up document.
  const auto result = document.find("result");
  if (result != document.end() && result->is_object() &&
      result->contains("catchUp")) {
    ChannelCatchUp catch_up;
    try {
      catch_up = ChannelCatchUp::from_json(result->at("catchUp"));
    } catch (const AhpError &) {
      return;
    }
    std::vector<ChannelAction> resubmit;
    if (core_.apply_catch_up(catch_up, resubmit)) {
      for (const ChannelAction &action : resubmit) {
        send_(request(kAhpRpcAction, {{"channel", catch_up.snapshot.uri},
                                      {"kind", action.kind},
                                      {"payload", action.payload},
                                      {"ordinal", action.origin.ordinal},
                                      {"baseSequence", action.base_sequence},
                                      {"traceId", trace_id}}));
      }
    }
    return;
  }
  if (document.value("method", "") != kAhpRpcMessage)
    return;
  const nlohmann::json &params = document["params"];
  PeerMessage message;
  try {
    message = PeerMessage::from_json(params);
  } catch (const AhpError &) {
    return; // malformed peer document: bounded drop
  }
  if (message.type == PeerMessage::kAction && message.action.has_value()) {
    const auto applied =
        core_.apply_authoritative_action(message.channel, *message.action);
    if (applied == AhpClientCore::StreamResult::Gap) {
      // Ordered catch-up: resubscribe from the current head (§11.5.3).
      send_(request(kAhpRpcSubscribe,
                    {{"channel", message.channel},
                     {"lastAccepted", core_.channel_head(message.channel)}}));
    }
  } else if (message.type == PeerMessage::kRejected &&
             message.origin.has_value() && message.error.has_value()) {
    core_.apply_rejection(message.channel, *message.origin, *message.error,
                          message.trace_id.empty() ? trace_id
                                                   : message.trace_id);
  } else if (message.type == PeerMessage::kSnapshot &&
             message.snapshot.has_value()) {
    core_.apply_snapshot(*message.snapshot);
  } else if (message.type == PeerMessage::kCatchUp &&
             message.catch_up.has_value()) {
    std::vector<ChannelAction> resubmit;
    if (core_.apply_catch_up(*message.catch_up, resubmit)) {
      for (const ChannelAction &action : resubmit) {
        send_(request(kAhpRpcAction, {{"channel", message.channel},
                                      {"kind", action.kind},
                                      {"payload", action.payload},
                                      {"ordinal", action.origin.ordinal},
                                      {"baseSequence", action.base_sequence},
                                      {"traceId", trace_id}}));
      }
    }
  } else if (message.type == PeerMessage::kChannelDegraded) {
    if (std::find(degraded_channels_.begin(), degraded_channels_.end(),
                  message.channel) == degraded_channels_.end())
      degraded_channels_.push_back(message.channel);
  }
}

bool AhpClientWire::propose(std::string_view channel, std::string kind,
                            nlohmann::json payload, std::string trace_id) {
  const auto action =
      core_.propose_action(channel, std::move(kind), std::move(payload));
  if (!action.has_value())
    return false;
  send_(request(kAhpRpcAction, {{"channel", std::string(channel)},
                                {"kind", action->kind},
                                {"payload", action->payload},
                                {"ordinal", action->origin.ordinal},
                                {"baseSequence", action->base_sequence},
                                {"traceId", std::move(trace_id)}}));
  return true;
}

void AhpClientWire::send_goodbye(std::string trace_id) {
  send_({{"jsonrpc", "2.0"},
         {"method", std::string(kAhpRpcGoodbye)},
         {"params", {{"traceId", std::move(trace_id)}}}});
}

// ---------------------------------------------------------------------------
// wss client row
// ---------------------------------------------------------------------------

AhpWssClientTransport::AhpWssClientTransport(
    AhpClientCore &core, std::string endpoint_url,
    std::shared_ptr<AhpStreamConnector> connector,
    std::shared_ptr<AhpTlsTerminator> tls,
    std::shared_ptr<AhpClientCredentials> credentials,
    std::vector<control::CapabilityGrant> grants, AhpTransportLimits limits)
    : core_(core), endpoint_url_(std::move(endpoint_url)),
      connector_(std::move(connector)), tls_(std::move(tls)),
      credentials_(std::move(credentials)), limits_(limits) {
  limits_.validate();
  if (!connector_ || !tls_ || !credentials_)
    throw AhpTransportError(
        "AHP wss client requires connector, TLS, and credentials");
  static constexpr std::string_view kScheme = "wss://";
  if (endpoint_url_.compare(0, kScheme.size(), kScheme) != 0)
    throw AhpTransportError(
        "AHP remote endpoints require wss:// (TLS is mandatory)");
  const std::size_t authority_begin = kScheme.size();
  const std::size_t slash = endpoint_url_.find('/', authority_begin);
  const std::string authority = endpoint_url_.substr(
      authority_begin,
      slash == std::string::npos ? std::string::npos : slash - authority_begin);
  if (slash != std::string::npos)
    path_ = endpoint_url_.substr(slash);
  const std::size_t colon = authority.rfind(':');
  if (colon != std::string::npos) {
    host_ = authority.substr(0, colon);
    try {
      const unsigned long parsed = std::stoul(authority.substr(colon + 1));
      if (parsed == 0 || parsed > 65535)
        throw AhpTransportError("invalid AHP endpoint port");
      port_ = static_cast<std::uint16_t>(parsed);
    } catch (const std::invalid_argument &) {
      throw AhpTransportError("invalid AHP endpoint port");
    } catch (const std::out_of_range &) {
      throw AhpTransportError("invalid AHP endpoint port");
    }
  } else {
    host_ = authority;
  }
  if (host_.empty())
    throw AhpTransportError("AHP endpoint host is empty");
  origin_label_ = "wss://" + authority + path_;

  control::ClientIdentity host_identity;
  host_identity.name = host_;
  host_identity.version = "remote";
  host_identity.transport = "wss";
  host_identity.origin = origin_label_;
  wire_ = std::make_unique<AhpClientWire>(
      core_, std::move(host_identity), std::move(grants),
      [this](const nlohmann::json &document) { send_json(document); });
}

void AhpWssClientTransport::send_json(const nlohmann::json &document) {
  if (!stream_ || closed_)
    throw AhpTransportError("AHP wss client is not connected");
  stream_->write(codec_->encode_text(document.dump()));
}

void AhpWssClientTransport::begin_open(std::string trace_id) {
  if (stream_ != nullptr)
    throw AhpTransportError("AHP wss client open already started");
  std::shared_ptr<AhpByteStream> dialed = connector_->connect(host_, port_);
  if (!dialed)
    throw AhpTransportError("AHP wss connector refused the connection");
  stream_ = tls_->wrap_client(std::move(dialed), host_);
  if (!stream_ || !stream_->tls_secured()) {
    if (stream_)
      stream_->close();
    stream_.reset();
    throw AhpTransportError(
        "AHP wss client got a plaintext stream (TLS is mandatory)");
  }
  codec_ = std::make_unique<AhpWsCodec>(
      AhpWsRole::Client, limits_.max_frame_bytes, limits_.max_message_bytes);
  // RFC 6455 example key: deterministic, handshake only.
  handshake_key_ = "x3JJHMbDL1EzLkh9GBhXDw==";
  std::string request = "GET " + path_ + " HTTP/1.1\r\nHost: " + host_ +
                        "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " +
                        handshake_key_ + "\r\nAuthorization: " +
                        credentials_->authorization_header() + "\r\n\r\n";
  stream_->write(request);
  pending_trace_ = std::move(trace_id);
}

bool AhpWssClientTransport::poll() {
  if (!stream_ || closed_)
    return wire_ != nullptr && wire_->open_result().has_value();
  std::array<char, 4096> chunk{};
  for (;;) {
    const std::size_t count = stream_->read(chunk.data(), chunk.size());
    if (count == 0)
      break;
    input_buffer_.append(chunk.data(), count);
    if (input_buffer_.size() > limits_.max_message_bytes)
      throw AhpTransportError("inbound message exceeds the message ceiling");
  }
  if (!upgraded_) {
    const std::size_t head_end = input_buffer_.find("\r\n\r\n");
    if (head_end == std::string::npos)
      return false;
    const std::string_view head(input_buffer_.data(), head_end + 2);
    input_buffer_.erase(0, head_end + 4);
    const std::size_t line_end = head.find("\r\n");
    const std::string_view status_line = head.substr(0, line_end);
    if (status_line.find(" 401") != std::string_view::npos ||
        status_line.find(" 403") != std::string_view::npos) {
      close("authentication failed");
      throw AhpTransportError("authentication failed");
    }
    if (status_line.find(" 101") == std::string_view::npos) {
      close("upgrade refused");
      throw AhpTransportError("websocket upgrade refused");
    }
    const std::string expect =
        "sec-websocket-accept: " + ahp_websocket_accept_key(handshake_key_);
    if (fold_ascii(head).find(fold_ascii(expect)) == std::string_view::npos) {
      close("bad accept key");
      throw AhpTransportError("websocket accept key mismatch");
    }
    upgraded_ = true;
    wire_->begin_open(pending_trace_);
  }
  try {
    const auto events = codec_->feed(input_buffer_);
    input_buffer_.clear();
    for (const auto &event : events) {
      switch (event.kind) {
      case AhpWsEventKind::Message: {
        nlohmann::json document;
        try {
          document = nlohmann::json::parse(event.payload);
        } catch (const nlohmann::json::exception &) {
          continue; // malformed inbound doc: bounded drop
        }
        wire_->handle(document, pending_trace_);
        break;
      }
      case AhpWsEventKind::Ping:
        stream_->write(codec_->encode_pong(event.payload));
        break;
      case AhpWsEventKind::Pong:
        break;
      case AhpWsEventKind::Close:
        stream_->write(codec_->encode_close(event.close_code, ""));
        close("host closed");
        return wire_->open_result().has_value();
      }
    }
  } catch (const AhpWsError &failure) {
    try {
      stream_->write(codec_->encode_close(failure.close_code(), ""));
    } catch (...) {
    }
    close(failure.what());
    throw;
  }
  if (stream_ && stream_->at_eof())
    close("transport eof");
  return wire_->open_result().has_value();
}

const std::optional<AhpClientOpenResult> &
AhpWssClientTransport::open_result() const {
  return wire_->open_result();
}

bool AhpWssClientTransport::propose(std::string_view channel, std::string kind,
                                    nlohmann::json payload,
                                    std::string trace_id) {
  return wire_->propose(channel, std::move(kind), std::move(payload),
                        std::move(trace_id));
}

void AhpWssClientTransport::close(std::string reason) {
  if (closed_)
    return;
  if (stream_) {
    try {
      if (wire_ && wire_->open_result().has_value() &&
          wire_->open_result()->accepted)
        wire_->send_goodbye(reason);
    } catch (...) {
    }
    stream_->close();
  }
  closed_ = true;
  core_.stop();
}

// ---------------------------------------------------------------------------
// IPC client row
// ---------------------------------------------------------------------------

AhpIpcClientTransport::AhpIpcClientTransport(
    AhpClientCore &core, std::string endpoint,
    std::shared_ptr<AhpStreamConnector> connector,
    std::vector<control::CapabilityGrant> grants, AhpTransportLimits limits)
    : core_(core), endpoint_(std::move(endpoint)),
      origin_label_("same-user ipc " + endpoint_),
      connector_(std::move(connector)), limits_(limits) {
  limits_.validate();
  if (endpoint_.empty())
    throw AhpTransportError("AHP IPC endpoint is required");
  if (!connector_)
    throw AhpTransportError("AHP IPC client requires a connector");
  control::ClientIdentity host_identity;
  host_identity.name = endpoint_;
  host_identity.version = "local";
  host_identity.transport = "ipc";
  host_identity.origin = origin_label_;
  wire_ = std::make_unique<AhpClientWire>(
      core_, std::move(host_identity), std::move(grants),
      [this](const nlohmann::json &document) { send_json(document); });
}

void AhpIpcClientTransport::send_json(const nlohmann::json &document) {
  if (!stream_ || closed_)
    throw AhpTransportError("AHP IPC client is not connected");
  stream_->write(framing_->encode(document.dump()));
}

void AhpIpcClientTransport::begin_open(std::string trace_id) {
  if (stream_ != nullptr)
    throw AhpTransportError("AHP IPC client open already started");
  stream_ = connector_->connect_local(endpoint_);
  if (!stream_)
    throw AhpTransportError("AHP IPC connector refused the connection");
  framing_ = std::make_unique<AhpIpcFraming>(limits_.max_message_bytes);
  wire_->begin_open(std::move(trace_id));
}

bool AhpIpcClientTransport::poll() {
  if (!stream_ || closed_)
    return wire_ != nullptr && wire_->open_result().has_value();
  std::array<char, 4096> chunk{};
  for (;;) {
    const std::size_t count = stream_->read(chunk.data(), chunk.size());
    if (count == 0)
      break;
    try {
      const std::vector<std::string> messages =
          framing_->feed(std::string_view(chunk.data(), count));
      for (const std::string &payload : messages) {
        nlohmann::json document;
        try {
          document = nlohmann::json::parse(payload);
        } catch (const nlohmann::json::exception &) {
          continue;
        }
        wire_->handle(document, "ipc");
      }
    } catch (const AhpTransportError &) {
      close("ipc framing failure");
      throw;
    }
  }
  if (stream_ && stream_->at_eof())
    close("transport eof");
  return wire_->open_result().has_value();
}

const std::optional<AhpClientOpenResult> &
AhpIpcClientTransport::open_result() const {
  return wire_->open_result();
}

bool AhpIpcClientTransport::propose(std::string_view channel, std::string kind,
                                    nlohmann::json payload,
                                    std::string trace_id) {
  return wire_->propose(channel, std::move(kind), std::move(payload),
                        std::move(trace_id));
}

void AhpIpcClientTransport::close(std::string reason) {
  if (closed_)
    return;
  if (stream_) {
    try {
      if (wire_ && wire_->open_result().has_value() &&
          wire_->open_result()->accepted)
        wire_->send_goodbye(reason);
    } catch (...) {
    }
    stream_->close();
  }
  closed_ = true;
  core_.stop();
}

} // namespace avui::ahp

#include <avui/mcp/transport.hpp>

#include <algorithm>
#include <array>
#include <cctype>
#include <cstring>

#if defined(__unix__) || defined(__APPLE__)
#include <sys/stat.h>
#include <unistd.h>
#endif

#include <avui/mcp/server.hpp>

namespace avui::mcp {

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

bool http_token_char(char value) {
  if (std::isalnum(static_cast<unsigned char>(value)))
    return true;
  switch (value) {
  case '!':
  case '#':
  case '$':
  case '%':
  case '&':
  case '\'':
  case '*':
  case '+':
  case '-':
  case '.':
  case '^':
  case '_':
  case '`':
  case '|':
  case '~':
    return true;
  default:
    return false;
  }
}

} // namespace

// ---------------------------------------------------------------------------
// Bounds
// ---------------------------------------------------------------------------

void McpTransportLimits::validate() const {
  if (max_message_bytes == 0 || max_header_bytes == 0 || max_body_bytes == 0 ||
      max_frame_bytes == 0)
    throw McpTransportError("MCP transport byte ceilings must be positive");
  if (max_frame_bytes > max_message_bytes)
    throw McpTransportError("MCP frame ceiling exceeds the message ceiling");
  if (max_connections == 0)
    throw McpTransportError("MCP transport connection bound must be positive");
  if (max_requests_per_window == 0 || request_window_ms <= 0)
    throw McpTransportError("MCP transport rate window must be positive");
  if (idle_timeout_ms <= 0)
    throw McpTransportError("MCP transport idle timeout must be positive");
}

// ---------------------------------------------------------------------------
// WebSocket codec
// ---------------------------------------------------------------------------

WebSocketCodec::WebSocketCodec(WsRole role, std::size_t max_frame_bytes,
                               std::size_t max_message_bytes)
    : role_(role), max_frame_bytes_(max_frame_bytes),
      max_message_bytes_(max_message_bytes) {
  if (max_frame_bytes == 0 || max_message_bytes == 0 ||
      max_frame_bytes > max_message_bytes)
    throw McpTransportError("invalid WebSocket codec bounds");
}

std::vector<WsInboundEvent> WebSocketCodec::feed(std::string_view bytes) {
  buffer_.append(bytes);
  if (buffer_.size() > max_frame_bytes_ + 14)
    throw WebSocketError(1009, "websocket frame exceeds the frame ceiling");
  std::vector<WsInboundEvent> events;
  for (;;) {
    const std::size_t before = buffer_.size();
    if (before < 2)
      break;
    const bool fin = (buffer_[0] & 0x80) != 0;
    const std::uint8_t rsv = buffer_[0] & 0x70;
    const std::uint8_t opcode = buffer_[0] & 0x0F;
    const bool masked = (buffer_[1] & 0x80) != 0;
    const std::uint64_t length_tag = buffer_[1] & 0x7F;
    if (rsv != 0)
      throw WebSocketError(1002, "websocket frame sets reserved bits");
    if (masked != (role_ == WsRole::Server))
      throw WebSocketError(1002, role_ == WsRole::Server
                                     ? "client frame is not masked"
                                     : "server frame is masked");
    std::size_t header = 2;
    std::uint64_t payload_length = length_tag;
    if (length_tag == 126) {
      if (before < header + 2)
        break;
      payload_length = (static_cast<std::uint8_t>(buffer_[2]) << 8) |
                       static_cast<std::uint8_t>(buffer_[3]);
      header += 2;
    } else if (length_tag == 127) {
      if (before < header + 8)
        break;
      payload_length = 0;
      for (std::size_t index = 0; index < 8; ++index)
        payload_length = (payload_length << 8) |
                         static_cast<std::uint8_t>(buffer_[2 + index]);
      if (payload_length & (1ull << 63))
        throw WebSocketError(1002, "websocket 64-bit length sets high bit");
    }
    if (payload_length > max_frame_bytes_)
      throw WebSocketError(1009, "websocket frame exceeds the frame ceiling");
    if (masked)
      header += 4;
    if (before < header + payload_length)
      break; // partial frame: wait for more bytes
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
      throw WebSocketError(1002, "websocket control frame is fragmented");
    switch (opcode) {
    case 0x0: // continuation
      if (fragmented_.empty() && fragmented_opcode_ == 0)
        throw WebSocketError(1002, "websocket continuation without start");
      if (fragmented_.size() + payload.size() > max_message_bytes_)
        throw WebSocketError(1009,
                             "websocket message exceeds the message ceiling");
      fragmented_.append(payload);
      if (fin) {
        WsInboundEvent event;
        event.kind = WsEventKind::Message;
        event.payload = std::move(fragmented_);
        fragmented_.clear();
        fragmented_opcode_ = 0;
        events.push_back(std::move(event));
      }
      break;
    case 0x1: // text
    case 0x2: // binary
      if (fragmented_opcode_ != 0)
        throw WebSocketError(1002, "websocket message interleaves frames");
      if (!fin) {
        if (payload.size() > max_message_bytes_)
          throw WebSocketError(1009,
                               "websocket message exceeds the message ceiling");
        fragmented_ = std::move(payload);
        fragmented_opcode_ = opcode;
      } else {
        if (payload.size() > max_message_bytes_)
          throw WebSocketError(1009,
                               "websocket message exceeds the message ceiling");
        WsInboundEvent event;
        event.kind = WsEventKind::Message;
        event.payload = std::move(payload);
        events.push_back(std::move(event));
      }
      break;
    case 0x8: { // close
      WsInboundEvent event;
      event.kind = WsEventKind::Close;
      if (payload.size() == 1)
        throw WebSocketError(1002, "websocket close carries a lone byte");
      if (payload.size() >= 2) {
        event.close_code = (static_cast<std::uint8_t>(payload[0]) << 8) |
                           static_cast<std::uint8_t>(payload[1]);
        event.close_reason = payload.substr(2);
      }
      events.push_back(std::move(event));
      break;
    }
    case 0x9: { // ping: the transport answers with a pong echo
      WsInboundEvent event;
      event.kind = WsEventKind::Ping;
      event.payload = std::move(payload);
      events.push_back(std::move(event));
      break;
    }
    case 0xA: { // pong
      WsInboundEvent event;
      event.kind = WsEventKind::Pong;
      event.payload = std::move(payload);
      events.push_back(std::move(event));
      break;
    }
    default:
      throw WebSocketError(1002, "websocket opcode is reserved");
    }
  }
  return events;
}

std::string WebSocketCodec::encode_frame(std::uint8_t opcode, bool fin,
                                         std::string_view payload) const {
  std::string frame;
  frame.push_back(static_cast<char>((fin ? 0x80 : 0x00) | (opcode & 0x0F)));
  const bool mask = role_ == WsRole::Client;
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
    // Deterministic mask from a codec-local counter; deployments that need
    // unpredictable masks inject their own codec through the stream seam.
    static thread_local std::uint32_t counter = 0x9E3779B9u;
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

std::string WebSocketCodec::encode_text(std::string_view payload) const {
  return encode_frame(0x1, true, payload);
}

std::string WebSocketCodec::encode_ping(std::string_view payload) const {
  return encode_frame(0x9, true, payload);
}

std::string WebSocketCodec::encode_pong(std::string_view payload) const {
  return encode_frame(0xA, true, payload);
}

std::string WebSocketCodec::encode_close(std::uint16_t code,
                                         std::string_view reason) const {
  std::string payload;
  payload.push_back(static_cast<char>(code >> 8));
  payload.push_back(static_cast<char>(code & 0xFF));
  payload.append(reason.substr(0, 123));
  return encode_frame(0x8, true, payload);
}

std::string websocket_accept_key(std::string_view sec_websocket_key) {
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
// HTTP/1.1 request head
// ---------------------------------------------------------------------------

HttpRequestHead parse_http_request_head(std::string_view head,
                                        std::size_t max_header_bytes) {
  if (head.size() > max_header_bytes)
    throw McpTransportError("headers-too-large");
  const std::size_t line_end = head.find("\r\n");
  if (line_end == std::string_view::npos)
    throw McpTransportError("malformed-request");
  const std::string_view request_line = head.substr(0, line_end);
  const std::size_t first_space = request_line.find(' ');
  const std::size_t last_space = request_line.rfind(' ');
  if (first_space == std::string_view::npos || first_space == last_space)
    throw McpTransportError("malformed-request");
  HttpRequestHead parsed;
  parsed.method = std::string(request_line.substr(0, first_space));
  parsed.target = std::string(
      request_line.substr(first_space + 1, last_space - first_space - 1));
  const std::string_view version = request_line.substr(last_space + 1);
  if (parsed.method.empty() || parsed.target.empty() || version != "HTTP/1.1")
    throw McpTransportError("malformed-request");
  for (const char value : parsed.method) {
    if (!http_token_char(value))
      throw McpTransportError("malformed-request");
  }

  std::size_t offset = line_end + 2;
  while (offset < head.size()) {
    const std::size_t end = head.find("\r\n", offset);
    if (end == std::string_view::npos)
      throw McpTransportError("malformed-request");
    const std::string_view line = head.substr(offset, end - offset);
    offset = end + 2;
    if (line.empty())
      break;
    const std::size_t colon = line.find(':');
    if (colon == std::string_view::npos || colon == 0)
      throw McpTransportError("malformed-request");
    const std::string_view name = line.substr(0, colon);
    for (const char value : name) {
      if (!http_token_char(value))
        throw McpTransportError("malformed-request");
    }
    std::string_view value = line.substr(colon + 1);
    while (!value.empty() && (value.front() == ' ' || value.front() == '\t'))
      value.remove_prefix(1);
    while (!value.empty() && (value.back() == ' ' || value.back() == '\t'))
      value.remove_suffix(1);
    std::string folded = fold_ascii(name);
    if (folded == "content-length" && parsed.headers.count(folded) != 0)
      throw McpTransportError("malformed-request");
    parsed.headers[std::move(folded)] = std::string(value);
  }
  if (parsed.headers.count("transfer-encoding") != 0)
    throw McpTransportError("unsupported-encoding");
  return parsed;
}

std::size_t http_content_length(const HttpRequestHead &head) {
  const auto found = head.headers.find("content-length");
  if (found == head.headers.end())
    throw McpTransportError("malformed-request");
  const std::string &text = found->second;
  if (text.empty() ||
      !std::all_of(text.begin(), text.end(), [](unsigned char value) {
        return std::isdigit(value) != 0;
      }))
    throw McpTransportError("malformed-request");
  std::size_t value = 0;
  try {
    value = static_cast<std::size_t>(std::stoull(text));
  } catch (const std::exception &) {
    throw McpTransportError("malformed-request");
  }
  return value;
}

std::string encode_http_response(
    int status, std::string_view reason,
    const std::vector<std::pair<std::string, std::string>> &headers,
    std::string_view body) {
  std::string response =
      "HTTP/1.1 " + std::to_string(status) + " " + std::string(reason) + "\r\n";
  bool has_length = false;
  for (const auto &[name, value] : headers) {
    response += name + ": " + value + "\r\n";
    if (fold_ascii(name) == "content-length")
      has_length = true;
  }
  if (!has_length)
    response += "Content-Length: " + std::to_string(body.size()) + "\r\n";
  response += "\r\n";
  response.append(body);
  return response;
}

// ---------------------------------------------------------------------------
// Local row: stdio server transport
// ---------------------------------------------------------------------------

bool verify_spawned_server_binary(const std::filesystem::path &binary,
                                  const std::filesystem::path &allowed_prefix) {
  std::error_code error;
  const std::filesystem::path canonical_binary =
      std::filesystem::weakly_canonical(binary, error);
  if (error || canonical_binary.empty())
    return false;
  const std::filesystem::path canonical_prefix =
      std::filesystem::weakly_canonical(allowed_prefix, error);
  if (error || canonical_prefix.empty())
    return false;
  // The binary must live strictly under the allowed prefix.
  auto binary_it = canonical_binary.begin();
  auto prefix_it = canonical_prefix.begin();
  for (; prefix_it != canonical_prefix.end(); ++prefix_it, ++binary_it) {
    if (binary_it == canonical_binary.end() || *binary_it != *prefix_it)
      return false;
  }
  if (binary_it == canonical_binary.end())
    return false; // the prefix itself is not a spawned binary
#if defined(__unix__) || defined(__APPLE__)
  struct stat info{};
  if (::stat(canonical_binary.c_str(), &info) != 0)
    return false;
  if (!S_ISREG(info.st_mode))
    return false;
  if (info.st_uid != ::geteuid())
    return false;
  if ((info.st_mode & (S_IWGRP | S_IWOTH)) != 0)
    return false;
  return true;
#else
  // No same-user ownership model to verify against on this platform; the
  // capability profile declares the deviation instead of trusting silently.
  return false;
#endif
}

McpStdioServerTransport::McpStdioServerTransport(
    McpServerCore &core, control::ClientIdentity identity,
    std::shared_ptr<TransportByteStream> input,
    std::shared_ptr<TransportByteStream> output, McpTransportLimits limits)
    : core_(core), identity_(std::move(identity)), input_(std::move(input)),
      output_(std::move(output)), limits_(limits) {
  limits_.validate();
  if (!input_ || !output_)
    throw McpTransportError("stdio transport requires input and output");
  identity_.transport = "stdio";
  identity_.validate();
  peer_id_ = "stdio-" + identity_.name;
}

std::string McpStdioServerTransport::origin_label() const {
  return "same-user stdio child '" + identity_.name + "' (no socket)";
}

void McpStdioServerTransport::open() {
  if (closed_)
    throw McpTransportError("stdio transport is closed");
  if (opened_)
    return;
  core_.open_peer(peer_id_, identity_);
  opened_ = true;
}

bool McpStdioServerTransport::poll() {
  if (closed_)
    return false;
  std::array<char, 4096> chunk{};
  for (;;) {
    const std::size_t count = input_->read(chunk.data(), chunk.size());
    if (count == 0)
      break;
    pending_.append(chunk.data(), count);
    if (pending_.size() > limits_.max_message_bytes &&
        pending_.find('\n') == std::string::npos) {
      fail_oversized();
      return false;
    }
  }
  for (;;) {
    const std::size_t newline = pending_.find('\n');
    if (newline == std::string::npos)
      break;
    std::string_view line(pending_.data(), newline);
    if (!line.empty() && line.back() == '\r')
      line.remove_suffix(1);
    if (line.size() > limits_.max_message_bytes) {
      fail_oversized();
      return false;
    }
    if (!line.empty())
      dispatch_line(line);
    pending_.erase(0, newline + 1);
  }
  flush_ready();
  if (input_->at_eof()) {
    close("stdio eof");
    return false;
  }
  return true;
}

void McpStdioServerTransport::dispatch_line(std::string_view line) {
  const auto response = core_.handle_message(peer_id_, line);
  if (response.has_value()) {
    output_->write(response->dump());
    output_->write("\n");
  }
}

void McpStdioServerTransport::flush_ready() {
  for (const auto &[peer, message] : core_.take_ready()) {
    if (peer != peer_id_)
      continue;
    output_->write(message.dump());
    output_->write("\n");
  }
}

void McpStdioServerTransport::fail_oversized() {
  close("stdio message exceeds the message ceiling");
}

void McpStdioServerTransport::close(std::string reason) {
  if (closed_)
    return;
  closed_ = true;
  if (opened_)
    core_.close_peer(peer_id_, reason);
  input_->close();
  output_->close();
}

// ---------------------------------------------------------------------------
// Remote row: Streamable HTTP server
// ---------------------------------------------------------------------------

void McpHttpServerConfig::validate() const {
  if (path.empty() || path.front() != '/')
    throw McpTransportError("MCP HTTP path must be absolute");
  if (origin.empty())
    throw McpTransportError("MCP HTTP origin label is required");
  if (allow_websocket && websocket_profile_justification.empty())
    throw McpTransportError(
        "MCP WebSocket requires the selected profile's justification "
        "(AVUI-MCP-013)");
}

nlohmann::json McpConnectionView::to_json() const {
  return {
      {"peer_id", peer_id},        {"state", state},
      {"transport", transport},    {"origin", origin},
      {"identity", identity_name}, {"requests_in_window", requests_in_window}};
}

McpStreamableHttpServerTransport::McpStreamableHttpServerTransport(
    McpServerCore &core, std::shared_ptr<TransportListener> listener,
    std::shared_ptr<TlsTerminator> tls,
    std::shared_ptr<PeerCredentialVerifier> authenticator,
    McpHttpServerConfig config, McpTransportLimits limits)
    : core_(core), listener_(std::move(listener)), tls_(std::move(tls)),
      authenticator_(std::move(authenticator)), config_(std::move(config)),
      limits_(limits) {
  config_.validate();
  limits_.validate();
  if (!listener_)
    throw McpTransportError("MCP HTTP transport requires a listener");
  if (!tls_)
    throw McpTransportError("MCP remote rows require TLS (AVUI-CTL-020)");
  if (!authenticator_)
    throw McpTransportError(
        "MCP remote rows require credential verification (AVUI-CTL-020)");
}

std::vector<std::string>
McpStreamableHttpServerTransport::advertised_transports() const {
  std::vector<std::string> transports{"streamable-http"};
  if (config_.allow_websocket)
    transports.push_back("websocket (profile-justified: " +
                         config_.websocket_profile_justification + ")");
  return transports;
}

void McpStreamableHttpServerTransport::accept_pending(std::int64_t now_ms) {
  while (connections_.size() < limits_.max_connections) {
    std::shared_ptr<TransportByteStream> accepted = listener_->accept();
    if (!accepted)
      break;
    std::shared_ptr<TransportByteStream> secured =
        tls_->wrap_server(std::move(accepted));
    if (!secured || !secured->tls_secured()) {
      // Plaintext on a remote row: closed unread (AVUI-CTL-020).
      if (secured)
        secured->close();
      continue;
    }
    auto connection = std::make_unique<Connection>();
    connection->peer_id = "http-" + std::to_string(++next_connection_);
    connection->stream = std::move(secured);
    connection->last_activity_ms = now_ms;
    connection->window_start_ms = now_ms;
    connections_.push_back(std::move(connection));
  }
}

bool McpStreamableHttpServerTransport::check_rate(Connection &connection,
                                                  std::int64_t now_ms) {
  if (now_ms - connection.window_start_ms >= limits_.request_window_ms) {
    connection.window_start_ms = now_ms;
    connection.requests_in_window = 0;
  }
  ++connection.requests_in_window;
  return connection.requests_in_window <= limits_.max_requests_per_window;
}

void McpStreamableHttpServerTransport::enqueue(Connection &connection,
                                               std::string bytes) {
  connection.output_buffer.append(bytes);
}

void McpStreamableHttpServerTransport::flush_output(Connection &connection) {
  if (connection.output_buffer.empty())
    return;
  connection.stream->write(connection.output_buffer);
  connection.output_buffer.clear();
}

void McpStreamableHttpServerTransport::begin_close(Connection &connection) {
  connection.closing = true;
}

void McpStreamableHttpServerTransport::route_message(Connection &connection,
                                                     std::string_view payload) {
  const auto respond = [&](const nlohmann::json &message) {
    if (connection.websocket) {
      enqueue(connection, connection.codec->encode_text(message.dump()));
    } else {
      enqueue(connection, encode_http_response(
                              200, "OK", {{"Content-Type", "application/json"}},
                              message.dump()));
    }
  };
  const auto response = core_.handle_message(connection.peer_id, payload);
  if (response.has_value())
    respond(*response);
  else if (!connection.websocket)
    enqueue(connection, encode_http_response(202, "Accepted", {}, ""));
}

void McpStreamableHttpServerTransport::handle_post(Connection &connection,
                                                   const HttpRequestHead &head,
                                                   std::string_view body) {
  const auto type = head.headers.find("content-type");
  if (type == head.headers.end() ||
      type->second.find("application/json") != 0) {
    enqueue(connection,
            encode_http_response(415, "Unsupported Media Type", {}, ""));
    begin_close(connection);
    return;
  }
  route_message(connection, body);
}

void McpStreamableHttpServerTransport::handle_get_stream(
    Connection &connection, const HttpRequestHead &) {
  enqueue(connection,
          encode_http_response(200, "OK",
                               {{"Content-Type", "text/event-stream"},
                                {"Cache-Control", "no-cache"}},
                               ""));
  connection.sse = true;
}

void McpStreamableHttpServerTransport::handle_upgrade(
    Connection &connection, const HttpRequestHead &head) {
  if (!config_.allow_websocket) {
    enqueue(connection, encode_http_response(404, "Not Found", {}, ""));
    begin_close(connection);
    return;
  }
  const auto key = head.headers.find("sec-websocket-key");
  const auto upgrade = head.headers.find("upgrade");
  if (key == head.headers.end() || upgrade == head.headers.end() ||
      fold_ascii(upgrade->second) != "websocket") {
    enqueue(connection, encode_http_response(400, "Bad Request", {}, ""));
    begin_close(connection);
    return;
  }
  enqueue(connection,
          encode_http_response(
              101, "Switching Protocols",
              {{"Upgrade", "websocket"},
               {"Connection", "Upgrade"},
               {"Sec-WebSocket-Accept", websocket_accept_key(key->second)}},
              ""));
  connection.websocket = true;
  connection.transport = "websocket";
  connection.codec = std::make_unique<WebSocketCodec>(
      WsRole::Server, limits_.max_frame_bytes, limits_.max_message_bytes);
}

void McpStreamableHttpServerTransport::handle_request(
    Connection &connection, const HttpRequestHead &head, std::string_view body,
    std::int64_t now_ms) {
  if (!check_rate(connection, now_ms)) {
    enqueue(connection, encode_http_response(429, "Too Many Requests", {}, ""));
    begin_close(connection);
    return;
  }
  if (head.target != config_.path) {
    enqueue(connection, encode_http_response(404, "Not Found", {}, ""));
    begin_close(connection);
    return;
  }
  if (head.method == "POST") {
    handle_post(connection, head, body);
    return;
  }
  if (head.method == "GET") {
    const auto upgrade = head.headers.find("upgrade");
    if (upgrade != head.headers.end())
      handle_upgrade(connection, head);
    else
      handle_get_stream(connection, head);
    return;
  }
  enqueue(connection, encode_http_response(405, "Method Not Allowed",
                                           {{"Allow", "GET, POST"}}, ""));
  begin_close(connection);
}

void McpStreamableHttpServerTransport::service_http(Connection &connection,
                                                    std::int64_t now_ms) {
  // Drain every complete pipelined request in the buffer.
  while (!connection.closing && !connection.websocket) {
    const std::size_t head_end = connection.input_buffer.find("\r\n\r\n");
    if (head_end == std::string::npos) {
      if (connection.input_buffer.size() > limits_.max_header_bytes)
        throw McpTransportError("headers-too-large");
      return;
    }
    const HttpRequestHead head = parse_http_request_head(
        std::string_view(connection.input_buffer).substr(0, head_end + 2),
        limits_.max_header_bytes);
    std::size_t body_length = 0;
    if (head.method == "POST") {
      body_length = http_content_length(head);
      if (body_length > limits_.max_body_bytes)
        throw McpTransportError("body-too-large");
    }
    const std::size_t total = head_end + 4 + body_length;
    if (connection.input_buffer.size() < total)
      return; // partial body: wait for more bytes
    const std::string body =
        connection.input_buffer.substr(head_end + 4, body_length);
    connection.input_buffer.erase(0, total);

    // Authentication before negotiation: no MCP message is routed until the
    // credential service maps the request to a neutral identity.
    if (!connection.identity.has_value()) {
      auto identity = authenticator_->verify(
          head.headers, connection.stream->peer_description());
      if (!identity.has_value()) {
        enqueue(connection,
                encode_http_response(401, "Unauthorized",
                                     {{"WWW-Authenticate", "Bearer"}}, ""));
        begin_close(connection);
        return;
      }
      identity->transport = connection.transport;
      identity->origin =
          config_.origin + " " + connection.stream->peer_description();
      identity->validate();
      connection.identity = std::move(*identity);
      core_.open_peer(connection.peer_id, *connection.identity);
    }
    handle_request(connection, head, body, now_ms);
  }
}

void McpStreamableHttpServerTransport::service_websocket(Connection &connection,
                                                         std::int64_t now_ms) {
  const auto events = connection.codec->feed(connection.input_buffer);
  connection.input_buffer.clear();
  for (const auto &event : events) {
    switch (event.kind) {
    case WsEventKind::Message:
      if (!check_rate(connection, now_ms)) {
        enqueue(connection,
                connection.codec->encode_close(1008, "rate limit exceeded"));
        begin_close(connection);
        return;
      }
      route_message(connection, event.payload);
      break;
    case WsEventKind::Ping:
      enqueue(connection, connection.codec->encode_pong(event.payload));
      break;
    case WsEventKind::Pong:
      break;
    case WsEventKind::Close:
      enqueue(connection, connection.codec->encode_close(event.close_code, ""));
      begin_close(connection);
      break;
    }
  }
}

void McpStreamableHttpServerTransport::flush_ready() {
  for (const auto &[peer, message] : core_.take_ready()) {
    for (auto &connection : connections_) {
      if (connection->peer_id != peer)
        continue;
      const std::string encoded = message.dump();
      if (connection->websocket)
        enqueue(*connection, connection->codec->encode_text(encoded));
      else if (connection->sse)
        enqueue(*connection, "data: " + encoded + "\n\n");
    }
  }
}

void McpStreamableHttpServerTransport::drop_connection(
    std::size_t index, const std::string &reason) {
  auto connection = std::move(connections_[index]);
  connections_.erase(connections_.begin() + static_cast<long>(index));
  if (connection->identity.has_value())
    core_.close_peer(connection->peer_id, reason);
  connection->stream->close();
}

void McpStreamableHttpServerTransport::poll(std::int64_t now_ms) {
  if (closed_)
    return;
  accept_pending(now_ms);
  flush_ready();
  for (std::size_t index = 0; index < connections_.size();) {
    Connection &connection = *connections_[index];
    bool drop = false;
    std::string reason = "connection closed";
    try {
      // Backpressure: stop reading while the pending output is above the
      // high-water mark.
      if (connection.output_buffer.size() <= limits_.max_pending_output_bytes) {
        std::array<char, 4096> chunk{};
        while (connection.input_buffer.size() <= limits_.max_message_bytes) {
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
        if (connection.websocket)
          service_websocket(connection, now_ms);
        else
          service_http(connection, now_ms);
        flush_output(connection);
      }
    } catch (const WebSocketError &failure) {
      try {
        enqueue(connection, connection.codec->encode_close(failure.close_code(),
                                                           failure.what()));
        flush_output(connection);
      } catch (...) {
      }
      reason = failure.what();
      drop = true;
    } catch (const McpTransportError &failure) {
      try {
        enqueue(connection,
                encode_http_response(400, "Bad Request", {}, failure.what()));
        flush_output(connection);
      } catch (...) {
      }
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
    if (drop) {
      drop_connection(index, reason);
    } else {
      ++index;
    }
  }
}

void McpStreamableHttpServerTransport::close() {
  if (closed_)
    return;
  closed_ = true;
  for (std::size_t index = connections_.size(); index > 0; --index)
    drop_connection(index - 1, "transport closed");
  listener_->close();
}

std::vector<McpConnectionView>
McpStreamableHttpServerTransport::connections() const {
  std::vector<McpConnectionView> views;
  views.reserve(connections_.size());
  for (const auto &connection : connections_) {
    McpConnectionView view;
    view.peer_id = connection->peer_id;
    view.state =
        connection->identity.has_value() ? "connected" : "authenticating";
    if (connection->sse || connection->websocket)
      view.state = "streaming";
    view.transport = connection->transport;
    view.origin = config_.origin + " " + connection->stream->peer_description();
    if (connection->identity.has_value())
      view.identity_name = connection->identity->name;
    view.requests_in_window = connection->requests_in_window;
    views.push_back(std::move(view));
  }
  return views;
}

std::size_t McpStreamableHttpServerTransport::connection_count() const {
  return connections_.size();
}

// ---------------------------------------------------------------------------
// Remote row: Streamable HTTP client
// ---------------------------------------------------------------------------

McpStreamableHttpClientTransport::McpStreamableHttpClientTransport(
    std::string endpoint_url, std::shared_ptr<TransportConnector> connector,
    std::shared_ptr<ClientCredentialProvider> credentials,
    McpTransportLimits limits)
    : endpoint_url_(std::move(endpoint_url)), connector_(std::move(connector)),
      credentials_(std::move(credentials)), limits_(limits) {
  limits_.validate();
  if (!connector_)
    throw McpTransportError("MCP client transport requires a connector");
  if (!credentials_)
    throw McpTransportError(
        "MCP client transport requires a credential provider");
  // https://host[:port][/path]; a remote MCP client relationship never runs
  // without TLS (Table 11.9).
  static constexpr std::string_view kScheme = "https://";
  if (endpoint_url_.compare(0, kScheme.size(), kScheme) != 0)
    throw McpTransportError(
        "MCP client endpoints require https:// (TLS is mandatory)");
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
        throw McpTransportError("invalid MCP endpoint port");
      port_ = static_cast<std::uint16_t>(parsed);
    } catch (const std::invalid_argument &) {
      throw McpTransportError("invalid MCP endpoint port");
    } catch (const std::out_of_range &) {
      throw McpTransportError("invalid MCP endpoint port");
    }
  } else {
    host_ = authority;
  }
  if (host_.empty())
    throw McpTransportError("MCP endpoint host is empty");
  origin_label_ = "https://" + authority + path_;
}

nlohmann::json
McpStreamableHttpClientTransport::operator()(const nlohmann::json &request) {
  const std::string body = request.dump();
  if (body.size() > limits_.max_body_bytes)
    throw McpTransportError("request body exceeds the body ceiling");
  std::shared_ptr<TransportByteStream> stream =
      connector_->connect(host_, port_);
  if (!stream || !stream->tls_secured()) {
    if (stream)
      stream->close();
    throw McpTransportError(
        "MCP client connector returned a plaintext stream (TLS is mandatory)");
  }
  try {
    std::string wire = "POST " + path_ + " HTTP/1.1\r\nHost: " + host_ +
                       "\r\nContent-Type: application/json\r\n"
                       "Accept: application/json\r\nContent-Length: " +
                       std::to_string(body.size()) + "\r\n";
    // The credential header is resolved from the secret store at send time
    // and is never stored on the transport or logged.
    wire += "Authorization: " + credentials_->authorization_header() + "\r\n";
    wire += "\r\n";
    wire += body;
    stream->write(wire);

    std::string response;
    std::array<char, 4096> chunk{};
    std::size_t header_end = std::string::npos;
    std::size_t content_length = 0;
    std::size_t empty_reads = 0;
    for (;;) {
      if (header_end == std::string::npos) {
        header_end = response.find("\r\n\r\n");
        if (header_end != std::string::npos) {
          HttpRequestHead
              head; // reuse the head parser shape for the status line
          const std::string_view head_view(response.data(), header_end + 2);
          const std::size_t line_end = head_view.find("\r\n");
          if (line_end == std::string_view::npos)
            throw McpTransportError("malformed response head");
          const std::string_view status_line = head_view.substr(0, line_end);
          const std::size_t first_space = status_line.find(' ');
          if (first_space == std::string_view::npos)
            throw McpTransportError("malformed response status line");
          const int status = std::atoi(
              std::string(status_line.substr(first_space + 1, 3)).c_str());
          if (status == 401 || status == 403)
            throw McpTransportError("authentication failed");
          if (status / 100 != 2)
            throw McpTransportError("remote endpoint returned HTTP " +
                                    std::to_string(status));
          if (status == 202)
            return nlohmann::json::object();
          head.method = "POST";
          std::size_t offset = line_end + 2;
          while (offset < head_view.size()) {
            const std::size_t end = head_view.find("\r\n", offset);
            if (end == std::string_view::npos || end == offset)
              break;
            const std::string_view line =
                head_view.substr(offset, end - offset);
            const std::size_t colon = line.find(':');
            if (colon != std::string_view::npos && colon != 0) {
              std::string_view value = line.substr(colon + 1);
              while (!value.empty() && value.front() == ' ')
                value.remove_prefix(1);
              head.headers[fold_ascii(line.substr(0, colon))] =
                  std::string(value);
            }
            offset = end + 2;
          }
          content_length = http_content_length(head);
          if (content_length > limits_.max_body_bytes)
            throw McpTransportError("response body exceeds the body ceiling");
        }
      }
      if (header_end != std::string::npos &&
          response.size() >= header_end + 4 + content_length)
        break;
      const std::size_t count = stream->read(chunk.data(), chunk.size());
      if (count == 0) {
        if (stream->at_eof())
          break;
        if (++empty_reads > 4096)
          throw McpTransportError("response timed out");
        continue;
      }
      response.append(chunk.data(), count);
      if (response.size() > limits_.max_header_bytes + limits_.max_body_bytes)
        throw McpTransportError("response exceeds the size ceiling");
    }
    stream->close();
    if (header_end == std::string::npos ||
        response.size() < header_end + 4 + content_length)
      throw McpTransportError("response ended before the body completed");
    const std::string_view payload(response.data() + header_end + 4,
                                   content_length);
    try {
      return nlohmann::json::parse(payload);
    } catch (const nlohmann::json::exception &) {
      throw McpTransportError("response body is not valid JSON");
    }
  } catch (...) {
    stream->close();
    throw;
  }
}

} // namespace avui::mcp

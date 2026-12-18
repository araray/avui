// Bounded Schema 4.1 framed-envelope transport primitives.
// AVUI-RUN-018/019/022/023.
#pragma once

#include <avui/core/error.hpp>
#include <array>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui {

enum class IpcMessageType : std::uint8_t {
    Hello = 0x01,
    Welcome = 0x02,
    Ping = 0x03,
    Pong = 0x04,
    VmFull = 0x10,
    VmDelta = 0x11,
    VmRequest = 0x12,
    Event = 0x20,
    Subscribe = 0x21,
    Control = 0x30,
    StateSave = 0x31,
    StateLoad = 0x32,
    Log = 0x40,
    Metric = 0x41,
    Error = 0x50,
    HostOp = 0x60,
};

const char* to_string(IpcMessageType type) noexcept;
bool ipc_message_type_from_code(std::uint8_t code,
                                IpcMessageType& out) noexcept;

struct IpcFrame {
    std::uint8_t flags = 0;
    IpcMessageType type = IpcMessageType::Error;
    std::vector<std::uint8_t> payload;

    bool compressed() const noexcept { return (flags & 0x01u) != 0; }
};

enum class IpcErrorCode : std::uint8_t {
    InvalidLength,
    OversizeFrame,
    ReservedFlags,
    UnknownType,
    InvalidPayload,
};

const char* to_string(IpcErrorCode code) noexcept;

struct IpcDecodeError {
    IpcErrorCode code = IpcErrorCode::InvalidPayload;
    bool fatal = false;
};

struct IpcDecoderCounters {
    std::uint64_t bytes_received = 0;
    std::uint64_t frames_decoded = 0;
    std::uint64_t malformed = 0;
    std::uint64_t oversize = 0;
    std::uint64_t reserved_flags = 0;
    std::uint64_t unknown_types = 0;
};

struct IpcDecodeBatch {
    std::vector<IpcFrame> frames;
    std::vector<IpcDecodeError> errors;
};

class IpcCodecError : public Error {
public:
    IpcCodecError(IpcErrorCode code, std::string message);
    IpcErrorCode code() const noexcept { return code_; }

private:
    IpcErrorCode code_;
};

class IpcFrameDecoder {
public:
    static constexpr std::size_t kDefaultMaxFrame = 32u * 1024u * 1024u;
    static constexpr std::size_t kAbsoluteMaxFrame = 0xffff'ffffu;

    explicit IpcFrameDecoder(std::size_t max_frame = kDefaultMaxFrame);

    IpcDecodeBatch feed(std::string_view bytes);
    IpcDecodeBatch feed(const std::vector<std::uint8_t>& bytes);

    std::size_t max_frame() const noexcept { return max_frame_; }
    bool fatal() const noexcept { return fatal_; }
    std::size_t buffered_bytes() const noexcept;
    const IpcDecoderCounters& counters() const noexcept { return counters_; }

private:
    IpcDecodeBatch feed_bytes(const std::uint8_t* data, std::size_t size);
    void finish_frame(IpcDecodeBatch& batch);
    void reset_frame();

    std::size_t max_frame_;
    std::array<std::uint8_t, 4> header_{};
    std::size_t header_used_ = 0;
    std::size_t declared_length_ = 0;
    std::vector<std::uint8_t> body_;
    std::size_t body_used_ = 0;
    bool fatal_ = false;
    IpcDecoderCounters counters_;
};

std::vector<std::uint8_t>
encode_ipc_frame(const IpcFrame& frame,
                 std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame);

// JSON is one of Schema 4.1's three safe negotiated codecs. Payload families
// must be objects with their own non-empty `$schema` identifier.
std::vector<std::uint8_t>
encode_ipc_json(const nlohmann::json& payload,
                std::size_t max_payload =
                    IpcFrameDecoder::kDefaultMaxFrame - 2);
nlohmann::json
decode_ipc_json(const std::vector<std::uint8_t>& payload,
                std::size_t max_depth = 64,
                std::size_t max_nodes = 100'000);
IpcFrame make_ipc_error_frame(const IpcDecodeError& error);

enum class IpcVmRequestReason : std::uint8_t {
    Desync,
    Revive,
    Resize,
};

const char* to_string(IpcVmRequestReason reason) noexcept;
bool ipc_vm_request_reason_from_string(std::string_view value,
                                       IpcVmRequestReason& out) noexcept;

struct IpcVmFull {
    std::string view_id;
    std::string component;
    std::uint64_t revision = 0;
    nlohmann::json model;
    std::uint32_t crc32 = 0;
};

struct IpcVmDelta {
    std::string view_id;
    std::string component;
    std::uint64_t base_revision = 0;
    nlohmann::json operations = nlohmann::json::array();

    std::uint64_t revision() const noexcept { return base_revision + 1; }
};

struct IpcVmRequest {
    std::string view_id;
    std::string component;
    IpcVmRequestReason reason = IpcVmRequestReason::Desync;
};

std::uint32_t ipc_view_model_crc32(const nlohmann::json& model);
IpcVmFull make_ipc_vm_full(std::string view_id, std::string component,
                           std::uint64_t revision, nlohmann::json model);
nlohmann::json ipc_vm_full_to_json(const IpcVmFull& value);
IpcVmFull ipc_vm_full_from_json(const nlohmann::json& payload);
nlohmann::json ipc_vm_delta_to_json(const IpcVmDelta& value);
IpcVmDelta ipc_vm_delta_from_json(const nlohmann::json& payload);
nlohmann::json ipc_vm_request_to_json(const IpcVmRequest& value);
IpcVmRequest ipc_vm_request_from_json(const nlohmann::json& payload);

struct IpcProtocolVersion {
    std::uint16_t major = 1;
    std::uint16_t minor = 0;

    friend bool operator==(const IpcProtocolVersion& lhs,
                           const IpcProtocolVersion& rhs) noexcept {
        return lhs.major == rhs.major && lhs.minor == rhs.minor;
    }
};

std::string to_string(IpcProtocolVersion version);
bool ipc_protocol_version_from_string(std::string_view value,
                                      IpcProtocolVersion& out) noexcept;

enum class IpcPeerRole : std::uint8_t {
    ViewWorker,
    ProviderWorker,
    HostClient,
};

const char* to_string(IpcPeerRole role) noexcept;
bool ipc_peer_role_from_string(std::string_view value,
                               IpcPeerRole& out) noexcept;

enum class IpcPayloadCodec : std::uint8_t {
    MessagePack,
    Cbor,
    Json,
};

const char* to_string(IpcPayloadCodec codec) noexcept;
bool ipc_payload_codec_from_string(std::string_view value,
                                   IpcPayloadCodec& out) noexcept;

struct IpcHello {
    IpcPeerRole role = IpcPeerRole::ViewWorker;
    std::string peer_id;
    std::int64_t pid = 0;
    IpcProtocolVersion protocol;
    std::vector<std::string> capabilities;
};

struct IpcWelcome {
    IpcProtocolVersion protocol;
    IpcPayloadCodec codec = IpcPayloadCodec::Json;
    bool compression = false;
    std::string run_id;
    nlohmann::json view_spec = nlohmann::json::object();
    nlohmann::json config_subset = nlohmann::json::object();
    std::string theme_digest;
    std::vector<std::string> capabilities;
};

enum class IpcHandshakeErrorCode : std::uint8_t {
    InvalidPayload,
    MajorMismatch,
    NoCommonCodec,
};

class IpcHandshakeError : public Error {
public:
    IpcHandshakeError(IpcHandshakeErrorCode code, std::string message);
    IpcHandshakeErrorCode code() const noexcept { return code_; }

private:
    IpcHandshakeErrorCode code_;
};

struct IpcHandshakeConfig {
    IpcProtocolVersion protocol;
    std::vector<IpcPayloadCodec> codecs{IpcPayloadCodec::Json};
    std::vector<std::string> capabilities;
    std::map<std::string, std::uint16_t> capability_min_minor;
    bool compression = false;
    std::string run_id;
    nlohmann::json view_spec = nlohmann::json::object();
    nlohmann::json config_subset = nlohmann::json::object();
    std::string theme_digest;
};

nlohmann::json ipc_hello_to_json(const IpcHello& hello);
IpcHello ipc_hello_from_json(const nlohmann::json& payload);
nlohmann::json ipc_welcome_to_json(const IpcWelcome& welcome);
IpcWelcome ipc_welcome_from_json(const nlohmann::json& payload);
IpcWelcome negotiate_ipc_hello(const IpcHello& hello,
                               const IpcHandshakeConfig& config);

enum class IpcCoalescing : std::uint8_t {
    None,
    AppendConcat,
    LastValue,
};

enum class IpcEnqueueResult : std::uint8_t {
    Accepted,
    Coalesced,
    Backpressure,
};

struct IpcQueuedFrame {
    IpcFrame frame;
    IpcCoalescing coalescing = IpcCoalescing::None;
    std::string key;
};

struct IpcQueueCounters {
    std::uint64_t accepted = 0;
    std::uint64_t coalesced = 0;
    std::uint64_t backpressure = 0;
    std::uint64_t dropped = 0;
};

class IpcDeliveryQueue {
public:
    static constexpr std::size_t kDefaultCapacity = 256;
    static constexpr std::size_t kMaxCapacity = 65'536;

    explicit IpcDeliveryQueue(
        std::size_t capacity = kDefaultCapacity,
        std::size_t max_frame = IpcFrameDecoder::kDefaultMaxFrame);

    IpcEnqueueResult enqueue(IpcQueuedFrame item);
    std::optional<IpcQueuedFrame> take();

    std::size_t size() const noexcept { return queue_.size(); }
    std::size_t capacity() const noexcept { return capacity_; }
    bool full() const noexcept { return queue_.size() == capacity_; }
    const IpcQueueCounters& counters() const noexcept { return counters_; }

private:
    std::size_t capacity_;
    std::size_t max_frame_;
    std::deque<IpcQueuedFrame> queue_;
    IpcQueueCounters counters_;
};

} // namespace avui

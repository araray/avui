#include <avui/runtime/ipc.hpp>

#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstring>
#include <limits>
#include <set>
#include <utility>

namespace avui {
namespace {

constexpr std::uint8_t kCompressedFlag = 0x01u;

bool exact_json(const nlohmann::json& value, std::size_t depth,
                std::size_t max_depth, std::size_t& nodes,
                std::size_t max_nodes) {
    ++nodes;
    if (nodes > max_nodes || depth > max_depth) {
        return false;
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned() || value.is_string()) {
        return true;
    }
    if (value.is_number_float()) {
        return std::isfinite(value.get<double>());
    }
    if (value.is_array()) {
        for (const auto& item : value) {
            if (!exact_json(item, depth + 1, max_depth, nodes, max_nodes)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            (void)key;
            if (!exact_json(item, depth + 1, max_depth, nodes, max_nodes)) {
                return false;
            }
        }
        return true;
    }
    return false;
}

void validate_max_frame(std::size_t max_frame) {
    if (max_frame < 2 || max_frame > IpcFrameDecoder::kAbsoluteMaxFrame) {
        throw IpcCodecError(
            IpcErrorCode::OversizeFrame,
            "IPC max_frame must be in [2, 4294967295] bytes");
    }
}

void validate_frame(const IpcFrame& frame, std::size_t max_frame) {
    validate_max_frame(max_frame);
    if ((frame.flags & static_cast<std::uint8_t>(~kCompressedFlag)) != 0) {
        throw IpcCodecError(IpcErrorCode::ReservedFlags,
                            "IPC frame uses reserved flag bits");
    }
    IpcMessageType parsed{};
    if (!ipc_message_type_from_code(static_cast<std::uint8_t>(frame.type),
                                    parsed)) {
        throw IpcCodecError(IpcErrorCode::UnknownType,
                            "IPC frame uses an unknown message type");
    }
    if (frame.payload.size() > max_frame - 2) {
        throw IpcCodecError(IpcErrorCode::OversizeFrame,
                            "IPC payload exceeds max_frame");
    }
}

bool valid_token(std::string_view value, std::size_t max_bytes) {
    return !value.empty() && value.size() <= max_bytes &&
           value.find('\0') == std::string_view::npos;
}

void validate_capabilities(const std::vector<std::string>& capabilities) {
    if (capabilities.size() > 256) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC capability list exceeds 256 entries");
    }
    std::set<std::string> seen;
    for (const std::string& capability : capabilities) {
        if (!valid_token(capability, 128) || !seen.insert(capability).second) {
            throw IpcHandshakeError(
                IpcHandshakeErrorCode::InvalidPayload,
                "IPC capabilities must be unique non-empty bounded strings");
        }
    }
}

void require_exact_keys(const nlohmann::json& payload,
                        const std::set<std::string>& expected) {
    if (!payload.is_object() || payload.size() != expected.size()) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC handshake payload shape is invalid");
    }
    for (const auto& [key, value] : payload.items()) {
        (void)value;
        if (expected.count(key) == 0) {
            throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                    "IPC handshake payload has unknown fields");
        }
    }
}

std::vector<std::string>
parse_capabilities(const nlohmann::json& value) {
    if (!value.is_array()) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC capabilities must be an array");
    }
    std::vector<std::string> capabilities;
    capabilities.reserve(value.size());
    for (const auto& item : value) {
        if (!item.is_string()) {
            throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                    "IPC capability must be a string");
        }
        capabilities.push_back(item.get<std::string>());
    }
    validate_capabilities(capabilities);
    return capabilities;
}

void validate_handshake_object(const nlohmann::json& value,
                               const char* field) {
    std::size_t nodes = 0;
    if (!value.is_object() ||
        !exact_json(value, 0, 64, nodes, 100'000)) {
        throw IpcHandshakeError(
            IpcHandshakeErrorCode::InvalidPayload,
            std::string("IPC ") + field + " must be exact bounded JSON");
    }
}

std::string codec_capability(IpcPayloadCodec codec) {
    return std::string("codec:") + to_string(codec);
}

} // namespace

const char* to_string(IpcMessageType type) noexcept {
    switch (type) {
    case IpcMessageType::Hello: return "HELLO";
    case IpcMessageType::Welcome: return "WELCOME";
    case IpcMessageType::Ping: return "PING";
    case IpcMessageType::Pong: return "PONG";
    case IpcMessageType::VmFull: return "VM_FULL";
    case IpcMessageType::VmDelta: return "VM_DELTA";
    case IpcMessageType::VmRequest: return "VM_REQUEST";
    case IpcMessageType::Event: return "EVENT";
    case IpcMessageType::Subscribe: return "SUBSCRIBE";
    case IpcMessageType::Control: return "CONTROL";
    case IpcMessageType::StateSave: return "STATE_SAVE";
    case IpcMessageType::StateLoad: return "STATE_LOAD";
    case IpcMessageType::Log: return "LOG";
    case IpcMessageType::Metric: return "METRIC";
    case IpcMessageType::Error: return "ERROR";
    case IpcMessageType::HostOp: return "HOST_OP";
    }
    return "UNKNOWN";
}

bool ipc_message_type_from_code(std::uint8_t code,
                                IpcMessageType& out) noexcept {
    switch (code) {
    case 0x01: out = IpcMessageType::Hello; return true;
    case 0x02: out = IpcMessageType::Welcome; return true;
    case 0x03: out = IpcMessageType::Ping; return true;
    case 0x04: out = IpcMessageType::Pong; return true;
    case 0x10: out = IpcMessageType::VmFull; return true;
    case 0x11: out = IpcMessageType::VmDelta; return true;
    case 0x12: out = IpcMessageType::VmRequest; return true;
    case 0x20: out = IpcMessageType::Event; return true;
    case 0x21: out = IpcMessageType::Subscribe; return true;
    case 0x30: out = IpcMessageType::Control; return true;
    case 0x31: out = IpcMessageType::StateSave; return true;
    case 0x32: out = IpcMessageType::StateLoad; return true;
    case 0x40: out = IpcMessageType::Log; return true;
    case 0x41: out = IpcMessageType::Metric; return true;
    case 0x50: out = IpcMessageType::Error; return true;
    case 0x60: out = IpcMessageType::HostOp; return true;
    default: return false;
    }
}

const char* to_string(IpcErrorCode code) noexcept {
    switch (code) {
    case IpcErrorCode::InvalidLength: return "invalid-length";
    case IpcErrorCode::OversizeFrame: return "oversize-frame";
    case IpcErrorCode::ReservedFlags: return "reserved-flags";
    case IpcErrorCode::UnknownType: return "unknown-type";
    case IpcErrorCode::InvalidPayload: return "invalid-payload";
    }
    return "unknown";
}

IpcCodecError::IpcCodecError(IpcErrorCode code, std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "protocol.error";
        options.category = ErrorCategory::Protocol;
        options.remediation = "Correct the protocol value or state before retrying.";
        return options;
    }()), code_(code) {}

IpcFrameDecoder::IpcFrameDecoder(std::size_t max_frame)
    : max_frame_(max_frame) {
    validate_max_frame(max_frame_);
}

std::size_t IpcFrameDecoder::buffered_bytes() const noexcept {
    return header_used_ + body_used_;
}

IpcDecodeBatch IpcFrameDecoder::feed(std::string_view bytes) {
    return feed_bytes(reinterpret_cast<const std::uint8_t*>(bytes.data()),
                      bytes.size());
}

IpcDecodeBatch
IpcFrameDecoder::feed(const std::vector<std::uint8_t>& bytes) {
    return feed_bytes(bytes.data(), bytes.size());
}

IpcDecodeBatch IpcFrameDecoder::feed_bytes(const std::uint8_t* data,
                                           std::size_t size) {
    IpcDecodeBatch batch;
    if (fatal_ || size == 0) {
        return batch;
    }
    counters_.bytes_received += size;
    std::size_t offset = 0;
    while (offset < size && !fatal_) {
        if (header_used_ < header_.size()) {
            const std::size_t amount =
                std::min(header_.size() - header_used_, size - offset);
            std::memcpy(header_.data() + header_used_, data + offset, amount);
            header_used_ += amount;
            offset += amount;
            if (header_used_ < header_.size()) {
                continue;
            }
            declared_length_ =
                (static_cast<std::size_t>(header_[0]) << 24u) |
                (static_cast<std::size_t>(header_[1]) << 16u) |
                (static_cast<std::size_t>(header_[2]) << 8u) |
                static_cast<std::size_t>(header_[3]);
            if (declared_length_ < 2) {
                ++counters_.malformed;
                fatal_ = true;
                batch.errors.push_back(
                    {IpcErrorCode::InvalidLength, true});
                continue;
            }
            if (declared_length_ > max_frame_) {
                ++counters_.malformed;
                ++counters_.oversize;
                fatal_ = true;
                batch.errors.push_back(
                    {IpcErrorCode::OversizeFrame, true});
                continue;
            }
            body_.assign(declared_length_, 0);
            body_used_ = 0;
        }

        const std::size_t amount =
            std::min(declared_length_ - body_used_, size - offset);
        std::memcpy(body_.data() + body_used_, data + offset, amount);
        body_used_ += amount;
        offset += amount;
        if (body_used_ == declared_length_) {
            finish_frame(batch);
            reset_frame();
        }
    }
    return batch;
}

void IpcFrameDecoder::finish_frame(IpcDecodeBatch& batch) {
    const std::uint8_t flags = body_[0];
    if ((flags & static_cast<std::uint8_t>(~kCompressedFlag)) != 0) {
        ++counters_.malformed;
        ++counters_.reserved_flags;
        batch.errors.push_back({IpcErrorCode::ReservedFlags, false});
        return;
    }
    IpcMessageType type{};
    if (!ipc_message_type_from_code(body_[1], type)) {
        ++counters_.malformed;
        ++counters_.unknown_types;
        batch.errors.push_back({IpcErrorCode::UnknownType, false});
        return;
    }
    IpcFrame frame;
    frame.flags = flags;
    frame.type = type;
    frame.payload.assign(body_.begin() + 2, body_.end());
    batch.frames.push_back(std::move(frame));
    ++counters_.frames_decoded;
}

void IpcFrameDecoder::reset_frame() {
    header_used_ = 0;
    declared_length_ = 0;
    body_.clear();
    body_used_ = 0;
}

std::vector<std::uint8_t> encode_ipc_frame(const IpcFrame& frame,
                                           std::size_t max_frame) {
    validate_frame(frame, max_frame);
    const std::size_t length = frame.payload.size() + 2;
    std::vector<std::uint8_t> encoded(length + 4);
    encoded[0] = static_cast<std::uint8_t>((length >> 24u) & 0xffu);
    encoded[1] = static_cast<std::uint8_t>((length >> 16u) & 0xffu);
    encoded[2] = static_cast<std::uint8_t>((length >> 8u) & 0xffu);
    encoded[3] = static_cast<std::uint8_t>(length & 0xffu);
    encoded[4] = frame.flags;
    encoded[5] = static_cast<std::uint8_t>(frame.type);
    std::copy(frame.payload.begin(), frame.payload.end(), encoded.begin() + 6);
    return encoded;
}

std::vector<std::uint8_t> encode_ipc_json(const nlohmann::json& payload,
                                          std::size_t max_payload) {
    if (!payload.is_object() || !payload.contains("$schema") ||
        !payload["$schema"].is_string() ||
        payload["$schema"].get_ref<const std::string&>().empty()) {
        throw IpcCodecError(
            IpcErrorCode::InvalidPayload,
            "IPC JSON payload requires a non-empty $schema");
    }
    std::size_t nodes = 0;
    if (!exact_json(payload, 0, 64, nodes, 100'000)) {
        throw IpcCodecError(IpcErrorCode::InvalidPayload,
                            "IPC JSON payload is not exact bounded JSON");
    }
    std::string encoded;
    try {
        encoded = payload.dump();
    } catch (const std::exception&) {
        throw IpcCodecError(IpcErrorCode::InvalidPayload,
                            "IPC JSON payload cannot be serialized");
    }
    if (encoded.size() > max_payload) {
        throw IpcCodecError(IpcErrorCode::OversizeFrame,
                            "IPC JSON payload exceeds its bound");
    }
    return {encoded.begin(), encoded.end()};
}

nlohmann::json decode_ipc_json(const std::vector<std::uint8_t>& payload,
                               std::size_t max_depth,
                               std::size_t max_nodes) {
    if (max_depth == 0 || max_nodes == 0) {
        throw IpcCodecError(IpcErrorCode::InvalidPayload,
                            "IPC JSON structural bounds must be positive");
    }
    nlohmann::json decoded;
    try {
        decoded = nlohmann::json::parse(payload.begin(), payload.end());
    } catch (const std::exception&) {
        throw IpcCodecError(IpcErrorCode::InvalidPayload,
                            "IPC JSON payload is malformed");
    }
    if (!decoded.is_object() || !decoded.contains("$schema") ||
        !decoded["$schema"].is_string() ||
        decoded["$schema"].get_ref<const std::string&>().empty()) {
        throw IpcCodecError(
            IpcErrorCode::InvalidPayload,
            "IPC JSON payload requires a non-empty $schema");
    }
    std::size_t nodes = 0;
    if (!exact_json(decoded, 0, max_depth, nodes, max_nodes)) {
        throw IpcCodecError(IpcErrorCode::InvalidPayload,
                            "IPC JSON payload exceeds structural bounds");
    }
    return decoded;
}

IpcFrame make_ipc_error_frame(const IpcDecodeError& error) {
    const nlohmann::json payload = {
        {"$schema", "avui.ipc.error/v1"},
        {"source", "transport"},
        {"kind", to_string(error.code)},
        {"message", "malformed IPC frame"},
        {"traceback_digest", nullptr},
        {"fatal", error.fatal},
    };
    return {0, IpcMessageType::Error, encode_ipc_json(payload)};
}

namespace {

[[noreturn]] void invalid_vm_payload(const char* message) {
    throw IpcCodecError(IpcErrorCode::InvalidPayload, message);
}

void require_vm_keys(const nlohmann::json& payload,
                     const std::set<std::string>& expected,
                     std::string_view schema) {
    if (!payload.is_object() || payload.size() != expected.size() ||
        !payload.contains("$schema") || !payload["$schema"].is_string() ||
        payload["$schema"].get<std::string>() != schema) {
        invalid_vm_payload("invalid IPC View-model payload shape");
    }
    for (const auto& [key, value] : payload.items()) {
        (void)value;
        if (expected.count(key) == 0) {
            invalid_vm_payload("IPC View-model payload has unknown fields");
        }
    }
}

std::string require_vm_token(const nlohmann::json& value) {
    if (!value.is_string()) {
        invalid_vm_payload("IPC View-model identity must be text");
    }
    const std::string selected = value.get<std::string>();
    if (!valid_token(selected, 256)) {
        invalid_vm_payload("IPC View-model identity must be bounded text");
    }
    return selected;
}

std::uint64_t require_vm_revision(const nlohmann::json& value) {
    if (value.is_number_unsigned()) {
        return value.get<std::uint64_t>();
    }
    if (value.is_number_integer()) {
        const std::int64_t selected = value.get<std::int64_t>();
        if (selected >= 0) {
            return static_cast<std::uint64_t>(selected);
        }
    }
    invalid_vm_payload("IPC View-model revision must be uint64");
}

void validate_vm_operations(const nlohmann::json& operations) {
    static const std::set<std::string> allowed{
        "append", "replace", "upsert", "evict",
        "set",    "index",   "meta",
    };
    if (!operations.is_array() || operations.empty()) {
        invalid_vm_payload("IPC VM_DELTA operations must be a non-empty array");
    }
    std::size_t nodes = 0;
    if (!exact_json(operations, 0, 64, nodes, 100'000)) {
        invalid_vm_payload("IPC VM_DELTA operations must be exact bounded JSON");
    }
    for (const auto& operation : operations) {
        if (!operation.is_object() || !operation.contains("op") ||
            !operation["op"].is_string() ||
            allowed.count(operation["op"].get<std::string>()) == 0) {
            invalid_vm_payload("IPC VM_DELTA operation name is invalid");
        }
    }
}

} // namespace

const char* to_string(IpcVmRequestReason reason) noexcept {
    switch (reason) {
    case IpcVmRequestReason::Desync: return "desync";
    case IpcVmRequestReason::Revive: return "revive";
    case IpcVmRequestReason::Resize: return "resize";
    }
    return "unknown";
}

bool ipc_vm_request_reason_from_string(std::string_view value,
                                       IpcVmRequestReason& out) noexcept {
    if (value == "desync") {
        out = IpcVmRequestReason::Desync;
        return true;
    }
    if (value == "revive") {
        out = IpcVmRequestReason::Revive;
        return true;
    }
    if (value == "resize") {
        out = IpcVmRequestReason::Resize;
        return true;
    }
    return false;
}

std::uint32_t ipc_view_model_crc32(const nlohmann::json& model) {
    std::size_t nodes = 0;
    if (!exact_json(model, 0, 64, nodes, 100'000)) {
        invalid_vm_payload("IPC View-model must be exact bounded JSON");
    }
    std::string encoded;
    try {
        encoded = model.dump();
    } catch (const std::exception&) {
        invalid_vm_payload("IPC View-model cannot be serialized");
    }
    std::uint32_t crc = 0xffff'ffffu;
    for (const unsigned char byte : encoded) {
        crc ^= byte;
        for (int bit = 0; bit < 8; ++bit) {
            const std::uint32_t mask =
                static_cast<std::uint32_t>(-(crc & 1u));
            crc = (crc >> 1u) ^ (0xedb8'8320u & mask);
        }
    }
    return ~crc;
}

IpcVmFull make_ipc_vm_full(std::string view_id, std::string component,
                           std::uint64_t revision, nlohmann::json model) {
    IpcVmFull selected{std::move(view_id), std::move(component), revision,
                       std::move(model), 0};
    selected.crc32 = ipc_view_model_crc32(selected.model);
    (void)ipc_vm_full_to_json(selected);
    return selected;
}

nlohmann::json ipc_vm_full_to_json(const IpcVmFull& value) {
    if (!valid_token(value.view_id, 256) ||
        !valid_token(value.component, 256) ||
        ipc_view_model_crc32(value.model) != value.crc32) {
        invalid_vm_payload("invalid VM_FULL value");
    }
    return {{"$schema", "avui.ipc.vm-full/v1"},
            {"view", value.view_id},
            {"component", value.component},
            {"revision", value.revision},
            {"model", value.model},
            {"crc32", value.crc32}};
}

IpcVmFull ipc_vm_full_from_json(const nlohmann::json& payload) {
    require_vm_keys(payload,
                    {"$schema", "view", "component", "revision", "model",
                     "crc32"},
                    "avui.ipc.vm-full/v1");
    const std::uint64_t crc = require_vm_revision(payload["crc32"]);
    if (crc > std::numeric_limits<std::uint32_t>::max()) {
        invalid_vm_payload("IPC VM_FULL CRC32 must be uint32");
    }
    IpcVmFull selected{require_vm_token(payload["view"]),
                       require_vm_token(payload["component"]),
                       require_vm_revision(payload["revision"]),
                       payload["model"], static_cast<std::uint32_t>(crc)};
    if (ipc_view_model_crc32(selected.model) != selected.crc32) {
        invalid_vm_payload("IPC VM_FULL CRC32 mismatch");
    }
    return selected;
}

nlohmann::json ipc_vm_delta_to_json(const IpcVmDelta& value) {
    if (!valid_token(value.view_id, 256) ||
        !valid_token(value.component, 256) ||
        value.base_revision == std::numeric_limits<std::uint64_t>::max()) {
        invalid_vm_payload("invalid VM_DELTA value");
    }
    validate_vm_operations(value.operations);
    return {{"$schema", "avui.ipc.vm-delta/v1"},
            {"view", value.view_id},
            {"component", value.component},
            {"base_revision", value.base_revision},
            {"operations", value.operations}};
}

IpcVmDelta ipc_vm_delta_from_json(const nlohmann::json& payload) {
    require_vm_keys(payload,
                    {"$schema", "view", "component", "base_revision",
                     "operations"},
                    "avui.ipc.vm-delta/v1");
    IpcVmDelta selected{require_vm_token(payload["view"]),
                        require_vm_token(payload["component"]),
                        require_vm_revision(payload["base_revision"]),
                        payload["operations"]};
    if (selected.base_revision ==
        std::numeric_limits<std::uint64_t>::max()) {
        invalid_vm_payload("IPC VM_DELTA revision would overflow");
    }
    validate_vm_operations(selected.operations);
    return selected;
}

nlohmann::json ipc_vm_request_to_json(const IpcVmRequest& value) {
    if (!valid_token(value.view_id, 256) ||
        !valid_token(value.component, 256)) {
        invalid_vm_payload("invalid VM_REQUEST value");
    }
    return {{"$schema", "avui.ipc.vm-request/v1"},
            {"view", value.view_id},
            {"component", value.component},
            {"reason", to_string(value.reason)}};
}

IpcVmRequest ipc_vm_request_from_json(const nlohmann::json& payload) {
    require_vm_keys(payload, {"$schema", "view", "component", "reason"},
                    "avui.ipc.vm-request/v1");
    if (!payload["reason"].is_string()) {
        invalid_vm_payload("IPC VM_REQUEST reason must be text");
    }
    IpcVmRequestReason reason{};
    if (!ipc_vm_request_reason_from_string(payload["reason"].get<std::string>(),
                                           reason)) {
        invalid_vm_payload("invalid IPC VM_REQUEST reason");
    }
    return {require_vm_token(payload["view"]),
            require_vm_token(payload["component"]), reason};
}

std::string to_string(IpcProtocolVersion version) {
    return std::to_string(version.major) + "." +
           std::to_string(version.minor);
}

bool ipc_protocol_version_from_string(std::string_view value,
                                      IpcProtocolVersion& out) noexcept {
    const std::size_t dot = value.find('.');
    if (dot == std::string_view::npos || dot == 0 ||
        dot + 1 == value.size() || value.find('.', dot + 1) !=
                                     std::string_view::npos) {
        return false;
    }
    unsigned int major = 0;
    unsigned int minor = 0;
    const auto major_result = std::from_chars(
        value.data(), value.data() + dot, major);
    const auto minor_result = std::from_chars(
        value.data() + dot + 1, value.data() + value.size(), minor);
    if (major_result.ec != std::errc{} ||
        major_result.ptr != value.data() + dot ||
        minor_result.ec != std::errc{} ||
        minor_result.ptr != value.data() + value.size() ||
        major > std::numeric_limits<std::uint16_t>::max() ||
        minor > std::numeric_limits<std::uint16_t>::max()) {
        return false;
    }
    out = {static_cast<std::uint16_t>(major),
           static_cast<std::uint16_t>(minor)};
    return true;
}

const char* to_string(IpcPeerRole role) noexcept {
    switch (role) {
    case IpcPeerRole::ViewWorker: return "view-worker";
    case IpcPeerRole::ProviderWorker: return "provider-worker";
    case IpcPeerRole::HostClient: return "host-client";
    }
    return "unknown";
}

bool ipc_peer_role_from_string(std::string_view value,
                               IpcPeerRole& out) noexcept {
    if (value == "view-worker") {
        out = IpcPeerRole::ViewWorker;
        return true;
    }
    if (value == "provider-worker") {
        out = IpcPeerRole::ProviderWorker;
        return true;
    }
    if (value == "host-client") {
        out = IpcPeerRole::HostClient;
        return true;
    }
    return false;
}

const char* to_string(IpcPayloadCodec codec) noexcept {
    switch (codec) {
    case IpcPayloadCodec::MessagePack: return "messagepack";
    case IpcPayloadCodec::Cbor: return "cbor";
    case IpcPayloadCodec::Json: return "json";
    }
    return "unknown";
}

bool ipc_payload_codec_from_string(std::string_view value,
                                   IpcPayloadCodec& out) noexcept {
    if (value == "messagepack") {
        out = IpcPayloadCodec::MessagePack;
        return true;
    }
    if (value == "cbor") {
        out = IpcPayloadCodec::Cbor;
        return true;
    }
    if (value == "json") {
        out = IpcPayloadCodec::Json;
        return true;
    }
    return false;
}

IpcHandshakeError::IpcHandshakeError(IpcHandshakeErrorCode code,
                                     std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "protocol.error";
        options.category = ErrorCategory::Protocol;
        options.remediation = "Correct the protocol value or state before retrying.";
        return options;
    }()), code_(code) {}

nlohmann::json ipc_hello_to_json(const IpcHello& hello) {
    IpcPeerRole parsed_role{};
    if (!valid_token(hello.peer_id, 256) || hello.pid <= 0 ||
        !ipc_peer_role_from_string(to_string(hello.role), parsed_role)) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC HELLO identity or pid is invalid");
    }
    validate_capabilities(hello.capabilities);
    return {{"$schema", "avui.ipc.hello/v1"},
            {"role", to_string(hello.role)},
            {"peer_id", hello.peer_id},
            {"pid", hello.pid},
            {"protocol", to_string(hello.protocol)},
            {"capabilities", hello.capabilities}};
}

IpcHello ipc_hello_from_json(const nlohmann::json& payload) {
    require_exact_keys(payload,
                       {"$schema", "role", "peer_id", "pid", "protocol",
                        "capabilities"});
    if (payload["$schema"] != "avui.ipc.hello/v1" ||
        !payload["role"].is_string() ||
        !payload["peer_id"].is_string() ||
        !payload["pid"].is_number_integer() ||
        !payload["protocol"].is_string()) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC HELLO field types are invalid");
    }
    IpcHello hello;
    if (!ipc_peer_role_from_string(payload["role"].get<std::string>(),
                                   hello.role) ||
        !ipc_protocol_version_from_string(
            payload["protocol"].get<std::string>(), hello.protocol)) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC HELLO role or protocol is invalid");
    }
    hello.peer_id = payload["peer_id"].get<std::string>();
    hello.pid = payload["pid"].get<std::int64_t>();
    hello.capabilities = parse_capabilities(payload["capabilities"]);
    (void)ipc_hello_to_json(hello);
    return hello;
}

nlohmann::json ipc_welcome_to_json(const IpcWelcome& welcome) {
    IpcPayloadCodec parsed_codec{};
    if (!valid_token(welcome.run_id, 256) ||
        !valid_token(welcome.theme_digest, 512) ||
        !ipc_payload_codec_from_string(to_string(welcome.codec),
                                       parsed_codec)) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC WELCOME identity fields are invalid");
    }
    validate_handshake_object(welcome.view_spec, "view_spec");
    validate_handshake_object(welcome.config_subset, "config_subset");
    validate_capabilities(welcome.capabilities);
    return {{"$schema", "avui.ipc.welcome/v1"},
            {"protocol", to_string(welcome.protocol)},
            {"codec", to_string(welcome.codec)},
            {"compression", welcome.compression},
            {"run_id", welcome.run_id},
            {"view_spec", welcome.view_spec},
            {"config_subset", welcome.config_subset},
            {"theme_digest", welcome.theme_digest},
            {"capabilities", welcome.capabilities}};
}

IpcWelcome ipc_welcome_from_json(const nlohmann::json& payload) {
    require_exact_keys(
        payload,
        {"$schema", "protocol", "codec", "compression", "run_id",
         "view_spec", "config_subset", "theme_digest", "capabilities"});
    if (payload["$schema"] != "avui.ipc.welcome/v1" ||
        !payload["protocol"].is_string() ||
        !payload["codec"].is_string() ||
        !payload["compression"].is_boolean() ||
        !payload["run_id"].is_string() ||
        !payload["theme_digest"].is_string()) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC WELCOME field types are invalid");
    }
    IpcWelcome welcome;
    if (!ipc_protocol_version_from_string(
            payload["protocol"].get<std::string>(), welcome.protocol) ||
        !ipc_payload_codec_from_string(payload["codec"].get<std::string>(),
                                       welcome.codec)) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::InvalidPayload,
                                "IPC WELCOME protocol or codec is invalid");
    }
    welcome.compression = payload["compression"].get<bool>();
    welcome.run_id = payload["run_id"].get<std::string>();
    welcome.view_spec = payload["view_spec"];
    welcome.config_subset = payload["config_subset"];
    welcome.theme_digest = payload["theme_digest"].get<std::string>();
    welcome.capabilities = parse_capabilities(payload["capabilities"]);
    (void)ipc_welcome_to_json(welcome);
    return welcome;
}

IpcWelcome negotiate_ipc_hello(const IpcHello& hello,
                               const IpcHandshakeConfig& config) {
    (void)ipc_hello_to_json(hello);
    if (hello.protocol.major != config.protocol.major) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::MajorMismatch,
                                "IPC protocol major versions do not match");
    }
    if (config.codecs.empty()) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::NoCommonCodec,
                                "IPC runtime has no enabled safe codec");
    }
    std::set<IpcPayloadCodec> unique_codecs;
    for (const IpcPayloadCodec codec : config.codecs) {
        IpcPayloadCodec parsed{};
        if (!ipc_payload_codec_from_string(to_string(codec), parsed) ||
            codec != IpcPayloadCodec::Json ||
            !unique_codecs.insert(codec).second) {
            throw IpcHandshakeError(
                IpcHandshakeErrorCode::InvalidPayload,
                "IPC enabled codecs must be unique implemented safe values");
        }
    }
    validate_capabilities(config.capabilities);
    for (const auto& [capability, minimum] : config.capability_min_minor) {
        if (!valid_token(capability, 128)) {
            throw IpcHandshakeError(
                IpcHandshakeErrorCode::InvalidPayload,
                "IPC capability-version declaration is invalid");
        }
        (void)minimum;
    }

    std::optional<IpcPayloadCodec> selected_codec;
    for (const IpcPayloadCodec codec : config.codecs) {
        const std::string capability = codec_capability(codec);
        if (std::find(hello.capabilities.begin(), hello.capabilities.end(),
                      capability) != hello.capabilities.end()) {
            selected_codec = codec;
            break;
        }
    }
    if (!selected_codec.has_value()) {
        throw IpcHandshakeError(IpcHandshakeErrorCode::NoCommonCodec,
                                "IPC peers share no safe payload codec");
    }

    const std::uint16_t accepted_minor =
        std::min(hello.protocol.minor, config.protocol.minor);
    std::vector<std::string> enabled;
    for (const std::string& capability : config.capabilities) {
        if (std::find(hello.capabilities.begin(), hello.capabilities.end(),
                      capability) == hello.capabilities.end()) {
            continue;
        }
        const auto introduced = config.capability_min_minor.find(capability);
        if (introduced == config.capability_min_minor.end() ||
            introduced->second <= accepted_minor) {
            enabled.push_back(capability);
        }
    }
    const std::string selected_capability =
        codec_capability(*selected_codec);
    if (std::find(enabled.begin(), enabled.end(), selected_capability) ==
        enabled.end()) {
        enabled.push_back(selected_capability);
    }
    std::sort(enabled.begin(), enabled.end());
    const bool compression =
        config.compression &&
        std::find(enabled.begin(), enabled.end(), "compression:zstd") !=
            enabled.end();
    IpcWelcome welcome{{config.protocol.major, accepted_minor},
                       *selected_codec,
                       compression,
                       config.run_id,
                       config.view_spec,
                       config.config_subset,
                       config.theme_digest,
                       std::move(enabled)};
    (void)ipc_welcome_to_json(welcome);
    return welcome;
}

IpcDeliveryQueue::IpcDeliveryQueue(std::size_t capacity,
                                   std::size_t max_frame)
    : capacity_(capacity), max_frame_(max_frame) {
    if (capacity_ == 0 || capacity_ > kMaxCapacity) {
        throw IpcCodecError(IpcErrorCode::InvalidPayload,
                            "IPC queue capacity is out of range");
    }
    validate_max_frame(max_frame_);
}

IpcEnqueueResult IpcDeliveryQueue::enqueue(IpcQueuedFrame item) {
    validate_frame(item.frame, max_frame_);
    if (item.coalescing != IpcCoalescing::None && item.key.empty()) {
        throw IpcCodecError(IpcErrorCode::InvalidPayload,
                            "coalesced IPC frames require a key");
    }
    if (item.coalescing != IpcCoalescing::None) {
        for (auto candidate = queue_.rbegin(); candidate != queue_.rend();
             ++candidate) {
            if (candidate->coalescing != item.coalescing ||
                candidate->key != item.key ||
                candidate->frame.type != item.frame.type ||
                candidate->frame.flags != item.frame.flags) {
                continue;
            }
            if (item.coalescing == IpcCoalescing::LastValue) {
                candidate->frame = std::move(item.frame);
                ++counters_.coalesced;
                return IpcEnqueueResult::Coalesced;
            }
            const std::size_t combined = candidate->frame.payload.size() +
                                         item.frame.payload.size();
            if (combined <= max_frame_ - 2) {
                candidate->frame.payload.insert(
                    candidate->frame.payload.end(), item.frame.payload.begin(),
                    item.frame.payload.end());
                ++counters_.coalesced;
                return IpcEnqueueResult::Coalesced;
            }
            break;
        }
    }
    if (queue_.size() == capacity_) {
        ++counters_.backpressure;
        return IpcEnqueueResult::Backpressure;
    }
    queue_.push_back(std::move(item));
    ++counters_.accepted;
    return IpcEnqueueResult::Accepted;
}

std::optional<IpcQueuedFrame> IpcDeliveryQueue::take() {
    if (queue_.empty()) {
        return std::nullopt;
    }
    IpcQueuedFrame item = std::move(queue_.front());
    queue_.pop_front();
    return item;
}

} // namespace avui

#include <avui/runtime/ipc.hpp>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <limits>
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
    : std::runtime_error(std::move(message)), code_(code) {}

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

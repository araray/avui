// Schema 4.1 bounded transport conformance — AVUI-RUN-018/019/022/023.
#include <gtest/gtest.h>

#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <string>
#include <vector>

#include <avui/runtime/ipc.hpp>

namespace {

using avui::IpcMessageType;

const std::array<IpcMessageType, 16> kTypes = {
    IpcMessageType::Hello,     IpcMessageType::Welcome,
    IpcMessageType::Ping,      IpcMessageType::Pong,
    IpcMessageType::VmFull,    IpcMessageType::VmDelta,
    IpcMessageType::VmRequest, IpcMessageType::Event,
    IpcMessageType::Subscribe, IpcMessageType::Control,
    IpcMessageType::StateSave, IpcMessageType::StateLoad,
    IpcMessageType::Log,       IpcMessageType::Metric,
    IpcMessageType::Error,     IpcMessageType::HostOp,
};

TEST(RuntimeIpc, EveryTypeRoundTripsUnderArbitraryChunking) {
    std::vector<std::uint8_t> wire;
    for (std::size_t index = 0; index < kTypes.size(); ++index) {
        avui::IpcFrame frame;
        frame.flags = index % 2 == 0 ? 0 : 1;
        frame.type = kTypes[index];
        frame.payload = {static_cast<std::uint8_t>(index), 0, 0xff};
        const auto encoded = avui::encode_ipc_frame(frame);
        wire.insert(wire.end(), encoded.begin(), encoded.end());
    }

    for (std::size_t chunk_size = 1; chunk_size <= 19; ++chunk_size) {
        avui::IpcFrameDecoder decoder;
        std::vector<avui::IpcFrame> decoded;
        for (std::size_t offset = 0; offset < wire.size();) {
            const std::size_t end =
                std::min(wire.size(), offset + chunk_size);
            const std::vector<std::uint8_t> chunk(wire.begin() + offset,
                                                  wire.begin() + end);
            auto batch = decoder.feed(chunk);
            EXPECT_TRUE(batch.errors.empty());
            decoded.insert(decoded.end(), batch.frames.begin(),
                           batch.frames.end());
            offset = end;
        }
        ASSERT_EQ(decoded.size(), kTypes.size());
        for (std::size_t index = 0; index < decoded.size(); ++index) {
            EXPECT_EQ(decoded[index].type, kTypes[index]);
            EXPECT_EQ(decoded[index].compressed(), index % 2 != 0);
            EXPECT_EQ(decoded[index].payload,
                      (std::vector<std::uint8_t>{
                          static_cast<std::uint8_t>(index), 0, 0xff}));
        }
        EXPECT_EQ(decoder.counters().frames_decoded, kTypes.size());
        EXPECT_EQ(decoder.buffered_bytes(), 0u);
        EXPECT_FALSE(decoder.fatal());
    }
}

TEST(RuntimeIpc, RecoverableMalformedFramesDoNotHideTheNextFrame) {
    const std::vector<std::uint8_t> reserved = {0, 0, 0, 2, 0x80, 0x03};
    const std::vector<std::uint8_t> unknown = {0, 0, 0, 2, 0, 0x7f};
    const auto valid = avui::encode_ipc_frame(
        avui::IpcFrame{0, IpcMessageType::Pong, {7}});
    std::vector<std::uint8_t> wire = reserved;
    wire.insert(wire.end(), unknown.begin(), unknown.end());
    wire.insert(wire.end(), valid.begin(), valid.end());

    avui::IpcFrameDecoder decoder;
    const auto batch = decoder.feed(wire);
    ASSERT_EQ(batch.errors.size(), 2u);
    EXPECT_EQ(batch.errors[0].code, avui::IpcErrorCode::ReservedFlags);
    EXPECT_FALSE(batch.errors[0].fatal);
    EXPECT_EQ(batch.errors[1].code, avui::IpcErrorCode::UnknownType);
    ASSERT_EQ(batch.frames.size(), 1u);
    EXPECT_EQ(batch.frames[0].type, IpcMessageType::Pong);
    EXPECT_EQ(decoder.counters().malformed, 2u);
    EXPECT_FALSE(decoder.fatal());
    const auto reply = avui::make_ipc_error_frame(batch.errors[0]);
    EXPECT_EQ(reply.type, IpcMessageType::Error);
    EXPECT_EQ(avui::decode_ipc_json(reply.payload)["kind"],
              "reserved-flags");
}

TEST(RuntimeIpc, OversizeLengthFailsBeforeAllocatingTheBody) {
    avui::IpcFrameDecoder decoder(64);
    const std::vector<std::uint8_t> header = {0, 0, 0, 65};
    const auto batch = decoder.feed(header);
    ASSERT_EQ(batch.errors.size(), 1u);
    EXPECT_EQ(batch.errors[0].code, avui::IpcErrorCode::OversizeFrame);
    EXPECT_TRUE(batch.errors[0].fatal);
    EXPECT_TRUE(decoder.fatal());
    EXPECT_EQ(decoder.buffered_bytes(), 4u);
    EXPECT_EQ(decoder.counters().oversize, 1u);
    EXPECT_TRUE(decoder.feed(std::vector<std::uint8_t>{1, 2, 3}).frames.empty());
}

TEST(RuntimeIpc, JsonCodecRequiresExactVersionedObjects) {
    const nlohmann::json input = {
        {"$schema", "avui.ipc.ping/v1"}, {"nonce", 42}, {"ts_ms", 100}};
    const auto encoded = avui::encode_ipc_json(input);
    EXPECT_EQ(avui::decode_ipc_json(encoded), input);

    EXPECT_THROW(avui::encode_ipc_json({{"nonce", 42}}),
                 avui::IpcCodecError);
    EXPECT_THROW(
        avui::encode_ipc_json(
            {{"$schema", "x"},
             {"number", std::numeric_limits<double>::quiet_NaN()}}),
        avui::IpcCodecError);
    const std::vector<std::uint8_t> scalar = {'4', '2'};
    EXPECT_THROW(avui::decode_ipc_json(scalar), avui::IpcCodecError);
}

TEST(RuntimeIpc, DeliveryQueueCoalescesBeforeApplyingBackpressure) {
    avui::IpcDeliveryQueue queue(2, 64);
    EXPECT_EQ(queue.enqueue({{0, IpcMessageType::Metric, {'a'}},
                             avui::IpcCoalescing::AppendConcat, "metrics"}),
              avui::IpcEnqueueResult::Accepted);
    EXPECT_EQ(queue.enqueue({{0, IpcMessageType::Control, {'1'}},
                             avui::IpcCoalescing::LastValue, "refresh"}),
              avui::IpcEnqueueResult::Accepted);
    EXPECT_EQ(queue.enqueue({{0, IpcMessageType::Metric, {'b'}},
                             avui::IpcCoalescing::AppendConcat, "metrics"}),
              avui::IpcEnqueueResult::Coalesced);
    EXPECT_EQ(queue.enqueue({{0, IpcMessageType::Control, {'2'}},
                             avui::IpcCoalescing::LastValue, "refresh"}),
              avui::IpcEnqueueResult::Coalesced);
    EXPECT_EQ(queue.enqueue({{0, IpcMessageType::Log, {'x'}},
                             avui::IpcCoalescing::None, {}}),
              avui::IpcEnqueueResult::Backpressure);

    auto first = queue.take();
    auto second = queue.take();
    ASSERT_TRUE(first.has_value());
    ASSERT_TRUE(second.has_value());
    EXPECT_EQ(first->frame.payload,
              (std::vector<std::uint8_t>{'a', 'b'}));
    EXPECT_EQ(second->frame.payload, (std::vector<std::uint8_t>{'2'}));
    EXPECT_EQ(queue.counters().accepted, 2u);
    EXPECT_EQ(queue.counters().coalesced, 2u);
    EXPECT_EQ(queue.counters().backpressure, 1u);
    EXPECT_EQ(queue.counters().dropped, 0u);
}

TEST(RuntimeIpc, HelloWelcomeRoundTripIsStrictAndVersioned) {
    const avui::IpcHello hello{
        avui::IpcPeerRole::ViewWorker,
        "view:metrics",
        4242,
        {1, 3},
        {"codec:json", "vm-delta", "future-feature"},
    };
    const auto hello_json = avui::ipc_hello_to_json(hello);
    const auto parsed_hello = avui::ipc_hello_from_json(hello_json);
    EXPECT_EQ(parsed_hello.peer_id, hello.peer_id);
    EXPECT_EQ(parsed_hello.protocol, hello.protocol);

    avui::IpcHandshakeConfig config;
    config.protocol = {1, 2};
    config.capabilities = {"vm-delta", "future-feature"};
    config.capability_min_minor = {{"vm-delta", 1},
                                   {"future-feature", 3}};
    config.run_id = "run-17";
    config.view_spec = {{"view", "metrics"}};
    config.config_subset = {{"refresh_ms", 1000}};
    config.theme_digest = "sha256:theme";
    const auto welcome = avui::negotiate_ipc_hello(hello, config);
    EXPECT_EQ(welcome.protocol, (avui::IpcProtocolVersion{1, 2}));
    EXPECT_EQ(welcome.codec, avui::IpcPayloadCodec::Json);
    EXPECT_EQ(welcome.capabilities,
              (std::vector<std::string>{"codec:json", "vm-delta"}));
    EXPECT_EQ(avui::ipc_welcome_from_json(
                  avui::ipc_welcome_to_json(welcome)).run_id,
              "run-17");

    auto extra = hello_json;
    extra["unknown"] = true;
    EXPECT_THROW(avui::ipc_hello_from_json(extra),
                 avui::IpcHandshakeError);
}

TEST(RuntimeIpc, HandshakeRejectsMajorMismatchAndMissingCodec) {
    avui::IpcHello hello{avui::IpcPeerRole::ViewWorker,
                         "view:logs", 7, {2, 0}, {"codec:json"}};
    avui::IpcHandshakeConfig config;
    config.protocol = {1, 0};
    config.run_id = "run";
    config.theme_digest = "digest";
    try {
        (void)avui::negotiate_ipc_hello(hello, config);
        FAIL() << "expected major-version rejection";
    } catch (const avui::IpcHandshakeError& error) {
        EXPECT_EQ(error.code(), avui::IpcHandshakeErrorCode::MajorMismatch);
    }

    hello.protocol = {1, 0};
    hello.capabilities = {"codec:messagepack"};
    try {
        (void)avui::negotiate_ipc_hello(hello, config);
        FAIL() << "expected codec rejection";
    } catch (const avui::IpcHandshakeError& error) {
        EXPECT_EQ(error.code(), avui::IpcHandshakeErrorCode::NoCommonCodec);
    }
}

} // namespace

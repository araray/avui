// Host-mode protocol value glue — AVUI-ABI-015/016.
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/host/protocol.hpp>

namespace {

using avui::IpcMessageType;
namespace host = avui::host;
namespace control = avui::control;

control::ControlEnvelope make_envelope(std::string id = "op-1") {
  return control::ControlEnvelope::from_json(
      {{"envelope", "avui.control/v1"},
       {"id", id},
       {"method", "inspect"},
       {"target", "avui://app/demo"},
       {"arguments", nlohmann::json::object()},
       {"traceId", "trace-" + id}});
}

TEST(HostProtocol, HostLostErrorIsIoAndSessionTerminal) {
  const host::HostOperationError error = host::host_lost_error("test loss");
  EXPECT_EQ(error.code, "host.lost");
  EXPECT_EQ(error.category, "io");
  EXPECT_FALSE(error.retryable);
  EXPECT_NE(error.message.find("test loss"), std::string::npos);
}

TEST(HostProtocol, OperationRequestRoundTripsVerbatim) {
  const control::ControlEnvelope envelope = make_envelope();
  const std::vector<std::uint8_t> payload =
      host::encode_host_op_request(envelope);
  const control::ControlEnvelope decoded =
      host::decode_host_op_request(payload);
  EXPECT_EQ(decoded.to_json(), envelope.to_json());
  // The payload is the Schema 11.1 document itself — no wrapper, no
  // additional envelope fields (AVUI-ABI-015).
  const nlohmann::json document = nlohmann::json::parse(payload);
  EXPECT_EQ(document.at("envelope"), "avui.control/v1");
  EXPECT_FALSE(document.contains("$schema"));
}

TEST(HostProtocol, OperationRequestDecodeRejectsGarbage) {
  EXPECT_THROW(host::decode_host_op_request({'{', '1'}),
               control::ControlEnvelopeError);
  EXPECT_THROW(host::decode_host_op_request(
                   std::vector<std::uint8_t>(300 * 1024, ' '), 1024),
               control::ControlEnvelopeError);
}

TEST(HostProtocol, OutcomeRoundTrip) {
  const control::ControlOutcome success = control::ControlOutcome::success(
      make_envelope(), {{"class", "app"}, {"id", "demo"}});
  const host::HostOperationResult decoded =
      host::decode_host_op_outcome(host::encode_host_op_outcome(success));
  ASSERT_TRUE(decoded.ok());
  EXPECT_EQ(decoded.id, "op-1");
  EXPECT_EQ(decoded.trace_id, "trace-op-1");
  EXPECT_EQ(*decoded.result,
            (nlohmann::json{{"class", "app"}, {"id", "demo"}}));
  EXPECT_TRUE(host::host_outcome_is_terminal(decoded));

  control::StructuredControlError failure;
  failure.code = control::ControlErrorCode::CapabilityDenied;
  failure.category = "capability";
  failure.retryable = false;
  failure.message = "denied";
  const host::HostOperationResult denied =
      host::decode_host_op_outcome(host::encode_host_op_outcome(
          control::ControlOutcome::failure(make_envelope("op-2"), failure)));
  ASSERT_FALSE(denied.ok());
  EXPECT_EQ(denied.error->code, "capability.denied");
  EXPECT_EQ(denied.error->category, "capability");
  EXPECT_TRUE(host::host_outcome_is_terminal(denied));
}

TEST(HostProtocol, OutcomeDecodeRequiresExactShape) {
  EXPECT_THROW(host::decode_host_op_outcome({'[', ']'}),
               control::ControlEnvelopeError);
  // Missing traceId.
  const std::string document = nlohmann::json{
      {"id", "op-9"},
      {"result",
       nlohmann::json::object()}}.dump();
  EXPECT_THROW(host::decode_host_op_outcome(
                   std::vector<std::uint8_t>(document.begin(), document.end())),
               control::ControlEnvelopeError);
}

TEST(HostProtocol, NonTerminalOutcomesKeepOperationsOutstanding) {
  host::HostOperationResult consent;
  consent.id = "op-3";
  consent.trace_id = "trace-op-3";
  host::HostOperationError error;
  error.code = "consent.required";
  error.category = "capability";
  error.message = "consent required";
  consent.error = error;
  EXPECT_FALSE(host::host_outcome_is_terminal(consent));

  host::HostOperationResult watch_item;
  watch_item.id = "op-4";
  watch_item.trace_id = "trace-op-4";
  watch_item.result = {{"subscriptionId", "sub-1"}, {"kind", "snapshot"}};
  EXPECT_FALSE(host::host_outcome_is_terminal(watch_item));
}

TEST(HostProtocol, HeartbeatFramesRoundTrip) {
  const avui::IpcFrame ping =
      host::make_host_heartbeat_frame(IpcMessageType::Ping, 42, 1000);
  EXPECT_EQ(ping.type, IpcMessageType::Ping);
  EXPECT_EQ(host::decode_host_heartbeat_nonce(ping), 42u);
  const avui::IpcFrame pong =
      host::make_host_heartbeat_frame(IpcMessageType::Pong, 42, 1005);
  EXPECT_EQ(host::decode_host_heartbeat_nonce(pong), 42u);
  // Schema confusion is rejected.
  const avui::IpcFrame confused{0, IpcMessageType::Ping, pong.payload};
  EXPECT_THROW(host::decode_host_heartbeat_nonce(confused),
               avui::IpcCodecError);
}

TEST(HostProtocol, GrantCapabilitiesMapOntoOfferedSet) {
  const std::vector<std::string> all = host::host_all_grant_capabilities();
  EXPECT_FALSE(all.empty());
  const auto grants = host::host_grants_from_capabilities(
      {"grant:tree.read", "grant:input.inject", "unrelated"}, all);
  ASSERT_EQ(grants.size(), 2u);
  EXPECT_EQ(grants[0].identifier, control::GrantId::TreeRead);
  EXPECT_EQ(grants[0].qualifier, "*");
  EXPECT_EQ(grants[1].identifier, control::GrantId::InputInject);
  // Not offered -> not granted.
  EXPECT_TRUE(host::host_grants_from_capabilities({"grant:tree.read"},
                                                  {"grant:state.read"})
                  .empty());
}

} // namespace

// Protocol corpus generator for the pure-Go host-mode client
// (bindings/go-host). Encodes the frozen H1 wire artifacts with the C++
// reference implementation (cpp/src/runtime/ipc.cpp framing,
// cpp/src/host/protocol.cpp HOST_OP payloads) and records the exact bytes
// so the Go codec can prove byte parity. This tool is test tooling only;
// it is not part of the Go module's runtime (which is pure Go, no cgo).
//
// Build/run via scripts/gen-corpus.sh.
#include <cstdint>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/dispatcher.hpp>
#include <avui/control/envelope.hpp>
#include <avui/host/protocol.hpp>
#include <avui/runtime/ipc.hpp>

namespace {

std::string hex_of(const std::vector<std::uint8_t> &bytes) {
  static const char *digits = "0123456789abcdef";
  std::string out;
  out.reserve(bytes.size() * 2);
  for (const std::uint8_t byte : bytes) {
    out.push_back(digits[byte >> 4u]);
    out.push_back(digits[byte & 0x0fu]);
  }
  return out;
}

void add_case(nlohmann::json &cases, std::string name, std::string kind,
              const avui::IpcFrame &frame, nlohmann::json fields) {
  cases.push_back({{"name", std::move(name)},
                   {"kind", std::move(kind)},
                   {"payload_hex", hex_of(frame.payload)},
                   {"frame_hex", hex_of(avui::encode_ipc_frame(frame))},
                   {"fields", std::move(fields)}});
}

avui::IpcHello sample_hello() {
  avui::IpcHello hello;
  hello.role = avui::IpcPeerRole::HostClient;
  hello.peer_id = "go-host-test";
  hello.pid = 4242;
  hello.protocol = avui::host::kHostProtocolVersion;
  hello.capabilities = {"codec:json", "grant:state.read", "grant:tree.read"};
  return hello;
}

avui::control::ControlEnvelope sample_envelope() {
  avui::control::ControlEnvelope envelope;
  envelope.id = "op-0001";
  envelope.method = "inspect";
  envelope.target = "avui://app/demo";
  envelope.arguments = nlohmann::json::object();
  envelope.trace_id = "trace-0001";
  return envelope;
}

avui::control::ControlEnvelope sample_envelope_full() {
  avui::control::ControlEnvelope envelope;
  envelope.id = "op-0002";
  envelope.method = "property.set";
  envelope.target = "avui://app/demo/view/main/widget/root";
  envelope.arguments = {{"name", "enabled"}, {"value", true}};
  envelope.trace_id = "trace-0002";
  envelope.capability_token = "cap-token-abc";
  envelope.session_id = "host-go-host-test";
  envelope.timeout_ms = 5000;
  envelope.cancellation_token = "cancel-0002";
  envelope.idempotency_key = "idem-0002";
  return envelope;
}

} // namespace

int main(int argc, char **argv) {
  if (argc != 2) {
    std::cerr << "usage: gencorpus <output.json>\n";
    return 2;
  }
  nlohmann::json cases = nlohmann::json::array();

  // HELLO / WELCOME negotiation (Schema 4.1 handshake, host mode).
  const avui::IpcHello hello = sample_hello();
  add_case(cases, "hello", "hello",
           {0, avui::IpcMessageType::Hello,
            avui::encode_ipc_json(avui::ipc_hello_to_json(hello))},
           {{"role", "host-client"},
            {"peer_id", hello.peer_id},
            {"pid", hello.pid},
            {"protocol", "1.0"},
            {"capabilities", hello.capabilities}});

  avui::IpcHandshakeConfig config;
  config.protocol = avui::host::kHostProtocolVersion;
  config.capabilities = {"codec:json", "grant:state.read", "grant:tree.read"};
  config.run_id = "corpus-run";
  config.theme_digest = "none";
  const avui::IpcWelcome welcome = avui::negotiate_ipc_hello(hello, config);
  add_case(cases, "welcome", "welcome",
           {0, avui::IpcMessageType::Welcome,
            avui::encode_ipc_json(avui::ipc_welcome_to_json(welcome))},
           {{"protocol", "1.0"},
            {"codec", "json"},
            {"compression", welcome.compression},
            {"run_id", welcome.run_id},
            {"theme_digest", welcome.theme_digest},
            {"capabilities", welcome.capabilities}});

  // Heartbeats (avui.ipc.ping/v1, avui.ipc.pong/v1).
  add_case(cases, "ping", "ping",
           avui::host::make_host_heartbeat_frame(avui::IpcMessageType::Ping,
                                                 0xdeadbeef, 1234567890),
           {{"nonce", 0xdeadbeef}, {"ts_ms", 1234567890}});
  add_case(cases, "pong", "pong",
           avui::host::make_host_heartbeat_frame(avui::IpcMessageType::Pong,
                                                 9001, 1234567999),
           {{"nonce", 9001}, {"ts_ms", 1234567999}});

  // Transport error frame (avui.ipc.error/v1).
  add_case(cases, "error", "error",
           avui::make_ipc_error_frame(
               {avui::IpcErrorCode::OversizeFrame, true}),
           {{"kind", "oversize-frame"}, {"fatal", true}});

  // EVENT of the existing display/input protocol.
  const nlohmann::json event_payload = {
      {"$schema", "avui.ipc.event/v1"},
      {"channel", "input"},
      {"record", {{"key", "Enter"}, {"text", "héllo→\t\\\"\u0001"}}}};
  add_case(cases, "event", "event",
           {0, avui::IpcMessageType::Event,
            avui::encode_ipc_json(event_payload)},
           {{"channel", "input"}});

  // HOST_OP request payloads (canonical avui.control/v1 envelope bytes).
  const avui::control::ControlEnvelope envelope = sample_envelope();
  add_case(cases, "hostop-request", "hostop-request",
           {0, avui::IpcMessageType::HostOp,
            avui::host::encode_host_op_request(envelope)},
           {{"id", envelope.id},
            {"method", envelope.method},
            {"target", envelope.target},
            {"traceId", envelope.trace_id}});

  const avui::control::ControlEnvelope full = sample_envelope_full();
  add_case(cases, "hostop-request-full", "hostop-request",
           {0, avui::IpcMessageType::HostOp,
            avui::host::encode_host_op_request(full)},
           {{"id", full.id},
            {"method", full.method},
            {"target", full.target},
            {"traceId", full.trace_id},
            {"capabilityToken", *full.capability_token},
            {"sessionId", *full.session_id},
            {"timeoutMs", *full.timeout_ms},
            {"cancellationToken", *full.cancellation_token},
            {"idempotencyKey", *full.idempotency_key}});

  // HOST_OP outcome payloads (Schema 11.1 outcome documents).
  const nlohmann::json inspect_result = {
      {"address", "avui://app/demo"},
      {"kind", "app"},
      {"name", "demo"},
      {"views", nlohmann::json::array({"main"})}};
  add_case(cases, "hostop-outcome-success", "hostop-outcome",
           {0, avui::IpcMessageType::HostOp,
            avui::host::encode_host_op_outcome(
                avui::control::ControlOutcome::success(envelope,
                                                       inspect_result))},
           {{"id", envelope.id}, {"traceId", envelope.trace_id}});

  avui::control::StructuredControlError failure;
  failure.code = avui::control::ControlErrorCode::CapabilityDenied;
  failure.category = "capability";
  failure.retryable = false;
  failure.message = "operation 'property.set' requires grant property.write";
  failure.context = nlohmann::json{{"grant", "property.write"}};
  add_case(cases, "hostop-outcome-error", "hostop-outcome",
           {0, avui::IpcMessageType::HostOp,
            avui::host::encode_host_op_outcome(
                avui::control::ControlOutcome::failure(full, failure))},
           {{"id", full.id}, {"traceId", full.trace_id}});

  // Non-terminal stream item: a watch result carrying subscriptionId.
  const nlohmann::json watch_item = {{"subscriptionId", "sub-1"},
                                     {"revision", 7},
                                     {"value", {{"x", 1}}}};
  add_case(cases, "hostop-outcome-watch", "hostop-outcome",
           {0, avui::IpcMessageType::HostOp,
            avui::host::encode_host_op_outcome(
                avui::control::ControlOutcome::success(envelope, watch_item))},
           {{"id", envelope.id},
            {"traceId", envelope.trace_id},
            {"terminal", false}});

  // host.lost projection (AVUI-ABI-016).
  add_case(cases, "host-lost", "host-lost", {0, avui::IpcMessageType::Error, {}},
           nlohmann::json(avui::host::host_lost_error("child exited").to_json()));

  std::ofstream out(argv[1]);
  out << nlohmann::json{{"schema", "avui.go-host.corpus/v1"},
                        {"protocol", "1.0"},
                        {"cases", std::move(cases)}}
             .dump(2)
      << '\n';
  return 0;
}

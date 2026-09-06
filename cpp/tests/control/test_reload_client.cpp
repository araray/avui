// Focused tests for the explicit-endpoint `config.reload` client
// (ADR-0002 D2/D3/D6/D10). CMake registration is a recorded integration
// delta (I02).
#include <avui/control/reload_client.hpp>

#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include <avui/runtime/ipc.hpp>

namespace avui::control {
namespace {

const char *kDocumentJson = R"({
  "schema": "avui.app/v1",
  "application": {"id": "com.example.demo", "name": "Demo"},
  "settings": {"target_fps": 30}
})";

// A syntactically valid envelope for response-id mismatch tests.
ConfigReloadEnvelope make_envelope_for_response(std::string id) {
  ConfigReloadEnvelope envelope;
  envelope.id = std::move(id);
  envelope.target = "avui://app/demo";
  envelope.trace_id = "trace-" + envelope.id;
  envelope.arguments.document = nlohmann::json::object();
  envelope.arguments.document_digest = "sha256:" + std::string(64, '0');
  envelope.capability_token = "capt";
  return envelope;
}

nlohmann::json applied_result() {
  return {{"generation", 12},
          {"outcome", "applied"},
          {"applied", nlohmann::json::array(
                          {nlohmann::json{{"path", "settings.target_fps"},
                                          {"action", "updated"},
                                          {"classification", "live-safe"},
                                          {"detail", "60 -> 30"}}})},
          {"rejected", nlohmann::json::array()},
          {"diagnostics", nlohmann::json::array()}};
}

nlohmann::json rejected_result() {
  return {{"generation", 12},
          {"outcome", "rejected"},
          {"applied", nlohmann::json::array()},
          {"rejected", nlohmann::json::array({nlohmann::json{
                           {"path", "persistence.mode"},
                           {"action", "added"},
                           {"classification", "restart-required"},
                           {"detail", "(redacted)"}}})},
          {"diagnostics", nlohmann::json::array()}};
}

ConfigReloadError wire_error(std::string code, std::string message,
                             std::string category = "protocol") {
  ConfigReloadError error;
  error.code = std::move(code);
  error.category = std::move(category);
  error.retryable = false;
  error.message = std::move(message);
  return error;
}

nlohmann::json response_document(ConfigReloadOutcome outcome) {
  return outcome.to_json();
}

std::string frame_response(const nlohmann::json &document) {
  const std::vector<std::uint8_t> bytes = frame_config_reload_request(document);
  return std::string(bytes.begin(), bytes.end());
}

std::string frame_response(ConfigReloadOutcome outcome) {
  return frame_response(outcome.to_json());
}

// Loopback transport: one server callback receives the framed request and
// returns the framed response. Records every step for the assertions.
class LoopbackTransport final : public ConfigReloadTransport {
public:
  using Handler = std::function<std::string(const std::string &framed)>;

  explicit LoopbackTransport(Handler handler) : handler_(std::move(handler)) {}

  void connect(const std::string &endpoint) override {
    connected_endpoint_ = endpoint;
    connects_ += 1;
    if (connect_failure_) {
      throw ConfigReloadTransportError(ConfigReloadClientStep::Connect,
                                       "connect refused by test transport");
    }
    if (handshake_failure_) {
      throw ConfigReloadTransportError(ConfigReloadClientStep::Handshake,
                                       "handshake refused by test transport");
    }
  }

  std::string request(std::string_view framed_request,
                      std::uint32_t timeout_ms) override {
    requested_timeouts_.push_back(timeout_ms);
    transmitted_ += 1;
    if (timeout_failure_) {
      throw ConfigReloadTransportError(ConfigReloadClientStep::Transmit,
                                       "transport timeout");
    }
    return handler_(std::string(framed_request));
  }

  void close() noexcept override { closed_ += 1; }

  std::string connected_endpoint_;
  std::size_t connects_ = 0;
  std::size_t transmitted_ = 0;
  std::size_t closed_ = 0;
  std::vector<std::uint32_t> requested_timeouts_;
  bool connect_failure_ = false;
  bool handshake_failure_ = false;
  bool timeout_failure_ = false;

private:
  Handler handler_;
};

ConfigReloadClientRequest make_request() {
  ConfigReloadClientRequest request;
  request.app = "demo";
  request.document = nlohmann::json::parse(kDocumentJson);
  return request;
}

ConfigReloadClientOptions make_options() {
  ConfigReloadClientOptions options;
  options.endpoint = "/tmp/demo.control.sock";
  options.request_id = "reload-7";
  options.trace_id = "trace-reload-7";
  return options;
}

ConfigReloadClientResult run_client(LoopbackTransport &transport) {
  return reload_via_endpoint(transport, make_request(), make_options());
}

} // namespace

// --- request construction ---

TEST(ConfigReloadClientRequest, BuildsExactEnvelopeWithDigestBinding) {
  const ConfigReloadClientRequest request = make_request();
  const nlohmann::json envelope =
      build_config_reload_request(request, "reload-7", "trace-reload-7");
  EXPECT_EQ(envelope["envelope"], "avui.control/v1");
  EXPECT_EQ(envelope["method"], "config.reload");
  EXPECT_EQ(envelope["target"], "avui://app/demo");
  EXPECT_EQ(envelope["id"], "reload-7");
  EXPECT_EQ(envelope["traceId"], "trace-reload-7");
  EXPECT_EQ(envelope["sessionId"], "internal");
  EXPECT_EQ(envelope["arguments"]["document"], request.document);
  EXPECT_EQ(envelope["arguments"]["documentDigest"],
            config_reload_document_digest(request.document));
  EXPECT_EQ(envelope["arguments"]["allow"]["providerRestart"], false);
  EXPECT_EQ(envelope["arguments"]["allow"]["viewRebuild"], false);

  ConfigReloadClientRequest allowed_request = make_request();
  allowed_request.allow_provider_restart = true;
  allowed_request.allow_view_rebuild = true;
  const nlohmann::json allowed_envelope =
      build_config_reload_request(allowed_request, "reload-8", "trace-8");
  EXPECT_EQ(allowed_envelope["arguments"]["allow"]["providerRestart"], true);
  EXPECT_EQ(allowed_envelope["arguments"]["allow"]["viewRebuild"], true);
}

TEST(ConfigReloadClientRequest, DeterministicBytes) {
  const ConfigReloadClientRequest request = make_request();
  const nlohmann::json first =
      build_config_reload_request(request, "reload-7", "trace-reload-7");
  const nlohmann::json second =
      build_config_reload_request(request, "reload-7", "trace-reload-7");
  EXPECT_EQ(first.dump(), second.dump());
  const std::vector<std::uint8_t> framed_first =
      frame_config_reload_request(first);
  const std::vector<std::uint8_t> framed_second =
      frame_config_reload_request(second);
  EXPECT_EQ(framed_first, framed_second);
}

TEST(ConfigReloadClientRequest, RejectsInvalidInputs) {
  ConfigReloadClientRequest request = make_request();
  request.app = "avui://app/demo";
  EXPECT_THROW(build_config_reload_request(request, "id", "trace"),
               ControlEnvelopeError);
  request.app = "demo";
  request.document = nlohmann::json::array({1});
  EXPECT_THROW(build_config_reload_request(request, "id", "trace"),
               ControlEnvelopeError);
}

TEST(ConfigReloadClientRequest, FramesSchema41HostOp) {
  const ConfigReloadClientRequest request = make_request();
  const std::vector<std::uint8_t> framed = frame_config_reload_request(
      build_config_reload_request(request, "reload-7", "trace-reload-7"));
  IpcFrameDecoder decoder(kConfigReloadMaxEnvelopeBytes);
  const IpcDecodeBatch batch = decoder.feed(framed);
  ASSERT_EQ(batch.frames.size(), 1);
  EXPECT_EQ(batch.frames.front().type, IpcMessageType::HostOp);
  const nlohmann::json decoded = decode_ipc_json(batch.frames.front().payload);
  EXPECT_EQ(decoded["method"], "config.reload");
}

// --- result validation ---

TEST(ConfigReloadResultValidation, AcceptsExactShape) {
  EXPECT_NO_THROW(validate_config_reload_result(applied_result()));
  EXPECT_NO_THROW(validate_config_reload_result(rejected_result()));
}

TEST(ConfigReloadResultValidation, RejectsUnknownAndMalformed) {
  nlohmann::json result = applied_result();
  result["extra"] = 1;
  EXPECT_THROW(validate_config_reload_result(result), ControlEnvelopeError);
  result = applied_result();
  result.erase("generation");
  EXPECT_THROW(validate_config_reload_result(result), ControlEnvelopeError);
  result = applied_result();
  result["outcome"] = "failed";
  EXPECT_THROW(validate_config_reload_result(result), ControlEnvelopeError);
  result = applied_result();
  result["applied"][0]["classification"] = "maybe-safe";
  EXPECT_THROW(validate_config_reload_result(result), ControlEnvelopeError);
  result = applied_result();
  result["applied"][0]["path"] = std::string(2048, 'x');
  EXPECT_THROW(validate_config_reload_result(result), ControlEnvelopeError);
}

// --- end-to-end over the loopback transport ---

TEST(ConfigReloadClient, AppliedOutcomeExitsZero) {
  LoopbackTransport transport([](const std::string &framed) {
    IpcFrameDecoder decoder(kConfigReloadMaxEnvelopeBytes);
    const IpcDecodeBatch batch = decoder.feed(framed);
    EXPECT_EQ(batch.frames.size(), 1);
    const nlohmann::json request =
        decode_ipc_json(batch.frames.front().payload);
    EXPECT_EQ(request["method"], "config.reload");
    return frame_response(ConfigReloadOutcome::success(
        decode_config_reload_envelope(request), applied_result()));
  });
  const ConfigReloadClientResult result = run_client(transport);
  EXPECT_EQ(result.exit_code, 0);
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::None);
  ASSERT_TRUE(result.outcome.has_value());
  EXPECT_EQ(*result.outcome, "applied");
  ASSERT_TRUE(result.result.has_value());
  EXPECT_EQ(result.result->at("generation"), 12);
  EXPECT_EQ(result.trace_id, "trace-reload-7");
  EXPECT_EQ(result.resolved_endpoint, "/tmp/demo.control.sock");
  EXPECT_EQ(transport.connects_, 1);
  EXPECT_EQ(transport.closed_, 1);
}

TEST(ConfigReloadClient, RejectedOutcomeExitsOne) {
  LoopbackTransport transport([](const std::string &framed) {
    IpcFrameDecoder decoder(kConfigReloadMaxEnvelopeBytes);
    const IpcDecodeBatch batch = decoder.feed(framed);
    const nlohmann::json request =
        decode_ipc_json(batch.frames.front().payload);
    return frame_response(ConfigReloadOutcome::success(
        decode_config_reload_envelope(request), rejected_result()));
  });
  const ConfigReloadClientResult result = run_client(transport);
  EXPECT_EQ(result.exit_code, 1);
  ASSERT_TRUE(result.outcome.has_value());
  EXPECT_EQ(*result.outcome, "rejected");
}

TEST(ConfigReloadClient, MapsServerErrorsToStableExits) {
  struct Case {
    ConfigReloadError error;
    int exit_code;
  };
  const std::vector<Case> cases = {
      {wire_error("validation.failed", "candidate rejected by the pipeline"),
       1},
      {wire_error(
           "config.reload.failed",
           "reload delta failed during application; instance state restored",
           "config"),
       1},
      {wire_error("validation.failed",
                  "control operation 'config.reload' has no installed handler"),
       2},
      {wire_error("capability.denied", "control session cannot reload"), 2},
      {wire_error("operation.timeout",
                  "control operation exceeded its timeout"),
       2},
      {wire_error("operation.cancelled", "config.reload cancelled"), 2},
      {wire_error("envelope.unsupported-version", "unsupported envelope"), 2},
      {wire_error("consent.denied", "operator consent was not granted",
                  "capability"),
       2},
  };
  for (const Case &selected : cases) {
    LoopbackTransport transport([&selected](const std::string &framed) {
      IpcFrameDecoder decoder(kConfigReloadMaxEnvelopeBytes);
      const IpcDecodeBatch batch = decoder.feed(framed);
      const nlohmann::json request =
          decode_ipc_json(batch.frames.front().payload);
      return frame_response(ConfigReloadOutcome::failure(
          decode_config_reload_envelope(request), selected.error));
    });
    const ConfigReloadClientResult result = run_client(transport);
    EXPECT_EQ(result.exit_code, selected.exit_code)
        << "code " << selected.error.code;
    EXPECT_EQ(result.failing_step, ConfigReloadClientStep::None);
    ASSERT_TRUE(result.error.has_value());
    EXPECT_EQ(result.error->code, selected.error.code);
    EXPECT_EQ(result.diagnostic, selected.error.message);
  }
}

TEST(ConfigReloadClient, MalformedResponsesExitTwoAtDecode) {
  struct Case {
    std::string label;
    nlohmann::json response;
  };
  std::vector<Case> cases;
  // A frame payload must be a Schema 4.1 JSON object; a response object
  // without the required fields still exercises the decode step.
  cases.push_back({"missing-id", nlohmann::json::object()});
  cases.push_back(
      {"id-mismatch", ConfigReloadOutcome::success(
                          make_envelope_for_response("other"), applied_result())
                          .to_json()});
  cases.push_back({"missing-outcome",
                   {{"id", "reload-7"},
                    {"traceId", "trace-reload-7"},
                    {"result", {{"generation", 1}}}}});
  cases.push_back({"both-result-and-error",
                   {{"id", "reload-7"},
                    {"traceId", "trace-reload-7"},
                    {"result", applied_result()},
                    {"error",
                     {{"code", "validation.failed"},
                      {"category", "protocol"},
                      {"retryable", false},
                      {"message", "x"}}}}});
  for (const Case &selected : cases) {
    LoopbackTransport transport([&selected](const std::string &) {
      return frame_response(selected.response);
    });
    const ConfigReloadClientResult result = run_client(transport);
    EXPECT_EQ(result.exit_code, 2) << selected.label;
    EXPECT_EQ(result.failing_step, ConfigReloadClientStep::Decode)
        << selected.label;
  }
  // Not one HOST_OP frame.
  LoopbackTransport garbage([](const std::string &) { return "\x01\x02\x03"; });
  const ConfigReloadClientResult garbage_result = run_client(garbage);
  EXPECT_EQ(garbage_result.exit_code, 2);
  EXPECT_EQ(garbage_result.failing_step, ConfigReloadClientStep::Decode);
}

// --- transport and usage faults (D10 exit 2) ---

TEST(ConfigReloadClient, FaultsNameTheFailingStep) {
  LoopbackTransport connect_fault([](const std::string &) { return ""; });
  connect_fault.connect_failure_ = true;
  ConfigReloadClientResult result = run_client(connect_fault);
  EXPECT_EQ(result.exit_code, 2);
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::Connect);

  LoopbackTransport handshake_fault([](const std::string &) { return ""; });
  handshake_fault.handshake_failure_ = true;
  result = run_client(handshake_fault);
  EXPECT_EQ(result.exit_code, 2);
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::Handshake);

  LoopbackTransport timeout_fault([](const std::string &) { return ""; });
  timeout_fault.timeout_failure_ = true;
  result = run_client(timeout_fault);
  EXPECT_EQ(result.exit_code, 2);
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::Transmit);
}

TEST(ConfigReloadClient, RequiresExplicitEndpointAndRefusesRemote) {
  ConfigReloadClientOptions options = make_options();
  options.endpoint.clear();
  LoopbackTransport transport([](const std::string &) { return ""; });
  ConfigReloadClientResult result =
      reload_via_endpoint(transport, make_request(), options);
  EXPECT_EQ(result.exit_code, 2);
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::Resolve);
  EXPECT_EQ(transport.connects_, 0); // no ambient discovery, no contact

  options.endpoint = "tcp://controller.internal:7443";
  result = reload_via_endpoint(transport, make_request(), options);
  EXPECT_EQ(result.exit_code, 2);
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::Resolve);
  EXPECT_EQ(transport.connects_, 0);

  ConfigReloadClientRequest request = make_request();
  request.app.clear();
  options.endpoint = "/tmp/demo.control.sock";
  result = reload_via_endpoint(transport, request, options);
  EXPECT_EQ(result.exit_code, 2);
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::Resolve);
  EXPECT_EQ(transport.connects_, 0);
}

TEST(ConfigReloadClient, LocalValidationFailureNeverTransmits) {
  ConfigReloadClientOptions options = make_options();
  int validations = 0;
  options.local_validate = [&validations](const nlohmann::json &) {
    validations += 1;
    throw std::runtime_error("AVC-SCHEMA-NAME unknown key 'settings2'");
  };
  LoopbackTransport transport([](const std::string &) { return ""; });
  const ConfigReloadClientResult result =
      reload_via_endpoint(transport, make_request(), options);
  EXPECT_EQ(result.exit_code, 1); // content failure, nothing was sent
  EXPECT_EQ(result.failing_step, ConfigReloadClientStep::None);
  EXPECT_NE(result.diagnostic.find("unknown key"), std::string::npos);
  EXPECT_EQ(validations, 1);
  EXPECT_EQ(transport.connects_, 0);
  EXPECT_EQ(transport.transmitted_, 0);
}

TEST(ConfigReloadClient, TimeoutIsClampedToOperationBounds) {
  LoopbackTransport transport([](const std::string &) {
    return frame_response(ConfigReloadOutcome::success(
        decode_config_reload_envelope(build_config_reload_request(
            make_request(), "reload-7", "trace-reload-7")),
        applied_result()));
  });
  ConfigReloadClientOptions options = make_options();
  options.timeout_ms = 1;
  (void)reload_via_endpoint(transport, make_request(), options);
  ASSERT_EQ(transport.requested_timeouts_.size(), 1);
  EXPECT_EQ(transport.requested_timeouts_[0], kConfigReloadMinimumTimeoutMs);

  options.timeout_ms = 10'000'000;
  (void)reload_via_endpoint(transport, make_request(), options);
  EXPECT_EQ(transport.requested_timeouts_[1], kConfigReloadMaximumTimeoutMs);

  options.timeout_ms = 45'000;
  (void)reload_via_endpoint(transport, make_request(), options);
  EXPECT_EQ(transport.requested_timeouts_[2], 45'000);
}

} // namespace avui::control

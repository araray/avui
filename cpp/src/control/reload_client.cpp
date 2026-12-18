// Explicit-endpoint `config.reload` client (ADR-0002 D2/D3/D6/D10). See
// reload_client.hpp for the contract.
#include <avui/control/reload_client.hpp>

#include <algorithm>
#include <set>
#include <stdexcept>
#include <utility>

#include <avui/persistence/snapshot.hpp>
#include <avui/runtime/ipc.hpp>
#include <avui/text/utf8.hpp>

namespace avui::control {
namespace {

constexpr std::size_t kMaxTextScalars = 1024;
constexpr std::size_t kMaxResponseBytes = kConfigReloadMaxEnvelopeBytes;

[[noreturn]] void envelope_fail(ControlErrorCode code,
                                const std::string &message) {
  throw ControlEnvelopeError(code, message);
}

std::string sanitize_diagnostic(std::string value) {
  for (char &character : value) {
    if (character == '\n' || character == '\r' || character == '\0') {
      character = ' ';
    }
  }
  if (!text::is_valid_utf8(value)) {
    return "unusable diagnostic text";
  }
  if (text::decode_to_utf32(value).size() > kMaxTextScalars) {
    value = value.substr(0, kMaxTextScalars);
  }
  return value;
}

struct ParsedResponse {
  std::string id;
  std::string trace_id;
  std::optional<nlohmann::json> result;
  std::optional<ConfigReloadError> error;
};

// Decode one response: exactly `{id, traceId, result}` or
// `{id, traceId, error}` with the closed error shape.
ParsedResponse parse_response(const nlohmann::json &document,
                              std::string_view request_id) {
  if (!document.is_object()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload response must be an object");
  }
  ParsedResponse parsed;
  const auto id = document.find("id");
  const auto trace = document.find("traceId");
  if (id == document.end() || !id->is_string() || trace == document.end() ||
      !trace->is_string()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload response requires id and traceId");
  }
  parsed.id = id->get<std::string>();
  parsed.trace_id = trace->get<std::string>();
  if (parsed.id != request_id) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload response id does not match the request");
  }
  const auto result = document.find("result");
  const auto error = document.find("error");
  if (result != document.end() && !result->is_null()) {
    if (error != document.end() && !error->is_null()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "reload response carries both result and error");
    }
    parsed.result = *result;
    return parsed;
  }
  if (error == document.end() || !error->is_object()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload response requires a result or an error object");
  }
  const nlohmann::json &payload = *error;
  ConfigReloadError decoded;
  const auto code = payload.find("code");
  const auto category = payload.find("category");
  const auto retryable = payload.find("retryable");
  const auto message = payload.find("message");
  if (code == payload.end() || !code->is_string() ||
      category == payload.end() || !category->is_string() ||
      retryable == payload.end() || !retryable->is_boolean() ||
      message == payload.end() || !message->is_string()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload response error is not a structured record");
  }
  decoded.code = code->get<std::string>();
  decoded.category = category->get<std::string>();
  decoded.retryable = retryable->get<bool>();
  decoded.message = message->get<std::string>();
  const auto context = payload.find("context");
  if (context != payload.end() && !context->is_null()) {
    if (!context->is_object()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "reload response error context must be an object");
    }
    decoded.context = *context;
  }
  decoded.validate();
  parsed.error = std::move(decoded);
  return parsed;
}

void validate_change_entry(const nlohmann::json &entry) {
  if (!entry.is_object()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "change report entry must be an object");
  }
  static const std::set<std::string> keys = {"path", "action", "classification",
                                             "detail"};
  std::size_t matched = 0;
  for (auto field = entry.begin(); field != entry.end(); ++field) {
    if (keys.count(field.key()) == 0) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "change report entry contains an unknown field");
    }
    ++matched;
    if (!field->is_string()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "change report entry fields must be text");
    }
  }
  if (matched < 3 || !entry.contains("path") || !entry.contains("action") ||
      !entry.contains("classification")) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "change report entry requires path, action, classification");
  }
  if (entry.at("path").get<std::string>().size() > kConfigReloadMaxPathBytes) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "change report path exceeds its byte bound");
  }
  static const std::set<std::string> classes = {
      "live-safe", "provider-restart", "view-rebuild", "restart-required"};
  if (classes.count(entry.at("classification").get<std::string>()) == 0) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "change report classification is unknown");
  }
}

int exit_for_error(const ConfigReloadError &error) {
  // D10 exit mapping. A peer too old to know the operation answers
  // validation.failed with the closed-method diagnostic; that is an
  // environment fault, not a content failure.
  if (error.code == "validation.failed") {
    return error.message.find("has no installed handler") != std::string::npos
               ? 2
               : 1;
  }
  if (error.code == "config.reload.failed") {
    // Rolled back: the instance is unchanged and retry after correction is
    // meaningful, so this is a content failure, not an environment fault.
    return 1;
  }
  // Denials, consent outcomes, timeouts, cancellation, unresolvable
  // targets, and unsupported envelope versions are usage/environment
  // faults (AVUI-CLI-003's exit-2 class).
  return 2;
}

struct TransportGuard {
  ConfigReloadTransport &transport;
  ~TransportGuard() { transport.close(); }
};

} // namespace

const char *to_string(ConfigReloadClientStep step) noexcept {
  switch (step) {
  case ConfigReloadClientStep::None:
    return "none";
  case ConfigReloadClientStep::Resolve:
    return "resolve";
  case ConfigReloadClientStep::Connect:
    return "connect";
  case ConfigReloadClientStep::Handshake:
    return "handshake";
  case ConfigReloadClientStep::Transmit:
    return "transmit";
  case ConfigReloadClientStep::Decode:
    return "decode";
  }
  return "none";
}

ConfigReloadTransportError::ConfigReloadTransportError(
    ConfigReloadClientStep step, std::string message)
    : Error(std::move(message), [&] {
        Error::Options options;
        options.code = "config.reload.failed";
        options.category = ErrorCategory::Protocol;
        return options;
    }()), step_(step) {}

nlohmann::json
build_config_reload_request(const ConfigReloadClientRequest &request,
                            std::string_view id, std::string_view trace_id) {
  if (request.app.empty() || request.app.find('/') != std::string::npos) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "reload request requires a bare application id");
  }
  validate_config_reload_document(request.document);
  nlohmann::json arguments = {
      {"document", request.document},
      {"documentDigest", config_reload_document_digest(request.document)}};
  arguments["allow"] = {{"providerRestart", request.allow_provider_restart},
                        {"viewRebuild", request.allow_view_rebuild}};
  return {{"envelope", std::string(kControlEnvelope)},
          {"id", std::string(id)},
          {"method", std::string(kConfigReloadMethod)},
          {"target", "avui://app/" + request.app},
          {"arguments", std::move(arguments)},
          {"capabilityToken", "internal"},
          {"traceId", std::string(trace_id)},
          {"sessionId", "internal"},
          {"timeoutMs", kConfigReloadDefaultTimeoutMs}};
}

std::vector<std::uint8_t>
frame_config_reload_request(const nlohmann::json &envelope_document) {
  IpcFrame frame;
  frame.type = IpcMessageType::HostOp;
  // Schema 4.1 payloads carry their own non-empty `$schema` identifier; the
  // member is additive and ignored by every `avui.control/v1` decoder.
  nlohmann::json payload = envelope_document;
  if (payload.find("$schema") == payload.end()) {
    payload["$schema"] = std::string(kControlEnvelope);
  }
  frame.payload = encode_ipc_json(payload, kConfigReloadMaxEnvelopeBytes);
  return encode_ipc_frame(frame, kConfigReloadMaxEnvelopeBytes);
}

void validate_config_reload_result(const nlohmann::json &result) {
  if (!result.is_object()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "ConfigReloadResult must be an object");
  }
  static const std::set<std::string> keys = {"generation", "outcome", "applied",
                                             "rejected", "diagnostics"};
  for (auto field = result.begin(); field != result.end(); ++field) {
    if (keys.count(field.key()) == 0) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "ConfigReloadResult contains an unknown field");
    }
  }
  for (const std::string_view required :
       {"generation", "outcome", "applied", "rejected", "diagnostics"}) {
    if (!result.contains(std::string(required))) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "ConfigReloadResult is missing '" + std::string(required) +
                        "'");
    }
  }
  if (!result.at("generation").is_number_unsigned() &&
      !result.at("generation").is_number_integer()) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "ConfigReloadResult generation must be a uint64");
  }
  if (result.at("generation").is_number_integer() &&
      result.at("generation").get<std::int64_t>() < 0) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "ConfigReloadResult generation must be a uint64");
  }
  const std::string outcome = result.at("outcome").get<std::string>();
  if (outcome != "applied" && outcome != "rejected") {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "ConfigReloadResult outcome must be applied or rejected");
  }
  for (const std::string_view list : {"applied", "rejected"}) {
    if (!result.at(std::string(list)).is_array()) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "ConfigReloadResult change lists must be arrays");
    }
    if (result.at(std::string(list)).size() > kConfigReloadMaxChangeEntries) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "ConfigReloadResult change list exceeds its bound");
    }
    for (const auto &entry : result.at(std::string(list))) {
      validate_change_entry(entry);
    }
  }
  if (!result.at("diagnostics").is_array() ||
      result.at("diagnostics").size() > kConfigReloadMaxDiagnostics) {
    envelope_fail(ControlErrorCode::ValidationFailed,
                  "ConfigReloadResult diagnostics must be a bounded array");
  }
}

ConfigReloadClientResult
reload_via_endpoint(ConfigReloadTransport &transport,
                    const ConfigReloadClientRequest &request,
                    const ConfigReloadClientOptions &options) {
  ConfigReloadClientResult result;
  result.trace_id = options.trace_id;
  TransportGuard guard{transport};

  // Resolve: explicit endpoint only, no ambient discovery (D6).
  if (options.endpoint.empty()) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Resolve;
    result.diagnostic =
        "no control endpoint was provided; reload requires an explicit "
        "--control endpoint or instance-state record";
    return result;
  }
  if (options.endpoint.find("://") != std::string::npos) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Resolve;
    result.diagnostic =
        "control endpoint must be a local socket or named pipe; network "
        "endpoints are never dialed";
    return result;
  }
  if (request.app.empty()) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Resolve;
    result.diagnostic = "reload requires a target application id";
    return result;
  }
  result.resolved_endpoint = options.endpoint;

  // Local validation and envelope construction: nothing is transmitted
  // until the document passed the injected pipeline (D3).
  if (options.local_validate) {
    try {
      options.local_validate(request.document);
    } catch (const std::exception &failure) {
      result.exit_code = 1;
      result.failing_step = ConfigReloadClientStep::None;
      result.diagnostic = sanitize_diagnostic(failure.what());
      return result;
    }
  }
  nlohmann::json envelope_document;
  std::vector<std::uint8_t> framed;
  try {
    envelope_document = build_config_reload_request(request, options.request_id,
                                                    options.trace_id);
    framed = frame_config_reload_request(envelope_document);
  } catch (const ControlEnvelopeError &failure) {
    result.exit_code =
        failure.code() == ControlErrorCode::UnsupportedVersion ? 2 : 1;
    result.failing_step = ConfigReloadClientStep::None;
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  }
  result.trace_id = envelope_document.at("traceId").get<std::string>();

  const std::uint32_t timeout_ms =
      options.timeout_ms < kConfigReloadMinimumTimeoutMs
          ? kConfigReloadMinimumTimeoutMs
      : options.timeout_ms > kConfigReloadMaximumTimeoutMs
          ? kConfigReloadMaximumTimeoutMs
          : options.timeout_ms;

  // Connect (and handshake, per the transport seam).
  try {
    transport.connect(options.endpoint);
  } catch (const ConfigReloadTransportError &failure) {
    result.exit_code = 2;
    result.failing_step = failure.step();
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  } catch (const std::exception &failure) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Connect;
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  }

  // Transmit.
  std::string response;
  try {
    response = transport.request(
        std::string_view(reinterpret_cast<const char *>(framed.data()),
                         framed.size()),
        timeout_ms);
  } catch (const ConfigReloadTransportError &failure) {
    result.exit_code = 2;
    result.failing_step = failure.step();
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  } catch (const std::exception &failure) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Transmit;
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  }

  // Decode: exactly one HOST_OP frame carrying the response envelope.
  nlohmann::json response_document;
  try {
    IpcFrameDecoder decoder(kConfigReloadMaxEnvelopeBytes);
    const IpcDecodeBatch batch = decoder.feed(response);
    if (decoder.fatal() || batch.frames.size() != 1 ||
        batch.frames.front().type != IpcMessageType::HostOp) {
      envelope_fail(ControlErrorCode::ValidationFailed,
                    "reload response is not one HOST_OP frame");
    }
    response_document = decode_ipc_json(batch.frames.front().payload);
  } catch (const std::exception &failure) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Decode;
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  }

  ParsedResponse parsed;
  try {
    parsed = parse_response(response_document,
                            envelope_document.at("id").get<std::string>());
  } catch (const std::exception &failure) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Decode;
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  }
  result.trace_id = parsed.trace_id;

  if (parsed.error) {
    result.exit_code = exit_for_error(*parsed.error);
    result.failing_step = ConfigReloadClientStep::None;
    result.error = std::move(parsed.error);
    result.diagnostic = result.error->message;
    return result;
  }
  try {
    validate_config_reload_result(*parsed.result);
  } catch (const std::exception &failure) {
    result.exit_code = 2;
    result.failing_step = ConfigReloadClientStep::Decode;
    result.diagnostic = sanitize_diagnostic(failure.what());
    return result;
  }
  result.result = std::move(parsed.result);
  result.outcome = result.result->at("outcome").get<std::string>();
  result.exit_code = *result.outcome == "applied" ? 0 : 1;
  result.failing_step = ConfigReloadClientStep::None;
  return result;
}

} // namespace avui::control

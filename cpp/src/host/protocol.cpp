// Out-of-process `avui-host` protocol glue — spec file 11 §12.3.3
// (AVUI-ABI-015/016, AVUI-RUN-024, AVUI-CTL-011).

#include <avui/host/protocol.hpp>

#include <array>
#include <stdexcept>
#include <utility>

namespace avui::host {
namespace {

constexpr std::size_t kMaxReasonBytes = 256;
constexpr std::size_t kMaxOutcomeIdBytes = 256;
constexpr std::size_t kMaxOutcomeTraceBytes = 256;
constexpr std::size_t kMaxOutcomeErrorTextBytes = 16 * 1024;

std::string bounded(std::string_view value, std::size_t max_bytes) {
  std::string out(value.substr(0, max_bytes));
  return out;
}

[[noreturn]] void fail_outcome(const std::string &message) {
  throw control::ControlEnvelopeError(
      control::ControlErrorCode::ValidationFailed, message);
}

const std::string &require_string(const nlohmann::json &document,
                                  const char *key, std::size_t max_bytes) {
  const auto it = document.find(key);
  if (it == document.end() || !it->is_string() ||
      it->get_ref<const std::string &>().empty() ||
      it->get_ref<const std::string &>().size() > max_bytes) {
    fail_outcome(std::string("host outcome field '") + key +
                 "' is missing or out of domain");
  }
  return it->get_ref<const std::string &>();
}

struct GrantCapability {
  const char *capability;
  control::GrantId grant;
};

constexpr std::array<GrantCapability, 13> kGrantCapabilities{{
    {"grant:tree.read", control::GrantId::TreeRead},
    {"grant:state.read", control::GrantId::StateRead},
    {"grant:command.invoke", control::GrantId::CommandInvoke},
    {"grant:property.write", control::GrantId::PropertyWrite},
    {"grant:input.inject", control::GrantId::InputInject},
    {"grant:provider.exec", control::GrantId::ProviderExec},
    {"grant:fs.read", control::GrantId::FsRead},
    {"grant:fs.write", control::GrantId::FsWrite},
    {"grant:net.access", control::GrantId::NetAccess},
    {"grant:secret.reveal", control::GrantId::SecretReveal},
    {"grant:data.export", control::GrantId::DataExport},
    {"grant:lifecycle.control", control::GrantId::LifecycleControl},
    {"grant:approval.manage", control::GrantId::ApprovalManage},
}};

} // namespace

nlohmann::json HostOperationError::to_json() const {
  nlohmann::json output = {{"code", code},
                           {"category", category},
                           {"retryable", retryable},
                           {"message", message}};
  if (context.has_value()) {
    output["context"] = *context;
  }
  return output;
}

nlohmann::json HostOperationResult::to_json() const {
  nlohmann::json output = {{"id", id}, {"traceId", trace_id}};
  if (result.has_value()) {
    output["result"] = *result;
  } else if (error.has_value()) {
    output["error"] = error->to_json();
  }
  return output;
}

HostOperationError host_lost_error(std::string_view reason) {
  HostOperationError error;
  error.code = kHostLostErrorCode;
  error.category = kHostLostErrorCategory;
  error.retryable = false;
  error.message =
      "avui-host connection lost: " + bounded(reason, kMaxReasonBytes);
  return error;
}

bool host_outcome_is_terminal(const HostOperationResult &outcome) {
  if (outcome.error.has_value()) {
    // consent.required is the non-terminal consent notification of the
    // consent-gated flow; every other error retires the operation.
    return outcome.error->code !=
           to_string(control::ControlErrorCode::ConsentRequired);
  }
  if (outcome.result.has_value() && outcome.result->is_object() &&
      outcome.result->contains("subscriptionId")) {
    // Watch stream item; the watch ends with an error outcome or a
    // host-side close.
    return false;
  }
  return true;
}

std::vector<std::uint8_t>
encode_host_op_request(const control::ControlEnvelope &envelope,
                       std::size_t max_bytes) {
  const std::string document =
      control::encode_control_envelope(envelope, max_bytes);
  return std::vector<std::uint8_t>(document.begin(), document.end());
}

control::ControlEnvelope
decode_host_op_request(const std::vector<std::uint8_t> &payload,
                       std::size_t max_bytes) {
  return control::decode_control_envelope(
      std::string_view(reinterpret_cast<const char *>(payload.data()),
                       payload.size()),
      max_bytes);
}

std::vector<std::uint8_t>
encode_host_op_outcome(const control::ControlOutcome &outcome,
                       std::size_t max_bytes) {
  const nlohmann::json document = outcome.to_json();
  const std::string encoded = document.dump();
  if (encoded.size() > max_bytes) {
    fail_outcome("host outcome exceeds the bounded envelope size");
  }
  return std::vector<std::uint8_t>(encoded.begin(), encoded.end());
}

HostOperationResult
decode_host_op_outcome(const std::vector<std::uint8_t> &payload,
                       std::size_t max_bytes) {
  if (payload.size() > max_bytes) {
    fail_outcome("host outcome exceeds the bounded envelope size");
  }
  nlohmann::json document;
  try {
    document = nlohmann::json::parse(payload.begin(), payload.end());
  } catch (const nlohmann::json::exception &) {
    fail_outcome("host outcome is not valid JSON");
  }
  if (!document.is_object()) {
    fail_outcome("host outcome must be a JSON object");
  }
  HostOperationResult outcome;
  outcome.id = require_string(document, "id", kMaxOutcomeIdBytes);
  outcome.trace_id = require_string(document, "traceId", kMaxOutcomeTraceBytes);
  const bool has_result = document.contains("result");
  const bool has_error = document.contains("error");
  if (has_result == has_error) {
    fail_outcome("host outcome requires exactly one of result/error");
  }
  if (has_result) {
    if (!document["result"].is_object()) {
      fail_outcome("host outcome result must be an object");
    }
    outcome.result = document["result"];
    return outcome;
  }
  const nlohmann::json &error_document = document["error"];
  if (!error_document.is_object()) {
    fail_outcome("host outcome error must be an object");
  }
  HostOperationError error;
  error.code =
      require_string(error_document, "code", kMaxOutcomeErrorTextBytes);
  error.category =
      require_string(error_document, "category", kMaxOutcomeErrorTextBytes);
  error.message =
      require_string(error_document, "message", kMaxOutcomeErrorTextBytes);
  const auto retryable = error_document.find("retryable");
  if (retryable == error_document.end() || !retryable->is_boolean()) {
    fail_outcome("host outcome error field 'retryable' is missing");
  }
  error.retryable = retryable->get<bool>();
  const auto context = error_document.find("context");
  if (context != error_document.end()) {
    if (!context->is_object()) {
      fail_outcome("host outcome error context must be an object");
    }
    error.context = *context;
  }
  outcome.error = std::move(error);
  return outcome;
}

IpcFrame make_host_heartbeat_frame(IpcMessageType type, std::uint64_t nonce,
                                   std::int64_t now_ms) {
  const char *schema =
      type == IpcMessageType::Ping ? "avui.ipc.ping/v1" : "avui.ipc.pong/v1";
  return {0, type,
          encode_ipc_json(
              {{"$schema", schema}, {"nonce", nonce}, {"ts_ms", now_ms}})};
}

std::uint64_t decode_host_heartbeat_nonce(const IpcFrame &frame) {
  const nlohmann::json payload = decode_ipc_json(frame.payload);
  const char *expected = frame.type == IpcMessageType::Ping
                             ? "avui.ipc.ping/v1"
                             : "avui.ipc.pong/v1";
  if (payload.at("$schema") != expected) {
    throw IpcCodecError(IpcErrorCode::InvalidPayload,
                        "host heartbeat schema mismatch");
  }
  const auto nonce = payload.find("nonce");
  if (nonce == payload.end() || !nonce->is_number_unsigned()) {
    throw IpcCodecError(IpcErrorCode::InvalidPayload,
                        "host heartbeat nonce is missing");
  }
  return nonce->get<std::uint64_t>();
}

std::vector<control::CapabilityGrant>
host_grants_from_capabilities(const std::vector<std::string> &requested,
                              const std::vector<std::string> &offered) {
  std::vector<control::CapabilityGrant> grants;
  for (const std::string &capability : requested) {
    for (const GrantCapability &candidate : kGrantCapabilities) {
      if (capability != candidate.capability) {
        continue;
      }
      bool is_offered = false;
      for (const std::string &offer : offered) {
        if (offer == capability) {
          is_offered = true;
          break;
        }
      }
      if (!is_offered) {
        break;
      }
      bool duplicate = false;
      for (const control::CapabilityGrant &grant : grants) {
        if (grant.identifier == candidate.grant) {
          duplicate = true;
          break;
        }
      }
      if (!duplicate) {
        grants.push_back({candidate.grant, "*"});
      }
      break;
    }
  }
  return grants;
}

std::vector<std::string> host_all_grant_capabilities() {
  std::vector<std::string> capabilities;
  capabilities.reserve(kGrantCapabilities.size());
  for (const GrantCapability &candidate : kGrantCapabilities) {
    capabilities.emplace_back(candidate.capability);
  }
  return capabilities;
}

} // namespace avui::host

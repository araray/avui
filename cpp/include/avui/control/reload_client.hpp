// Explicit-endpoint `config.reload` client — ADR-0002 D2/D3/D6/D10, spec
// file 07 Table 8.10/8.11 (AVUI-CLI-006), spec file 10 §11.7.1.
//
// The client addresses one running instance only through an explicitly
// provided control endpoint; there is no ambient discovery of any kind
// (no port scans, no process scans, no environment or home-directory
// probes). It speaks the shared framed envelope of spec file 03 Schema 4.1
// (`HOST_OP` frames, `host-client` role) carrying ordinary
// `avui.control/v1` envelopes, so no second wire protocol exists
// (AVUI-CTL-011). The transport is a seam: the production Unix-domain
// socket / named-pipe transport is host wiring; tests inject the
// equivalent behavior, and the client itself stays deterministic.
//
// Stable exit mapping (D10): 0 applied; 1 local validation failure or
// rejected delta (instance unmodified); 2 usage/environment faults —
// resolve/connect/handshake/transmit/decode failures, unsupported
// envelope version, timeout, cancellation, and a peer that does not know
// the operation.
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/reload_operation.hpp>
#include <avui/core/error.hpp>

namespace avui::control {

// The failing step named by the D10 exit-2 diagnostics.
enum class ConfigReloadClientStep : std::uint8_t {
  None,
  Resolve,
  Connect,
  Handshake,
  Transmit,
  Decode,
};

const char *to_string(ConfigReloadClientStep step) noexcept;

class ConfigReloadTransportError : public Error {
public:
  ConfigReloadTransportError(ConfigReloadClientStep step, std::string message);

  ConfigReloadClientStep step() const noexcept { return step_; }

private:
  ConfigReloadClientStep step_;
};

// Transport seam. Implementations connect to one explicit endpoint and
// exchange framed bytes; timeouts are the transport's responsibility and
// are reported as `ConfigReloadTransportError(Transmit)`.
class ConfigReloadTransport {
public:
  virtual ~ConfigReloadTransport() = default;

  // Connect and perform the Schema 4.1 host-client handshake on the
  // explicit endpoint.
  virtual void connect(const std::string &endpoint) = 0;
  // Send one framed request and receive one framed response within the
  // deadline (milliseconds on the transport's clock).
  virtual std::string request(std::string_view framed_request,
                              std::uint32_t timeout_ms) = 0;
  virtual void close() noexcept = 0;
};

struct ConfigReloadClientRequest {
  // Target application id; the wire target is `avui://app/{app}`.
  std::string app;
  // Canonical `avui.app/v1` document (the `avui config normalize` form).
  nlohmann::json document;
  bool allow_provider_restart = false;
  bool allow_view_rebuild = false;
};

struct ConfigReloadClientOptions {
  // Explicit control endpoint. Required; there is no default and no
  // discovery. Non-local endpoints are refused at resolve time.
  std::string endpoint;
  std::string request_id = "reload-1";
  std::string trace_id = "reload-trace-1";
  std::uint32_t timeout_ms = kConfigReloadDefaultTimeoutMs;
  // Local pre-transmission validation (the CLI's full ten-stage pipeline;
  // ADR-0002 D3). A throwing validator is a content failure: nothing is
  // sent and the endpoint is never contacted.
  std::function<void(const nlohmann::json &)> local_validate;
};

struct ConfigReloadClientResult {
  int exit_code = 0;
  ConfigReloadClientStep failing_step = ConfigReloadClientStep::None;
  std::string diagnostic;
  std::optional<nlohmann::json> result; // ConfigReloadResult on 0/1
  std::optional<std::string> outcome;   // "applied" | "rejected" on 0/1
  std::string trace_id;
  std::string resolved_endpoint;
  std::optional<ConfigReloadError> error; // the decoded structured error
};

// Build the Schema 11.1 envelope document for one reload request: closed
// argument object, canonical digest binding, `allow` defaults. Validates
// the document domain and depth. Throws ControlEnvelopeError.
nlohmann::json
build_config_reload_request(const ConfigReloadClientRequest &request,
                            std::string_view id, std::string_view trace_id);

// Frame one envelope document as a Schema 4.1 HOST_OP frame.
std::vector<std::uint8_t>
frame_config_reload_request(const nlohmann::json &envelope_document);

// Validate the exact `ConfigReloadResult` shape and bounds of the shared
// schema (closed keys, closed classifications, deterministic bounds).
// Throws ControlEnvelopeError on the first violation.
void validate_config_reload_result(const nlohmann::json &result);

// Run one explicit-endpoint reload: resolve, validate locally, connect,
// transmit, decode, and map the response onto the stable exits. No ambient
// discovery exists anywhere on this path.
ConfigReloadClientResult
reload_via_endpoint(ConfigReloadTransport &transport,
                    const ConfigReloadClientRequest &request,
                    const ConfigReloadClientOptions &options);

} // namespace avui::control

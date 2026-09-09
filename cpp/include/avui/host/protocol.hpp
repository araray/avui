// Out-of-process `avui-host` protocol glue — spec file 11 §12.3.3
// (AVUI-ABI-015/016, AVUI-RUN-024, AVUI-CTL-011).
//
// This module adds no wire format: it composes the existing Schema 4.1
// framed envelope (avui/runtime/ipc.hpp) with the existing `avui.control/v1`
// operation envelopes (avui/control/envelope.hpp) carried in HOST_OP frames,
// exactly as [file 03, §4.2.6] and [file 11, §12.3.3] specify. Payloads here
// are the already-versioned payload families — the framed heartbeat
// (`avui.ipc.ping/v1` / `avui.ipc.pong/v1`), the framed error
// (`avui.ipc.error/v1`), and the Schema 11.1 envelope/outcome documents.
#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/control/dispatcher.hpp>
#include <avui/control/envelope.hpp>
#include <avui/control/session.hpp>
#include <avui/runtime/ipc.hpp>

namespace avui::host {

// The framed-envelope protocol version this host-mode implementation speaks.
inline constexpr IpcProtocolVersion kHostProtocolVersion{1, 0};

// Structured-error identity of a lost host (spec file 16 Table 17.16:
// `host.lost`, category `io`, session-terminal — reconnect is not normative
// and therefore not attempted by either side).
inline constexpr const char *kHostLostErrorCode = "host.lost";
inline constexpr const char *kHostLostErrorCategory = "io";

// HELLO capability strings requesting control-plane grants. The capability
// name is "grant:" followed by the GrantId spelling of [file 10] (for
// example "grant:tree.read"); the server intersects the requested set with
// its offered set and activates the host control session with the result.
inline constexpr const char *kHostGrantCapabilityPrefix = "grant:";

// Client-facing structured operation failure. `code`/`category` carry the
// Schema 12.1 protocol projection verbatim: control-plane failures keep
// their Schema 11.1 dotted code and category; transport loss is reported
// as code `host.lost`, category `io` (AVUI-ABI-016).
struct HostOperationError {
  std::string code;
  std::string category;
  bool retryable = false;
  std::string message;
  std::optional<nlohmann::json> context;

  nlohmann::json to_json() const;
};

// One HOST_OP outcome as delivered to an embedding-side completion. Watch
// subscriptions and consent-gated operations may produce several outcomes
// per operation id; terminal outcomes retire the operation.
struct HostOperationResult {
  std::string id;
  std::string trace_id;
  std::optional<nlohmann::json> result;
  std::optional<HostOperationError> error;

  bool ok() const noexcept { return result.has_value(); }
  nlohmann::json to_json() const;
};

// The deterministic loss error (AVUI-ABI-016): category `io`, code
// `host.lost`, never retryable. `reason` is a bounded diagnostic.
HostOperationError host_lost_error(std::string_view reason);

// True when a decoded outcome keeps its operation outstanding: consent
// notifications (non-terminal by [file 10]) and watch stream items (a
// `subscriptionId`-bearing result) leave the operation registered.
bool host_outcome_is_terminal(const HostOperationResult &outcome);

// HOST_OP request payload: the canonical bytes of the `avui.control/v1`
// envelope, framed verbatim (AVUI-ABI-015). Throws
// control::ControlEnvelopeError on encode/decode violations.
std::vector<std::uint8_t> encode_host_op_request(
    const control::ControlEnvelope &envelope,
    std::size_t max_bytes = control::kDefaultMaxEnvelopeBytes);
control::ControlEnvelope decode_host_op_request(
    const std::vector<std::uint8_t> &payload,
    std::size_t max_bytes = control::kDefaultMaxEnvelopeBytes);

// HOST_OP outcome payload: the Schema 11.1 outcome document (`id`,
// `traceId`, exactly one of `result`/`error`). Throws
// control::ControlEnvelopeError (ValidationFailed) on malformed documents.
std::vector<std::uint8_t> encode_host_op_outcome(
    const control::ControlOutcome &outcome,
    std::size_t max_bytes = control::kDefaultMaxEnvelopeBytes);
HostOperationResult decode_host_op_outcome(
    const std::vector<std::uint8_t> &payload,
    std::size_t max_bytes = control::kDefaultMaxEnvelopeBytes);

// Framed heartbeat helpers (`avui.ipc.ping/v1` / `avui.ipc.pong/v1`), the
// same payload family the isolated-view supervision uses.
IpcFrame make_host_heartbeat_frame(IpcMessageType type, std::uint64_t nonce,
                                   std::int64_t now_ms);
// Validates the heartbeat payload schema and returns the nonce. Throws
// IpcCodecError on malformed payloads.
std::uint64_t decode_host_heartbeat_nonce(const IpcFrame &frame);

// Map HELLO capability strings onto control-plane grants. Capabilities
// outside the "grant:" prefix, or naming unknown/grant-less identifiers,
// are ignored (they negotiate framed-envelope features, not authority).
// The result is the requested grants intersected with `offered`.
std::vector<control::CapabilityGrant>
host_grants_from_capabilities(const std::vector<std::string> &requested,
                              const std::vector<std::string> &offered);

// The full host-mode offer set: every GrantId valid for a session
// activation, wildcard-qualified. `config.reload` is deliberately absent —
// CapabilityGrant rejects it; that grant is never session-activated.
std::vector<std::string> host_all_grant_capabilities();

} // namespace avui::host

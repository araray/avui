// Server-side `config.reload` operation adapter — AVUI-CFG-023, ADR-0002
// (D1-D11), spec file 10 §11.3.4/§11.7.1/§11.7.3.
//
// This adapter is the operation half between the central control dispatcher
// and the reload classification/transaction engine of
// <avui/config/reload.hpp>: the exact closed argument schema, the
// dispatch-time and writer final-action authority rechecks, S3 consent
// routing for external sessions, cooperative cancellation, the operation
// timeout, bounded idempotency, trace-ID-correlated audit, and the stable
// response shape of the `avui.control/v1` envelope.
//
// The shared catalog entry, the fourteenth `config.reload` grant, the
// `config.reload` audit event name, and the `config.reload.failed` error
// code are central artifacts pending batch integration (recorded delta).
// Until they land this module decodes its own envelope against the
// operation's own facts, routes every authority decision through the
// pluggable authorizer (failing closed for unknown sessions), and keeps
// the exact wire shapes so the central wiring is a delegation, not a
// translation.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

#include <avui/control/dispatcher.hpp>
#include <avui/control/envelope.hpp>

namespace avui {
class Queue;
class Scheduler;
} // namespace avui

namespace avui::control {

class ApprovalRegistry;
class AuditLog;
class OperationCatalog;
class SessionRegistry;

inline constexpr std::string_view kConfigReloadMethod = "config.reload";
inline constexpr std::string_view kConfigReloadGrant = "config.reload";
inline constexpr std::string_view kConfigReloadResultSchema =
    "ConfigReloadResult";

// Per-operation ceilings (ADR-0002 D11): the 16 MiB envelope override of the
// 256 KiB default, the canonical document depth bound of the validation
// pipeline, and the 60 s (5-300 s) timeout policy of Table 11.5.
inline constexpr std::size_t kConfigReloadMaxEnvelopeBytes =
    16u * 1024u * 1024u;
inline constexpr std::size_t kConfigReloadMaxDocumentDepth = 64;
inline constexpr std::uint32_t kConfigReloadDefaultTimeoutMs = 60'000;
inline constexpr std::uint32_t kConfigReloadMinimumTimeoutMs = 5'000;
inline constexpr std::uint32_t kConfigReloadMaximumTimeoutMs = 300'000;

// Report bounds of D4/ConfigReloadResult (mirrored from the shared result
// schema; the engine's own constants must agree).
inline constexpr std::size_t kConfigReloadMaxChangeEntries = 4096;
inline constexpr std::size_t kConfigReloadMaxDiagnostics = 256;
inline constexpr std::size_t kConfigReloadMaxPathBytes = 1024;

// Which delta classes the request admits (ADR-0002 D2 `allow` object).
struct ConfigReloadAllowance {
  bool provider_restart = false;
  bool view_rebuild = false;
};

// The closed `config.reload` argument object (D2). `document` is the
// canonical serialization of the new `avui.app/v1` document and
// `documentDigest` must equal its SHA-256 — a truncated or transcoded
// payload is rejected before validation and before any capability check
// result is acted on.
struct ConfigReloadArguments {
  nlohmann::json document;
  std::string document_digest;
  ConfigReloadAllowance allowance;
};

// Canonical-serialization SHA-256, prefixed `sha256:`; matches the audit
// payloadDigest spelling and the shared schema pattern.
std::string config_reload_document_digest(const nlohmann::json &document);

// Strict D2 parse: closed object {document, documentDigest, allow?}, object
// document with depth <= 64, digest syntax and equality, closed `allow`
// members (unknown members are validation failures, not extensions).
// Throws ControlEnvelopeError(ControlErrorCode::ValidationFailed).
ConfigReloadArguments
parse_config_reload_arguments(const nlohmann::json &arguments);

// Validate that a candidate document is inside the exact-JSON domain and
// the depth bound. Throws ControlEnvelopeError(ValidationFailed).
void validate_config_reload_document(const nlohmann::json &document);

// The operation's own envelope view (Schema 11.1 restricted to the
// config.reload row of Table 11.5: application target only, capability
// token required, timeout clamped to 5-300 s around the 60 s default).
// Decoded here because the central decoder cannot know the method until the
// shared catalog entry lands (recorded integration delta).
struct ConfigReloadEnvelope {
  std::string id;
  std::string target;
  std::string trace_id;
  ConfigReloadArguments arguments;
  std::optional<std::string> capability_token;
  std::optional<std::string> session_id;
  std::optional<std::string> cancellation_token;
  std::optional<std::string> idempotency_key;
  std::uint32_t timeout_ms = kConfigReloadDefaultTimeoutMs;

  bool internal_consumer() const noexcept;
};

// Throws ControlEnvelopeError with the mapped closed code. Accepts the raw
// Schema 11.1 envelope document; unknown top-level fields are ignored
// exactly as the central decoder ignores them.
ConfigReloadEnvelope
decode_config_reload_envelope(const nlohmann::json &document);

// Authority decision for one envelope (D7). The grant is deny-by-default
// and separately revocable; the decision is re-evaluated at every check
// point, so implementations must consult current state, not cache.
enum class ConfigReloadAuthority : std::uint8_t {
  Granted,
  ConsentRequired,
  Denied,
};

using ConfigReloadAuthorizer =
    std::function<ConfigReloadAuthority(const ConfigReloadEnvelope &)>;

// Default transport-trust posture of §11.7.1: the reserved internal
// consumer (`internal` or absent session) is granted on the application
// scope; every external session routes through S3 consent on first use.
ConfigReloadAuthority
default_config_reload_authorizer(const ConfigReloadEnvelope &envelope);

// Cooperative-cancellation and authority hooks handed to the executor at
// the final action points (D7): `authorize` runs at engine admission and
// again on the writer immediately before the transaction; `cancelled` is
// polled at both points.
struct ConfigReloadHooks {
  std::function<void()> authorize;
  std::function<bool()> cancelled;
};

// Engine seam: run one reload end to end for the bound live target. A
// rejected delta is a completed evaluation returning the ConfigReloadResult
// object; failures ride `avui::Error` with the stable codes
// (`config.reload.validation_failed`, `config.reload.failed`,
// `capability.denied`, `operation.cancelled`). Non-`std::exception`
// conditions must propagate untouched (fatal-propagation invariant).
using ConfigReloadExecutor = std::function<nlohmann::json(
    const nlohmann::json &document, const ConfigReloadAllowance &allowance,
    const ConfigReloadHooks &hooks)>;

// Consent-summary seam: the redacted delta summary for the approval
// overlay — changed paths and classifications only, never values derived
// from secrets (D7). Returns a JSON array.
using ConfigReloadPreviewer = std::function<nlohmann::json(
    const nlohmann::json &document, const ConfigReloadAllowance &allowance)>;

// Structured control error with the exact `{code, category, retryable,
// message, context?}` wire shape. The closed vocabulary is the central code
// set plus the one new D9 code `config.reload.failed` (category `config`)
// pending the central enum addition (recorded delta).
struct ConfigReloadError {
  std::string code;
  std::string category;
  bool retryable = false;
  std::string message;
  std::optional<nlohmann::json> context;

  void validate() const;
  nlohmann::json to_json() const;
};

// Stable response for one envelope: exactly `{id, traceId, result}` or
// `{id, traceId, error}` — the shape `ControlOutcome` serializes for every
// other operation.
class ConfigReloadOutcome {
public:
  std::string id;
  std::string trace_id;
  std::optional<nlohmann::json> result;
  std::optional<ConfigReloadError> error;

  bool ok() const noexcept { return result.has_value(); }
  void validate() const;
  nlohmann::json to_json() const;

  static ConfigReloadOutcome success(const ConfigReloadEnvelope &envelope,
                                     nlohmann::json result);
  static ConfigReloadOutcome failure(const ConfigReloadEnvelope &envelope,
                                     ConfigReloadError error);

  // Bridge onto the central outcome type. Codes outside the central enum
  // map to `validation.failed` with the true code preserved in the error
  // context; the faithful mapping is the recorded integration delta.
  ControlOutcome to_control_outcome() const;
};

struct ConfigReloadServiceCounters {
  std::uint64_t accepted = 0;
  std::uint64_t rejected = 0; // queue backpressure; nothing retained
  std::uint64_t completed = 0;
  std::uint64_t failed = 0;
  std::uint64_t denied = 0;
  std::uint64_t consent_required = 0;
  std::uint64_t consent_resumed = 0;
  std::uint64_t consent_denied = 0;
  std::uint64_t cancelled = 0;
  std::uint64_t timed_out = 0;
  std::uint64_t completion_failures = 0;
};

// One-operation control service with the dispatcher's admission contract:
// validate synchronously, check authority at dispatch, admit through one
// non-coalescible Lane::Internal queue message, recheck authority on the
// writer at the final action point, route S3 consent for external sessions,
// and complete exactly once with a stable response.
class ConfigReloadService {
public:
  using Completion = std::function<void(ConfigReloadOutcome)>;

  // `executor` is required (capability truth: the service never advertises
  // or completes an operation it cannot execute). `previewer` supplies the
  // consent delta summary; without one the summary degrades to the digest
  // and allow flags only. `sessions`/`approvals`/`audit` are optional
  // collaborators as in the central dispatcher.
  ConfigReloadService(Queue &queue, Scheduler &scheduler,
                      ConfigReloadExecutor executor,
                      ConfigReloadPreviewer previewer = {},
                      ApprovalRegistry *approvals = nullptr,
                      AuditLog *audit = nullptr,
                      ConfigReloadAuthorizer authorizer = {},
                      SessionRegistry *sessions = nullptr);
  ~ConfigReloadService();

  ConfigReloadService(const ConfigReloadService &) = delete;
  ConfigReloadService &operator=(const ConfigReloadService &) = delete;

  // `envelope_document` is the raw Schema 11.1 JSON. False means queue
  // backpressure: no completion is retained or invoked.
  bool submit(const nlohmann::json &envelope_document, Completion completion);
  bool cancel(std::string cancellation_token);
  void close() noexcept;
  ConfigReloadServiceCounters counters() const;
  bool closed() const noexcept;

private:
  struct State;
  Queue *queue_ = nullptr;
  Scheduler *scheduler_ = nullptr;
  std::shared_ptr<State> state_;
};

// Capability truth (invariant 7): the operation may be advertised only when
// the shared catalog carries it — an engine binding alone is not usable
// surface. False until the I02 catalog entry lands.
bool config_reload_advertisable(const OperationCatalog &catalog);

// The exact Table 11.5 catalog entry for `config.reload`, for the batch
// integrator to append to the shared artifact verbatim.
nlohmann::json config_reload_catalog_entry();

} // namespace avui::control

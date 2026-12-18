// Application/view/container/plugin/handler failure-boundary adapters
// (AVUI-REL-003…009; spec file 14 §15.1).
//
// One containment boundary selects exactly one policy per failure from the
// closed set retry/replace/disable/propagate/shutdown (AVUI-REL-003).
// Ordinary failures are contained behind user-visible structured state: the
// Schema 15.1 record is the surface contract, and user-facing surfaces
// render the user-safe summary plus code only (AVUI-REL-009). Escalation is
// monotone to the application boundary; a boundary that declines to decide
// behaves as propagate, and no path drops an error without a typed
// diagnostic (AVUI-REL-005). Quarantine (circuit open/half-open/closed)
// fail-fasts a boundary before its threshold is re-crossed (§15.1.5).
//
// Process-fatal conditions (plugins::FatalCondition derivations and
// std::bad_alloc) are never contained: one structured
// `runtime.fatal_condition` diagnostic is delivered and the original
// exception propagates untouched, straight to the §15.1.3 restoration path
// (AVUI-REL-006). No arbitrary exception text is retained by any wrapping
// path (AVUI-REL-008): causes pass the shared sanitization pipeline and are
// bounded single-line text.
//
// Cleanup containment: a failing operation's cleanup runs while sibling
// operations continue; a raising cleanup is contained as its own typed
// diagnostic and never masks the original failure.
//
// Parity contract with python/avui/runtime/boundary.py: identical stable
// codes, identical closed policy/kind/state vocabularies, identical
// monotone scope ordering and quarantine transitions, and the shared
// corpus at tests/errors/avui_boundary_v1.json (AVUI-TEST-035).
//
// Backend-neutral: no terminal I/O, no stdout/stderr, no ambient global
// state. Provider retry scheduling stays owned by the data lifecycle
// (AVUI-DAT-017) and is not re-implemented here.
#pragma once

#include <cstddef>
#include <exception>
#include <functional>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/core/error.hpp>
#include <avui/runtime/retry.hpp>

namespace avui::runtime {

inline constexpr std::string_view kBoundaryErrorCode = "runtime.boundary_error";
inline constexpr std::string_view kBoundaryDisabledCode =
    "runtime.boundary_disabled";
inline constexpr std::string_view kBoundaryQuarantinedCode =
    "runtime.boundary_quarantined";
inline constexpr std::string_view kFatalConditionCode =
    "runtime.fatal_condition";

inline constexpr std::string_view kFatalConditionRemediation =
    "Let the fatal condition propagate; the runtime restoration path owns it.";
inline constexpr std::string_view kBoundaryErrorRemediation =
    "Inspect the structured context; retry the operation if the boundary "
    "declares it recoverable.";
inline constexpr std::string_view kBoundaryDisabledRemediation =
    "Repair the component and reset the boundary.";
inline constexpr std::string_view kBoundaryQuarantinedRemediation =
    "Wait for the quarantine reset window before retrying the operation.";

inline constexpr std::size_t kMaxBoundaryNameBytes = 512;

// Closed boundary inventory of the failure-boundary matrix (§15.1.2).
enum class BoundaryKind : std::uint8_t {
  Application,
  View,
  Container,
  Plugin,
  Handler,
};

// The exactly-one selection per failure (AVUI-REL-003).
enum class BoundaryPolicy : std::uint8_t {
  Retry,
  Replace,
  Disable,
  Propagate,
  Shutdown,
};

const char *boundary_kind_name(BoundaryKind kind) noexcept;
bool boundary_kind_from_string(const std::string &text,
                               BoundaryKind &out) noexcept;
const char *boundary_policy_name(BoundaryPolicy policy) noexcept;
bool boundary_policy_from_string(const std::string &text,
                                 BoundaryPolicy &out) noexcept;

// Closed quarantine (circuit) state machine (§15.1.5).
enum class CircuitState : std::uint8_t {
  Closed,
  Open,
  HalfOpen,
};

const char *circuit_state_name(CircuitState state) noexcept;
bool circuit_state_from_string(const std::string &text,
                               CircuitState &out) noexcept;

// One declared boundary: kind, bounded sanitized name, containment scope.
struct BoundarySite {
  BoundaryKind kind = BoundaryKind::Handler;
  std::string name;
  ErrorScope scope = ErrorScope::Property;
};

// Validate and bound one boundary identity. The name is required non-empty,
// sanitized single-line text within the closed bound; the scope is never
// narrower than the boundary kind's default containment scope. Validation
// failures throw std::invalid_argument and never echo the hostile input.
BoundarySite make_boundary_site(BoundaryKind kind, std::string_view name,
                                std::optional<ErrorScope> scope = {});

// Wrap one already-caught ordinary failure into a structured error.
// `avui::Error` failures keep their code, trace id, and cause chain
// (extended, never replaced) and gain boundary provenance; unstructured
// exceptions become `runtime.boundary_error` with a classification token
// and a sanitized single-line bounded cause — no arbitrary exception text
// is retained (AVUI-REL-008/009). The wrapped scope is monotone: never
// narrower than the boundary's own scope.
Error wrap_boundary_failure(const BoundarySite &site,
                            const std::exception &error,
                            std::optional<ErrorScope> scope = {});

// Quarantine thresholds for one boundary (§15.1.5).
struct QuarantinePolicy {
  std::uint32_t threshold = 3;
  std::uint64_t reset_after_ms = 30'000;
  std::uint32_t half_open_successes = 1;
};

// Closed → open → half-open circuit guarding one boundary.
class QuarantineGuard {
public:
  QuarantinePolicy policy;
  CircuitState state = CircuitState::Closed;

  explicit QuarantineGuard(QuarantinePolicy quarantine_policy,
                           RetryClock *clock = nullptr);

  // Fail fast while the circuit is open (throws a structured
  // `runtime.boundary_quarantined` error); may move to half-open when the
  // reset window elapsed.
  void admit();
  void record_success() noexcept;
  void record_failure() noexcept;
  void reset() noexcept;
  std::uint32_t consecutive_failures() const noexcept {
    return consecutive_failures_;
  }

private:
  RetryClock *clock_;
  std::uint32_t consecutive_failures_ = 0;
  std::uint32_t half_open_successes_ = 0;
  std::optional<std::uint64_t> opened_at_ms_;
};

// Outcome status of one boundary-guarded operation.
enum class BoundaryStatus : std::uint8_t {
  Completed,
  Contained,
};

// User-visible structured state of one boundary-guarded operation. Surfaces
// render record["summary"] plus record["code"] only; tracebacks and full
// context stay in logs/inspector (AVUI-REL-009).
struct BoundaryResult {
  BoundaryStatus status = BoundaryStatus::Completed;
  bool completed = false;
  std::optional<Error> error;
  std::optional<BoundaryPolicy> policy;
  std::uint32_t attempts = 1;

  // Schema 15.1 projection of the contained error (empty when none).
  nlohmann::json record() const;
};

// One containment boundary with an exactly-one policy decision (AVUI-REL-003).
// `decide` receives the structured failure and returns the selected policy;
// a nullopt return declines to decide, which behaves as propagate
// (AVUI-REL-005). When no `decide` is provided the Table 15.1 scope
// default applies (AVUI-REL-002). `on_diagnostic` is the audit sink:
// every failure is delivered there exactly once, before the policy
// dispatch, and a raising sink is contained.
class ErrorBoundary {
public:
  explicit ErrorBoundary(
      BoundarySite site,
      std::function<std::optional<BoundaryPolicy>(const Error &)> decide =
          nullptr,
      std::function<void(const Error &)> on_diagnostic = nullptr,
      std::optional<RetryPolicy> retry_policy = {},
      std::optional<QuarantinePolicy> quarantine_policy = {},
      RetryClock *clock = nullptr);

  const BoundarySite &site() const noexcept { return site_; }
  bool disabled() const noexcept { return disabled_; }
  bool quarantined() const noexcept;
  const std::optional<Error> &last_error() const noexcept {
    return last_error_;
  }
  std::uint64_t contained_count() const noexcept { return contained_count_; }

  // Clear the disabled flag and the quarantine circuit.
  void reset() noexcept;

  // Execute `operation` under this boundary's containment. Fatal
  // conditions bypass (one diagnostic, then re-thrown untouched,
  // AVUI-REL-006); ordinary failures are wrapped, diagnosed, and
  // dispatched per the boundary decision.
  BoundaryResult run(const std::function<bool()> &operation);

  // Deliver one diagnostic; a raising sink is contained.
  void diagnose(const Error &error) noexcept;

  // Read for tests; policies dispatch through run().
  std::function<std::optional<BoundaryPolicy>(const Error &)> &
  decide_sink() noexcept {
    return decide_;
  }
  RetryPolicy *retry_policy() noexcept {
    return retry_policy_ ? &*retry_policy_ : nullptr;
  }

private:
  BoundarySite site_;
  std::function<std::optional<BoundaryPolicy>(const Error &)> decide_;
  std::function<void(const Error &)> on_diagnostic_;
  std::optional<RetryPolicy> retry_policy_;
  std::optional<QuarantineGuard> quarantine_;
  RetryClock *clock_;
  std::optional<VirtualRetryClock> owned_clock_;
  bool disabled_ = false;
  std::optional<Error> last_error_;
  std::uint64_t contained_count_ = 0;

  BoundaryResult dispatch(BoundaryPolicy decision, Error error,
                          const std::function<bool()> &operation);
};

// Terminal state of one monotone escalation (AVUI-REL-005).
struct EscalationOutcome {
  BoundaryKind contained_by = BoundaryKind::Application;
  BoundaryPolicy policy = BoundaryPolicy::Shutdown;
  std::optional<Error> error; // terminal failure at the application boundary
  std::uint32_t diagnostics = 0;
};

// Monotone error escalation from innermost boundary to the application
// boundary. Ordered innermost → outermost; each boundary may decide, a
// declined decision behaves as propagate, and if every boundary declines
// the application boundary is forced to shutdown with the error escalated
// to Application scope (escalation liveness, AVUI-REL-005).
class EscalationChain {
public:
  explicit EscalationChain(
      std::vector<ErrorBoundary *> boundaries,
      std::function<void(const Error &, BoundaryKind)> on_escalation = nullptr);

  EscalationOutcome escalate(const std::exception &error);

private:
  std::vector<ErrorBoundary *> boundaries_;
  std::function<void(const Error &, BoundaryKind)> on_escalation_;
};

// One entry of a sibling containment group.
struct SiblingOperation {
  std::string name;
  std::function<bool()> operation;
  std::function<void()> cleanup;
};

struct SiblingOutcome {
  std::string name;
  bool completed = false;
};

// Group result: failed siblings never abort the remaining ones.
struct SiblingRunResult {
  std::vector<SiblingOutcome> outcomes;
  std::vector<Error> diagnostics;

  bool ok() const noexcept {
    for (const SiblingOutcome &outcome : outcomes) {
      if (!outcome.completed) {
        return false;
      }
    }
    return true;
  }
};

// Run every sibling regardless of earlier failures. A failing sibling is
// contained, its cleanup runs (a raising cleanup is itself contained as a
// separate typed diagnostic and never masks the original failure), and the
// remaining siblings still execute. Every failure reaches the boundary's
// diagnostic sink — none is dropped (AVUI-REL-005).
SiblingRunResult
run_sibling_group(ErrorBoundary &boundary,
                  const std::vector<SiblingOperation> &operations);

// Deliver the contained fatal-path diagnostic (AVUI-REL-006): one
// structured `runtime.fatal_condition` error to the injected sink, then the
// active fatal condition is re-thrown unwrapped. A throwing sink never
// aborts fatal propagation. Called only from within a catch clause.
[[noreturn]] void propagate_fatal_condition(
    const BoundarySite &site,
    const std::function<void(const Error &)> &on_diagnostic);

} // namespace avui::runtime

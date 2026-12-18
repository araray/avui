// Failure-boundary adapters — implementation. See
// avui/runtime/boundary.hpp for the contract (AVUI-REL-003…009).
#include <avui/runtime/boundary.hpp>

#include <stdexcept>
#include <utility>

#include <avui/observability/fields.hpp>
#include <avui/plugins/plugin_boundary.hpp>
#include <avui/text/sanitize.hpp>

namespace avui::runtime {

namespace {

using observability::sanitize_single_line;
using observability::truncate_utf8;

// Default containment scope per boundary kind (Table 15.1 rows).
ErrorScope kind_scope(BoundaryKind kind) noexcept {
  switch (kind) {
  case BoundaryKind::Application:
    return ErrorScope::Application;
  case BoundaryKind::View:
    return ErrorScope::View;
  case BoundaryKind::Container:
  case BoundaryKind::Plugin:
    return ErrorScope::Widget;
  case BoundaryKind::Handler:
    return ErrorScope::Property;
  }
  return ErrorScope::Property;
}

int escalation_rank(ErrorScope scope) noexcept {
  switch (scope) {
  case ErrorScope::Property:
    return 0;
  case ErrorScope::Widget:
    return 1;
  case ErrorScope::Provider:
    return 2;
  case ErrorScope::View:
    return 3;
  case ErrorScope::Backend:
    return 4;
  case ErrorScope::Application:
    return 5;
  }
  return 0;
}

// Table 15.1 per-scope default response (AVUI-REL-002): the standing
// policy a boundary applies when no decide function is provided.
// PROPERTY/WIDGET/VIEW failures replace at the nearest boundary;
// PROVIDER failures retry only when the failure is retry-safe and the
// boundary declares a bounded retry policy, else retain the last good
// value; BACKEND failures retry under the same gate else shut down in a
// controlled way; APPLICATION failures shut down. A provided decide that
// declines never reaches this table (AVUI-REL-005), and RETRY is
// never selected without a bounded policy (AVUI-REL-004).
BoundaryPolicy table_15_1_default_policy(const Error &error,
                                       bool retry_declared) {
  switch (error.scope()) {
  case ErrorScope::Property:
  case ErrorScope::Widget:
  case ErrorScope::View:
    return BoundaryPolicy::Replace;
  case ErrorScope::Provider:
    if (error.retry_safe() && retry_declared) {
      return BoundaryPolicy::Retry;
    }
    return BoundaryPolicy::Replace;
  case ErrorScope::Backend:
    if (error.retry_safe() && retry_declared) {
      return BoundaryPolicy::Retry;
    }
    return BoundaryPolicy::Shutdown;
  case ErrorScope::Application:
    break;
  }
  return BoundaryPolicy::Shutdown;
}

struct BoundedName {
  std::string value;
  bool valid = false;
};

BoundedName bounded_name(std::string_view raw) {
  if (raw.empty() || raw.size() > kMaxBoundaryNameBytes) {
    return {};
  }
  for (const char character : raw) {
    if (character == '\0') {
      return {};
    }
  }
  BoundedName bounded;
  bounded.value =
      sanitize_single_line(raw, kMaxBoundaryNameBytes, "boundary name");
  bounded.valid = !bounded.value.empty();
  return bounded;
}

} // namespace

const char *boundary_kind_name(BoundaryKind kind) noexcept {
  switch (kind) {
  case BoundaryKind::Application:
    return "application";
  case BoundaryKind::View:
    return "view";
  case BoundaryKind::Container:
    return "container";
  case BoundaryKind::Plugin:
    return "plugin";
  case BoundaryKind::Handler:
    return "handler";
  }
  return "handler";
}

bool boundary_kind_from_string(const std::string &text,
                               BoundaryKind &out) noexcept {
  if (text == "application") {
    out = BoundaryKind::Application;
    return true;
  }
  if (text == "view") {
    out = BoundaryKind::View;
    return true;
  }
  if (text == "container") {
    out = BoundaryKind::Container;
    return true;
  }
  if (text == "plugin") {
    out = BoundaryKind::Plugin;
    return true;
  }
  if (text == "handler") {
    out = BoundaryKind::Handler;
    return true;
  }
  return false;
}

const char *boundary_policy_name(BoundaryPolicy policy) noexcept {
  switch (policy) {
  case BoundaryPolicy::Retry:
    return "retry";
  case BoundaryPolicy::Replace:
    return "replace";
  case BoundaryPolicy::Disable:
    return "disable";
  case BoundaryPolicy::Propagate:
    return "propagate";
  case BoundaryPolicy::Shutdown:
    return "shutdown";
  }
  return "propagate";
}

bool boundary_policy_from_string(const std::string &text,
                                 BoundaryPolicy &out) noexcept {
  if (text == "retry") {
    out = BoundaryPolicy::Retry;
    return true;
  }
  if (text == "replace") {
    out = BoundaryPolicy::Replace;
    return true;
  }
  if (text == "disable") {
    out = BoundaryPolicy::Disable;
    return true;
  }
  if (text == "propagate") {
    out = BoundaryPolicy::Propagate;
    return true;
  }
  if (text == "shutdown") {
    out = BoundaryPolicy::Shutdown;
    return true;
  }
  return false;
}

const char *circuit_state_name(CircuitState state) noexcept {
  switch (state) {
  case CircuitState::Closed:
    return "closed";
  case CircuitState::Open:
    return "open";
  case CircuitState::HalfOpen:
    return "half-open";
  }
  return "closed";
}

bool circuit_state_from_string(const std::string &text,
                               CircuitState &out) noexcept {
  if (text == "closed") {
    out = CircuitState::Closed;
    return true;
  }
  if (text == "open") {
    out = CircuitState::Open;
    return true;
  }
  if (text == "half-open") {
    out = CircuitState::HalfOpen;
    return true;
  }
  return false;
}

BoundarySite make_boundary_site(BoundaryKind kind, std::string_view name,
                                std::optional<ErrorScope> scope) {
  if (name.empty()) {
    throw std::invalid_argument("boundary site: name must be non-empty");
  }
  if (name.size() > kMaxBoundaryNameBytes) {
    throw std::invalid_argument("boundary site: name exceeds its closed bound");
  }
  const BoundedName bounded = bounded_name(name);
  if (!bounded.valid) {
    throw std::invalid_argument(
        "boundary site: name text outside the closed grammar");
  }
  const ErrorScope selected = scope.value_or(kind_scope(kind));
  if (escalation_rank(selected) < escalation_rank(kind_scope(kind))) {
    throw std::invalid_argument(
        "boundary site: scope must not be narrower than the boundary "
        "kind");
  }
  BoundarySite site;
  site.kind = kind;
  site.name = bounded.value;
  site.scope = selected;
  return site;
}

Error wrap_boundary_failure(const BoundarySite &site,
                            const std::exception &error,
                            std::optional<ErrorScope> scope) {
  // Monotone containment: the wrapped scope is never narrower than the
  // boundary's own scope.
  ErrorScope selected = site.scope;
  if (scope.has_value() &&
      escalation_rank(*scope) > escalation_rank(site.scope)) {
    selected = *scope;
  }
  nlohmann::json context = nlohmann::json::object();
  context["boundary"] = {
      {"kind", std::string(boundary_kind_name(site.kind))},
      {"name", site.name},
  };
  std::vector<ErrorCause> causes;
  std::string code;
  std::string trace_id;
  bool retry_safe = false;
  if (const Error *original = dynamic_cast<const Error *>(&error);
      original != nullptr) {
    code = original->code();
    trace_id = original->trace_id();
    retry_safe = original->retry_safe();
    // Preserve the original cause chain (extended, never replaced);
    // keep the most recent entries so the closed chain depth leaves
    // room for the immediate containment cause.
    const std::vector<ErrorCause> &chain = original->causes();
    const std::size_t keep = Error::kMaxCauseDepth - 1;
    const std::size_t start = chain.size() > keep ? chain.size() - keep : 0;
    for (std::size_t index = start; index < chain.size(); ++index) {
      causes.push_back(chain[index]);
    }
    context["original"] = {
        {"code", original->code()},
        {"retrySafe", original->retry_safe()},
        {"classification", std::string(plugins::kClassificationAvuiError)},
    };
  } else {
    code = std::string(kBoundaryErrorCode);
    const std::string classification = truncate_utf8(
        text::sanitize(typeid(error).name()), Error::kMaxCauseTypeBytes);
    const std::string cause_message = truncate_utf8(
        text::sanitize(error.what()), Error::kMaxCauseMessageBytes);
    ErrorCause cause;
    cause.type = classification.empty()
                     ? std::string(plugins::kClassificationUnknown)
                     : classification;
    cause.message = cause_message;
    causes.push_back(std::move(cause));
    context["original"] = {
        {"classification", std::string(plugins::kClassificationStdException)},
    };
  }
  ErrorCause containment;
  containment.type = "boundary";
  containment.message = std::string("contained at ") +
                        boundary_kind_name(site.kind) + " boundary '" +
                        site.name + "'";
  causes.push_back(std::move(containment));
  context["containedAt"] = std::string(boundary_kind_name(site.kind));
  Error::Options options;
  options.code = code.empty() ? std::string(kBoundaryErrorCode) : code;
  options.scope = selected;
  options.retry_safe = retry_safe;
  options.remediation = std::string(kBoundaryErrorRemediation);
  if (!trace_id.empty()) {
    options.trace_id = trace_id;
  }
  options.context = std::move(context);
  options.causes = std::move(causes);
  const std::string message = std::string(boundary_kind_name(site.kind)) +
                              " boundary '" + site.name +
                              "' contained a failure";
  return Error(message, options);
}

QuarantineGuard::QuarantineGuard(QuarantinePolicy quarantine_policy,
                                 RetryClock *clock)
    : policy(quarantine_policy), clock_(clock) {
  if (policy.threshold < 1 || policy.half_open_successes < 1) {
    throw std::invalid_argument(
        "quarantine policy: thresholds must be positive");
  }
}

void QuarantineGuard::admit() {
  if (state == CircuitState::Closed) {
    return;
  }
  const std::uint64_t now = clock_ != nullptr ? clock_->now_ms() : 0;
  if (state == CircuitState::Open && opened_at_ms_.has_value() &&
      now - *opened_at_ms_ >= policy.reset_after_ms) {
    state = CircuitState::HalfOpen;
    half_open_successes_ = 0;
    return;
  }
  if (state == CircuitState::Open) {
    Error::Options options;
    options.code = std::string(kBoundaryQuarantinedCode);
    options.retry_safe = true;
    options.remediation = std::string(kBoundaryQuarantinedRemediation);
    options.context = {
        {"consecutive_failures",
         static_cast<std::uint64_t>(consecutive_failures_)},
        {"remaining_ms",
         opened_at_ms_.has_value()
             ? (policy.reset_after_ms >= now - *opened_at_ms_
                    ? policy.reset_after_ms - (now - *opened_at_ms_)
                    : 0)
             : 0},
    };
    throw Error("boundary circuit is open; retry after the reset window",
                options);
  }
  // HalfOpen: a single probe is allowed through.
}

void QuarantineGuard::record_success() noexcept {
  if (state == CircuitState::HalfOpen) {
    ++half_open_successes_;
    if (half_open_successes_ >= policy.half_open_successes) {
      reset();
      return;
    }
  }
  consecutive_failures_ = 0;
}

void QuarantineGuard::record_failure() noexcept {
  if (state == CircuitState::HalfOpen) {
    state = CircuitState::Open;
    opened_at_ms_ = clock_ != nullptr ? clock_->now_ms() : 0;
    ++consecutive_failures_;
    half_open_successes_ = 0;
    return;
  }
  ++consecutive_failures_;
  if (consecutive_failures_ >= policy.threshold) {
    state = CircuitState::Open;
    opened_at_ms_ = clock_ != nullptr ? clock_->now_ms() : 0;
  }
}

void QuarantineGuard::reset() noexcept {
  state = CircuitState::Closed;
  consecutive_failures_ = 0;
  half_open_successes_ = 0;
  opened_at_ms_.reset();
}

nlohmann::json BoundaryResult::record() const {
  if (!error.has_value()) {
    return nlohmann::json::object();
  }
  return error->to_error_record();
}

ErrorBoundary::ErrorBoundary(
    BoundarySite site,
    std::function<std::optional<BoundaryPolicy>(const Error &)> decide,
    std::function<void(const Error &)> on_diagnostic,
    std::optional<RetryPolicy> retry_policy,
    std::optional<QuarantinePolicy> quarantine_policy, RetryClock *clock)
    : site_(std::move(site)), decide_(std::move(decide)),
      on_diagnostic_(std::move(on_diagnostic)),
      retry_policy_(std::move(retry_policy)), clock_(clock) {
  if (clock_ == nullptr) {
    owned_clock_.emplace();
    clock_ = &*owned_clock_;
  }
  if (quarantine_policy.has_value()) {
    quarantine_.emplace(*quarantine_policy, clock_);
  }
}

bool ErrorBoundary::quarantined() const noexcept {
  return quarantine_.has_value() &&
         (quarantine_->state == CircuitState::Open ||
          quarantine_->state == CircuitState::HalfOpen);
}

void ErrorBoundary::reset() noexcept {
  disabled_ = false;
  last_error_.reset();
  if (quarantine_.has_value()) {
    quarantine_->reset();
  }
}

void ErrorBoundary::diagnose(const Error &error) noexcept {
  if (!on_diagnostic_) {
    return;
  }
  try {
    on_diagnostic_(error);
  } catch (...) {
    // A failing diagnostic sink never escalates.
  }
}

BoundaryResult ErrorBoundary::run(const std::function<bool()> &operation) {
  if (disabled_) {
    Error::Options options;
    options.code = std::string(kBoundaryDisabledCode);
    options.scope = site_.scope;
    options.retry_safe = false;
    options.remediation = std::string(kBoundaryDisabledRemediation);
    options.context = {
        {"boundary",
         {{"kind", std::string(boundary_kind_name(site_.kind))},
          {"name", site_.name}}},
    };
    throw Error("boundary '" + site_.name + "' is disabled by a prior failure",
                options);
  }
  if (quarantine_.has_value()) {
    quarantine_->admit();
  }
  try {
    const bool ok = operation();
    if (!ok) {
      // Boolean-failure form: one ordinary failure with a stable
      // synthetic structured error (no arbitrary exception text).
      Error::Options options;
      options.code = std::string(kBoundaryErrorCode);
      options.retry_safe = true; // eligible for the bounded retry
      options.remediation = std::string(kBoundaryErrorRemediation);
      options.context = {
          {"boundary",
           {{"kind", std::string(boundary_kind_name(site_.kind))},
            {"name", site_.name}}},
      };
      throw Error("operation reported a failure", options);
    }
    if (quarantine_.has_value()) {
      quarantine_->record_success();
    }
    BoundaryResult result;
    result.completed = true;
    result.status = BoundaryStatus::Completed;
    return result;
  } catch (const plugins::FatalCondition &) {
    propagate_fatal_condition(site_, on_diagnostic_);
  } catch (const std::bad_alloc &) {
    throw; // containment would allocate (AVUI-REL-006 sibling rule)
  } catch (const std::exception &error) {
    Error structured = wrap_boundary_failure(site_, error);
    last_error_ = structured;
    ++contained_count_;
    diagnose(structured);
    if (quarantine_.has_value()) {
      quarantine_->record_failure();
    }
    BoundaryPolicy decision = BoundaryPolicy::Propagate;
    if (decide_) {
      const std::optional<BoundaryPolicy> selected = decide_(structured);
      if (selected.has_value()) {
        decision = *selected;
      }
    } else {
      // No decide function provided: the Table 15.1 scope default
      // applies (AVUI-REL-002).
      decision =
          table_15_1_default_policy(structured, retry_policy_.has_value());
    }
    return dispatch(decision, std::move(structured), operation);
  }
}

BoundaryResult ErrorBoundary::dispatch(BoundaryPolicy decision, Error error,
                                       const std::function<bool()> &operation) {
  if (decision == BoundaryPolicy::Replace) {
    BoundaryResult result;
    result.status = BoundaryStatus::Contained;
    result.completed = false;
    result.error = std::move(error);
    result.policy = decision;
    return result;
  }
  if (decision == BoundaryPolicy::Disable) {
    disabled_ = true;
    BoundaryResult result;
    result.status = BoundaryStatus::Contained;
    result.completed = false;
    result.error = std::move(error);
    result.policy = decision;
    return result;
  }
  if (decision == BoundaryPolicy::Retry) {
    if (!retry_policy_.has_value()) {
      // A retry decision without a bounded policy is forbidden
      // (AVUI-REL-004); decline to decide instead.
      throw error;
    }
    RetryAttempt attempt = run_with_retry(
        operation, *retry_policy_, clock_ ? *clock_ : owned_clock_.value(),
        [](const Error &failure) { return failure.retry_safe(); });
    if (attempt.completed) {
      BoundaryResult result;
      result.status = BoundaryStatus::Completed;
      result.completed = true;
      result.error = std::move(error); // the first failure, for audit
      result.policy = decision;
      result.attempts = attempt.attempts;
      return result;
    }
    // Exhausted: escalate to the application boundary (monotone).
    Error escalated = wrap_boundary_failure(site_, attempt.error.value(),
                                            ErrorScope::Application);
    last_error_ = escalated;
    diagnose(escalated);
    throw escalated;
  }
  if (decision == BoundaryPolicy::Shutdown) {
    Error escalated =
        wrap_boundary_failure(site_, error, ErrorScope::Application);
    last_error_ = escalated;
    diagnose(escalated);
    throw escalated;
  }
  // Propagate: the contained failure surfaces to the next boundary.
  throw error;
}

EscalationChain::EscalationChain(
    std::vector<ErrorBoundary *> boundaries,
    std::function<void(const Error &, BoundaryKind)> on_escalation)
    : boundaries_(std::move(boundaries)),
      on_escalation_(std::move(on_escalation)) {
  if (boundaries_.empty()) {
    throw std::invalid_argument(
        "escalation chain: at least one boundary is required");
  }
}

EscalationOutcome EscalationChain::escalate(const std::exception &error) {
  Error current = wrap_boundary_failure(boundaries_.front()->site(), error);
  std::uint32_t diagnostics = 0;
  int rank = escalation_rank(boundaries_.front()->site().scope);
  for (ErrorBoundary *boundary : boundaries_) {
    const int boundary_rank = escalation_rank(boundary->site().scope);
    if (boundary_rank < rank) {
      throw std::invalid_argument(
          "escalation chain: boundary order must be monotone");
    }
    rank = boundary_rank > rank ? boundary_rank : rank;
    current = wrap_boundary_failure(boundary->site(), current);
    ++diagnostics;
    boundary->diagnose(current);
    if (on_escalation_) {
      on_escalation_(current, boundary->site().kind);
    }
    std::optional<BoundaryPolicy> decided;
    if (boundary->decide_sink()) {
      decided = boundary->decide_sink()(current);
    } else {
      // No decide function provided: the Table 15.1 scope default
      // applies (AVUI-REL-002).
      decided = table_15_1_default_policy(
          current, boundary->retry_policy() != nullptr);
    }
    if (decided == BoundaryPolicy::Replace ||
        decided == BoundaryPolicy::Disable ||
        decided == BoundaryPolicy::Shutdown) {
      if (decided == BoundaryPolicy::Shutdown) {
        current = wrap_boundary_failure(boundary->site(), current,
                                        ErrorScope::Application);
        boundary->diagnose(current);
        ++diagnostics;
      }
      EscalationOutcome outcome;
      outcome.contained_by = boundary->site().kind;
      outcome.policy = *decided;
      outcome.error = std::move(current);
      outcome.diagnostics = diagnostics;
      return outcome;
    }
    // Retry and Propagate (declines) continue the monotone walk.
  }
  // Liveness: the application boundary decides even when it declined.
  ErrorBoundary *terminal = boundaries_.back();
  current =
      wrap_boundary_failure(terminal->site(), current, ErrorScope::Application);
  terminal->diagnose(current);
  EscalationOutcome outcome;
  outcome.contained_by = BoundaryKind::Application;
  outcome.policy = BoundaryPolicy::Shutdown;
  outcome.error = std::move(current);
  outcome.diagnostics = diagnostics + 1;
  return outcome;
}

namespace {

void diagnose_cleanup_failure(ErrorBoundary &boundary,
                              const SiblingOperation &item,
                              const std::exception &error, bool after,
                              std::vector<Error> &diagnostics) {
  // A cleanup failure never masks the sibling's own failure
  // (AVUI-REL-005): it is contained as its own typed diagnostic.
  Error::Options options;
  options.code = std::string(kBoundaryErrorCode);
  options.scope = boundary.site().scope;
  options.retry_safe = false;
  options.remediation = std::string(kBoundaryErrorRemediation);
  options.context = {
      {"boundary",
       {{"kind", std::string(boundary_kind_name(boundary.site().kind))},
        {"name", boundary.site().name}}},
      {"cleanup", true},
      {"sibling", item.name},
  };
  ErrorCause cause;
  cause.type = "cleanup";
  cause.message =
      truncate_utf8(text::sanitize(error.what()), Error::kMaxCauseMessageBytes);
  options.causes.push_back(std::move(cause));
  Error diagnostic(
      std::string("cleanup for '") + item.name +
          (after ? "' failed after completion" : "' failed during containment"),
      options);
  diagnostics.push_back(diagnostic);
  boundary.diagnose(diagnostic);
}

} // namespace

SiblingRunResult
run_sibling_group(ErrorBoundary &boundary,
                  const std::vector<SiblingOperation> &operations) {
  SiblingRunResult result;
  for (const SiblingOperation &item : operations) {
    bool ok = false;
    try {
      ok = item.operation();
    } catch (const std::exception &error) {
      Error structured = wrap_boundary_failure(boundary.site(), error);
      boundary.diagnose(structured);
      if (item.cleanup) {
        try {
          item.cleanup();
        } catch (const std::exception &cleanup_error) {
          diagnose_cleanup_failure(boundary, item, cleanup_error, false,
                                   result.diagnostics);
        }
      }
      SiblingOutcome outcome;
      outcome.name = item.name;
      outcome.completed = false;
      result.outcomes.push_back(std::move(outcome));
      continue;
    }
    if (item.cleanup) {
      try {
        item.cleanup();
      } catch (const std::exception &cleanup_error) {
        diagnose_cleanup_failure(boundary, item, cleanup_error, true,
                                 result.diagnostics);
      }
    }
    SiblingOutcome outcome;
    outcome.name = item.name;
    outcome.completed = ok;
    result.outcomes.push_back(std::move(outcome));
  }
  return result;
}

void propagate_fatal_condition(
    const BoundarySite &site,
    const std::function<void(const Error &)> &on_diagnostic) {
  Error::Options options;
  options.code = std::string(kFatalConditionCode);
  options.scope = ErrorScope::Application;
  options.remediation = std::string(kFatalConditionRemediation);
  options.context = {
      {"boundary",
       {{"kind", std::string(boundary_kind_name(site.kind))},
        {"name", site.name}}},
      {"classification", std::string(plugins::kClassificationUnknown)},
  };
  Error diagnostic("boundary '" + site.name +
                       "' raised a fatal condition; propagating "
                       "unwrapped",
                   options);
  if (on_diagnostic) {
    try {
      on_diagnostic(diagnostic);
    } catch (...) {
      // A failing diagnostic sink never aborts fatal propagation.
    }
  }
  throw; // re-throws the active fatal condition, unwrapped (AVUI-REL-006)
}

} // namespace avui::runtime

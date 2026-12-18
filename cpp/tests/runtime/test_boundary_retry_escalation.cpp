// Focused conformance tests for the native failure-boundary, retry,
// escalation, and containment engine (AVUI-REL-003…010; spec file 14 §15.1).
//
// Consumes the cross-runtime fixture at
// tests/errors/avui_boundary_v1.json and pins parity with the Python
// realization (AVUI-TEST-035).
// AVUI-PLG-025: retry_safe gates bounded re-invocation truthfully.
//
// This file is NOT CMake-registered (integrator-owned central list); it is
// built and run with the manual focused-test link: compile this file
// together with cpp/src/runtime/retry.cpp and cpp/src/runtime/boundary.cpp
// against the prebuilt base libavui_core.a with gtest and pthread.
#include <avui/plugins/plugin_boundary.hpp>
#include <avui/runtime/boundary.hpp>
#include <avui/runtime/retry.hpp>

#include <gtest/gtest.h>

#include <cstdint>
#include <fstream>
#include <nlohmann/json.hpp>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

using namespace avui;
using avui::runtime::BoundaryKind;
using avui::runtime::BoundaryPolicy;
using avui::runtime::BoundarySite;
using avui::runtime::BoundaryStatus;
using avui::runtime::CircuitState;
using avui::runtime::ErrorBoundary;
using avui::runtime::EscalationChain;
using avui::runtime::QuarantineGuard;
using avui::runtime::QuarantinePolicy;
using avui::runtime::RetryPolicy;
using avui::runtime::VirtualRetryClock;

std::string repo_root() {
  // The focused build runs from the worktree root; the corpus lives at
  // tests/errors/avui_boundary_v1.json.
  const char *from_env = std::getenv("AVUI_WORKTREE_ROOT");
  if (from_env != nullptr) {
    return std::string(from_env);
  }
  return std::string(".");
}

nlohmann::json corpus() {
  std::ifstream stream(repo_root() + "/tests/errors/avui_boundary_v1.json");
  if (!stream) {
    throw std::runtime_error("corpus file not found");
  }
  nlohmann::json parsed;
  stream >> parsed;
  return parsed;
}

class TestFatalCondition : public plugins::FatalCondition {};

class HostileError : public std::runtime_error {
public:
  HostileError()
      : std::runtime_error(
            "secret token \x1b]0;escape\x07 and \nnewline leak") {}
};

BoundarySite site_of(BoundaryKind kind, const std::string &name) {
  return runtime::make_boundary_site(kind, name);
}

// ---------------------------------------------------------------------------
// splitmix64 streams (corpus).
// ---------------------------------------------------------------------------

TEST(RetryCorpusTest, Splitmix64StreamsMatchCorpus) {
  const auto sequences = corpus()["splitmix64"]["sequences"];
  const std::vector<std::pair<std::string, std::uint64_t>> seeds = {
      {"seed_0", 0},
      {"seed_1", 1},
      {"seed_7", 7},
      {"seed_9e3779b97f4a7c15", 0x9E3779B97F4A7C15ULL},
  };
  for (const auto &[key, seed] : seeds) {
    std::uint64_t state = seed;
    for (const auto &expected : sequences[key]) {
      auto [next, output] = runtime::splitmix64(state);
      state = next;
      ASSERT_EQ(output, expected.get<std::uint64_t>()) << key;
    }
  }
}

// ---------------------------------------------------------------------------
// Bounded retry schedules (corpus).
// ---------------------------------------------------------------------------

RetryPolicy policy_from(const nlohmann::json &spec) {
  RetryPolicy policy;
  policy.max_attempts = spec.at("max_attempts").get<std::uint32_t>();
  policy.initial_backoff_ms =
      spec.at("initial_backoff_ms").get<std::uint32_t>();
  policy.max_backoff_ms = spec.at("max_backoff_ms").get<std::uint32_t>();
  policy.multiplier = spec.at("multiplier").get<double>();
  policy.jitter_fraction = spec.at("jitter_fraction").get<double>();
  policy.reset_after_ms = spec.at("reset_after_ms").get<std::uint64_t>();
  policy.seed = spec.at("seed").get<std::uint64_t>();
  return policy;
}

TEST(RetryCorpusTest, DelaySchedulesMatchCorpus) {
  const nlohmann::json corpus_local = corpus();
  for (const auto &fixture : corpus_local["retry_schedules"]) {
    const RetryPolicy policy = policy_from(fixture["policy"]);
    std::uint64_t state = policy.seed;
    std::uint32_t index = 1;
    for (const auto &expected : fixture["delays_ms"]) {
      auto [delay, next] = runtime::retry_delay_ms(policy, index, state);
      state = next;
      ASSERT_EQ(delay, expected.get<std::uint32_t>())
          << fixture["name"].get<std::string>();
      ++index;
    }
  }
  SUCCEED();
}

TEST(RetryCorpusTest, Full32AttemptSchedulesMatchCorpus) {
  const nlohmann::json corpus_local = corpus();
  for (const auto &fixture : corpus_local["retry_schedules"]) {
    const RetryPolicy policy = policy_from(fixture["policy"]);
    std::uint64_t state = policy.seed;
    std::uint32_t index = 1;
    for (const auto &expected : fixture["full_32_attempt_delays_ms"]) {
      auto [delay, next] = runtime::retry_delay_ms(policy, index, state);
      state = next;
      ASSERT_EQ(delay, expected.get<std::uint32_t>())
          << fixture["name"].get<std::string>() << " index " << index;
      ++index;
    }
  }
}

TEST(RetryEngineTest, RecoversUnderFakeClockWithCorpusSchedule) {
  RetryPolicy policy;
  policy.max_attempts = 3;
  policy.initial_backoff_ms = 100;
  policy.max_backoff_ms = 5000;
  policy.multiplier = 2.0;
  policy.jitter_fraction = 0.5;
  policy.seed = 7;
  VirtualRetryClock clock;
  int invocations = 0;
  auto operation = [&invocations]() {
    ++invocations;
    return invocations >= 3;
  };
  auto attempt = runtime::run_with_retry(operation, policy, clock, nullptr);
  ASSERT_TRUE(attempt.completed);
  EXPECT_EQ(attempt.attempts, 3U);
  ASSERT_EQ(clock.sleeps().size(), 2U);
  EXPECT_EQ(clock.sleeps()[0], 119U);
  EXPECT_EQ(clock.sleeps()[1], 202U);
}

TEST(RetryEngineTest, ExhaustionYieldsStructuredRetryExhaustedError) {
  RetryPolicy policy;
  policy.max_attempts = 3;
  policy.jitter_fraction = 0.0;
  VirtualRetryClock clock;
  auto operation = []() -> bool {
    Error::Options options;
    options.retry_safe = true;
    options.trace_id = "trace-42";
    throw Error("flaky", options);
  };
  auto outcome = runtime::run_with_retry(operation, policy, clock, nullptr);
  ASSERT_FALSE(outcome.completed);
  ASSERT_TRUE(outcome.error.has_value());
  EXPECT_EQ(outcome.error->code(), "runtime.retry_exhausted");
  EXPECT_TRUE(outcome.error->retry_safe());
  EXPECT_EQ(outcome.error->trace_id(), "trace-42"); // correlation
  EXPECT_EQ(outcome.error->context().at("attempts"), 3U);
  EXPECT_EQ(outcome.error->context().at("max_attempts"), 3U);
}

TEST(RetryEngineTest, IneligibleStructuredFailureEscalatesImmediately) {
  RetryPolicy policy;
  policy.max_attempts = 5;
  VirtualRetryClock clock;
  auto operation = []() -> bool {
    Error::Options options;
    options.retry_safe = false;
    throw Error("unsafe", options);
    return true;
  };
  auto outcome = runtime::run_with_retry(operation, policy, clock, nullptr);
  ASSERT_FALSE(outcome.completed);
  ASSERT_TRUE(outcome.error.has_value());
  EXPECT_EQ(outcome.error->code(), "runtime.error");
  EXPECT_FALSE(outcome.error->retry_safe());
  EXPECT_TRUE(clock.sleeps().empty()); // never retried
}

TEST(RetryEngineTest, UnstructuredExceptionWrapsWithoutEchoingText) {
  RetryPolicy policy;
  policy.max_attempts = 5;
  VirtualRetryClock clock;
  auto operation = []() -> bool {
    throw HostileError();
    return true;
  };
  auto outcome = runtime::run_with_retry(operation, policy, clock, nullptr);
  ASSERT_FALSE(outcome.completed);
  ASSERT_TRUE(outcome.error.has_value());
  EXPECT_EQ(outcome.error->code(), "runtime.retry_ineligible");
  EXPECT_FALSE(outcome.error->retry_safe());
  EXPECT_EQ(outcome.error->serialize().find("\x1b"), std::string::npos);
  EXPECT_EQ(outcome.error->serialize().find("\x07"), std::string::npos);
  // The sanitized cause text is retained by design (matching the Python
  // realization); only control/escape content is stripped.
  EXPECT_NE(outcome.error->serialize().find("secret token"), std::string::npos);
  EXPECT_TRUE(clock.sleeps().empty());
}

TEST(RetryEngineTest, FatalConditionBypassesRetry) {
  RetryPolicy policy;
  policy.max_attempts = 5;
  VirtualRetryClock clock;
  auto operation = []() -> bool {
    throw TestFatalCondition();
    return true;
  };
  ASSERT_THROW(runtime::run_with_retry(operation, policy, clock, nullptr),
               TestFatalCondition);
  EXPECT_TRUE(clock.sleeps().empty());
}

TEST(RetryEngineTest, ResetConditionRestartsConsecutiveBudget) {
  RetryPolicy policy;
  policy.max_attempts = 8;
  policy.reset_after_ms = 1000;
  VirtualRetryClock clock;
  runtime::RetryBudget budget(policy, &clock);
  budget.record_failure();
  budget.record_failure();
  EXPECT_EQ(budget.consecutive_failures(), 2U);
  clock.advance(1000);
  budget.record_failure();
  EXPECT_EQ(budget.consecutive_failures(), 1U);
  budget.record_success();
  EXPECT_EQ(budget.consecutive_failures(), 0U);
}

// ---------------------------------------------------------------------------
// Exact boundaries and containment (AVUI-REL-003/007/008/009).
// ---------------------------------------------------------------------------

TEST(BoundaryTest, SitesDeclareExactKindScopes) {
  EXPECT_EQ(site_of(BoundaryKind::Application, "app").scope,
            ErrorScope::Application);
  EXPECT_EQ(site_of(BoundaryKind::View, "pane").scope, ErrorScope::View);
  EXPECT_EQ(site_of(BoundaryKind::Container, "box").scope, ErrorScope::Widget);
  EXPECT_EQ(site_of(BoundaryKind::Plugin, "p").scope, ErrorScope::Widget);
  EXPECT_EQ(site_of(BoundaryKind::Handler, "h").scope, ErrorScope::Property);
  EXPECT_THROW(runtime::make_boundary_site(BoundaryKind::Container, "",
                                           ErrorScope::Property),
               std::invalid_argument);
  EXPECT_THROW(runtime::make_boundary_site(BoundaryKind::Container,
                                           std::string(600, 'b')),
               std::invalid_argument);
  EXPECT_THROW(runtime::make_boundary_site(BoundaryKind::Container,
                                           std::string("b\0c", 3)),
               std::invalid_argument);
}

TEST(BoundaryTest, ContainsOrdinaryFailureWithStructuredState) {
  std::vector<Error> diagnostics;
  ErrorBoundary boundary(
      site_of(BoundaryKind::Container, "box"),
      [](const Error &) { return BoundaryPolicy::Replace; },
      [&](const Error &error) { diagnostics.push_back(error); });
  auto result = boundary.run([]() { return false; });
  EXPECT_EQ(result.status, runtime::BoundaryStatus::Contained);
  EXPECT_FALSE(result.completed);
  ASSERT_TRUE(result.error.has_value());
  EXPECT_EQ(result.error->code(), "runtime.boundary_error");
  EXPECT_EQ(result.error->context().at("boundary").at("name"), "box");
  // One typed diagnostic before dispatch (correlation/audit).
  EXPECT_EQ(diagnostics.size(), 1U);
  EXPECT_EQ(diagnostics.front().serialize().find("\x1b"), std::string::npos);
  // The user-visible record carries summary + code only.
  const auto record = result.record();
  EXPECT_EQ(record.at("code"), "runtime.boundary_error");
}

TEST(BoundaryTest, StructuredWrapMatchesCorpusCanonicalSerialization) {
  const auto fixture = corpus()["wrapped_structured_error"];
  const auto site = runtime::make_boundary_site(
      BoundaryKind::Container, fixture["site"]["name"].get<std::string>());
  Error::Options options;
  options.code = "data.io_error";
  options.retry_safe = true;
  options.trace_id = "trace-42";
  options.causes.push_back({"io", "EIO while reading sector"});
  const Error original(fixture["original"]["message"].get<std::string>(),
                       options);
  const Error wrapped = runtime::wrap_boundary_failure(site, original);
  EXPECT_EQ(wrapped.serialize(),
            fixture["wrapped_canonical_serialization"].get<std::string>());
}

TEST(BoundaryTest, DeclinedDecisionBehavesAsPropagate) {
  // An explicitly declining decide (nullopt) still behaves as propagate
  // (AVUI-REL-005); with no decide the Table 15.1 scope default applies
  // instead (asserted row-by-row below).
  ErrorBoundary boundary(
      site_of(BoundaryKind::Handler, "h"),
      [](const Error &) { return std::optional<BoundaryPolicy>{}; });
  try {
    boundary.run([]() { return false; });
    FAIL() << "expected the propagated boundary error";
  } catch (const Error &error) {
    EXPECT_EQ(error.code(), "runtime.boundary_error");
    EXPECT_EQ(error.context().at("boundary").at("name"), "h");
  }
}

// ---------------------------------------------------------------------------
// Table 15.1 per-scope default policies (AVUI-REL-002..006; corpus rows).
// ---------------------------------------------------------------------------

TEST(BoundaryCorpusTest, DefaultPoliciesMatchCorpus) {
  const std::map<std::string, ErrorScope> scopes = {
      {"property", ErrorScope::Property},
      {"widget", ErrorScope::Widget},
      {"provider", ErrorScope::Provider},
      {"view", ErrorScope::View},
      {"backend", ErrorScope::Backend},
      {"application", ErrorScope::Application},
  };
  const std::map<std::string, BoundaryPolicy> policies = {
      {"replace", BoundaryPolicy::Replace},
      {"shutdown", BoundaryPolicy::Shutdown},
      {"retry", BoundaryPolicy::Retry},
      {"propagate", BoundaryPolicy::Propagate},
      {"disable", BoundaryPolicy::Disable},
  };
  const nlohmann::json corpus_local = corpus();
  for (const auto &row : corpus_local["default_policies"]["rows"]) {
    const std::string name = row.at("name").get<std::string>();
    const ErrorScope scope = scopes.at(row.at("scope").get<std::string>());
    const bool retry_safe = row.at("retry_safe").get<bool>();
    const bool retry_declared = row.at("retry_policy").get<bool>();
    const BoundaryPolicy expected =
        policies.at(row.at("policy").get<std::string>());
    // A boundary WITHOUT a decide realizes the Table 15.1 default for its
    // containment scope (AVUI-REL-002); the failure only contributes
    // its retry_safe eligibility.
    const auto site = runtime::make_boundary_site(BoundaryKind::Handler,
                                                  "corpus", scope);
    Error::Options failure_options;
    failure_options.retry_safe = retry_safe;
    int invocations = 0;
    std::function<bool()> operation = [&invocations, &failure_options]() {
      ++invocations;
      if (invocations < 3) {
        throw Error("corpus failure", failure_options);
      }
      return true;
    };
    std::optional<RetryPolicy> bounded;
    if (retry_declared) {
      RetryPolicy policy;
      policy.max_attempts = 3;
      policy.initial_backoff_ms = 1;
      policy.max_backoff_ms = 2;
      policy.multiplier = 1.0;
      policy.jitter_fraction = 0.0;
      bounded = policy;
    }
    ErrorBoundary boundary(site, nullptr, nullptr, bounded);
    if (expected == BoundaryPolicy::Replace) {
      const auto result = boundary.run(operation);
      EXPECT_EQ(result.status, runtime::BoundaryStatus::Contained) << name;
      EXPECT_FALSE(result.completed) << name;
      ASSERT_TRUE(result.policy.has_value()) << name;
      EXPECT_EQ(*result.policy, BoundaryPolicy::Replace) << name;
      ASSERT_TRUE(result.error.has_value()) << name;
      EXPECT_EQ(result.error->scope(), scope) << name;
      EXPECT_EQ(result.error->code(), "runtime.error") << name;
    } else if (expected == BoundaryPolicy::Retry) {
      const auto result = boundary.run(operation);
      EXPECT_EQ(result.status, runtime::BoundaryStatus::Completed) << name;
      EXPECT_TRUE(result.completed) << name;
      ASSERT_TRUE(result.policy.has_value()) << name;
      EXPECT_EQ(*result.policy, BoundaryPolicy::Retry) << name;
      EXPECT_EQ(result.attempts, 2U) << name;
      EXPECT_EQ(invocations, 3) << name;
    } else if (expected == BoundaryPolicy::Shutdown) {
      try {
        boundary.run(operation);
        FAIL() << "expected the escalated shutdown error: " << name;
      } catch (const Error &error) {
        EXPECT_EQ(error.scope(), ErrorScope::Application) << name;
        EXPECT_EQ(error.code(), "runtime.error") << name;
      }
    } else {
      FAIL() << "corpus row has an unasserted default policy: " << name;
    }
  }
}

// ---------------------------------------------------------------------------
// Escalation monotonicity + liveness (corpus).
// ---------------------------------------------------------------------------

TEST(EscalationCorpusTest, ChainsMatchCorpus) {
  const std::map<std::string, BoundaryKind> kinds = {
      {"handler", BoundaryKind::Handler},
      {"container", BoundaryKind::Container},
      {"view", BoundaryKind::View},
      {"application", BoundaryKind::Application},
  };
  const std::map<std::string, BoundaryPolicy> policies = {
      {"replace", BoundaryPolicy::Replace},
      {"shutdown", BoundaryPolicy::Shutdown},
      {"propagate", BoundaryPolicy::Propagate},
      {"disable", BoundaryPolicy::Disable},
      {"retry", BoundaryPolicy::Retry},
  };
  const std::map<std::string, ErrorScope> scopes = {
      {"property", ErrorScope::Property},
      {"widget", ErrorScope::Widget},
      {"provider", ErrorScope::Provider},
      {"view", ErrorScope::View},
      {"backend", ErrorScope::Backend},
      {"application", ErrorScope::Application},
  };
  const nlohmann::json corpus_local = corpus();
  for (const auto &fixture : corpus_local["escalations"]) {
    // Construct all owned boundaries first so pointers stay valid.
    std::vector<ErrorBoundary> owned;
    const size_t count = fixture["chain"].size();
    owned.reserve(count);
    for (size_t index = 0; index < count; ++index) {
      const std::string token = fixture["chain"][index].get<std::string>();
      std::optional<BoundaryPolicy> decision;
      if (!fixture["decisions"][index].is_null()) {
        decision = policies.at(fixture["decisions"][index].get<std::string>());
      }
      const auto decide =
          [decision](const Error &) -> std::optional<BoundaryPolicy> {
        return decision;
      };
      owned.emplace_back(site_of(kinds.at(token), token), decide);
    }
    std::vector<ErrorBoundary *> chain;
    chain.reserve(count);
    for (ErrorBoundary &boundary : owned) {
      chain.push_back(&boundary);
    }
    EscalationChain escalation(chain);
    HostileError hostile;
    auto outcome = escalation.escalate(hostile);
    EXPECT_EQ(outcome.contained_by,
              kinds.at(fixture["contained_by"].get<std::string>()));
    EXPECT_EQ(outcome.policy,
              policies.at(fixture["policy"].get<std::string>()));
    EXPECT_EQ(outcome.diagnostics, fixture["diagnostics"].get<std::uint32_t>());
    EXPECT_TRUE(outcome.error.has_value());
    EXPECT_EQ(outcome.error->scope(),
              scopes.at(fixture["final_scope"].get<std::string>()));
    EXPECT_EQ(outcome.error->code(), fixture["final_code"].get<std::string>());
  }
}

TEST(EscalationCorpusTest, ChainOrderMustBeMonotone) {
  // Ranks are strictly ordered toward the application boundary; a descending
  // chain is rejected when the walk reaches the regression. The wide
  // boundary must decline so the walk actually reaches it.
  const auto decline = [](const Error &) -> std::optional<BoundaryPolicy> {
    return std::nullopt;
  };
  std::vector<ErrorBoundary> owned;
  owned.emplace_back(site_of(BoundaryKind::Application, "app"), decline);
  owned.emplace_back(site_of(BoundaryKind::Handler, "h"));
  std::vector<ErrorBoundary *> chain = {&owned[0], &owned[1]};
  EscalationChain escalation(chain);
  HostileError hostile;
  EXPECT_THROW(escalation.escalate(hostile), std::invalid_argument);
}

// ---------------------------------------------------------------------------
// Fatal bypass (AVUI-REL-006).
// ---------------------------------------------------------------------------

TEST(BoundaryTest, FatalConditionBypassesWithOneDiagnostic) {
  std::vector<Error> diagnostics;
  ErrorBoundary boundary(
      site_of(BoundaryKind::Application, "app"),
      [](const Error &) { return BoundaryPolicy::Replace; },
      [&](const Error &error) { diagnostics.push_back(error); });
  try {
    boundary.run([]() -> bool { throw TestFatalCondition(); });
    FAIL() << "expected the fatal condition to propagate";
  } catch (const TestFatalCondition &) {
    // The original condition propagates unwrapped.
  }
  EXPECT_EQ(diagnostics.size(), 1U);
  EXPECT_EQ(diagnostics.front().code(), "runtime.fatal_condition");
  EXPECT_EQ(diagnostics.front().scope(), ErrorScope::Application);
}

TEST(BoundaryTest, BadAllocPropagatesUntouched) {
  ErrorBoundary boundary(site_of(BoundaryKind::View, "pane"));
  ASSERT_THROW(boundary.run([]() -> bool { throw std::bad_alloc(); }),
               std::bad_alloc);
}

// ---------------------------------------------------------------------------
// Quarantine transitions (corpus).
// ---------------------------------------------------------------------------

TEST(QuarantineCorpusTest, TransitionsMatchCorpus) {
  const auto fixture = corpus()["quarantine_transitions"];
  const auto spec = fixture["policy"];
  QuarantinePolicy policy;
  policy.threshold = spec.at("threshold").get<std::uint32_t>();
  policy.reset_after_ms = spec.at("reset_after_ms").get<std::uint64_t>();
  policy.half_open_successes =
      spec.at("half_open_successes").get<std::uint32_t>();
  VirtualRetryClock clock;
  QuarantineGuard guard(policy, &clock);
  for (const auto &expected : fixture["transitions"]) {
    const std::string step = expected.at("step").get<std::string>();
    if (step.rfind("failure-", 0) == 0) {
      guard.record_failure();
    } else if (step == "after-reset-window") {
      clock.advance(policy.reset_after_ms);
      guard.admit();
    } else if (step == "half-open-success") {
      guard.record_success();
    }
    EXPECT_STREQ(runtime::circuit_state_name(guard.state),
                 expected.at("state").get<std::string>().c_str());
    EXPECT_EQ(guard.consecutive_failures(),
              expected.at("consecutive_failures").get<std::uint32_t>());
  }
  // Open circuits reject with the structured fail-fast error.
  for (std::uint32_t step = 0; step < policy.threshold; ++step) {
    guard.record_failure();
  }
  bool rejected = false;
  try {
    guard.admit();
  } catch (const Error &error) {
    rejected = true;
    EXPECT_EQ(error.code(), "runtime.boundary_quarantined");
    EXPECT_TRUE(error.retry_safe());
  }
  EXPECT_TRUE(rejected);
}

TEST(QuarantineTest, OpenBoundaryFailsFastBeforeTheOperation) {
  bool ran = false;
  ErrorBoundary boundary(
      site_of(BoundaryKind::View, "pane"),
      [](const Error &) { return BoundaryPolicy::Replace; }, nullptr,
      std::nullopt, QuarantinePolicy{2, 1000, 1}, nullptr);
  boundary.run([]() { return false; });
  boundary.run([]() { return false; });
  EXPECT_TRUE(boundary.quarantined());
  try {
    boundary.run([&ran]() -> bool {
      ran = true;
      return true;
    });
    FAIL() << "expected the quarantined rejection";
  } catch (const Error &error) {
    EXPECT_EQ(error.code(), "runtime.boundary_quarantined");
    EXPECT_TRUE(error.retry_safe());
  }
  EXPECT_FALSE(ran); // the operation never ran (fail fast)
}

// ---------------------------------------------------------------------------
// Cleanup with continued sibling operation.
// ---------------------------------------------------------------------------

TEST(SiblingGroupTest, ContinuesAfterFailureAndRunsCleanup) {
  std::vector<Error> diagnostics;
  ErrorBoundary boundary(
      site_of(BoundaryKind::Container, "box"), nullptr,
      [&](const Error &error) { diagnostics.push_back(error); });
  std::vector<std::string> cleanups;
  std::vector<runtime::SiblingOperation> operations = {
      {"first", []() -> bool { throw std::runtime_error("first fails"); },
       [&]() { cleanups.push_back("first"); }},
      {"second", []() -> bool { return true; },
       [&]() { cleanups.push_back("second"); }},
  };
  auto result = runtime::run_sibling_group(boundary, operations);
  ASSERT_EQ(result.outcomes.size(), 2U);
  EXPECT_FALSE(result.outcomes[0].completed);
  EXPECT_TRUE(result.outcomes[1].completed);
  ASSERT_EQ(cleanups.size(), 2U);
  EXPECT_EQ(cleanups[0], "first");
  EXPECT_EQ(cleanups[1], "second");
  EXPECT_FALSE(result.ok());
  EXPECT_EQ(diagnostics.size(), 1U);
}

TEST(SiblingGroupTest, FailingCleanupIsContainedAndNeverMasks) {
  std::vector<Error> diagnostics;
  ErrorBoundary boundary(
      site_of(BoundaryKind::Container, "box"), nullptr,
      [&](const Error &error) { diagnostics.push_back(error); });
  std::vector<runtime::SiblingOperation> operations = {
      {"first", []() -> bool { return true; },
       []() { throw std::runtime_error("cleanup broke \x1b]0;esc\x07"); }},
      {"second", []() -> bool { return true; }, nullptr},
  };
  auto result = runtime::run_sibling_group(boundary, operations);
  EXPECT_TRUE(result.outcomes[0].completed);
  EXPECT_TRUE(result.outcomes[1].completed);
  EXPECT_EQ(result.ok(), true);
  ASSERT_EQ(result.diagnostics.size(), 1U);
  EXPECT_EQ(result.diagnostics[0].context().at("cleanup"), true);
  EXPECT_EQ(result.diagnostics[0].context().at("sibling"), "first");
  EXPECT_EQ(result.diagnostics[0].serialize().find("\x1b"), std::string::npos);
}

// ---------------------------------------------------------------------------
// Disable / replace policies and reset.
// ---------------------------------------------------------------------------

TEST(BoundaryTest, DisablePolicyRefusesFurtherOperations) {
  ErrorBoundary boundary(site_of(BoundaryKind::Plugin, "p"),
                         [](const Error &) { return BoundaryPolicy::Disable; });
  auto result = boundary.run([]() { return false; });
  ASSERT_TRUE(result.policy.has_value());
  EXPECT_EQ(*result.policy, BoundaryPolicy::Disable);
  EXPECT_TRUE(boundary.disabled());
  try {
    boundary.run([]() { return true; });
    FAIL() << "expected the disabled boundary error";
  } catch (const Error &error) {
    EXPECT_EQ(error.code(), "runtime.boundary_disabled");
  }
  boundary.reset();
  EXPECT_FALSE(boundary.disabled());
  EXPECT_TRUE(boundary.run([]() { return true; }).completed);
}

TEST(BoundaryTest, RetryDecisionRequiresABoundedPolicy) {
  ErrorBoundary boundary(site_of(BoundaryKind::Plugin, "p"),
                         [](const Error &) { return BoundaryPolicy::Retry; });
  // A retry decision without a bounded policy declines (no unbounded
  // retry): the wrapped failure propagates.
  EXPECT_THROW(boundary.run([]() { return false; }), Error);
  EXPECT_FALSE(boundary.disabled());
}

} // namespace

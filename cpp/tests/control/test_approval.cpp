// Addressable approval FSM and retention tests.
#include <gtest/gtest.h>

#include <string>
#include <utility>
#include <vector>

#include <avui/control/approval.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/scope.hpp>

namespace avui::control::test {
namespace {

struct Harness {
    explicit Harness(ApprovalRegistryOptions options = {})
        : emitter([this] { return ++sequence; }, clock, "approval-test"),
          remembered({options.trusted, kDefaultRememberedPolicyTtlMs,
                      kMaximumRememberedPolicyDecisions, {}, {}, {}}),
          registry("avui://app/demo", scheduler, emitter,
                   [this](const Event& event) { events.push_back(event); },
                   options, nullptr, &remembered) {}

    static ApprovalRequest request(
        std::string identifier, std::int64_t timeout_ms = 60'000,
        ApprovalVerdict timeout_default = ApprovalVerdict::Deny) {
        ApprovalRequest value;
        value.identifier = std::move(identifier);
        value.capability = "filesystem.write";
        value.operation = "command.invoke";
        value.target = "avui://app/demo/command/files.write";
        value.arguments = {{"path", "/tmp/output"},
                           {"content", "[redacted]"}};
        value.origin = {ApprovalOriginKind::External, "orchestrator", "0.4",
                        "stdio"};
        value.risk = ApprovalRisk::High;
        value.trace_id = "trace-" + value.identifier;
        value.consequences = "Writes the selected output file.";
        value.preview_ref = "avui://app/demo/model/change-preview";
        value.timeout_ms = timeout_ms;
        value.timeout_default = timeout_default;
        return value;
    }

    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t sequence = 0;
    EventEmitter emitter;
    std::vector<Event> events;
    RememberedPolicyRegistry remembered;
    ApprovalRegistry registry;
};

TEST(ApprovalRegistry, OperatorDecisionUsesExactPresentedPath) {
    Harness harness({true, true, 64, 1'024});
    const ApprovalRecord requested =
        harness.registry.create(Harness::request("apr-1"));
    EXPECT_EQ(requested.address, "avui://app/demo/approval/apr-1");
    EXPECT_EQ(requested.state, ApprovalState::Requested);
    ASSERT_EQ(harness.events.size(), 1u);
    EXPECT_EQ(harness.events[0].type, "approval.requested");
    EXPECT_EQ(harness.events[0].trace_id, "trace-apr-1");

    EXPECT_EQ(harness.registry.present("apr-1").state,
              ApprovalState::Presented);
    const ApprovalRecord decided = harness.registry.decide_operator(
        "apr-1", ApprovalVerdict::Allow, ApprovalScope::Remembered);
    EXPECT_EQ(decided.state, ApprovalState::Decided);
    EXPECT_EQ(decided.verdict, ApprovalVerdict::Allow);
    EXPECT_EQ(decided.scope, ApprovalScope::Remembered);
    ASSERT_TRUE(decided.remembered_policy_id.has_value());
    EXPECT_EQ(harness.registry.remembered_policy_inspection().at("count"), 1);
    EXPECT_TRUE(harness.registry.revoke_remembered_policy(
        *decided.remembered_policy_id));
    EXPECT_EQ(decided.via, ApprovalVia::Operator);
    EXPECT_TRUE(decided.terminal());
    ASSERT_EQ(harness.events.size(), 3u);
    EXPECT_EQ(harness.events[1].type, "approval.presented");
    EXPECT_EQ(harness.events[2].type, "approval.decided");
    EXPECT_THROW(harness.registry.present("apr-1"), ApprovalError);
    EXPECT_THROW(harness.registry.decide_operator(
                     "apr-1", ApprovalVerdict::Deny),
                 ApprovalError);
}

TEST(ApprovalRegistry, PolicyAndTimeoutProduceDistinctTerminalStates) {
    Harness harness;
    harness.registry.create(Harness::request("policy"));
    const ApprovalRecord policy = harness.registry.decide_policy(
        "policy", ApprovalVerdict::Deny);
    EXPECT_EQ(policy.state, ApprovalState::Decided);
    EXPECT_EQ(policy.via, ApprovalVia::Policy);

    harness.registry.create(Harness::request("timeout", 1'000));
    harness.clock.advance_ms(1'000);
    EXPECT_EQ(harness.scheduler.run_due(), 1u);
    EXPECT_EQ(harness.queue.drain(), 1u);
    const auto timed_out = harness.registry.find("timeout");
    ASSERT_TRUE(timed_out.has_value());
    EXPECT_EQ(timed_out->state, ApprovalState::TimedOut);
    EXPECT_EQ(timed_out->verdict, ApprovalVerdict::Deny);
    EXPECT_FALSE(timed_out->scope.has_value());
    EXPECT_EQ(timed_out->via, ApprovalVia::TimeoutDefault);
    EXPECT_EQ(harness.events.back().type, "approval.timed_out");
}

TEST(ApprovalRegistry, TerminalSinkRunsExactlyOnceBeforeOrAfterDecision) {
    Harness harness;
    harness.registry.create(Harness::request("observed"));
    harness.registry.present("observed");
    std::vector<ApprovalRecord> observed;
    harness.registry.set_terminal_sink(
        "observed", [&observed](const ApprovalRecord& record) {
            observed.push_back(record);
        });
    harness.registry.decide_operator("observed", ApprovalVerdict::Deny);
    ASSERT_EQ(observed.size(), 1u);
    EXPECT_EQ(observed[0].state, ApprovalState::Decided);

    harness.registry.create(Harness::request("already-terminal"));
    const ApprovalRecord terminal = harness.registry.decide_policy(
        "already-terminal", ApprovalVerdict::Deny);
    std::size_t late_calls = 0;
    harness.registry.set_terminal_sink(
        "already-terminal",
        [&late_calls, &terminal](const ApprovalRecord& record) {
            EXPECT_EQ(record.updated_ms, terminal.updated_ms);
            ++late_calls;
        });
    EXPECT_EQ(late_calls, 1u);
    EXPECT_THROW(harness.registry.set_terminal_sink(
                     "observed", [](const ApprovalRecord&) {}),
                 ApprovalError);
}

TEST(ApprovalRegistry, RequesterTeardownWithdrawsWithoutGrant) {
    Harness harness;
    Scope requester(ScopeKind::Command, "write");
    harness.registry.create(Harness::request("scoped"), &requester);
    requester.teardown();
    const auto withdrawn = harness.registry.find("scoped");
    ASSERT_TRUE(withdrawn.has_value());
    EXPECT_EQ(withdrawn->state, ApprovalState::Withdrawn);
    EXPECT_FALSE(withdrawn->verdict.has_value());
    EXPECT_FALSE(withdrawn->scope.has_value());
    EXPECT_EQ(withdrawn->via, ApprovalVia::Withdrawn);
    EXPECT_EQ(harness.events.back().type, "approval.withdrawn");
}

TEST(ApprovalRegistry, TrustBoundsTimeoutAndRememberedScope) {
    Harness untrusted;
    EXPECT_THROW(untrusted.registry.create(Harness::request(
                     "unsafe", 1'000, ApprovalVerdict::Allow)),
                 ApprovalError);
    untrusted.registry.create(Harness::request("remember"));
    untrusted.registry.present("remember");
    EXPECT_THROW(untrusted.registry.decide_operator(
                     "remember", ApprovalVerdict::Allow,
                     ApprovalScope::Remembered),
                 ApprovalError);

    Harness trusted({true, false, 64, 1'024});
    trusted.registry.create(Harness::request(
        "trusted", 1'000, ApprovalVerdict::Allow));
    trusted.clock.advance_ms(1'000);
    trusted.scheduler.run_due();
    trusted.queue.drain();
    const auto allowed = trusted.registry.find("trusted");
    ASSERT_TRUE(allowed.has_value());
    EXPECT_EQ(allowed->verdict, ApprovalVerdict::Allow);
    EXPECT_EQ(allowed->scope, ApprovalScope::Once);
}

TEST(ApprovalRegistry, BoundsEvictOldestTerminalRecord) {
    Harness harness({false, false, 1, 2});
    harness.registry.create(Harness::request("one"));
    EXPECT_THROW(harness.registry.create(Harness::request("two")),
                 ApprovalError);
    harness.registry.decide_policy("one", ApprovalVerdict::Deny);
    harness.registry.create(Harness::request("two"));
    harness.registry.decide_policy("two", ApprovalVerdict::Deny);
    harness.registry.create(Harness::request("three"));
    EXPECT_EQ(harness.registry.identifiers(),
              (std::vector<std::string>{"two", "three"}));
    EXPECT_FALSE(harness.registry.find("one").has_value());
}

TEST(ApprovalRegistry, RequestIsValueOwnedAndCloseWithdrawsOnce) {
    Harness harness;
    ApprovalRequest request = Harness::request("close");
    harness.registry.create(request);
    request.arguments["path"] = "/changed";
    const auto retained = harness.registry.find("close");
    ASSERT_TRUE(retained.has_value());
    EXPECT_EQ(retained->request.arguments["path"], "/tmp/output");
    harness.registry.close();
    EXPECT_EQ(harness.events.back().type, "approval.withdrawn");
    EXPECT_TRUE(harness.registry.identifiers().empty());
    harness.registry.close();
    EXPECT_THROW(harness.registry.create(Harness::request("late")),
                 ApprovalError);
}

TEST(ApprovalRegistry, TransitionObserversAreIsolatedAndPresenterIsLeased) {
    Harness harness;
    std::vector<ApprovalRecord> observed;
    const auto hostile = harness.registry.add_transition_observer(
        [](const ApprovalRecord&) { throw std::runtime_error("boom"); });
    const auto listener = harness.registry.add_transition_observer(
        [&observed](const ApprovalRecord& record) { observed.push_back(record); });
    EXPECT_TRUE(harness.registry.claim_presenter("primary"));
    EXPECT_TRUE(harness.registry.claim_presenter("primary"));
    EXPECT_FALSE(harness.registry.claim_presenter("secondary"));
    harness.registry.create(Harness::request("observed"));
    harness.registry.present("observed");
    ASSERT_EQ(observed.size(), 2u);
    EXPECT_EQ(observed[0].state, ApprovalState::Requested);
    EXPECT_EQ(observed[1].state, ApprovalState::Presented);
    EXPECT_EQ(harness.registry.transition_observer_failures(), 2u);
    EXPECT_TRUE(harness.registry.remove_transition_observer(hostile));
    EXPECT_TRUE(harness.registry.remove_transition_observer(listener));
    EXPECT_FALSE(harness.registry.remove_transition_observer(listener));
    EXPECT_FALSE(harness.registry.release_presenter("secondary"));
    EXPECT_TRUE(harness.registry.release_presenter("primary"));
    EXPECT_TRUE(harness.registry.presenter_owner().empty());
}

TEST(ApprovalRegistry, PreviewReferenceMustBeCanonical) {
    ApprovalRequest request = Harness::request("invalid-preview");
    request.preview_ref = "relative-preview";
    EXPECT_THROW(request.validate(), ApprovalError);
}

} // namespace
} // namespace avui::control::test

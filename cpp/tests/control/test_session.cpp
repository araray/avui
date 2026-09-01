// Control-session FSM, grant, token, and teardown tests.
#include <gtest/gtest.h>

#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/control/approval.hpp>
#include <avui/control/session.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::control::test {
namespace {

struct Harness {
  explicit Harness(std::size_t max_sessions = 8)
      : emitter([this] { return ++sequence; }, clock, "session-test"),
        approvals("avui://app/demo", scheduler, emitter,
                  [this](const Event &event) { events.push_back(event); }),
        sessions(
            "avui://app/demo", scheduler, emitter,
            [this](const Event &event) { events.push_back(event); }, &approvals,
            [this] {
              return "capt_deterministic_token_" + std::to_string(++next_token);
            },
            max_sessions) {}

  static ClientIdentity identity(std::string name = "orchestrator") {
    return {std::move(name), "0.4", "stdio", "same-user"};
  }

  void connect(std::string identifier = "ses-1",
               SessionCleanupHooks hooks = {}) {
    sessions.connect(identifier, SessionAdapter::Mcp, identity(),
                     "trace-connect-" + identifier, std::move(hooks));
  }

  std::string activate(std::string identifier = "ses-1",
                       std::vector<CapabilityGrant> grants = {},
                       std::int64_t token_ttl_ms = 10'000) {
    sessions.authenticate(identifier, "trace-auth-" + identifier);
    return sessions
        .activate(identifier, {"2026-07-28"}, std::move(grants),
                  "trace-active-" + identifier, token_ttl_ms)
        .token.value;
  }

  Queue queue;
  VirtualClock clock;
  Scheduler scheduler{clock, queue};
  std::uint64_t sequence = 0;
  EventEmitter emitter;
  std::vector<Event> events;
  std::uint64_t next_token = 0;
  ApprovalRegistry approvals;
  SessionRegistry sessions;
};

TEST(SessionRegistry, ExactFsmEmitsIdentitySequenceAndExpiresAddress) {
  Harness harness;
  harness.connect();
  const auto connecting = harness.sessions.find("ses-1");
  ASSERT_TRUE(connecting.has_value());
  EXPECT_EQ(connecting->address, "avui://app/demo/session/ses-1");
  EXPECT_EQ(connecting->state, SessionState::Connecting);
  const std::string token =
      harness.activate("ses-1", {{GrantId::TreeRead, "*"}});
  EXPECT_EQ(token, "capt_deterministic_token_1");
  harness.sessions.pause("ses-1", "trace-pause", "operator pause");
  harness.sessions.resume("ses-1", "trace-resume");
  const SessionRecord disconnected = harness.sessions.disconnect(
      "ses-1", "trace-disconnect", "client goodbye");
  EXPECT_EQ(disconnected.state, SessionState::Disconnected);
  EXPECT_FALSE(harness.sessions.find("ses-1").has_value());
  const std::vector<std::string> expected = {
      "session.connecting", "session.authenticated", "session.active",
      "session.paused",     "session.resumed",       "session.disconnected"};
  ASSERT_EQ(harness.events.size(), expected.size());
  for (std::size_t index = 0; index < expected.size(); ++index) {
    EXPECT_EQ(harness.events[index].type, expected[index]);
    EXPECT_EQ(harness.events[index].payload.at("sessionSequence"), index + 1);
  }
  EXPECT_EQ(harness.events.back().payload.at("clientIdentity").at("name"),
            "orchestrator");
}

TEST(SessionRegistry, ConnectAndNegotiationTimeoutsRejectAndCleanup) {
  Harness harness;
  harness.connect("connect-timeout");
  harness.clock.advance_ms(10'000);
  EXPECT_EQ(harness.scheduler.run_due(), 1u);
  EXPECT_EQ(harness.queue.drain(), 1u);
  EXPECT_FALSE(harness.sessions.find("connect-timeout").has_value());
  EXPECT_EQ(harness.events.back().type, "session.rejected");
  EXPECT_EQ(harness.events.back().payload.at("reason"), "connect timeout");

  harness.connect("negotiate-timeout");
  harness.sessions.authenticate("negotiate-timeout", "trace-auth");
  harness.clock.advance_ms(10'000);
  EXPECT_EQ(harness.scheduler.run_due(), 1u);
  EXPECT_EQ(harness.queue.drain(), 1u);
  EXPECT_FALSE(harness.sessions.find("negotiate-timeout").has_value());
  EXPECT_EQ(harness.events.back().payload.at("reason"), "negotiation timeout");
}

TEST(SessionRegistry, ScopedGrantsAreIndependentRevocableAndTokensExpire) {
  Harness harness;
  harness.connect();
  const std::string token = harness.activate(
      "ses-1",
      {{GrantId::StateRead, "avui://app/demo/view/main/widget/*"},
       {GrantId::TreeRead, "*"}},
      1'000);
  EXPECT_EQ(
      harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                 "avui://app/demo/view/main/widget/status"),
      AuthorizationResult::Granted);
  EXPECT_EQ(
      harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                 "avui://app/demo/view/other/widget/status"),
      AuthorizationResult::OutOfScope);
  EXPECT_TRUE(harness.sessions.revoke("ses-1", GrantId::StateRead));
  EXPECT_FALSE(harness.sessions.revoke("ses-1", GrantId::StateRead));
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                       "avui://app/demo"),
            AuthorizationResult::Denied);
  harness.clock.advance_ms(1'000);
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::TreeRead,
                                       "avui://app/demo"),
            AuthorizationResult::TokenExpired);
}

TEST(SessionRegistry, SameCapabilitySupportsIndependentQualifiedGrants) {
  Harness harness;
  harness.connect();
  const std::string token = harness.activate(
      "ses-1", {{GrantId::StateRead, "resource.alpha"},
                {GrantId::StateRead, "resource.beta"}});
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                       "resource.alpha"),
            AuthorizationResult::Granted);
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                       "resource.beta"),
            AuthorizationResult::Granted);
  harness.sessions.grant("ses-1",
                         {GrantId::StateRead, "resource.gamma*"});
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                       "resource.gamma.child"),
            AuthorizationResult::Granted);
  EXPECT_TRUE(harness.sessions.revoke("ses-1", GrantId::StateRead,
                                      "resource.alpha"));
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                       "resource.alpha"),
            AuthorizationResult::OutOfScope);
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                       "resource.beta"),
            AuthorizationResult::Granted);
}

TEST(SessionRegistry, PauseQuarantineAndDisconnectRunCleanup) {
  Harness harness;
  std::vector<std::string> calls;
  SessionCleanupHooks hooks;
  hooks.cancel_cancellable = [&] { calls.push_back("cancel-cancellable"); };
  hooks.cancel_all = [&] { calls.push_back("cancel-all"); };
  hooks.suspend_subscriptions = [&] { calls.push_back("suspend"); };
  hooks.drop_subscriptions = [&] { calls.push_back("drop"); };
  hooks.release_transport = [&] { calls.push_back("release"); };
  hooks.flush_audit = [&] { calls.push_back("flush"); };
  harness.connect("ses-1", std::move(hooks));
  const std::string token =
      harness.activate("ses-1", {{GrantId::StateRead, "*"}});
  harness.sessions.pause("ses-1", "trace-pause", "policy");
  EXPECT_EQ(calls, (std::vector<std::string>{"cancel-cancellable", "suspend"}));
  harness.sessions.quarantine("ses-1", "trace-quarantine", "anomaly");
  EXPECT_EQ(harness.sessions.authorize("ses-1", token, GrantId::StateRead,
                                       "avui://app/demo"),
            AuthorizationResult::SessionNotActive);
  harness.sessions.disconnect("ses-1", "trace-disconnect", "review complete");
  EXPECT_EQ(calls, (std::vector<std::string>{"cancel-cancellable", "suspend",
                                             "cancel-all", "drop", "cancel-all",
                                             "drop", "release", "flush"}));
}

TEST(SessionRegistry, DisconnectWithdrawsOnlyOwnedPendingApprovals) {
  Harness harness;
  for (const auto &[identifier, session] :
       std::vector<std::pair<std::string, std::string>>{{"owned", "ses-1"},
                                                        {"other", "ses-2"}}) {
    ApprovalRequest request;
    request.identifier = identifier;
    request.capability = "filesystem.write";
    request.operation = "command.invoke";
    request.target = "avui://app/demo/command/files.write";
    request.arguments = {{"path", "[redacted]"}};
    request.origin = {ApprovalOriginKind::External, "orchestrator", "0.4",
                      "stdio"};
    request.risk = ApprovalRisk::High;
    request.trace_id = "trace-" + identifier;
    request.consequences = "Writes a file.";
    request.session_id = session;
    harness.approvals.create(std::move(request));
  }
  harness.connect();
  harness.activate();
  harness.sessions.disconnect("ses-1", "trace-disconnect", "client goodbye");
  ASSERT_TRUE(harness.approvals.find("owned").has_value());
  ASSERT_TRUE(harness.approvals.find("other").has_value());
  EXPECT_EQ(harness.approvals.find("owned")->state, ApprovalState::Withdrawn);
  EXPECT_EQ(harness.approvals.find("other")->state, ApprovalState::Requested);
}

TEST(SessionRegistry, BoundsCrossApplicationAndBaselineFailClosed) {
  Harness harness(1);
  harness.connect();
  EXPECT_THROW(harness.sessions.connect("ses-2", SessionAdapter::Mcp,
                                        Harness::identity(), "trace-connect"),
               SessionError);
  EXPECT_THROW(
      harness.activate("ses-1", {{GrantId::StateRead,
                                  "avui://app/other/view/main/widget/*"}}),
      SessionError);
  EXPECT_FALSE(harness.sessions.address_visible(
      "ses-1", "avui://app/demo/view/main/widget/status"));
}

TEST(SessionRegistry, CloseIsIdempotentAndAggregatesCleanupFailures) {
  Harness harness;
  SessionCleanupHooks hooks;
  hooks.cancel_all = [] { throw std::runtime_error("cancel failed"); };
  hooks.release_transport = [] { throw std::runtime_error("close failed"); };
  harness.connect("ses-1", std::move(hooks));
  harness.activate();
  try {
    harness.sessions.close();
    FAIL() << "expected SessionCleanupError";
  } catch (const SessionCleanupError &error) {
    EXPECT_EQ(error.errors().size(), 1u);
  }
  EXPECT_TRUE(harness.sessions.identifiers().empty());
  EXPECT_NO_THROW(harness.sessions.close());
  EXPECT_THROW(harness.connect("late"), SessionError);
}

} // namespace
} // namespace avui::control::test

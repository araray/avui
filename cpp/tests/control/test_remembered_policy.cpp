#include <gtest/gtest.h>

#include <limits>

#include <avui/control/policy.hpp>
#include <avui/control/remembered_policy.hpp>

namespace avui::control {
namespace {

TEST(RememberedPolicy, AcceptsProfileCapabilitySpellings) {
  EXPECT_EQ(remembered_policy_grant_from_string("process.execute"),
            GrantId::ProviderExec);
  EXPECT_EQ(remembered_policy_grant_from_string("network.http"),
            GrantId::NetAccess);
}

TEST(RememberedPolicy, MatchesExactAndPrefixPatternsWithinTrustAndExpiry) {
  std::int64_t now = 1000;
  RememberedPolicyRegistry registry(
      {true, 60'000, 8, [&] { return now; }, {}, {}});
  const auto exact = registry.remember(GrantId::DataExport, "model.export",
                                       "avui://app/demo/model/items",
                                       {{"format", "json"}, {"force", false}});
  EXPECT_TRUE(registry.matches(exact.identifier, GrantId::DataExport,
                               "model.export", "avui://app/demo/model/items",
                               {{"format", "json"}, {"force", false}}));
  EXPECT_FALSE(registry.matches(exact.identifier, GrantId::DataExport,
                                "model.export", "avui://app/demo/model/items",
                                {{"format", "json"}, {"force", true}}));

  persistence::SnapshotSection section{
      "avui.session/v1",
      3,
      {{"approvals",
        {{"remembered",
          nlohmann::json::array(
              {{{"id", "prefix"},
                {"capability", "fs.write"},
                {"scope", "scoped"},
                {"operation", "command.invoke"},
                {"target_pattern", "avui://app/demo/command/*"},
                {"argument_pattern", {{"path_prefix", "/srv/out"}}},
                {"created_ms", 500},
                {"expires_ms", 61'000},
                {"required_trust", "trusted"}}})}}}}};
  registry.restore(section);
  EXPECT_TRUE(registry.matches("prefix", GrantId::FsWrite, "command.invoke",
                               "avui://app/demo/command/save",
                               {{"path", "/srv/out/report.txt"}}));
  EXPECT_FALSE(registry.matches("prefix", GrantId::FsWrite, "command.invoke",
                                "avui://app/demo/command/save",
                                {{"path", "/tmp/report.txt"}}));
  now = 61'000;
  EXPECT_TRUE(registry.active().empty());
}

TEST(RememberedPolicy, RestoresOnlyTrustedValidRecordsAndRevokesImmediately) {
  std::vector<std::string> diagnostics;
  int changes = 0;
  RememberedPolicyRegistry registry(
      {true, 60'000, 8, [] { return 1000; }, [&] { ++changes; },
       [&](std::string message) {
         diagnostics.push_back(std::move(message));
       }});
  const auto record =
      registry.remember(GrantId::LifecycleControl, "lifecycle.control",
                        "avui://app/demo/view/main", {{"action", "stop"}});
  EXPECT_EQ(changes, 1);
  ASSERT_TRUE(registry.revoke(record.identifier));
  EXPECT_EQ(changes, 2);
  EXPECT_FALSE(registry.matches(
      record.identifier, GrantId::LifecycleControl, "lifecycle.control",
      "avui://app/demo/view/main", {{"action", "stop"}}));

  const auto section = registry.snapshot_section({{"session", {{"id", "s"}}}});
  EXPECT_EQ(section.fields.at("session").at("id"), "s");
  EXPECT_TRUE(section.fields.at("approvals").at("remembered").empty());

  RememberedPolicyRegistry untrusted({false,
                                      60'000,
                                      8,
                                      [] { return 1000; },
                                      {},
                                      [&](std::string message) {
                                        diagnostics.push_back(
                                            std::move(message));
                                      }});
  persistence::SnapshotSection populated = section;
  populated.fields["approvals"]["remembered"].push_back(
      {{"id", "stale"},
       {"capability", "data.export"},
       {"scope", "scoped"},
       {"operation", "model.export"},
       {"target_pattern", "avui://app/demo/model/items"},
       {"argument_pattern", nlohmann::json::object()},
       {"created_ms", 1},
       {"expires_ms", 60'001},
       {"required_trust", "trusted"}});
  untrusted.restore(populated);
  EXPECT_TRUE(untrusted.active().empty());
  EXPECT_FALSE(diagnostics.empty());
  EXPECT_THROW(untrusted.remember(GrantId::DataExport, "model.export", "*", {}),
               RememberedPolicyError);

  RememberedPolicyOptions disabled_options{true,
                                           60'000,
                                           8,
                                           [] { return 1000; },
                                           {},
                                           [&](std::string message) { diagnostics.push_back(std::move(message)); }};
  disabled_options.enabled = false;
  RememberedPolicyRegistry disabled(std::move(disabled_options));
  disabled.restore(populated);
  EXPECT_TRUE(disabled.active().empty());
  EXPECT_THROW(disabled.remember(GrantId::DataExport, "model.export", "*", {}),
               RememberedPolicyError);
}

TEST(RememberedPolicy, NeverPersistsSecretRevealOrApprovalAuthority) {
  RememberedPolicyRegistry registry(
      {true, 60'000, 8, [] { return 1000; }, {}, {}});
  EXPECT_THROW(
      registry.remember(GrantId::SecretReveal, "command.invoke", "*", {}),
      RememberedPolicyError);
  EXPECT_THROW(
      registry.remember(GrantId::ApprovalManage, "approval.decide", "*", {}),
      RememberedPolicyError);
}

TEST(RememberedPolicy, BoundsAndMalformedRestoreFailClosed) {
  std::vector<std::string> diagnostics;
  RememberedPolicyRegistry registry({true,
                                     60'000,
                                     1,
                                     [] { return 1'000; },
                                     {},
                                     [&](std::string message) {
                                       diagnostics.push_back(
                                           std::move(message));
                                     }});
  registry.remember(GrantId::DataExport, "model.export", "*",
                    nlohmann::json::object());
  EXPECT_THROW(registry.remember(GrantId::DataExport, "model.export", "*",
                                 nlohmann::json::object()),
               RememberedPolicyError);

  registry.restore(
      {"avui.session/v1",
       3,
       {{"approvals",
         {{"remembered", nlohmann::json::array({{{"invalid", true}}})}}}}});
  EXPECT_TRUE(registry.active().empty());
  EXPECT_FALSE(diagnostics.empty());

  RememberedPolicyRegistry overflowing(
      {true,
       60'000,
       1,
       [] { return std::numeric_limits<std::int64_t>::max(); },
       {},
       {}});
  EXPECT_THROW(overflowing.remember(GrantId::DataExport, "model.export", "*",
                                    nlohmann::json::object()),
               RememberedPolicyError);
}

TEST(RememberedPolicy, PolicyEngineAppliesAndRechecksRecordedDecision) {
  RememberedPolicyRegistry registry(
      {true, 60'000, 8, [] { return 1000; }, {}, {}});
  const auto remembered =
      registry.remember(GrantId::DataExport, "model.export",
                        "avui://app/demo/model/items", {{"format", "json"}});
  CapabilityPolicyEngine engine(
      {}, {}, &registry, {{"model.export", {12'000, ApprovalVerdict::Allow}}});
  CapabilityPolicyRequest request{
      GrantId::DataExport,           AuthorizationResult::Denied,
      "avui://app/demo/model/items", "model.export",
      SideEffectLevel::Critical,     "avui://app/demo/model/items",
      {{"format", "json"}},          "session",
      SessionAdapter::Host,          {"client", "1", "internal", "local"}};
  const auto granted = engine.evaluate(request);
  EXPECT_EQ(granted.verdict, CapabilityPolicyVerdict::Granted);
  EXPECT_EQ(granted.remembered_policy_id, remembered.identifier);

  ASSERT_TRUE(registry.revoke(remembered.identifier));
  const auto consent = engine.evaluate(request);
  EXPECT_EQ(consent.verdict, CapabilityPolicyVerdict::ConsentRequired);
  EXPECT_EQ(consent.timeout_ms, 12'000);
  EXPECT_EQ(consent.timeout_default, ApprovalVerdict::Allow);
}

} // namespace
} // namespace avui::control

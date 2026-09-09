// Mask-by-construction secret value and scoped reveal hostile tests
// (AVUI-SEC-006/018/019; file 14 §15.2.4, appendix S6 secret-injection
// sweep).
//
// Every test below tries to move a resolved secret onto an unprotected sink
// — stream, format, JSON, exception text, audit, stale token, hostile
// consumer — and must observe only the fixed mask.
#include <gtest/gtest.h>

#include <nlohmann/json.hpp>

#include <cstddef>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <type_traits>
#include <utility>
#include <vector>

#include <avui/secrets/provider.hpp>
#include <avui/secrets/value.hpp>

#include <cstring>

namespace avui::secrets::test {
namespace {

constexpr const char *kPlaintext = "hunter2-do-not-leak";

class MapSecretProvider final : public SecretProvider {
public:
  SecretResult resolve(std::string_view provider,
                       std::string_view path) override {
    if (provider == "vault" && path == "token") {
      return SecretResult::success(kPlaintext);
    }
    return SecretResult::failure(SecretError::NotFound);
  }
  std::vector<std::string> configured_providers() const override {
    return {"vault"};
  }
  SecretProbeResult probe(std::string_view provider) override {
    return provider == "vault"
               ? SecretProbeResult::reachable_result()
               : SecretProbeResult::failure(SecretError::ProviderUnavailable);
  }
};

class RecordingAuditSink final : public SecretRevealAuditSink {
public:
  void record(const SecretRevealEvent &event) override {
    if (explode) {
      throw std::runtime_error("audit sink is hostile");
    }
    events.push_back(event);
  }

  std::vector<SecretRevealEvent> events;
  bool explode = false;
};

SecretValue make_secret() { return SecretValue::take(std::string(kPlaintext)); }

std::string dump_event(const SecretRevealEvent &event) {
  return nlohmann::json{
      {"operation", event.operation}, {"purpose", event.purpose},
      {"reference", event.reference}, {"outcome", event.outcome},
      {"reason", event.reason},       {"at_ms", event.at_ms}}
      .dump();
}

// --- type-level protections -------------------------------------------------

static_assert(!std::is_copy_constructible_v<SecretValue>);
static_assert(!std::is_copy_assignable_v<SecretValue>);
static_assert(!std::is_convertible_v<SecretValue, std::string>);
static_assert(!std::is_convertible_v<SecretValue, std::string_view>);

template <typename, typename = void> struct has_equality : std::false_type {};
template <typename T>
struct has_equality<T, std::void_t<decltype(std::declval<const T &>() ==
                                            std::declval<const T &>())>>
    : std::true_type {};

static_assert(!has_equality<SecretValue>::value);
static_assert(!std::is_invocable_v<std::hash<SecretValue>, SecretValue &>);

template <typename, typename = void>
struct from_json_invocable : std::false_type {};
template <typename T>
struct from_json_invocable<
    T, std::void_t<decltype(nlohmann::adl_serializer<T>::from_json(
           std::declval<const nlohmann::json &>(), std::declval<T &>()))>>
    : std::true_type {};

static_assert(!from_json_invocable<SecretValue>::value);

// --- mask by construction ---------------------------------------------------

TEST(SecretValueMask, StreamAndExplicitFormEmitOnlyMask) {
  SecretValue secret = make_secret();
  std::ostringstream rendered;
  rendered << secret;
  EXPECT_EQ(rendered.str(), std::string(kSecretMask));
  EXPECT_EQ(secret.masked(), std::string(kSecretMask));
  // Byte length is disclosed; the bytes never are.
  EXPECT_EQ(secret.byte_size(), std::strlen(kPlaintext));
  EXPECT_FALSE(secret.empty());
}

TEST(SecretValueMask, JsonSerializationYieldsMaskAndCannotRoundTrip) {
  SecretValue secret = make_secret();
  nlohmann::json payload = secret;
  EXPECT_EQ(payload.dump(), nlohmann::json(std::string(kSecretMask)).dump());

  nlohmann::json nested{{"credentials", secret}, {"plain", "visible"}};
  EXPECT_EQ(nested.at("credentials").get<std::string>(),
            std::string(kSecretMask));
  EXPECT_EQ(nested.at("plain").get<std::string>(), "visible");
}

TEST(SecretValueMask, MoveWipesSourceAndClearZeroizes) {
  SecretValue secret = make_secret();
  SecretValue moved = std::move(secret);
  EXPECT_TRUE(secret.empty());
  EXPECT_EQ(secret.byte_size(), std::size_t{0});
  EXPECT_FALSE(moved.empty());

  moved.clear();
  EXPECT_TRUE(moved.empty());
  EXPECT_EQ(moved.masked(), std::string(kSecretMask));

  SecretValue assigned = SecretValue::take(std::string("second"));
  assigned = make_secret();
  EXPECT_EQ(assigned.byte_size(), std::strlen(kPlaintext));
  assigned = SecretValue::take(std::string("third"));
  EXPECT_EQ(assigned.byte_size(), std::size_t{5});
}

TEST(SecretValueMask, ExceptionTextAndFatalRenderingCarryNoValue) {
  SecretValue secret = make_secret();
  std::ostringstream fatal;
  fatal << "process-fatal: secret=" << secret;
  try {
    throw std::runtime_error(fatal.str());
  } catch (const std::exception &error) {
    EXPECT_NE(error.what(), nullptr);
    const std::string text = error.what();
    EXPECT_NE(text.find(kSecretMask), std::string::npos);
    EXPECT_EQ(text.find(kPlaintext), std::string::npos);
  }
}

// --- scoped reveal ----------------------------------------------------------

TEST(RevealScope, AuthorizedRevealIsScopedSinglePurposeAndAudited) {
  RecordingAuditSink sink;
  SecretRevealAuthority authority(SecretRevealLimits{}, &sink);
  authority.set_authorization_gate(
      [](std::string_view purpose) { return purpose == "operator-prompt"; });

  SecretValue secret = make_secret();
  SecretRevealScope scope;
  ASSERT_EQ(authority.open_scope("operator-prompt", scope),
            SecretRevealError::None);
  ASSERT_TRUE(scope.live());

  SecretRevealToken token;
  ASSERT_EQ(scope.reveal(secret, "vault/token", token),
            SecretRevealError::None);
  ASSERT_TRUE(token.valid());
  EXPECT_EQ(token.value(), std::string(kPlaintext));

  // Single-purpose: the budget is spent.
  SecretRevealToken second;
  EXPECT_EQ(scope.reveal(secret, "vault/token", second),
            SecretRevealError::ScopeExhausted);
  EXPECT_FALSE(second.valid());
  EXPECT_EQ(second.value(), std::string(""));

  scope.close();
  EXPECT_FALSE(scope.live());
  EXPECT_FALSE(token.valid());
  EXPECT_EQ(token.value(), std::string(""));

  ASSERT_EQ(sink.events.size(), std::size_t{4});
  EXPECT_EQ(sink.events[0].operation, "secrets.reveal.open-scope");
  EXPECT_EQ(sink.events[0].outcome, "granted");
  EXPECT_EQ(sink.events[1].operation, "secrets.reveal");
  EXPECT_EQ(sink.events[1].outcome, "granted");
  EXPECT_EQ(sink.events[1].reference, "vault/token");
  EXPECT_EQ(sink.events[2].outcome, "denied");
  EXPECT_EQ(sink.events[2].reason, "scope-exhausted");
  EXPECT_EQ(sink.events[3].operation, "secrets.reveal.close-scope");
}

TEST(RevealScope, ExpiredScopeDeniesRevealAndInvalidatesTokens) {
  RecordingAuditSink sink;
  std::uint64_t now_ms = 1'000;
  SecretRevealLimits limits;
  limits.scope_ttl_ms = 500;
  SecretRevealAuthority authority(limits, &sink, [&now_ms] { return now_ms; });
  authority.set_authorization_gate([](std::string_view) { return true; });

  SecretValue secret = make_secret();
  SecretRevealScope scope;
  ASSERT_EQ(authority.open_scope("prompt", scope), SecretRevealError::None);

  SecretRevealToken token;
  ASSERT_EQ(scope.reveal(secret, "vault/token", token),
            SecretRevealError::None);
  EXPECT_TRUE(token.valid());

  now_ms += 501;
  EXPECT_FALSE(token.valid());
  EXPECT_EQ(token.value(), std::string(""));
  SecretRevealToken after;
  EXPECT_EQ(scope.reveal(secret, "vault/token", after),
            SecretRevealError::ScopeExpired);
  EXPECT_EQ(sink.events.back().reason, "scope-expired");
  EXPECT_EQ(sink.events.back().outcome, "denied");
}

TEST(RevealScope, CloseInvalidatesOutstandingTokensImmediately) {
  RecordingAuditSink sink;
  SecretRevealAuthority authority(SecretRevealLimits{}, &sink);
  authority.set_authorization_gate([](std::string_view) { return true; });

  SecretValue secret = make_secret();
  SecretRevealScope scope;
  ASSERT_EQ(authority.open_scope("prompt", scope), SecretRevealError::None);
  SecretRevealToken token;
  ASSERT_EQ(scope.reveal(secret, "vault/token", token),
            SecretRevealError::None);
  EXPECT_EQ(token.value(), std::string(kPlaintext));

  scope.close();
  EXPECT_EQ(token.value(), std::string(""));
  SecretRevealToken stale;
  EXPECT_EQ(scope.reveal(secret, "vault/token", stale),
            SecretRevealError::ScopeClosed);

  // Clearing the underlying value also starves the token.
  SecretRevealScope fresh;
  ASSERT_EQ(authority.open_scope("prompt", fresh), SecretRevealError::None);
  SecretRevealToken live;
  ASSERT_EQ(fresh.reveal(secret, "vault/token", live), SecretRevealError::None);
  secret.clear();
  EXPECT_EQ(live.value(), std::string(""));
}

TEST(RevealScope, ScopeDestructionClosesAndFreesTheSlot) {
  RecordingAuditSink sink;
  SecretRevealLimits limits;
  limits.max_active_scopes = 1;
  SecretRevealAuthority authority(limits, &sink);
  authority.set_authorization_gate([](std::string_view) { return true; });

  SecretValue secret = make_secret();
  SecretRevealToken token;
  {
    SecretRevealScope scope;
    ASSERT_EQ(authority.open_scope("prompt", scope), SecretRevealError::None);
    ASSERT_EQ(scope.reveal(secret, "vault/token", token),
              SecretRevealError::None);
  }
  EXPECT_FALSE(token.valid());
  SecretRevealScope reopened;
  EXPECT_EQ(authority.open_scope("prompt", reopened), SecretRevealError::None);

  SecretRevealScope moved_to;
  moved_to = std::move(reopened);
  EXPECT_TRUE(moved_to.live());
  EXPECT_FALSE(reopened.live());
  EXPECT_EQ(reopened.reveal(secret, "vault/token", token),
            SecretRevealError::ScopeClosed);
}

TEST(RevealAuthority, MissingGateDefaultsToDeny) {
  RecordingAuditSink sink;
  SecretRevealAuthority authority(SecretRevealLimits{}, &sink);
  SecretValue secret = make_secret();
  SecretRevealScope scope;
  EXPECT_EQ(authority.open_scope("prompt", scope),
            SecretRevealError::NotAuthorized);
  EXPECT_FALSE(scope.live());
  ASSERT_FALSE(sink.events.empty());
  EXPECT_EQ(sink.events.back().outcome, "denied");
  EXPECT_EQ(sink.events.back().reason, "not-authorized");
  // And with no scope there is nowhere to reveal through.
  SecretRevealToken token;
  EXPECT_EQ(scope.reveal(secret, "vault/token", token),
            SecretRevealError::ScopeClosed);
}

TEST(RevealAuthority, GateDenialsAndPurposeBoundsAreAudited) {
  RecordingAuditSink sink;
  SecretRevealAuthority authority(SecretRevealLimits{}, &sink);
  authority.set_authorization_gate(
      [](std::string_view purpose) { return purpose == "trusted"; });
  SecretRevealScope scope;

  EXPECT_EQ(authority.open_scope("untrusted", scope),
            SecretRevealError::NotAuthorized);
  EXPECT_EQ(authority.open_scope("", scope), SecretRevealError::InvalidPurpose);
  std::string nul_purpose("bad");
  nul_purpose.push_back('\0');
  EXPECT_EQ(authority.open_scope(nul_purpose, scope),
            SecretRevealError::InvalidPurpose);
  EXPECT_EQ(authority.open_scope(std::string(256, 'p'), scope),
            SecretRevealError::TooLarge);

  ASSERT_EQ(authority.open_scope("trusted", scope), SecretRevealError::None);
  const std::string reason_log[] = {"not-authorized", "invalid-purpose",
                                    "invalid-purpose", "too-large"};
  for (const std::string &reason : reason_log) {
    ASSERT_FALSE(sink.events.empty());
    EXPECT_EQ(sink.events.front().outcome, "denied");
    EXPECT_EQ(sink.events.front().reason, reason);
    sink.events.erase(sink.events.begin());
  }
}

TEST(RevealAuthority, ActiveScopeCapacityIsBounded) {
  RecordingAuditSink sink;
  SecretRevealLimits limits;
  limits.max_active_scopes = 2;
  SecretRevealAuthority authority(limits, &sink);
  authority.set_authorization_gate([](std::string_view) { return true; });

  SecretRevealScope first;
  SecretRevealScope second;
  SecretRevealScope third;
  ASSERT_EQ(authority.open_scope("one", first), SecretRevealError::None);
  ASSERT_EQ(authority.open_scope("two", second), SecretRevealError::None);
  EXPECT_EQ(authority.open_scope("three", third),
            SecretRevealError::ScopeExhausted);
  first.close();
  EXPECT_EQ(authority.open_scope("three", third), SecretRevealError::None);
}

TEST(RevealAuthority, HostileAuditSinkCannotBreakRevealOrLeak) {
  RecordingAuditSink sink;
  sink.explode = true;
  SecretRevealAuthority authority(SecretRevealLimits{}, &sink);
  authority.set_authorization_gate([](std::string_view) { return true; });

  SecretValue secret = make_secret();
  SecretRevealScope scope;
  EXPECT_EQ(authority.open_scope("prompt", scope), SecretRevealError::None);
  SecretRevealToken token;
  EXPECT_EQ(scope.reveal(secret, "vault/token", token),
            SecretRevealError::None);
  EXPECT_EQ(token.value(), std::string(kPlaintext));
}

TEST(RevealAuthority, ConcurrentRevealSingleBudgetAdmitsExactlyOne) {
  RecordingAuditSink sink;
  SecretRevealLimits limits;
  limits.max_reveals_per_scope = 1;
  SecretRevealAuthority authority(limits, &sink);
  authority.set_authorization_gate([](std::string_view) { return true; });

  SecretValue secret = make_secret();
  SecretRevealScope scope;
  ASSERT_EQ(authority.open_scope("prompt", scope), SecretRevealError::None);

  std::vector<SecretRevealError> outcomes(2, SecretRevealError::Internal);
  std::vector<SecretRevealToken> tokens(2);
  std::thread first(
      [&] { outcomes[0] = scope.reveal(secret, "vault/token", tokens[0]); });
  std::thread second(
      [&] { outcomes[1] = scope.reveal(secret, "vault/token", tokens[1]); });
  first.join();
  second.join();

  const int granted = static_cast<int>(outcomes[0] == SecretRevealError::None) +
                      static_cast<int>(outcomes[1] == SecretRevealError::None);
  EXPECT_EQ(granted, 1);
  EXPECT_EQ(tokens[0].valid(), outcomes[0] == SecretRevealError::None);
  EXPECT_EQ(tokens[1].valid(), outcomes[1] == SecretRevealError::None);
}

TEST(RevealAudit, EventsNeverCarrySecretMaterial) {
  RecordingAuditSink sink;
  SecretRevealLimits limits;
  limits.max_reveals_per_scope = 8;
  SecretRevealAuthority authority(limits, &sink);
  authority.set_authorization_gate([](std::string_view) { return true; });

  SecretValue secret = make_secret();
  for (int attempt = 0; attempt < 8; ++attempt) {
    SecretRevealScope scope;
    ASSERT_EQ(authority.open_scope("prompt", scope), SecretRevealError::None);
    SecretRevealToken token;
    EXPECT_EQ(scope.reveal(secret, "vault/token", token),
              SecretRevealError::None);
  }
  ASSERT_FALSE(sink.events.empty());
  for (const SecretRevealEvent &event : sink.events) {
    const std::string rendered = dump_event(event);
    EXPECT_EQ(rendered.find(kPlaintext), std::string::npos);
    if (event.outcome == "denied") {
      // Every denial carries a closed reason spelling.
      EXPECT_FALSE(event.reason.empty());
    } else {
      EXPECT_EQ(event.reason, std::string(""));
    }
  }
}

// --- resolver integration ---------------------------------------------------

TEST(ResolveMasked, ResolverProducesMaskedCarrierReleasableOnlyInScope) {
  SecretResolver resolver(std::make_shared<MapSecretProvider>());
  SecretResolutionError error;
  SecretValue secret;
  ASSERT_TRUE(
      resolve_masked_reference(resolver, "vault", "token", secret, error));
  EXPECT_EQ(error.kind, SecretError::None);
  EXPECT_EQ(secret.masked(), std::string(kSecretMask));

  std::ostringstream rendered;
  rendered << secret;
  EXPECT_EQ(rendered.str(), std::string(kSecretMask));

  RecordingAuditSink sink;
  SecretRevealAuthority authority(SecretRevealLimits{}, &sink);
  authority.set_authorization_gate([](std::string_view) { return true; });
  SecretRevealScope scope;
  ASSERT_EQ(authority.open_scope("prompt", scope), SecretRevealError::None);
  SecretRevealToken token;
  ASSERT_EQ(scope.reveal(secret, "vault/token", token),
            SecretRevealError::None);
  EXPECT_EQ(token.value(), std::string(kPlaintext));

  SecretResolutionError failure;
  SecretValue missing;
  EXPECT_FALSE(
      resolve_masked_reference(resolver, "vault", "missing", missing, failure));
  EXPECT_EQ(failure.kind, SecretError::NotFound);
  EXPECT_TRUE(missing.empty());
}

TEST(RevealErrorKind, SpellingsAreTheCrossRuntimeContract) {
  EXPECT_EQ(to_string(SecretRevealError::None), std::string("none"));
  EXPECT_EQ(to_string(SecretRevealError::NotAuthorized),
            std::string("not-authorized"));
  EXPECT_EQ(to_string(SecretRevealError::ScopeClosed),
            std::string("scope-closed"));
  EXPECT_EQ(to_string(SecretRevealError::ScopeExpired),
            std::string("scope-expired"));
  EXPECT_EQ(to_string(SecretRevealError::ScopeExhausted),
            std::string("scope-exhausted"));
  EXPECT_EQ(to_string(SecretRevealError::InvalidPurpose),
            std::string("invalid-purpose"));
  EXPECT_EQ(to_string(SecretRevealError::TooLarge), std::string("too-large"));
  EXPECT_EQ(to_string(SecretRevealError::Internal), std::string("internal"));
}

} // namespace
} // namespace avui::secrets::test

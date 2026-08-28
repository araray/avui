// Injected secret-provider and bounded point-of-use resolver tests
// (AVUI-CFG-019/020).
#include <gtest/gtest.h>

#include <map>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/secrets/provider.hpp>

namespace avui::secrets::test {
namespace {

class FakeSecretProvider final : public SecretProvider {
  public:
    SecretResult resolve(std::string_view provider,
                         std::string_view path) override {
        ++calls[{std::string(provider), std::string(path)}];
        if (throw_on_resolve) {
            throw std::runtime_error("backend detail must not escape");
        }
        const auto found = values.find(
            {std::string(provider), std::string(path)});
        if (found == values.end()) {
            return SecretResult::failure(SecretError::NotFound);
        }
        return SecretResult::success(found->second);
    }

    std::vector<std::string> configured_providers() const override {
        return names;
    }

    SecretProbeResult probe(std::string_view provider) override {
        const auto found = probes.find(std::string(provider));
        return found == probes.end()
                   ? SecretProbeResult::failure(
                         SecretError::ProviderUnavailable)
                   : found->second;
    }

    std::map<std::pair<std::string, std::string>, std::string> values;
    std::map<std::pair<std::string, std::string>, int> calls;
    std::vector<std::string> names;
    std::map<std::string, SecretProbeResult> probes;
    bool throw_on_resolve = false;
};

TEST(SecretResolver, ResolvesOncePerOperationAndNeverRecurses) {
    auto provider = std::make_shared<FakeSecretProvider>();
    provider->values[{"vault", "token"}] = "s3cr3t";
    provider->values[{"vault", "reference-shaped"}] =
        "${secret:other/path}";
    provider->values[{"other", "path"}] = "must-not-appear";

    SecretResolver resolver(provider);
    SecretResolutionError error;
    std::string output;
    ASSERT_TRUE(resolver.resolve_text(
        "A=${secret:vault/token};B=${secret:vault/token}", output, error));
    EXPECT_EQ(output, "A=s3cr3t;B=s3cr3t");
    EXPECT_EQ(provider->calls[std::make_pair(std::string("vault"),
                                             std::string("token"))],
              1);
    ASSERT_EQ(resolver.resolved_values().size(), 1u);
    EXPECT_EQ(resolver.resolved_values().front(), "s3cr3t");

    ASSERT_TRUE(resolver.resolve_text(
        "${secret:vault/reference-shaped}", output, error));
    EXPECT_EQ(output, "${secret:other/path}");
    EXPECT_EQ(provider->calls[std::make_pair(std::string("other"),
                                             std::string("path"))],
              0);
}

TEST(SecretResolver, MissingProviderAndBackendExceptionsAreClosedErrors) {
    SecretResolutionError error;
    std::string output;
    SecretResolver missing(nullptr);
    EXPECT_FALSE(missing.resolve_text("${secret:vault/token}", output, error));
    EXPECT_EQ(error.kind, SecretError::ProviderUnavailable);
    EXPECT_EQ(resolution_error_message(error),
              "secret reference resolution failed: provider-unavailable");

    auto provider = std::make_shared<FakeSecretProvider>();
    provider->throw_on_resolve = true;
    SecretResolver throwing(provider);
    EXPECT_FALSE(
        throwing.resolve_text("${secret:vault/token}", output, error));
    EXPECT_EQ(error.kind, SecretError::Internal);
    EXPECT_EQ(resolution_error_message(error).find("backend detail"),
              std::string::npos);
}

TEST(SecretResolver, FailureWipesPartiallyResolvedOutput) {
    auto provider = std::make_shared<FakeSecretProvider>();
    provider->values[{"vault", "present"}] = "must-be-wiped";
    SecretResolver resolver(provider);
    SecretResolutionError error;
    std::string output = "old-sensitive-output";
    EXPECT_FALSE(resolver.resolve_text(
        "${secret:vault/present}/${secret:vault/missing}", output, error));
    EXPECT_EQ(error.kind, SecretError::NotFound);
    EXPECT_TRUE(output.empty());
}

TEST(SecretResolver, RejectsMalformedAndUnsafeTextValues) {
    auto provider = std::make_shared<FakeSecretProvider>();
    provider->values[{"vault", "nul"}] = std::string("a\0b", 3);
    provider->values[{"vault", "utf8"}] = std::string("\xC3\x28", 2);
    provider->values[{"vault", "large"}] = "12345";
    SecretResolutionLimits limits;
    limits.max_value_bytes = 4;
    SecretResolutionError error;
    std::string output;

    SecretResolver resolver(provider, limits);
    EXPECT_FALSE(resolver.resolve_text("${secret:vault/nul}", output, error));
    EXPECT_EQ(error.kind, SecretError::InvalidValue);

    SecretResolver invalid_utf8(provider, limits);
    EXPECT_FALSE(invalid_utf8.resolve_text("${secret:vault/utf8}", output,
                                           error));
    EXPECT_EQ(error.kind, SecretError::InvalidValue);

    SecretResolver too_large(provider, limits);
    EXPECT_FALSE(
        too_large.resolve_text("${secret:vault/large}", output, error));
    EXPECT_EQ(error.kind, SecretError::TooLarge);

    SecretResolver malformed(provider);
    EXPECT_FALSE(malformed.resolve_text("${secret:vault}", output, error));
    EXPECT_EQ(error.kind, SecretError::InvalidReference);
}

TEST(SecretResolver, EnforcesReferenceAndExpandedOutputBounds) {
    auto provider = std::make_shared<FakeSecretProvider>();
    provider->values[{"v", "a"}] = "abcd";
    SecretResolutionLimits limits;
    limits.max_references = 1;
    limits.max_output_bytes = 5;
    SecretResolutionError error;
    std::string output;

    SecretResolver output_bound(provider, limits);
    EXPECT_FALSE(
        output_bound.resolve_text("xx${secret:v/a}", output, error));
    EXPECT_EQ(error.kind, SecretError::TooLarge);

    SecretResolver count_bound(provider, limits);
    EXPECT_FALSE(count_bound.resolve_text(
        "${secret:v/a}${secret:v/a}", output, error));
    EXPECT_EQ(error.kind, SecretError::TooLarge);
    EXPECT_EQ(provider->calls[std::make_pair(std::string("v"),
                                             std::string("a"))],
              2);
}

TEST(SecretProviderContract, ErrorSpellingsAndProbeResultsAreStable) {
    EXPECT_STREQ(to_string(SecretError::None), "none");
    EXPECT_STREQ(to_string(SecretError::NotFound), "not-found");
    EXPECT_STREQ(to_string(SecretError::AccessDenied), "access-denied");
    EXPECT_STREQ(to_string(SecretError::InvalidValue), "invalid-value");
    EXPECT_TRUE(SecretProbeResult::reachable_result().reachable());
    EXPECT_FALSE(
        SecretProbeResult::failure(SecretError::None).reachable());
}

} // namespace
} // namespace avui::secrets::test

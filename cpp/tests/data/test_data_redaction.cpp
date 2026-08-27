// Secret redaction tests — AVUI-DAT-040: provider/binding diagnostics
// redact configured sensitive values BEFORE recording, deterministically.
#include <gtest/gtest.h>

#include <string>

#include <avui/data/redaction.hpp>

namespace avui::data::test {
namespace {

TEST(Redaction, SensitiveKeysMaskValuesInPayloads) {
    Redactor r;
    nlohmann::json payload = {
        {"exit_code", 1},
        {"stderr_head", "connect failed"},
        {"config", {{"api_key", "sk-123"}, {"host", "example.com"}}},
        {"Authorization", "Bearer abc"}, // case-insensitive
        {"nested", {{"list", nlohmann::json::array({{{"password", "pw"}}})}}},
    };
    r.redact(payload);
    EXPECT_EQ(payload.at("config").at("api_key"), "***REDACTED***");
    EXPECT_EQ(payload.at("Authorization"), "***REDACTED***");
    EXPECT_EQ(payload.at("nested").at("list")[0].at("password"),
              "***REDACTED***");
    // Non-sensitive fields are untouched.
    EXPECT_EQ(payload.at("exit_code"), 1);
    EXPECT_EQ(payload.at("stderr_head"), "connect failed");
    EXPECT_EQ(payload.at("config").at("host"), "example.com");
}

TEST(Redaction, ExplicitSecretValuesMaskInsideStrings) {
    Redactor r(RedactionPolicy{{}, {"hunter2", "s3cr3t-token"}});
    nlohmann::json payload = {{"log", "login failed for hunter2 at 10:00"},
                              {"note", "no secrets here"}};
    r.redact(payload);
    EXPECT_EQ(payload.at("log"), "login failed for ***REDACTED*** at 10:00");
    EXPECT_EQ(payload.at("note"), "no secrets here");
}

TEST(Redaction, FreeTextKeyValueSpansAreMasked) {
    Redactor r;
    // stderr heads / error digests carrying key=value secrets.
    EXPECT_EQ(r.redact_text("err: token=abc123 refused"),
              "err: token=***REDACTED*** refused");
    EXPECT_EQ(r.redact_text("password: sekrit, then more"),
              "password: ***REDACTED***, then more");
    // Non-sensitive keys stay.
    EXPECT_EQ(r.redact_text("exit=1 signal=9"), "exit=1 signal=9");
}

TEST(Redaction, Deterministic) {
    Redactor r(RedactionPolicy{{}, {"abc"}});
    const std::string input = "token=abc and abc again";
    EXPECT_EQ(r.redact_text(input), r.redact_text(input));
    nlohmann::json a = {{"secret", "x"}};
    nlohmann::json b = a;
    r.redact(a);
    r.redact(b);
    EXPECT_EQ(a, b);
}

TEST(Redaction, ExtraKeysExtendTheBuiltinSet) {
    Redactor r(RedactionPolicy{{"license"}, {}});
    nlohmann::json payload = {{"license_key", "LK-1"}, {"password", "x"}};
    r.redact(payload);
    EXPECT_EQ(payload.at("license_key"), "***REDACTED***");
    EXPECT_EQ(payload.at("password"), "***REDACTED***");
}

} // namespace
} // namespace avui::data::test

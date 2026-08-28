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

TEST(Redaction, ExplicitOnlyPassCoversKeysAndPrimitiveSpellings) {
    Redactor r(RedactionPolicy{{}, {"vault-key", "42", "true"}});
    nlohmann::json payload = {
        {"vault-key", "ordinary"},
        {"password", "not-the-resolved-value"},
        {"values", nlohmann::json::array({42, true, "x-vault-key-y"})},
    };
    r.redact_explicit_values(payload);
    EXPECT_EQ(payload.at("***REDACTED***"), "ordinary");
    // Live data is not masked merely because its key looks sensitive.
    EXPECT_EQ(payload.at("password"), "not-the-resolved-value");
    EXPECT_EQ(payload.at("values")[0], "***REDACTED***");
    EXPECT_EQ(payload.at("values")[1], "***REDACTED***");
    EXPECT_EQ(payload.at("values")[2], "x-***REDACTED***-y");
}

TEST(Redaction, StreamingPassMasksValuesAcrossChunkBoundaries) {
    RedactionPolicy policy{{}, {"s3cr3t", "s3cr3t-token"}};
    ExplicitValueStreamRedactor redactor(policy);
    std::string output;
    output += redactor.push("before s3");
    EXPECT_LE(redactor.pending_bytes(), std::string("s3cr3t-token").size() - 1);
    output += redactor.push("cr3t-token and s3cr");
    output += redactor.push("3t after");
    output += redactor.finish();
    EXPECT_EQ(output,
              "before ***REDACTED*** and ***REDACTED*** after");
    EXPECT_EQ(output.find("s3cr3t"), std::string::npos);
    EXPECT_EQ(redactor.pending_bytes(), 0u);
}

TEST(Redaction, GeneratedMasksAreNeverRescannedAsInput) {
    Redactor redactor(RedactionPolicy{{}, {"*", "R"}});
    EXPECT_EQ(redactor.redact_explicit_values("*R"),
              "***REDACTED******REDACTED***");
}

} // namespace
} // namespace avui::data::test

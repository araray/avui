// Shared avui.error/v1 conformance corpus (Schema 15.1, spec file 14
// §15.1.2) and structured-error-root contract. The fixture at
// tests/errors/avui_error_v1.json is consumed byte-identically by
// python/tests/test_errors_contract.py (task B00-E1 cross-runtime parity,
// AVUI-TEST-035 posture).
#include <gtest/gtest.h>

#include <fstream>
#include <stdexcept>

#include <avui/core/error.hpp>

namespace {

using avui::Error;
using avui::ErrorCategory;
using avui::ErrorConfigSource;
using avui::ErrorScope;

nlohmann::json corpus()
{
    std::ifstream input(std::string(AVUI_ERROR_DATA_DIR)
                        + "/avui_error_v1.json");
    if (!input) {
        throw std::runtime_error("missing shared error conformance corpus");
    }
    return nlohmann::json::parse(input);
}

nlohmann::json apply_case(
    const nlohmann::json& base, const nlohmann::json& test_case)
{
    nlohmann::json record = base;
    if (test_case.contains("patch")) {
        for (const auto& entry : test_case["patch"].items()) {
            record[entry.key()] = entry.value();
        }
    }
    if (test_case.contains("remove")) {
        for (const auto& key : test_case["remove"]) {
            record.erase(key.get<std::string>());
        }
    }
    return record;
}

TEST(ErrorScope, ClosedTaxonomyAndAbiProjection) {
    EXPECT_STREQ(avui::error_scope_name(ErrorScope::Property), "property");
    EXPECT_STREQ(avui::error_scope_name(ErrorScope::Widget), "widget");
    EXPECT_STREQ(avui::error_scope_name(ErrorScope::Provider), "provider");
    EXPECT_STREQ(avui::error_scope_name(ErrorScope::View), "view");
    EXPECT_STREQ(avui::error_scope_name(ErrorScope::Backend), "backend");
    EXPECT_STREQ(
        avui::error_scope_name(ErrorScope::Application), "application");

    ErrorScope parsed = ErrorScope::Property;
    EXPECT_TRUE(avui::error_scope_from_string("backend", parsed));
    EXPECT_EQ(parsed, ErrorScope::Backend);
    EXPECT_FALSE(avui::error_scope_from_string("network", parsed));

    // AVUI-REL-001 projection onto the closed C-ABI category set.
    EXPECT_EQ(
        avui::error_scope_abi_category(ErrorScope::Property),
        ErrorCategory::Config);
    EXPECT_EQ(
        avui::error_scope_abi_category(ErrorScope::Application),
        ErrorCategory::Runtime);
    EXPECT_EQ(
        avui::error_scope_abi_category(ErrorScope::Backend),
        ErrorCategory::Io);
}

TEST(Error, CompleteSchemaRecordFromSafeDefaults) {
    Error::Options options;
    options.code = "runtime.plain";
    Error error("plain framework failure", options);
    const nlohmann::json record = error.to_error_record();
    avui::Error::validate_error_record(record);
    EXPECT_EQ(record["schema"], "avui.error/v1");
    EXPECT_EQ(record["category"], "property");
    EXPECT_EQ(record["summary"], "plain framework failure");
    EXPECT_EQ(record["traceId"], "");
    EXPECT_EQ(record["retrySafe"], false);
    EXPECT_EQ(record["sanitized"]["applied"], true);
    EXPECT_EQ(record["sanitized"]["removed"], nlohmann::json::array());
    EXPECT_EQ(record["sanitized"]["secretsRedacted"], false);
    EXPECT_FALSE(record.contains("object"));
    EXPECT_FALSE(record.contains("lifecycleState"));
    EXPECT_FALSE(record.contains("sequence"));
    EXPECT_FALSE(record.contains("causeChain"));
}

TEST(Error, SharedCorpusValidCasesRoundTripStably) {
    const nlohmann::json cases = corpus();
    const nlohmann::json& base = cases.at("base");
    avui::Error::validate_error_record(base);
    for (const auto& test_case : cases.at("valid_cases")) {
        const nlohmann::json record = apply_case(base, test_case);
        avui::Error::validate_error_record(record);
        const Error error = Error::from_record(record);
        EXPECT_EQ(error.to_error_record(), record) << test_case["name"];
        const Error rebuilt = Error::from_record(std::string_view(error.serialize()));
        EXPECT_EQ(rebuilt.serialize(), error.serialize()) << test_case["name"];
    }
}

TEST(Error, SharedCorpusCanonicalSerializationsAreByteStable) {
    const nlohmann::json cases = corpus();
    const nlohmann::json& base = cases.at("base");
    for (const auto& entry : cases.at("canonical_serializations")) {
        Error error = Error::from_record(
            apply_case(base, nlohmann::json{{"name", entry["name"]}}));
        for (const auto& test_case : cases.at("valid_cases")) {
            if (test_case["name"] == entry["name"]) {
                error = Error::from_record(apply_case(base, test_case));
                break;
            }
        }
        EXPECT_EQ(error.serialize(), entry.at("bytes").get<std::string>())
            << entry["name"];
    }
}

TEST(Error, SharedCorpusInvalidCasesAreRejectedAtomically) {
    const nlohmann::json cases = corpus();
    const nlohmann::json& base = cases.at("base");
    for (const auto& test_case : cases.at("invalid_cases")) {
        const nlohmann::json record = apply_case(base, test_case);
        EXPECT_THROW(
            avui::Error::validate_error_record(record), std::invalid_argument)
            << test_case["name"];
        EXPECT_THROW(Error::from_record(record), std::invalid_argument)
            << test_case["name"];
    }
}

TEST(Error, SharedCorpusHostileCasesAreSanitizedIdentically) {
    const nlohmann::json cases = corpus();
    for (const auto& test_case : cases.at("hostile_cases")) {
        const nlohmann::json& input = test_case.at("input");
        Error::Options options;
        if (input.contains("secret_values")) {
            for (const auto& value : input["secret_values"]) {
                options.secret_values.push_back(value.get<std::string>());
            }
        }
        if (input.contains("remediation")) {
            options.remediation = input["remediation"].get<std::string>();
        }
        if (input.contains("detail")) {
            options.detail = input["detail"].get<std::string>();
        }
        const Error error(input["message"].get<std::string>(), options);
        const nlohmann::json record = error.to_error_record();
        for (const auto& expectation : test_case.at("expected").items()) {
            const std::string key = expectation.key();
            if (key == "sanitized.removed") {
                EXPECT_EQ(record["sanitized"]["removed"], expectation.value())
                    << test_case["name"];
            } else if (key == "sanitized.secretsRedacted") {
                EXPECT_EQ(
                    record["sanitized"]["secretsRedacted"], expectation.value())
                    << test_case["name"];
            } else {
                EXPECT_EQ(record[key], expectation.value()) << test_case["name"];
            }
        }
    }
}

TEST(Error, SecretsAreRedactedAndReferencesStayData) {
    Error::Options options;
    options.code = "io.provider_error";
    options.secret_values = {"s3cr3t"};
    const Error error("provider token s3cr3t rejected", options);
    EXPECT_EQ(error.summary(), "provider token ***REDACTED*** rejected");
    EXPECT_TRUE(error.sanitization().secrets_redacted);

    Error::Options reference_options;
    reference_options.code = "io.provider_error";
    reference_options.secret_values = {"hunter2"};
    const Error reference(
        "resolve ${secret:provider.token} with hunter2", reference_options);
    EXPECT_EQ(
        reference.summary(),
        "resolve ${secret:provider.token} with ***REDACTED***");
}

TEST(Error, HostileTextCannotPreventTheError) {
    Error::Options options;
    options.summary = "row \x1B[31mred\x1B[0m\x07 title";
    const Error error("hostile", options);
    EXPECT_EQ(error.summary(), "row red\xEF\xBF\xBD title");
    const auto& removed = error.sanitization().removed;
    EXPECT_TRUE(std::find(removed.begin(), removed.end(), "control-characters")
                != removed.end());
    EXPECT_TRUE(std::find(removed.begin(), removed.end(), "escape-sequences")
                != removed.end());
}

TEST(Error, SummaryIsBoundedSingleLine) {
    Error::Options options;
    options.summary = "alpha\nbeta\ngamma";
    EXPECT_EQ(Error("multi", options).summary(), "alpha beta gamma");

    Error::Options long_summary;
    long_summary.summary = std::string(600, 'x');
    const std::string bounded = Error("long", long_summary).summary();
    EXPECT_EQ(bounded.size(), 512);
    EXPECT_EQ(bounded.substr(509), "\xE2\x80\xA6");
}

TEST(Error, ClosedGrammarRejectionsAreStructuredAndBounded) {
    Error::Options bad_code;
    bad_code.code = "NOT STABLE";
    EXPECT_THROW(Error("bad", bad_code), std::invalid_argument);
    Error::Options bad_sequence;
    bad_sequence.sequence["task"] = 1;
    EXPECT_THROW(Error("bad", bad_sequence), std::invalid_argument);
    Error::Options bad_context;
    bad_context.context = nlohmann::json("not an object");
    EXPECT_THROW(Error("bad", bad_context), std::invalid_argument);
    try {
        Error("bad", [] {
            Error::Options options;
            options.code = std::string(200, 'a');
            return options;
        }());
        FAIL() << "expected rejection";
    } catch (const std::invalid_argument& failure) {
        EXPECT_TRUE(std::string(failure.what()).find("aaaa") == std::string::npos)
            << "hostile input must not be echoed";
    }
}

TEST(Error, CausesAreSanitizedBoundedAndCycleSafe) {
    Error::Options deep;
    for (int index = 0; index < 9; ++index) {
        deep.causes.push_back({"OSError", "cause"});
    }
    EXPECT_THROW(Error("deep", deep), std::invalid_argument);

    Error::Options secret;
    secret.secret_values = {"s3cr3t"};
    secret.causes = {{"OSError", "token s3cr3t leaked"}};
    const Error error("provider failed", secret);
    EXPECT_EQ(error.causes().at(0).message, "token ***REDACTED*** leaked");
    EXPECT_TRUE(error.sanitization().secrets_redacted);
}

TEST(Error, AbiProjectionCarriesClosedFields) {
    Error::Options options;
    options.code = "terminal.already_acquired";
    options.category = ErrorCategory::Runtime;
    options.address = "avui://app/ops/terminal";
    const Error error("terminal already acquired", options);
    const Error::AbiErrorObject abi = error.to_abi_error_object();
    EXPECT_EQ(abi.code, "terminal.already_acquired");
    EXPECT_EQ(abi.category, static_cast<std::int32_t>(ErrorCategory::Runtime));
    EXPECT_EQ(abi.retryable, 0);
    EXPECT_EQ(abi.message, "terminal already acquired");
    EXPECT_NE(abi.context_json.find("address"), std::string::npos);
}

TEST(Error, NonSlicingRootHoldsAllStateInBase) {
    Error::Options options;
    options.code = "runtime.error";
    options.trace_id = "trc_1";
    const Error error("derived", options);
    const Error& sliced = error; // value/reference usage never slices state
    EXPECT_EQ(sliced.trace_id(), "trc_1");
    EXPECT_TRUE(sliced.code() == "runtime.error");
}

} // namespace

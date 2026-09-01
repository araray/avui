// `avui.snapshot/v1` conformance and integrity — AVUI-SER-001/005.
#include <gtest/gtest.h>

#include <fstream>
#include <functional>
#include <limits>
#include <sstream>
#include <string>

#include <avui/persistence/snapshot.hpp>

namespace {

using avui::persistence::SnapshotEnvelope;
using avui::persistence::SnapshotError;
using avui::persistence::SnapshotErrorCode;
using avui::persistence::SnapshotSection;

nlohmann::json read_corpus() {
    std::ifstream input(std::string(AVUI_PERSISTENCE_DATA_DIR) +
                        "/snapshot_v1.json");
    if (!input) {
        throw std::runtime_error("cannot open snapshot conformance corpus");
    }
    std::ostringstream bytes;
    bytes << input.rdbuf();
    return nlohmann::json::parse(bytes.str());
}

SnapshotEnvelope sample() {
    SnapshotEnvelope value;
    value.snapshot_id = "snap-1";
    value.app = "demo";
    value.created_ms = 1;
    value.app_version = "1.0.0";
    value.sections.emplace(
        "widgets",
        SnapshotSection{"avui.widgets/v1", 1,
                        {{"count", 2}, {"label", "Olá"}, {"ratio", 0.5}}});
    return value;
}

void expect_code(const std::function<void()>& action,
                 SnapshotErrorCode expected) {
    try {
        action();
        FAIL() << "expected SnapshotError";
    } catch (const SnapshotError& error) {
        EXPECT_EQ(error.code(), expected);
    }
}

TEST(PersistenceSnapshot, SharedCorpusRoundTripsByteForByte) {
    const nlohmann::json corpus = read_corpus();
    ASSERT_EQ(corpus["$schema"], "avui.snapshot.conformance/v1");
    for (const auto& item : corpus["valid"]) {
        SCOPED_TRACE(item["name"].get<std::string>());
        const std::string encoded = item["encoded"].get<std::string>();
        const SnapshotEnvelope decoded = avui::persistence::decode_snapshot(
            encoded, item["expected_app"].get<std::string>());
        EXPECT_EQ(avui::persistence::encode_snapshot(decoded), encoded);
    }
}

TEST(PersistenceSnapshot, CanonicalEncodingMatchesSha256Commitment) {
    const SnapshotEnvelope value = sample();
    EXPECT_EQ(avui::persistence::snapshot_digest(value),
              "sha256:5e141f19b660ff626b99fa226ab3452fb743feae8e9d253905004bc7ad4f9175");
    const std::string encoded = avui::persistence::encode_snapshot(value);
    EXPECT_EQ(avui::persistence::decode_snapshot(encoded, "demo").sections
                  .at("widgets")
                  .fields,
              value.sections.at("widgets").fields);
}

TEST(PersistenceSnapshot, RejectsWrongAppAndTamperedContent) {
    const std::string encoded = avui::persistence::encode_snapshot(sample());
    expect_code(
        [&] { (void)avui::persistence::decode_snapshot(encoded, "other"); },
        SnapshotErrorCode::AppMismatch);

    std::string tampered = encoded;
    const std::size_t position = tampered.find("\"count\":2");
    ASSERT_NE(position, std::string::npos);
    tampered[position + 8] = '3';
    expect_code(
        [&] { (void)avui::persistence::decode_snapshot(tampered, "demo"); },
        SnapshotErrorCode::IntegrityMismatch);
}

TEST(PersistenceSnapshot, RejectsMalformedYamlDuplicateAndUnknownFields) {
    expect_code(
        [] {
            (void)avui::persistence::decode_snapshot(
                "app: demo\nsections: {}\n", "demo");
        },
        SnapshotErrorCode::MalformedJson);
    expect_code(
        [] {
            (void)avui::persistence::decode_snapshot(
                R"({"$schema":"avui.snapshot/v1","$schema":"avui.snapshot/v1"})",
                "demo");
        },
        SnapshotErrorCode::MalformedJson);

    nlohmann::json document = avui::persistence::snapshot_to_json(sample());
    document["extra"] = true;
    expect_code(
        [&] { (void)avui::persistence::snapshot_from_json(document, "demo"); },
        SnapshotErrorCode::InvalidDocument);
}

TEST(PersistenceSnapshot, EnforcesExactJsonAndStructuralBounds) {
    SnapshotEnvelope invalid = sample();
    invalid.sections.at("widgets").fields = nlohmann::json::array();
    expect_code(
        [&] { (void)avui::persistence::encode_snapshot(invalid); },
        SnapshotErrorCode::InvalidDocument);

    invalid = sample();
    invalid.sections.at("widgets").fields = {
        {"value", std::numeric_limits<double>::quiet_NaN()}};
    expect_code(
        [&] { (void)avui::persistence::encode_snapshot(invalid); },
        SnapshotErrorCode::InvalidDocument);

    nlohmann::json nested = nullptr;
    for (int index = 0; index < 66; ++index) {
        nested = nlohmann::json::array({std::move(nested)});
    }
    invalid = sample();
    invalid.sections.at("widgets").fields = {{"nested", std::move(nested)}};
    expect_code(
        [&] { (void)avui::persistence::encode_snapshot(invalid); },
        SnapshotErrorCode::InvalidDocument);

    std::string excessive_json(66, '[');
    excessive_json += "null";
    excessive_json.append(66, ']');
    expect_code(
        [&] {
            (void)avui::persistence::decode_snapshot(excessive_json, "demo");
        },
        SnapshotErrorCode::InvalidDocument);
}

TEST(PersistenceSnapshot, EnforcesConfiguredSizeCeiling) {
    const std::string encoded = avui::persistence::encode_snapshot(sample());
    expect_code(
        [&] {
            (void)avui::persistence::encode_snapshot(sample(),
                                                      encoded.size() - 1);
        },
        SnapshotErrorCode::Oversize);
    expect_code(
        [&] {
            (void)avui::persistence::decode_snapshot(
                encoded, "demo", encoded.size() - 1);
        },
        SnapshotErrorCode::Oversize);
}

} // namespace

// Sample envelope tests — Schema 7.1 `avui.sample/v1` (AVUI-DAT-009):
// deterministic JSON round-trip, monotonic/sequence invariants, quality
// encoding, and schema validation.
#include <gtest/gtest.h>

#include <string>

#include <avui/data/sample.hpp>

namespace avui::data::test {
namespace {

Sample make_sample() {
    Sample s;
    s.value = nlohmann::json{
        {"container", "web"}, {"cpu_pct", 12.4}, {"mem_bytes", 402653184}};
    s.timestamp_ms = 88123412;
    s.wall_timestamp_ms = 1787702400123LL;
    s.sequence = 1042;
    s.source_id = "avui://app/ops/provider/container_stats";
    s.quality = SampleQuality::Good;
    s.metadata = nlohmann::json{{"duration_ms", 38},
                                {"exit_code", 0},
                                {"records", 17},
                                {"malformed", 0}};
    return s;
}

TEST(SampleEnvelope, RoundTripsByteIdentical) {
    // The serialized envelope is a shared conformance artifact: it must be
    // deterministic.
    const Sample s = make_sample();
    const std::string wire = s.serialize();
    const Sample back = Sample::deserialize(wire);
    EXPECT_EQ(back.serialize(), wire);
    EXPECT_EQ(back.value, s.value);
    EXPECT_EQ(back.timestamp_ms, s.timestamp_ms);
    EXPECT_EQ(back.wall_timestamp_ms, s.wall_timestamp_ms);
    EXPECT_EQ(back.sequence, s.sequence);
    EXPECT_EQ(back.source_id, s.source_id);
    EXPECT_EQ(back.quality, s.quality);
    EXPECT_EQ(back.metadata, s.metadata);
}

TEST(SampleEnvelope, MatchesSchema71ExampleShape) {
    const Sample s = make_sample();
    const nlohmann::json j = s.to_json();
    EXPECT_EQ(j.at("$schema"), "avui.sample/v1");
    EXPECT_TRUE(j.at("timestamp_ms").is_number_integer());
    EXPECT_TRUE(j.at("sequence").is_number_unsigned());
    EXPECT_EQ(j.at("quality"), "good");
    EXPECT_TRUE(j.at("metadata").is_object());
}

TEST(SampleEnvelope, DeterministicLexicographicKeyOrder) {
    // nlohmann's ordered object gives canonical (sorted) key order, the
    // same convention as DisplayList/Event JSON.
    const std::string wire = make_sample().serialize();
    const auto pos = [](const std::string& hay, const std::string& needle) {
        return hay.find(needle);
    };
    ASSERT_NE(pos(wire, "\"$schema\""), std::string::npos);
    EXPECT_LT(pos(wire, "\"$schema\""), pos(wire, "\"metadata\""));
    EXPECT_LT(pos(wire, "\"metadata\""), pos(wire, "\"quality\""));
    EXPECT_LT(pos(wire, "\"quality\""), pos(wire, "\"sequence\""));
    EXPECT_LT(pos(wire, "\"sequence\""), pos(wire, "\"source_id\""));
    EXPECT_LT(pos(wire, "\"source_id\""), pos(wire, "\"timestamp_ms\""));
    EXPECT_LT(pos(wire, "\"timestamp_ms\""), pos(wire, "\"value\""));
    EXPECT_LT(pos(wire, "\"value\""), pos(wire, "\"wall_timestamp_ms\""));
}

TEST(SampleEnvelope, OptionalWallTimestamp) {
    Sample s = make_sample();
    s.wall_timestamp_ms.reset();
    const Sample back = Sample::deserialize(s.serialize());
    EXPECT_FALSE(back.wall_timestamp_ms.has_value());
    // Absent or null are both accepted (Table 7.5: optional field).
    nlohmann::json j = s.to_json();
    j.erase("wall_timestamp_ms");
    EXPECT_NO_THROW(Sample::from_json(j));
}

TEST(SampleEnvelope, QualityStringRoundTrip) {
    for (const SampleQuality q : {SampleQuality::Good, SampleQuality::Stale,
                                  SampleQuality::Degraded,
                                  SampleQuality::Error}) {
        SampleQuality parsed{};
        ASSERT_TRUE(sample_quality_from_string(to_string(q), parsed));
        EXPECT_EQ(parsed, q);
    }
    SampleQuality ignored{};
    EXPECT_FALSE(sample_quality_from_string("fresh", ignored));
}

TEST(SampleEnvelope, QualityTransitionsSurviveTheWire) {
    // Quality is manager-assigned from lifecycle state (Table 7.5); every
    // value must round-trip so downstream freshness sees exactly what the
    // manager saw.
    for (const SampleQuality q : {SampleQuality::Good, SampleQuality::Stale,
                                  SampleQuality::Degraded,
                                  SampleQuality::Error}) {
        Sample s = make_sample();
        s.quality = q;
        EXPECT_EQ(Sample::deserialize(s.serialize()).quality, q);
    }
}

TEST(SampleEnvelope, ValidationRejectsBadShapes) {
    Sample good = make_sample();

    {
        Sample s = good;
        s.timestamp_ms = -1;
        EXPECT_THROW(s.validate(), SampleError);
    }
    {
        Sample s = good;
        s.source_id = "not-an-address";
        EXPECT_THROW(s.validate(), SampleError);
    }
    {
        // Provenance is a provider address, not any avui:// object.
        Sample s = good;
        s.source_id = "avui://app/ops/model/containers";
        EXPECT_THROW(s.validate(), SampleError);
    }
    {
        Sample s = good;
        s.metadata = nlohmann::json::array();
        EXPECT_THROW(s.validate(), SampleError);
    }
    {
        nlohmann::json j = good.to_json();
        j["$schema"] = "avui.sample/v0";
        EXPECT_THROW(Sample::from_json(j), SampleError);
    }
    {
        nlohmann::json j = good.to_json();
        j["quality"] = "fresh";
        EXPECT_THROW(Sample::from_json(j), SampleError);
    }
    {
        nlohmann::json j = good.to_json();
        j["sequence"] = -3; // not unsigned
        EXPECT_THROW(Sample::from_json(j), SampleError);
    }
    {
        nlohmann::json j = good.to_json();
        j.erase("value"); // required field
        EXPECT_THROW(Sample::from_json(j), SampleError);
    }
    EXPECT_THROW(Sample::deserialize("{ not json"), SampleError);
}

TEST(SampleEnvelope, FreshnessFieldsAreMonotonicIntegers) {
    // AVUI-DAT-009: freshness/ordering decisions use timestamp_ms
    // (monotonic) and sequence, never wall-clock — both serialize as plain
    // integers with no float drift.
    Sample s = make_sample();
    s.timestamp_ms = 0; // virtual-clock origin is a valid timestamp
    EXPECT_NO_THROW(s.validate());
    const nlohmann::json j = s.to_json();
    EXPECT_TRUE(j.at("timestamp_ms").is_number_integer());
    EXPECT_TRUE(j.at("wall_timestamp_ms").is_number_integer());
}

} // namespace
} // namespace avui::data::test

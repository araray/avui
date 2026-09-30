#include <avui/control/envelope.hpp>

#include <filesystem>
#include <fstream>
#include <limits>
#include <string>

#include <gtest/gtest.h>

namespace {

nlohmann::json corpus() {
  const std::filesystem::path path =
      std::filesystem::path(AVUI_CONTROL_DATA_DIR) / "envelopes.json";
  std::ifstream stream(path);
  if (!stream) {
    throw std::runtime_error("cannot open control envelope corpus");
  }
  return nlohmann::json::parse(stream, nullptr, true, true);
}

} // namespace

TEST(ControlEnvelope, SharedValidCorpusNormalizesAndRoundTrips) {
  // Named corpus local: see test_capability_profile.cpp (MSVC temporary-
  // lifetime sensitivity of the `corpus().at(...)` range form).
  const nlohmann::json corpus_value = corpus();
  for (const auto &fixture : corpus_value.at("valid")) {
    const auto &document = fixture.at("document");
    const auto expected =
        fixture.contains("normalized") ? fixture.at("normalized") : document;
    const auto envelope = avui::control::ControlEnvelope::from_json(document);
    EXPECT_EQ(envelope.to_json(), expected) << fixture.at("name");
    EXPECT_EQ(avui::control::decode_control_envelope(
                  avui::control::encode_control_envelope(envelope))
                  .to_json(),
              expected)
        << fixture.at("name");
  }
}

TEST(ControlEnvelope, SharedInvalidCorpusReportsCanonicalErrorCodes) {
  const nlohmann::json invalid_corpus = corpus();
  for (const auto &fixture : invalid_corpus.at("invalid")) {
    try {
      if (fixture.contains("payload")) {
        (void)avui::control::decode_control_envelope(
            fixture.at("payload").get<std::string>());
      } else {
        (void)avui::control::ControlEnvelope::from_json(fixture.at("document"));
      }
      FAIL() << "accepted invalid fixture " << fixture.at("name");
    } catch (const avui::control::ControlEnvelopeError &error) {
      EXPECT_EQ(avui::control::to_string(error.code()),
                fixture.at("code").get<std::string>())
          << fixture.at("name");
    }
  }
}

TEST(ControlEnvelope, DefaultTimeoutAndArgumentsAreValueOwned) {
  const auto envelope = avui::control::ControlEnvelope::from_json({
      {"envelope", "avui.control/v1"},
      {"id", "req-owned"},
      {"method", "inspect"},
      {"target", "avui://app/demo"},
      {"arguments", {{"nested", {{"value", 1}}}}},
      {"traceId", "trace-owned"},
  });
  EXPECT_EQ(envelope.effective_timeout_ms(), 2000u);
  auto copied = envelope;
  copied.arguments["nested"]["value"] = 2;
  EXPECT_EQ(envelope.arguments.at("nested").at("value"), 1);
}

TEST(ControlEnvelope, RejectsOversizeBeforeJsonParsing) {
  const std::string payload = "{" + std::string(1024, 'x');
  try {
    (void)avui::control::decode_control_envelope(payload, 1024);
    FAIL() << "accepted oversize envelope";
  } catch (const avui::control::ControlEnvelopeError &error) {
    EXPECT_EQ(error.code(), avui::control::ControlErrorCode::ValidationFailed);
    EXPECT_NE(std::string(error.what()).find("ceiling"), std::string::npos);
  }
}

TEST(ControlEnvelope, RejectsNonFiniteAndExcessiveNesting) {
  nlohmann::json document = {
      {"envelope", "avui.control/v1"},
      {"id", "req-bounds"},
      {"method", "inspect"},
      {"target", "avui://app/demo"},
      {"arguments", {{"value", std::numeric_limits<double>::quiet_NaN()}}},
      {"traceId", "trace-bounds"},
  };
  EXPECT_THROW((void)avui::control::ControlEnvelope::from_json(document),
               avui::control::ControlEnvelopeError);

  nlohmann::json nested = nlohmann::json::object();
  nlohmann::json *cursor = &nested;
  for (int index = 0; index < 66; ++index) {
    (*cursor)["child"] = nlohmann::json::object();
    cursor = &(*cursor)["child"];
  }
  document["arguments"] = std::move(nested);
  EXPECT_THROW((void)avui::control::ControlEnvelope::from_json(document),
               avui::control::ControlEnvelopeError);
}

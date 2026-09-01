#include <avui/control/capability_profile.hpp>

#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>

#include <gtest/gtest.h>

namespace {

nlohmann::json corpus() {
  const std::filesystem::path path =
      std::filesystem::path(AVUI_CONTROL_DATA_DIR) / "capability_profiles.json";
  std::ifstream stream(path);
  if (!stream) {
    throw std::runtime_error("cannot open control capability corpus");
  }
  return nlohmann::json::parse(stream, nullptr, true, true);
}

} // namespace

TEST(ControlCapabilityProfile, SharedValidCorpusRoundTripsExactly) {
  for (const auto &fixture : corpus().at("valid")) {
    const nlohmann::json &document = fixture.at("document");
    const auto profile =
        avui::control::ImplementationCapabilityProfile::from_json(document);
    EXPECT_EQ(profile.to_json(), document) << fixture.at("name");
    EXPECT_EQ(avui::control::ImplementationCapabilityProfile::deserialize(
                  profile.serialize())
                  .to_json(),
              document)
        << fixture.at("name");
  }
}

TEST(ControlCapabilityProfile, SharedInvalidCorpusIsRejected) {
  for (const auto &fixture : corpus().at("invalid")) {
    EXPECT_THROW(
        (void)avui::control::ImplementationCapabilityProfile::from_json(
            fixture.at("document")),
        avui::control::CapabilityProfileError)
        << fixture.at("name");
  }
}

TEST(ControlCapabilityProfile, CatalogMatchesCompleteFile10Vocabulary) {
  const nlohmann::json document = corpus().at("valid").at(1).at("document");
  EXPECT_EQ(document.at("controlPlane").at("operations"),
            avui::control::control_operations());
  EXPECT_EQ(document.at("grants"), avui::control::control_grants());
}

TEST(ControlCapabilityProfile, CurrentBuildAdvertisesOnlyCompleteRows) {
  const nlohmann::json profile =
      avui::control::current_implementation_capability_profile().to_json();
  EXPECT_EQ(profile.at("profile"), "avui.capability/v1");
  EXPECT_EQ(profile.at("controlPlane").at("envelopeVersions"),
            nlohmann::json::array({"avui.control/v1"}));
  EXPECT_EQ(profile.at("controlPlane").at("operations"),
            nlohmann::json::array(
                {"inspect", "list", "get", "watch", "command.invoke",
                 "property.set", "focus.set", "selection.apply", "scroll.to",
                 "input.inject", "provider.refresh", "binding.update",
                 "model.export", "snapshot.capture", "snapshot.restore",
                 "approval.decide", "lifecycle.control"}));
  EXPECT_EQ(profile.at("grants"), avui::control::control_grants());
  EXPECT_EQ(profile.at("limits").at("maxSessions"), 8);
  EXPECT_EQ(profile.at("limits").at("maxSubscriptionsPerSession"), 64);
  EXPECT_FALSE(profile.at("protocols").at("mcp").at("present").get<bool>());
  EXPECT_FALSE(profile.at("protocols").at("ahp").at("present").get<bool>());
#ifdef _WIN32
  ASSERT_EQ(profile.at("deviations").size(), 1u);
  EXPECT_EQ(profile.at("deviations").at(0).at("id"), "PLATFORM-SER-013");
#else
  EXPECT_TRUE(profile.at("deviations").empty());
#endif
}

TEST(ControlCapabilityProfile, RejectsMalformedJson) {
  EXPECT_THROW(
      (void)avui::control::ImplementationCapabilityProfile::deserialize("{"),
      avui::control::CapabilityProfileError);
}

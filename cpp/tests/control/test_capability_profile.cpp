#include <avui/control/capability_profile.hpp>

#include <cstdio>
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
  nlohmann::json parsed = nlohmann::json::parse(stream, nullptr, true, true);
  {
    std::FILE *diag = std::fopen("c:/aaiv/apps/avui/diag.txt", "a");
    if (diag != nullptr) {
      std::fprintf(diag, "CORPUS-DIAG path=%s type=%d\n",
                   path.string().c_str(), static_cast<int>(parsed.type()));
      std::fclose(diag);
    }
  }
  return parsed;
}

} // namespace

namespace {
void diag(const char *message, const char *detail = "") {
  std::FILE *handle = std::fopen("c:/aaiv/apps/avui/diag.txt", "a");
  if (handle != nullptr) {
    std::fprintf(handle, "%s %s\n", message, detail);
    std::fclose(handle);
  }
}
} // namespace

TEST(ControlCapabilityProfile, SharedValidCorpusRoundTripsExactly) {
  diag("BEGIN-TEST");
  const nlohmann::json corpus_value = corpus();
  diag("CORPUS-TOP-TYPE-", std::to_string(static_cast<int>(corpus_value.type())).c_str());
  const nlohmann::json valid = corpus_value.at("valid");
  diag("VALID-TYPE-", std::to_string(static_cast<int>(valid.type())).c_str());
  for (const auto &fixture : valid) {
    const std::string name =
        fixture.at("name").is_string() ? fixture.at("name").get<std::string>()
                                       : std::string("<not-a-string>");
    diag("FIXTURE-", name.c_str());
    const nlohmann::json &document = fixture.at("document");
    diag("DOC-TYPE-", std::to_string(static_cast<int>(document.type())).c_str());
    const auto profile =
        avui::control::ImplementationCapabilityProfile::from_json(document);
    diag("FROM-JSON-OK");
    EXPECT_EQ(profile.to_json(), document) << fixture.at("name");
    diag("TO-JSON-COMPARED");
    EXPECT_EQ(avui::control::ImplementationCapabilityProfile::deserialize(
                  profile.serialize())
                  .to_json(),
              document)
        << fixture.at("name");
    diag("ROUNDTRIP-DONE");
  }
  diag("END-TEST");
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

TEST(ControlCapabilityProfile, V2ProfileAdvertisesAdaptersWithConformance) {
  const nlohmann::json document =
      avui::control::current_implementation_capability_profile_v2();
  EXPECT_EQ(document.at("profile"), "avui.capability/v2");
  const auto &protocols = document.at("protocols");
  const auto &mcp = protocols.at("mcp");
  EXPECT_TRUE(mcp.at("present").get<bool>());
  EXPECT_EQ(mcp.at("baseline"), "2026-07-28");
  EXPECT_EQ(mcp.at("compat"), nlohmann::json::array({"2025-11-25"}));
  EXPECT_EQ(mcp.at("transports"),
            nlohmann::json::array({"stdio", "streamable-http", "websocket"}));
  EXPECT_TRUE(mcp.at("extensions").empty());
  EXPECT_FALSE(mcp.at("enabled").get<bool>());
  EXPECT_EQ(mcp.at("conformance").at("evidence").size(), 15u);
  EXPECT_EQ(mcp.at("conformance").at("evidence").at(0).at("requirementId"),
            "AVUI-MCP-001");
  const auto &ahp = protocols.at("ahp");
  EXPECT_TRUE(ahp.at("present").get<bool>());
  EXPECT_EQ(ahp.at("versions"), nlohmann::json::array({"0.8.0"}));
  EXPECT_EQ(ahp.at("transports"), nlohmann::json::array({"websocket", "ipc"}));
  EXPECT_FALSE(ahp.at("enabled").get<bool>());
  EXPECT_EQ(ahp.at("conformance").at("evidence").size(), 15u);
  EXPECT_EQ(ahp.at("conformance").at("evidence").at(14).at("requirementId"),
            "AVUI-AHP-015");
  EXPECT_TRUE(document.at("unimplementedRequirements").empty());
  EXPECT_EQ(
      document.at("compatibilityHorizon"),
      nlohmann::json::object(
          {{"profileVersions", nlohmann::json::array({"avui.capability/v1",
                                                      "avui.capability/v2"})},
           {"controlEnvelopes", nlohmann::json::array({"avui.control/v1"})}}));
}

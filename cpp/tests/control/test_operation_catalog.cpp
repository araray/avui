#include <avui/control/operation_catalog.hpp>

#include <filesystem>
#include <fstream>

#include <gtest/gtest.h>

namespace {

nlohmann::json published_catalog() {
  const std::filesystem::path path =
      std::filesystem::path(AVUI_SCHEMA_DATA_DIR) /
      "avui.control.operations.v1.json";
  std::ifstream stream(path);
  if (!stream) {
    throw std::runtime_error("cannot open control operation catalog");
  }
  return nlohmann::json::parse(stream, nullptr, true, true);
}

} // namespace

TEST(ControlOperationCatalog, EmbeddedCatalogMatchesPublishedArtifactExactly) {
  EXPECT_EQ(avui::control::operation_catalog().to_json(), published_catalog());
}

TEST(ControlOperationCatalog, ExposesClosedMetadataAndTimeoutPolicy) {
  const auto &catalog = avui::control::operation_catalog();
  ASSERT_EQ(catalog.descriptors().size(), 17u);
  EXPECT_EQ(catalog.names().front(), "inspect");
  EXPECT_EQ(catalog.names().back(), "lifecycle.control");

  const auto &inspect = catalog.descriptor("inspect");
  EXPECT_EQ(inspect.side_effect, avui::control::SideEffectLevel::Read);
  EXPECT_TRUE(inspect.required_capabilities.empty());
  EXPECT_EQ(inspect.capability_mode, avui::control::CapabilityMode::None);
  EXPECT_TRUE(inspect.capabilities_for_target("semantree").empty());
  EXPECT_TRUE(inspect.idempotent);
  EXPECT_TRUE(inspect.admits_target("semantree"));

  const auto &command = catalog.descriptor("command.invoke");
  EXPECT_EQ(command.side_effect, avui::control::SideEffectLevel::Critical);
  EXPECT_EQ(command.cancellation, avui::control::CancellationMode::Cooperative);
  EXPECT_EQ(command.target_classes, std::vector<std::string>({"command"}));
  EXPECT_EQ(command.capability_mode, avui::control::CapabilityMode::AnyOf);
  EXPECT_EQ(command.capabilities_for_target("command"),
            std::vector<std::string>({"command.invoke", "provider.exec"}));
  EXPECT_EQ(command.timeout.clamp(500), 1000u);
  EXPECT_EQ(command.timeout.clamp(300'000), 300'000u);

  EXPECT_EQ(catalog.descriptor("lifecycle.control").timeout.clamp(300'000),
            60'000u);

  const auto &get = catalog.descriptor("get");
  EXPECT_EQ(get.capability_mode, avui::control::CapabilityMode::ByTargetClass);
  EXPECT_EQ(get.capabilities_for_target("widget"),
            std::vector<std::string>({"state.read"}));
  EXPECT_EQ(get.capabilities_for_target("semantree"),
            std::vector<std::string>({"tree.read"}));
}

TEST(ControlOperationCatalog, RejectsUnknownOperations) {
  EXPECT_THROW(
      (void)avui::control::operation_catalog().descriptor("widget.erase"),
      avui::control::OperationCatalogError);
}

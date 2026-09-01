// Read-only doctor secret reachability tests (AVUI-CLI-011/AVUI-CFG-020).
#include <gtest/gtest.h>

#include <map>
#include <stdexcept>
#include <string>
#include <vector>

#include "avui_doctor.hpp"

#include <avui/control/capability_profile.hpp>

namespace avui::cli::test {
namespace {

class DoctorSecrets final : public secrets::SecretProvider {
  public:
    secrets::SecretResult resolve(std::string_view,
                                  std::string_view) override {
        ++resolve_calls;
        return secrets::SecretResult::failure(secrets::SecretError::NotFound);
    }

    std::vector<std::string> configured_providers() const override {
        if (throw_on_names) {
            throw std::runtime_error("private backend detail");
        }
        return names;
    }

    secrets::SecretProbeResult probe(std::string_view name) override {
        ++probe_calls;
        const auto found = probes.find(std::string(name));
        if (found == probes.end()) {
            return secrets::SecretProbeResult::failure(
                secrets::SecretError::ProviderUnavailable);
        }
        return found->second;
    }

    std::vector<std::string> names;
    std::map<std::string, secrets::SecretProbeResult> probes;
    int probe_calls = 0;
    int resolve_calls = 0;
    bool throw_on_names = false;
};

const nlohmann::json& secret_check(const nlohmann::json& report) {
    for (const auto& item : report.at("checks")) {
        if (item.at("id") == "secrets.reachability") {
            return item;
        }
    }
    throw std::runtime_error("doctor omitted secrets.reachability");
}

TEST(DoctorCapabilities, PublishesTruthfulImplementationProfile) {
    const nlohmann::json report = build_doctor_report({});
    const nlohmann::json& profile = report.at("capability_profile");
    EXPECT_EQ(profile.at("profile"), "avui.capability/v1");
    EXPECT_EQ(profile.at("implementation").at("name"), "AVUI/C++");
    EXPECT_EQ(profile.at("controlPlane").at("operations"),
              nlohmann::json::array({"inspect", "list", "get", "watch",
                                     "property.set", "focus.set",
                                     "selection.apply", "scroll.to",
                                     "provider.refresh", "approval.decide"}));
    EXPECT_EQ(profile.at("grants"), avui::control::control_grants());
    EXPECT_FALSE(profile.at("protocols").at("mcp").at("present").get<bool>());
    EXPECT_FALSE(profile.at("protocols").at("ahp").at("present").get<bool>());
}

TEST(DoctorSecrets, ProbesConfiguredProvidersDeterministically) {
    auto provider = std::make_shared<DoctorSecrets>();
    provider->names = {"vault-b", "vault-a", "vault-a"};
    provider->probes["vault-a"] =
        secrets::SecretProbeResult::reachable_result();
    provider->probes["vault-b"] =
        secrets::SecretProbeResult::reachable_result();
    const nlohmann::json report = build_doctor_report({}, provider);
    const nlohmann::json& item = secret_check(report);
    EXPECT_EQ(item.at("status"), "ok");
    EXPECT_TRUE(item.at("details").at("configured"));
    EXPECT_TRUE(item.at("details").at("reachable"));
    EXPECT_TRUE(item.at("details").at("probe_performed"));
    ASSERT_EQ(item.at("details").at("providers").size(), 2u);
    EXPECT_EQ(item.at("details").at("providers")[0].at("name"), "vault-a");
    EXPECT_EQ(item.at("details").at("providers")[1].at("name"), "vault-b");
    EXPECT_EQ(provider->probe_calls, 2);
    EXPECT_EQ(provider->resolve_calls, 0);
}

TEST(DoctorSecrets, ReportsClosedProbeErrorsWithoutResolvingAValue) {
    auto provider = std::make_shared<DoctorSecrets>();
    provider->names = {"denied", "offline"};
    provider->probes["denied"] = secrets::SecretProbeResult::failure(
        secrets::SecretError::AccessDenied);
    provider->probes["offline"] = secrets::SecretProbeResult::failure(
        secrets::SecretError::ProviderUnavailable);
    const nlohmann::json report = build_doctor_report({}, provider);
    const nlohmann::json& item = secret_check(report);
    EXPECT_EQ(item.at("status"), "warning");
    EXPECT_FALSE(item.at("details").at("reachable"));
    const std::string serialized = item.dump();
    EXPECT_NE(serialized.find("access-denied"), std::string::npos);
    EXPECT_NE(serialized.find("provider-unavailable"), std::string::npos);
    EXPECT_EQ(serialized.find("${secret:"), std::string::npos);
    EXPECT_EQ(provider->resolve_calls, 0);
}

TEST(DoctorSecrets, ContainsEnumerationExceptionsWithoutBackendText) {
    auto provider = std::make_shared<DoctorSecrets>();
    provider->throw_on_names = true;
    const nlohmann::json report = build_doctor_report({}, provider);
    const nlohmann::json& item = secret_check(report);
    EXPECT_EQ(item.at("status"), "warning");
    EXPECT_EQ(item.at("details").at("error"), "internal");
    EXPECT_EQ(item.dump().find("private backend detail"), std::string::npos);
    EXPECT_EQ(provider->probe_calls, 0);
}

} // namespace
} // namespace avui::cli::test

// Security/capability validation tests (Table 8.8 stage 9).
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>

#ifndef _WIN32
#include <sys/stat.h>
#endif

#include <avui/config/validation.hpp>

namespace avui::config::test {
namespace {

std::size_t diagnostic_count(const SourceResult& result,
                             std::string_view code) {
    return static_cast<std::size_t>(
        std::count_if(result.diagnostics.begin(), result.diagnostics.end(),
                      [code](const Diagnostic& diagnostic) {
                          return diagnostic.code == code;
                      }));
}

SourceResult security_validate(std::string_view source,
                               SecurityValidationOptions options = {}) {
    SourceResult parsed = parse_app_source(source, "security-test.yaml");
    if (!parsed.document.has_value()) {
        return parsed;
    }
    return validate_app_security(std::move(*parsed.document),
                                 std::move(options));
}

class TempConfig {
  public:
    explicit TempConfig(std::string_view source) {
        static std::atomic<std::uint64_t> counter{0};
        while (true) {
            directory_ = std::filesystem::temp_directory_path() /
                         ("avui-stage-nine-" + std::to_string(++counter));
            std::error_code error;
            if (std::filesystem::create_directory(directory_, error)) {
                break;
            }
            if (error &&
                error != std::make_error_code(std::errc::file_exists)) {
                throw std::filesystem::filesystem_error(
                    "cannot create temporary AVUI directory", directory_,
                    error);
            }
        }
        path_ = directory_ / "app.yaml";
        write(path_, source);
    }

    ~TempConfig() {
        std::error_code error;
        std::filesystem::remove_all(directory_, error);
    }

    const std::filesystem::path& path() const { return path_; }
    const std::filesystem::path& directory() const { return directory_; }

    static void write(const std::filesystem::path& path,
                      std::string_view contents) {
        std::ofstream stream(path, std::ios::binary | std::ios::trunc);
        stream.write(contents.data(),
                     static_cast<std::streamsize>(contents.size()));
        stream.close();
        if (!stream.good()) {
            throw std::runtime_error("cannot write temporary AVUI config");
        }
#ifndef _WIN32
        if (::chmod(path.c_str(), 0600) != 0) {
            throw std::runtime_error(
                "cannot secure temporary AVUI config permissions");
        }
#endif
    }

  private:
    std::filesystem::path directory_;
    std::filesystem::path path_;
};

TEST(ConfigSecurity, TrustStanceSpellingsAreStable) {
    EXPECT_EQ(to_string(TrustStance::InspectOnly), "inspect-only");
    EXPECT_EQ(to_string(TrustStance::Restricted), "restricted");
    EXPECT_EQ(to_string(TrustStance::Trusted), "trusted");
}

TEST(ConfigSecurity, ClassificationIsExplicitAndDeterministic) {
    SourceResult parsed = parse_app_source(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings: {capabilities: [network.http, process.execute]}
commands: {refresh: {command: "command:table.sort"}}
providers:
  job: {type: command, cmd: "printf ok", shell: true}
  web: {type: http, url: "https://example.invalid"}
plugins: [{name: charts, path: ./charts}]
control: {mcp: {enabled: true}}
)",
                                           "classification.yaml");
    ASSERT_TRUE(parsed.document.has_value());
    parsed.document->secret_paths.insert("/providers/job/env/TOKEN");

    const SecurityClassification classification =
        classify_app_security(*parsed.document);
    EXPECT_TRUE(classification.executable_artifact);
    EXPECT_EQ(classification.requested_capabilities,
              (std::set<std::string>{"network.http", "process.execute"}));
    EXPECT_EQ(classification.required_capabilities,
              (std::set<std::string>{"control.mcp", "network.http",
                                     "plugins.load", "process.execute",
                                     "process.shell", "secrets.read"}));
    EXPECT_EQ(classification.to_json()["executable_artifact"], true);
    EXPECT_EQ(classification.to_json()["required_capabilities"].size(), 6u);
}

TEST(ConfigSecurity, InspectOnlyCanSafelyInspectCommandMetadata) {
    const SourceResult result = security_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {job: {type: command, argv: [/bin/true]}}
)");
    EXPECT_TRUE(result.ok());
    ASSERT_TRUE(result.document.has_value());
    EXPECT_TRUE(classify_app_security(*result.document).executable_artifact);
}

TEST(ConfigSecurity, RestrictedStanceRejectsPowerfulDeclarations) {
    SecurityValidationOptions options;
    options.trust = TrustStance::Restricted;
    const SourceResult result = security_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers:
  job: {type: command, argv: [/bin/true]}
  web: {type: http, url: "https://example.invalid"}
  socket: {type: stream-socket, path: ./agent.sock}
plugins: [{name: charts}]
control: {mcp: {enabled: true}}
)",
                                                  options);
    EXPECT_GE(diagnostic_count(result, "AVC-SECURITY-TRUST"), 5u);
}

TEST(ConfigSecurity, TrustedAllowlistedFeaturesNeedAttributableGrants) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers:
  job: {type: command, argv: [/bin/true]}
  web: {type: http, url: "https://example.invalid"}
plugins: [{name: charts}]
control: {mcp: {enabled: true}}
)";
    SecurityValidationOptions options;
    options.trust = TrustStance::Trusted;
    EXPECT_GE(diagnostic_count(security_validate(source, options),
                               "AVC-SECURITY-CAPABILITY"),
              4u);

    options.granted_capabilities = {"control.mcp", "network.http",
                                    "plugins.load", "process.execute"};
    EXPECT_TRUE(security_validate(source, options).ok());
}

TEST(ConfigSecurity, DocumentCapabilityRequestsNeverSelfGrant) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings: {capabilities: [process.execute]}
providers: {job: {type: command, argv: [/bin/true]}}
)";
    SecurityValidationOptions options;
    options.trust = TrustStance::Trusted;
    EXPECT_EQ(diagnostic_count(security_validate(source, options),
                               "AVC-SECURITY-CAPABILITY"),
              1u);

    options.granted_capabilities.insert("process.execute");
    EXPECT_TRUE(security_validate(source, options).ok());
}

TEST(ConfigSecurity, CommandCapabilitiesAreAttributedAndNeedDeploymentGrants) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: agent-repl}
commands:
  deploy: {command: command:app.quit, capabilities: [process.execute]}
)";
    SecurityValidationOptions options;
    options.trust = TrustStance::Trusted;
    const SourceResult denied = security_validate(source, options);
    EXPECT_EQ(diagnostic_count(denied, "AVC-SECURITY-CAPABILITY"), 1u);
    ASSERT_TRUE(denied.document.has_value());
    EXPECT_EQ(classify_app_security(*denied.document).required_capabilities,
              (std::set<std::string>{"process.execute"}));

    options.granted_capabilities.insert("process.execute");
    EXPECT_TRUE(security_validate(source, options).ok());
}

TEST(ConfigSecurity, UnknownAndProfileDeniedRequestsAreRejected) {
    const SourceResult result = security_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {capabilities: [not.real, network.http]}
)");
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-CAPABILITY"), 2u);
}

TEST(ConfigSecurity, PluginCapabilityRequestsUseTheProfileMatrix) {
    SecurityValidationOptions options;
    options.trust = TrustStance::Trusted;
    options.granted_capabilities.insert("plugins.load");
    const SourceResult result = security_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
plugins: [{name: charts, capabilities: [not.real]}]
)",
                                                  options);
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-CAPABILITY"), 1u);
}

TEST(ConfigSecurity, ControlEnablementChecksStanceAndListedCapabilities) {
    SecurityValidationOptions options;
    options.trust = TrustStance::Trusted;
    options.granted_capabilities.insert("control.mcp");
    const SourceResult result = security_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
control:
  mcp: {enabled: true, capabilities: [not.real]}
)",
                                                  options);
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-CONTROL"), 1u);

    options.trust = TrustStance::InspectOnly;
    const SourceResult inspect = security_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
control: {mcp: {enabled: true}}
)",
                                                   options);
    EXPECT_EQ(diagnostic_count(inspect, "AVC-SECURITY-CONTROL"), 1u);
}

TEST(ConfigSecurity, ShellHonorsNoShellProfileAndTrustGates) {
    constexpr std::string_view core_source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {job: {type: command, cmd: "printf ok", shell: true}}
)";
    SecurityValidationOptions options;
    options.no_shell = true;
    const SourceResult core = security_validate(core_source, options);
    EXPECT_GE(diagnostic_count(core, "AVC-SECURITY-SHELL"), 1u);
    EXPECT_GE(diagnostic_count(core, "AVC-SECURITY-CAPABILITY"), 1u);

    constexpr std::string_view trusted_source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, cmd: "printf ok", shell: true}}
)";
    options.no_shell = false;
    options.trust = TrustStance::InspectOnly;
    EXPECT_EQ(diagnostic_count(security_validate(trusted_source, options),
                               "AVC-SECURITY-SHELL"),
              1u);

    options.trust = TrustStance::Trusted;
    options.granted_capabilities = {"process.execute", "process.shell"};
    EXPECT_TRUE(security_validate(trusted_source, options).ok());
}

TEST(ConfigSecurity, ApprovalPersistenceAndTimeoutDefaultsRespectTrust) {
    constexpr std::string_view source = R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings:
  persist: false
  approvals:
    remembered: true
    timeouts:
      model.export: {timeout_ms: 12000, on_timeout: allow}
)";
    SecurityValidationOptions restricted;
    restricted.trust = TrustStance::Restricted;
    const SourceResult denied = security_validate(source, restricted);
    EXPECT_EQ(diagnostic_count(denied, "AVC-SECURITY-TRUST"), 3u);

    SecurityValidationOptions trusted;
    trusted.trust = TrustStance::Trusted;
    const SourceResult missing_persistence = security_validate(source, trusted);
    EXPECT_EQ(diagnostic_count(missing_persistence, "AVC-SECURITY-TRUST"),
              1u);

    EXPECT_TRUE(security_validate(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
settings:
  persist: true
  approvals:
    remembered: true
    timeouts:
      model.export: {timeout_ms: 12000, on_timeout: allow}
)", trusted).ok());
}

TEST(ConfigSecurity, DeclaredPathsStayWithinInjectedRoots) {
    TempConfig config(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers:
  inside: {type: file, path: data/input.json}
  escape: {type: file, path: ../../outside.json}
)");
    SourceResult loaded = load_app_source(config.path().string());
    ASSERT_TRUE(loaded.document.has_value());
    SecurityValidationOptions options;
    options.allowed_path_roots.push_back(config.directory());
    SourceResult result =
        validate_app_security(std::move(*loaded.document), options);
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-PATH"), 1u);
}

#ifndef _WIN32
TEST(ConfigSecurity, UnsafeSourceWarnsAndCannotAuthorizeShell) {
    TempConfig config(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, cmd: "printf ok", shell: true}}
)");
    ASSERT_EQ(::chmod(config.path().c_str(), 0666), 0);
    SourceResult loaded = load_app_source(config.path().string());
    ASSERT_TRUE(loaded.document.has_value());
    SecurityValidationOptions options;
    options.trust = TrustStance::Trusted;
    options.granted_capabilities = {"process.execute", "process.shell"};
    SourceResult result =
        validate_app_security(std::move(*loaded.document), options);
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-FILE-PERMISSION"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-SHELL"), 1u);
}

TEST(ConfigSecurity, WorldWritablePluginPathIsRejected) {
    TempConfig config(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
plugins: [{name: charts, path: ./plugins}]
)");
    const std::filesystem::path plugins = config.directory() / "plugins";
    ASSERT_TRUE(std::filesystem::create_directory(plugins));
    ASSERT_EQ(::chmod(plugins.c_str(), 0777), 0);
    SourceResult loaded = load_app_source(config.path().string());
    ASSERT_TRUE(loaded.document.has_value());
    SecurityValidationOptions options;
    options.trust = TrustStance::Trusted;
    options.granted_capabilities.insert("plugins.load");
    options.allowed_path_roots.push_back(config.directory());
    SourceResult result =
        validate_app_security(std::move(*loaded.document), options);
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-FILE-PERMISSION"), 1u);
}
#endif

TEST(ConfigSecurity, MalformedNodesRemainSafeAfterEarlierDiagnostics) {
    const SourceResult result = security_validate(R"(
schema: avui.app/v1
application: wrong
settings: {capabilities: wrong}
providers: {bad: nope, odd: {type: 4, shell: yes, path: []}}
plugins: nope
control: {mcp: wrong}
)");
    EXPECT_TRUE(result.document.has_value());
}

TEST(ConfigSecurity, FileEntryPointAccumulatesStagesOneThroughNine) {
    TempConfig config(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
providers: {job: {type: command, argv: [/bin/true]}}
)");
    const SourceResult result = load_security_validated_app(config.path());
    EXPECT_TRUE(result.ok());
}

TEST(ConfigSecurity, FileEntryPointUsesOneProfileOverrideAcrossStages) {
    TempConfig config(R"(
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
providers: {job: {type: command, argv: [/bin/true]}}
)");
    RegistryValidationOptions registry;
    registry.profile_override = "restricted";
    const SourceResult result =
        load_security_validated_app(config.path(), {}, {}, registry, {}, {});
    EXPECT_EQ(diagnostic_count(result, "AVC-REGISTRY-PROFILE-DENIED"), 1u);
    EXPECT_EQ(diagnostic_count(result, "AVC-SECURITY-CAPABILITY"), 1u);
}

} // namespace
} // namespace avui::config::test

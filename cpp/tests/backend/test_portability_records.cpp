// PORT-010/PORT-014 — the C++ mirror of
// python/tests/test_portability_records.py: the degradation-ladder rows and
// the recorded inline/web declines (D19.11) are well-formed, complete, and
// exercised by the shared PTY harness; the backend sources contain no OSC52
// read-back query; and the clipboard vocabulary admits no producerless
// inline/web/jupyter driver spelling.
// AVUI-REL-019: ladder rows carry wall-clock hang budgets.
#include <gtest/gtest.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>
#include <yaml-cpp/yaml.h>

#include <avui/backend/capabilities.hpp>

namespace {

namespace fs = std::filesystem;

using avui::backend::CapabilityProfile;
using avui::backend::ClipboardMode;

const char* kLadderSchema = "avui.portability.degradation-ladder/v1";
const char* kDeclinesSchema = "avui.portability.declines/v1";

const std::vector<std::string> kExpectedLadderModes = {
    "mouse-motion", "kitty-flags", "in-band-resize", "pixel-mouse",
    "clipboard-write"};

std::string read_file(const fs::path& path) {
    std::ifstream stream(path);
    EXPECT_TRUE(stream.good()) << path;
    std::ostringstream buffer;
    buffer << stream.rdbuf();
    return buffer.str();
}

TEST(PortabilityRecords, DegradationLadderRowsAreCompleteAndWellFormed) {
    const YAML::Node document =
        YAML::LoadFile((fs::path{AVUI_PORTABILITY_DATA_DIR} / "fixtures" /
                        "degradation-ladder.yaml")
                           .string());
    ASSERT_TRUE(document.IsMap());
    ASSERT_EQ(document["schema"].as<std::string>(), kLadderSchema);
    const YAML::Node rows = document["rows"];
    ASSERT_TRUE(rows.IsSequence());
    ASSERT_EQ(rows.size(), kExpectedLadderModes.size());

    std::vector<std::string> contracts;
    std::vector<std::string> decisions;
    for (std::size_t index = 0; index < rows.size(); ++index) {
        const YAML::Node row = rows[index];
        ASSERT_EQ(row["mode"].as<std::string>(), kExpectedLadderModes[index]);
        for (const char* member :
             {"contract", "decision", "inert_fallback", "probe_assertion"}) {
            const std::string value = row[member].as<std::string>();
            EXPECT_FALSE(value.empty())
                << kExpectedLadderModes[index] << ": empty " << member;
        }
        EXPECT_GE(row["never_hang_budget_ms"].as<int>(), 0)
            << kExpectedLadderModes[index];
        contracts.push_back(row["contract"].as<std::string>());
        decisions.push_back(row["decision"].as<std::string>());
    }
    std::sort(contracts.begin(), contracts.end());
    EXPECT_EQ(contracts, (std::vector<std::string>{
                              "BCK-015", "BCK-016", "BCK-018", "BCK-019",
                              "BCK-020"}));
    std::sort(decisions.begin(), decisions.end());
    EXPECT_EQ(decisions, (std::vector<std::string>{
                              "D19.1", "D19.2", "D19.4", "D19.5",
                              "D19.6"}));
}

TEST(PortabilityRecords, EveryLadderRowIsExercisedByAPtyHarnessProbe) {
    const std::string probes_source =
        read_file(fs::path{AVUI_SOURCE_DIR} / "tests" / "portability" /
                  "portability_probes.py");
    EXPECT_FALSE(probes_source.empty());
    for (const std::string& mode : kExpectedLadderModes) {
        EXPECT_NE(probes_source.find("\"degradation." + mode + "\""),
                  std::string::npos)
            << "ladder row " << mode << " has no PTY harness probe";
    }
}

TEST(PortabilityRecords, DeclineRecordsCarryTheD19_11ReasonsVerbatim) {
    std::ifstream stream(fs::path{AVUI_PORTABILITY_DATA_DIR} / "fixtures" /
                         "portability-declines.json");
    ASSERT_TRUE(stream.good());
    const nlohmann::json document = nlohmann::json::parse(stream);
    ASSERT_EQ(document.at("schema").get<std::string>(), kDeclinesSchema);
    const nlohmann::json& declines = document.at("declines");
    ASSERT_EQ(declines.size(), 2u);
    ASSERT_EQ(declines[0].at("id").get<std::string>(), "inline-mode");
    ASSERT_EQ(declines[1].at("id").get<std::string>(), "web-jupyter");
    for (const auto& record : declines) {
        EXPECT_EQ(record.at("row").get<std::string>(), "PORT-014");
        EXPECT_EQ(record.at("decision").get<std::string>(), "D19.11");
    }

    const std::string inline_reason =
        declines[0].at("reason").get<std::string>();
    EXPECT_NE(inline_reason.find(
                  "AVUI's model is full-screen alternate-screen"),
              std::string::npos);
    EXPECT_NE(inline_reason.find("re-couples rendering to the host prompt"),
              std::string::npos);
    EXPECT_NE(inline_reason.find("Application.suspend_for"),
              std::string::npos);
    EXPECT_EQ(declines[0].at("revisit_trigger").get<std::string>(),
              "a named consumer requires inline chrome alongside a live "
              "shell without handoff semantics");

    const std::string web_reason =
        declines[1].at("reason").get<std::string>();
    EXPECT_NE(web_reason.find("networked server"), std::string::npos);
    EXPECT_NE(web_reason.find("no-network degraded-infra stance"),
              std::string::npos);
    EXPECT_NE(web_reason.find("avui.control.introspection.v1"),
              std::string::npos);
    EXPECT_NE(web_reason.find("avui.control.operations.v1.json"),
              std::string::npos);
    EXPECT_EQ(declines[1].at("revisit_trigger").get<std::string>(),
              "a consumer shows browser-frame needs headless render-once "
              "cannot serve (live input latency under 50 ms)");
}

TEST(PortabilityRecords, NoClipboardReadBackQueryInBackendSources) {
    // BCK-020 (D19.6): the producer writes ]52; payloads but never asks
    // the terminal anything — the forbidden ?52c read-back query appears
    // nowhere in the backend sources this runtime ships.
    const fs::path root{AVUI_SOURCE_DIR};
    std::vector<fs::path> sources;
    for (const auto& entry :
         fs::directory_iterator(root / "cpp/backends/ansi_vt/src")) {
        if (entry.is_regular_file() &&
            (entry.path().extension() == ".cpp" ||
             entry.path().extension() == ".hpp")) {
            sources.push_back(entry.path());
        }
    }
    for (const auto& entry :
         fs::recursive_directory_iterator(
             root / "cpp/backends/ansi_vt/include")) {
        if (entry.is_regular_file() && entry.path().extension() == ".hpp") {
            sources.push_back(entry.path());
        }
    }
    for (const auto& entry :
         fs::directory_iterator(root / "cpp/include/avui/backend")) {
        if (entry.is_regular_file() &&
            entry.path().extension() == ".hpp") {
            sources.push_back(entry.path());
        }
    }
    EXPECT_FALSE(sources.empty());

    std::vector<std::string> offenders;
    for (const auto& path : sources) {
        if (read_file(path).find("?52c") != std::string::npos) {
            offenders.push_back(path.string());
        }
    }
    EXPECT_EQ(offenders, (std::vector<std::string>{}));
}

TEST(PortabilityRecords, ClipboardVocabularyAdmitsNoSyntheticDriverModes) {
    // PORT-014: the clipboard vocabulary spells exactly none/osc52 — no
    // producerless inline/web/jupyter driver value exists, and the strict
    // profile parser rejects any such spelling.
    CapabilityProfile profile;
    profile.output.clipboard = ClipboardMode::Osc52;
    EXPECT_EQ(profile.to_json().at("output").at("clipboard"), "osc52");
    profile.output.clipboard = ClipboardMode::None;
    EXPECT_EQ(profile.to_json().at("output").at("clipboard"), "none");

    for (const char* spelling : {"inline", "web", "jupyter"}) {
        nlohmann::json malformed = CapabilityProfile{}.to_json();
        malformed["output"]["clipboard"] = spelling;
        EXPECT_THROW(CapabilityProfile::from_json(malformed),
                     std::invalid_argument)
            << spelling;
    }
}

} // namespace

// Shared per-profile expected-capability fixtures (AVUI-PORT-013).
//
// Consumes the same tests/portability/fixtures/profiles/ corpus as the
// Python mirror test: every fixture pins the avui.caps/v1 answer the
// bundled profile DB (N-33) plus the environment layer must produce,
// section by section. A pinned-section failure here means the two
// runtimes have drifted, not that one of them changed honestly.
//
// The pin covers every profile section both runtimes emit today; an
// *additive* profile section (as BCK-018's size_capabilities is on the
// Python side) is tolerated until both runtimes emit it — then the
// fixtures are regenerated (tests/portability/generate_profile_fixtures.py)
// so the corpus pins it too. Dropping or altering a pinned section
// always fails.
#include <gtest/gtest.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <nlohmann/json.hpp>
#include <set>
#include <string>
#include <vector>

#include <avui/backend/capabilities.hpp>

namespace {

namespace fs = std::filesystem;

const char* kFixtureSchema = "avui.portability.profile-fixture/v1";

// Every bundled profile-DB entry (N-33) plus the degradation baseline
// and the hint-interaction pins — the exact corpus the Python test
// enforces.
const std::set<std::string> kProfileDbEntries = {
    "dumb",      "xterm-256color", "screen-256color",
    "tmux-256color", "xterm",      "rxvt",
    "linux",     "vt100",         "vt220",
};
const std::set<std::string> kExpectedFixtures = {
    "dumb",           "xterm-256color",     "screen-256color",
    "tmux-256color",  "xterm",              "rxvt",
    "linux",          "vt100",              "vt220",
    "unknown-terminal", "dumb-hints-degraded", "tmux-truecolor-hints",
    "xterm-utf8",
};

fs::path fixtures_dir() {
    return fs::path{AVUI_PORTABILITY_FIXTURES_DIR};
}

std::vector<std::pair<std::string, nlohmann::json>> load_fixtures() {
    std::vector<std::pair<std::string, nlohmann::json>> loaded;
    for (const auto& entry : fs::directory_iterator(fixtures_dir())) {
        if (entry.path().extension() != ".json") {
            continue;
        }
        std::ifstream stream(entry.path());
        EXPECT_TRUE(stream.good()) << entry.path();
        if (!stream.good()) {
            continue;
        }
        nlohmann::json fixture = nlohmann::json::parse(stream);
        loaded.emplace_back(entry.path().stem().string(), std::move(fixture));
    }
    std::sort(loaded.begin(), loaded.end());
    return loaded;
}

avui::backend::EnvHints env_hints_from(const nlohmann::json& env) {
    avui::backend::EnvHints hints;
    if (env.contains("term")) {
        hints.term = env.at("term").get<std::string>();
    }
    if (env.contains("colorterm")) {
        hints.colorterm = env.at("colorterm").get<std::string>();
    }
    if (env.contains("term_program")) {
        hints.term_program = env.at("term_program").get<std::string>();
    }
    if (env.contains("lang")) {
        hints.lang = env.at("lang").get<std::string>();
    }
    if (env.contains("no_color")) {
        hints.no_color = env.at("no_color").get<bool>();
    }
    if (env.contains("clicolor_force")) {
        hints.clicolor_force = env.at("clicolor_force").get<bool>();
    }
    return hints;
}

avui::backend::DiscoveryRequest request_from(const nlohmann::json& fixture) {
    const nlohmann::json& request = fixture.at("request");
    avui::backend::DiscoveryRequest discovery;
    discovery.env = env_hints_from(request.at("env"));
    discovery.size = avui::Size{request.at("size").at("width"),
                              request.at("size").at("height")};
    discovery.backend_name = request.at("backend_name").get<std::string>();
    discovery.backend_version =
        request.at("backend_version").get<std::string>();
    discovery.probe_timeout_ms =
        request.at("probe_timeout_ms").get<std::int64_t>();
    return discovery;
}

// The pinned projection of a serialized profile document.
nlohmann::json section_subset(const nlohmann::json& profile,
                              const nlohmann::json& expected) {
    nlohmann::json subset = nlohmann::json::object();
    for (const auto& item : expected.items()) {
        subset[item.key()] = profile.at(item.key());
    }
    return subset;
}

TEST(BackendPortabilityFixtures, CorpusCoversEveryBundledProfile) {
    const auto fixtures = load_fixtures();
    ASSERT_FALSE(fixtures.empty()) << "profile fixture corpus is empty";
    std::set<std::string> names;
    for (const auto& [name, _fixture] : fixtures) {
        names.insert(name);
    }
    for (const auto& entry : kProfileDbEntries) {
        EXPECT_TRUE(names.count(entry) != 0)
            << "bundled profile DB entry without fixture: " << entry;
    }
    for (const auto& name : names) {
        EXPECT_TRUE(kExpectedFixtures.count(name) != 0)
            << "unexpected non-DB fixture present: " << name;
    }
}

TEST(BackendPortabilityFixtures, DiscoveryAnswersArePinned) {
    for (const auto& [name, fixture] : load_fixtures()) {
        ASSERT_EQ(fixture.at("$schema").get<std::string>(),
                  kFixtureSchema)
            << name;
        ASSERT_EQ(fixture.at("name").get<std::string>(), name);
        ASSERT_EQ(fixture.size(), 4u) << name << ": unexpected fixture keys";

        const avui::backend::CapabilityProfile profile =
            avui::backend::discover_profile(request_from(fixture));
        const nlohmann::json observed =
            nlohmann::json::parse(profile.serialize());
        const nlohmann::json expected = fixture.at("expected");
        for (const auto& item : expected.items()) {
            ASSERT_TRUE(observed.contains(item.key()))
                << name << ": discovery dropped pinned section "
                << item.key();
            ASSERT_EQ(observed.at(item.key()), item.value())
                << name << ": discovery answer drifted in pinned section "
                << item.key();
        }
        // The pinned answer must itself be a strict-schema profile.
        const nlohmann::json reparsed = nlohmann::json::parse(
            avui::backend::CapabilityProfile::from_json(expected)
                .serialize());
        ASSERT_EQ(section_subset(reparsed, expected), expected)
            << name << ": pinned profile is not strict-schema clean";
    }
}

TEST(BackendPortabilityFixtures, ProfileDbLayerIsPinned) {
    using avui::backend::apply_bundled_profile;
    for (const auto& [name, fixture] : load_fixtures()) {
        const nlohmann::json env = fixture.at("request").at("env");
        const std::string term = env.value("term", std::string());
        avui::backend::CapabilityProfile base;
        const auto applied = apply_bundled_profile(base, term);
        const std::string expected_profile_name =
            fixture.at("expected").at("terminal").at("profile")
                .get<std::string>();
        const auto sources =
            fixture.at("expected").at("discovery").at("sources");
        const bool in_db = kProfileDbEntries.count(term) != 0;
        if (in_db) {
            ASSERT_TRUE(applied.has_value()) << name;
            ASSERT_EQ(*applied, term) << name;
            ASSERT_EQ(expected_profile_name, term) << name;
            bool listed = false;
            for (const auto& source : sources) {
                listed = listed || source == "profile-db";
            }
            ASSERT_TRUE(listed) << name << ": profile-db source missing";
        } else {
            ASSERT_FALSE(applied.has_value()) << name;
            ASSERT_EQ(expected_profile_name, "") << name;
            for (const auto& source : sources) {
                ASSERT_NE(source, "profile-db")
                    << name << ": profile-db source must not appear";
            }
        }
    }
}

TEST(BackendPortabilityFixtures, FixtureRequestShapeIsClosed) {
    for (const auto& [name, fixture] : load_fixtures()) {
        const nlohmann::json& request = fixture.at("request");
        ASSERT_EQ(request.size(), 5u) << name << ": unexpected request keys";
        for (const auto* key :
             {"backend_name", "backend_version", "probe_timeout_ms", "size",
              "env"}) {
            ASSERT_TRUE(request.contains(key)) << name << ": missing " << key;
        }
        const nlohmann::json& env = request.at("env");
        for (const auto& item : env.items()) {
            const bool known =
                item.key() == "term" || item.key() == "colorterm" ||
                item.key() == "term_program" || item.key() == "lang" ||
                item.key() == "no_color" || item.key() == "clicolor_force";
            ASSERT_TRUE(known) << name << ": unexpected env key "
                                        << item.key();
        }
        ASSERT_EQ(request.at("size").size(), 2u) << name;
    }
}

} // namespace

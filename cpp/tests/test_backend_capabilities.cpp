// Capability profile: Schema 5.1 `avui.caps/v1` JSON round-trip and
// determinism, env-hint mapping and precedence (AVUI-BCK-006/007).
#include <gtest/gtest.h>

#include <avui/backend/capabilities.hpp>

namespace {

using avui::ColorLevel;
using avui::Size;
using avui::backend::AmbiguousWidth;
using avui::backend::CapabilityProfile;
using avui::backend::ClipboardMode;
using avui::backend::DiscoveryRequest;
using avui::backend::EnvHints;
using avui::backend::KeyboardProtocol;
using avui::backend::MouseMode;
using avui::backend::discover_profile;

DiscoveryRequest request_with(EnvHints env) {
    DiscoveryRequest r;
    r.env = std::move(env);
    r.size = Size{120, 40};
    return r;
}

TEST(BackendCapabilities, JsonRoundTrip) {
    EnvHints env;
    env.term = "xterm-256color";
    env.colorterm = "truecolor";
    env.term_program = "WezTerm";
    env.lang = "en_US.UTF-8";
    const CapabilityProfile p = discover_profile(request_with(env));

    const CapabilityProfile q = CapabilityProfile::deserialize(p.serialize());
    EXPECT_EQ(p.serialize(), q.serialize());

    EXPECT_EQ(q.backend.name, "headless");
    EXPECT_EQ(q.backend.version, "1.0");
    EXPECT_EQ(q.terminal.term, "xterm-256color");
    EXPECT_EQ(q.terminal.program, "WezTerm");
    EXPECT_EQ(q.size, (Size{120, 40}));
    EXPECT_EQ(q.color.level, ColorLevel::TrueColor);
    EXPECT_TRUE(q.unicode.utf8);
    EXPECT_EQ(q.input.mouse, MouseMode::Sgr1006);
    EXPECT_TRUE(q.input.bracketed_paste);
    EXPECT_EQ(q.input.keyboard_protocol, KeyboardProtocol::Legacy);
    EXPECT_EQ(q.output.clipboard, ClipboardMode::None);
    EXPECT_EQ(q.discovery.probe_timeout_ms, CapabilityProfile::kProbeTimeoutMs);
}

TEST(BackendCapabilities, SerializationDeterministic) {
    EnvHints env;
    env.term = "screen-256color";
    env.lang = "C";
    const CapabilityProfile a = discover_profile(request_with(env));
    const CapabilityProfile b = discover_profile(request_with(env));
    EXPECT_EQ(a.serialize(), b.serialize());
    // nlohmann key order is lexicographic: schema key sorts first.
    EXPECT_EQ(a.serialize().front(), '{');
    EXPECT_NE(a.serialize().find("\"$schema\":\"avui.caps/v1\""),
              std::string::npos);
}

TEST(BackendCapabilities, ColorTermTruecolor) {
    for (const char* value : {"truecolor", "24bit"}) {
        EnvHints env;
        env.term = "xterm-256color";
        env.colorterm = value;
        const auto p = discover_profile(request_with(env));
        EXPECT_EQ(p.color.level, ColorLevel::TrueColor) << value;
    }
}

TEST(BackendCapabilities, NoColorWins) {
    EnvHints env;
    env.term = "xterm-256color";
    env.colorterm = "truecolor"; // loses to NO_COLOR
    env.no_color = true;
    const auto p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Mono);
    EXPECT_TRUE(p.color.no_color);
}

TEST(BackendCapabilities, ClicolorForceForcesPastNoColor) {
    EnvHints env;
    env.term = "xterm-256color";
    env.no_color = true;      // loses to CLICOLOR_FORCE (AVUI-STY-004)
    env.clicolor_force = true;
    const auto p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Colors256);
    EXPECT_FALSE(p.color.no_color);
}

TEST(BackendCapabilities, ClicolorForceDoesNotBeatDumbContract) {
    EnvHints env;
    env.term = "dumb";
    env.clicolor_force = true;
    const auto p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Mono);
    EXPECT_FALSE(p.color.no_color);
    EXPECT_FALSE(p.output.cursor_control);
}

TEST(BackendCapabilities, LangUtf8) {
    EnvHints env;
    env.lang = "en_US.UTF-8";
    EXPECT_TRUE(discover_profile(request_with(env)).unicode.utf8);
    EXPECT_TRUE(discover_profile(request_with(env)).unicode.emoji_wide);

    env.lang = "C";
    EXPECT_FALSE(discover_profile(request_with(env)).unicode.utf8);
    EXPECT_EQ(discover_profile(request_with(env)).unicode.ambiguous_width,
              AmbiguousWidth::Narrow);
}

TEST(BackendCapabilities, BundledDatabase) {
    EnvHints env;
    env.term = "xterm-256color";
    auto p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Colors256);
    EXPECT_EQ(p.input.mouse, MouseMode::Sgr1006);
    EXPECT_EQ(p.terminal.profile, "xterm-256color");

    // Multiplexer entry (§5.1.6): synchronized output unavailable.
    env.term = "tmux-256color";
    p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Colors256);
    EXPECT_FALSE(p.output.synchronized_output);

    // TERM=dumb (AVUI-BCK-010): no cursor addressing, mono.
    env.term = "dumb";
    p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Mono);
    EXPECT_FALSE(p.output.cursor_control);

    // Unknown terminal: degraded but functional conservative base
    // (AVUI-BCK-007), no profile-db source recorded.
    env.term = "some-never-seen-terminal";
    p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Colors8);
    EXPECT_TRUE(p.terminal.profile.empty());
    EXPECT_TRUE(p.output.cursor_control);
}

TEST(BackendCapabilities, TerminfoObservationsAreTypedAndAuthoritative) {
    EnvHints env;
    env.term = "unknown-but-described";
    DiscoveryRequest request = request_with(env);
    request.terminfo.available = true;
    request.terminfo.colors = 256;
    request.terminfo.cursor_control = false;
    request.terminfo.italic = true;
    request.terminfo.strike = true;
    request.terminfo.title = true;
    request.terminfo.mouse = true;

    const auto profile = discover_profile(request);
    EXPECT_EQ(profile.color.level, ColorLevel::Colors256);
    EXPECT_FALSE(profile.output.cursor_control);
    EXPECT_TRUE(profile.attributes.italic);
    EXPECT_TRUE(profile.attributes.strike);
    EXPECT_TRUE(profile.output.title);
    EXPECT_EQ(profile.input.mouse, MouseMode::X10);
    ASSERT_FALSE(profile.discovery.sources.empty());
    EXPECT_EQ(profile.discovery.sources.front(), "terminfo");
}

TEST(BackendCapabilities, ActiveProbeResultsOverrideHintsAndRecordCache) {
    EnvHints env;
    env.term = "xterm-256color";
    env.term_program = "hint-only";
    DiscoveryRequest request = request_with(env);
    request.probe_timeout_ms = 47;
    request.probes.enabled = true;
    request.probes.cached = true;
    request.probes.completed = {"da1", "xtversion", "width",
                                "kitty-keyboard"};
    request.probes.cursor_control = true;
    request.probes.emoji_wide = false;
    request.probes.ambiguous_width = AmbiguousWidth::Wide;
    request.probes.keyboard_protocol = KeyboardProtocol::Kitty;
    request.probes.synchronized_output = true;
    request.probes.hyperlinks = true;
    request.probes.terminal_program = "kitty(0.42)";

    const auto profile = discover_profile(request);
    EXPECT_EQ(profile.terminal.program, "kitty(0.42)");
    EXPECT_FALSE(profile.unicode.emoji_wide);
    EXPECT_EQ(profile.unicode.ambiguous_width, AmbiguousWidth::Wide);
    EXPECT_EQ(profile.input.keyboard_protocol, KeyboardProtocol::Kitty);
    EXPECT_TRUE(profile.output.synchronized_output);
    EXPECT_TRUE(profile.output.hyperlinks);
    EXPECT_EQ(profile.discovery.probes, request.probes.completed);
    EXPECT_EQ(profile.discovery.probe_timeout_ms, 47);
    EXPECT_EQ(profile.discovery.sources.back(), "probe-cache");
}

TEST(BackendCapabilities, DumbTerminalCannotBeElevatedByHintsOrProbeCache) {
    EnvHints env;
    env.term = "dumb";
    env.colorterm = "truecolor";
    DiscoveryRequest request = request_with(env);
    request.terminfo.available = true;
    request.terminfo.colors = 16'777'216;
    request.terminfo.cursor_control = true;
    request.probes.cached = true;
    request.probes.cursor_control = true;
    request.probes.keyboard_protocol = KeyboardProtocol::Kitty;
    request.probes.synchronized_output = true;

    const auto profile = discover_profile(request);
    EXPECT_EQ(profile.color.level, ColorLevel::Mono);
    EXPECT_FALSE(profile.output.cursor_control);
    EXPECT_EQ(profile.input.mouse, MouseMode::None);
    EXPECT_EQ(profile.input.keyboard_protocol, KeyboardProtocol::Legacy);
    EXPECT_FALSE(profile.output.synchronized_output);
}

TEST(BackendCapabilities, ProbeTimeoutMustBePositive) {
    DiscoveryRequest request;
    request.probe_timeout_ms = 0;
    EXPECT_THROW(discover_profile(request), std::invalid_argument);
}

TEST(BackendCapabilities, ExplicitOverrideWins) {
    EnvHints env;
    env.term = "xterm-256color";
    env.colorterm = "truecolor";
    DiscoveryRequest r = request_with(env);
    r.color_level_override = ColorLevel::Colors16;
    const auto p = discover_profile(r);
    EXPECT_EQ(p.color.level, ColorLevel::Colors16);
    EXPECT_FALSE(p.discovery.sources.empty());
    EXPECT_EQ(p.discovery.sources.back(), "override");
}

TEST(BackendCapabilities, FromJsonValidation) {
    EXPECT_THROW(CapabilityProfile::deserialize("{}"), std::invalid_argument);

    auto j = discover_profile(DiscoveryRequest{}).to_json();
    j["$schema"] = "avui.caps/v2";
    EXPECT_THROW(CapabilityProfile::from_json(j), std::invalid_argument);

    j = discover_profile(DiscoveryRequest{}).to_json();
    j["color"]["level"] = "millions";
    EXPECT_THROW(CapabilityProfile::from_json(j), std::invalid_argument);

    j = discover_profile(DiscoveryRequest{}).to_json();
    j["input"]["mouse"] = "usb";
    EXPECT_THROW(CapabilityProfile::from_json(j), std::invalid_argument);
}

TEST(BackendCapabilities, FromProcessEnvSmoke) {
    // Just exercise the getenv() path; content depends on the host.
    const EnvHints hints = EnvHints::from_process_env();
    const auto p = discover_profile(request_with(hints));
    EXPECT_EQ(p.backend.name, "headless");
}

} // namespace

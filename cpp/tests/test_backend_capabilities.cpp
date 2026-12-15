// Capability profile: Schema 5.1 `avui.caps/v1` JSON round-trip and
// determinism, env-hint mapping and precedence (AVUI-BCK-006/007).
#include <gtest/gtest.h>

#include <algorithm>
#include <string>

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
using avui::backend::PixelSize;
using avui::backend::discover_profile;
using avui::backend::parse_avui_colors;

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

TEST(BackendCapabilities, ProbeClipboardAffirmationGatesOsc52OutsideMultiplexers) {
    // BCK-020: OSC52 clipboard is probe-affirmed only, and the
    // multiplexer stamp stays authoritative inside screen/tmux (the BCK-018
    // rule — a pane can forward replies it never delivers).
    EnvHints env;
    env.term = "xterm-256color";
    DiscoveryRequest affirmed = request_with(env);
    affirmed.probes.enabled = true;
    affirmed.probes.clipboard = true;
    EXPECT_EQ(discover_profile(affirmed).output.clipboard,
              ClipboardMode::Osc52);

    DiscoveryRequest declined = request_with(env);
    declined.probes.enabled = true;
    declined.probes.clipboard = false;
    EXPECT_EQ(discover_profile(declined).output.clipboard,
              ClipboardMode::None);

    for (const char* pane : {"screen-256color", "tmux-256color"}) {
        EnvHints multiplexer;
        multiplexer.term = pane;
        DiscoveryRequest forwarded = request_with(multiplexer);
        forwarded.probes.enabled = true;
        forwarded.probes.clipboard = true;
        EXPECT_EQ(discover_profile(forwarded).output.clipboard,
                  ClipboardMode::None)
            << pane;
    }
}

TEST(BackendCapabilities, FromProcessEnvSmoke) {
    // Just exercise the getenv() path; content depends on the host.
    const EnvHints hints = EnvHints::from_process_env();
    const auto p = discover_profile(request_with(hints));
    EXPECT_EQ(p.backend.name, "headless");
}

TEST(BackendCapabilities, SizeCapabilitiesRoundTripAndLegacySeedsStayParseable) {
    // BCK-018: size_capabilities round-trips canonically; recorded
    // seeds predating the field stay parseable and malformed geometry is
    // rejected.
    EnvHints env;
    env.term = "xterm-256color";
    DiscoveryRequest request = request_with(env);
    request.probes.enabled = true;
    request.probes.in_band_resize = true;
    request.probes.pixel_size = PixelSize{1920, 1080};
    const CapabilityProfile p = discover_profile(request);
    ASSERT_TRUE(p.size_capabilities.in_band_resize);
    ASSERT_TRUE(p.size_capabilities.pixel_size.has_value());
    EXPECT_EQ(p.size_capabilities.pixel_size->width, 1920);
    EXPECT_EQ(p.size_capabilities.pixel_size->height, 1080);

    const CapabilityProfile q = CapabilityProfile::deserialize(p.serialize());
    EXPECT_EQ(q.serialize(), p.serialize());
    ASSERT_TRUE(q.size_capabilities.pixel_size.has_value());
    EXPECT_EQ(q.size_capabilities.pixel_size->width, 1920);

    nlohmann::json legacy = p.to_json();
    legacy.erase("size_capabilities");
    const CapabilityProfile seed = CapabilityProfile::from_json(legacy);
    EXPECT_FALSE(seed.size_capabilities.in_band_resize);
    EXPECT_FALSE(seed.size_capabilities.pixel_size.has_value());

    nlohmann::json malformed = p.to_json();
    malformed["size_capabilities"]["pixel_size"]["width"] = 0;
    EXPECT_THROW(CapabilityProfile::from_json(malformed),
                std::invalid_argument);
}

TEST(BackendCapabilities, MultiplexerStampsKeepInBandResizeOffDespiteProbeEvidence) {
    // BCK-018: tmux/screen profiles never advertise the in-band
    // resize enable, even when the pane forwarded affirmative replies.
    DiscoveryRequest request;
    request.size = Size{120, 40};
    request.probes.enabled = true;
    request.probes.completed = {"da1", "modes"};
    request.probes.in_band_resize = true;
    request.probes.pixel_size = PixelSize{800, 600};
    for (const char* term :
         {"tmux-256color", "screen-256color", "tmux", "screen"}) {
        request.env = EnvHints{};
        request.env.term = term;
        const auto profile = discover_profile(request);
        EXPECT_FALSE(profile.size_capabilities.in_band_resize) << term;
        EXPECT_FALSE(profile.size_capabilities.pixel_size.has_value())
            << term;
    }
    request.env = EnvHints{};
    request.env.term = "xterm-256color";
    const auto affirming = discover_profile(request);
    EXPECT_TRUE(affirming.size_capabilities.in_band_resize);
    ASSERT_TRUE(affirming.size_capabilities.pixel_size.has_value());
    EXPECT_EQ(affirming.size_capabilities.pixel_size->width, 800);
    EXPECT_EQ(affirming.size_capabilities.pixel_size->height, 600);
}

TEST(BackendCapabilities, ProbeTimeoutMustStayWithinThe100msBudget) {
    // BCK-017: the probe timeout may not exceed the 100 ms budget.
    DiscoveryRequest bounded;
    bounded.probe_timeout_ms = CapabilityProfile::kProbeTimeoutMs;
    EXPECT_EQ(discover_profile(bounded).discovery.probe_timeout_ms,
              CapabilityProfile::kProbeTimeoutMs);
    DiscoveryRequest over;
    over.probe_timeout_ms = CapabilityProfile::kProbeTimeoutMs + 1;
    EXPECT_THROW(discover_profile(over), std::invalid_argument);
    DiscoveryRequest negative;
    negative.probe_timeout_ms = -1;
    EXPECT_THROW(discover_profile(negative), std::invalid_argument);
}

TEST(BackendCapabilities, MouseModeSpellingsRoundTrip) {
    // BCK-015/019: the ladder spellings survive to_json/from_json
    // exactly.
    const std::vector<std::pair<MouseMode, const char*>> spellings = {
        {MouseMode::None, "none"},
        {MouseMode::X10, "x10"},
        {MouseMode::Sgr1006, "sgr1006"},
        {MouseMode::ButtonEvent1002, "button-event-1002"},
        {MouseMode::AnyMotion1003, "any-motion-1003"},
        {MouseMode::Pixel1016, "pixel-1016"},
    };
    for (const auto& entry : spellings) {
        EnvHints env;
        env.term = "unverified-terminal";
        DiscoveryRequest request = request_with(env);
        request.terminfo.available = true;
        request.terminfo.mouse_mode = entry.first;
        const auto profile = discover_profile(request);
        EXPECT_EQ(profile.to_json()["input"]["mouse"], entry.second)
            << entry.second;
        const auto parsed = CapabilityProfile::from_json(profile.to_json());
        EXPECT_EQ(parsed.input.mouse, entry.first) << entry.second;
    }
}

TEST(BackendCapabilities, AvuiColorsSpellingsFeedTheOverrideSlotAndRecordSource) {
    // AVUI-BCK-021: AVUI_COLORS fills the color_level_override slot when
    // the programmatic slot is free; the override source is recorded.
    const std::vector<std::pair<const char*, ColorLevel>> spellings = {
        {"mono", ColorLevel::Mono},
        {"8", ColorLevel::Colors8},
        {"16", ColorLevel::Colors16},
        {"256", ColorLevel::Colors256},
        {"truecolor", ColorLevel::TrueColor},
    };
    for (const auto& entry : spellings) {
        EnvHints env;
        env.term = "xterm-256color";
        env.avui_colors = entry.first;
        const auto p = discover_profile(request_with(env));
        EXPECT_EQ(p.color.level, entry.second) << entry.first;
        EXPECT_FALSE(p.color.no_color) << entry.first;
        ASSERT_FALSE(p.discovery.sources.empty()) << entry.first;
        EXPECT_EQ(p.discovery.sources.back(), "override") << entry.first;
    }

    // The programmatic slot outranks the environment spelling and the
    // shared slot appends the override source only once.
    EnvHints env;
    env.term = "xterm-256color";
    env.avui_colors = "8";
    DiscoveryRequest r = request_with(env);
    r.color_level_override = ColorLevel::Colors16;
    const auto p = discover_profile(r);
    EXPECT_EQ(p.color.level, ColorLevel::Colors16);
    EXPECT_EQ(std::count(p.discovery.sources.begin(),
                         p.discovery.sources.end(), "override"),
              1);

    // No AVUI_COLORS: discovery is untouched and no override is recorded.
    EnvHints plain;
    plain.term = "xterm-256color";
    const auto untouched = discover_profile(request_with(plain));
    ASSERT_EQ(untouched.discovery.sources.size(), 1u);
    EXPECT_EQ(untouched.discovery.sources.front(), "profile-db");
}

TEST(BackendCapabilities, NoColorOutranksAvuiColors) {
    // AVUI-BCK-021: an explicit disable beats an explicit enable, so
    // NO_COLOR keeps the monochrome level and records no override.
    EnvHints env;
    env.term = "xterm-256color";
    env.no_color = true;
    env.avui_colors = "truecolor";
    const auto p = discover_profile(request_with(env));
    EXPECT_EQ(p.color.level, ColorLevel::Mono);
    EXPECT_TRUE(p.color.no_color);
    EXPECT_EQ(std::count(p.discovery.sources.begin(),
                         p.discovery.sources.end(), "override"),
              0);

    // CLICOLOR_FORCE outranks NO_COLOR (AVUI-STY-004) and thereby
    // re-opens the AVUI_COLORS channel above the forced level.
    env.clicolor_force = true;
    env.avui_colors = "8";
    const auto reopened = discover_profile(request_with(env));
    EXPECT_EQ(reopened.color.level, ColorLevel::Colors8);
    EXPECT_FALSE(reopened.color.no_color);
    ASSERT_FALSE(reopened.discovery.sources.empty());
    EXPECT_EQ(reopened.discovery.sources.back(), "override");
}

class AvuiColorsSinkGuard {
public:
    AvuiColorsSinkGuard() {
        avui::backend::detail::avui_colors_diagnostic_sink =
            [this](std::string_view message) {
                messages_.emplace_back(message);
            };
    }
    ~AvuiColorsSinkGuard() {
        avui::backend::detail::avui_colors_diagnostic_sink = nullptr;
    }
    AvuiColorsSinkGuard(const AvuiColorsSinkGuard&) = delete;
    AvuiColorsSinkGuard& operator=(const AvuiColorsSinkGuard&) = delete;

    const std::vector<std::string>& messages() const { return messages_; }

private:
    std::vector<std::string> messages_;
};

TEST(BackendCapabilities, InvalidAvuiColorsFallsBackWithOneBoundedDiagnostic) {
    // AVUI-BCK-021: an invalid spelling never fails discovery — it falls
    // back to the discovered level with exactly one bounded diagnostic
    // through the installed sink.
    AvuiColorsSinkGuard guard;
    EnvHints env;
    env.term = "xterm-256color";
    env.avui_colors = std::string(40, 'x');
    const auto p = discover_profile(request_with(env));
    ASSERT_EQ(guard.messages().size(), 1u);
    const std::string& message = guard.messages().front();
    EXPECT_NE(message.find(std::string(32, 'x')), std::string::npos);
    EXPECT_EQ(message.find(std::string(33, 'x')), std::string::npos);
    EXPECT_NE(message.find("mono|8|16|256|truecolor"), std::string::npos);
    EXPECT_EQ(p.color.level, ColorLevel::Colors256);
    EXPECT_EQ(std::count(p.discovery.sources.begin(),
                         p.discovery.sources.end(), "override"),
              0);

    // An empty spelling is just as invalid, and discovery still succeeds.
    env.avui_colors = "";
    const auto empty = discover_profile(request_with(env));
    ASSERT_EQ(guard.messages().size(), 2u);
    EXPECT_EQ(empty.color.level, ColorLevel::Colors256);
    EXPECT_EQ(std::count(empty.discovery.sources.begin(),
                         empty.discovery.sources.end(), "override"),
              0);
}

TEST(BackendCapabilities, ParseAvuiColorsValidatesAndMapsSpellings) {
    // AVUI-BCK-021: the spellings mirror the application --colors
    // vocabulary exactly; unknown spellings (including the empty string
    // and case variants) return nullopt.
    EXPECT_EQ(parse_avui_colors("mono"),
              std::optional<ColorLevel>(ColorLevel::Mono));
    EXPECT_EQ(parse_avui_colors("8"),
              std::optional<ColorLevel>(ColorLevel::Colors8));
    EXPECT_EQ(parse_avui_colors("16"),
              std::optional<ColorLevel>(ColorLevel::Colors16));
    EXPECT_EQ(parse_avui_colors("256"),
              std::optional<ColorLevel>(ColorLevel::Colors256));
    EXPECT_EQ(parse_avui_colors("truecolor"),
              std::optional<ColorLevel>(ColorLevel::TrueColor));
    EXPECT_EQ(parse_avui_colors("TRUECOLOR"), std::optional<ColorLevel>{});
    EXPECT_EQ(parse_avui_colors(""), std::optional<ColorLevel>{});
}

} // namespace

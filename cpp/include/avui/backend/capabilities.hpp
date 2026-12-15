// AVUI backend capability profile — the immutable per-frame record every
// frame renders against (Schema 5.1 `avui.caps/v1`, AVUI-BCK-006; Table 5.1).
// The profile is data, not code: no callbacks, no terminal handles, no prose
// diagnostics, so it crosses the framed-envelope boundary and replays
// headlessly. Serialization is deterministic (shared C++/Python conformance
// artifact).
//
// Discovery combines backend-supplied terminfo/platform observations,
// environment hints, the bundled terminal profile database, and bounded
// active-probe results (§5.1.3, AVUI-BCK-007). This header remains data-only:
// concrete backends perform I/O and feed observations into DiscoveryRequest.
// Environment variables inform but never prove a capability.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005). getenv() reading for
// discovery is process-environment access, not terminal I/O.
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/geometry.hpp>
#include <avui/render/style.hpp>

namespace avui::backend {

// input.mouse (Table 5.1). Declaration order is the negotiation ladder
// (D19.1/D19.5): None < X10 < Sgr1006 < ButtonEvent1002 < AnyMotion1003
// < Pixel1016.
enum class MouseMode : std::uint8_t {
    None,
    X10,
    Sgr1006,
    ButtonEvent1002,
    AnyMotion1003,
    Pixel1016
};
// input.keyboard_protocol (Table 5.1).
enum class KeyboardProtocol : std::uint8_t { Legacy, Kitty };
// output.clipboard (Table 5.1).
enum class ClipboardMode : std::uint8_t { None, Osc52 };
// unicode.ambiguous_width (Table 5.1).
enum class AmbiguousWidth : std::uint8_t { Narrow, Wide };

// Reported pixel geometry (BCK-018, parsed from the "48;h;w;ph;pw t"
// window report; both dimensions positive).
struct PixelSize {
    std::int64_t width = 0;
    std::int64_t height = 0;
};

// size_capabilities (BCK-018): in-band resize (DEC 2048) affirmation and
// the pixel geometry reported alongside it.
struct SizeCapabilities {
    bool in_band_resize = false;
    std::optional<PixelSize> pixel_size;
};

// The immutable capability profile of Schema 5.1 (`avui.caps/v1`). Captured
// at backend initialization; refreshed only at startup, managed-suspension
// resume, and resize-settle (dimensions only) (AVUI-BCK-006).
struct CapabilityProfile {
    static constexpr const char* kSchema = "avui.caps/v1";
    // Active-probe timeout default (§5.1.3).
    static constexpr std::int64_t kProbeTimeoutMs = 100;

    struct BackendInfo {
        // Common values include headless, curses, ansi-vt, windows-console,
        // and windows-console-legacy. The field remains extensible.
        std::string name;
        std::string version;
    };
    struct TerminalInfo {
        std::string term;     // TERM value
        std::string program;  // TERM_PROGRAM
        std::string profile;  // bundled profile-database entry name
        std::string cache_key; // per-TERM probe cache key
    };
    struct ColorCaps {
        ColorLevel level = ColorLevel::Colors8;
        bool no_color = false;      // NO_COLOR honored (Table 5.1)
        bool default_colors = true; // terminal default fg/bg usable
    };
    struct AttributeCaps {
        bool bold = true, dim = true, italic = false, underline = true,
             reverse = true, blink = false, strike = false;
    };
    struct UnicodeCaps {
        bool utf8 = false;
        bool emoji_wide = false;
        AmbiguousWidth ambiguous_width = AmbiguousWidth::Narrow;
    };
    struct InputCaps {
        MouseMode mouse = MouseMode::None;
        bool focus_events = false;
        bool bracketed_paste = false;
        KeyboardProtocol keyboard_protocol = KeyboardProtocol::Legacy;
    };
    struct OutputCaps {
        bool cursor_control = true;
        bool cursor_shape = false;
        bool title = false;
        bool hyperlinks = false;
        ClipboardMode clipboard = ClipboardMode::None;
        bool synchronized_output = false;
    };
    struct DiscoveryInfo {
        std::vector<std::string> sources; // e.g. {"profile-db", "env"}
        std::vector<std::string> probes;  // stable names completed this session
        std::int64_t probe_timeout_ms = kProbeTimeoutMs;
    };

    BackendInfo backend;
    TerminalInfo terminal;
    Size size{80, 24};
    SizeCapabilities size_capabilities;
    ColorCaps color;
    AttributeCaps attributes;
    UnicodeCaps unicode;
    InputCaps input;
    OutputCaps output;
    DiscoveryInfo discovery;

    // Canonical JSON (Schema 5.1). nlohmann::json objects serialize keys in
    // lexicographic order and no floats are emitted, so serialize() output is
    // deterministic and byte-stable across runs and languages.
    nlohmann::json to_json() const;
    std::string serialize() const { return to_json().dump(); }

    // Parse + validate. Throws std::invalid_argument on schema mismatch,
    // missing fields, or unknown enumeration spellings.
    static CapabilityProfile from_json(const nlohmann::json& j);
    static CapabilityProfile deserialize(const std::string& bytes);
};

// Observation of the process environment for the env-hint layer of
// discovery (§5.1.3). Constructed explicitly in tests; from_process_env()
// reads getenv().
struct EnvHints {
    std::optional<std::string> term;
    std::optional<std::string> colorterm;
    std::optional<std::string> term_program;
    std::optional<std::string> lang; // LC_ALL if set, else LANG
    bool no_color = false;           // NO_COLOR present (any value)
    bool clicolor_force = false;     // CLICOLOR_FORCE set to a non-empty, non-"0" value
    // BCK-021: the reserved color-level channel, captured whenever set (an
    // empty spelling is just as invalid as an unknown one).
    std::optional<std::string> avui_colors;

    static EnvHints from_process_env();
};

// Backend-neutral observations read from terminfo or the platform's
// equivalent database. Optional fields mean "not reported"; false means the
// database affirmatively lacks the capability. No terminal handles or
// terminfo constants cross this boundary (AVUI-BCK-005/007).
struct TerminfoHints {
    bool available = false;
    std::optional<std::int64_t> colors;
    std::optional<bool> truecolor;
    std::optional<bool> cursor_control;
    std::optional<bool> cursor_shape;
    std::optional<bool> bold;
    std::optional<bool> dim;
    std::optional<bool> italic;
    std::optional<bool> underline;
    std::optional<bool> reverse;
    std::optional<bool> blink;
    std::optional<bool> strike;
    std::optional<bool> title;
    std::optional<bool> mouse;
    std::optional<MouseMode> mouse_mode;
    std::optional<bool> focus_events;
    std::optional<bool> bracketed_paste;
    std::optional<KeyboardProtocol> keyboard_protocol;
    std::optional<bool> hyperlinks;
    std::optional<bool> synchronized_output;
    std::optional<bool> utf8;
    std::optional<bool> emoji_wide;
};

// Results of the bounded startup probes owned by a concrete backend. The
// completed list contains stable probe names ("da1", "xtversion", "width",
// "kitty-keyboard", "modes"). `cached` records that the same observations
// came from the per-TERM cache instead of touching the terminal this session.
struct ActiveProbeResults {
    bool enabled = false;
    bool cached = false;
    std::vector<std::string> completed;
    std::optional<bool> cursor_control;
    std::optional<bool> emoji_wide;
    std::optional<AmbiguousWidth> ambiguous_width;
    std::optional<KeyboardProtocol> keyboard_protocol;
    std::optional<bool> synchronized_output;
    std::optional<bool> hyperlinks;
    // OSC52 clipboard affirmation (AVUI-BCK-020): nullopt means the probe
    // neither affirmed nor declined; true answers as a modern OSC52-capable
    // program, false declines explicitly.
    std::optional<bool> clipboard;
    std::optional<std::string> terminal_program;
    // BCK-017/018: DECRQSS mode replies and the window report.
    std::optional<bool> in_band_resize;
    std::optional<PixelSize> pixel_size;
};

struct DiscoveryRequest {
    EnvHints env;
    TerminfoHints terminfo;
    ActiveProbeResults probes;
    Size size{80, 24};
    std::string backend_name = "headless";
    std::string backend_version = "1.0";
    // Stable discovery-source spelling for the platform observation layer
    // ("terminfo" on POSIX, "windows-console" on Win32).
    std::string platform_source = "terminfo";
    // Platform identity used when TERM is absent (notably Windows Console).
    std::string terminal_cache_key;
    std::int64_t probe_timeout_ms = CapabilityProfile::kProbeTimeoutMs;
    // Explicit override (Table 5.1 lists it as a detection source); when set
    // it wins over every discovered layer for color.level.
    std::optional<ColorLevel> color_level_override;
};

// Layered profile selection (AVUI-BCK-007): conservative base, bundled
// profile constraints, terminfo/platform observations, environment hints,
// bounded/cached active probes, and finally explicit overrides. The
// discovery record is ordered as terminfo, env, profile-db, probe/cache,
// override to mirror §5.1.3. An unknown terminal degrades to a functional
// profile; discovery never performs I/O, fails, or hangs.
CapabilityProfile discover_profile(const DiscoveryRequest& request);

// Map one AVUI_COLORS spelling to its color level (AVUI-BCK-021); the
// spellings mirror the application `--colors` vocabulary exactly. Returns
// nullopt when unrecognized — the caller falls back to the discovered
// level with one bounded diagnostic instead of failing discovery.
std::optional<ColorLevel> parse_avui_colors(std::string_view value);

namespace detail {
// BCK-021: settable sink for the one bounded diagnostic an invalid
// AVUI_COLORS spelling produces. The default (null) drops it, matching
// the embedding convention that nothing reaches host streams without an
// installed sink; hosts and tests install a capture sink.
extern std::function<void(std::string_view)> avui_colors_diagnostic_sink;
} // namespace detail

// The bundled terminal profile database (N-33): minimal overrides for known
// terminals. Exposed for inspection/tests; consulted before probing.
// Returns the entry name applied to `profile`, or nullopt when unknown.
std::optional<std::string> apply_bundled_profile(CapabilityProfile& profile,
                                                 const std::string& term);

} // namespace avui::backend

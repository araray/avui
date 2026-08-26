// AVUI backend capability profile — the immutable per-frame record every
// frame renders against (Schema 5.1 `avui.caps/v1`, AVUI-BCK-006; Table 5.1).
// The profile is data, not code: no callbacks, no terminal handles, no prose
// diagnostics, so it crosses the framed-envelope boundary and replays
// headlessly. Serialization is deterministic (shared C++/Python conformance
// artifact).
//
// Discovery is the layered skeleton of §5.1.3 (AVUI-BCK-007):
//   terminfo (TODO, M4) -> environment hints -> bundled profile database
//   -> active probes (TODO, M4).
// Only the env-hint layer and a small bundled profile table are implemented
// here; terminfo parsing and probes arrive with the ANSI/VT backend in M4.
// Environment variables inform but never prove a capability.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005). getenv() reading for
// discovery is process-environment access, not terminal I/O.
#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/geometry.hpp>
#include <avui/render/style.hpp>

namespace avui::backend {

// input.mouse (Table 5.1).
enum class MouseMode : std::uint8_t { None, X10, Sgr1006 };
// input.keyboard_protocol (Table 5.1).
enum class KeyboardProtocol : std::uint8_t { Legacy, Kitty };
// output.clipboard (Table 5.1).
enum class ClipboardMode : std::uint8_t { None, Osc52 };
// unicode.ambiguous_width (Table 5.1).
enum class AmbiguousWidth : std::uint8_t { Narrow, Wide };

// The immutable capability profile of Schema 5.1 (`avui.caps/v1`). Captured
// at backend initialization; refreshed only at startup, managed-suspension
// resume, and resize-settle (dimensions only) (AVUI-BCK-006).
struct CapabilityProfile {
    static constexpr const char* kSchema = "avui.caps/v1";
    // Active-probe timeout default (§5.1.3).
    static constexpr std::int64_t kProbeTimeoutMs = 100;

    struct BackendInfo {
        std::string name; // headless|curses|terminfo|ansi-vt|windows-console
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
        std::vector<std::string> probes;  // empty until M4 probes exist
        std::int64_t probe_timeout_ms = kProbeTimeoutMs;
    };

    BackendInfo backend;
    TerminalInfo terminal;
    Size size{80, 24};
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

    static EnvHints from_process_env();
};

struct DiscoveryRequest {
    EnvHints env;
    Size size{80, 24};
    std::string backend_name = "headless";
    std::string backend_version = "1.0";
    // Explicit override (Table 5.1 lists it as a detection source); when set
    // it wins over every discovered layer for color.level.
    std::optional<ColorLevel> color_level_override;
};

// Layered profile selection (AVUI-BCK-007). Effective order in this
// skeleton: conservative base -> bundled profile database (by TERM) ->
// environment hints (COLORTERM / NO_COLOR / LANG / TERM_PROGRAM) ->
// explicit override. terminfo and active probes are TODO(AVUI-BCK-007, M4).
// An unknown terminal degrades to a functional profile; discovery never
// fails or hangs.
CapabilityProfile discover_profile(const DiscoveryRequest& request);

// The bundled terminal profile database (N-33): minimal overrides for known
// terminals. Exposed for inspection/tests; consulted before probing.
// Returns the entry name applied to `profile`, or nullopt when unknown.
std::optional<std::string> apply_bundled_profile(CapabilityProfile& profile,
                                                 const std::string& term);

} // namespace avui::backend

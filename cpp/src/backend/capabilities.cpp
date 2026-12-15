// Capability profile canonical JSON (Schema 5.1 `avui.caps/v1`,
// AVUI-BCK-006) and backend-neutral layered discovery merge (AVUI-BCK-007).
#include <avui/backend/capabilities.hpp>

#include <algorithm>
#include <cstdlib>
#include <stdexcept>
#include <string>

namespace avui::backend {
namespace {

[[noreturn]] void fail(const std::string& what) {
    throw std::invalid_argument("avui::backend::CapabilityProfile: " + what);
}

std::string require_string(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_string()) {
        fail(std::string("field '") + key + "' must be a string");
    }
    return v.get<std::string>();
}

bool require_bool(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_boolean()) {
        fail(std::string("field '") + key + "' must be a boolean");
    }
    return v.get<bool>();
}

std::int64_t require_int(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_number_integer()) {
        fail(std::string("field '") + key + "' must be an integer");
    }
    return v.get<std::int64_t>();
}

const char* color_level_name(ColorLevel level) {
    switch (level) {
    case ColorLevel::Mono:
        return "mono";
    case ColorLevel::Colors8:
        return "8";
    case ColorLevel::Colors16:
        return "16";
    case ColorLevel::Colors256:
        return "256";
    case ColorLevel::TrueColor:
        return "truecolor";
    }
    return "8";
}

ColorLevel color_level_from_name(const std::string& s) {
    if (s == "mono") {
        return ColorLevel::Mono;
    }
    if (s == "8") {
        return ColorLevel::Colors8;
    }
    if (s == "16") {
        return ColorLevel::Colors16;
    }
    if (s == "256") {
        return ColorLevel::Colors256;
    }
    if (s == "truecolor") {
        return ColorLevel::TrueColor;
    }
    fail("unknown color.level '" + s + "'");
}

const char* mouse_mode_name(MouseMode m) {
    switch (m) {
    case MouseMode::None:
        return "none";
    case MouseMode::X10:
        return "x10";
    case MouseMode::Sgr1006:
        return "sgr1006";
    case MouseMode::ButtonEvent1002:
        return "button-event-1002";
    case MouseMode::AnyMotion1003:
        return "any-motion-1003";
    case MouseMode::Pixel1016:
        return "pixel-1016";
    }
    return "none";
}

MouseMode mouse_mode_from_name(const std::string& s) {
    if (s == "none") {
        return MouseMode::None;
    }
    if (s == "x10") {
        return MouseMode::X10;
    }
    if (s == "sgr1006") {
        return MouseMode::Sgr1006;
    }
    if (s == "button-event-1002") {
        return MouseMode::ButtonEvent1002;
    }
    if (s == "any-motion-1003") {
        return MouseMode::AnyMotion1003;
    }
    if (s == "pixel-1016") {
        return MouseMode::Pixel1016;
    }
    fail("unknown input.mouse '" + s + "'");
}

const char* keyboard_protocol_name(KeyboardProtocol k) {
    switch (k) {
    case KeyboardProtocol::Legacy:
        return "legacy";
    case KeyboardProtocol::Kitty:
        return "kitty";
    }
    return "legacy";
}

const char* clipboard_mode_name(ClipboardMode c) {
    switch (c) {
    case ClipboardMode::None:
        return "none";
    case ClipboardMode::Osc52:
        return "osc52";
    }
    return "none";
}

ClipboardMode clipboard_mode_from_name(const std::string& s) {
    if (s == "none") {
        return ClipboardMode::None;
    }
    if (s == "osc52") {
        return ClipboardMode::Osc52;
    }
    fail("unknown output.clipboard '" + s + "'");
}

const char* ambiguous_width_name(AmbiguousWidth a) {
    switch (a) {
    case AmbiguousWidth::Narrow:
        return "narrow";
    case AmbiguousWidth::Wide:
        return "wide";
    }
    return "narrow";
}

// True when a locale string (LANG/LC_ALL) declares a UTF-8 codeset.
bool locale_is_utf8(const std::string& locale) {
    return locale.find("UTF-8") != std::string::npos ||
           locale.find("utf-8") != std::string::npos ||
           locale.find("UTF8") != std::string::npos ||
           locale.find("utf8") != std::string::npos;
}

void push_source(std::vector<std::string>& sources, std::string source) {
    if (std::find(sources.begin(), sources.end(), source) == sources.end()) {
        sources.push_back(std::move(source));
    }
}

ColorLevel color_level_from_count(std::int64_t colors) {
    if (colors <= 0) {
        return ColorLevel::Mono;
    }
    if (colors <= 8) {
        return ColorLevel::Colors8;
    }
    if (colors <= 16) {
        return ColorLevel::Colors16;
    }
    if (colors <= 256) {
        return ColorLevel::Colors256;
    }
    return ColorLevel::TrueColor;
}

template <typename T>
void assign_if(const std::optional<T>& observed, T& target) {
    if (observed.has_value()) {
        target = *observed;
    }
}

} // namespace

nlohmann::json CapabilityProfile::to_json() const {
    return nlohmann::json{
        {"$schema", kSchema},
        {"backend", {{"name", backend.name}, {"version", backend.version}}},
        {"terminal",
         {{"term", terminal.term},
          {"program", terminal.program},
          {"profile", terminal.profile},
          {"cache_key", terminal.cache_key}}},
        {"size", {{"width", size.width}, {"height", size.height}}},
        {"size_capabilities",
         {{"in_band_resize", size_capabilities.in_band_resize},
          {"pixel_size",
           size_capabilities.pixel_size
               ? nlohmann::json{{"width", size_capabilities.pixel_size->width},
                                 {"height", size_capabilities.pixel_size->height}}
               : nlohmann::json(nullptr)}}},
        {"color",
         {{"level", color_level_name(color.level)},
          {"no_color", color.no_color},
          {"default_colors", color.default_colors}}},
        {"attributes",
         {{"bold", attributes.bold},
          {"dim", attributes.dim},
          {"italic", attributes.italic},
          {"underline", attributes.underline},
          {"reverse", attributes.reverse},
          {"blink", attributes.blink},
          {"strike", attributes.strike}}},
        {"unicode",
         {{"utf8", unicode.utf8},
          {"emoji_wide", unicode.emoji_wide},
          {"ambiguous_width", ambiguous_width_name(unicode.ambiguous_width)}}},
        {"input",
         {{"mouse", mouse_mode_name(input.mouse)},
          {"focus_events", input.focus_events},
          {"bracketed_paste", input.bracketed_paste},
          {"keyboard_protocol", keyboard_protocol_name(input.keyboard_protocol)}}},
        {"output",
         {{"cursor_control", output.cursor_control},
          {"cursor_shape", output.cursor_shape},
          {"title", output.title},
          {"hyperlinks", output.hyperlinks},
          {"clipboard", clipboard_mode_name(output.clipboard)},
          {"synchronized_output", output.synchronized_output}}},
        {"discovery",
         {{"sources", discovery.sources},
          {"probes", discovery.probes},
          {"probe_timeout_ms", discovery.probe_timeout_ms}}}};
}

CapabilityProfile CapabilityProfile::from_json(const nlohmann::json& j) try {
    if (!j.is_object()) {
        fail("profile must be an object");
    }
    if (require_string(j, "$schema") != kSchema) {
        fail("schema must be 'avui.caps/v1'");
    }
    CapabilityProfile p;
    const auto& b = j.at("backend");
    p.backend.name = require_string(b, "name");
    p.backend.version = require_string(b, "version");
    const auto& t = j.at("terminal");
    p.terminal.term = require_string(t, "term");
    p.terminal.program = require_string(t, "program");
    p.terminal.profile = require_string(t, "profile");
    p.terminal.cache_key = require_string(t, "cache_key");
    const auto& s = j.at("size");
    p.size = Size{static_cast<std::int32_t>(require_int(s, "width")),
                  static_cast<std::int32_t>(require_int(s, "height"))};
    // BCK-018: optional for backward replay compatibility — recorded
    // seeds embed caps/v1 documents predating the field.
    if (j.contains("size_capabilities")) {
        const auto& sc = j.at("size_capabilities");
        p.size_capabilities.in_band_resize = require_bool(sc, "in_band_resize");
        const auto& ps = sc.at("pixel_size");
        if (ps.is_object()) {
            PixelSize parsed{require_int(ps, "width"), require_int(ps, "height")};
            if (parsed.width <= 0 || parsed.height <= 0) {
                fail("size_capabilities.pixel_size must be positive");
            }
            p.size_capabilities.pixel_size = parsed;
        } else if (!ps.is_null()) {
            fail("size_capabilities.pixel_size must be an object or null");
        }
    }
    const auto& c = j.at("color");
    p.color.level = color_level_from_name(require_string(c, "level"));
    p.color.no_color = require_bool(c, "no_color");
    p.color.default_colors = require_bool(c, "default_colors");
    const auto& a = j.at("attributes");
    p.attributes.bold = require_bool(a, "bold");
    p.attributes.dim = require_bool(a, "dim");
    p.attributes.italic = require_bool(a, "italic");
    p.attributes.underline = require_bool(a, "underline");
    p.attributes.reverse = require_bool(a, "reverse");
    p.attributes.blink = require_bool(a, "blink");
    p.attributes.strike = require_bool(a, "strike");
    const auto& u = j.at("unicode");
    p.unicode.utf8 = require_bool(u, "utf8");
    p.unicode.emoji_wide = require_bool(u, "emoji_wide");
    const auto aw = require_string(u, "ambiguous_width");
    if (aw == "narrow") {
        p.unicode.ambiguous_width = AmbiguousWidth::Narrow;
    } else if (aw == "wide") {
        p.unicode.ambiguous_width = AmbiguousWidth::Wide;
    } else {
        fail("unknown unicode.ambiguous_width '" + aw + "'");
    }
    const auto& i = j.at("input");
    p.input.mouse = mouse_mode_from_name(require_string(i, "mouse"));
    p.input.focus_events = require_bool(i, "focus_events");
    p.input.bracketed_paste = require_bool(i, "bracketed_paste");
    const auto kp = require_string(i, "keyboard_protocol");
    if (kp == "legacy") {
        p.input.keyboard_protocol = KeyboardProtocol::Legacy;
    } else if (kp == "kitty") {
        p.input.keyboard_protocol = KeyboardProtocol::Kitty;
    } else {
        fail("unknown input.keyboard_protocol '" + kp + "'");
    }
    const auto& o = j.at("output");
    p.output.cursor_control = require_bool(o, "cursor_control");
    p.output.cursor_shape = require_bool(o, "cursor_shape");
    p.output.title = require_bool(o, "title");
    p.output.hyperlinks = require_bool(o, "hyperlinks");
    p.output.clipboard = clipboard_mode_from_name(require_string(o, "clipboard"));
    p.output.synchronized_output = require_bool(o, "synchronized_output");
    const auto& d = j.at("discovery");
    if (!d.at("sources").is_array() || !d.at("probes").is_array()) {
        fail("discovery.sources and discovery.probes must be arrays");
    }
    for (const auto& src : d.at("sources")) {
        p.discovery.sources.push_back(src.get<std::string>());
    }
    for (const auto& probe : d.at("probes")) {
        p.discovery.probes.push_back(probe.get<std::string>());
    }
    p.discovery.probe_timeout_ms = require_int(d, "probe_timeout_ms");
    return p;
} catch (const nlohmann::json::exception& e) {
    // Missing/ill-typed fields surface as the typed schema error.
    fail(std::string("malformed profile JSON: ") + e.what());
}

CapabilityProfile CapabilityProfile::deserialize(const std::string& bytes) {
    return from_json(nlohmann::json::parse(bytes));
}

// --- Discovery (AVUI-BCK-007) ---

namespace detail {
std::function<void(std::string_view)> avui_colors_diagnostic_sink;
} // namespace detail

std::optional<ColorLevel> parse_avui_colors(std::string_view value) {
    if (value == "mono") {
        return ColorLevel::Mono;
    }
    if (value == "8") {
        return ColorLevel::Colors8;
    }
    if (value == "16") {
        return ColorLevel::Colors16;
    }
    if (value == "256") {
        return ColorLevel::Colors256;
    }
    if (value == "truecolor") {
        return ColorLevel::TrueColor;
    }
    return std::nullopt;
}

namespace {

// BCK-021: bound the echoed spelling to 32 bytes without ever splitting a
// UTF-8 sequence (mirrors the Python decode bound).
std::string bounded_avui_colors_echo(std::string_view value) {
    constexpr std::size_t kMaxEchoBytes = 32;
    if (value.size() <= kMaxEchoBytes) {
        return std::string(value);
    }
    std::string_view truncated = value.substr(0, kMaxEchoBytes);
    while (!truncated.empty()) {
        const unsigned char last =
            static_cast<unsigned char>(truncated.back());
        if ((last & 0xC0) == 0x80) {
            truncated.remove_suffix(1); // continuation byte: sequence was cut
            continue;
        }
        if (last >= 0xC0) {
            truncated.remove_suffix(1); // lead byte whose tail was cut
        }
        break;
    }
    return std::string(truncated);
}

void report_avui_colors_diagnostic(std::string_view value) {
    if (!detail::avui_colors_diagnostic_sink) {
        return;
    }
    const std::string message =
        "AVUI_COLORS='" + bounded_avui_colors_echo(value) +
        "' is not one of mono|8|16|256|truecolor; "
        "using the discovered color level";
    detail::avui_colors_diagnostic_sink(message);
}

} // namespace

EnvHints EnvHints::from_process_env() {
    EnvHints hints;
    if (const char* v = std::getenv("TERM")) {
        hints.term = v;
    }
    if (const char* v = std::getenv("COLORTERM")) {
        hints.colorterm = v;
    }
    if (const char* v = std::getenv("TERM_PROGRAM")) {
        hints.term_program = v;
    }
    // LC_ALL takes precedence over LANG (POSIX locale precedence).
    if (const char* v = std::getenv("LC_ALL")) {
        if (*v != '\0') {
            hints.lang = v;
        }
    }
    if (!hints.lang.has_value()) {
        if (const char* v = std::getenv("LANG")) {
            hints.lang = v;
        }
    }
    hints.no_color = std::getenv("NO_COLOR") != nullptr;
    if (const char* v = std::getenv("CLICOLOR_FORCE")) {
        const std::string value(v);
        hints.clicolor_force = !value.empty() && value != "0";
    }
    // BCK-021: capture the reserved channel whenever it is set — an empty
    // spelling stays present and surfaces as the invalid diagnostic.
    if (const char* v = std::getenv("AVUI_COLORS")) {
        hints.avui_colors = v;
    }
    return hints;
}

std::optional<std::string> apply_bundled_profile(CapabilityProfile& profile,
                                                 const std::string& term) {
    // Bundled terminal profile database (N-33): minimal overrides for known
    // terminals, consulted before probing. An unknown terminal keeps the
    // conservative base — degraded but functional (AVUI-BCK-007).
    if (term.empty()) {
        return std::nullopt;
    }
    const auto starts_with = [&term](const char* prefix) {
        return term.rfind(prefix, 0) == 0;
    };

    if (term == "dumb") {
        // AVUI-BCK-010: no reliable cursor addressing; the runtime refuses
        // interactive mode above this profile.
        profile.color.level = ColorLevel::Mono;
        profile.output.cursor_control = false;
        profile.output.title = false;
        profile.size_capabilities.in_band_resize = false;
        profile.size_capabilities.pixel_size.reset();
        return std::string("dumb");
    }
    if (starts_with("xterm-256color") || starts_with("screen-256color") ||
        starts_with("tmux-256color")) {
        profile.color.level = ColorLevel::Colors256;
        profile.attributes.italic = true;
        profile.attributes.strike = true;
        profile.output.cursor_shape = true;
        profile.output.title = true;
        profile.input.mouse = MouseMode::Sgr1006;
        profile.input.focus_events = true;
        profile.input.bracketed_paste = true;
    } else if (starts_with("xterm") || starts_with("rxvt")) {
        profile.color.level = ColorLevel::Colors8;
        profile.output.title = true;
        profile.input.mouse = MouseMode::X10;
        profile.input.bracketed_paste = true;
    } else if (term == "linux") {
        profile.color.level = ColorLevel::Colors8;
        profile.output.cursor_shape = false;
    } else if (starts_with("vt100") || starts_with("vt220")) {
        profile.color.level = ColorLevel::Mono;
        profile.output.cursor_shape = false;
    } else {
        return std::nullopt; // unknown terminal: keep the conservative base
    }

    if (starts_with("screen") || starts_with("tmux")) {
        // Multiplexer entries (§5.1.6): synchronized output and clipboard
        // are typically unavailable inside tmux/screen; the profile says so
        // rather than discovering it by corruption.
        profile.output.synchronized_output = false;
        profile.output.clipboard = ClipboardMode::None;
        // BCK-018: the pane swallows in-band resize reports; the stamp
        // keeps the ?2048 enable off regardless of probe evidence.
        profile.size_capabilities.in_band_resize = false;
        profile.size_capabilities.pixel_size.reset();
    }
    return term;
}

CapabilityProfile discover_profile(const DiscoveryRequest& request) {
    CapabilityProfile profile;
    profile.backend.name = request.backend_name;
    profile.backend.version = request.backend_version;
    profile.size = request.size;

    const EnvHints& env = request.env;
    const std::string term = env.term.value_or("");
    // Multiplexer panes (§5.1.6): their profile stamp is authoritative over
    // any probe evidence arriving through the pane.
    const bool multiplexer = term.rfind("screen", 0) == 0 ||
                             term.rfind("tmux", 0) == 0;
    if (env.term.has_value()) {
        profile.terminal.term = *env.term;
        profile.terminal.cache_key = *env.term;
    } else if (!request.terminal_cache_key.empty()) {
        profile.terminal.cache_key = request.terminal_cache_key;
    }

    if (request.probe_timeout_ms <= 0) {
        throw std::invalid_argument(
            "avui::backend::discover_profile: probe timeout must be positive");
    }
    // BCK-017: the probe budget never exceeds 100 ms.
    if (request.probe_timeout_ms > CapabilityProfile::kProbeTimeoutMs) {
        throw std::invalid_argument(
            "avui::backend::discover_profile: probe timeout must stay "
            "within the 100 ms budget");
    }
    profile.discovery.probe_timeout_ms = request.probe_timeout_ms;

    // Bundled profile constraints (N-33). Applied before observations so
    // terminfo and probes can supply stronger evidence without losing
    // multiplexer/dumb-terminal safety constraints below.
    bool profile_applied = false;
    if (env.term.has_value()) {
        if (const auto entry = apply_bundled_profile(profile, *env.term)) {
            profile.terminal.profile = *entry;
            profile_applied = true;
        }
    }

    // Layer 1: terminfo/platform observations. The concrete backend owns the
    // database calls; the shared core consumes only typed data.
    if (request.terminfo.available) {
        if (request.terminfo.colors.has_value()) {
            profile.color.level =
                color_level_from_count(*request.terminfo.colors);
        }
        if (request.terminfo.truecolor.value_or(false)) {
            profile.color.level = ColorLevel::TrueColor;
        }
        assign_if(request.terminfo.cursor_control,
                  profile.output.cursor_control);
        assign_if(request.terminfo.cursor_shape, profile.output.cursor_shape);
        assign_if(request.terminfo.bold, profile.attributes.bold);
        assign_if(request.terminfo.dim, profile.attributes.dim);
        assign_if(request.terminfo.italic, profile.attributes.italic);
        assign_if(request.terminfo.underline, profile.attributes.underline);
        assign_if(request.terminfo.reverse, profile.attributes.reverse);
        assign_if(request.terminfo.blink, profile.attributes.blink);
        assign_if(request.terminfo.strike, profile.attributes.strike);
        assign_if(request.terminfo.title, profile.output.title);
        assign_if(request.terminfo.focus_events, profile.input.focus_events);
        assign_if(request.terminfo.bracketed_paste,
                  profile.input.bracketed_paste);
        assign_if(request.terminfo.keyboard_protocol,
                  profile.input.keyboard_protocol);
        assign_if(request.terminfo.hyperlinks, profile.output.hyperlinks);
        assign_if(request.terminfo.synchronized_output,
                  profile.output.synchronized_output);
        assign_if(request.terminfo.utf8, profile.unicode.utf8);
        assign_if(request.terminfo.emoji_wide, profile.unicode.emoji_wide);
        if (request.terminfo.mouse_mode.has_value()) {
            profile.input.mouse = *request.terminfo.mouse_mode;
        } else if (request.terminfo.mouse.has_value()) {
            if (!*request.terminfo.mouse) {
                profile.input.mouse = MouseMode::None;
            } else if (profile.input.mouse == MouseMode::None) {
                // terminfo's `kmous` proves mouse support but does not encode
                // X10 vs. SGR 1006. Preserve a stronger profile-DB mode.
                profile.input.mouse = MouseMode::X10;
            }
        }
    }

    // Layer 2: environment hints. These inform but never prove a capability;
    // they refine what the database left open (Table 5.1 precedence).
    bool env_contributed = false;
    if (env.colorterm.has_value() &&
        (*env.colorterm == "truecolor" || *env.colorterm == "24bit")) {
        profile.color.level = ColorLevel::TrueColor;
        env_contributed = true;
    }
    if (env.term_program.has_value()) {
        profile.terminal.program = *env.term_program;
        env_contributed = true;
    }
    if (env.lang.has_value()) {
        if (locale_is_utf8(*env.lang)) {
            profile.unicode.utf8 = true;
            profile.unicode.emoji_wide = true;
        } else {
            profile.unicode.utf8 = false;
            profile.unicode.emoji_wide = false;
        }
        env_contributed = true;
    }
    const ColorLevel level_before_no_color = profile.color.level;
    if (env.no_color) {
        // NO_COLOR honored (Table 5.1): attributes only.
        profile.color.level = ColorLevel::Mono;
        profile.color.no_color = true;
        env_contributed = true;
    }
    if (env.clicolor_force) {
        // CLICOLOR_FORCE forces color past NO_COLOR (AVUI-STY-004): keep the
        // terminal-derived level, elevated to the base ANSI set if the
        // signals themselves were monochrome.
        profile.color.level = level_before_no_color == ColorLevel::Mono
                                  ? ColorLevel::Colors16
                                  : level_before_no_color;
        profile.color.no_color = false;
        env_contributed = true;
    }
    // Layer 4: bounded/cached active-probe results. Like terminfo, probe I/O
    // is concrete-backend work; the core applies only completed evidence.
    if (request.probes.enabled || request.probes.cached) {
        assign_if(request.probes.cursor_control,
                  profile.output.cursor_control);
        assign_if(request.probes.emoji_wide, profile.unicode.emoji_wide);
        assign_if(request.probes.ambiguous_width,
                  profile.unicode.ambiguous_width);
        assign_if(request.probes.keyboard_protocol,
                  profile.input.keyboard_protocol);
        assign_if(request.probes.synchronized_output,
                  profile.output.synchronized_output);
        assign_if(request.probes.hyperlinks, profile.output.hyperlinks);
        if (request.probes.clipboard.has_value() && !multiplexer) {
            // BCK-020: OSC52 clipboard is probe-affirmed only, and the
            // multiplexer stamp stays authoritative (the BCK-018 rule); the
            // config gate in AnsiVtBackend::initialize keeps it off unless
            // the application opts in.
            profile.output.clipboard = *request.probes.clipboard
                                          ? ClipboardMode::Osc52
                                          : ClipboardMode::None;
        }
        if (request.probes.terminal_program.has_value()) {
            profile.terminal.program = *request.probes.terminal_program;
        }
        // BCK-017/018: the DECRQSS replies and the window report land in
        // size_capabilities; the multiplexer stamp stays authoritative.
        if (multiplexer) {
            profile.size_capabilities.in_band_resize = false;
            profile.size_capabilities.pixel_size.reset();
        } else {
            assign_if(request.probes.in_band_resize,
                      profile.size_capabilities.in_band_resize);
            if (request.probes.pixel_size.has_value()) {
                profile.size_capabilities.pixel_size = *request.probes.pixel_size;
            }
        }
        profile.discovery.probes = request.probes.completed;
    }

    // TERM=dumb is a hard degraded-terminal contract (AVUI-BCK-010), not a
    // hint that COLORTERM or a stale cache may override.
    if (env.term == std::optional<std::string>{"dumb"}) {
        profile.color.level = ColorLevel::Mono;
        profile.output.cursor_control = false;
        profile.output.cursor_shape = false;
        profile.output.title = false;
        profile.input.mouse = MouseMode::None;
        profile.input.focus_events = false;
        profile.input.bracketed_paste = false;
        profile.input.keyboard_protocol = KeyboardProtocol::Legacy;
        profile.output.synchronized_output = false;
        profile.size_capabilities.in_band_resize = false;
        profile.size_capabilities.pixel_size.reset();
    }

    // Publish sources in the normative layer order independent of the merge
    // mechanics above.
    if (request.terminfo.available) {
        push_source(profile.discovery.sources, request.platform_source);
    }
    if (env_contributed) {
        push_source(profile.discovery.sources, "env");
    }
    if (profile_applied) {
        push_source(profile.discovery.sources, "profile-db");
    }
    if (request.probes.cached) {
        push_source(profile.discovery.sources, "probe-cache");
    } else if (request.probes.enabled) {
        push_source(profile.discovery.sources, "active-probe");
    }

    // AVUI_COLORS feeds the color_level_override slot (AVUI-BCK-021) when
    // the programmatic slot is free. NO_COLOR outranks it — an explicit
    // disable beats an explicit enable — and an invalid spelling falls
    // back to the discovered level with one bounded diagnostic, so
    // discovery never fails.
    std::optional<ColorLevel> override_level = request.color_level_override;
    if (!override_level.has_value() && env.avui_colors.has_value()) {
        const std::optional<ColorLevel> parsed_env_level =
            parse_avui_colors(*env.avui_colors);
        if (!parsed_env_level.has_value()) {
            report_avui_colors_diagnostic(*env.avui_colors);
        } else if (!profile.color.no_color) {
            override_level = parsed_env_level;
        }
    }
    if (override_level.has_value()) {
        // Explicit override wins over every discovered layer (Table 5.1);
        // the override source records that the level was coerced.
        profile.color.level = *override_level;
        profile.color.no_color = false;
        push_source(profile.discovery.sources, "override");
    }
    return profile;
}

} // namespace avui::backend

#include <avui/backend/ansi_vt.hpp>

#include "windows_legacy.hpp"
#include "windows_tiered.hpp"

#include <cstdint>
#include <limits>
#include <memory>
#include <utility>

#include <windows.h>

namespace avui::backend::ansi_vt {
namespace {

LegacyWindowsConsoleBackend::Config
legacy_config(const AnsiVtBackend::Config& source) {
    LegacyWindowsConsoleBackend::Config target;
    target.backend_version = source.backend_version;
    target.environment = source.environment;
    target.color_level_override = source.color_level_override;
    target.normalizer = source.normalizer;
    target.input_chunk_bytes = source.input_chunk_bytes;
    target.max_pending_events = source.max_pending_events;
    target.max_transaction_bytes = source.max_transaction_bytes;
    target.max_title_bytes = source.max_title_bytes;
    target.fatal_after_recoverable_commits =
        source.fatal_after_recoverable_commits;
    return target;
}

} // namespace

NativeTerminalInspection inspect_native_terminal_environment() {
    NativeTerminalInspection inspection;
    const HANDLE input = ::GetStdHandle(STD_INPUT_HANDLE);
    const HANDLE output = ::GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD input_mode = 0;
    DWORD output_mode = 0;
    inspection.input_is_terminal =
        input != nullptr && input != INVALID_HANDLE_VALUE &&
        ::GetConsoleMode(input, &input_mode) != 0;
    inspection.output_is_terminal =
        output != nullptr && output != INVALID_HANDLE_VALUE &&
        ::GetConsoleMode(output, &output_mode) != 0;

    CONSOLE_SCREEN_BUFFER_INFO screen{};
    if (inspection.output_is_terminal &&
        ::GetConsoleScreenBufferInfo(output, &screen) != 0) {
        const LONG width = static_cast<LONG>(screen.srWindow.Right) -
                           static_cast<LONG>(screen.srWindow.Left) + 1;
        const LONG height = static_cast<LONG>(screen.srWindow.Bottom) -
                            static_cast<LONG>(screen.srWindow.Top) + 1;
        if (width > 0 && height > 0 &&
            width <= std::numeric_limits<std::int32_t>::max() &&
            height <= std::numeric_limits<std::int32_t>::max()) {
            inspection.size = Size{static_cast<std::int32_t>(width),
                                   static_cast<std::int32_t>(height)};
        }
    }

    const bool vt_enabled = inspection.output_is_terminal &&
                            (output_mode &
                             ENABLE_VIRTUAL_TERMINAL_PROCESSING) != 0;
    TerminfoHints platform;
    if (inspection.output_is_terminal) {
        platform.available = true;
        platform.colors = vt_enabled ? (1 << 24) : 16;
        platform.truecolor = vt_enabled;
        platform.cursor_control = true;
        platform.cursor_shape = vt_enabled;
        platform.bold = true;
        platform.dim = vt_enabled;
        platform.italic = false;
        platform.underline = vt_enabled;
        platform.reverse = true;
        platform.blink = false;
        platform.strike = false;
        platform.title = true;
        platform.mouse = true;
        platform.mouse_mode = MouseMode::Sgr1006;
        platform.focus_events = false;
        platform.bracketed_paste = false;
        platform.keyboard_protocol = KeyboardProtocol::Legacy;
        platform.hyperlinks = false;
        platform.synchronized_output = false;
        platform.utf8 = vt_enabled && ::GetConsoleOutputCP() == CP_UTF8;
        platform.emoji_wide = false;
    }

    DiscoveryRequest request;
    request.env = EnvHints::from_process_env();
    request.terminfo = std::move(platform);
    request.size = inspection.size;
    request.backend_name =
        vt_enabled ? "windows-console" : "windows-console-legacy";
    request.backend_version = "1.0";
    request.platform_source = "windows-console";
    request.terminal_cache_key = request.backend_name;
    inspection.capabilities = discover_profile(request);

    const bool dumb = request.env.term == std::optional<std::string>{"dumb"};
    inspection.interactive = inspection.input_is_terminal &&
                             inspection.output_is_terminal && !dumb;
    if (!inspection.input_is_terminal || !inspection.output_is_terminal) {
        inspection.detail =
            "standard input and output are not both Windows Console handles";
    } else if (dumb) {
        inspection.detail = "TERM=dumb disables interactive terminal mode";
    } else if (vt_enabled) {
        inspection.detail = "Windows Console VT mode is already enabled";
    } else {
        inspection.detail =
            "legacy Console is available; runtime may enable VT and fall back";
    }

    inspection.backends.push_back(
        BackendAvailability{"headless", true, true,
                            "always available without terminal acquisition"});
    inspection.backends.push_back(BackendAvailability{
        "windows-console-vt", true,
        inspection.interactive && vt_enabled,
        vt_enabled ? "virtual-terminal mode is enabled"
                   : "virtual-terminal mode is not currently enabled"});
    inspection.backends.push_back(BackendAvailability{
        "windows-console-legacy", true, inspection.interactive,
        inspection.interactive
            ? "semantic legacy Console fallback is available"
            : inspection.detail});
    return inspection;
}

std::unique_ptr<Backend>
make_native_windows_backend(AnsiVtBackend::Config config) {
    const LegacyWindowsConsoleBackend::Config fallback = legacy_config(config);
    return std::make_unique<TieredWindowsBackend>(
        [config] { return std::make_unique<AnsiVtBackend>(config); },
        [fallback] {
            return std::make_unique<LegacyWindowsConsoleBackend>(fallback);
        });
}

} // namespace avui::backend::ansi_vt

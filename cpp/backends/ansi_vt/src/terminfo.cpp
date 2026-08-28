#include "posix_terminal.hpp"

#include <mutex>

#if AVUI_ANSI_VT_HAS_TERMINFO
#include <term.h>
#endif

namespace avui::backend::ansi_vt {

TerminfoHints read_posix_terminfo_hints(int output_fd) {
    TerminfoHints hints;
#if AVUI_ANSI_VT_HAS_TERMINFO
    // setupterm/tiget* use process-global cur_term state. Keep that state
    // entirely inside the terminal-specific target and serialize access.
    static std::mutex terminfo_mutex;
    std::lock_guard<std::mutex> lock(terminfo_mutex);

    TERMINAL* previous = cur_term;
    int error = 0;
    if (::setupterm(nullptr, output_fd, &error) != 0 || error <= 0) {
        if (previous != nullptr) {
            (void)::set_curterm(previous);
        }
        return hints;
    }

    TERMINAL* current = cur_term;
    const auto has_string = [](const char* name) {
        char* value = ::tigetstr(const_cast<char*>(name));
        return value != nullptr && value != reinterpret_cast<char*>(-1);
    };
    const auto flag = [](const char* name) {
        const int value = ::tigetflag(const_cast<char*>(name));
        return value >= 0 ? std::optional<bool>{value == 1} : std::nullopt;
    };

    hints.available = true;
    const int colors = ::tigetnum(const_cast<char*>("colors"));
    if (colors >= 0) {
        hints.colors = colors;
    }
    const auto rgb = flag("RGB");
    const auto tc = flag("Tc");
    if (rgb.has_value() || tc.has_value()) {
        hints.truecolor = rgb.value_or(false) || tc.value_or(false);
    }
    hints.cursor_control = has_string("cup");
    hints.bold = has_string("bold");
    hints.dim = has_string("dim");
    hints.italic = has_string("sitm");
    hints.underline = has_string("smul");
    hints.reverse = has_string("rev");
    hints.blink = has_string("blink");
    hints.strike = has_string("smxx");
    hints.title = has_string("tsl") && has_string("fsl");
    hints.mouse = has_string("kmous");

    if (previous != nullptr) {
        (void)::set_curterm(previous);
    }
    if (current != nullptr && current != previous) {
        (void)::del_curterm(current);
    }
#else
    (void)output_fd;
#endif
    return hints;
}

} // namespace avui::backend::ansi_vt

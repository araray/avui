#pragma once

#include <memory>

#include <avui/backend/ansi_vt.hpp>

namespace avui::backend::ansi_vt {

// Internal/test factory using borrowed descriptors. Raw handles stay out of
// installed public APIs (AVUI-BCK-005). allow_terminal_signals (default
// true) gates the SIGTSTP/SIGCONT restoration pair (AVUI-PORT-012): false
// keeps the pair uninstalled and inert.
std::unique_ptr<TerminalTransport> make_posix_terminal_transport_for_fds(
    int input_fd, int output_fd, bool allow_terminal_signals = true);

// PORT-012 test seam: the transport's SIGTSTP handoff runs through this
// hook. set_posix_background_stop_hook swaps it (returns the previous one)
// so an in-process test can record the stop without really stopping.
using PosixBackgroundStopHook = void (*)();
PosixBackgroundStopHook set_posix_background_stop_hook(PosixBackgroundStopHook hook);

TerminfoHints read_posix_terminfo_hints(int output_fd);

NativeTerminalInspection
inspect_posix_terminal_fds(int input_fd, int output_fd, EnvHints environment);

} // namespace avui::backend::ansi_vt

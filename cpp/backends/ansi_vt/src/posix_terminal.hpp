#pragma once

#include <memory>

#include <avui/backend/ansi_vt/transport.hpp>

namespace avui::backend::ansi_vt {

// Internal/test factory using borrowed descriptors. Raw handles stay out of
// installed public APIs (AVUI-BCK-005).
std::unique_ptr<TerminalTransport>
make_posix_terminal_transport_for_fds(int input_fd, int output_fd);

TerminfoHints read_posix_terminfo_hints(int output_fd);

} // namespace avui::backend::ansi_vt

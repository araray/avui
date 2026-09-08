// Compile contract: the public terminal-session header is self-contained
// (AVUI-API-003) and TerminalSession is move-only (AVUI-CPP-018).
#include <avui/runtime/terminal_session.hpp>

#include <type_traits>

static_assert(!std::is_copy_constructible<avui::TerminalSession>::value,
              "TerminalSession is move-only");
static_assert(!std::is_copy_assignable<avui::TerminalSession>::value,
              "TerminalSession is move-only");
static_assert(std::is_move_constructible<avui::TerminalSession>::value,
              "TerminalSession is movable");
static_assert(std::is_move_assignable<avui::TerminalSession>::value,
              "TerminalSession is movable");
static_assert(std::is_nothrow_move_constructible<avui::TerminalSession>::value,
              "TerminalSession moves are noexcept");
static_assert(std::is_default_constructible<avui::TerminalSession>::value,
              "TerminalSession supports acquire()-later construction");

int main() { return 0; }

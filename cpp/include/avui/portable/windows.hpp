// The one sanctioned way to include <windows.h> inside AVUI (2026-09-30
// MSVC bring-up, AVUI-PORT-001): lean and macro-clean.
//
// Every direct `#include <windows.h>` in this codebase is a defect waiting
// to fire, because the Windows headers export polluting macros that break
// ordinary identifiers elsewhere in the tree:
//
//   ERROR        vs. Availability::ERROR  (avui/core/state.hpp)
//   min / max    vs. std::min / std::max  (suppressed via NOMINMAX)
//
// Include this header instead, inside the usual `#ifdef _WIN32` region; it
// requests a lean header set, then drops the polluting macros again.
//
// The undef list is evidence-grown only: `far`/`near`/`IN`/`OUT` are
// legacy EMPTY macros the SDK's own headers (in6addr.h & co.) still rely
// on, so undefining them breaks later SDK includes — they stay defined.
// `ERROR` is the one observed collision (wingdi.h constant macro).
#ifndef AVUI_PORTABLE_WINDOWS_HPP_INCLUDED
#define AVUI_PORTABLE_WINDOWS_HPP_INCLUDED

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#include <windows.h>

#undef ERROR

#endif // AVUI_PORTABLE_WINDOWS_HPP_INCLUDED

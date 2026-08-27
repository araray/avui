// Orthogonal state dimensions per Table 3.7 (AVUI-STA-001).
// No value of one dimension may imply a value of another; mixed enums are
// forbidden, so each dimension is its own enum class.
#pragma once

#include <cstdint>

namespace avui {

// Structural membership in the tree; gates every other dimension's
// observability.
enum class Lifecycle : std::uint8_t { UNMOUNTED, MOUNTED, DISPOSING, DISPOSED };

// HIDDEN participates in layout but is not painted/hit-tested/focusable;
// COLLAPSED consumes no layout space.
enum class Visibility : std::uint8_t { VISIBLE, HIDDEN, COLLAPSED };

enum class Enablement : std::uint8_t { ENABLED, DISABLED };

enum class Availability : std::uint8_t { AVAILABLE, UNAVAILABLE, LOADING, ERROR };

// Derived solely from the FocusManager; never settable directly by widgets.
enum class Focus : std::uint8_t { UNFOCUSED, FOCUSED, FOCUS_WITHIN };

// Spec-spelling stringifiers (Table 3.7), for diagnostics and inspection
// (AVUI-WID-005). Header-only; added in M3a.
inline const char* to_string(Lifecycle s) noexcept {
    switch (s) {
    case Lifecycle::UNMOUNTED: return "UNMOUNTED";
    case Lifecycle::MOUNTED:   return "MOUNTED";
    case Lifecycle::DISPOSING: return "DISPOSING";
    case Lifecycle::DISPOSED:  return "DISPOSED";
    }
    return "?";
}
inline const char* to_string(Visibility s) noexcept {
    switch (s) {
    case Visibility::VISIBLE:   return "VISIBLE";
    case Visibility::HIDDEN:    return "HIDDEN";
    case Visibility::COLLAPSED: return "COLLAPSED";
    }
    return "?";
}
inline const char* to_string(Enablement s) noexcept {
    return s == Enablement::ENABLED ? "ENABLED" : "DISABLED";
}
inline const char* to_string(Availability s) noexcept {
    switch (s) {
    case Availability::AVAILABLE:   return "AVAILABLE";
    case Availability::UNAVAILABLE: return "UNAVAILABLE";
    case Availability::LOADING:     return "LOADING";
    case Availability::ERROR:       return "ERROR";
    }
    return "?";
}
inline const char* to_string(Focus s) noexcept {
    switch (s) {
    case Focus::UNFOCUSED:    return "UNFOCUSED";
    case Focus::FOCUSED:      return "FOCUSED";
    case Focus::FOCUS_WITHIN: return "FOCUS_WITHIN";
    }
    return "?";
}

} // namespace avui

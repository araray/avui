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

} // namespace avui

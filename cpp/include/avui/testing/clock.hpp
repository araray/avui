// AVUI virtual-clock absolute advance (AVUI-TEST-045) — the C++ mirror
// of Python's avui.testing.clock: advance_to(target) shares one semantics
// with the harness's relative advance(delta) — forward targets delegate
// to VirtualClock::advance_ms and report the applied delta, while a
// backward target raises the typed ClockNonMonotonicError record (code
// "testing.clock_non_monotonic") and leaves the clock untouched. The jump
// itself fires nothing: due-timer pumping stays with the caller, so tests
// keep exact control over when missed-tick accounting happens (§4.4.4).
//
// Not part of avui_core: the testing component owns this.
#pragma once

#include <cstdint>
#include <stdexcept>

#include <avui/core/error.hpp>
#include <avui/runtime/scheduler.hpp> // Clock, VirtualClock

namespace avui::testing {

// A backward advance_to target: a virtual clock is monotonic and never
// jumps backwards. Carries the clock's current time and the rejected
// target (context keys clock_now_ms / target_ms) plus a remediation.
class ClockNonMonotonicError : public Error {
  public:
    ClockNonMonotonicError(std::int64_t clock_now_ms, std::int64_t target_ms);
};

// Advances the virtual clock to the absolute target `target_ms` and
// returns the applied delta (0 when the clock already sits at the target
// — the legal no-op). Negative targets are std::invalid_argument;
// backward targets raise ClockNonMonotonicError without touching the
// clock.
std::int64_t advance_to(VirtualClock& clock, std::int64_t target_ms);

} // namespace avui::testing

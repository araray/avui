// AVUI virtual-clock absolute advance (AVUI-TEST-045) — implementation
// of the avui::testing/clock.hpp contract.
#include <avui/testing/clock.hpp>

#include <cstdint>
#include <stdexcept>
#include <utility>

#include <nlohmann/json.hpp>

namespace avui::testing {

ClockNonMonotonicError::ClockNonMonotonicError(std::int64_t clock_now_ms,
                                               std::int64_t target_ms)
    : Error("testing clock cannot jump backwards", [&] {
          Error::Options options;
          options.code = "testing.clock_non_monotonic";
          options.scope = ErrorScope::Application;
          nlohmann::json context = nlohmann::json::object();
          context["clock_now_ms"] = clock_now_ms;
          context["target_ms"] = target_ms;
          options.context = std::move(context);
          options.remediation =
              "Advance only forward: pass a target strictly after the "
              "clock's current now_ms, or use the harness advance "
              "primitive for relative deltas.";
          return options;
      }()) {}

std::int64_t advance_to(VirtualClock& clock, std::int64_t target_ms) {
    if (target_ms < 0) {
        throw std::invalid_argument(
            "testing clock advance target must be non-negative");
    }
    const std::int64_t now_ms = clock.now_ms();
    if (target_ms < now_ms) {
        throw ClockNonMonotonicError(now_ms, target_ms);
    }
    const std::int64_t delta_ms = target_ms - now_ms;
    if (delta_ms > 0) {
        clock.advance_ms(delta_ms);
    }
    return delta_ms;
}

} // namespace avui::testing

// Application-scoped plugin lifecycle hooks (AVUI-PLG-011; spec file 13
// Table 14.12). C++ counterpart of `python/avui/plugins/lifecycle.py`.
//
// Plugins participate in the application lifecycle through the six
// application-scoped hooks — `on_register`, `on_validate`,
// `on_compat_check`, `on_app_start`, `on_reload`, `on_app_stop` — in that
// order, with the normative failure semantics:
//
// - `on_register` failure rejects the registration;
// - `on_validate` failure accumulates as a validation error;
// - `on_compat_check` failure refuses the load (terminal untouched);
// - `on_app_start` failure disables the plugin and lets the application
//   continue without it, unless the plugin was declared required, in which
//   case the partial start is rolled back in exact reverse start order;
// - `on_reload` failure rejects the reload for that plugin's contributions
//   and retains prior state;
// - `on_app_stop` failure is logged and shutdown continues.
//
// Hooks are never process-global: a coordinator is owned by exactly one
// application. Ordinary callback failures are contained through the P6
// plugin-boundary adapters (`invoke_plugin_hook`), so they arrive as one
// structured `avui::Error` with plugin provenance — wrapped, never replaced
// (AVUI-PLG-024). Reserved fatal conditions and `std::bad_alloc` propagate
// unwrapped. Deadline enforcement is cooperative: the injected clock
// accounts each hook's duration and an over-budget hook is an isolated
// timeout failure.
//
// Determinism: the injected clock (fake clock in tests) and the frozen
// (priority, name) ordering make every report deterministic; there is no
// ambient global and no terminal I/O.
#pragma once

#include <cstddef>
#include <functional>
#include <map>
#include <string>
#include <vector>

#include <avui/core/error.hpp>

namespace avui::plugins {

inline constexpr std::size_t kDefaultLifecycleMaxTargets = 256;
inline constexpr double kDefaultHookTimeoutSeconds = 30.0;
inline constexpr std::size_t kMaxLifecycleTargetBound = 4096;

inline constexpr std::string_view kLifecycleHookOnRegister = "on_register";
inline constexpr std::string_view kLifecycleHookOnValidate = "on_validate";
inline constexpr std::string_view kLifecycleHookOnCompatCheck =
    "on_compat_check";
inline constexpr std::string_view kLifecycleHookOnAppStart = "on_app_start";
inline constexpr std::string_view kLifecycleHookOnReload = "on_reload";
inline constexpr std::string_view kLifecycleHookOnAppStop = "on_app_stop";

// Stable codes (Python parity: `avui.plugins.lifecycle`).
inline constexpr std::string_view kHookFailedCode =
    "capability.plugin_hook_failed";
inline constexpr std::string_view kHookTimeoutCode =
    "capability.plugin_hook_timeout";
inline constexpr std::string_view kHookInvalidCode =
    "capability.plugin_hook_invalid";
inline constexpr std::string_view kHookBoundCode =
    "capability.plugin_hook_bound";
inline constexpr std::string_view kStartRolledBackCode =
    "capability.plugin_start_rolled_back";

bool is_lifecycle_hook_name(const std::string &hook) noexcept;

// One plugin's lifecycle participation for one application.
struct HookTarget {
  std::string name;
  int priority = 0;
  bool required = false;
  // hook name -> callback; unknown hook names are a construction error.
  std::map<std::string, std::function<void()>> hooks;
};

// One bounded, sanitized hook result for one plugin. `summary` names the
// original classification; arbitrary exception text is never retained.
struct HookOutcome {
  std::string plugin;
  std::string hook;
  std::string status; // invoked | failed | timeout | skipped | refused
  std::string error_code;
  std::string summary;
};

// Deterministic accounting for one hook pass over the plugin set.
struct LifecycleRunReport {
  bool ok() const noexcept { return failed == 0 && !rolled_back; }
  std::string hook;
  std::vector<HookOutcome> outcomes;
  std::size_t skipped = 0;
  std::size_t failed = 0;
  bool rolled_back = false;
};

class LifecycleCoordinator {
public:
  using Clock = std::function<double()>; // monotonic seconds
  using CancelProbe = std::function<bool()>;

  LifecycleCoordinator(Clock clock = {},
                       double hook_timeout_s = kDefaultHookTimeoutSeconds,
                       std::size_t max_targets = kDefaultLifecycleMaxTargets);

  LifecycleCoordinator(const LifecycleCoordinator &) = delete;
  LifecycleCoordinator &operator=(const LifecycleCoordinator &) = delete;

  // Deterministic (priority, name) execution order.
  static std::vector<HookTarget>
  ordered_targets(const std::vector<HookTarget> &targets);

  // Run one hook over the targets in deterministic order. `on_register`
  // failures and required-plugin `on_app_start` failures throw the
  // structured wrapped error (registration rejected / start rolled back);
  // every other failure is contained and accounted.
  LifecycleRunReport run(const std::string &hook,
                         const std::vector<HookTarget> &targets,
                         const CancelProbe &cancel_probe = {});

  // Started-plugin names in start order (rollback/leak checks).
  [[nodiscard]] std::vector<std::string> started_plugins() const;
  void reset() noexcept;

private:
  struct Invocation {
    HookOutcome outcome;
    bool failed = false;
    std::string code;
  };

  Invocation invoke(const HookTarget &target, const std::string &hook,
                    const std::function<void()> &callback);
  void rollback(const std::vector<HookTarget> &ordered,
                std::vector<HookOutcome> &outcomes);

  Clock clock_;
  double hook_timeout_s_;
  std::size_t max_targets_;
  std::vector<std::string> started_;
};

} // namespace avui::plugins

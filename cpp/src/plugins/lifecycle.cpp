#include <avui/plugins/lifecycle.hpp>

#include <algorithm>
#include <chrono>
#include <set>
#include <stdexcept>
#include <utility>

#include <avui/plugins/plugin_boundary.hpp>

namespace avui::plugins {

namespace {

double default_clock() noexcept {
  using clock_type = std::chrono::steady_clock;
  return std::chrono::duration_cast<std::chrono::duration<double>>(
             clock_type::now().time_since_epoch())
      .count();
}

[[noreturn]] void fail_lifecycle(const std::string &code,
                                 const std::string &summary,
                                 const nlohmann::json &context) {
  Error::Options options;
  options.code = code;
  options.context = context;
  options.remediation =
      "Fix the plugin hook contract; the application lifecycle is the "
      "application-scoped owner of plugin hooks.";
  throw Error(summary, options);
}

std::string hook_name(const std::string &hook) {
  if (!is_lifecycle_hook_name(hook)) {
    fail_lifecycle(kHookInvalidCode.data(), "unknown lifecycle hook",
                   nlohmann::json{{"hook", hook}});
  }
  return hook;
}

} // namespace

bool is_lifecycle_hook_name(const std::string &hook) noexcept {
  return hook == kLifecycleHookOnRegister || hook == kLifecycleHookOnValidate ||
         hook == kLifecycleHookOnCompatCheck ||
         hook == kLifecycleHookOnAppStart || hook == kLifecycleHookOnReload ||
         hook == kLifecycleHookOnAppStop;
}

LifecycleCoordinator::LifecycleCoordinator(Clock clock, double hook_timeout_s,
                                           std::size_t max_targets)
    : clock_(std::move(clock)), hook_timeout_s_(hook_timeout_s),
      max_targets_(max_targets) {
  if (!clock_) {
    clock_ = default_clock;
  }
  if (!(hook_timeout_s_ > 0.0)) {
    fail_lifecycle(kHookInvalidCode.data(),
                   "hook timeout must be a positive number",
                   nlohmann::json::object());
  }
  if (max_targets_ == 0 || max_targets_ > kMaxLifecycleTargetBound) {
    fail_lifecycle(kHookInvalidCode.data(), "lifecycle target bound is invalid",
                   nlohmann::json::object());
  }
}

std::vector<HookTarget>
LifecycleCoordinator::ordered_targets(const std::vector<HookTarget> &targets) {
  std::vector<HookTarget> ordered = targets;
  std::stable_sort(ordered.begin(), ordered.end(),
                   [](const HookTarget &a, const HookTarget &b) {
                     if (a.priority != b.priority) {
                       return a.priority < b.priority;
                     }
                     return a.name < b.name;
                   });
  return ordered;
}

LifecycleRunReport
LifecycleCoordinator::run(const std::string &hook,
                          const std::vector<HookTarget> &targets,
                          const CancelProbe &cancel_probe) {
  hook_name(hook);
  if (targets.size() > max_targets_) {
    fail_lifecycle(kHookBoundCode.data(), "lifecycle target bound exceeded",
                   nlohmann::json{{"bound", max_targets_}});
  }
  for (const HookTarget &target : targets) {
    if (target.name.empty() || target.name.size() > 512) {
      fail_lifecycle(kHookInvalidCode.data(),
                     "hook target name must be bounded non-empty text",
                     nlohmann::json::object());
    }
    for (const auto &entry : target.hooks) {
      if (!is_lifecycle_hook_name(entry.first)) {
        fail_lifecycle(
            kHookInvalidCode.data(),
            "hook target names an unknown lifecycle hook",
            nlohmann::json{{"plugin", target.name}, {"hook", entry.first}});
      }
      if (!static_cast<bool>(entry.second)) {
        fail_lifecycle(
            kHookInvalidCode.data(), "hook callback must be callable",
            nlohmann::json{{"plugin", target.name}, {"hook", entry.first}});
      }
    }
  }

  LifecycleRunReport report;
  report.hook = hook;
  std::vector<HookOutcome> outcomes;
  std::size_t failed = 0;
  bool rolled_back = false;

  std::vector<HookTarget> ordered = ordered_targets(targets);
  if (hook == kLifecycleHookOnAppStop) {
    // Newest-first over the plugins this coordinator actually started.
    std::vector<HookTarget> started_only;
    for (auto it = ordered.rbegin(); it != ordered.rend(); ++it) {
      if (std::find(started_.begin(), started_.end(), it->name) !=
          started_.end()) {
        started_only.push_back(*it);
      }
    }
    ordered = std::move(started_only);
  }

  for (const HookTarget &target : ordered) {
    const auto hook_entry = target.hooks.find(hook);
    if (hook_entry == target.hooks.end()) {
      continue;
    }
    if (cancel_probe && cancel_probe()) {
      HookOutcome outcome;
      outcome.plugin = target.name;
      outcome.hook = hook;
      outcome.status = "skipped";
      outcomes.push_back(std::move(outcome));
      ++report.skipped;
      continue;
    }
    if (hook == kLifecycleHookOnAppStart &&
        std::find(started_.begin(), started_.end(), target.name) !=
            started_.end()) {
      continue; // already started; idempotent start pass
    }
    Invocation invocation = invoke(target, hook, hook_entry->second);
    outcomes.push_back(invocation.outcome);
    if (!invocation.failed) {
      if (hook == kLifecycleHookOnAppStart) {
        started_.push_back(target.name);
      }
      continue;
    }
    ++failed;
    if (hook == kLifecycleHookOnRegister) {
      // Registration rejected; the wrapped error carries plugin provenance.
      Error::Options options;
      options.code = invocation.code;
      options.context = nlohmann::json{{"plugin", target.name}, {"hook", hook}};
      throw Error("plugin hook on_register failed for " + target.name, options);
    }
    if (hook == kLifecycleHookOnAppStart) {
      if (target.required) {
        rolled_back = true;
        rollback(ordered, outcomes);
        nlohmann::json rollback_json = nlohmann::json::array();
        for (const HookOutcome &item : outcomes) {
          if (item.hook == kLifecycleHookOnAppStop) {
            rollback_json.push_back(nlohmann::json{{"plugin", item.plugin},
                                                   {"status", item.status}});
          }
        }
        Error::Options options;
        options.code = kStartRolledBackCode.data();
        options.context = nlohmann::json{{"plugin", target.name},
                                         {"hook", hook},
                                         {"failed_code", invocation.code},
                                         {"rollback", rollback_json}};
        options.remediation =
            "Fix or remove the required plugin before the next application "
            "start.";
        throw Error("required plugin " + target.name +
                        " failed on_app_start; start rolled back",
                    options);
      }
      // The application continues without the failed plugin (Table 14.12).
      started_.erase(std::remove(started_.begin(), started_.end(), target.name),
                     started_.end());
    }
  }
  if (hook == kLifecycleHookOnAppStop) {
    for (const HookTarget &target : ordered) {
      started_.erase(std::remove(started_.begin(), started_.end(), target.name),
                     started_.end());
    }
  }
  report.outcomes = std::move(outcomes);
  report.failed = failed;
  report.rolled_back = rolled_back;
  return report;
}

LifecycleCoordinator::Invocation
LifecycleCoordinator::invoke(const HookTarget &target, const std::string &hook,
                             const std::function<void()> &callback) {
  HookOutcome outcome;
  outcome.plugin = target.name;
  outcome.hook = hook;
  const double start = clock_ ? clock_() : default_clock();
  try {
    PluginHookSite site =
        make_hook_site(target.name, hook, {}, ErrorScope::Application);
    invoke_plugin_hook(site, [&callback]() { callback(); });
  } catch (const Error &error) {
    outcome.status = "failed";
    outcome.error_code = error.code();
    outcome.summary = "wrapped plugin failure"; // no arbitrary text retained
    return {std::move(outcome), true, error.code()};
  } catch (const std::exception &error) {
    // invoke_plugin_hook already wrapped ordinary failures into structured
    // errors; reaching here means a reserved condition escaping the
    // boundary (fatal conditions and std::bad_alloc propagate unwrapped).
    if (is_fatal_condition(error)) {
      throw;
    }
    if (dynamic_cast<const std::bad_alloc *>(&error) != nullptr) {
      throw; // containment would allocate; reserved by construction
    }
    outcome.status = "failed";
    outcome.error_code = kHookFailedCode.data();
    outcome.summary = typeid(error).name();
    return {std::move(outcome), true, kHookFailedCode.data()};
  } catch (...) {
    outcome.status = "failed";
    outcome.error_code = kHookFailedCode.data();
    outcome.summary = "unknown-throwable";
    return {std::move(outcome), true, kHookFailedCode.data()};
  }
  const double elapsed = (clock_ ? clock_() : default_clock()) - start;
  if (elapsed > hook_timeout_s_) {
    // Cooperative deadline enforcement: the hook ran to completion and is
    // accounted as an isolated timeout failure.
    outcome.status = "timeout";
    outcome.error_code = kHookTimeoutCode.data();
    outcome.summary = "hook exceeded its time budget";
    return {std::move(outcome), true, kHookTimeoutCode.data()};
  }
  outcome.status = "invoked";
  return {std::move(outcome), false, {}};
}

void LifecycleCoordinator::rollback(const std::vector<HookTarget> &ordered,
                                    std::vector<HookOutcome> &outcomes) {
  std::map<std::string, const HookTarget *> by_name;
  for (const HookTarget &target : ordered) {
    by_name.emplace(target.name, &target);
  }
  for (auto it = started_.rbegin(); it != started_.rend(); ++it) {
    const auto found = by_name.find(*it);
    const std::function<void()> *stop = nullptr;
    if (found != by_name.end()) {
      const auto hook_entry =
          found->second->hooks.find(std::string(kLifecycleHookOnAppStop));
      if (hook_entry != found->second->hooks.end()) {
        stop = &hook_entry->second;
      }
    }
    if (stop == nullptr) {
      HookOutcome outcome;
      outcome.plugin = *it;
      outcome.hook = kLifecycleHookOnAppStop.data();
      outcome.status = "skipped";
      outcomes.push_back(std::move(outcome));
      continue;
    }
    try {
      PluginHookSite site = make_hook_site(*it, kLifecycleHookOnAppStop.data(),
                                           {}, ErrorScope::Application);
      std::function<void()> callback = *stop;
      invoke_plugin_hook(site, [&callback]() { callback(); });
      HookOutcome outcome;
      outcome.plugin = *it;
      outcome.hook = kLifecycleHookOnAppStop.data();
      outcome.status = "invoked";
      outcomes.push_back(std::move(outcome));
    } catch (const Error &) {
      HookOutcome outcome;
      outcome.plugin = *it;
      outcome.hook = kLifecycleHookOnAppStop.data();
      outcome.status = "failed";
      outcome.error_code = kHookFailedCode.data();
      outcomes.push_back(std::move(outcome));
    } catch (...) {
      HookOutcome outcome;
      outcome.plugin = *it;
      outcome.hook = kLifecycleHookOnAppStop.data();
      outcome.status = "failed";
      outcome.error_code = kHookFailedCode.data();
      outcomes.push_back(std::move(outcome));
    }
  }
  started_.clear();
}

std::vector<std::string> LifecycleCoordinator::started_plugins() const {
  return started_;
}

void LifecycleCoordinator::reset() noexcept { started_.clear(); }

} // namespace avui::plugins

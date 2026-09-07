// Plugin-boundary structured error adapters (AVUI-PLG-023/024; spec file 13
// §14.3.6, sanitization per spec file 14 §15.1.2).
//
// One common structured wrapping serves plugin exceptions at the plugin
// boundary: the exception type, the plugin and hook identity, a stable code,
// a bounded safe cause chain and context, a remediation hint, and the
// original classification. Ordinary failures are wrapped — never replaced —
// with plugin provenance attached (AVUI-PLG-024), so a failure inside
// third-party code stays attributable; fatal conditions are re-thrown
// unwrapped (AVUI-REL-006 native counterpart of the language-reserved
// immediate-propagation classes), after one contained structured diagnostic.
//
// The wrapped failure is one `avui::Error` value with the complete Schema 15.1
// field set (AVUI-PLG-023): stable `code` (`capability.plugin_error`, parity
// with the Python `PluginError` default), closed `category`/`scope`, bounded
// sanitized `context` naming the plugin, hook, origin, and original
// classification, the preserved cause chain, a truthful `retry_safe` flag,
// and the operator remediation. No arbitrary exception text is retained and
// no exception ever crosses the future C ABI boundary (AVUI-ABI-007/008).
//
// Parity contract with the Python plugin-boundary adapters (B03-P2):
// identical stable codes, identical classification tokens, identical
// sanitization pipeline order, identical closed bounds.
//
// Backend-neutral: no terminal I/O, no stdout/stderr, no ambient global
// state, no registry schema (registration-time rules are upstream of this
// module per spec file 13 §14.3.2/§14.3.4 and ADR-0006).
#pragma once

#include <cstddef>
#include <exception>
#include <functional>
#include <string>
#include <string_view>
#include <type_traits>
#include <utility>

#include <avui/core/error.hpp>

namespace avui::plugins {

// Closed original-classification tokens (carried in the wrapped error's
// `context.original.classification`; the original exception itself is never
// replaced, per AVUI-PLG-024).
inline constexpr std::string_view kClassificationAvuiError = "avui-error";
inline constexpr std::string_view kClassificationStdException = "std-exception";
inline constexpr std::string_view kClassificationUnknown = "unknown-throwable";

enum class PluginExceptionKind : std::uint8_t {
  AvuiError,        // an `avui::Error` thrown by plugin code
  StdException,     // any other std::exception-derived exception
  UnknownThrowable, // a non-standard throwable; no text is retained
};

const char *plugin_exception_kind_name(PluginExceptionKind kind) noexcept;
bool plugin_exception_kind_from_string(const std::string &text,
                                       PluginExceptionKind &out) noexcept;

// Stable codes. Ordinary wrapped plugin failures carry
// `capability.plugin_error` (Python `PluginError` parity); the contained
// diagnostic emitted before a fatal condition is re-thrown carries
// `runtime.fatal_condition` with `Application` scope (AVUI-REL-006).
inline constexpr std::string_view kPluginErrorCode = "capability.plugin_error";
inline constexpr std::string_view kFatalConditionCode =
    "runtime.fatal_condition";

inline constexpr std::string_view kPluginErrorRemediation =
    "Disable or correct the plugin package before retrying.";
inline constexpr std::string_view kFatalConditionRemediation =
    "Let the fatal condition propagate; the runtime restoration path owns it.";

// Closed bounds for the boundary identity fields (aligned with the
// registry-entry name grammar cap and the shared source/attribution bounds).
inline constexpr std::size_t kMaxPluginNameBytes = 512;
inline constexpr std::size_t kMaxHookNameBytes = 64;
inline constexpr std::size_t kMaxOriginBytes = 1024;

// Fatal classes each language realization reserves for immediate propagation
// (spec file 14 §15.1.1; C++ counterpart of Python's non-`Exception`
// `BaseException` set). Exceptions deriving this tag base bypass plugin
// wrapping: they are counted, one contained structured diagnostic is
// delivered to the injected sink, and the original exception is re-thrown
// unwrapped. `std::bad_alloc` is reserved by construction: wrapping it would
// allocate, so it also propagates untouched.
class FatalCondition : public std::exception {
public:
  FatalCondition() = default;
  const char *what() const noexcept override {
    return "avui fatal condition (immediate propagation)";
  }
};

// Dynamic fatal test for already-caught exceptions (a `FatalCondition`
// derived class caught as `std::exception` still classifies fatal).
bool is_fatal_condition(const std::exception &error) noexcept;

// One plugin-boundary invocation site. `scope` is the Table 15.1 containment
// scope of the boundary that wraps the failure (default `widget`, the
// nearest plugin containment per Table 15.1; a provider factory boundary
// passes `provider`, and so on).
struct PluginHookSite {
  std::string plugin;
  std::string hook;
  std::string origin; // optional origin provenance (package/path/URI)
  ErrorScope scope = ErrorScope::Widget;
};

// Validate and bound one invocation site: plugin and hook are required and
// non-empty, every field is sanitized single-line text within its closed
// bound. Throws `std::invalid_argument` with a bounded message that never
// echoes the hostile input (data-boundary failure per the B00 error-root
// contract).
PluginHookSite make_hook_site(std::string_view plugin, std::string_view hook,
                              std::string_view origin = {},
                              ErrorScope scope = ErrorScope::Widget);

// The six normative application-scoped hooks of Table 14.12 plus the two
// invocation forms that are not lifecycle hooks. Hook names are free-form
// bounded strings; these constants fix the canonical spellings.
inline constexpr std::string_view kHookOnRegister = "on_register";
inline constexpr std::string_view kHookOnValidate = "on_validate";
inline constexpr std::string_view kHookOnCompatCheck = "on_compat_check";
inline constexpr std::string_view kHookOnAppStart = "on_app_start";
inline constexpr std::string_view kHookOnReload = "on_reload";
inline constexpr std::string_view kHookOnAppStop = "on_app_stop";
inline constexpr std::string_view kHookFactory = "factory";
inline constexpr std::string_view kHookCallback = "callback";

// Deterministic structured wrapping of one already-caught plugin exception
// (the catch-and-delegate form for call sites that classify the exception
// themselves). `cause_type`/`cause_message` are the raw original texts; both
// pass through the shared sanitization pipeline before retention. When
// `original` is non-null (kind `AvuiError`) the original's code,
// trace ID, and existing cause chain are preserved in the wrapped error so
// the chain is extended — never replaced (AVUI-PLG-024).
avui::Error wrap_plugin_exception(const PluginHookSite &site,
                                  PluginExceptionKind kind,
                                  std::string_view cause_type,
                                  std::string_view cause_message,
                                  const avui::Error *original);

// Contained fatal-path diagnostic: one structured `runtime.fatal_condition`
// error delivered to the injected sink, then the active fatal condition is
// re-thrown unwrapped (AVUI-REL-006). A throwing sink is contained and never
// aborts fatal propagation. Called only from within a catch clause.
[[noreturn]] void propagate_fatal_condition(
    const PluginHookSite &site,
    const std::function<void(const avui::Error &)> &on_diagnostic);

// Invocation adapter: run `fn` at the plugin boundary and contain ordinary
// failures as the structured wrapped error; reserved fatal conditions and
// `std::bad_alloc` are re-thrown unwrapped after one contained diagnostic
// (delivered to `on_diagnostic` when supplied).
template <typename Fn>
decltype(auto) invoke_plugin_hook(
    const PluginHookSite &site, Fn &&fn,
    const std::function<void(const avui::Error &)> &on_diagnostic = nullptr) {
  using Return = decltype(std::forward<Fn>(fn)());
  try {
    if constexpr (std::is_void_v<Return>) {
      std::forward<Fn>(fn)();
    } else {
      return std::forward<Fn>(fn)();
    }
  } catch (const FatalCondition &) {
    propagate_fatal_condition(site, on_diagnostic);
  } catch (const std::bad_alloc &) {
    throw; // containment would allocate; reserved by construction
  } catch (const avui::Error &error) {
    throw wrap_plugin_exception(
        site, PluginExceptionKind::AvuiError, typeid(error).name(),
        error.summary().empty() ? std::string_view(error.what())
                                : std::string_view(error.summary()),
        &error);
  } catch (const std::exception &error) {
    if (is_fatal_condition(error)) {
      propagate_fatal_condition(site, on_diagnostic);
    }
    throw wrap_plugin_exception(site, PluginExceptionKind::StdException,
                                typeid(error).name(), error.what(), nullptr);
  } catch (...) {
    throw wrap_plugin_exception(site, PluginExceptionKind::UnknownThrowable,
                                "unknown-throwable", "", nullptr);
  }
}

} // namespace avui::plugins

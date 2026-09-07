// Plugin-boundary structured error adapters — implementation.
// See avui/plugins/plugin_boundary.hpp for the contract.
#include <avui/plugins/plugin_boundary.hpp>

#include <stdexcept>
#include <utility>

#include <avui/observability/fields.hpp>
#include <avui/text/sanitize.hpp>

namespace avui::plugins {

namespace {

using observability::sanitize_single_line;
using observability::truncate_utf8;

std::string bounded_cause_type(std::string_view raw) {
  std::string sanitized = text::sanitize(raw);
  if (sanitized.empty()) {
    return std::string(kClassificationUnknown);
  }
  return truncate_utf8(sanitized, Error::kMaxCauseTypeBytes);
}

std::string bounded_cause_message(std::string_view raw) {
  std::string sanitized = text::sanitize(raw);
  if (sanitized.empty()) {
    return {};
  }
  return truncate_utf8(sanitized, Error::kMaxCauseMessageBytes);
}

} // namespace

const char *plugin_exception_kind_name(PluginExceptionKind kind) noexcept {
  switch (kind) {
  case PluginExceptionKind::AvuiError:
    return kClassificationAvuiError.data();
  case PluginExceptionKind::StdException:
    return kClassificationStdException.data();
  case PluginExceptionKind::UnknownThrowable:
    return kClassificationUnknown.data();
  }
  return kClassificationUnknown.data();
}

bool plugin_exception_kind_from_string(const std::string &text,
                                       PluginExceptionKind &out) noexcept {
  if (text == kClassificationAvuiError) {
    out = PluginExceptionKind::AvuiError;
    return true;
  }
  if (text == kClassificationStdException) {
    out = PluginExceptionKind::StdException;
    return true;
  }
  if (text == kClassificationUnknown) {
    out = PluginExceptionKind::UnknownThrowable;
    return true;
  }
  return false;
}

bool is_fatal_condition(const std::exception &error) noexcept {
  return dynamic_cast<const FatalCondition *>(&error) != nullptr;
}

PluginHookSite make_hook_site(std::string_view plugin, std::string_view hook,
                              std::string_view origin, ErrorScope scope) {
  if (plugin.empty()) {
    throw std::invalid_argument(
        "plugin hook site: plugin identity must be non-empty");
  }
  if (hook.empty()) {
    throw std::invalid_argument(
        "plugin hook site: hook name must be non-empty");
  }
  // Registration-style inputs are exact identities: oversize is rejected
  // atomically, never silently clipped.
  if (plugin.size() > kMaxPluginNameBytes) {
    throw std::invalid_argument(
        "plugin hook site: plugin identity exceeds its closed bound");
  }
  if (hook.size() > kMaxHookNameBytes) {
    throw std::invalid_argument(
        "plugin hook site: hook name exceeds its closed bound");
  }
  if (origin.size() > kMaxOriginBytes) {
    throw std::invalid_argument(
        "plugin hook site: origin exceeds its closed bound");
  }
  PluginHookSite site;
  try {
    site.plugin = sanitize_single_line(plugin, kMaxPluginNameBytes,
                                       "plugin hook site plugin");
    site.hook =
        sanitize_single_line(hook, kMaxHookNameBytes, "plugin hook site hook");
    if (!origin.empty()) {
      site.origin = sanitize_single_line(origin, kMaxOriginBytes,
                                         "plugin hook site origin");
    }
  } catch (const std::invalid_argument &) {
    throw std::invalid_argument(
        "plugin hook site: identity text outside the closed grammar");
  }
  if (site.plugin.empty() || site.hook.empty()) {
    throw std::invalid_argument(
        "plugin hook site: identity text outside the closed grammar");
  }
  site.scope = scope;
  return site;
}

void propagate_fatal_condition(
    const PluginHookSite &site,
    const std::function<void(const avui::Error &)> &on_diagnostic) {
  Error::Options options;
  options.code = std::string(kFatalConditionCode);
  options.scope = ErrorScope::Application;
  options.remediation = std::string(kFatalConditionRemediation);
  options.context = {
      {"plugin", site.plugin},
      {"hook", site.hook},
      {"classification", std::string(kClassificationUnknown)},
  };
  if (!site.origin.empty()) {
    options.context["origin"] = site.origin;
  }
  Error diagnostic("plugin '" + site.plugin + "' hook '" + site.hook +
                       "' raised a fatal condition; propagating unwrapped",
                   options);
  if (on_diagnostic) {
    try {
      on_diagnostic(diagnostic);
    } catch (...) {
      // A failing diagnostic sink never aborts fatal propagation.
    }
  }
  throw; // re-throws the active fatal condition, unwrapped (AVUI-REL-006)
}

avui::Error wrap_plugin_exception(const PluginHookSite &site,
                                  PluginExceptionKind kind,
                                  std::string_view cause_type,
                                  std::string_view cause_message,
                                  const avui::Error *original) {
  Error::Options options;
  options.code = std::string(kPluginErrorCode);
  options.category = ErrorCategory::Capability;
  options.scope = site.scope;
  options.retry_safe = false;
  options.remediation = std::string(kPluginErrorRemediation);
  options.trace_id = original != nullptr ? original->trace_id() : "";

  nlohmann::json original_context = nlohmann::json::object();
  original_context["classification"] =
      std::string(plugin_exception_kind_name(kind));
  if (original != nullptr) {
    original_context["code"] = original->code();
    original_context["retrySafe"] = original->retry_safe();
  }
  options.context = nlohmann::json::object();
  options.context["plugin"] = site.plugin;
  options.context["hook"] = site.hook;
  if (!site.origin.empty()) {
    options.context["origin"] = site.origin;
  }
  options.context["original"] = std::move(original_context);

  // Preserve the original cause chain (extended, never replaced); the
  // closed chain depth keeps the most recent entries so the immediate
  // original is always retained.
  if (original != nullptr) {
    const std::vector<ErrorCause> &chain = original->causes();
    const std::size_t keep = Error::kMaxCauseDepth - 1;
    const std::size_t start = chain.size() > keep ? chain.size() - keep : 0;
    for (std::size_t index = start; index < chain.size(); ++index) {
      options.causes.push_back(chain[index]);
    }
  }
  ErrorCause immediate;
  immediate.type = bounded_cause_type(cause_type);
  immediate.message = bounded_cause_message(cause_message);
  options.causes.push_back(std::move(immediate));

  const std::string message =
      "plugin '" + site.plugin + "' hook '" + site.hook + "' failed";
  Error wrapped(message, options);
  return wrapped;
}

} // namespace avui::plugins

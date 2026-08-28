// Built-in widget registration — stable external names and config-aware
// factories for the baseline/core catalog and completed staged controls.
#pragma once

#include <map>
#include <string>
#include <vector>

#include <avui/widget/registry.hpp>

namespace avui::widgets {

// Canonical deterministic external-name list used by validation/inspection.
const std::vector<std::string>& builtin_widget_names();

// Self-contained registered config schemas keyed by the stable external type
// name. These are the actual WidgetRegistration documents, not a second
// validator-specific catalog (AVUI-WID-001/011/032).
const std::map<std::string, nlohmann::json>& builtin_widget_config_schemas();

// Registers the complete built-in set atomically with origin `core`, state
// version 1, and `avui.widget/<name>.config/v1` schema identifiers. A conflict
// is reported before any registration is added.
RegistrationResult register_builtin_widgets(WidgetRegistry& registry);
RegistrationResult register_builtin_widgets();

} // namespace avui::widgets

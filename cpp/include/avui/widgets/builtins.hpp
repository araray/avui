// Core widget registration — stable external names and config-aware factories
// for the eight baseline widgets plus the four core layout containers.
#pragma once

#include <string>
#include <vector>

#include <avui/widget/registry.hpp>

namespace avui::widgets {

// Canonical deterministic external-name list used by validation/inspection.
const std::vector<std::string>& builtin_widget_names();

// Registers the complete core set atomically with origin `core`, state
// version 1, and `avui.widget/<name>.config/v1` schema identifiers. A conflict
// is reported before any registration is added.
RegistrationResult register_builtin_widgets(WidgetRegistry& registry);
RegistrationResult register_builtin_widgets();

} // namespace avui::widgets

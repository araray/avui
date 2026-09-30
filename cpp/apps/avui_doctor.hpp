#pragma once

#include <filesystem>
#include <iosfwd>
#include <memory>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/secrets/provider.hpp>

namespace avui::cli {

// Read-only environment diagnosis for AVUI-CLI-007/011 and AVUI-OBS-006.
// Building a report never creates, repairs, or rewrites a path, never
// acquires a terminal, never imports a plugin, and never starts a provider.
//
// `registry_inspection` is an injected plugin-registry projection (the P3
// `PluginManager::inspection()` JSON or a `avui.registry-inspection/v1`
// document); `runtime_diagnostics` is an optional
// `avui.runtime.diagnostics/v1` snapshot whose provider health is projected
// (AVUI-OBS-009); `telemetry_snapshot` is an optional `avui.telemetry/v1`
// snapshot projected onto the bounded doctor telemetry summary
// (AVUI-OBS-017). All are data only: doctor performs no admission, no
// factory execution, and no reachability probe on them.
nlohmann::json build_doctor_report(
    const std::vector<std::filesystem::path> &plugin_paths,
    std::shared_ptr<secrets::SecretProvider> secret_provider = nullptr,
    const nlohmann::json &registry_inspection = nlohmann::json(),
    const nlohmann::json &runtime_diagnostics = nlohmann::json(),
    const nlohmann::json &telemetry_snapshot = nlohmann::json());

void write_doctor_report(std::ostream &stream, const nlohmann::json &report,
                         bool json_format);

} // namespace avui::cli

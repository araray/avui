#pragma once

#include <filesystem>
#include <iosfwd>
#include <memory>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/secrets/provider.hpp>

namespace avui::cli {

// Read-only environment diagnosis for AVUI-CLI-007/011. Building a report
// never creates, repairs, or rewrites a path and never acquires a terminal.
nlohmann::json build_doctor_report(
    const std::vector<std::filesystem::path> &plugin_paths,
    std::shared_ptr<secrets::SecretProvider> secret_provider = nullptr);

void write_doctor_report(std::ostream &stream, const nlohmann::json &report,
                         bool json_format);

} // namespace avui::cli

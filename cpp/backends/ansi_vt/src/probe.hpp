#pragma once

#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>

#include <avui/backend/ansi_vt/transport.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::backend::ansi_vt {

struct ProbeRun {
    ActiveProbeResults results;
    std::string preserved_input;
    bool end_of_input = false;
};

ProbeRun run_active_probes(TerminalTransport& terminal, const Clock& clock,
                           std::int64_t timeout_ms, bool probe_width,
                           bool probe_modes = false);

std::filesystem::path default_probe_cache_path();
std::optional<ActiveProbeResults>
load_probe_cache(const std::filesystem::path& path,
                 const std::string& terminal_key) noexcept;
void store_probe_cache(const std::filesystem::path& path,
                       const std::string& terminal_key,
                       const ActiveProbeResults& results) noexcept;

} // namespace avui::backend::ansi_vt

#include <avui/backend/ansi_vt.hpp>

#include "windows_legacy.hpp"
#include "windows_tiered.hpp"

#include <memory>
#include <utility>

namespace avui::backend::ansi_vt {
namespace {

LegacyWindowsConsoleBackend::Config
legacy_config(const AnsiVtBackend::Config& source) {
    LegacyWindowsConsoleBackend::Config target;
    target.backend_version = source.backend_version;
    target.environment = source.environment;
    target.color_level_override = source.color_level_override;
    target.normalizer = source.normalizer;
    target.input_chunk_bytes = source.input_chunk_bytes;
    target.max_pending_events = source.max_pending_events;
    target.max_transaction_bytes = source.max_transaction_bytes;
    target.max_title_bytes = source.max_title_bytes;
    target.fatal_after_recoverable_commits =
        source.fatal_after_recoverable_commits;
    return target;
}

} // namespace

std::unique_ptr<Backend>
make_native_windows_backend(AnsiVtBackend::Config config) {
    const LegacyWindowsConsoleBackend::Config fallback = legacy_config(config);
    return std::make_unique<TieredWindowsBackend>(
        [config] { return std::make_unique<AnsiVtBackend>(config); },
        [fallback] {
            return std::make_unique<LegacyWindowsConsoleBackend>(fallback);
        });
}

} // namespace avui::backend::ansi_vt

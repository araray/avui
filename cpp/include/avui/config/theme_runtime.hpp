// Pure-data theme loading and bounded live reload — AVUI-CFG-022 and
// AVUI-STY-007.
#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/source.hpp>
#include <avui/runtime/executor.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/predicate.hpp>

namespace avui::config {

struct ThemeLoadOptions {
    SourceLimits source_limits;
    // The CLI --ascii override survives later hot reloads by rewriting the
    // requested glyph set before every compilation.
    bool force_ascii = false;
};

struct ThemeLoadResult {
    std::optional<style::CompiledTheme> theme;
    std::vector<Diagnostic> diagnostics;
    std::uint64_t source_fingerprint = 0;
    bool environment_error = false;

    bool has_errors() const noexcept;
    bool ok() const noexcept { return theme.has_value() && !has_errors(); }
};

// Compile an already parsed theme document. The value must carry the exact
// avui.theme/v1 schema identifier. Structural exceptions and semantic style
// diagnostics are returned as values; none escape this boundary.
ThemeLoadResult compile_theme_document(
    const nlohmann::json& value, std::string source_name,
    const tags::TypeRegistry& types, ThemeLoadOptions options = {});

// Safe YAML/JSON file load followed by compile_theme_document().
ThemeLoadResult load_theme_file(const std::filesystem::path& path,
                                const tags::TypeRegistry& types,
                                ThemeLoadOptions options = {});

// Polling watcher for one theme/style document. File reads, parsing, and
// compilation run on a bounded ThreadExecutor. Only the resulting immutable
// CompiledTheme and diagnostics cross back through Lane::Internal. The
// watcher never loads or applies an application/config document.
class ThemeFileWatcher {
  public:
    struct Config {
        std::filesystem::path path;
        std::int64_t poll_interval_ms = 250;
        ThemeLoadOptions load;
        // Null creates a private one-thread bounded executor. An injected
        // executor is retained by shared ownership for the watcher's life.
        std::shared_ptr<ThreadExecutor> executor;
        std::function<void(style::CompiledTheme)> apply;
        std::function<void(Diagnostic)> diagnostic;
    };

    struct Counters {
        std::uint64_t checks_submitted = 0;
        std::uint64_t checks_skipped = 0;
        std::uint64_t unchanged = 0;
        std::uint64_t reloads_applied = 0;
        std::uint64_t reload_failures = 0;
        std::uint64_t completion_rejections = 0;
    };

    ThemeFileWatcher(Scheduler& scheduler, Queue& queue,
                     tags::TypeRegistry types, Config config);
    ~ThemeFileWatcher();

    ThemeFileWatcher(const ThemeFileWatcher&) = delete;
    ThemeFileWatcher& operator=(const ThemeFileWatcher&) = delete;

    // The fingerprint comes from the initial successful load, preventing an
    // unnecessary epoch bump on the first poll. start() is idempotent while
    // running; stop() is terminal and idempotent. poll_now() coalesces while
    // a check is already in flight.
    void start(std::uint64_t initial_fingerprint);
    void stop() noexcept;
    void poll_now();

    bool running() const noexcept;
    Counters counters() const noexcept;

  private:
    struct State;
    static void submit_check(const std::shared_ptr<State>& state);

    Scheduler& scheduler_;
    std::shared_ptr<ThreadExecutor> executor_;
    std::shared_ptr<State> state_;
    Scheduler::TimerId timer_ = 0;
};

} // namespace avui::config

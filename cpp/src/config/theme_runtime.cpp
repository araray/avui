// Pure-data theme loading and bounded live reload — AVUI-CFG-022 and
// AVUI-STY-007.
#include <avui/config/theme_runtime.hpp>

#include <algorithm>
#include <mutex>
#include <stdexcept>
#include <utility>

namespace avui::config {
namespace {

constexpr std::string_view kThemeStructureCode = "AVC-THEME-STRUCTURE";
constexpr std::string_view kThemeReloadExecutorCode =
    "AVC-THEME-RELOAD-EXECUTOR";
constexpr std::string_view kThemeReloadQueueCode = "AVC-THEME-RELOAD-QUEUE";

Diagnostic theme_diagnostic(std::string code, std::string message,
                            const std::string& source_name,
                            DiagnosticSeverity severity =
                                DiagnosticSeverity::Error,
                            std::optional<std::string> suggestion =
                                std::nullopt) {
    return Diagnostic{std::move(code), severity, std::move(message),
                      SourceLocation{source_name, 1, 1}, "",
                      std::move(suggestion), {}};
}

void deliver_diagnostic(const std::function<void(Diagnostic)>& sink,
                        Diagnostic diagnostic) noexcept {
    if (!sink) {
        return;
    }
    try {
        sink(std::move(diagnostic));
    } catch (...) {
        // Diagnostics are the containment boundary for a rejected reload.
        // A hostile observer cannot turn a validation failure into an
        // application failure (AVUI-CFG-022).
    }
}

std::uint64_t value_fingerprint(const nlohmann::json& value) {
    const std::string bytes = value.dump();
    std::uint64_t hash = UINT64_C(14695981039346656037);
    for (const unsigned char byte : bytes) {
        hash ^= byte;
        hash *= UINT64_C(1099511628211);
    }
    return hash;
}

ThemeLoadResult compile_value(const nlohmann::json& value,
                              const std::string& source_name,
                              const tags::TypeRegistry& types,
                              ThemeLoadOptions options) {
    ThemeLoadResult out;
    try {
        out.source_fingerprint = value_fingerprint(value);
        style::Theme authoring = style::Theme::from_json(value);
        if (options.force_ascii) {
            authoring.requested_glyph_set = style::GlyphSetKind::Ascii;
        }

        style::ThemeCompileResult compiled =
            style::compile_theme(authoring, &types);
        for (const style::Diagnostic& item : compiled.diagnostics) {
            const DiagnosticSeverity severity =
                item.severity == style::DiagSeverity::Error
                    ? DiagnosticSeverity::Error
                    : DiagnosticSeverity::Warning;
            std::string message = item.message;
            if (!item.context.empty()) {
                message += " (" + item.context + ")";
            }
            out.diagnostics.push_back(theme_diagnostic(
                item.code, std::move(message), source_name, severity,
                item.hint.empty()
                    ? std::nullopt
                    : std::optional<std::string>(item.hint)));
        }
        if (compiled.ok()) {
            out.theme = std::move(*compiled.theme);
        }
    } catch (const std::exception& error) {
        out.diagnostics.push_back(theme_diagnostic(
            std::string(kThemeStructureCode), error.what(), source_name));
    }
    return out;
}

} // namespace

bool ThemeLoadResult::has_errors() const noexcept {
    return std::any_of(diagnostics.begin(), diagnostics.end(),
                       [](const Diagnostic& diagnostic) {
                           return diagnostic.severity ==
                                  DiagnosticSeverity::Error;
                       });
}

ThemeLoadResult compile_theme_document(const nlohmann::json& value,
                                       std::string source_name,
                                       const tags::TypeRegistry& types,
                                       ThemeLoadOptions options) {
    return compile_value(value, source_name, types, std::move(options));
}

ThemeLoadResult load_theme_file(const std::filesystem::path& path,
                                const tags::TypeRegistry& types,
                                ThemeLoadOptions options) {
    const std::string source_name = path.string();
    SourceResult source =
        load_data_source(source_name, options.source_limits);

    ThemeLoadResult out;
    out.source_fingerprint = source.source_fingerprint;
    out.environment_error = source.environment_error;
    out.diagnostics = std::move(source.diagnostics);
    if (!source.ok()) {
        return out;
    }

    ThemeLoadResult compiled = compile_value(
        source.document->value, source_name, types, std::move(options));
    compiled.source_fingerprint = source.source_fingerprint;
    compiled.environment_error = source.environment_error;
    compiled.diagnostics.insert(compiled.diagnostics.begin(),
                                std::make_move_iterator(out.diagnostics.begin()),
                                std::make_move_iterator(out.diagnostics.end()));
    return compiled;
}

struct ThemeFileWatcher::State {
    mutable std::mutex mutex;
    Queue* queue = nullptr;
    ThreadExecutor* executor = nullptr;
    tags::TypeRegistry types;
    Config config;
    Counters counters;
    std::uint64_t last_fingerprint = 0;
    bool active = false;
    bool ever_started = false;
    bool in_flight = false;
    bool rescan_requested = false;
    bool completion_rejected = false;
    bool executor_rejection_reported = false;
};

ThemeFileWatcher::ThemeFileWatcher(Scheduler& scheduler, Queue& queue,
                                   tags::TypeRegistry types, Config config)
    : scheduler_(scheduler),
      executor_(config.executor != nullptr
                    ? config.executor
                    : std::make_shared<ThreadExecutor>(1, 1)),
      state_(std::make_shared<State>()) {
    if (config.path.empty()) {
        throw std::invalid_argument(
            "avui::config::ThemeFileWatcher: path must not be empty");
    }
    if (config.poll_interval_ms <= 0) {
        throw std::invalid_argument(
            "avui::config::ThemeFileWatcher: poll interval must be positive");
    }
    if (!config.apply) {
        throw std::invalid_argument(
            "avui::config::ThemeFileWatcher: apply callback is required");
    }
    state_->queue = &queue;
    state_->executor = executor_.get();
    state_->types = std::move(types);
    // State is captured by executor tasks. Keeping the executor's shared_ptr
    // inside State would form executor -> task -> State -> executor while a
    // check is queued. The watcher alone owns the lifetime handle.
    config.executor.reset();
    state_->config = std::move(config);
}

ThemeFileWatcher::~ThemeFileWatcher() { stop(); }

void ThemeFileWatcher::start(std::uint64_t initial_fingerprint) {
    {
        std::lock_guard<std::mutex> lock(state_->mutex);
        if (state_->active) {
            return;
        }
        if (state_->ever_started) {
            throw std::logic_error(
                "avui::config::ThemeFileWatcher: cannot restart after stop");
        }
        state_->active = true;
        state_->ever_started = true;
        state_->last_fingerprint = initial_fingerprint;
        state_->rescan_requested = false;
    }
    std::weak_ptr<State> weak = state_;
    timer_ = scheduler_.call_every(
        state_->config.poll_interval_ms, [weak = std::move(weak)] {
            if (const std::shared_ptr<State> state = weak.lock()) {
                submit_check(state);
            }
        });
}

void ThemeFileWatcher::stop() noexcept {
    if (timer_ != 0) {
        (void)scheduler_.cancel(timer_);
        timer_ = 0;
    }
    std::lock_guard<std::mutex> lock(state_->mutex);
    state_->active = false;
    state_->rescan_requested = false;
    state_->config.apply = {};
    state_->config.diagnostic = {};
}

void ThemeFileWatcher::poll_now() { submit_check(state_); }

bool ThemeFileWatcher::running() const noexcept {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return state_->active;
}

ThemeFileWatcher::Counters ThemeFileWatcher::counters() const noexcept {
    std::lock_guard<std::mutex> lock(state_->mutex);
    return state_->counters;
}

void ThemeFileWatcher::submit_check(const std::shared_ptr<State>& state) {
    ThreadExecutor* executor = nullptr;
    std::function<void(Diagnostic)> diagnostic;
    std::optional<Diagnostic> delayed_diagnostic;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        if (!state->active) {
            return;
        }
        diagnostic = state->config.diagnostic;
        if (state->completion_rejected) {
            state->completion_rejected = false;
            delayed_diagnostic = theme_diagnostic(
                std::string(kThemeReloadQueueCode),
                "theme reload completion was rejected by the runtime queue; "
                "the active theme was preserved and the watcher will retry",
                state->config.path.string());
        }
        if (state->in_flight) {
            state->rescan_requested = true;
            return;
        }
        state->in_flight = true;
        executor = state->executor;
    }
    if (delayed_diagnostic.has_value() && diagnostic) {
        deliver_diagnostic(diagnostic, std::move(*delayed_diagnostic));
    }

    const bool accepted = executor->try_submit([state] {
        std::filesystem::path path;
        ThemeLoadOptions options;
        tags::TypeRegistry types;
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            if (!state->active) {
                state->in_flight = false;
                return;
            }
            path = state->config.path;
            options = state->config.load;
            types = state->types;
        }

        ThemeLoadResult result = load_theme_file(path, types, options);
        Queue* queue = nullptr;
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            if (!state->active) {
                state->in_flight = false;
                return;
            }
            queue = state->queue;
        }

        Message completion;
        completion.lane = Lane::Internal;
        completion.coalesce_key = "theme-reload:" + path.string();
        completion.replace_on_coalesce = true;
        completion.fn = [state, result = std::move(result)]() mutable {
            std::function<void(style::CompiledTheme)> apply;
            std::function<void(Diagnostic)> diagnostic;
            bool changed = false;
            bool rescan = false;
            {
                std::lock_guard<std::mutex> lock(state->mutex);
                state->in_flight = false;
                if (!state->active) {
                    return;
                }
                rescan = state->rescan_requested;
                state->rescan_requested = false;
                changed = result.source_fingerprint !=
                          state->last_fingerprint;
                if (changed) {
                    state->last_fingerprint = result.source_fingerprint;
                    if (result.ok()) {
                        ++state->counters.reloads_applied;
                    } else {
                        ++state->counters.reload_failures;
                    }
                } else {
                    ++state->counters.unchanged;
                }
                apply = state->config.apply;
                diagnostic = state->config.diagnostic;
            }

            if (changed) {
                for (Diagnostic& item : result.diagnostics) {
                    deliver_diagnostic(diagnostic, std::move(item));
                }
                if (result.ok() && apply) {
                    apply(std::move(*result.theme));
                }
            }
            if (rescan) {
                submit_check(state);
            }
        };
        if (queue->post(std::move(completion)) == PostResult::Rejected) {
            std::lock_guard<std::mutex> lock(state->mutex);
            state->in_flight = false;
            if (state->active) {
                ++state->counters.completion_rejections;
                state->completion_rejected = true;
            }
        }
    });

    std::function<void(Diagnostic)> rejected_diagnostic;
    bool report_rejection = false;
    {
        std::lock_guard<std::mutex> lock(state->mutex);
        if (accepted) {
            ++state->counters.checks_submitted;
            state->executor_rejection_reported = false;
        } else {
            state->in_flight = false;
            ++state->counters.checks_skipped;
            if (state->active && !state->executor_rejection_reported) {
                state->executor_rejection_reported = true;
                report_rejection = true;
                rejected_diagnostic = state->config.diagnostic;
            }
        }
    }
    if (report_rejection && rejected_diagnostic) {
        deliver_diagnostic(rejected_diagnostic, theme_diagnostic(
            std::string(kThemeReloadExecutorCode),
            "theme reload check was skipped because the bounded executor "
            "could not accept work; the active theme was preserved",
            state->config.path.string()));
    }
}

} // namespace avui::config

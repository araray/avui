// Production terminal Backend for POSIX plus the preferred Windows Console
// VT tier and semantic legacy Console fallback (Table 5.2, AVUI-BCK-009).
// Terminal dependencies live in the separate avui_backend_ansi_vt target;
// consumers see only backend-neutral AVUI records and transport test seams.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include <avui/backend/ansi_vt/transport.hpp>
#include <avui/backend/backend.hpp>
#include <avui/input/normalizer.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::backend::ansi_vt {

// Side-effect-free environment inspection for `avui doctor`: this observes
// handles, dimensions, terminfo/platform data, and current console modes but
// never acquires a terminal or changes any mode (AVUI-CLI-011).
struct BackendAvailability {
    std::string name;
    bool compiled = true;
    bool usable = false;
    std::string detail;
};

struct NativeTerminalInspection {
    bool input_is_terminal = false;
    bool output_is_terminal = false;
    bool interactive = false;
    Size size{80, 24};
    CapabilityProfile capabilities;
    std::vector<BackendAvailability> backends;
    std::string detail;
};

NativeTerminalInspection inspect_native_terminal_environment();

class AnsiVtBackend final : public Backend {
public:
    struct Config {
        std::string backend_version = "1.0";
        std::optional<EnvHints> environment;
        std::optional<ColorLevel> color_level_override;
        // Typed probe/cache evidence supplied by an embedding host or by the
        // backend's bounded probe/cache layer.
        ActiveProbeResults probe_results;
        bool enable_active_probes = false;
        bool enable_probe_cache = true;
        std::optional<std::filesystem::path> probe_cache_path;
        std::int64_t probe_timeout_ms = CapabilityProfile::kProbeTimeoutMs;
        input::NormalizerConfig normalizer;
        std::size_t input_chunk_bytes = 4096;
        std::size_t max_pending_events = 4096;
        std::size_t max_transaction_bytes = std::size_t{8} << 20; // 8 MiB
        std::size_t max_hyperlink_bytes = 2048;
        std::size_t max_title_bytes = 1024;
        std::size_t fatal_after_recoverable_commits = 3;
    };

    AnsiVtBackend();
    explicit AnsiVtBackend(Config config);
    // Injected transport/clock/sequence domain for deterministic conformance
    // tests and embedded hosts. All referenced objects must outlive backend.
    AnsiVtBackend(std::unique_ptr<TerminalTransport> transport,
                  const Clock& clock,
                  std::function<std::uint64_t()> seq_source,
                  Config config);
    ~AnsiVtBackend() override;

    AnsiVtBackend(const AnsiVtBackend&) = delete;
    AnsiVtBackend& operator=(const AnsiVtBackend&) = delete;

    const CapabilityProfile& initialize() override;
    void shutdown() override;
    Size size() const override { return profile_.size; }
    std::optional<Event> poll_event() override;
    std::size_t pending_events() const override { return input_events_.size(); }
    bool wait_for_event(std::int64_t timeout_ms) override;
    bool take_shutdown_request() override;
    void begin_transaction() override;
    void write_run(Point at, const Style& style,
                   const std::vector<Cell>& cells) override;
    void clear_region(Rect rect, const Style& style) override;
    void set_cursor(const Cursor& cursor) override;
    void hide_cursor() override;
    bool commit() override;
    void set_title(const std::string& title) override;
    InputModes set_input_modes(const InputModes& requested) override;
    const CapabilityProfile& capabilities() const override { return profile_; }

    bool initialized() const noexcept { return initialized_; }
    bool shutdown_called() const noexcept { return shutdown_; }
    const InputModes& input_modes() const noexcept { return input_modes_; }
    std::uint64_t commits_attempted() const noexcept {
        return commits_attempted_;
    }
    std::uint64_t commits_succeeded() const noexcept {
        return commits_succeeded_;
    }
    std::uint64_t titles_dropped() const noexcept { return titles_dropped_; }
    std::uint64_t hyperlinks_dropped() const noexcept {
        return hyperlinks_dropped_;
    }
    std::uint64_t input_events_dropped() const noexcept {
        return input_events_dropped_;
    }
    std::uint64_t input_bytes_dropped() const noexcept {
        return terminal_ ? terminal_->input_bytes_dropped() : 0;
    }
    std::uint64_t cleanup_errors() const noexcept { return cleanup_errors_; }

private:
    void validate_config() const;
    void require_initialized(const char* operation) const;
    void require_transaction(const char* operation) const;
    void append_output(std::string_view bytes);
    void append_move(Point at);
    void append_style(const Style& style);
    void append_cursor();
    void append_title();
    void enqueue(std::vector<Event> events);
    void enqueue_priority(Event event);
    void pump_input();
    void note_recoverable_commit_failure();
    void best_effort_startup_rollback() noexcept;
    std::optional<std::string> safe_hyperlink(const Cell& cell);
    std::string safe_title(const std::string& title) const;

    Config config_;
    std::unique_ptr<TerminalTransport> terminal_;
    SystemClock owned_clock_;
    const Clock* clock_ = nullptr;
    std::uint64_t local_seq_ = 0;
    EventEmitter emitter_;
    input::InputNormalizer normalizer_;
    CapabilityProfile profile_;

    bool initialized_ = false;
    bool shutdown_ = false;
    bool in_transaction_ = false;
    bool transaction_overflow_ = false;
    std::string transaction_;
    std::optional<Cursor> staged_cursor_;
    std::optional<std::string> requested_title_;
    bool title_dirty_ = false;
    InputModes input_modes_;

    std::deque<Event> input_events_;
    std::optional<std::int64_t> resize_deadline_ms_;
    bool end_of_input_seen_ = false;
    bool shutdown_requested_ = false;

    std::size_t consecutive_commit_failures_ = 0;
    std::uint64_t commits_attempted_ = 0;
    std::uint64_t commits_succeeded_ = 0;
    std::uint64_t titles_dropped_ = 0;
    std::uint64_t hyperlinks_dropped_ = 0;
    std::uint64_t input_events_dropped_ = 0;
    std::uint64_t cleanup_errors_ = 0;
};

// Production terminal backend for the current platform. POSIX selects the
// direct ANSI/VT backend. Windows selects VT first and falls back only when
// the Console explicitly rejects VT modes (AVUI-BCK-009).
std::unique_ptr<Backend> make_native_terminal_backend();
std::unique_ptr<Backend>
make_native_terminal_backend(AnsiVtBackend::Config config);

} // namespace avui::backend::ansi_vt

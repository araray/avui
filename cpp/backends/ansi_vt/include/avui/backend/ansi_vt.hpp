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

// Kitty enhancement push bits (AVUI-BCK-016). The default requests
// disambiguate | report-all-keys | associated text; the mask bounds the
// policy's `flags` field.
inline constexpr int kKittyFlagDisambiguate = 1;
inline constexpr int kKittyFlagReportAllKeys = 8;
inline constexpr int kKittyFlagAssociatedText = 16;
inline constexpr int kKittyFlagMask = 31;

// Config-scoped kitty progressive-enhancement depth (AVUI-BCK-016).
// `flags` is the kitty push bitmask: the default requests disambiguate |
// report-all | associated text. A downgrade to `flags = 1` keeps
// disambiguation only; `flags = 0` selects LEGACY — no push is ever
// written. Flags beyond 1 stay gated on the probe-affirmed
// KeyboardProtocol::Kitty profile.
struct KeyboardEnhancementPolicy {
    int flags = kKittyFlagDisambiguate | kKittyFlagReportAllKeys |
               kKittyFlagAssociatedText;
    // False drops flag 16 from the push only; the CSI u decoder then
    // ignores associated-text parameters.
    bool allow_associated_text = true;

    // The flags actually pushed; flag 16 drops when text is disallowed.
    int push_flags() const noexcept {
        int pushed = flags;
        if (!allow_associated_text) {
            pushed &= ~kKittyFlagAssociatedText;
        }
        return pushed;
    }
    // False selects the LEGACY downgrade: enhancement never negotiates on.
    bool enabled() const noexcept { return push_flags() != 0; }
};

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
        // BCK-016: probe-gated kitty push depth; see KeyboardEnhancementPolicy.
        KeyboardEnhancementPolicy keyboard_enhancement_policy;
        // PORT-012: the SIGTSTP/SIGCONT restoration pair is installed only
        // while this is true. Embedding hosts that own suspension
        // themselves (RuntimeSession::suspend_for) and no-side-effect
        // profiles must turn it off; the handlers then stay inert. Windows
        // has no job control: the Windows transport ignores the flag.
        bool allow_terminal_signals = true;
        // BCK-020 (D19.6): "off" (the default) never advertises or emits
        // the OSC52 clipboard producer; "bounded" opts in and stays gated by
        // probe affirmation. max_clipboard_bytes bounds the base64 payload
        // source bytes; truncation counts one drop.
        std::string clipboard_write = "off";
        std::size_t max_clipboard_bytes = std::size_t{128} * 1024;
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
    bool write_clipboard(std::string_view text) override;
    InputModes set_input_modes(const InputModes& requested) override;
    const CapabilityProfile& capabilities() const override { return profile_; }

    // Trailing-space policy for plain_text() (AVUI-BCK-004), mirroring
    // HeadlessBackend::TrailingSpacePolicy: TRIM strips each row's
    // trailing spaces, PRESERVE keeps them.
    enum class TrailingSpacePolicy : std::uint8_t { Trim, Preserve };

    // The last successfully flushed frame as SGR-stripped plain text:
    // one line per row, '\n'-joined with no trailing newline,
    // continuation cells of wide graphemes skipped. The mirror advances
    // only on a successful commit; a failed or overflowing transaction
    // leaves the previous frame, and a resize resettles the mirror to
    // blanks until the next full frame.
    std::string plain_text(
        TrailingSpacePolicy policy = TrailingSpacePolicy::Trim) const;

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
    std::uint64_t clipboard_dropped() const noexcept {
        return clipboard_dropped_;
    }
    std::uint64_t input_events_dropped() const noexcept {
        return input_events_dropped_;
    }
    std::uint64_t input_bytes_dropped() const noexcept {
        return terminal_ ? terminal_->input_bytes_dropped() : 0;
    }
    std::uint64_t cleanup_errors() const noexcept { return cleanup_errors_; }
    // Backend-local cache invalidation (AVUI-PORT-012): true after a
    // signal-posed continue; the render pipeline takes the request and
    // repaints fully.
    bool full_damage_requested() const noexcept override {
        return full_damage_requested_;
    }
    bool take_full_damage_request() override {
        const bool requested = full_damage_requested_;
        full_damage_requested_ = false;
        return requested;
    }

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
    // PORT-012: re-enter negotiated input modes after a signal-posed
    // continue and request one full repaint.
    void resume_after_terminal_suspension();
    void note_recoverable_commit_failure();
    void best_effort_startup_rollback() noexcept;
    std::optional<std::string> safe_hyperlink(const Cell& cell);
    std::string safe_title(const std::string& title) const;
    // Validate the run-level OSC 8 id; an unusable id drops alone
    // (AVUI-REN-002): the URI itself stays live, only the terminal-side
    // deduplication id is lost, and one drop is counted.
    std::optional<std::string> safe_link_id(const Style& style);

    // Plain-text frame mirror (AVUI-BCK-004 parity with the headless
    // backend): graphemes of the last successfully flushed frame. Ops
    // accumulate per transaction and replay only on a successful commit,
    // so a failed or overflowing transaction never advances the mirror.
    struct FramePlacement {
        std::int32_t column = 0;
        std::string grapheme;
        std::uint8_t width = 1;
    };
    struct FrameOp {
        enum class Kind : std::uint8_t { Paint, Blank };
        Kind kind = Kind::Paint;
        std::int32_t row = 0;                    // Paint
        std::vector<FramePlacement> placements;   // Paint
        Rect blank{0, 0, 0, 0};                  // Blank, clipped at record
    };
    static std::vector<std::vector<std::string>>
    blank_frame_grid(Size size);
    void apply_frame_ops();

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
    // PORT-012: one full-repaint request consumed by the render pipeline.
    bool full_damage_requested_ = false;

    std::size_t consecutive_commit_failures_ = 0;
    std::uint64_t commits_attempted_ = 0;
    std::uint64_t commits_succeeded_ = 0;
    std::uint64_t titles_dropped_ = 0;
    std::uint64_t hyperlinks_dropped_ = 0;
    std::uint64_t clipboard_dropped_ = 0;
    std::uint64_t input_events_dropped_ = 0;
    std::uint64_t cleanup_errors_ = 0;

    // The plain-text mirror state: an empty grid before initialize(), a
    // blank grid at the real size after it and at every resize settle,
    // and the pending per-transaction ops (cleared at begin/shutdown and
    // replayed only on a successful commit).
    std::vector<std::vector<std::string>> frame_grid_;
    std::vector<FrameOp> frame_ops_;
};

// Production terminal backend for the current platform. POSIX selects the
// direct ANSI/VT backend. Windows selects VT first and falls back only when
// the Console explicitly rejects VT modes (AVUI-BCK-009).
std::unique_ptr<Backend> make_native_terminal_backend();
std::unique_ptr<Backend>
make_native_terminal_backend(AnsiVtBackend::Config config);

} // namespace avui::backend::ansi_vt

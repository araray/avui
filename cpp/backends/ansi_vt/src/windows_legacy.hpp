// Platform-neutral semantic backend for the AVUI-BCK-009 legacy Windows
// Console tier. Win32 handles, CHAR_INFO, and raw console constants stay in
// the native transport; deterministic tests inject this bounded seam.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/backend/ansi_vt/transport.hpp>
#include <avui/backend/backend.hpp>
#include <avui/input/normalizer.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::backend::ansi_vt {

struct LegacyConsoleCell {
    char16_t glyph = u' ';
    std::uint8_t foreground = 7;
    std::uint8_t background = 0;
};

inline bool operator==(const LegacyConsoleCell& left,
                       const LegacyConsoleCell& right) {
    return left.glyph == right.glyph && left.foreground == right.foreground &&
           left.background == right.background;
}

class LegacyConsoleTransport {
public:
    virtual ~LegacyConsoleTransport() = default;

    virtual void acquire() = 0;
    virtual void restore_input() noexcept = 0;
    virtual void release() noexcept = 0;
    virtual bool acquired() const noexcept = 0;

    virtual Size query_size() const = 0;
    virtual std::uint8_t default_foreground() const noexcept = 0;
    virtual std::uint8_t default_background() const noexcept = 0;

    virtual ReadResult read(std::size_t max_bytes) = 0;
    virtual bool wait_for_activity(std::int64_t timeout_ms) = 0;
    virtual bool consume_resize_notification() = 0;
    virtual TerminalControl consume_control_notification() {
        return TerminalControl::None;
    }
    virtual void input_modes_changed(bool focus_events, MouseMode mouse) = 0;
    virtual std::uint64_t input_bytes_dropped() const noexcept = 0;

    // One logical full-frame flush. A false result is recoverable and leaves
    // the backend's committed shadow unchanged. The native adapter may need
    // separate Win32 calls for cells, cursor, and title, but owns them as one
    // transaction and throws on partial/fatal terminal loss.
    virtual bool write_frame(Size size,
                             const std::vector<LegacyConsoleCell>& cells,
                             const std::optional<Cursor>& cursor,
                             const std::optional<std::string>& title) = 0;
};

class LegacyWindowsConsoleBackend final : public Backend {
public:
    struct Config {
        std::string backend_version = "1.0";
        std::optional<EnvHints> environment;
        std::optional<ColorLevel> color_level_override;
        input::NormalizerConfig normalizer;
        std::size_t input_chunk_bytes = 4096;
        std::size_t max_pending_events = 4096;
        std::size_t max_transaction_bytes = std::size_t{8} << 20;
        std::size_t max_title_bytes = 1024;
        std::size_t fatal_after_recoverable_commits = 3;
    };

#ifdef _WIN32
    explicit LegacyWindowsConsoleBackend(Config config);
#endif
    LegacyWindowsConsoleBackend(
        std::unique_ptr<LegacyConsoleTransport> transport, const Clock& clock,
        std::function<std::uint64_t()> seq_source, Config config);
    ~LegacyWindowsConsoleBackend() override;

    LegacyWindowsConsoleBackend(const LegacyWindowsConsoleBackend&) = delete;
    LegacyWindowsConsoleBackend&
    operator=(const LegacyWindowsConsoleBackend&) = delete;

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
    std::uint64_t glyphs_replaced() const noexcept { return glyphs_replaced_; }
    std::uint64_t input_events_dropped() const noexcept {
        return input_events_dropped_;
    }
    std::uint64_t input_bytes_dropped() const noexcept {
        return transport_ ? transport_->input_bytes_dropped() : 0;
    }

private:
    void validate_config() const;
    void require_initialized(const char* operation) const;
    void require_transaction(const char* operation) const;
    void reset_buffers(Size size);
    LegacyConsoleCell make_cell(std::string_view grapheme, const Style& style);
    LegacyConsoleCell make_blank(const Style& style);
    void enqueue(std::vector<Event> events);
    void enqueue_priority(Event event);
    void pump_input();
    void note_recoverable_commit_failure();
    std::string safe_title(const std::string& title) const;

    Config config_;
    std::unique_ptr<LegacyConsoleTransport> transport_;
    SystemClock owned_clock_;
    const Clock* clock_ = nullptr;
    std::uint64_t local_seq_ = 0;
    EventEmitter emitter_;
    input::InputNormalizer normalizer_;
    CapabilityProfile profile_;

    std::uint8_t default_foreground_ = 7;
    std::uint8_t default_background_ = 0;
    std::vector<LegacyConsoleCell> committed_;
    std::vector<LegacyConsoleCell> staged_;
    std::optional<Cursor> staged_cursor_;
    std::optional<std::string> requested_title_;
    bool title_dirty_ = false;
    InputModes input_modes_;

    std::deque<Event> input_events_;
    std::optional<std::int64_t> resize_deadline_ms_;
    bool end_of_input_seen_ = false;
    bool shutdown_requested_ = false;

    bool initialized_ = false;
    bool shutdown_ = false;
    bool in_transaction_ = false;
    std::size_t consecutive_commit_failures_ = 0;
    std::uint64_t commits_attempted_ = 0;
    std::uint64_t commits_succeeded_ = 0;
    std::uint64_t titles_dropped_ = 0;
    std::uint64_t hyperlinks_dropped_ = 0;
    std::uint64_t glyphs_replaced_ = 0;
    std::uint64_t input_events_dropped_ = 0;
};

#ifdef _WIN32
std::unique_ptr<LegacyConsoleTransport> make_native_legacy_console_transport();
#endif

} // namespace avui::backend::ansi_vt

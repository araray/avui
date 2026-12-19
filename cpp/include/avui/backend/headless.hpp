// AVUI headless backend (Table 5.2, AVUI-BCK-008) — the deterministic
// core-1.0 backend that is the backbone of all golden testing. Fixed
// configurable size, committed frames recorded as DisplayLists, a scripted
// normalized-input queue, and failure-injection hooks (P-8 testability).
// Virtual-time friendly: it owns no clock; tests drive time through the
// Application's VirtualClock (§4.4.4) and stamp scripted events via
// EventEmitter.
//
// Performs no terminal I/O by construction (it IS the in-memory backend).
#pragma once

#include <cstdint>
#include <deque>
#include <optional>
#include <string>
#include <vector>

#include <avui/backend/backend.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/diff.hpp>

namespace avui::backend {

class HeadlessBackend : public Backend {
public:
    struct Config {
        Size size{80, 24};
        std::string backend_version = "1.0";
        // Bound on recorded committed frames (P-7); oldest are dropped and
        // counted in recorded_frames_dropped().
        std::size_t max_recorded_frames = 1024;
    };

    // Builds a default capability profile via discover_profile() with no env
    // hints: deterministic, full-featured enough for pipeline tests.
    HeadlessBackend(); // Config defaults
    explicit HeadlessBackend(Config config);
    // Explicit scripted profile (its size fields are overwritten with
    // config.size — scripted sizes win, Table 5.2).
    HeadlessBackend(Config config, CapabilityProfile profile);

    HeadlessBackend(const HeadlessBackend&) = delete;
    HeadlessBackend& operator=(const HeadlessBackend&) = delete;

    // --- Backend contract (AVUI-BCK-004) ---
    const CapabilityProfile& initialize() override;
    void shutdown() override; // idempotent (AVUI-BCK-002)
    Size size() const override { return profile_.size; }
    std::optional<Event> poll_event() override;
    std::size_t pending_events() const override { return input_.size(); }
    bool wait_for_event(std::int64_t timeout_ms) override;
    bool take_shutdown_request() override {
        const bool requested = shutdown_requested_;
        shutdown_requested_ = false;
        return requested;
    }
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

    // --- Scripting (AVUI-BCK-008) ---

    // Enqueue a synthetic normalized input event (paste/resize/provider/
    // timer events are just Events here; raw input decoding is M2).
    void push_event(Event event);
    // Script EOF/disconnect without inventing an Event type; the runtime
    // consumes this through the common Backend lifecycle-intent method.
    void request_shutdown() { shutdown_requested_ = true; }
    // Host-driven/scripted resize (Backend::resize override): updates the
    // size fields of the capability profile — the only permitted profile
    // refresh point besides startup/resume is resize-settle
    // (AVUI-BCK-006/011). The frame pipeline observes the new size at the
    // next frame boundary, bumps the geometry epoch, and promotes full
    // damage.
    bool resize(Size new_size) override;

    // Failure injection (AVUI-BCK-008/013): the next `n` commit() calls
    // return false (recoverable) without advancing the committed canvas.
    void fail_next_commits(std::size_t n) { fail_recoverable_ += n; }
    // The next commit() call throws BackendError{Fatal}.
    void fail_next_commit_fatal() { fail_fatal_ = true; }

    // --- Committed-frame inspection (AVUI-BCK-008) ---

    // The committed cell matrix; advances only on a successful commit
    // (AVUI-REN-012).
    const Canvas& committed_canvas() const { return committed_; }

    enum class TrailingSpacePolicy : std::uint8_t { Trim, Preserve };
    // Committed frame as plain text (one line per row; '\n'-joined, no
    // trailing newline).
    std::string plain_text(
        TrailingSpacePolicy policy = TrailingSpacePolicy::Trim) const;
    // Maximal styled runs over the whole committed frame.
    std::vector<DiffRun> styled_runs() const;
    // Canonical full-frame snapshot of the committed canvas; seq is the
    // commit index (the backend owns no application sequence domain).
    DisplayList snapshot() const;

    // Bounded history of committed-frame snapshots (oldest dropped at
    // Config::max_recorded_frames, counted below).
    const std::deque<DisplayList>& recorded_frames() const { return recorded_; }
    std::uint64_t recorded_frames_dropped() const { return recorded_dropped_; }

    std::uint64_t commits_attempted() const { return commits_attempted_; }
    std::uint64_t commits_succeeded() const { return commits_succeeded_; }
    bool initialized() const { return initialized_; }
    bool shutdown_called() const { return shutdown_; }
    bool in_transaction() const { return in_transaction_; }
    // Title currently in effect (after capability gating).
    const std::optional<std::string>& current_title() const { return title_; }
    // Titles silently dropped because output.title is unadvertised
    // (Table 5.1 degradation column: dropped silently, counted).
    std::uint64_t titles_dropped() const { return titles_dropped_; }
    // Effective negotiated input modes.
    const InputModes& input_modes() const { return modes_; }

private:
    void require_initialized(const char* operation) const;
    void require_transaction(const char* operation) const;

    Config config_;
    CapabilityProfile profile_;
    bool initialized_ = false;
    bool shutdown_ = false;
    bool in_transaction_ = false;

    std::deque<Event> input_;
    bool shutdown_requested_ = false;

    Canvas committed_;
    std::optional<Canvas> staged_; // transaction scratch
    std::optional<Cursor> staged_cursor_;
    bool staged_cursor_visible_ = false;
    std::optional<std::string> staged_title_;

    std::optional<std::string> title_;
    InputModes modes_;

    std::size_t fail_recoverable_ = 0;
    bool fail_fatal_ = false;

    std::uint64_t commits_attempted_ = 0;
    std::uint64_t commits_succeeded_ = 0;
    std::uint64_t titles_dropped_ = 0;
    std::deque<DisplayList> recorded_;
    std::uint64_t recorded_dropped_ = 0;
};

} // namespace avui::backend

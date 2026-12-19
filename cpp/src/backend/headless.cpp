// Headless backend implementation (AVUI-BCK-004/008/013, AVUI-REN-012).
#include <avui/backend/headless.hpp>

#include <utility>

namespace avui::backend {
namespace {

CapabilityProfile default_headless_profile(const HeadlessBackend::Config& config) {
    // Deterministic default: no env hints observed, headless backend
    // identity. The in-memory canvas honestly advertises UTF-8, cursor
    // shape, and title support — it implements all of them trivially.
    DiscoveryRequest request;
    request.size = config.size;
    request.backend_name = "headless";
    request.backend_version = config.backend_version;
    CapabilityProfile profile = discover_profile(request);
    profile.unicode.utf8 = true;
    profile.unicode.emoji_wide = true;
    profile.output.cursor_shape = true;
    profile.output.title = true;
    return profile;
}

} // namespace

HeadlessBackend::HeadlessBackend() : HeadlessBackend(Config{}) {}

HeadlessBackend::HeadlessBackend(Config config)
    : config_(std::move(config)),
      profile_(default_headless_profile(config_)),
      committed_(config_.size) {
    profile_.size = config_.size;
}

HeadlessBackend::HeadlessBackend(Config config, CapabilityProfile profile)
    : config_(std::move(config)),
      profile_(std::move(profile)),
      committed_(config_.size) {
    // Scripted sizes win (Table 5.2): the profile's size fields always track
    // the scripted size.
    profile_.size = config_.size;
    profile_.backend.name = "headless";
    if (profile_.backend.version.empty()) {
        profile_.backend.version = config_.backend_version;
    }
}

void HeadlessBackend::require_initialized(const char* operation) const {
    if (!initialized_ || shutdown_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "headless backend is not initialized");
    }
}

void HeadlessBackend::require_transaction(const char* operation) const {
    require_initialized(operation);
    if (!in_transaction_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "called outside a begin_transaction()/commit() pair");
    }
}

const CapabilityProfile& HeadlessBackend::initialize() {
    const bool reacquiring = shutdown_;
    shutdown_ = false;
    if (reacquiring) {
        input_.clear();
        shutdown_requested_ = false;
    }
    initialized_ = true;
    return profile_;
}

void HeadlessBackend::shutdown() {
    // Idempotent teardown (AVUI-BCK-002): repeated calls are no-ops.
    shutdown_ = true;
    initialized_ = false;
    in_transaction_ = false;
    staged_.reset();
}

std::optional<Event> HeadlessBackend::poll_event() {
    require_initialized("poll_event");
    if (input_.empty()) {
        return std::nullopt;
    }
    Event e = std::move(input_.front());
    input_.pop_front();
    return e;
}

bool HeadlessBackend::wait_for_event(std::int64_t timeout_ms) {
    require_initialized("wait_for_event");
    if (timeout_ms < 0) {
        throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                           "timeout must not be negative");
    }
    // Deterministic headless runs never advance or sleep implicitly. A test
    // drives its VirtualClock and calls the runtime cycle explicitly.
    return !input_.empty() || shutdown_requested_;
}

void HeadlessBackend::begin_transaction() {
    require_initialized("begin_transaction");
    if (in_transaction_) {
        throw BackendError(BackendErrorKind::Fatal, "begin_transaction",
                           "nested output transactions are forbidden");
    }
    staged_ = committed_;
    staged_cursor_.reset();
    staged_cursor_visible_ = false;
    staged_title_.reset();
    in_transaction_ = true;
}

void HeadlessBackend::write_run(Point at, const Style& style,
                                const std::vector<Cell>& cells) {
    require_transaction("write_run");
    for (std::size_t i = 0; i < cells.size(); ++i) {
        Cell c = cells[i];
        c.style = style; // the run's style owns every cell (Schema 5.2)
        if (c.continuation) {
            continue; // written implicitly by the preceding width-2 lead
        }
        const Point p{at.x + static_cast<std::int32_t>(i), at.y};
        if (staged_->in_bounds(p)) {
            staged_->set_cell(p, std::move(c));
        }
    }
}

void HeadlessBackend::clear_region(Rect rect, const Style& style) {
    require_transaction("clear_region");
    const Rect clip =
        rect.intersection(Rect{0, 0, staged_->size().width, staged_->size().height});
    for (std::int32_t y = clip.top(); y < clip.bottom(); ++y) {
        for (std::int32_t x = clip.left(); x < clip.right(); ++x) {
            Cell blank = Cell::blank();
            blank.style = style;
            staged_->set_cell(Point{x, y}, std::move(blank));
        }
    }
}

void HeadlessBackend::set_cursor(const Cursor& cursor) {
    require_transaction("set_cursor");
    staged_cursor_ = cursor;
    staged_cursor_visible_ = cursor.visible;
}

void HeadlessBackend::hide_cursor() {
    require_transaction("hide_cursor");
    staged_cursor_.reset();
    staged_cursor_visible_ = false;
}

bool HeadlessBackend::commit() {
    require_transaction("commit");
    in_transaction_ = false;
    ++commits_attempted_;

    if (fail_fatal_) {
        fail_fatal_ = false;
        staged_.reset();
        throw BackendError(BackendErrorKind::Fatal, "commit",
                           "injected fatal terminal loss");
    }
    if (fail_recoverable_ > 0) {
        // Recoverable output error (AVUI-BCK-013): the staged frame is
        // discarded and the committed canvas does not advance
        // (AVUI-REN-012); the pipeline re-damages the region and retries.
        --fail_recoverable_;
        staged_.reset();
        return false;
    }

    committed_ = std::move(*staged_);
    staged_.reset();
    ++commits_succeeded_;

    if (staged_title_.has_value()) {
        title_ = staged_title_;
    }
    DisplayList snap = display_list_from_canvas(committed_);
    snap.seq = commits_succeeded_; // backend-local commit index
    snap.epoch = 0;                // geometry epoch is the pipeline's domain
    if (staged_cursor_visible_ && staged_cursor_.has_value()) {
        snap.cursor = staged_cursor_;
    }
    snap.title = title_;
    recorded_.push_back(std::move(snap));
    if (recorded_.size() > config_.max_recorded_frames) {
        recorded_.pop_front();
        ++recorded_dropped_;
    }
    return true;
}

void HeadlessBackend::set_title(const std::string& title) {
    require_initialized("set_title");
    if (!profile_.output.title) {
        // Silently dropped, counted (Table 5.1).
        ++titles_dropped_;
        return;
    }
    if (in_transaction_) {
        staged_title_ = title;
    } else {
        title_ = title;
    }
}

InputModes HeadlessBackend::set_input_modes(const InputModes& requested) {
    require_initialized("set_input_modes");
    // Negotiate against the capability profile (§5.1.1): unsupported modes
    // drop out; negotiation never fails or hangs.
    InputModes effective;
    effective.bracketed_paste =
        requested.bracketed_paste && profile_.input.bracketed_paste;
    effective.focus_events =
        requested.focus_events && profile_.input.focus_events;
    if (requested.mouse != MouseMode::None &&
        profile_.input.mouse != MouseMode::None) {
        // Prefer the requested mode when the profile advertises it; fall
        // back to the profile's mode otherwise.
        effective.mouse = requested.mouse == profile_.input.mouse
                              ? requested.mouse
                              : profile_.input.mouse;
    }
    effective.keyboard_enhancement =
        requested.keyboard_enhancement &&
        profile_.input.keyboard_protocol == KeyboardProtocol::Kitty;
    modes_ = effective;
    return effective;
}

void HeadlessBackend::push_event(Event event) {
    event.validate();
    input_.push_back(std::move(event));
}

bool HeadlessBackend::resize(Size new_size) {
    profile_.size = new_size;
    // Scripted resize (Table 5.2): the old cell matrix is meaningless at the
    // new dimensions; the committed canvas resets and the next commit
    // repaints fully (resize-settle full correct frame, AVUI-BCK-011).
    committed_ = Canvas(new_size);
    staged_.reset();
    return true;
}

std::string HeadlessBackend::plain_text(TrailingSpacePolicy policy) const {
    std::string out;
    const Size s = committed_.size();
    for (std::int32_t y = 0; y < s.height; ++y) {
        std::string line;
        for (std::int32_t x = 0; x < s.width; ++x) {
            const Cell& c = committed_.cell(Point{x, y});
            if (!c.continuation) {
                line += c.grapheme;
            }
        }
        if (policy == TrailingSpacePolicy::Trim) {
            const auto pos = line.find_last_not_of(' ');
            line.erase(pos == std::string::npos ? 0 : pos + 1);
        }
        out += line;
        if (y + 1 < s.height) {
            out += '\n';
        }
    }
    return out;
}

std::vector<DiffRun> HeadlessBackend::styled_runs() const {
    const Canvas blank(committed_.size());
    return diff_frames(blank, committed_).runs;
}

DisplayList HeadlessBackend::snapshot() const {
    DisplayList snap = display_list_from_canvas(committed_);
    snap.seq = commits_succeeded_;
    snap.title = title_;
    return snap;
}

} // namespace avui::backend

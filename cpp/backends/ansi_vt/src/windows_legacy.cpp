#include "windows_legacy.hpp"

#include <algorithm>
#include <limits>
#include <new>
#include <stdexcept>
#include <utility>

#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

namespace avui::backend::ansi_vt {
namespace {

std::optional<ColorLevel>
legacy_color_override(const std::optional<ColorLevel>& requested) {
    if (!requested.has_value()) {
        return std::nullopt;
    }
    return *requested > ColorLevel::Colors16
               ? std::optional<ColorLevel>(ColorLevel::Colors16)
               : requested;
}

std::uint8_t color_index(const std::optional<Color>& color, ColorLevel level,
                         std::uint8_t fallback) {
    if (!color.has_value() || color->kind == Color::Kind::Default) {
        return fallback;
    }
    const Color reduced = degrade_color(*color, level);
    return reduced.kind == Color::Kind::Named ? reduced.index : fallback;
}

bool legacy_scalar(char32_t code_point) {
    return code_point >= 0x20 && code_point != 0x7F && code_point <= 0xFFFF &&
           !(code_point >= 0xD800 && code_point <= 0xDFFF);
}

} // namespace

#ifdef _WIN32
LegacyWindowsConsoleBackend::LegacyWindowsConsoleBackend(Config config)
    : config_(std::move(config)),
      transport_(make_native_legacy_console_transport()),
      clock_(&owned_clock_),
      emitter_([this] { return ++local_seq_; }, *clock_,
               "backend:windows-console-legacy"),
      normalizer_(*clock_, emitter_, config_.normalizer) {}
#endif

LegacyWindowsConsoleBackend::LegacyWindowsConsoleBackend(
    std::unique_ptr<LegacyConsoleTransport> transport, const Clock& clock,
    std::function<std::uint64_t()> seq_source, Config config)
    : config_(std::move(config)),
      transport_(std::move(transport)),
      clock_(&clock),
      emitter_(std::move(seq_source), *clock_,
               "backend:windows-console-legacy"),
      normalizer_(*clock_, emitter_, config_.normalizer) {
    if (!transport_) {
        throw std::invalid_argument(
            "avui::backend::windows_legacy: transport must not be null");
    }
}

LegacyWindowsConsoleBackend::~LegacyWindowsConsoleBackend() { shutdown(); }

void LegacyWindowsConsoleBackend::validate_config() const {
    if (config_.input_chunk_bytes == 0 || config_.max_pending_events == 0 ||
        config_.max_transaction_bytes == 0 || config_.max_title_bytes == 0 ||
        config_.fatal_after_recoverable_commits == 0) {
        throw BackendError(
            BackendErrorKind::Fatal, "initialize",
            "all legacy Console backend bounds must be positive");
    }
}

void LegacyWindowsConsoleBackend::require_initialized(
    const char* operation) const {
    if (!initialized_ || shutdown_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "legacy Windows Console backend is not initialized");
    }
}

void LegacyWindowsConsoleBackend::require_transaction(
    const char* operation) const {
    require_initialized(operation);
    if (!in_transaction_) {
        throw BackendError(
            BackendErrorKind::Fatal, operation,
            "called outside a begin_transaction()/commit() pair");
    }
}

void LegacyWindowsConsoleBackend::reset_buffers(Size size) {
    if (size.width <= 0 || size.height <= 0) {
        throw BackendError(BackendErrorKind::Fatal, "size",
                           "Windows Console reported an impossible size");
    }
    const auto width = static_cast<std::size_t>(size.width);
    const auto height = static_cast<std::size_t>(size.height);
    if (height > std::numeric_limits<std::size_t>::max() / width) {
        throw BackendError(BackendErrorKind::Fatal, "size",
                           "Windows Console dimensions overflow cell count");
    }
    const std::size_t count = width * height;
    if (count > config_.max_transaction_bytes / sizeof(LegacyConsoleCell)) {
        throw BackendError(BackendErrorKind::Fatal, "size",
                           "Windows Console frame exceeds transaction bound");
    }
    const LegacyConsoleCell blank{u' ', default_foreground_,
                                  default_background_};
    try {
        committed_.assign(count, blank);
        staged_.clear();
        staged_.reserve(count);
    } catch (const std::bad_alloc&) {
        throw BackendError(BackendErrorKind::Fatal, "size",
                           "Windows Console frame allocation failed");
    }
}

const CapabilityProfile& LegacyWindowsConsoleBackend::initialize() {
    if (initialized_) {
        return profile_;
    }
    const bool reacquiring = shutdown_;
    shutdown_ = false;
    if (reacquiring) {
        normalizer_.reset();
        input_events_.clear();
        resize_deadline_ms_.reset();
        end_of_input_seen_ = false;
        shutdown_requested_ = false;
    }
    validate_config();

    try {
        transport_->acquire();
        default_foreground_ = transport_->default_foreground();
        default_background_ = transport_->default_background();
        if (default_foreground_ > 15 || default_background_ > 15) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "legacy Console default color is invalid");
        }

        TerminfoHints platform;
        platform.available = true;
        platform.colors = 16;
        platform.truecolor = false;
        platform.cursor_control = true;
        platform.cursor_shape = false;
        platform.bold = true;
        platform.dim = false;
        platform.italic = false;
        platform.underline = false;
        platform.reverse = true;
        platform.blink = false;
        platform.strike = false;
        platform.title = true;
        platform.mouse = true;
        platform.mouse_mode = MouseMode::Sgr1006;
        // Win32 FOCUS_EVENT records are documented as internal; the legacy
        // tier does not claim the terminal focus-reporting enhancement.
        platform.focus_events = false;
        platform.bracketed_paste = false;
        platform.keyboard_protocol = KeyboardProtocol::Legacy;
        platform.hyperlinks = false;
        platform.synchronized_output = false;
        platform.utf8 = false;
        platform.emoji_wide = false;

        DiscoveryRequest request;
        request.env =
            config_.environment.value_or(EnvHints::from_process_env());
        request.terminfo = std::move(platform);
        request.size = transport_->query_size();
        request.backend_name = "windows-console-legacy";
        request.backend_version = config_.backend_version;
        request.platform_source = "windows-console";
        request.terminal_cache_key = "windows-console-legacy";
        request.color_level_override =
            legacy_color_override(config_.color_level_override);
        profile_ = discover_profile(request);
        if (request.env.term == std::optional<std::string>{"dumb"} ||
            !profile_.output.cursor_control) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "interactive mode requires cursor addressing");
        }

        // Environment hints cannot upgrade physical legacy Console features.
        if (profile_.color.level > ColorLevel::Colors16) {
            profile_.color.level = ColorLevel::Colors16;
        }
        profile_.attributes.bold = true;
        profile_.attributes.dim = false;
        profile_.attributes.italic = false;
        profile_.attributes.underline = false;
        profile_.attributes.reverse = true;
        profile_.attributes.blink = false;
        profile_.attributes.strike = false;
        profile_.unicode.utf8 = false;
        profile_.unicode.emoji_wide = false;
        profile_.input.mouse = MouseMode::Sgr1006;
        profile_.input.focus_events = false;
        profile_.input.bracketed_paste = false;
        profile_.input.keyboard_protocol = KeyboardProtocol::Legacy;
        profile_.output.cursor_control = true;
        profile_.output.cursor_shape = false;
        profile_.output.title = true;
        profile_.output.hyperlinks = false;
        profile_.output.clipboard = ClipboardMode::None;
        profile_.output.synchronized_output = false;

        reset_buffers(profile_.size);
        initialized_ = true;
        return profile_;
    } catch (...) {
        if (transport_->acquired()) {
            transport_->restore_input();
            transport_->release();
        }
        shutdown_ = true;
        throw;
    }
}

void LegacyWindowsConsoleBackend::shutdown() {
    if (shutdown_) {
        return;
    }
    in_transaction_ = false;
    staged_.clear();
    if (transport_ && transport_->acquired()) {
        transport_->restore_input();
        transport_->release();
    }
    input_modes_ = InputModes{};
    initialized_ = false;
    shutdown_ = true;
}

LegacyConsoleCell
LegacyWindowsConsoleBackend::make_cell(std::string_view grapheme,
                                       const Style& original) {
    char16_t glyph = u'\uFFFD';
    const text::DecodeResult decoded = text::decode_one(grapheme, 0);
    if (decoded.status == text::DecodeStatus::Ok &&
        decoded.length == grapheme.size() &&
        legacy_scalar(decoded.code_point)) {
        glyph = static_cast<char16_t>(decoded.code_point);
    } else {
        ++glyphs_replaced_;
    }

    const Style style = degrade_style(original, profile_.color.level);
    std::uint8_t foreground =
        color_index(style.fg, profile_.color.level, default_foreground_);
    std::uint8_t background =
        color_index(style.bg, profile_.color.level, default_background_);
    if (style.attrs.has(Attr::Bold)) {
        foreground = static_cast<std::uint8_t>(foreground | 8U);
    }
    if (style.attrs.has(Attr::Reverse)) {
        std::swap(foreground, background);
    }
    return LegacyConsoleCell{glyph, foreground, background};
}

LegacyConsoleCell LegacyWindowsConsoleBackend::make_blank(const Style& style) {
    return make_cell(" ", style);
}

void LegacyWindowsConsoleBackend::begin_transaction() {
    require_initialized("begin_transaction");
    if (in_transaction_) {
        throw BackendError(BackendErrorKind::Fatal, "begin_transaction",
                           "nested output transactions are forbidden");
    }
    try {
        staged_ = committed_;
    } catch (const std::bad_alloc&) {
        throw BackendError(BackendErrorKind::Fatal, "begin_transaction",
                           "legacy Console transaction allocation failed");
    }
    staged_cursor_.reset();
    in_transaction_ = true;
}

void LegacyWindowsConsoleBackend::write_run(Point at, const Style& style,
                                            const std::vector<Cell>& cells) {
    require_transaction("write_run");
    for (std::size_t index = 0; index < cells.size(); ++index) {
        if (!cells[index].well_formed()) {
            throw BackendError(BackendErrorKind::Fatal, "write_run",
                               "malformed cell in output run");
        }
        if (cells[index].width == 2 &&
            (index + 1 >= cells.size() || !cells[index + 1].continuation)) {
            throw BackendError(BackendErrorKind::Fatal, "write_run",
                               "wide cell is missing its continuation");
        }
        if (cells[index].continuation &&
            (index == 0 || cells[index - 1].width != 2)) {
            throw BackendError(BackendErrorKind::Fatal, "write_run",
                               "orphan continuation cell in output run");
        }
    }
    if (at.y < 0 || at.y >= profile_.size.height || cells.empty()) {
        return;
    }

    const auto width = static_cast<std::size_t>(profile_.size.width);
    for (std::size_t index = 0; index < cells.size(); ++index) {
        const Cell& cell = cells[index];
        if (cell.continuation) {
            continue;
        }
        const std::int64_t column =
            static_cast<std::int64_t>(at.x) + static_cast<std::int64_t>(index);
        const bool fits = column >= 0 && column < profile_.size.width &&
                          (cell.width != 2 || column + 1 < profile_.size.width);
        if (!fits) {
            continue;
        }
        if (cell.link.has_value()) {
            ++hyperlinks_dropped_;
        }
        const std::size_t offset = static_cast<std::size_t>(at.y) * width +
                                   static_cast<std::size_t>(column);
        staged_[offset] = make_cell(cell.grapheme, style);
        if (cell.width == 2) {
            staged_[offset + 1] = make_blank(style);
        }
    }
}

void LegacyWindowsConsoleBackend::clear_region(Rect rect, const Style& style) {
    require_transaction("clear_region");
    const Rect clip = rect.intersection(
        Rect{0, 0, profile_.size.width, profile_.size.height});
    const LegacyConsoleCell blank = make_blank(style);
    const auto width = static_cast<std::size_t>(profile_.size.width);
    for (std::int32_t y = clip.top(); y < clip.bottom(); ++y) {
        for (std::int32_t x = clip.left(); x < clip.right(); ++x) {
            staged_[static_cast<std::size_t>(y) * width +
                    static_cast<std::size_t>(x)] = blank;
        }
    }
}

void LegacyWindowsConsoleBackend::set_cursor(const Cursor& cursor) {
    require_transaction("set_cursor");
    staged_cursor_ = cursor;
}

void LegacyWindowsConsoleBackend::hide_cursor() {
    require_transaction("hide_cursor");
    staged_cursor_.reset();
}

void LegacyWindowsConsoleBackend::note_recoverable_commit_failure() {
    ++consecutive_commit_failures_;
    if (consecutive_commit_failures_ >=
        config_.fatal_after_recoverable_commits) {
        throw BackendError(
            BackendErrorKind::Fatal, "commit",
            "repeated output failure for backend windows-console-legacy");
    }
}

bool LegacyWindowsConsoleBackend::commit() {
    require_transaction("commit");
    in_transaction_ = false;
    ++commits_attempted_;

    std::optional<Cursor> cursor;
    if (staged_cursor_.has_value() && staged_cursor_->visible &&
        Rect{0, 0, profile_.size.width, profile_.size.height}.contains(
            staged_cursor_->at)) {
        cursor = staged_cursor_;
    }
    const std::optional<std::string> title =
        title_dirty_ ? requested_title_ : std::nullopt;

    bool succeeded = false;
    try {
        succeeded =
            transport_->write_frame(profile_.size, staged_, cursor, title);
    } catch (...) {
        consecutive_commit_failures_ = 0;
        staged_.clear();
        throw;
    }
    if (!succeeded) {
        staged_.clear();
        note_recoverable_commit_failure();
        return false;
    }

    committed_ = std::move(staged_);
    staged_.clear();
    staged_cursor_.reset();
    consecutive_commit_failures_ = 0;
    ++commits_succeeded_;
    if (title.has_value()) {
        title_dirty_ = false;
    }
    return true;
}

std::string
LegacyWindowsConsoleBackend::safe_title(const std::string& title) const {
    std::string safe = text::sanitize(title);
    std::replace(safe.begin(), safe.end(), '\n', ' ');
    if (safe.size() > config_.max_title_bytes) {
        std::size_t boundary = config_.max_title_bytes;
        while (boundary > 0 &&
               (static_cast<unsigned char>(safe[boundary]) & 0xC0) == 0x80) {
            --boundary;
        }
        safe.resize(boundary);
    }
    return safe;
}

void LegacyWindowsConsoleBackend::set_title(const std::string& title) {
    require_initialized("set_title");
    if (!profile_.output.title) {
        ++titles_dropped_;
        return;
    }
    requested_title_ = safe_title(title);
    title_dirty_ = true;
}

InputModes
LegacyWindowsConsoleBackend::set_input_modes(const InputModes& requested) {
    require_initialized("set_input_modes");
    InputModes effective;
    effective.focus_events =
        requested.focus_events && profile_.input.focus_events;
    if (requested.mouse != MouseMode::None &&
        profile_.input.mouse != MouseMode::None) {
        effective.mouse = profile_.input.mouse;
    }
    input_modes_ = effective;
    transport_->input_modes_changed(input_modes_.focus_events,
                                    input_modes_.mouse);
    return input_modes_;
}

void LegacyWindowsConsoleBackend::enqueue(std::vector<Event> events) {
    for (Event& event : events) {
        if (input_events_.size() >= config_.max_pending_events) {
            ++input_events_dropped_;
            continue;
        }
        input_events_.push_back(std::move(event));
    }
}

void LegacyWindowsConsoleBackend::enqueue_priority(Event event) {
    if (input_events_.size() >= config_.max_pending_events) {
        input_events_.pop_back();
        ++input_events_dropped_;
    }
    input_events_.push_front(std::move(event));
}

void LegacyWindowsConsoleBackend::pump_input() {
    const TerminalControl control = transport_->consume_control_notification();
    if (control != TerminalControl::None) {
        const std::string_view bytes =
            control == TerminalControl::Interrupt
                ? std::string_view("\x03", 1)
                : std::string_view("\x1c", 1);
        input::NormalizeResult signalled = normalizer_.feed(bytes);
        for (auto event = signalled.events.rbegin();
             event != signalled.events.rend(); ++event) {
            enqueue_priority(std::move(*event));
        }
    }
    if (transport_->consume_resize_notification()) {
        resize_deadline_ms_ = clock_->now_ms() + kResizeDebounceMs;
    }
    if (resize_deadline_ms_.has_value() &&
        clock_->now_ms() >= *resize_deadline_ms_) {
        resize_deadline_ms_.reset();
        const Size old_size = profile_.size;
        const Size new_size = transport_->query_size();
        if (new_size != old_size) {
            reset_buffers(new_size);
            profile_.size = new_size;
            Event resized = emitter_.emit(
                "view.resized",
                {{"old",
                  {{"width", old_size.width}, {"height", old_size.height}}},
                 {"new",
                  {{"width", new_size.width}, {"height", new_size.height}}}},
                std::nullopt, EventPhase::Direct);
            enqueue_priority(std::move(resized));
        }
    }

    enqueue(normalizer_.poll_timeouts().events);
    if (end_of_input_seen_ || !input_events_.empty()) {
        return;
    }
    const ReadResult input = transport_->read(config_.input_chunk_bytes);
    if (input.status == ReadStatus::Data) {
        enqueue(normalizer_.feed(input.bytes).events);
    } else if (input.status == ReadStatus::EndOfInput) {
        end_of_input_seen_ = true;
        input::NormalizeResult ended = normalizer_.end_of_input();
        enqueue(std::move(ended.events));
        shutdown_requested_ = ended.shutdown_requested;
    }
}

std::optional<Event> LegacyWindowsConsoleBackend::poll_event() {
    require_initialized("poll_event");
    pump_input();
    if (input_events_.empty()) {
        return std::nullopt;
    }
    Event event = std::move(input_events_.front());
    input_events_.pop_front();
    return event;
}

bool LegacyWindowsConsoleBackend::wait_for_event(std::int64_t timeout_ms) {
    require_initialized("wait_for_event");
    if (timeout_ms < 0) {
        throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                           "timeout must not be negative");
    }
    if (!input_events_.empty() || shutdown_requested_) {
        return true;
    }
    return transport_->wait_for_activity(timeout_ms);
}

bool LegacyWindowsConsoleBackend::take_shutdown_request() {
    return std::exchange(shutdown_requested_, false);
}

} // namespace avui::backend::ansi_vt

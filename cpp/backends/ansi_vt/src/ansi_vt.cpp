#include <avui/backend/ansi_vt.hpp>

#include "probe.hpp"

#include <algorithm>
#include <array>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <utility>

#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>

namespace avui::backend::ansi_vt {
#ifdef _WIN32
std::unique_ptr<Backend>
make_native_windows_backend(AnsiVtBackend::Config config);
#endif
namespace {

constexpr std::string_view kCsi = "\x1b[";
constexpr std::string_view kOsc = "\x1b]";
constexpr std::string_view kStringTerminator = "\x1b\\";

std::string decimal(std::int32_t value) { return std::to_string(value); }

void append_code(std::vector<std::string>& codes, int value) {
    codes.push_back(std::to_string(value));
}

void append_color_codes(std::vector<std::string>& codes, const Color& color,
                        bool foreground) {
    const int base = foreground ? 30 : 40;
    const int bright_base = foreground ? 90 : 100;
    switch (color.kind) {
    case Color::Kind::Default:
        append_code(codes, foreground ? 39 : 49);
        return;
    case Color::Kind::Named:
        append_code(codes, color.index < 8 ? base + color.index
                                           : bright_base + color.index - 8);
        return;
    case Color::Kind::Indexed:
        append_code(codes, foreground ? 38 : 48);
        append_code(codes, 5);
        append_code(codes, color.index);
        return;
    case Color::Kind::Rgb:
        append_code(codes, foreground ? 38 : 48);
        append_code(codes, 2);
        append_code(codes, color.r);
        append_code(codes, color.g);
        append_code(codes, color.b);
        return;
    }
}

std::string join_codes(const std::vector<std::string>& codes) {
    std::string out;
    for (std::size_t i = 0; i < codes.size(); ++i) {
        if (i != 0) {
            out.push_back(';');
        }
        out += codes[i];
    }
    return out;
}

bool safe_osc_payload(std::string_view value) {
    std::size_t offset = 0;
    while (offset < value.size()) {
        const text::DecodeResult decoded = text::decode_one(value, offset);
        if (decoded.status != text::DecodeStatus::Ok) {
            return false;
        }
        const char32_t code_point = decoded.code_point;
        if (code_point < 0x20 || code_point == 0x7F ||
            (code_point >= 0x80 && code_point <= 0x9F)) {
            return false;
        }
        offset += decoded.length;
    }
    return true;
}

void append_mouse_disable(std::string& output) {
    output += "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l";
}

InputModes negotiate_modes(const InputModes& requested,
                           const CapabilityProfile& profile) {
    InputModes effective;
    effective.bracketed_paste =
        requested.bracketed_paste && profile.input.bracketed_paste;
    effective.focus_events =
        requested.focus_events && profile.input.focus_events;
    if (requested.mouse != MouseMode::None &&
        profile.input.mouse != MouseMode::None) {
        effective.mouse = requested.mouse == profile.input.mouse
                              ? requested.mouse
                              : profile.input.mouse;
    }
    effective.keyboard_enhancement =
        requested.keyboard_enhancement &&
        profile.input.keyboard_protocol == KeyboardProtocol::Kitty;
    return effective;
}

} // namespace

AnsiVtBackend::AnsiVtBackend() : AnsiVtBackend(Config{}) {}

AnsiVtBackend::AnsiVtBackend(Config config)
    : config_(std::move(config)), terminal_(make_native_terminal_transport()),
      clock_(&owned_clock_),
      emitter_([this] { return ++local_seq_; }, *clock_,
               "backend:" + std::string(terminal_->backend_name())),
      normalizer_(*clock_, emitter_, config_.normalizer) {}

AnsiVtBackend::AnsiVtBackend(std::unique_ptr<TerminalTransport> transport,
                             const Clock& clock,
                             std::function<std::uint64_t()> seq_source,
                             Config config)
    : config_(std::move(config)), terminal_(std::move(transport)),
      clock_(&clock),
      emitter_(std::move(seq_source), *clock_,
               terminal_ ? "backend:" + std::string(terminal_->backend_name())
                         : "backend:invalid"),
      normalizer_(*clock_, emitter_, config_.normalizer) {
    if (!terminal_) {
        throw std::invalid_argument(
            "avui::backend::ansi_vt: terminal transport must not be null");
    }
}

AnsiVtBackend::~AnsiVtBackend() { shutdown(); }

void AnsiVtBackend::validate_config() const {
    if (config_.input_chunk_bytes == 0 || config_.max_pending_events == 0 ||
        config_.max_transaction_bytes == 0 ||
        config_.max_hyperlink_bytes == 0 || config_.max_title_bytes == 0 ||
        config_.fatal_after_recoverable_commits == 0 ||
        config_.probe_timeout_ms <= 0) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "all backend bounds must be positive");
    }
}

void AnsiVtBackend::require_initialized(const char* operation) const {
    if (!initialized_ || shutdown_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "ANSI/VT backend is not initialized");
    }
}

void AnsiVtBackend::require_transaction(const char* operation) const {
    require_initialized(operation);
    if (!in_transaction_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "called outside a begin_transaction()/commit() pair");
    }
}

const CapabilityProfile& AnsiVtBackend::initialize() {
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
        terminal_->acquire();
        DiscoveryRequest request;
        request.env =
            config_.environment.value_or(EnvHints::from_process_env());
        request.terminfo = terminal_->terminfo_hints();
        request.size = terminal_->query_size();
        request.backend_name = std::string(terminal_->backend_name());
        request.backend_version = config_.backend_version;
        request.platform_source = std::string(terminal_->discovery_source());
        request.terminal_cache_key =
            std::string(terminal_->terminal_cache_key());
        request.color_level_override = config_.color_level_override;
        request.probe_timeout_ms = config_.probe_timeout_ms;
        profile_ = discover_profile(request);
        if (request.env.term == std::optional<std::string>{"dumb"}) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "interactive mode requires cursor addressing");
        }

        ActiveProbeResults probes = config_.probe_results;
        std::string preserved_probe_input;
        std::filesystem::path cache_path =
            config_.probe_cache_path.value_or(default_probe_cache_path());
        bool store_live_results = false;
        const bool injected = probes.enabled || probes.cached ||
                              !probes.completed.empty();
        if (config_.enable_active_probes && !injected) {
            if (config_.enable_probe_cache &&
                !profile_.terminal.cache_key.empty()) {
                if (const auto cached = load_probe_cache(
                        cache_path, profile_.terminal.cache_key)) {
                    probes = *cached;
                }
            }
            if (!probes.cached) {
                ProbeRun live = run_active_probes(
                    *terminal_, *clock_, config_.probe_timeout_ms,
                    profile_.unicode.utf8);
                if (live.end_of_input) {
                    throw BackendError(BackendErrorKind::Fatal, "initialize",
                                       "terminal input disconnected during probe");
                }
                probes = std::move(live.results);
                preserved_probe_input = std::move(live.preserved_input);
                store_live_results = !probes.completed.empty();
            }
        }
        request.probes = std::move(probes);
        profile_ = discover_profile(request);
        if (!profile_.output.cursor_control) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "interactive mode requires cursor addressing");
        }

        // Alternate screen, autowrap off, cursor hidden, known SGR state.
        if (!terminal_->write_all("\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m")) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "terminal setup flush would block");
        }
        if (store_live_results && config_.enable_probe_cache &&
            !profile_.terminal.cache_key.empty()) {
            store_probe_cache(cache_path, profile_.terminal.cache_key,
                              request.probes);
        }
        if (!preserved_probe_input.empty()) {
            enqueue(normalizer_.feed(preserved_probe_input).events);
        }
        initialized_ = true;
        return profile_;
    } catch (...) {
        best_effort_startup_rollback();
        shutdown_ = true;
        throw;
    }
}

void AnsiVtBackend::best_effort_startup_rollback() noexcept {
    if (!terminal_ || !terminal_->acquired()) {
        return;
    }
    try {
        (void)terminal_->write_all(
            "\x1b[?1049l\x1b[?2004l\x1b[?1004l\x1b[?1000l"
            "\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[<u\x1b[?2026l"
            "\x1b[?7h\x1b[0m");
    } catch (...) {
        ++cleanup_errors_;
    }
    terminal_->restore_input();
    try {
        (void)terminal_->write_all("\x1b[?25h");
    } catch (...) {
        ++cleanup_errors_;
    }
    terminal_->release();
}

void AnsiVtBackend::shutdown() {
    if (shutdown_) {
        return;
    }
    in_transaction_ = false;
    transaction_.clear();

    if (terminal_ && terminal_->acquired()) {
        bool orderly = true;
        std::string leave = "\x1b[?1049l\x1b[?2004l\x1b[?1004l";
        append_mouse_disable(leave);
        if (input_modes_.keyboard_enhancement) {
            leave += "\x1b[<u";
        }
        leave += "\x1b]8;;\x1b\\\x1b[?2026l\x1b[?7h\x1b[0m";
        try {
            orderly = terminal_->write_all(leave);
        } catch (...) {
            orderly = false;
        }
        if (!orderly) {
            ++cleanup_errors_;
        }

        // Fixed restoration order: alternate screen/input modes above,
        // canonical input+echo, cursor visibility, then transport teardown.
        terminal_->restore_input();
        try {
            if (!terminal_->write_all("\x1b[?25h")) {
                orderly = false;
                ++cleanup_errors_;
            }
        } catch (...) {
            orderly = false;
            ++cleanup_errors_;
        }
        if (!orderly) {
            try {
                (void)terminal_->write_all(
                    "\x1b[?1049l\x1b[?2004l\x1b[?1004l"
                    "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l"
                    "\x1b[<u\x1b[?2026l\x1b[?7h\x1b[0m\x1b[?25h");
            } catch (...) {
                ++cleanup_errors_;
            }
        }
        terminal_->release();
    }

    input_modes_ = InputModes{};
    initialized_ = false;
    shutdown_ = true;
}

void AnsiVtBackend::append_output(std::string_view bytes) {
    if (transaction_overflow_) {
        return;
    }
    if (bytes.size() > config_.max_transaction_bytes - transaction_.size()) {
        transaction_overflow_ = true;
        transaction_.clear();
        return;
    }
    transaction_.append(bytes.data(), bytes.size());
}

void AnsiVtBackend::append_move(Point at) {
    append_output(std::string(kCsi) + decimal(at.y + 1) + ";" +
                  decimal(at.x + 1) + "H");
}

void AnsiVtBackend::append_style(const Style& original) {
    const Style style = degrade_style(original, profile_.color.level);
    std::vector<std::string> codes{"0"};
    if (style.attrs.has(Attr::Bold) && profile_.attributes.bold)
        append_code(codes, 1);
    if (style.attrs.has(Attr::Dim) && profile_.attributes.dim)
        append_code(codes, 2);
    if (style.attrs.has(Attr::Italic) && profile_.attributes.italic)
        append_code(codes, 3);
    if (style.attrs.has(Attr::Underline) && profile_.attributes.underline)
        append_code(codes, 4);
    if (style.attrs.has(Attr::Blink) && profile_.attributes.blink)
        append_code(codes, 5);
    if (style.attrs.has(Attr::Reverse) && profile_.attributes.reverse)
        append_code(codes, 7);
    if (style.attrs.has(Attr::Strike) && profile_.attributes.strike)
        append_code(codes, 9);
    if (style.fg.has_value())
        append_color_codes(codes, *style.fg, true);
    if (style.bg.has_value())
        append_color_codes(codes, *style.bg, false);
    append_output(std::string(kCsi) + join_codes(codes) + "m");
}

void AnsiVtBackend::begin_transaction() {
    require_initialized("begin_transaction");
    if (in_transaction_) {
        throw BackendError(BackendErrorKind::Fatal, "begin_transaction",
                           "nested output transactions are forbidden");
    }
    transaction_.clear();
    transaction_overflow_ = false;
    staged_cursor_.reset();
    in_transaction_ = true;
}

std::optional<std::string> AnsiVtBackend::safe_hyperlink(const Cell& cell) {
    if (!cell.link.has_value()) {
        return std::nullopt;
    }
    if (!profile_.output.hyperlinks ||
        cell.link->size() > config_.max_hyperlink_bytes ||
        !safe_osc_payload(*cell.link)) {
        ++hyperlinks_dropped_;
        return std::nullopt;
    }
    return cell.link;
}

void AnsiVtBackend::write_run(Point at, const Style& style,
                              const std::vector<Cell>& cells) {
    require_transaction("write_run");
    for (std::size_t i = 0; i < cells.size(); ++i) {
        if (!cells[i].well_formed()) {
            throw BackendError(BackendErrorKind::Fatal, "write_run",
                               "malformed cell in output run");
        }
        if (cells[i].width == 2 &&
            (i + 1 >= cells.size() || !cells[i + 1].continuation)) {
            throw BackendError(BackendErrorKind::Fatal, "write_run",
                               "wide cell is missing its continuation");
        }
        if (cells[i].continuation &&
            (i == 0 || cells[i - 1].width != 2)) {
            throw BackendError(BackendErrorKind::Fatal, "write_run",
                               "orphan continuation cell in output run");
        }
    }
    if (at.y < 0 || at.y >= profile_.size.height || cells.empty()) {
        return;
    }

    bool started = false;
    std::optional<std::string> current_link;
    for (std::size_t i = 0; i < cells.size(); ++i) {
        const Cell& cell = cells[i];
        if (cell.continuation) {
            continue;
        }
        const std::int64_t column =
            static_cast<std::int64_t>(at.x) + static_cast<std::int64_t>(i);
        const bool fits = column >= 0 && column < profile_.size.width &&
                          (cell.width != 2 || column + 1 < profile_.size.width);
        if (!fits) {
            continue;
        }
        if (!started) {
            append_move(Point{static_cast<std::int32_t>(column), at.y});
            append_style(style);
            started = true;
        }

        const std::optional<std::string> link = safe_hyperlink(cell);
        if (link != current_link) {
            if (current_link.has_value()) {
                append_output(std::string(kOsc) + "8;;" +
                              std::string(kStringTerminator));
            }
            if (link.has_value()) {
                append_output(std::string(kOsc) + "8;;" + *link +
                              std::string(kStringTerminator));
            }
            current_link = link;
        }
        append_output(cell.grapheme);
    }
    if (current_link.has_value()) {
        append_output(std::string(kOsc) + "8;;" +
                      std::string(kStringTerminator));
    }
}

void AnsiVtBackend::clear_region(Rect rect, const Style& style) {
    require_transaction("clear_region");
    const Rect clip = rect.intersection(
        Rect{0, 0, profile_.size.width, profile_.size.height});
    if (clip.empty()) {
        return;
    }
    const std::string blanks(static_cast<std::size_t>(clip.size.width), ' ');
    for (std::int32_t y = clip.top(); y < clip.bottom(); ++y) {
        append_move(Point{clip.left(), y});
        append_style(style);
        append_output(blanks);
    }
}

void AnsiVtBackend::set_cursor(const Cursor& cursor) {
    require_transaction("set_cursor");
    staged_cursor_ = cursor;
}

void AnsiVtBackend::hide_cursor() {
    require_transaction("hide_cursor");
    staged_cursor_.reset();
}

void AnsiVtBackend::append_cursor() {
    if (!staged_cursor_.has_value() || !staged_cursor_->visible ||
        !Rect{0, 0, profile_.size.width, profile_.size.height}.contains(
            staged_cursor_->at)) {
        append_output("\x1b[?25l");
        return;
    }
    append_move(staged_cursor_->at);
    if (profile_.output.cursor_shape) {
        int shape = 1;
        switch (staged_cursor_->shape) {
        case CursorShape::Block: shape = staged_cursor_->blink ? 1 : 2; break;
        case CursorShape::Underline:
            shape = staged_cursor_->blink ? 3 : 4;
            break;
        case CursorShape::Bar: shape = staged_cursor_->blink ? 5 : 6; break;
        }
        append_output(std::string(kCsi) + std::to_string(shape) + " q");
    }
    append_output("\x1b[?25h");
}

std::string AnsiVtBackend::safe_title(const std::string& title) const {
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

void AnsiVtBackend::set_title(const std::string& title) {
    require_initialized("set_title");
    if (!profile_.output.title) {
        ++titles_dropped_;
        return;
    }
    requested_title_ = safe_title(title);
    title_dirty_ = true;
}

void AnsiVtBackend::append_title() {
    if (!title_dirty_ || !requested_title_.has_value()) {
        return;
    }
    append_output(std::string(kOsc) + "2;" + *requested_title_ +
                  std::string(kStringTerminator));
}

void AnsiVtBackend::note_recoverable_commit_failure() {
    ++consecutive_commit_failures_;
    if (consecutive_commit_failures_ >=
        config_.fatal_after_recoverable_commits) {
        throw BackendError(
            BackendErrorKind::Fatal, "commit",
            "repeated output failure for backend " + profile_.backend.name +
                " profile " +
                profile_.terminal.profile);
    }
}

bool AnsiVtBackend::commit() {
    require_transaction("commit");
    append_title();
    append_cursor();
    in_transaction_ = false;
    ++commits_attempted_;

    if (transaction_overflow_) {
        transaction_.clear();
        note_recoverable_commit_failure();
        return false;
    }

    std::string flush;
    if (profile_.output.synchronized_output) {
        const std::size_t wrapper_size = std::string_view("\x1b[?2026h").size() +
                                         std::string_view("\x1b[?2026l").size();
        if (config_.max_transaction_bytes < wrapper_size ||
            transaction_.size() > config_.max_transaction_bytes - wrapper_size) {
            transaction_.clear();
            note_recoverable_commit_failure();
            return false;
        }
        flush = "\x1b[?2026h";
        flush += transaction_;
        flush += "\x1b[?2026l";
    } else {
        flush = std::move(transaction_);
    }
    transaction_.clear();

    bool succeeded = false;
    try {
        succeeded = terminal_->write_all(flush);
    } catch (...) {
        consecutive_commit_failures_ = 0;
        throw;
    }
    if (!succeeded) {
        note_recoverable_commit_failure();
        return false;
    }

    consecutive_commit_failures_ = 0;
    ++commits_succeeded_;
    title_dirty_ = false;
    return true;
}

InputModes AnsiVtBackend::set_input_modes(const InputModes& requested) {
    require_initialized("set_input_modes");
    const InputModes effective = negotiate_modes(requested, profile_);
    if (effective == input_modes_) {
        return effective;
    }

    std::string output;
    if (effective.bracketed_paste != input_modes_.bracketed_paste) {
        output += effective.bracketed_paste ? "\x1b[?2004h" : "\x1b[?2004l";
    }
    if (effective.focus_events != input_modes_.focus_events) {
        output += effective.focus_events ? "\x1b[?1004h" : "\x1b[?1004l";
    }
    if (effective.mouse != input_modes_.mouse) {
        append_mouse_disable(output);
        if (effective.mouse == MouseMode::X10) {
            output += "\x1b[?1000h";
        } else if (effective.mouse == MouseMode::Sgr1006) {
            output += "\x1b[?1000h\x1b[?1006h";
        }
    }
    if (effective.keyboard_enhancement !=
        input_modes_.keyboard_enhancement) {
        output += effective.keyboard_enhancement ? "\x1b[>1u" : "\x1b[<u";
    }

    if (!output.empty() && !terminal_->write_all(output)) {
        return input_modes_;
    }
    input_modes_ = effective;
    terminal_->input_modes_changed(input_modes_.focus_events,
                                   input_modes_.mouse);
    return input_modes_;
}

void AnsiVtBackend::enqueue(std::vector<Event> events) {
    for (Event& event : events) {
        if (input_events_.size() >= config_.max_pending_events) {
            ++input_events_dropped_;
            continue;
        }
        input_events_.push_back(std::move(event));
    }
}

void AnsiVtBackend::enqueue_priority(Event event) {
    if (input_events_.size() >= config_.max_pending_events) {
        input_events_.pop_back();
        ++input_events_dropped_;
    }
    input_events_.push_front(std::move(event));
}

void AnsiVtBackend::pump_input() {
    const TerminalControl control = terminal_->consume_control_notification();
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
    if (terminal_->consume_resize_notification()) {
        resize_deadline_ms_ = clock_->now_ms() + kResizeDebounceMs;
    }
    if (resize_deadline_ms_.has_value() &&
        clock_->now_ms() >= *resize_deadline_ms_) {
        resize_deadline_ms_.reset();
        const Size old_size = profile_.size;
        const Size new_size = terminal_->query_size();
        if (new_size != old_size) {
            profile_.size = new_size;
            Event resized = emitter_.emit(
                "view.resized",
                {{"old", {{"width", old_size.width}, {"height", old_size.height}}},
                 {"new", {{"width", new_size.width}, {"height", new_size.height}}}},
                std::nullopt, EventPhase::Direct);
            enqueue_priority(std::move(resized));
        }
    }

    enqueue(normalizer_.poll_timeouts().events);
    if (end_of_input_seen_ || !input_events_.empty()) {
        return;
    }
    const ReadResult input = terminal_->read(config_.input_chunk_bytes);
    if (input.status == ReadStatus::Data) {
        enqueue(normalizer_.feed(input.bytes).events);
    } else if (input.status == ReadStatus::EndOfInput) {
        end_of_input_seen_ = true;
        input::NormalizeResult ended = normalizer_.end_of_input();
        enqueue(std::move(ended.events));
        shutdown_requested_ = ended.shutdown_requested;
    }
}

std::optional<Event> AnsiVtBackend::poll_event() {
    require_initialized("poll_event");
    pump_input();
    if (input_events_.empty()) {
        return std::nullopt;
    }
    Event event = std::move(input_events_.front());
    input_events_.pop_front();
    return event;
}

bool AnsiVtBackend::wait_for_event(std::int64_t timeout_ms) {
    require_initialized("wait_for_event");
    if (timeout_ms < 0) {
        throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                           "timeout must not be negative");
    }
    if (!input_events_.empty() || shutdown_requested_) {
        return true;
    }
    return terminal_->wait_for_activity(timeout_ms);
}

bool AnsiVtBackend::take_shutdown_request() {
    const bool requested = shutdown_requested_;
    shutdown_requested_ = false;
    return requested;
}

std::unique_ptr<Backend> make_native_terminal_backend() {
    return make_native_terminal_backend(AnsiVtBackend::Config{});
}

std::unique_ptr<Backend>
make_native_terminal_backend(AnsiVtBackend::Config config) {
#ifdef _WIN32
    return make_native_windows_backend(std::move(config));
#else
    return std::make_unique<AnsiVtBackend>(std::move(config));
#endif
}

} // namespace avui::backend::ansi_vt

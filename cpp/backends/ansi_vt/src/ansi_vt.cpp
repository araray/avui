#include <avui/backend/ansi_vt.hpp>

#include "probe.hpp"

#include <algorithm>
#include <array>
#include <cstdint>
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

// RFC 4648 base64 for the OSC52 clipboard payload (BCK-020): the same
// encoder the MCP transport uses, kept local so the backend target stays
// self-contained.
std::string base64_encode(const std::uint8_t* data, std::size_t size) {
    static constexpr char kAlphabet[] =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string output;
    output.reserve(((size + 2) / 3) * 4);
    for (std::size_t index = 0; index < size; index += 3) {
        const std::uint32_t group =
            (static_cast<std::uint32_t>(data[index]) << 16) |
            (index + 1 < size
                 ? (static_cast<std::uint32_t>(data[index + 1]) << 8)
                 : 0u) |
            (index + 2 < size ? static_cast<std::uint32_t>(data[index + 2])
                              : 0u);
        output.push_back(kAlphabet[(group >> 18) & 63]);
        output.push_back(kAlphabet[(group >> 12) & 63]);
        output.push_back(index + 1 < size ? kAlphabet[(group >> 6) & 63]
                                         : '=');
        output.push_back(index + 2 < size ? kAlphabet[group & 63] : '=');
    }
    return output;
}

void append_mouse_disable(std::string& output) {
    output += "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l";
}

// Ladder rank (D19.1/D19.5): None < X10 < Sgr1006 < ButtonEvent1002
// < AnyMotion1003 < Pixel1016.
int mouse_mode_rank(MouseMode mode) {
    switch (mode) {
    case MouseMode::None: return 0;
    case MouseMode::X10: return 1;
    case MouseMode::Sgr1006: return 2;
    case MouseMode::ButtonEvent1002: return 3;
    case MouseMode::AnyMotion1003: return 4;
    case MouseMode::Pixel1016: return 5;
    }
    return 0;
}

// BCK-019: pixel mouse needs BCK-018's affirmed capabilities.
bool pixel_mouse_affirmed(const CapabilityProfile& profile) {
    return profile.size_capabilities.in_band_resize &&
           profile.size_capabilities.pixel_size.has_value();
}

MouseMode negotiated_mouse(MouseMode requested, MouseMode affirmed,
                           const CapabilityProfile& profile) {
    // Clamp mouse requests to affirmed terminal support (BCK-015/019).
    if (requested == MouseMode::None || affirmed == MouseMode::None) {
        return MouseMode::None;
    }
    if (requested == affirmed) {
        if (requested == MouseMode::Pixel1016 &&
            !pixel_mouse_affirmed(profile)) {
            return MouseMode::Sgr1006;
        }
        return requested;
    }
    if (requested == MouseMode::Pixel1016) {
        // Unaffirmed pixel request degrades to the D19.1 chain below it.
        return affirmed;
    }
    if (requested == MouseMode::ButtonEvent1002 ||
        requested == MouseMode::AnyMotion1003) {
        if (mouse_mode_rank(requested) > mouse_mode_rank(affirmed)) {
            // BCK-015: unaffirmed motion requests clamp to SGR1006 on
            // SGR-capable terminals and never exceed a weaker affirmed mode.
            if (mouse_mode_rank(affirmed) >= mouse_mode_rank(MouseMode::Sgr1006)) {
                return MouseMode::Sgr1006;
            }
            return affirmed;
        }
        return requested;
    }
    return affirmed;
}

InputModes negotiate_modes(const InputModes& requested,
                           const CapabilityProfile& profile,
                           const KeyboardEnhancementPolicy& policy) {
    InputModes effective;
    effective.bracketed_paste =
        requested.bracketed_paste && profile.input.bracketed_paste;
    effective.focus_events =
        requested.focus_events && profile.input.focus_events;
    effective.mouse =
        negotiated_mouse(requested.mouse, profile.input.mouse, profile);
    // BCK-016: the policy's LEGACY downgrade (flags 0) disables
    // enhancement even when the probe affirmed kitty.
    effective.keyboard_enhancement =
        requested.keyboard_enhancement && policy.enabled() &&
        profile.input.keyboard_protocol == KeyboardProtocol::Kitty;
    return effective;
}

// BCK-019: keep SGR pixel decoding aligned with the negotiated mode; the
// backend re-affirms the reported geometry at every negotiation.
void sync_pixel_mouse(input::InputNormalizer& normalizer,
                      const InputModes& effective,
                      const CapabilityProfile& profile) {
    const std::optional<PixelSize> pixel_size =
        profile.size_capabilities.pixel_size;
    if (effective.mouse == MouseMode::Pixel1016 && pixel_size.has_value()) {
        normalizer.configure_pixel_mouse(pixel_size->width, pixel_size->height,
                                        profile.size.width,
                                        profile.size.height);
    } else {
        normalizer.clear_pixel_mouse();
    }
}

// BCK-016: the backend derives the normalizer's associated-text gate from
// the policy once, at construction — policy text disallowed or flag 16
// absent both drop the CSI u text parameter.
input::NormalizerConfig normalizer_with_policy(
    const input::NormalizerConfig& base,
    const KeyboardEnhancementPolicy& policy) {
    input::NormalizerConfig config = base;
    config.kitty_associated_text =
        base.kitty_associated_text && policy.allow_associated_text &&
        (policy.flags & kKittyFlagAssociatedText) != 0;
    return config;
}

} // namespace

AnsiVtBackend::AnsiVtBackend() : AnsiVtBackend(Config{}) {}

AnsiVtBackend::AnsiVtBackend(Config config)
    : config_(std::move(config)),
      terminal_(make_native_terminal_transport(
          config_.allow_terminal_signals)),
      clock_(&owned_clock_),
      emitter_([this] { return ++local_seq_; }, *clock_,
               "backend:" + std::string(terminal_->backend_name())),
      normalizer_(*clock_, emitter_,
                  normalizer_with_policy(config_.normalizer,
                                         config_.keyboard_enhancement_policy)) {
}

AnsiVtBackend::AnsiVtBackend(std::unique_ptr<TerminalTransport> transport,
                             const Clock& clock,
                             std::function<std::uint64_t()> seq_source,
                             Config config)
    : config_(std::move(config)), terminal_(std::move(transport)),
      clock_(&clock),
      emitter_(std::move(seq_source), *clock_,
               terminal_ ? "backend:" + std::string(terminal_->backend_name())
                         : "backend:invalid"),
      normalizer_(*clock_, emitter_,
                  normalizer_with_policy(config_.normalizer,
                                         config_.keyboard_enhancement_policy)) {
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
    // BCK-017: the probe budget never exceeds 100 ms.
    if (config_.probe_timeout_ms > CapabilityProfile::kProbeTimeoutMs) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "probe timeout must stay within the 100 ms budget");
    }
    if (config_.clipboard_write != "off" &&
        config_.clipboard_write != "bounded") {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "clipboard_write must be 'off' or 'bounded'");
    }
    if (config_.max_clipboard_bytes == 0) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "clipboard bound must be positive");
    }
    // BCK-016: the enhancement flags stay inside the kitty bitmask.
    if (config_.keyboard_enhancement_policy.flags < 0 ||
        config_.keyboard_enhancement_policy.flags > kKittyFlagMask) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "keyboard enhancement flags must stay within the "
                           "kitty bitmask");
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
                    profile_.unicode.utf8,
                    // BCK-017: Apple_Terminal chokes on the mode queries;
                    // the caller suppresses them for it.
                    request.env.term_program.value_or("") != "Apple_Terminal");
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
        if (config_.clipboard_write != "bounded") {
            // BCK-020: the OSC52 producer stays off unless the application
            // opts in; the profile then never advertises a clipboard
            // writer, whatever the probe layer affirmed.
            profile_.output.clipboard = ClipboardMode::None;
        }
        if (!profile_.output.cursor_control) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "interactive mode requires cursor addressing");
        }

        // Alternate screen, autowrap off, cursor hidden, known SGR state.
        if (!terminal_->write_all("\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m")) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "terminal setup flush would block");
        }
        if (profile_.size_capabilities.in_band_resize) {
            // BCK-018: the in-band resize enable is one write, only on
            // probe/profile affirmation. SIGWINCH stays primary.
            if (!terminal_->write_all("\x1b[?2048h")) {
                throw BackendError(BackendErrorKind::Fatal, "initialize",
                                   "in-band resize enable would block");
            }
        }
        if (store_live_results && config_.enable_probe_cache &&
            !profile_.terminal.cache_key.empty()) {
            store_probe_cache(cache_path, profile_.terminal.cache_key,
                              request.probes);
        }
        if (!preserved_probe_input.empty()) {
            enqueue(normalizer_.feed(preserved_probe_input).events);
        }
        // The plain-text mirror starts blank at the real acquired size.
        frame_grid_ = blank_frame_grid(profile_.size);
        frame_ops_.clear();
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
            "\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l\x1b[<u"
            "\x1b[?2026l\x1b[?2048l\x1b[?7h\x1b[0m");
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
    frame_ops_.clear();

    if (terminal_ && terminal_->acquired()) {
        bool orderly = true;
        std::string leave = "\x1b[?1049l\x1b[?2004l\x1b[?1004l";
        append_mouse_disable(leave);
        if (input_modes_.keyboard_enhancement) {
            leave += "\x1b[<u";
        }
        leave += "\x1b]8;;\x1b\\\x1b[?2026l\x1b[?2048l\x1b[?7h\x1b[0m";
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
                    "\x1b[?1016l\x1b[<u\x1b[?2026l\x1b[?2048l"
                    "\x1b[?7h\x1b[0m\x1b[?25h");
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

std::vector<std::vector<std::string>>
AnsiVtBackend::blank_frame_grid(Size size) {
    return std::vector<std::vector<std::string>>(
        static_cast<std::size_t>(size.height),
        std::vector<std::string>(
            static_cast<std::size_t>(size.width), " "));
}

void AnsiVtBackend::apply_frame_ops() {
    // Replay one transaction's placements into the plain-text mirror.
    const std::size_t height = frame_grid_.size();
    for (FrameOp& op : frame_ops_) {
        if (op.kind == FrameOp::Kind::Blank) {
            const Rect& clipped = op.blank;
            for (std::int32_t row = clipped.top(); row < clipped.bottom();
                 ++row) {
                if (row < 0 || static_cast<std::size_t>(row) >= height) {
                    continue;
                }
                std::vector<std::string>& line =
                    frame_grid_[static_cast<std::size_t>(row)];
                for (std::int32_t column = clipped.left();
                     column < clipped.right(); ++column) {
                    if (column >= 0 &&
                        static_cast<std::size_t>(column) < line.size()) {
                        line[static_cast<std::size_t>(column)] = " ";
                    }
                }
            }
            continue;
        }
        if (op.row < 0 || static_cast<std::size_t>(op.row) >= height) {
            continue;
        }
        std::vector<std::string>& line =
            frame_grid_[static_cast<std::size_t>(op.row)];
        for (const FramePlacement& placement : op.placements) {
            const std::int32_t column = placement.column;
            if (column < 0 || static_cast<std::size_t>(column) >= line.size()) {
                continue;
            }
            const std::size_t index = static_cast<std::size_t>(column);
            line[index] = placement.grapheme;
            if (placement.width == 2 && index + 1 < line.size()) {
                line[index + 1] = "";
            }
        }
    }
    frame_ops_.clear();
}

std::string AnsiVtBackend::plain_text(
    AnsiVtBackend::TrailingSpacePolicy policy) const {
    std::string out;
    const std::size_t height = frame_grid_.size();
    for (std::size_t y = 0; y < height; ++y) {
        std::string line;
        for (const std::string& grapheme : frame_grid_[y]) {
            if (!grapheme.empty()) {
                line += grapheme;
            }
        }
        if (policy == TrailingSpacePolicy::Trim) {
            const auto pos = line.find_last_not_of(' ');
            line.erase(pos == std::string::npos ? 0 : pos + 1);
        }
        out += line;
        if (y + 1 < height) {
            out += '\n';
        }
    }
    return out;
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
    frame_ops_.clear();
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

std::optional<std::string> AnsiVtBackend::safe_link_id(const Style& style) {
    if (!style.link.has_value() || !style.link->id.has_value()) {
        return std::nullopt;
    }
    const std::string& identifier = *style.link->id;
    if (!profile_.output.hyperlinks ||
        identifier.size() > config_.max_hyperlink_bytes ||
        !safe_osc_payload(identifier)) {
        ++hyperlinks_dropped_;
        return std::nullopt;
    }
    return identifier;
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
    // The OSC 8 id rides the run style (AVUI-REN-002): one uniform id for
    // the whole run, dropped alone when the terminal cannot take it.
    const std::optional<std::string> link_id = safe_link_id(style);
    FrameOp op;
    op.kind = FrameOp::Kind::Paint;
    op.row = at.y;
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
                // OSC 8 open: the params field is always present (an empty
                // id field when none rides), keeping the id-less form
                // byte-identical to the pre-link-id emission.
                std::string open = std::string(kOsc) + "8;";
                if (link_id.has_value()) {
                    open += "id=" + *link_id;
                }
                open += ";" + *link + std::string(kStringTerminator);
                append_output(open);
            }
            current_link = link;
        }
        append_output(cell.grapheme);
        FramePlacement placement;
        placement.column = static_cast<std::int32_t>(column);
        placement.grapheme = cell.grapheme;
        placement.width = cell.width;
        op.placements.push_back(std::move(placement));
    }
    if (current_link.has_value()) {
        append_output(std::string(kOsc) + "8;;" +
                      std::string(kStringTerminator));
    }
    if (!op.placements.empty()) {
        frame_ops_.push_back(std::move(op));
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
    FrameOp op;
    op.kind = FrameOp::Kind::Blank;
    op.blank = clip;
    frame_ops_.push_back(std::move(op));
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

bool AnsiVtBackend::write_clipboard(std::string_view text) {
    // BCK-020 (D19.6): bounded fire-and-forget OSC52 write. The payload is
    // base64 and never larger than the configured byte bound; truncation
    // counts one drop and still writes the bounded prefix. Non-affirming or
    // disabled targets count one drop and return false with zero bytes on
    // the wire. Never fatal, and no read-back query is ever issued.
    require_initialized("write_clipboard");
    if (profile_.output.clipboard != ClipboardMode::Osc52) {
        ++clipboard_dropped_;
        return false;
    }
    std::string_view bounded = text;
    if (bounded.size() > config_.max_clipboard_bytes) {
        // Cut at a UTF-8 sequence boundary so the bounded prefix stays
        // decodable (the safe_title rule).
        std::size_t boundary = config_.max_clipboard_bytes;
        while (boundary > 0 &&
               (static_cast<unsigned char>(bounded[boundary]) & 0xC0) ==
                   0x80) {
            --boundary;
        }
        bounded = bounded.substr(0, boundary);
        ++clipboard_dropped_;
    }
    const std::string sequence =
        std::string(kOsc) + "52;c;" +
        base64_encode(
            reinterpret_cast<const std::uint8_t*>(bounded.data()),
            bounded.size()) +
        std::string(kStringTerminator);
    if (!terminal_->write_all(sequence)) {
        ++clipboard_dropped_;
        return false;
    }
    return true;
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
        frame_ops_.clear();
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
            frame_ops_.clear();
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
        frame_ops_.clear();
        note_recoverable_commit_failure();
        return false;
    }

    consecutive_commit_failures_ = 0;
    ++commits_succeeded_;
    title_dirty_ = false;
    apply_frame_ops();
    return true;
}

InputModes AnsiVtBackend::set_input_modes(const InputModes& requested) {
    require_initialized("set_input_modes");
    const InputModes effective = negotiate_modes(
        requested, profile_, config_.keyboard_enhancement_policy);
    sync_pixel_mouse(normalizer_, effective, profile_);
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
        } else if (effective.mouse == MouseMode::ButtonEvent1002) {
            // BCK-015: the button-event chain.
            output += "\x1b[?1000h\x1b[?1002h\x1b[?1006h";
        } else if (effective.mouse == MouseMode::AnyMotion1003) {
            // BCK-015: the any-motion chain.
            output += "\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h";
        } else if (effective.mouse == MouseMode::Pixel1016) {
            // BCK-019: pixel encoding rides the full D19.1 motion chain;
            // 1016-ignoring terminals degrade to it silently.
            output +=
                "\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h\x1b[?1016h";
        }
    }
    if (effective.keyboard_enhancement !=
        input_modes_.keyboard_enhancement) {
        // Probe-gated kitty push (AVUI-BCK-016): flags 1|8|16 by default,
        // the policy's downgrade selects flags 1 or LEGACY (no push), and
        // the pop stays the protocol's ordered pop.
        output += effective.keyboard_enhancement
                      ? "\x1b[>" +
                            std::to_string(
                                config_.keyboard_enhancement_policy
                                    .push_flags()) +
                            "u"
                      : "\x1b[<u";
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
    const TerminalSuspension suspension =
        terminal_->consume_suspend_notification();
    if (suspension == TerminalSuspension::Stop) {
        // Signal-posed stop (AVUI-PORT-012): restore cooked modes on this
        // thread, hand the process back to the default stop disposition,
        // and let the continue notification drive the renegotiation below
        // on the next pump.
        terminal_->restore_input();
        terminal_->complete_background_stop();
        return;
    }
    if (suspension == TerminalSuspension::Continue) {
        resume_after_terminal_suspension();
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
            // A resize resettles the plain-text mirror to blanks until
            // the next full frame (AVUI-BCK-004).
            frame_grid_ = blank_frame_grid(new_size);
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

void AnsiVtBackend::resume_after_terminal_suspension() {
    // PORT-012: re-enter negotiated modes and request full damage. The
    // transport re-applies raw attributes first; stale held decoder state
    // is dropped so pre-suspend bytes never combine with post-resume
    // input, and the mode rewrite emits the full enable chains again.
    terminal_->reenter_negotiated_input();
    normalizer_.reset();
    const InputModes previous_modes = input_modes_;
    input_modes_ = InputModes{};
    if (previous_modes != InputModes{}) {
        set_input_modes(previous_modes);
    }
    full_damage_requested_ = true;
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

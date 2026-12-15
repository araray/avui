// AVUI input normalization (§5.6.5, AVUI-EVT-004/005) — raw terminal input
// bytes become the normalized, named, typed events of Schema 5.3; widgets
// never interpret raw escape bytes or backend key codes.
//
// Byte-stream based: real backends (M4) feed terminal bytes directly; tests
// and the headless backend may feed either bytes here or pre-normalized
// events via HeadlessBackend::push_event (M1b shape, kept as-is).
//
//   - Escape disambiguation by timeout (default 25 ms, the ESCDELAY of
//     DS:EVT-031): a lone ESC held past the delay is the Esc key; a
//     completed follow-up sequence is a CSI/SS3 function key or an Alt
//     chord. Driven by the injected Clock — fully deterministic under
//     VirtualClock.
//   - Stable named keys via avui/input/keys.hpp; printable input arrives as
//     grapheme-safe UTF-8 `input.text` events (avui::text, §5.3.1).
//   - Bracketed paste (CSI 200~ … CSI 201~): one `input.paste` event with a
//     bounded payload (default cap 1 MiB; excess truncated + flagged).
//   - Mouse: SGR 1006 preferred, X10 (ESC [ M cb cx cy) fallback; motion
//     events coalesce within one feed batch.
//   - EOF/disconnect: `shutdown_requested` — the runtime posts the §4.3.3
//     lifecycle shutdown request on lane 0.
//
// Kitty progressive keyboard enhancement (DS:EVT-032) is negotiated by the
// backend (§5.1.8); this decoder is the documented legacy fallback.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/input/keys.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::input {

struct NormalizerConfig {
    // Escape-disambiguation timeout (AVUI-EVT-004, DS:EVT-031). The runtime
    // seeds this from the ESCDELAY environment value when present.
    std::int64_t esc_delay_ms = 25;
    // Bracketed-paste payload cap (§5.6.5): excess is truncated and flagged,
    // never unbounded (P-7).
    std::size_t paste_cap_bytes = std::size_t{1} << 20; // 1 MiB
    // Bound on a single incomplete escape sequence held in the pending
    // buffer; longer garbage is discarded byte-wise (P-7).
    std::size_t max_sequence_bytes = 64;
    // BCK-016: decode the kitty CSI u associated-text parameter only
    // while the flag-16 push is in force; the backend derives this from
    // its KeyboardEnhancementPolicy before constructing the normalizer.
    bool kitty_associated_text = true;
};

struct NormalizeResult {
    std::vector<Event> events;
    // EOF/disconnect requests a lifecycle shutdown (§5.6.5 → file 03 §4.3.3).
    bool shutdown_requested = false;
};

class InputNormalizer {
  public:
    InputNormalizer(const Clock& clock, EventEmitter emitter,
                    NormalizerConfig config = {})
        : clock_(clock), emitter_(std::move(emitter)), config_(config) {
        if (config_.esc_delay_ms < 0 || config_.max_sequence_bytes == 0) {
            throw std::invalid_argument(
                "avui::input::InputNormalizer: escape bounds are invalid");
        }
    }

    // Feed one chunk of raw input bytes; returns the events decoded so far.
    // An incomplete trailing sequence (or a lone ESC within its delay
    // window) is held until more input, poll_timeouts(), or end_of_input().
    NormalizeResult feed(std::string_view bytes);
    // Resolve held input once the escape delay has elapsed (call on idle or
    // from a scheduler timer armed at esc_deadline_ms()).
    NormalizeResult poll_timeouts();
    // End of input stream: flush held input (a held ESC resolves to Esc),
    // then request shutdown.
    NormalizeResult end_of_input();

    // BCK-019: decode SGR mouse coordinates as pixels clamped to the
    // reported geometry; the backend re-affirms this at every mode
    // negotiation. All four dimensions must be positive integers.
    void configure_pixel_mouse(std::int64_t pixel_width,
                              std::int64_t pixel_height,
                              std::int64_t columns, std::int64_t rows);
    // Return SGR mouse decoding to cell coordinates (BCK-019).
    void clear_pixel_mouse() noexcept;

    // Discard every partially decoded input unit. Managed terminal
    // suspension calls this before reacquisition so a pre-suspend ESC,
    // paste, or UTF-8 prefix can never combine with post-resume bytes.
    void reset() noexcept {
        pending_.clear();
        pending_since_ = -1;
        text_acc_.clear();
        in_paste_ = false;
        paste_buf_.clear();
        paste_received_ = 0;
        paste_truncated_ = false;
        pixel_bounds_.reset();
    }

    // True while a lone ESC or an incomplete sequence is held.
    bool holding() const { return !pending_.empty(); }
    // The clock time at which held input resolves via poll_timeouts();
    // std::nullopt when nothing is held.
    std::optional<std::int64_t> esc_deadline_ms() const;

  private:
    // One decoded unit from the pending buffer.
    struct Step {
        std::size_t consumed = 0; // 0 = need more bytes / hold
        enum class Kind : std::uint8_t {
            Incomplete,
            Key,
            Text, // one code point (grapheme batching happens above)
            PasteStart,
            Mouse,
            Drop, // consumed but produces nothing
        } kind = Kind::Incomplete;
        KeyChord chord;
        char32_t code_point = 0;
        std::string text; // kitty associated text (one or more code points)
        bool repeat = false;
        // Mouse payload fields (SGR 1006 / X10).
        int button = 0;   // raw button/modifier bits
        int x = 0, y = 0; // 0-based cell position
        bool mouse_release = false;
        // BCK-019: 0-based pixel position; -1 when not decoded.
        int pixel_x = -1, pixel_y = -1;
    };

    Step decode_step(std::string_view buf) const;
    Step decode_escape(std::string_view buf) const;
    Step decode_csi(std::string_view buf) const;
    Step decode_kitty(std::string_view params, std::size_t consumed) const;
    Step decode_mouse_sgr(std::string_view buf) const;
    Step decode_mouse_x10(std::string_view buf) const;

    void emit_key(NormalizeResult& out, const KeyChord& chord,
                  bool repeat = false);
    void emit_text(NormalizeResult& out, char32_t cp);
    void flush_text(NormalizeResult& out);
    void emit_mouse(NormalizeResult& out, const Step& step);
    void process(NormalizeResult& out, bool resolve_held);

    const Clock& clock_;
    EventEmitter emitter_;
    NormalizerConfig config_;

    std::string pending_;             // held undecoded bytes
    std::int64_t pending_since_ = -1; // clock ms when the hold began
    std::string text_acc_;            // consecutive printable input (UTF-8)

    bool in_paste_ = false;
    std::string paste_buf_;
    std::size_t paste_received_ = 0; // total bytes before capping
    bool paste_truncated_ = false;

    // BCK-019: reported pixel geometry for SGR pixel decoding; nullopt
    // keeps SGR decoding in cell coordinates.
    struct PixelBounds {
        std::int64_t pixel_width = 0;
        std::int64_t pixel_height = 0;
        std::int64_t columns = 0;
        std::int64_t rows = 0;
    };
    std::optional<PixelBounds> pixel_bounds_;
};

} // namespace avui::input

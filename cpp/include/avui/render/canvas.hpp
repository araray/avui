// AVUI render Canvas + bounded Painter (AVUI-REN-003/004; Table 3.1).
// The Canvas is the backend-neutral 2D grid of Cells produced by painting.
// Widgets paint only through a Painter: a clipped, origin-offset view of the
// Canvas that performs no backend I/O. Out-of-clip writes are dropped and
// counted in production and raise PaintError in strict/development mode
// (AVUI-REN-004).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/core/geometry.hpp>
#include <avui/render/cell.hpp>
#include <avui/text/width.hpp>

namespace avui {

class Canvas {
public:
    explicit Canvas(Size size); // blank-filled

    Size size() const { return size_; }
    bool in_bounds(Point p) const {
        return p.x >= 0 && p.y >= 0 && p.x < size_.width && p.y < size_.height;
    }

    // Bounds-checked cell access.
    const Cell& cell(Point p) const;

    // Composition-time coverage (AVUI-REN-013): a fresh Canvas starts with
    // no covered cells; every explicit set/clear marks the cells it writes.
    // Overlay composition uses this sideband mask to distinguish a painted
    // blank (opaque) from an untouched blank (transparent). It is not part
    // of Canvas equality or the serialized DisplayList.
    bool touched(Point p) const;
    std::optional<Rect> touched_bounds() const;

    // Wide-aware write in canvas coordinates (AVUI-REN-002): painting over
    // either half of an existing wide grapheme clears its full footprint, and
    // writing a width-2 cell writes the lead plus its continuation. A width-2
    // write whose continuation would fall outside the canvas is dropped.
    void set_cell(Point p, Cell c);

    // Reset the whole canvas to blank cells with the given style.
    void clear(const Style& style = Style{});

    // Merge a style over every resolved cell without changing grapheme
    // footprints. Used only for modal dimming during overlay composition.
    void merge_style(const Style& style);

    bool operator==(const Canvas& other) const {
        return size_ == other.size_ && cells_ == other.cells_;
    }
    bool operator!=(const Canvas& other) const { return !(*this == other); }

private:
    Size size_;
    std::vector<Cell> cells_;
    std::vector<bool> touched_;

    std::size_t index_of(Point p) const {
        return static_cast<std::size_t>(p.y) * static_cast<std::size_t>(size_.width) +
               static_cast<std::size_t>(p.x);
    }
    void blank_at(std::size_t index);
    void touch(std::size_t index) { touched_[index] = true; }
};

class PaintError : public Error {
public:
  explicit PaintError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.render_error";
            options.scope = ErrorScope::Widget;
            options.remediation = "Correct the paint operation or render input.";
            return options;
        }()) {}
};

enum class PainterMode : std::uint8_t {
    ClipAndCount,
    Strict,
};

class Painter {
public:
    // clip is in canvas coordinates; the paint origin is clip.origin. The
    // effective clip is intersected with the canvas bounds.
    Painter(Canvas& canvas, Rect clip,
            PainterMode mode = PainterMode::ClipAndCount);

    Point origin() const { return origin_; }
    Rect clip() const { return clip_; } // canvas coordinates, post-clamp
    PainterMode mode() const { return mode_; }

    // All positions below are relative to origin().

    // Write one pre-segmented grapheme of the given display width (1 or 2).
    // Writes whose footprint is not fully inside the clip are dropped and
    // counted. Footprint clearing of existing wide graphemes may blank one
    // cell beyond the clip edge — the anti-ghost rule of AVUI-REN-002 takes
    // precedence over the clip for clearing (never for new content).
    void put(Point rel, std::string grapheme, std::uint8_t width,
             const Style& style);

    // Write display-safe text starting at `rel` (AVUI-TXT-001): the text
    // engine (avui/text) segments UAX #29 grapheme clusters and measures
    // UAX #11 widths under `policy` (unicode.utf8/emoji_wide/
    // ambiguous_width, render.ascii_only). Ill-formed UTF-8 paints as
    // U+FFFD. Zero-width clusters (e.g. a lone combining mark) get their own
    // cell so they stay visible. Untrusted input must be sanitized first
    // (text::sanitize, AVUI-TXT-006) — write_text does not strip escapes.
    void write_text(Point rel, std::string_view utf8, const Style& style,
                    const text::TextPolicy& policy = {});

    // Fill a rect (relative coordinates) with blank cells of the given style.
    void fill(Rect rel, const Style& style);
    // Clear the whole clip to blank cells of the given style.
    void clear(const Style& style = Style{});

    // Content-rect clip chain (AVUI-REN-004, M3e): a painter over the same
    // canvas with the SAME origin and the clip intersected with `clip_rect`
    // (canvas coordinates, intersected again with this painter's clip).
    // Containers use it to confine children to their content rect (scroll
    // viewports, pinned table regions). The sub-painter's drops are counted
    // separately; fold them back with absorb_dropped() so the pipeline's
    // per-frame accounting stays complete.
    Painter sub_painter(Rect clip_rect) const;
    // A bounded painter whose origin is the narrowed clip's top-left. This
    // is the local-coordinate surface handed to Canvas/custom renderers;
    // unlike sub_painter(), point {0,0} addresses the surface itself.
    Painter local_painter(Rect clip_rect) const;
    void absorb_dropped(std::uint64_t n);

    // Production clip-and-count accounting (AVUI-REN-004).
    std::uint64_t dropped_writes() const { return dropped_; }

private:
    Painter(Canvas& canvas, Rect clip, Point origin, PainterMode mode);
    void violation(std::uint64_t count, const char* operation);

    Canvas* canvas_;
    Point origin_;
    Rect clip_;
    PainterMode mode_ = PainterMode::ClipAndCount;
    std::uint64_t dropped_ = 0;
};

} // namespace avui

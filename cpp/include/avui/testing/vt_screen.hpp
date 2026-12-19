// AVUI VT screen projection — the C++ mirror of Python's
// avui.testing.VtScreen: applies AVUI's ANSI/VT output bytes to a
// visible cell canvas so terminal-facing tests can assert what a user
// would actually see. Handles the token families AVUI emits (CSI, OSC,
// two-byte escapes, C0 controls) and retains an incomplete final token,
// exactly like the Python realization.
//
// Text is written only while the alternate screen is active — the same
// deliberate rule as the Python VtScreen: AVUI drives the primary
// screen through the render pipeline, so stray primary-screen text in a
// test stream is dropped rather than corrupting the projection.
//
// Not part of avui_core: the testing component owns this.
#pragma once

#include <cstdint>
#include <string>
#include <string_view>

#include <avui/core/geometry.hpp>
#include <avui/render/canvas.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/width.hpp>

namespace avui::testing {

class VtScreen {
  public:
    explicit VtScreen(Size size, text::TextPolicy text_policy = {});

    VtScreen(const VtScreen&) = delete;
    VtScreen& operator=(const VtScreen&) = delete;

    // Applies complete output tokens and retains an incomplete final
    // token (a trailing escape fragment or a text run not yet followed
    // by a terminator) for the next feed.
    void feed(std::string_view bytes);

    // Currently displayed rows ('\n'-joined, no trailing newline),
    // trailing spaces trimmed — the same projection as
    // HeadlessBackend::plain_text(Trim).
    std::string plain_text() const;

    bool alternate() const { return alternate_; }
    bool cursor_visible() const { return cursor_visible_; }
    Point cursor() const { return cursor_; }
    const Canvas& canvas() const { return canvas_; }

    // The live SGR style state: updated by every complete SGR token fed
    // through the stream (persisting across clear and alternate-screen
    // transitions, exactly like a terminal) and stamped onto every cell
    // text runs paint.
    const Style& style() const { return style_; }

    // Region band extraction (AVUI-TEST-041): the per-band projections of
    // one rectangle, one band per style channel, so a proof can compare a
    // frame's band against an expectation without slicing whole-screen
    // text. `rect` is clipped to the screen; an empty result region
    // yields "". Rows are '\n'-joined, and each code band's tokens are
    // space-separated within a row. Continuation cells are skipped in
    // every band, so each band carries one token per lead cell (a wide
    // grapheme contributes one token for its two-column footprint).
    //
    //   region_text               — visible cell text; each row's trailing
    //                              spaces are trimmed (plain_text's rule);
    //   region_foreground_codes    — per-cell foreground tokens,
    //   region_background_codes    — per-cell background tokens:
    //                              "." default, one hex digit for the 16
    //                              named colors, "i" + two hex digits for the
    //                              256-palette, "r" + six hex digits (rrggbb)
    //                              for truecolor; trailing default tokens are
    //                              trimmed like the text band's spaces;
    //   region_attribute_codes     — per-cell attribute tokens: three
    //                              lowercase hex digits of the AVUI
    //                              attribute bit set ("000".."1ff"); trailing
    //                              "000" tokens are trimmed.
    std::string region_text(Rect rect) const;
    std::string region_foreground_codes(Rect rect) const;
    std::string region_background_codes(Rect rect) const;
    std::string region_attribute_codes(Rect rect) const;

  private:
    void write_text(std::string_view utf8);
    void control_sequence(std::string_view parameters, unsigned char command);
    void reset_canvas();
    Rect clip_to_screen(Rect rect) const;
    std::string region_color_codes(Rect rect, bool foreground) const;

    Canvas canvas_;
    text::TextPolicy text_policy_;
    std::string pending_;
    bool alternate_ = false;
    bool cursor_visible_ = true;
    Point cursor_{};
    Style style_;
};

} // namespace avui::testing

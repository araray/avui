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

  private:
    void write_text(std::string_view utf8);
    void control_sequence(std::string_view parameters, unsigned char command);
    void reset_canvas();

    Canvas canvas_;
    text::TextPolicy text_policy_;
    std::string pending_;
    bool alternate_ = false;
    bool cursor_visible_ = true;
    Point cursor_{};
};

} // namespace avui::testing

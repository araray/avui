// Overlay-stack golden corpus (AVUI-REN-013/014): transparent low overlay,
// modal compose-time dimming, opaque panel content, effective cursor/title,
// and deterministic restoration as layers close.
#include <gtest/gtest.h>

#include <memory>
#include <optional>
#include <string>
#include <utility>

#include "golden_harness.hpp"

namespace avui::golden {
namespace {

class Panel final : public render::Paintable {
  public:
    Panel(Rect rect, std::string text, Style style, Cursor cursor,
          std::string title)
        : rect_(rect), text_(std::move(text)), style_(style), cursor_(cursor),
          title_(std::move(title)) {}

    Size measure(Size available) override { return available; }
    void arrange(Rect final_rect) override { arranged_ = final_rect; }
    void paint(Painter& painter) const override {
        painter.fill(rect_, style_);
        painter.write_text(rect_.origin, text_, style_);
    }
    std::optional<Cursor> cursor_request() const override { return cursor_; }
    std::optional<std::string> title_request() const override { return title_; }

  private:
    Rect rect_;
    std::string text_;
    Style style_;
    Cursor cursor_;
    std::string title_;
    Rect arranged_;
};

TEST(GoldenOverlays, StackModalDimmingCursorAndCloseRestoration) {
    Harness harness({16, 4});

    Style base_style;
    base_style.fg = Color::named(2);
    auto base = std::make_unique<Label>("base-layer", Point{0, 0}, base_style);
    base->set_cursor_request(
        Cursor{Point{1, 0}, CursorShape::Bar, true, false});
    base->set_title_request("base-title");
    harness.mount("base", std::move(base));

    Style notice_style;
    notice_style.attrs = notice_style.attrs.with(Attr::Underline);
    harness.pipeline().mount_overlay(
        "notice", std::make_unique<Label>("notice", Point{1, 2}, notice_style));
    ASSERT_TRUE(harness.render());

    harness.advance_ms(40);
    Style panel_style;
    panel_style.bg = Color::named(4);
    panel_style.attrs = panel_style.attrs.with(Attr::Bold);
    render::OverlayOptions modal;
    modal.modal = true;
    harness.pipeline().mount_overlay(
        "dialog",
        std::make_unique<Panel>(
            Rect{3, 1, 10, 2}, "DIALOG", panel_style,
            Cursor{Point{9, 1}, CursorShape::Underline, true, false},
            "dialog-title"),
        modal);
    ASSERT_TRUE(harness.render());

    harness.advance_ms(40);
    ASSERT_TRUE(harness.pipeline().unmount("dialog"));
    ASSERT_TRUE(harness.render());

    harness.advance_ms(40);
    ASSERT_TRUE(harness.pipeline().unmount("notice"));
    ASSERT_TRUE(harness.render());

    harness.expect_golden("overlay_stack");
}

} // namespace
} // namespace avui::golden

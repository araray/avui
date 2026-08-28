#include <gtest/gtest.h>

#include <cstdint>
#include <limits>
#include <string>

#include <avui/backend/backend.hpp>

#include "windows_input.hpp"

namespace avui::backend::ansi_vt {
namespace {

TEST(WindowsInputTranslator, UnicodeNamedKeysModifiersAndRepeats) {
    WindowsInputTranslator input;
    input.push_key(true, 1, WindowsKey::Other, u'a', 0);
    input.push_key(true, 2, WindowsKey::Up, 0, WindowsControl);
    input.push_key(true, 1, WindowsKey::F1, 0, WindowsShift | WindowsAlt);
    input.push_key(true, 1, WindowsKey::F24, 0, WindowsControl);
    input.push_key(true, 1, WindowsKey::Tab, 0, WindowsShift);
    input.push_key(true, 1, WindowsKey::Enter, 0, WindowsControl);
    input.push_key(true, 1, WindowsKey::Space, 0, WindowsControl);
    input.push_key(true, 1, WindowsKey::Space, 0, WindowsAlt | WindowsControl);
    std::string expected = "a\x1b[1;5A\x1b[1;5A\x1b[1;4P\x1b[38;5~\x1b[Z"
                           "\x1b[57345;5u";
    expected.push_back('\0');
    expected += '\x1b';
    expected.push_back('\0');
    EXPECT_EQ(input.take(4096), expected);
    EXPECT_FALSE(input.has_bytes());
}

TEST(WindowsInputTranslator, SurrogatePairsAltGrAndMalformedUtf16) {
    WindowsInputTranslator input;
    input.push_key(true, 1, WindowsKey::Other, 0xD83D, 0);
    input.push_key(true, 1, WindowsKey::Other, 0xDE00, 0);
    input.push_key(true, 1, WindowsKey::Other, u'é',
                   WindowsAlt | WindowsControl | WindowsAltGr);
    input.push_key(true, 1, WindowsKey::Other, 0xD800, 0);
    input.push_key(true, 1, WindowsKey::Left, 0, 0);
    EXPECT_EQ(input.take(4096), "😀é�\x1b[D");
}

TEST(WindowsInputTranslator, MouseFocusAndResizeAreModeGated) {
    WindowsInputTranslator input;
    input.push_mouse(WindowsMouseEvent::Button, 4, 2, WindowsMouseLeft, 0,
                     WindowsControl);
    input.push_focus(true);
    EXPECT_FALSE(input.has_bytes());

    input.set_modes(true, MouseMode::Sgr1006);
    input.push_mouse(WindowsMouseEvent::Button, 4, 2, WindowsMouseLeft, 0,
                     WindowsControl);
    input.push_mouse(WindowsMouseEvent::Move, 5, 2, WindowsMouseLeft, 0,
                     WindowsShift);
    input.push_mouse(WindowsMouseEvent::Button, 5, 2, 0, 0, WindowsControl);
    input.push_mouse(WindowsMouseEvent::WheelVertical, 5, 2, WindowsMouseLeft,
                     120, 0);
    input.push_mouse(WindowsMouseEvent::WheelHorizontal, 5, 2, WindowsMouseLeft,
                     -120, WindowsAlt);
    input.push_focus(true);
    input.push_focus(false);
    input.push_resize();
    EXPECT_EQ(input.take(4096), "\x1b[<16;5;3M\x1b[<36;6;3M\x1b[<16;6;3m"
                                "\x1b[<64;6;3M\x1b[<74;6;3M\x1b[I\x1b[O");
    EXPECT_TRUE(input.take_resize());
    EXPECT_FALSE(input.take_resize());
}

TEST(WindowsInputTranslator, BufferAndReadChunksAreBounded) {
    WindowsInputTranslator input;
    input.push_key(true, std::numeric_limits<std::uint16_t>::max(),
                   WindowsKey::Up, 0, 0);
    EXPECT_LE(input.take(WindowsInputTranslator::kMaxBufferedBytes).size(),
              WindowsInputTranslator::kMaxBufferedBytes);
    EXPECT_GT(input.dropped_bytes(), 0u);
    EXPECT_THROW(input.take(0), BackendError);
}

} // namespace
} // namespace avui::backend::ansi_vt

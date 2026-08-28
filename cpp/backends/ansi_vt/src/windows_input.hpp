// Platform-neutral translation of Windows Console input records into the VT
// byte stream consumed by AVUI's shared InputNormalizer. This internal seam
// keeps Win32 key codes and INPUT_RECORD out of every public API.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>

#include <avui/backend/capabilities.hpp>

namespace avui::backend::ansi_vt {

enum class WindowsKey : std::uint8_t {
    Other,
    Up,
    Down,
    Right,
    Left,
    Home,
    End,
    Insert,
    Delete,
    PageUp,
    PageDown,
    F1,
    F2,
    F3,
    F4,
    F5,
    F6,
    F7,
    F8,
    F9,
    F10,
    F11,
    F12,
    F13,
    F14,
    F15,
    F16,
    F17,
    F18,
    F19,
    F20,
    F21,
    F22,
    F23,
    F24,
    Tab,
    Enter,
    Backspace,
    Escape,
    Space,
};

enum WindowsModifier : std::uint8_t {
    WindowsShift = 1U << 0,
    WindowsAlt = 1U << 1,
    WindowsControl = 1U << 2,
    WindowsAltGr = 1U << 3,
};

enum WindowsMouseButton : std::uint8_t {
    WindowsMouseLeft = 1U << 0,
    WindowsMouseMiddle = 1U << 1,
    WindowsMouseRight = 1U << 2,
};

enum class WindowsMouseEvent : std::uint8_t {
    Button,
    Move,
    WheelVertical,
    WheelHorizontal,
};

class WindowsInputTranslator {
public:
    static constexpr std::size_t kMaxBufferedBytes = 64 * 1024;

    void set_modes(bool focus_events, MouseMode mouse);
    void push_key(bool down, std::uint16_t repeat, WindowsKey key,
                  char16_t utf16, std::uint8_t modifiers);
    // x/y are zero-based coordinates relative to the visible console window.
    void push_mouse(WindowsMouseEvent event, std::int32_t x, std::int32_t y,
                    std::uint8_t buttons, std::int32_t wheel_delta,
                    std::uint8_t modifiers);
    void push_focus(bool focused);
    void push_resize() noexcept { resize_pending_ = true; }

    bool has_bytes() const noexcept { return !pending_.empty(); }
    bool has_resize() const noexcept { return resize_pending_; }
    std::string take(std::size_t max_bytes);
    bool take_resize() noexcept;
    std::uint64_t dropped_bytes() const noexcept { return dropped_bytes_; }

private:
    void append(std::string_view bytes, unsigned repetitions = 1);
    void append_code_point(char32_t code_point, unsigned repetitions, bool alt);
    void flush_unpaired_surrogate();
    bool append_named_key(WindowsKey key, std::uint16_t repeat,
                          std::uint8_t modifiers);

    bool focus_events_ = false;
    MouseMode mouse_mode_ = MouseMode::None;
    std::uint8_t previous_mouse_buttons_ = 0;
    char16_t pending_high_surrogate_ = 0;
    bool resize_pending_ = false;
    std::string pending_;
    std::uint64_t dropped_bytes_ = 0;
};

} // namespace avui::backend::ansi_vt

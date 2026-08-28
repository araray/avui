#include "windows_input.hpp"

#include <algorithm>
#include <string_view>
#include <utility>

#include <avui/backend/backend.hpp>
#include <avui/text/utf8.hpp>

namespace avui::backend::ansi_vt {
namespace {

bool high_surrogate(char16_t value) {
    return value >= 0xD800 && value <= 0xDBFF;
}

bool low_surrogate(char16_t value) {
    return value >= 0xDC00 && value <= 0xDFFF;
}

char32_t combine_surrogates(char16_t high, char16_t low) {
    return 0x10000 + ((static_cast<char32_t>(high) - 0xD800) << 10) +
           (static_cast<char32_t>(low) - 0xDC00);
}

int modifier_parameter(std::uint8_t modifiers) {
    int encoded = 1;
    if ((modifiers & WindowsShift) != 0) {
        encoded += 1;
    }
    if ((modifiers & WindowsAlt) != 0) {
        encoded += 2;
    }
    if ((modifiers & WindowsControl) != 0) {
        encoded += 4;
    }
    return encoded;
}

int mouse_modifier_bits(std::uint8_t modifiers) {
    int bits = 0;
    if ((modifiers & WindowsShift) != 0) {
        bits |= 4;
    }
    if ((modifiers & WindowsAlt) != 0) {
        bits |= 8;
    }
    if ((modifiers & WindowsControl) != 0) {
        bits |= 16;
    }
    return bits;
}

int mouse_button_code(std::uint8_t buttons) {
    if ((buttons & WindowsMouseLeft) != 0) {
        return 0;
    }
    if ((buttons & WindowsMouseMiddle) != 0) {
        return 1;
    }
    if ((buttons & WindowsMouseRight) != 0) {
        return 2;
    }
    return 3;
}

std::uint8_t changed_button(std::uint8_t changed) {
    for (const std::uint8_t candidate :
         {WindowsMouseLeft, WindowsMouseMiddle, WindowsMouseRight}) {
        if ((changed & candidate) != 0) {
            return candidate;
        }
    }
    return 0;
}

int button_code_for_bit(std::uint8_t button) {
    if (button == WindowsMouseLeft) {
        return 0;
    }
    if (button == WindowsMouseMiddle) {
        return 1;
    }
    if (button == WindowsMouseRight) {
        return 2;
    }
    return 3;
}

} // namespace

void WindowsInputTranslator::set_modes(bool focus_events, MouseMode mouse) {
    focus_events_ = focus_events;
    if (mouse != mouse_mode_) {
        previous_mouse_buttons_ = 0;
    }
    mouse_mode_ = mouse;
}

void WindowsInputTranslator::append(std::string_view bytes,
                                    unsigned repetitions) {
    for (unsigned repeat = 0; repeat < repetitions; ++repeat) {
        const std::size_t room = kMaxBufferedBytes - pending_.size();
        if (bytes.size() > room) {
            dropped_bytes_ += bytes.size() * (repetitions - repeat);
            return;
        }
        pending_.append(bytes.data(), bytes.size());
    }
}

void WindowsInputTranslator::append_code_point(char32_t code_point,
                                               unsigned repetitions, bool alt) {
    std::string bytes;
    text::encode_one(code_point, bytes);
    if (alt) {
        bytes.insert(bytes.begin(), '\x1b');
    }
    append(bytes, repetitions);
}

void WindowsInputTranslator::flush_unpaired_surrogate() {
    if (pending_high_surrogate_ != 0) {
        append_code_point(0xFFFD, 1, false);
        pending_high_surrogate_ = 0;
    }
}

bool WindowsInputTranslator::append_named_key(WindowsKey key,
                                              std::uint16_t repeat,
                                              std::uint8_t modifiers) {
    const int encoded = modifier_parameter(modifiers);
    const auto csi_letter = [&](char final) {
        if (encoded == 1) {
            append(std::string("\x1b[") + final, repeat);
        } else {
            append("\x1b[1;" + std::to_string(encoded) + final, repeat);
        }
    };
    const auto csi_tilde = [&](int code) {
        std::string sequence = "\x1b[" + std::to_string(code);
        if (encoded != 1) {
            sequence += ";" + std::to_string(encoded);
        }
        sequence.push_back('~');
        append(sequence, repeat);
    };
    const auto kitty_functional = [&](int code) {
        append("\x1b[" + std::to_string(code) + ";" + std::to_string(encoded) +
                   "u",
               repeat);
    };

    switch (key) {
    case WindowsKey::Up: csi_letter('A'); return true;
    case WindowsKey::Down: csi_letter('B'); return true;
    case WindowsKey::Right: csi_letter('C'); return true;
    case WindowsKey::Left: csi_letter('D'); return true;
    case WindowsKey::Home: csi_letter('H'); return true;
    case WindowsKey::End: csi_letter('F'); return true;
    case WindowsKey::Insert: csi_tilde(2); return true;
    case WindowsKey::Delete: csi_tilde(3); return true;
    case WindowsKey::PageUp: csi_tilde(5); return true;
    case WindowsKey::PageDown: csi_tilde(6); return true;
    case WindowsKey::F1:
    case WindowsKey::F2:
    case WindowsKey::F3:
    case WindowsKey::F4: {
        const char final = static_cast<char>('P' + static_cast<int>(key) -
                                             static_cast<int>(WindowsKey::F1));
        if (encoded == 1) {
            append(std::string("\x1bO") + final, repeat);
        } else {
            append("\x1b[1;" + std::to_string(encoded) + final, repeat);
        }
        return true;
    }
    case WindowsKey::F5: csi_tilde(15); return true;
    case WindowsKey::F6: csi_tilde(17); return true;
    case WindowsKey::F7: csi_tilde(18); return true;
    case WindowsKey::F8: csi_tilde(19); return true;
    case WindowsKey::F9: csi_tilde(20); return true;
    case WindowsKey::F10: csi_tilde(21); return true;
    case WindowsKey::F11: csi_tilde(23); return true;
    case WindowsKey::F12: csi_tilde(24); return true;
    case WindowsKey::F13: csi_tilde(25); return true;
    case WindowsKey::F14: csi_tilde(26); return true;
    case WindowsKey::F15: csi_tilde(28); return true;
    case WindowsKey::F16: csi_tilde(29); return true;
    case WindowsKey::F17: csi_tilde(31); return true;
    case WindowsKey::F18: csi_tilde(32); return true;
    case WindowsKey::F19: csi_tilde(33); return true;
    case WindowsKey::F20: csi_tilde(34); return true;
    case WindowsKey::F21: csi_tilde(35); return true;
    case WindowsKey::F22: csi_tilde(36); return true;
    case WindowsKey::F23: csi_tilde(37); return true;
    case WindowsKey::F24: csi_tilde(38); return true;
    case WindowsKey::Tab:
        if (encoded == 1) {
            append("\t", repeat);
        } else if (modifiers == WindowsShift) {
            append("\x1b[Z", repeat);
        } else {
            kitty_functional(57346);
        }
        return true;
    case WindowsKey::Enter:
        if (encoded == 1) {
            append("\r", repeat);
        } else {
            kitty_functional(57345);
        }
        return true;
    case WindowsKey::Backspace:
        if (encoded == 1) {
            append("\x7f", repeat);
        } else {
            kitty_functional(57347);
        }
        return true;
    case WindowsKey::Escape:
        if (encoded == 1) {
            append("\x1b", repeat);
        } else {
            kitty_functional(57344);
        }
        return true;
    default: return false;
    }
}

void WindowsInputTranslator::push_key(bool down, std::uint16_t repeat,
                                      WindowsKey key, char16_t utf16,
                                      std::uint8_t modifiers) {
    if (!down || repeat == 0) {
        return;
    }
    if (pending_high_surrogate_ != 0 && !low_surrogate(utf16)) {
        flush_unpaired_surrogate();
    }
    if (append_named_key(key, repeat, modifiers)) {
        return;
    }
    const bool alt =
        (modifiers & WindowsAlt) != 0 && (modifiers & WindowsAltGr) == 0;
    if (utf16 == 0) {
        if (key == WindowsKey::Space && (modifiers & WindowsControl) != 0) {
            append_code_point(0, repeat, alt);
        }
        return;
    }

    if (high_surrogate(utf16)) {
        pending_high_surrogate_ = utf16;
        return;
    }
    if (low_surrogate(utf16)) {
        if (pending_high_surrogate_ != 0) {
            const char32_t point =
                combine_surrogates(pending_high_surrogate_, utf16);
            pending_high_surrogate_ = 0;
            append_code_point(point, repeat, alt);
        } else {
            append_code_point(0xFFFD, repeat, alt);
        }
        return;
    }
    append_code_point(static_cast<char32_t>(utf16), repeat, alt);
}

void WindowsInputTranslator::push_mouse(WindowsMouseEvent event, std::int32_t x,
                                        std::int32_t y, std::uint8_t buttons,
                                        std::int32_t wheel_delta,
                                        std::uint8_t modifiers) {
    const std::uint8_t previous = previous_mouse_buttons_;
    previous_mouse_buttons_ = buttons;
    if (mouse_mode_ == MouseMode::None) {
        return;
    }

    int button = 3;
    bool release = false;
    switch (event) {
    case WindowsMouseEvent::WheelVertical:
        button = wheel_delta >= 0 ? 64 : 65;
        break;
    case WindowsMouseEvent::WheelHorizontal:
        button = wheel_delta >= 0 ? 67 : 66;
        break;
    case WindowsMouseEvent::Move:
        button = 32 + mouse_button_code(buttons);
        break;
    case WindowsMouseEvent::Button: {
        const std::uint8_t changed = changed_button(previous ^ buttons);
        if (changed == 0) {
            return;
        }
        button = button_code_for_bit(changed);
        release = (buttons & changed) == 0;
        break;
    }
    }
    button += mouse_modifier_bits(modifiers);
    std::string sequence = "\x1b[<" + std::to_string(button) + ";" +
                           std::to_string(std::max<std::int32_t>(x, 0) + 1) +
                           ";" +
                           std::to_string(std::max<std::int32_t>(y, 0) + 1);
    sequence.push_back(release ? 'm' : 'M');
    append(sequence);
}

void WindowsInputTranslator::push_focus(bool focused) {
    if (focus_events_) {
        append(focused ? "\x1b[I" : "\x1b[O");
    }
}

std::string WindowsInputTranslator::take(std::size_t max_bytes) {
    if (max_bytes == 0) {
        throw BackendError(BackendErrorKind::Fatal, "read",
                           "input chunk bound must be positive");
    }
    const std::size_t count = std::min(max_bytes, pending_.size());
    std::string bytes = pending_.substr(0, count);
    pending_.erase(0, count);
    return bytes;
}

bool WindowsInputTranslator::take_resize() noexcept {
    return std::exchange(resize_pending_, false);
}

} // namespace avui::backend::ansi_vt

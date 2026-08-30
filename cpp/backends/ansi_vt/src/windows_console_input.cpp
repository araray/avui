#include "windows_console_input.hpp"

#include "windows_tiered.hpp"

#include <algorithm>
#include <array>
#include <limits>
#include <mutex>
#include <string>
#include <string_view>

#include <avui/backend/backend.hpp>

namespace avui::backend::ansi_vt {
namespace {

constexpr DWORD kMaxInputRecordsPerRead = 64;
constexpr LONG kMaxPendingControlNotifications = 64;

std::mutex g_console_mutex;
bool g_console_acquired = false;
PVOID volatile g_control_event = nullptr;
volatile LONG g_interrupt_controls = 0;
volatile LONG g_quit_controls = 0;

void increment_control_counter(volatile LONG* counter) noexcept {
    LONG current = ::InterlockedCompareExchange(counter, 0, 0);
    while (current < kMaxPendingControlNotifications) {
        const LONG observed =
            ::InterlockedCompareExchange(counter, current + 1, current);
        if (observed == current) {
            return;
        }
        current = observed;
    }
}

BOOL WINAPI console_control_handler(DWORD control) {
    if (control != CTRL_C_EVENT && control != CTRL_BREAK_EVENT) {
        return FALSE;
    }
    if (control == CTRL_C_EVENT) {
        increment_control_counter(&g_interrupt_controls);
    } else {
        increment_control_counter(&g_quit_controls);
    }
    const HANDLE event = static_cast<HANDLE>(::InterlockedCompareExchangePointer(
        &g_control_event, nullptr, nullptr));
    if (event != nullptr) {
        (void)::SetEvent(event);
    }
    return TRUE;
}

std::uint64_t saturating_add(std::uint64_t left, std::uint64_t right) noexcept {
    return right > std::numeric_limits<std::uint64_t>::max() - left
               ? std::numeric_limits<std::uint64_t>::max()
               : left + right;
}

std::string error_detail(std::string_view context,
                         DWORD code = ::GetLastError()) {
    return std::string(context) + " failed (Win32 error " +
           std::to_string(code) + ")";
}

WindowsKey translate_key(WORD key) {
    switch (key) {
    case VK_UP: return WindowsKey::Up;
    case VK_DOWN: return WindowsKey::Down;
    case VK_RIGHT: return WindowsKey::Right;
    case VK_LEFT: return WindowsKey::Left;
    case VK_HOME: return WindowsKey::Home;
    case VK_END: return WindowsKey::End;
    case VK_INSERT: return WindowsKey::Insert;
    case VK_DELETE: return WindowsKey::Delete;
    case VK_PRIOR: return WindowsKey::PageUp;
    case VK_NEXT: return WindowsKey::PageDown;
    case VK_F1: return WindowsKey::F1;
    case VK_F2: return WindowsKey::F2;
    case VK_F3: return WindowsKey::F3;
    case VK_F4: return WindowsKey::F4;
    case VK_F5: return WindowsKey::F5;
    case VK_F6: return WindowsKey::F6;
    case VK_F7: return WindowsKey::F7;
    case VK_F8: return WindowsKey::F8;
    case VK_F9: return WindowsKey::F9;
    case VK_F10: return WindowsKey::F10;
    case VK_F11: return WindowsKey::F11;
    case VK_F12: return WindowsKey::F12;
    case VK_F13: return WindowsKey::F13;
    case VK_F14: return WindowsKey::F14;
    case VK_F15: return WindowsKey::F15;
    case VK_F16: return WindowsKey::F16;
    case VK_F17: return WindowsKey::F17;
    case VK_F18: return WindowsKey::F18;
    case VK_F19: return WindowsKey::F19;
    case VK_F20: return WindowsKey::F20;
    case VK_F21: return WindowsKey::F21;
    case VK_F22: return WindowsKey::F22;
    case VK_F23: return WindowsKey::F23;
    case VK_F24: return WindowsKey::F24;
    case VK_TAB: return WindowsKey::Tab;
    case VK_RETURN: return WindowsKey::Enter;
    case VK_BACK: return WindowsKey::Backspace;
    case VK_ESCAPE: return WindowsKey::Escape;
    case VK_SPACE: return WindowsKey::Space;
    default: return WindowsKey::Other;
    }
}

std::uint8_t translate_modifiers(DWORD state) {
    std::uint8_t modifiers = 0;
    if ((state & SHIFT_PRESSED) != 0) {
        modifiers |= WindowsShift;
    }
    if ((state & (LEFT_ALT_PRESSED | RIGHT_ALT_PRESSED)) != 0) {
        modifiers |= WindowsAlt;
    }
    if ((state & (LEFT_CTRL_PRESSED | RIGHT_CTRL_PRESSED)) != 0) {
        modifiers |= WindowsControl;
    }
    if ((state & RIGHT_ALT_PRESSED) != 0 && (state & LEFT_CTRL_PRESSED) != 0) {
        modifiers |= WindowsAltGr;
    }
    return modifiers;
}

std::uint8_t translate_buttons(DWORD state) {
    std::uint8_t buttons = 0;
    if ((state & FROM_LEFT_1ST_BUTTON_PRESSED) != 0) {
        buttons |= WindowsMouseLeft;
    }
    if ((state & FROM_LEFT_2ND_BUTTON_PRESSED) != 0) {
        buttons |= WindowsMouseMiddle;
    }
    if ((state & RIGHTMOST_BUTTON_PRESSED) != 0) {
        buttons |= WindowsMouseRight;
    }
    return buttons;
}

WindowsMouseEvent translate_mouse_event(DWORD flags) {
    if ((flags & MOUSE_WHEELED) != 0) {
        return WindowsMouseEvent::WheelVertical;
    }
    if ((flags & MOUSE_HWHEELED) != 0) {
        return WindowsMouseEvent::WheelHorizontal;
    }
    if ((flags & MOUSE_MOVED) != 0) {
        return WindowsMouseEvent::Move;
    }
    return WindowsMouseEvent::Button;
}

} // namespace

void WindowsConsoleReservation::acquire() {
    if (held_) {
        return;
    }
    std::lock_guard<std::mutex> lock(g_console_mutex);
    if (g_console_acquired) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "Windows Console is already acquired");
    }
    g_console_acquired = true;
    held_ = true;
}

void WindowsConsoleReservation::release() noexcept {
    if (!held_) {
        return;
    }
    std::lock_guard<std::mutex> lock(g_console_mutex);
    g_console_acquired = false;
    held_ = false;
}

void WindowsConsoleInput::acquire(HANDLE input, HANDLE output,
                                  bool virtual_terminal) {
    if (acquired_) {
        return;
    }
    input_ = input;
    output_ = output;
    if (input_ == nullptr || input_ == INVALID_HANDLE_VALUE ||
        output_ == nullptr || output_ == INVALID_HANDLE_VALUE ||
        !::GetConsoleMode(input_, &saved_mode_)) {
        input_ = nullptr;
        output_ = nullptr;
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "standard input must be a Windows Console handle");
    }

    try {
        if (virtual_terminal) {
            saved_code_page_ = ::GetConsoleCP();
            if (saved_code_page_ == 0) {
                throw WindowsVtUnavailableError(
                    error_detail("console input code-page query"));
            }
            if (!::SetConsoleCP(CP_UTF8)) {
                throw WindowsVtUnavailableError(
                    error_detail("UTF-8 input mode"));
            }
            code_page_changed_ = true;
        }

        DWORD mode = saved_mode_ | ENABLE_EXTENDED_FLAGS | ENABLE_WINDOW_INPUT |
                     ENABLE_MOUSE_INPUT;
        if (virtual_terminal) {
            mode |= ENABLE_VIRTUAL_TERMINAL_INPUT;
        } else {
            mode &= ~ENABLE_VIRTUAL_TERMINAL_INPUT;
        }
        mode &=
            ~(ENABLE_ECHO_INPUT | ENABLE_LINE_INPUT | ENABLE_PROCESSED_INPUT |
              ENABLE_QUICK_EDIT_MODE | ENABLE_INSERT_MODE);
        if (!::SetConsoleMode(input_, mode)) {
            if (virtual_terminal) {
                throw WindowsVtUnavailableError(
                    "Windows Console virtual-terminal input is unavailable");
            }
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console input mode"));
        }
        mode_changed_ = true;

        control_event_ = ::CreateEventW(nullptr, TRUE, FALSE, nullptr);
        if (control_event_ == nullptr) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("Console control event create"));
        }
        (void)::InterlockedExchange(&g_interrupt_controls, 0);
        (void)::InterlockedExchange(&g_quit_controls, 0);
        (void)::InterlockedExchangePointer(&g_control_event, control_event_);
        if (!::SetConsoleCtrlHandler(console_control_handler, TRUE)) {
            (void)::InterlockedExchangePointer(&g_control_event, nullptr);
            throw BackendError(
                BackendErrorKind::Fatal, "initialize",
                error_detail("Console control handler install"));
        }
        control_handler_installed_ = true;
        acquired_ = true;
    } catch (...) {
        restore();
        input_ = nullptr;
        output_ = nullptr;
        throw;
    }
}

void WindowsConsoleInput::restore() noexcept {
    if (control_handler_installed_) {
        (void)::SetConsoleCtrlHandler(console_control_handler, FALSE);
        control_handler_installed_ = false;
    }
    (void)::InterlockedExchangePointer(&g_control_event, nullptr);
    (void)::InterlockedExchange(&g_interrupt_controls, 0);
    (void)::InterlockedExchange(&g_quit_controls, 0);
    if (control_event_ != nullptr) {
        (void)::CloseHandle(control_event_);
        control_event_ = nullptr;
    }
    if (mode_changed_) {
        (void)::SetConsoleMode(input_, saved_mode_);
        mode_changed_ = false;
    }
    if (code_page_changed_) {
        (void)::SetConsoleCP(saved_code_page_);
        code_page_changed_ = false;
    }
}

void WindowsConsoleInput::release() noexcept {
    restore();
    retained_input_bytes_dropped_ = saturating_add(
        retained_input_bytes_dropped_, translator_.dropped_bytes());
    translator_ = WindowsInputTranslator{};
    acquired_ = false;
    input_ = nullptr;
    output_ = nullptr;
}

void WindowsConsoleInput::require_acquired(const char* operation) const {
    if (!acquired_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "Windows Console input is not acquired");
    }
}

CONSOLE_SCREEN_BUFFER_INFO
WindowsConsoleInput::screen_info(const char* operation) const {
    CONSOLE_SCREEN_BUFFER_INFO info{};
    if (!::GetConsoleScreenBufferInfo(output_, &info)) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           error_detail("console screen query"));
    }
    return info;
}

void WindowsConsoleInput::consume_record(const INPUT_RECORD& record) {
    switch (record.EventType) {
    case KEY_EVENT: {
        const KEY_EVENT_RECORD& key = record.Event.KeyEvent;
        translator_.push_key(key.bKeyDown != FALSE, key.wRepeatCount,
                             translate_key(key.wVirtualKeyCode),
                             static_cast<char16_t>(key.uChar.UnicodeChar),
                             translate_modifiers(key.dwControlKeyState));
        break;
    }
    case MOUSE_EVENT: {
        const MOUSE_EVENT_RECORD& mouse = record.Event.MouseEvent;
        const CONSOLE_SCREEN_BUFFER_INFO info = screen_info("read");
        translator_.push_mouse(
            translate_mouse_event(mouse.dwEventFlags),
            static_cast<std::int32_t>(mouse.dwMousePosition.X) -
                info.srWindow.Left,
            static_cast<std::int32_t>(mouse.dwMousePosition.Y) -
                info.srWindow.Top,
            translate_buttons(mouse.dwButtonState),
            static_cast<SHORT>(HIWORD(mouse.dwButtonState)),
            translate_modifiers(mouse.dwControlKeyState));
        break;
    }
    case WINDOW_BUFFER_SIZE_EVENT: translator_.push_resize(); break;
    case FOCUS_EVENT:
        translator_.push_focus(record.Event.FocusEvent.bSetFocus != FALSE);
        break;
    default: break;
    }
}

ReadResult WindowsConsoleInput::read(std::size_t max_bytes) {
    require_acquired("read");
    if (max_bytes == 0) {
        throw BackendError(BackendErrorKind::Fatal, "read",
                           "input chunk bound must be positive");
    }
    if (translator_.has_bytes()) {
        return ReadResult{ReadStatus::Data, translator_.take(max_bytes)};
    }

    DWORD available = 0;
    if (!::GetNumberOfConsoleInputEvents(input_, &available)) {
        throw BackendError(BackendErrorKind::Fatal, "read",
                           error_detail("console input count"));
    }
    if (available == 0) {
        return ReadResult{ReadStatus::WouldBlock, {}};
    }

    std::array<INPUT_RECORD, kMaxInputRecordsPerRead> records{};
    DWORD received = 0;
    const DWORD wanted = std::min<DWORD>(available, records.size());
    if (!::ReadConsoleInputW(input_, records.data(), wanted, &received)) {
        throw BackendError(BackendErrorKind::Fatal, "read",
                           error_detail("console input read"));
    }
    for (DWORD index = 0; index < received; ++index) {
        consume_record(records[index]);
    }
    return translator_.has_bytes()
               ? ReadResult{ReadStatus::Data, translator_.take(max_bytes)}
               : ReadResult{ReadStatus::WouldBlock, {}};
}

bool WindowsConsoleInput::wait(std::int64_t timeout_ms, bool include_resize) {
    require_acquired("wait_for_event");
    if (timeout_ms < 0) {
        throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                           "input wait timeout must not be negative");
    }
    if (translator_.has_bytes() ||
        (include_resize && translator_.has_resize()) ||
        (include_resize && (::InterlockedCompareExchange(
                                &g_interrupt_controls, 0, 0) > 0 ||
                            ::InterlockedCompareExchange(&g_quit_controls, 0,
                                                         0) > 0))) {
        return true;
    }
    const DWORD bounded = static_cast<DWORD>(std::min<std::int64_t>(
        timeout_ms, static_cast<std::int64_t>(INFINITE - 1)));
    HANDLE handles[2] = {input_, control_event_};
    const DWORD count = include_resize && control_event_ != nullptr ? 2U : 1U;
    const DWORD result = ::WaitForMultipleObjects(count, handles, FALSE, bounded);
    if (result >= WAIT_OBJECT_0 && result < WAIT_OBJECT_0 + count) {
        return true;
    }
    if (result == WAIT_TIMEOUT) {
        return false;
    }
    throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                       error_detail("console input wait"));
}

bool WindowsConsoleInput::consume_resize_notification() {
    require_acquired("resize");
    return translator_.take_resize();
}

TerminalControl WindowsConsoleInput::consume_control_notification() {
    require_acquired("control signal");
    TerminalControl selected = TerminalControl::None;
    if (::InterlockedCompareExchange(&g_interrupt_controls, 0, 0) > 0) {
        (void)::InterlockedDecrement(&g_interrupt_controls);
        selected = TerminalControl::Interrupt;
    } else if (::InterlockedCompareExchange(&g_quit_controls, 0, 0) > 0) {
        (void)::InterlockedDecrement(&g_quit_controls);
        selected = TerminalControl::Quit;
    }
    if (::InterlockedCompareExchange(&g_interrupt_controls, 0, 0) == 0 &&
        ::InterlockedCompareExchange(&g_quit_controls, 0, 0) == 0 &&
        control_event_ != nullptr) {
        (void)::ResetEvent(control_event_);
        if (::InterlockedCompareExchange(&g_interrupt_controls, 0, 0) > 0 ||
            ::InterlockedCompareExchange(&g_quit_controls, 0, 0) > 0) {
            (void)::SetEvent(control_event_);
        }
    }
    return selected;
}

void WindowsConsoleInput::input_modes_changed(bool focus_events,
                                              MouseMode mouse) {
    translator_.set_modes(focus_events, mouse);
}

std::uint64_t WindowsConsoleInput::input_bytes_dropped() const noexcept {
    return saturating_add(retained_input_bytes_dropped_,
                          translator_.dropped_bytes());
}

} // namespace avui::backend::ansi_vt

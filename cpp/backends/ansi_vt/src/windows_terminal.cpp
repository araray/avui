// Native Windows Console transport for the preferred AVUI-BCK-009 VT tier.
// Win32 handles and constants remain confined to this terminal target.
#if !defined(_WIN32_WINNT) || _WIN32_WINNT < 0x0A00
#undef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <avui/backend/ansi_vt/transport.hpp>

#include "windows_input.hpp"

#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <mutex>
#include <string>
#include <string_view>

#include <avui/backend/backend.hpp>

namespace avui::backend::ansi_vt {
namespace {

constexpr DWORD kMaxInputRecordsPerRead = 64;

std::mutex g_console_mutex;
bool g_console_acquired = false;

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

class WindowsVtTerminalTransport final : public TerminalTransport {
public:
    ~WindowsVtTerminalTransport() override { release(); }

    void acquire() override {
        if (acquired_) {
            return;
        }

        input_ = ::GetStdHandle(STD_INPUT_HANDLE);
        output_ = ::GetStdHandle(STD_OUTPUT_HANDLE);
        if (input_ == nullptr || input_ == INVALID_HANDLE_VALUE ||
            output_ == nullptr || output_ == INVALID_HANDLE_VALUE ||
            !::GetConsoleMode(input_, &saved_input_mode_) ||
            !::GetConsoleMode(output_, &saved_output_mode_)) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "standard input and output must be Windows "
                               "Console handles");
        }

        saved_input_code_page_ = ::GetConsoleCP();
        saved_output_code_page_ = ::GetConsoleOutputCP();
        if (saved_input_code_page_ == 0 || saved_output_code_page_ == 0) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("console code-page query"));
        }

        {
            std::lock_guard<std::mutex> lock(g_console_mutex);
            if (g_console_acquired) {
                throw BackendError(BackendErrorKind::Fatal, "initialize",
                                   "Windows Console is already acquired");
            }
            g_console_acquired = true;
            reservation_held_ = true;
        }

        try {
            const DWORD output_base = saved_output_mode_ |
                                      ENABLE_PROCESSED_OUTPUT |
                                      ENABLE_VIRTUAL_TERMINAL_PROCESSING;
            if (!::SetConsoleMode(output_,
                                  output_base | DISABLE_NEWLINE_AUTO_RETURN) &&
                !::SetConsoleMode(output_, output_base)) {
                throw BackendError(
                    BackendErrorKind::Fatal, "initialize",
                    "Windows Console virtual-terminal output is unavailable");
            }
            output_mode_changed_ = true;

            if (!::SetConsoleOutputCP(CP_UTF8)) {
                throw BackendError(BackendErrorKind::Fatal, "initialize",
                                   error_detail("UTF-8 output mode"));
            }
            output_code_page_changed_ = true;
            if (!::SetConsoleCP(CP_UTF8)) {
                throw BackendError(BackendErrorKind::Fatal, "initialize",
                                   error_detail("UTF-8 input mode"));
            }
            input_code_page_changed_ = true;

            DWORD input_mode = saved_input_mode_ | ENABLE_EXTENDED_FLAGS |
                               ENABLE_WINDOW_INPUT | ENABLE_MOUSE_INPUT |
                               ENABLE_VIRTUAL_TERMINAL_INPUT;
            input_mode &= ~(ENABLE_ECHO_INPUT | ENABLE_LINE_INPUT |
                            ENABLE_PROCESSED_INPUT | ENABLE_QUICK_EDIT_MODE |
                            ENABLE_INSERT_MODE);
            if (!::SetConsoleMode(input_, input_mode)) {
                throw BackendError(
                    BackendErrorKind::Fatal, "initialize",
                    "Windows Console virtual-terminal input is unavailable");
            }
            input_mode_changed_ = true;
            acquired_ = true;
        } catch (...) {
            rollback_all();
            throw;
        }
    }

    void restore_input() noexcept override {
        if (input_mode_changed_) {
            (void)::SetConsoleMode(input_, saved_input_mode_);
            input_mode_changed_ = false;
        }
        if (input_code_page_changed_) {
            (void)::SetConsoleCP(saved_input_code_page_);
            input_code_page_changed_ = false;
        }
    }

    void release() noexcept override {
        restore_input();
        if (output_code_page_changed_) {
            (void)::SetConsoleOutputCP(saved_output_code_page_);
            output_code_page_changed_ = false;
        }
        if (output_mode_changed_) {
            (void)::SetConsoleMode(output_, saved_output_mode_);
            output_mode_changed_ = false;
        }
        acquired_ = false;
        input_ = nullptr;
        output_ = nullptr;
        retained_input_bytes_dropped_ = saturating_add(
            retained_input_bytes_dropped_, translator_.dropped_bytes());
        translator_ = WindowsInputTranslator{};
        release_reservation();
    }

    bool acquired() const noexcept override { return acquired_; }
    std::string_view backend_name() const noexcept override {
        return "windows-console";
    }
    std::string_view discovery_source() const noexcept override {
        return "windows-console";
    }
    std::string_view terminal_cache_key() const noexcept override {
        return "windows-console-vt";
    }

    Size query_size() const override {
        require_acquired("size");
        const CONSOLE_SCREEN_BUFFER_INFO info = screen_info("size");
        const LONG width = static_cast<LONG>(info.srWindow.Right) -
                           static_cast<LONG>(info.srWindow.Left) + 1;
        const LONG height = static_cast<LONG>(info.srWindow.Bottom) -
                            static_cast<LONG>(info.srWindow.Top) + 1;
        if (width <= 0 || height <= 0 ||
            width > std::numeric_limits<std::int32_t>::max() ||
            height > std::numeric_limits<std::int32_t>::max()) {
            throw BackendError(BackendErrorKind::Fatal, "size",
                               "Windows Console reported an impossible size");
        }
        return Size{static_cast<std::int32_t>(width),
                    static_cast<std::int32_t>(height)};
    }

    TerminfoHints terminfo_hints() const override {
        require_acquired("capability discovery");
        TerminfoHints hints;
        hints.available = true;
        hints.colors = 1 << 24;
        hints.truecolor = true;
        hints.cursor_control = true;
        hints.cursor_shape = true;
        hints.bold = true;
        hints.dim = true;
        hints.underline = true;
        hints.reverse = true;
        hints.title = true;
        hints.mouse = true;
        hints.mouse_mode = MouseMode::Sgr1006;
        hints.focus_events = true;
        hints.bracketed_paste = false;
        hints.keyboard_protocol = KeyboardProtocol::Legacy;
        hints.hyperlinks = false;
        hints.synchronized_output = false;
        hints.utf8 = true;
        return hints;
    }

    ReadResult read(std::size_t max_bytes) override {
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

    bool wait_readable(std::int64_t timeout_ms) override {
        return wait_input(timeout_ms, false);
    }

    bool wait_for_activity(std::int64_t timeout_ms) override {
        return wait_input(timeout_ms, true);
    }

    bool write_all(std::string_view bytes) override {
        require_acquired("commit");
        std::size_t offset = 0;
        while (offset < bytes.size()) {
            const DWORD wanted = static_cast<DWORD>(
                std::min<std::size_t>(bytes.size() - offset, 64 * 1024));
            DWORD written = 0;
            if (!::WriteFile(output_, bytes.data() + offset, wanted, &written,
                             nullptr)) {
                const DWORD code = ::GetLastError();
                if (code == ERROR_NOT_ENOUGH_MEMORY ||
                    code == ERROR_OUTOFMEMORY || code == ERROR_BUSY) {
                    return false;
                }
                throw BackendError(BackendErrorKind::Fatal, "commit",
                                   error_detail("console output", code));
            }
            if (written == 0) {
                throw BackendError(
                    BackendErrorKind::Fatal, "commit",
                    "Windows Console output closed during flush");
            }
            offset += written;
        }
        return true;
    }

    bool consume_resize_notification() override {
        require_acquired("resize");
        return translator_.take_resize();
    }

    void input_modes_changed(bool focus_events, MouseMode mouse) override {
        translator_.set_modes(focus_events, mouse);
    }

    std::uint64_t input_bytes_dropped() const noexcept override {
        return saturating_add(retained_input_bytes_dropped_,
                              translator_.dropped_bytes());
    }

private:
    void require_acquired(const char* operation) const {
        if (!acquired_) {
            throw BackendError(BackendErrorKind::Fatal, operation,
                               "Windows Console transport is not acquired");
        }
    }

    CONSOLE_SCREEN_BUFFER_INFO screen_info(const char* operation) const {
        CONSOLE_SCREEN_BUFFER_INFO info{};
        if (!::GetConsoleScreenBufferInfo(output_, &info)) {
            throw BackendError(BackendErrorKind::Fatal, operation,
                               error_detail("console screen query"));
        }
        return info;
    }

    void release_reservation() noexcept {
        if (!reservation_held_) {
            return;
        }
        std::lock_guard<std::mutex> lock(g_console_mutex);
        g_console_acquired = false;
        reservation_held_ = false;
    }

    void rollback_all() noexcept {
        restore_input();
        if (output_code_page_changed_) {
            (void)::SetConsoleOutputCP(saved_output_code_page_);
            output_code_page_changed_ = false;
        }
        if (output_mode_changed_) {
            (void)::SetConsoleMode(output_, saved_output_mode_);
            output_mode_changed_ = false;
        }
        release_reservation();
    }

    void consume_record(const INPUT_RECORD& record) {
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

    bool wait_input(std::int64_t timeout_ms, bool include_resize) {
        require_acquired("wait_for_event");
        if (timeout_ms < 0) {
            throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                               "input wait timeout must not be negative");
        }
        if (translator_.has_bytes() ||
            (include_resize && translator_.has_resize())) {
            return true;
        }
        const DWORD bounded = static_cast<DWORD>(std::min<std::int64_t>(
            timeout_ms, static_cast<std::int64_t>(INFINITE - 1)));
        const DWORD result = ::WaitForSingleObject(input_, bounded);
        if (result == WAIT_OBJECT_0) {
            return true;
        }
        if (result == WAIT_TIMEOUT) {
            return false;
        }
        throw BackendError(BackendErrorKind::Fatal, "wait_for_event",
                           error_detail("console input wait"));
    }

    HANDLE input_ = nullptr;
    HANDLE output_ = nullptr;
    DWORD saved_input_mode_ = 0;
    DWORD saved_output_mode_ = 0;
    UINT saved_input_code_page_ = 0;
    UINT saved_output_code_page_ = 0;
    bool reservation_held_ = false;
    bool input_mode_changed_ = false;
    bool output_mode_changed_ = false;
    bool input_code_page_changed_ = false;
    bool output_code_page_changed_ = false;
    bool acquired_ = false;
    std::uint64_t retained_input_bytes_dropped_ = 0;
    WindowsInputTranslator translator_;
};

} // namespace

std::unique_ptr<TerminalTransport> make_native_terminal_transport() {
    return std::make_unique<WindowsVtTerminalTransport>();
}

} // namespace avui::backend::ansi_vt

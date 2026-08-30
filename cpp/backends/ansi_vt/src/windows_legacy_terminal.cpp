// Native Win32 adapter for the AVUI-BCK-009 legacy Console API fallback.
#include "windows_legacy.hpp"

#include "windows_console_input.hpp"

#include <algorithm>
#include <climits>
#include <cstdint>
#include <limits>
#include <memory>
#include <new>
#include <string>
#include <string_view>
#include <vector>

#include <avui/backend/backend.hpp>

namespace avui::backend::ansi_vt {
namespace {

constexpr DWORD kTitleBufferCharacters = 32768;

std::string error_detail(std::string_view context,
                         DWORD code = ::GetLastError()) {
    return std::string(context) + " failed (Win32 error " +
           std::to_string(code) + ")";
}

CONSOLE_SCREEN_BUFFER_INFO screen_info(HANDLE output, const char* operation) {
    CONSOLE_SCREEN_BUFFER_INFO info{};
    if (!::GetConsoleScreenBufferInfo(output, &info)) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           error_detail("console screen query"));
    }
    return info;
}

Size visible_size(const CONSOLE_SCREEN_BUFFER_INFO& info,
                  const char* operation) {
    const LONG width = static_cast<LONG>(info.srWindow.Right) -
                       static_cast<LONG>(info.srWindow.Left) + 1;
    const LONG height = static_cast<LONG>(info.srWindow.Bottom) -
                        static_cast<LONG>(info.srWindow.Top) + 1;
    if (width <= 0 || height <= 0 || width > SHRT_MAX || height > SHRT_MAX) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "Windows Console reported an impossible size");
    }
    return Size{static_cast<std::int32_t>(width),
                static_cast<std::int32_t>(height)};
}

Size visible_size(HANDLE output, const char* operation) {
    return visible_size(screen_info(output, operation), operation);
}

std::uint8_t console_color_index(WORD attributes, bool background) {
    const WORD red = background ? BACKGROUND_RED : FOREGROUND_RED;
    const WORD green = background ? BACKGROUND_GREEN : FOREGROUND_GREEN;
    const WORD blue = background ? BACKGROUND_BLUE : FOREGROUND_BLUE;
    const WORD intensity =
        background ? BACKGROUND_INTENSITY : FOREGROUND_INTENSITY;
    std::uint8_t index = 0;
    if ((attributes & red) != 0) {
        index |= 1U;
    }
    if ((attributes & green) != 0) {
        index |= 2U;
    }
    if ((attributes & blue) != 0) {
        index |= 4U;
    }
    if ((attributes & intensity) != 0) {
        index |= 8U;
    }
    return index;
}

WORD console_color_bits(std::uint8_t index, bool background) {
    WORD attributes = 0;
    if ((index & 1U) != 0) {
        attributes |= background ? BACKGROUND_RED : FOREGROUND_RED;
    }
    if ((index & 2U) != 0) {
        attributes |= background ? BACKGROUND_GREEN : FOREGROUND_GREEN;
    }
    if ((index & 4U) != 0) {
        attributes |= background ? BACKGROUND_BLUE : FOREGROUND_BLUE;
    }
    if ((index & 8U) != 0) {
        attributes |= background ? BACKGROUND_INTENSITY : FOREGROUND_INTENSITY;
    }
    return attributes;
}

std::wstring utf8_to_utf16(std::string_view text) {
    if (text.empty()) {
        return {};
    }
    if (text.size() > static_cast<std::size_t>(INT_MAX)) {
        throw BackendError(BackendErrorKind::Fatal, "commit",
                           "Console title exceeds Win32 conversion bound");
    }
    const int input_size = static_cast<int>(text.size());
    const int required = ::MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), input_size, nullptr, 0);
    if (required <= 0) {
        throw BackendError(BackendErrorKind::Fatal, "commit",
                           error_detail("Console title UTF-8 conversion"));
    }
    std::wstring converted(static_cast<std::size_t>(required), L'\0');
    if (::MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(),
                              input_size, converted.data(),
                              required) != required) {
        throw BackendError(BackendErrorKind::Fatal, "commit",
                           error_detail("Console title UTF-8 conversion"));
    }
    return converted;
}

class NativeLegacyConsoleTransport final : public LegacyConsoleTransport {
public:
    ~NativeLegacyConsoleTransport() override { release(); }

    void acquire() override {
        if (acquired_) {
            return;
        }
        input_handle_ = ::GetStdHandle(STD_INPUT_HANDLE);
        original_output_ = ::GetStdHandle(STD_OUTPUT_HANDLE);
        DWORD input_mode = 0;
        DWORD output_mode = 0;
        if (input_handle_ == nullptr || input_handle_ == INVALID_HANDLE_VALUE ||
            original_output_ == nullptr ||
            original_output_ == INVALID_HANDLE_VALUE ||
            !::GetConsoleMode(input_handle_, &input_mode) ||
            !::GetConsoleMode(original_output_, &output_mode) ||
            !::GetConsoleScreenBufferInfo(original_output_, &original_info_)) {
            input_handle_ = nullptr;
            original_output_ = nullptr;
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "standard input and output must be Windows "
                               "Console handles");
        }

        default_foreground_ =
            console_color_index(original_info_.wAttributes, false);
        default_background_ =
            console_color_index(original_info_.wAttributes, true);
        const Size initial_size = visible_size(original_output_, "initialize");

        reservation_.acquire();
        try {
            save_title();
            alternate_output_ = ::CreateConsoleScreenBuffer(
                GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                CONSOLE_TEXTMODE_BUFFER, nullptr);
            if (alternate_output_ == INVALID_HANDLE_VALUE) {
                throw BackendError(
                    BackendErrorKind::Fatal, "initialize",
                    error_detail("legacy Console buffer create"));
            }
            configure_alternate(initial_size);
            if (!::SetConsoleActiveScreenBuffer(alternate_output_)) {
                throw BackendError(
                    BackendErrorKind::Fatal, "initialize",
                    error_detail("legacy Console buffer activation"));
            }
            alternate_active_ = true;
            input_.acquire(input_handle_, alternate_output_, false);
            acquired_ = true;
        } catch (...) {
            rollback_all();
            throw;
        }
    }

    void restore_input() noexcept override { input_.restore(); }

    void release() noexcept override {
        input_.release();
        if (alternate_active_ && original_output_ != nullptr) {
            (void)::SetConsoleActiveScreenBuffer(original_output_);
            alternate_active_ = false;
        }
        restore_title();
        if (alternate_output_ != INVALID_HANDLE_VALUE) {
            (void)::CloseHandle(alternate_output_);
            alternate_output_ = INVALID_HANDLE_VALUE;
        }
        native_cells_.clear();
        acquired_ = false;
        input_handle_ = nullptr;
        original_output_ = nullptr;
        reservation_.release();
    }

    bool acquired() const noexcept override { return acquired_; }

    Size query_size() const override {
        require_acquired("size");
        return visible_size(alternate_output_, "size");
    }

    std::uint8_t default_foreground() const noexcept override {
        return default_foreground_;
    }

    std::uint8_t default_background() const noexcept override {
        return default_background_;
    }

    ReadResult read(std::size_t max_bytes) override {
        require_acquired("read");
        return input_.read(max_bytes);
    }

    bool wait_for_activity(std::int64_t timeout_ms) override {
        require_acquired("wait_for_event");
        return input_.wait(timeout_ms, true);
    }

    bool consume_resize_notification() override {
        require_acquired("resize");
        return input_.consume_resize_notification();
    }

    TerminalControl consume_control_notification() override {
        require_acquired("control signal");
        return input_.consume_control_notification();
    }

    void input_modes_changed(bool focus_events, MouseMode mouse) override {
        input_.input_modes_changed(focus_events, mouse);
    }

    std::uint64_t input_bytes_dropped() const noexcept override {
        return input_.input_bytes_dropped();
    }

    bool write_frame(Size size, const std::vector<LegacyConsoleCell>& cells,
                     const std::optional<Cursor>& cursor,
                     const std::optional<std::string>& title) override {
        require_acquired("commit");
        const CONSOLE_SCREEN_BUFFER_INFO info =
            screen_info(alternate_output_, "commit");
        const Size actual = visible_size(info, "commit");
        if (actual != size) {
            return false;
        }
        const auto width = static_cast<std::size_t>(size.width);
        const auto height = static_cast<std::size_t>(size.height);
        if (height > std::numeric_limits<std::size_t>::max() / width ||
            cells.size() != width * height) {
            throw BackendError(BackendErrorKind::Fatal, "commit",
                               "legacy Console frame shape is invalid");
        }

        try {
            native_cells_.resize(cells.size());
        } catch (const std::bad_alloc&) {
            return false;
        }
        for (std::size_t index = 0; index < cells.size(); ++index) {
            native_cells_[index].Char.UnicodeChar =
                static_cast<WCHAR>(cells[index].glyph);
            native_cells_[index].Attributes =
                console_color_bits(cells[index].foreground, false) |
                console_color_bits(cells[index].background, true);
        }

        const COORD buffer_size{static_cast<SHORT>(size.width),
                                static_cast<SHORT>(size.height)};
        const COORD origin{0, 0};
        SMALL_RECT target = info.srWindow;
        const SMALL_RECT requested = target;
        if (!::WriteConsoleOutputW(alternate_output_, native_cells_.data(),
                                   buffer_size, origin, &target)) {
            const DWORD code = ::GetLastError();
            if (code == ERROR_NOT_ENOUGH_MEMORY || code == ERROR_OUTOFMEMORY ||
                code == ERROR_BUSY) {
                return false;
            }
            throw BackendError(
                BackendErrorKind::Fatal, "commit",
                error_detail("legacy Console frame write", code));
        }
        if (target.Left != requested.Left || target.Top != requested.Top ||
            target.Right != requested.Right ||
            target.Bottom != requested.Bottom) {
            return false;
        }

        CONSOLE_CURSOR_INFO cursor_info = alternate_cursor_info_;
        cursor_info.bVisible = cursor.has_value() ? TRUE : FALSE;
        if (cursor.has_value()) {
            const COORD position{
                static_cast<SHORT>(info.srWindow.Left + cursor->at.x),
                static_cast<SHORT>(info.srWindow.Top + cursor->at.y)};
            if (!::SetConsoleCursorPosition(alternate_output_, position)) {
                throw BackendError(
                    BackendErrorKind::Fatal, "commit",
                    error_detail("legacy Console cursor position"));
            }
        }
        if (!::SetConsoleCursorInfo(alternate_output_, &cursor_info)) {
            throw BackendError(
                BackendErrorKind::Fatal, "commit",
                error_detail("legacy Console cursor visibility"));
        }

        if (title.has_value()) {
            const std::wstring wide = utf8_to_utf16(*title);
            if (!::SetConsoleTitleW(wide.c_str())) {
                throw BackendError(BackendErrorKind::Fatal, "commit",
                                   error_detail("legacy Console title"));
            }
        }
        return true;
    }

private:
    void require_acquired(const char* operation) const {
        if (!acquired_) {
            throw BackendError(
                BackendErrorKind::Fatal, operation,
                "legacy Windows Console transport is not acquired");
        }
    }

    void save_title() {
        std::vector<wchar_t> buffer(kTitleBufferCharacters, L'\0');
        ::SetLastError(ERROR_SUCCESS);
        const DWORD length =
            ::GetConsoleTitleW(buffer.data(), kTitleBufferCharacters);
        if (length == 0 && ::GetLastError() != ERROR_SUCCESS) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("Console title query"));
        }
        saved_title_.assign(buffer.data(), static_cast<std::size_t>(length));
        title_saved_ = true;
    }

    void restore_title() noexcept {
        if (title_saved_) {
            (void)::SetConsoleTitleW(saved_title_.c_str());
            title_saved_ = false;
            saved_title_.clear();
        }
    }

    void configure_alternate(Size size) {
        CONSOLE_SCREEN_BUFFER_INFO info{};
        if (!::GetConsoleScreenBufferInfo(alternate_output_, &info)) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console buffer query"));
        }
        const SHORT width = static_cast<SHORT>(size.width);
        const SHORT height = static_cast<SHORT>(size.height);
        const COORD grown{std::max(info.dwSize.X, width),
                          std::max(info.dwSize.Y, height)};
        if ((grown.X != info.dwSize.X || grown.Y != info.dwSize.Y) &&
            !::SetConsoleScreenBufferSize(alternate_output_, grown)) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console buffer grow"));
        }
        SMALL_RECT window{0, 0, static_cast<SHORT>(width - 1),
                          static_cast<SHORT>(height - 1)};
        if (!::SetConsoleWindowInfo(alternate_output_, TRUE, &window)) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console window size"));
        }
        const COORD exact{width, height};
        if (!::SetConsoleScreenBufferSize(alternate_output_, exact)) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console buffer size"));
        }
        if (!::SetConsoleTextAttribute(
                alternate_output_,
                console_color_bits(default_foreground_, false) |
                    console_color_bits(default_background_, true))) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console default color"));
        }
        if (!::GetConsoleCursorInfo(alternate_output_,
                                    &alternate_cursor_info_)) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console cursor query"));
        }
        CONSOLE_CURSOR_INFO hidden = alternate_cursor_info_;
        hidden.bVisible = FALSE;
        if (!::SetConsoleCursorInfo(alternate_output_, &hidden)) {
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               error_detail("legacy Console cursor hide"));
        }
    }

    void rollback_all() noexcept {
        input_.release();
        if (alternate_active_ && original_output_ != nullptr) {
            (void)::SetConsoleActiveScreenBuffer(original_output_);
            alternate_active_ = false;
        }
        restore_title();
        if (alternate_output_ != INVALID_HANDLE_VALUE) {
            (void)::CloseHandle(alternate_output_);
            alternate_output_ = INVALID_HANDLE_VALUE;
        }
        reservation_.release();
    }

    WindowsConsoleReservation reservation_;
    WindowsConsoleInput input_;
    HANDLE input_handle_ = nullptr;
    HANDLE original_output_ = nullptr;
    HANDLE alternate_output_ = INVALID_HANDLE_VALUE;
    CONSOLE_SCREEN_BUFFER_INFO original_info_{};
    CONSOLE_CURSOR_INFO alternate_cursor_info_{};
    std::uint8_t default_foreground_ = 7;
    std::uint8_t default_background_ = 0;
    std::wstring saved_title_;
    bool title_saved_ = false;
    bool alternate_active_ = false;
    bool acquired_ = false;
    std::vector<CHAR_INFO> native_cells_;
};

} // namespace

std::unique_ptr<LegacyConsoleTransport> make_native_legacy_console_transport() {
    return std::make_unique<NativeLegacyConsoleTransport>();
}

} // namespace avui::backend::ansi_vt

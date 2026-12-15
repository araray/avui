// Native Windows Console transport for the preferred AVUI-BCK-009 VT tier.
// Win32 handles and constants remain confined to this terminal target.
#include "windows_console_input.hpp"

#include "windows_tiered.hpp"

#include <algorithm>
#include <cstdint>
#include <limits>
#include <memory>
#include <string>
#include <string_view>

#include <avui/backend/ansi_vt/transport.hpp>
#include <avui/backend/backend.hpp>

namespace avui::backend::ansi_vt {
namespace {

std::string error_detail(std::string_view context,
                         DWORD code = ::GetLastError()) {
    return std::string(context) + " failed (Win32 error " +
           std::to_string(code) + ")";
}

class WindowsVtTerminalTransport final : public TerminalTransport {
public:
    ~WindowsVtTerminalTransport() override { release(); }

    void acquire() override {
        if (acquired_) {
            return;
        }

        input_handle_ = ::GetStdHandle(STD_INPUT_HANDLE);
        output_handle_ = ::GetStdHandle(STD_OUTPUT_HANDLE);
        if (input_handle_ == nullptr || input_handle_ == INVALID_HANDLE_VALUE ||
            output_handle_ == nullptr ||
            output_handle_ == INVALID_HANDLE_VALUE ||
            !::GetConsoleMode(output_handle_, &saved_output_mode_)) {
            input_handle_ = nullptr;
            output_handle_ = nullptr;
            throw BackendError(BackendErrorKind::Fatal, "initialize",
                               "standard input and output must be Windows "
                               "Console handles");
        }

        saved_output_code_page_ = ::GetConsoleOutputCP();
        if (saved_output_code_page_ == 0) {
            throw WindowsVtUnavailableError(
                error_detail("console output code-page query"));
        }

        reservation_.acquire();
        try {
            const DWORD output_base = saved_output_mode_ |
                                      ENABLE_PROCESSED_OUTPUT |
                                      ENABLE_VIRTUAL_TERMINAL_PROCESSING;
            if (!::SetConsoleMode(output_handle_,
                                  output_base | DISABLE_NEWLINE_AUTO_RETURN) &&
                !::SetConsoleMode(output_handle_, output_base)) {
                throw WindowsVtUnavailableError(
                    "Windows Console virtual-terminal output is unavailable");
            }
            output_mode_changed_ = true;

            if (!::SetConsoleOutputCP(CP_UTF8)) {
                throw WindowsVtUnavailableError(
                    error_detail("UTF-8 output mode"));
            }
            output_code_page_changed_ = true;

            input_.acquire(input_handle_, output_handle_, true);
            acquired_ = true;
        } catch (...) {
            rollback_all();
            throw;
        }
    }

    void restore_input() noexcept override { input_.restore(); }

    void release() noexcept override {
        input_.release();
        if (output_code_page_changed_) {
            (void)::SetConsoleOutputCP(saved_output_code_page_);
            output_code_page_changed_ = false;
        }
        if (output_mode_changed_) {
            (void)::SetConsoleMode(output_handle_, saved_output_mode_);
            output_mode_changed_ = false;
        }
        acquired_ = false;
        input_handle_ = nullptr;
        output_handle_ = nullptr;
        reservation_.release();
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
        CONSOLE_SCREEN_BUFFER_INFO info{};
        if (!::GetConsoleScreenBufferInfo(output_handle_, &info)) {
            throw BackendError(BackendErrorKind::Fatal, "size",
                               error_detail("console screen query"));
        }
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
        return input_.read(max_bytes);
    }

    bool wait_readable(std::int64_t timeout_ms) override {
        require_acquired("wait_for_event");
        return input_.wait(timeout_ms, false);
    }

    bool wait_for_activity(std::int64_t timeout_ms) override {
        require_acquired("wait_for_event");
        return input_.wait(timeout_ms, true);
    }

    bool write_all(std::string_view bytes) override {
        require_acquired("commit");
        std::size_t offset = 0;
        while (offset < bytes.size()) {
            const DWORD wanted = static_cast<DWORD>(
                std::min<std::size_t>(bytes.size() - offset, 64 * 1024));
            DWORD written = 0;
            if (!::WriteFile(output_handle_, bytes.data() + offset, wanted,
                             &written, nullptr)) {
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

private:
    void require_acquired(const char* operation) const {
        if (!acquired_) {
            throw BackendError(BackendErrorKind::Fatal, operation,
                               "Windows Console VT transport is not acquired");
        }
    }

    void rollback_all() noexcept {
        input_.release();
        if (output_code_page_changed_) {
            (void)::SetConsoleOutputCP(saved_output_code_page_);
            output_code_page_changed_ = false;
        }
        if (output_mode_changed_) {
            (void)::SetConsoleMode(output_handle_, saved_output_mode_);
            output_mode_changed_ = false;
        }
        acquired_ = false;
        reservation_.release();
    }

    WindowsConsoleReservation reservation_;
    WindowsConsoleInput input_;
    HANDLE input_handle_ = nullptr;
    HANDLE output_handle_ = nullptr;
    DWORD saved_output_mode_ = 0;
    UINT saved_output_code_page_ = 0;
    bool output_mode_changed_ = false;
    bool output_code_page_changed_ = false;
    bool acquired_ = false;
};

} // namespace

std::unique_ptr<TerminalTransport> make_native_terminal_transport() {
    return std::make_unique<WindowsVtTerminalTransport>();
}

std::unique_ptr<TerminalTransport>
make_native_terminal_transport(bool allow_terminal_signals) {
    // PORT-012: Windows has no POSIX job control; the SIGTSTP/SIGCONT
    // pair is N/A and the transport keeps its default no-op suspension
    // methods whatever the flag says.
    (void)allow_terminal_signals;
    return std::make_unique<WindowsVtTerminalTransport>();
}

} // namespace avui::backend::ansi_vt

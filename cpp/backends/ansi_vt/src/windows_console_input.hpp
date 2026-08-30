// Shared native Console acquisition and INPUT_RECORD translation for the
// preferred VT and legacy AVUI-BCK-009 tiers. This is an internal Win32 seam;
// no handle or console constant reaches the public Backend API.
#pragma once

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

#include <cstddef>
#include <cstdint>

#include <avui/backend/ansi_vt/transport.hpp>

#include "windows_input.hpp"

namespace avui::backend::ansi_vt {

class WindowsConsoleReservation {
public:
    WindowsConsoleReservation() = default;
    ~WindowsConsoleReservation() { release(); }

    WindowsConsoleReservation(const WindowsConsoleReservation&) = delete;
    WindowsConsoleReservation&
    operator=(const WindowsConsoleReservation&) = delete;

    void acquire();
    void release() noexcept;
    bool held() const noexcept { return held_; }

private:
    bool held_ = false;
};

class WindowsConsoleInput {
public:
    WindowsConsoleInput() = default;
    ~WindowsConsoleInput() { release(); }

    WindowsConsoleInput(const WindowsConsoleInput&) = delete;
    WindowsConsoleInput& operator=(const WindowsConsoleInput&) = delete;

    void acquire(HANDLE input, HANDLE output, bool virtual_terminal);
    void restore() noexcept;
    void release() noexcept;
    bool acquired() const noexcept { return acquired_; }

    ReadResult read(std::size_t max_bytes);
    bool wait(std::int64_t timeout_ms, bool include_resize);
    bool consume_resize_notification();
    TerminalControl consume_control_notification();
    void input_modes_changed(bool focus_events, MouseMode mouse);
    std::uint64_t input_bytes_dropped() const noexcept;

private:
    void require_acquired(const char* operation) const;
    CONSOLE_SCREEN_BUFFER_INFO screen_info(const char* operation) const;
    void consume_record(const INPUT_RECORD& record);

    HANDLE input_ = nullptr;
    HANDLE output_ = nullptr;
    DWORD saved_mode_ = 0;
    UINT saved_code_page_ = 0;
    bool mode_changed_ = false;
    bool code_page_changed_ = false;
    HANDLE control_event_ = nullptr;
    bool control_handler_installed_ = false;
    bool acquired_ = false;
    std::uint64_t retained_input_bytes_dropped_ = 0;
    WindowsInputTranslator translator_;
};

} // namespace avui::backend::ansi_vt

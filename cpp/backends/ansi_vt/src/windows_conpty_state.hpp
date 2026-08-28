// Platform-neutral bounded concurrency state shared by the native ConPTY
// workers and deterministic tests. No Win32 type belongs in this seam.
#pragma once

#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>

#include <avui/backend/windows_conpty.hpp>

namespace avui::backend::ansi_vt {

void validate_hosted_terminal_spec(const HostedTerminalSpec& spec);

class HostedTerminalBuffers {
public:
    HostedTerminalBuffers(std::size_t max_input_bytes,
                          std::size_t max_output_bytes);

    bool enqueue_input(std::string_view bytes);
    std::optional<std::string> wait_take_input();
    void close_input(bool discard_pending = false) noexcept;

    // False means the output bound was exceeded and a sticky failure was
    // recorded. The caller must terminate the hosted process tree.
    bool append_output(std::string_view bytes) noexcept;
    void mark_output_eof() noexcept;
    void mark_output_failure(std::string error) noexcept;
    HostedTerminalRead read_output(std::size_t max_bytes);
    bool wait_for_activity(std::int64_t timeout_ms);

    std::uint64_t input_bytes_rejected() const noexcept;
    std::size_t pending_input_bytes() const noexcept;
    std::size_t pending_output_bytes() const noexcept;

private:
    enum class OutputFailure : std::uint8_t {
        None,
        Overflow,
        Allocation,
        Io,
    };

    static std::uint64_t saturating_add(std::uint64_t left,
                                        std::uint64_t right) noexcept;
    std::size_t buffered_output_unlocked() const noexcept;

    const std::size_t max_input_bytes_;
    const std::size_t max_output_bytes_;

    mutable std::mutex mutex_;
    std::condition_variable input_ready_;
    std::condition_variable output_ready_;
    std::deque<std::string> input_;
    std::size_t input_bytes_ = 0;
    bool input_closed_ = false;
    std::uint64_t input_rejected_ = 0;

    std::string output_;
    std::size_t output_offset_ = 0;
    bool output_eof_ = false;
    OutputFailure output_failure_ = OutputFailure::None;
    std::string output_failure_detail_;
};

} // namespace avui::backend::ansi_vt

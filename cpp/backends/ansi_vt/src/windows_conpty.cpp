#include "windows_conpty_state.hpp"

#include <algorithm>
#include <chrono>
#include <limits>
#include <utility>

#include <avui/text/utf8.hpp>

namespace avui::backend::ansi_vt {
namespace {

constexpr std::int32_t kMaximumConsoleCoordinate = 32767;

bool contains_nul(std::string_view value) {
    return value.find('\0') != std::string_view::npos;
}

void validate_text(std::string_view value, std::string_view field) {
    if (contains_nul(value)) {
        throw HostedTerminalError(HostedTerminalErrorKind::InvalidArgument,
                                  "configure",
                                  std::string(field) + " contains NUL");
    }
    if (!text::is_valid_utf8(value)) {
        throw HostedTerminalError(HostedTerminalErrorKind::InvalidArgument,
                                  "configure",
                                  std::string(field) + " is not valid UTF-8");
    }
}

} // namespace

void validate_hosted_terminal_spec(const HostedTerminalSpec& spec) {
    if (spec.argv.empty() || spec.argv.front().empty()) {
        throw HostedTerminalError(HostedTerminalErrorKind::InvalidArgument,
                                  "configure",
                                  "hosted terminal argv must not be empty");
    }
    if (spec.initial_size.width <= 0 || spec.initial_size.height <= 0 ||
        spec.initial_size.width > kMaximumConsoleCoordinate ||
        spec.initial_size.height > kMaximumConsoleCoordinate) {
        throw HostedTerminalError(
            HostedTerminalErrorKind::InvalidArgument, "configure",
            "hosted terminal size must fit positive Console coordinates");
    }
    if (spec.max_pending_input_bytes == 0 ||
        spec.max_pending_output_bytes == 0) {
        throw HostedTerminalError(
            HostedTerminalErrorKind::InvalidArgument, "configure",
            "hosted terminal input and output bounds must be positive");
    }
    for (std::size_t index = 0; index < spec.argv.size(); ++index) {
        validate_text(spec.argv[index], "argv[" + std::to_string(index) + "]");
    }
    validate_text(spec.cwd, "working directory");
    for (const auto& [key, value] : spec.env) {
        if (key.empty() || key.find('=') != std::string::npos) {
            throw HostedTerminalError(
                HostedTerminalErrorKind::InvalidArgument, "configure",
                "environment names must be non-empty and contain no '='");
        }
        validate_text(key, "environment name");
        validate_text(value, "environment value");
    }
}

HostedTerminalBuffers::HostedTerminalBuffers(std::size_t max_input_bytes,
                                             std::size_t max_output_bytes)
    : max_input_bytes_(max_input_bytes), max_output_bytes_(max_output_bytes) {
    if (max_input_bytes == 0 || max_output_bytes == 0) {
        throw HostedTerminalError(
            HostedTerminalErrorKind::InvalidArgument, "configure",
            "hosted terminal buffer bounds must be positive");
    }
}

std::uint64_t
HostedTerminalBuffers::saturating_add(std::uint64_t left,
                                      std::uint64_t right) noexcept {
    return right > std::numeric_limits<std::uint64_t>::max() - left
               ? std::numeric_limits<std::uint64_t>::max()
               : left + right;
}

bool HostedTerminalBuffers::enqueue_input(std::string_view bytes) {
    if (bytes.empty()) {
        return true;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (input_closed_) {
        throw HostedTerminalError(HostedTerminalErrorKind::InvalidState,
                                  "write_input",
                                  "hosted terminal input is closed");
    }
    if (bytes.size() >
        max_input_bytes_ - std::min(input_bytes_, max_input_bytes_)) {
        input_rejected_ = saturating_add(input_rejected_, bytes.size());
        return false;
    }
    try {
        input_.emplace_back(bytes);
    } catch (...) {
        input_rejected_ = saturating_add(input_rejected_, bytes.size());
        return false;
    }
    input_bytes_ += bytes.size();
    input_ready_.notify_one();
    return true;
}

std::optional<std::string> HostedTerminalBuffers::wait_take_input() {
    std::unique_lock<std::mutex> lock(mutex_);
    input_ready_.wait(lock,
                      [this] { return input_closed_ || !input_.empty(); });
    if (input_.empty()) {
        return std::nullopt;
    }
    std::string bytes = std::move(input_.front());
    input_.pop_front();
    input_bytes_ -= bytes.size();
    return bytes;
}

void HostedTerminalBuffers::close_input(bool discard_pending) noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    input_closed_ = true;
    if (discard_pending) {
        input_.clear();
        input_bytes_ = 0;
    }
    input_ready_.notify_all();
}

std::size_t HostedTerminalBuffers::buffered_output_unlocked() const noexcept {
    return output_.size() - output_offset_;
}

bool HostedTerminalBuffers::append_output(std::string_view bytes) noexcept {
    if (bytes.empty()) {
        return true;
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (output_failure_ != OutputFailure::None || output_eof_) {
        return false;
    }
    const std::size_t buffered = buffered_output_unlocked();
    if (bytes.size() >
        max_output_bytes_ - std::min(buffered, max_output_bytes_)) {
        output_failure_ = OutputFailure::Overflow;
        output_ready_.notify_all();
        return false;
    }
    try {
        if (output_offset_ != 0) {
            output_.erase(0, output_offset_);
            output_offset_ = 0;
        }
        output_.append(bytes.data(), bytes.size());
    } catch (...) {
        output_failure_ = OutputFailure::Allocation;
        output_ready_.notify_all();
        return false;
    }
    output_ready_.notify_all();
    return true;
}

void HostedTerminalBuffers::mark_output_eof() noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    output_eof_ = true;
    output_ready_.notify_all();
}

void HostedTerminalBuffers::mark_output_failure(std::string error) noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    if (output_failure_ == OutputFailure::None) {
        output_failure_ = OutputFailure::Io;
        if (error.size() > 1024) {
            error.resize(1024);
        }
        output_failure_detail_ = std::move(error);
    }
    output_ready_.notify_all();
}

HostedTerminalRead HostedTerminalBuffers::read_output(std::size_t max_bytes) {
    if (max_bytes == 0) {
        throw HostedTerminalError(HostedTerminalErrorKind::InvalidArgument,
                                  "read_output", "read bound must be positive");
    }
    std::lock_guard<std::mutex> lock(mutex_);
    if (output_failure_ != OutputFailure::None) {
        std::string error;
        switch (output_failure_) {
        case OutputFailure::Overflow:
            error = "hosted terminal output exceeded its bounded pending "
                    "buffer (" +
                    std::to_string(max_output_bytes_) + " bytes)";
            break;
        case OutputFailure::Allocation:
            error = "hosted terminal output buffer allocation failed";
            break;
        case OutputFailure::Io:
            error = output_failure_detail_.empty()
                        ? "hosted terminal I/O failed"
                        : output_failure_detail_;
            break;
        case OutputFailure::None: break;
        }
        return HostedTerminalRead{
            HostedTerminalReadStatus::Failed, {}, std::move(error)};
    }
    const std::size_t available = buffered_output_unlocked();
    if (available != 0) {
        const std::size_t count = std::min(available, max_bytes);
        std::string bytes = output_.substr(output_offset_, count);
        output_offset_ += count;
        if (output_offset_ == output_.size()) {
            output_.clear();
            output_offset_ = 0;
        }
        return HostedTerminalRead{
            HostedTerminalReadStatus::Data, std::move(bytes), {}};
    }
    if (output_eof_) {
        return HostedTerminalRead{
            HostedTerminalReadStatus::EndOfStream, {}, {}};
    }
    return HostedTerminalRead{};
}

bool HostedTerminalBuffers::wait_for_activity(std::int64_t timeout_ms) {
    if (timeout_ms < 0) {
        throw HostedTerminalError(HostedTerminalErrorKind::InvalidArgument,
                                  "wait_for_activity",
                                  "timeout must not be negative");
    }
    std::unique_lock<std::mutex> lock(mutex_);
    const auto ready = [this] {
        return buffered_output_unlocked() != 0 || output_eof_ ||
               output_failure_ != OutputFailure::None;
    };
    if (ready()) {
        return true;
    }
    return output_ready_.wait_for(lock, std::chrono::milliseconds(timeout_ms),
                                  ready);
}

std::uint64_t HostedTerminalBuffers::input_bytes_rejected() const noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    return input_rejected_;
}

std::size_t HostedTerminalBuffers::pending_input_bytes() const noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    return input_bytes_;
}

std::size_t HostedTerminalBuffers::pending_output_bytes() const noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    return buffered_output_unlocked();
}

} // namespace avui::backend::ansi_vt

// In-memory terminal transport (AVUI-BCK-004). Mirrors
// python/avui/backend/memory.py: same fixed size, same bounded
// all-or-nothing writes, same sane default capability evidence.
#include <avui/backend/ansi_vt/memory_transport.hpp>

#include <stdexcept>
#include <utility>

namespace avui::backend::ansi_vt {

MemoryTransport::MemoryTransport(MemoryTransportConfig config)
    : config_(std::move(config)) {
    if (config_.size.width <= 0 || config_.size.height <= 0) {
        throw std::invalid_argument(
            "avui::backend::ansi_vt::MemoryTransport: size must be positive");
    }
    if (config_.capacity_bytes == 0) {
        throw std::invalid_argument(
            "avui::backend::ansi_vt::MemoryTransport: capacity_bytes must "
            "be positive");
    }
    if (config_.backend_name.empty()) {
        throw std::invalid_argument(
            "avui::backend::ansi_vt::MemoryTransport: backend_name must be "
            "non-empty");
    }
}

void MemoryTransport::acquire() { acquired_ = true; }

void MemoryTransport::restore_input() noexcept {}

void MemoryTransport::release() noexcept { acquired_ = false; }

bool MemoryTransport::acquired() const noexcept { return acquired_; }

std::string_view MemoryTransport::backend_name() const noexcept {
    return config_.backend_name;
}

Size MemoryTransport::query_size() const { return config_.size; }

TerminfoHints MemoryTransport::terminfo_hints() const {
    return config_.terminfo;
}

ReadResult MemoryTransport::read(std::size_t max_bytes) {
    (void)max_bytes;
    return ReadResult{ReadStatus::EndOfInput, {}};
}

bool MemoryTransport::wait_readable(std::int64_t timeout_ms) {
    (void)timeout_ms;
    return false;
}

bool MemoryTransport::wait_for_activity(std::int64_t timeout_ms) {
    (void)timeout_ms;
    return false;
}

bool MemoryTransport::write_all(std::string_view bytes) {
    if (captured_.size() + bytes.size() > config_.capacity_bytes) {
        ++writes_refused_;
        return false;
    }
    captured_.append(bytes.data(), bytes.size());
    return true;
}

bool MemoryTransport::consume_resize_notification() { return false; }

const std::string& MemoryTransport::captured() const noexcept {
    return captured_;
}

std::string MemoryTransport::take() {
    std::string drained = std::move(captured_);
    captured_.clear();
    return drained;
}

std::uint64_t MemoryTransport::writes_refused() const noexcept {
    return writes_refused_;
}

std::unique_ptr<TerminalTransport>
make_memory_transport(MemoryTransportConfig config) {
    return std::make_unique<MemoryTransport>(std::move(config));
}

std::unique_ptr<TerminalTransport> make_memory_transport() {
    return make_memory_transport(MemoryTransportConfig{});
}

} // namespace avui::backend::ansi_vt

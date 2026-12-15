#include "windows_tiered.hpp"

#include <stdexcept>
#include <utility>

namespace avui::backend::ansi_vt {

TieredWindowsBackend::TieredWindowsBackend(Factory preferred_vt, Factory legacy)
    : preferred_vt_(std::move(preferred_vt)), legacy_(std::move(legacy)) {
    if (!preferred_vt_ || !legacy_) {
        throw std::invalid_argument(
            "avui::backend::windows_tiered: both factories are required");
    }
}

TieredWindowsBackend::~TieredWindowsBackend() {
    try {
        shutdown();
    } catch (...) {
    }
}

const CapabilityProfile& TieredWindowsBackend::initialize() {
    if (active_) {
        return active_->capabilities();
    }
    shutdown_ = false;

    std::unique_ptr<Backend> preferred = preferred_vt_();
    if (!preferred) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "preferred Windows VT factory returned null");
    }
    try {
        (void)preferred->initialize();
        active_ = std::move(preferred);
        tier_ = WindowsTerminalTier::Vt;
        return active_->capabilities();
    } catch (const WindowsVtUnavailableError&) {
        try {
            preferred->shutdown();
        } catch (...) {
        }
    }

    std::unique_ptr<Backend> fallback = legacy_();
    if (!fallback) {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "legacy Windows Console factory returned null");
    }
    (void)fallback->initialize();
    active_ = std::move(fallback);
    tier_ = WindowsTerminalTier::Legacy;
    return active_->capabilities();
}

void TieredWindowsBackend::shutdown() {
    if (shutdown_) {
        return;
    }
    if (active_) {
        active_->shutdown();
        active_.reset();
    }
    tier_ = WindowsTerminalTier::Unselected;
    shutdown_ = true;
}

Backend& TieredWindowsBackend::active(const char* operation) {
    if (!active_ || shutdown_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "Windows terminal tier is not initialized");
    }
    return *active_;
}

const Backend& TieredWindowsBackend::active(const char* operation) const {
    if (!active_ || shutdown_) {
        throw BackendError(BackendErrorKind::Fatal, operation,
                           "Windows terminal tier is not initialized");
    }
    return *active_;
}

Size TieredWindowsBackend::size() const { return active("size").size(); }

std::optional<Event> TieredWindowsBackend::poll_event() {
    return active("poll_event").poll_event();
}

std::size_t TieredWindowsBackend::pending_events() const {
    return active("pending_events").pending_events();
}

bool TieredWindowsBackend::wait_for_event(std::int64_t timeout_ms) {
    return active("wait_for_event").wait_for_event(timeout_ms);
}

bool TieredWindowsBackend::take_shutdown_request() {
    return active("take_shutdown_request").take_shutdown_request();
}

void TieredWindowsBackend::begin_transaction() {
    active("begin_transaction").begin_transaction();
}

void TieredWindowsBackend::write_run(Point at, const Style& style,
                                     const std::vector<Cell>& cells) {
    active("write_run").write_run(at, style, cells);
}

void TieredWindowsBackend::clear_region(Rect rect, const Style& style) {
    active("clear_region").clear_region(rect, style);
}

void TieredWindowsBackend::set_cursor(const Cursor& cursor) {
    active("set_cursor").set_cursor(cursor);
}

void TieredWindowsBackend::hide_cursor() {
    active("hide_cursor").hide_cursor();
}

bool TieredWindowsBackend::commit() { return active("commit").commit(); }

void TieredWindowsBackend::set_title(const std::string& title) {
    active("set_title").set_title(title);
}

bool TieredWindowsBackend::write_clipboard(std::string_view text) {
    return active("write_clipboard").write_clipboard(text);
}

InputModes TieredWindowsBackend::set_input_modes(const InputModes& requested) {
    return active("set_input_modes").set_input_modes(requested);
}

const CapabilityProfile& TieredWindowsBackend::capabilities() const {
    return active("capabilities").capabilities();
}

} // namespace avui::backend::ansi_vt

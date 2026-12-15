// Typed selector for AVUI-BCK-009 Windows terminal tiers. The preferred
// backend may request fallback only with WindowsVtUnavailableError; unrelated
// initialization faults are never disguised as legacy capability loss.
#pragma once

#include <functional>
#include <memory>
#include <string>
#include <utility>

#include <avui/backend/backend.hpp>

namespace avui::backend::ansi_vt {

class WindowsVtUnavailableError final : public BackendError {
public:
    explicit WindowsVtUnavailableError(std::string detail)
        : BackendError(BackendErrorKind::Fatal, "initialize",
                       std::move(detail)) {}
};

enum class WindowsTerminalTier : std::uint8_t { Unselected, Vt, Legacy };

class TieredWindowsBackend final : public Backend {
public:
    using Factory = std::function<std::unique_ptr<Backend>()>;

    TieredWindowsBackend(Factory preferred_vt, Factory legacy);
    ~TieredWindowsBackend() override;

    TieredWindowsBackend(const TieredWindowsBackend&) = delete;
    TieredWindowsBackend& operator=(const TieredWindowsBackend&) = delete;

    const CapabilityProfile& initialize() override;
    void shutdown() override;
    Size size() const override;
    std::optional<Event> poll_event() override;
    std::size_t pending_events() const override;
    bool wait_for_event(std::int64_t timeout_ms) override;
    bool take_shutdown_request() override;
    void begin_transaction() override;
    void write_run(Point at, const Style& style,
                   const std::vector<Cell>& cells) override;
    void clear_region(Rect rect, const Style& style) override;
    void set_cursor(const Cursor& cursor) override;
    void hide_cursor() override;
    bool commit() override;
    void set_title(const std::string& title) override;
    bool write_clipboard(std::string_view text) override;
    InputModes set_input_modes(const InputModes& requested) override;
    const CapabilityProfile& capabilities() const override;

    WindowsTerminalTier selected_tier() const noexcept { return tier_; }

private:
    Backend& active(const char* operation);
    const Backend& active(const char* operation) const;

    Factory preferred_vt_;
    Factory legacy_;
    std::unique_ptr<Backend> active_;
    WindowsTerminalTier tier_ = WindowsTerminalTier::Unselected;
    bool shutdown_ = false;
};

} // namespace avui::backend::ansi_vt

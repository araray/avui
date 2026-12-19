// In-memory terminal transport for deterministic byte capture
// (AVUI-BCK-004): a public TerminalTransport twin of the POSIX
// adapter with no platform handles. It reports a configured fixed
// size, accepts every write into a bounded buffer, and never produces
// input. Discovery observes the configured fixed terminfo evidence, so the
// capability profile is a pure function of the configuration. Pair it
// with an AnsiVtBackend::Config whose environment is a fixed EnvHints
// for fully host-independent sessions.
#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <string_view>

#include <avui/backend/ansi_vt/transport.hpp>

namespace avui::backend::ansi_vt {

// Fixed sane capability evidence (the example capability-hints set):
// truecolor, every SGR attribute, cursor control and shapes, and OSC 8
// hyperlinks affirmed; synchronized output and in-band resize stay off.
// Without cursor_control the backend refuses to initialize, so the
// default must stay affirmative.
inline TerminfoHints sane_memory_terminfo_hints() {
    TerminfoHints hints;
    hints.available = true;
    hints.colors = 256;
    hints.truecolor = true;
    hints.cursor_control = true;
    hints.cursor_shape = true;
    hints.bold = true;
    hints.dim = true;
    hints.italic = true;
    hints.underline = true;
    hints.reverse = true;
    hints.blink = true;
    hints.strike = true;
    hints.hyperlinks = true;
    hints.synchronized_output = false;
    hints.utf8 = true;
    hints.emoji_wide = true;
    return hints;
}

struct MemoryTransportConfig {
    Size size{80, 24};
    std::size_t capacity_bytes = std::size_t{8} << 20; // 8 MiB
    std::string backend_name = "memory";
    TerminfoHints terminfo = sane_memory_terminfo_hints();
};

// The smallest public in-memory TerminalTransport. write_all is
// all-or-nothing against capacity_bytes: a write that would overflow
// the bound is refused whole (false) and counted in writes_refused();
// accepted writes append in order. captured() exposes the retained
// bytes without consuming them; take() drains.
class MemoryTransport final : public TerminalTransport {
public:
    explicit MemoryTransport(MemoryTransportConfig config);

    void acquire() override;
    void restore_input() noexcept override;
    void release() noexcept override;
    bool acquired() const noexcept override;
    std::string_view backend_name() const noexcept override;
    Size query_size() const override;
    TerminfoHints terminfo_hints() const override;
    ReadResult read(std::size_t max_bytes) override;
    bool wait_readable(std::int64_t timeout_ms) override;
    bool wait_for_activity(std::int64_t timeout_ms) override;
    // Write one logical flush completely; false means the bounded buffer
    // would overflow and nothing was appended.
    bool write_all(std::string_view bytes) override;
    bool consume_resize_notification() override;

    const std::string& captured() const noexcept;
    std::string take();
    std::uint64_t writes_refused() const noexcept;

private:
    MemoryTransportConfig config_;
    bool acquired_ = false;
    std::string captured_;
    std::uint64_t writes_refused_ = 0;
};

std::unique_ptr<TerminalTransport>
make_memory_transport(MemoryTransportConfig config);

} // namespace avui::backend::ansi_vt

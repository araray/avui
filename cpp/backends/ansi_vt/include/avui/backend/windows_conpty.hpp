// Hosted-child terminal sessions for the AVUI-BCK-009 Windows ConPTY tier.
// This API carries only UTF-8 bytes, geometry, process metadata, and typed
// state; native handles and process-startup records remain private to the
// native terminal target (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/core/geometry.hpp>

namespace avui::backend::ansi_vt {

struct HostedTerminalSpec {
    // Direct argv only. A hosted terminal is not an implicit shell boundary;
    // callers that need a shell must name it explicitly in argv.
    std::vector<std::string> argv;
    std::string cwd; // Empty means inherited.
    std::map<std::string, std::string> env;
    bool env_clear = false;
    Size initial_size{80, 24};

    // Backpressure is explicit. Input rejection is counted; output overflow
    // is fatal because dropping VT bytes would corrupt emulator state.
    std::size_t max_pending_input_bytes = std::size_t{1} << 20;
    std::size_t max_pending_output_bytes = std::size_t{8} << 20;
};

enum class HostedTerminalErrorKind : std::uint8_t {
    InvalidArgument,
    Unavailable,
    SpawnFailed,
    IoFailed,
    InvalidState,
};

class HostedTerminalError final : public std::runtime_error {
public:
    HostedTerminalError(HostedTerminalErrorKind kind, std::string operation,
                        std::string detail)
        : std::runtime_error(operation + ": " + detail),
          kind_(kind),
          operation_(std::move(operation)) {}

    HostedTerminalErrorKind kind() const noexcept { return kind_; }
    const std::string& operation() const noexcept { return operation_; }

private:
    HostedTerminalErrorKind kind_;
    std::string operation_;
};

enum class HostedTerminalReadStatus : std::uint8_t {
    Data,
    WouldBlock,
    EndOfStream,
    Failed,
};

struct HostedTerminalRead {
    HostedTerminalReadStatus status = HostedTerminalReadStatus::WouldBlock;
    std::string bytes;
    std::string error;
};

class HostedTerminalSession {
public:
    virtual ~HostedTerminalSession() = default;

    // The session transports the child's UTF-8 VT stream; it does not bundle
    // a terminal emulator or turn the child into AVUI's own Backend. A future
    // gated terminal component may consume this boundary (D-24).

    // Enqueue input without blocking on a child that stopped reading. False
    // means the bounded input queue rejected the entire byte string; no
    // prefix was accepted. Invalid lifecycle state is a typed error.
    virtual bool write_input(std::string_view bytes) = 0;
    // Drain already accepted input, then deliver EOF to the child.
    virtual void close_input() = 0;

    // Non-blocking output read. Failed is sticky and carries a safe
    // diagnostic; EndOfStream is sticky after all buffered output is read.
    virtual HostedTerminalRead read_output(std::size_t max_bytes) = 0;
    virtual bool wait_for_activity(std::int64_t timeout_ms) = 0;

    virtual void resize(Size size) = 0;
    virtual bool running() const noexcept = 0;
    virtual std::optional<std::uint32_t> exit_code() const noexcept = 0;
    virtual std::uint64_t input_bytes_rejected() const noexcept = 0;

    // Termination targets the complete owned child tree. close() is
    // idempotent, waits for internal I/O workers, and releases ConPTY.
    virtual void terminate() noexcept = 0;
    virtual void close() noexcept = 0;
};

// ConPTY is scenario-scoped to AVUI-hosted child sessions. It is never part
// of make_native_terminal_backend() and AVUI never assumes its own parent
// created a pseudoconsole (AVUI-BCK-009).
#ifdef _WIN32
std::unique_ptr<HostedTerminalSession>
make_conpty_hosted_terminal(HostedTerminalSpec spec);
#endif

} // namespace avui::backend::ansi_vt

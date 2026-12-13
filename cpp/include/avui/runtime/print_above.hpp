// Bounded print-above lane for managed terminal suspensions
// (AVUI-CMD-007, spec file 14 §(f) print-above seam).
//
// While a managed suspension owns the released terminal, `app.print_above`
// emits bounded single lines above the (suspended) live region: at most
// 64 KiB per line, at most 1024 lines queued, oldest dropped with a
// structured overflow report. Outside a suspension the emission is a no-op
// that performs zero terminal writes and delivers exactly one structured
// `avui.error/v1` failure (the wrong-context decision lives in
// RuntimeSession, which knows the suspension state).
//
// The lane never touches the backend, the runtime queue, or process-wide
// stream state: writes go to an injectable sink, and during every
// accepted emission window the session has already released its stdio
// guard, so the process stdout the default sink writes is the real
// terminal.
//
// Parity contract with python/avui/runtime/print_above.py: identical
// stable codes, identical closed bounds, identical structured failure
// records (the numeric facts ride in `detail`; the optional `context`
// mapping is programmatic-only and never enters the Schema 15.1 record
// in either runtime), and the same bounded-drop discipline.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <string>
#include <string_view>

#include <avui/core/error.hpp>

namespace avui::runtime {

// Stable codes (Python `avui.runtime.print_above` parity; all
// lowercase-dotted per the B00 error contract).
inline constexpr std::string_view kPrintAboveWrongContextCode =
    "runtime.print_above.wrong_context";
inline constexpr std::string_view kPrintAboveOverBudgetCode =
    "runtime.print_above.over_budget";
inline constexpr std::string_view kPrintAboveQueueOverflowCode =
    "runtime.print_above.queue_overflow";

// Closed bounds (Python parity: 64 KiB per line, 1024 queued lines).
inline constexpr std::size_t kMaxPrintAboveLineBytes = 64 * 1024;
inline constexpr std::size_t kMaxPrintAboveQueue = 1024;

// Structured failure builders; both runtimes produce identical
// `avui.error/v1` records for the same inputs.
avui::Error print_above_wrong_context_failure();
avui::Error print_above_over_budget_failure(std::size_t actual_bytes);
avui::Error print_above_queue_overflow_failure(std::size_t dropped_total);

// Receives one line without the trailing newline.
using PrintAboveWriteSink = std::function<void(std::string_view)>;
using PrintAboveFailureSink = std::function<void(const avui::Error&)>;

// The one bounded print-above lane. Construct per runtime session. All
// methods are thread-safe; `emit` may be called from any thread, while
// `drain_on_resume` runs on the UI writer (during a suspension the
// writer is the only thread touching the terminal).
class print_above_t {
public:
    using WriteSink = PrintAboveWriteSink;
    using FailureSink = PrintAboveFailureSink;

    // Default: lines go to the process stdout, flushed per line.
    print_above_t();
    print_above_t(WriteSink write_sink, FailureSink failure_sink);

    print_above_t(const print_above_t&) = delete;
    print_above_t& operator=(const print_above_t&) = delete;

    // Bound-check and enqueue one line; returns true when accepted. An
    // over-budget line yields exactly one structured failure and no queue
    // entry. A full queue drops the oldest line and reports the loss.
    bool emit(std::string_view line);

    // Hand every queued line to the write sink, oldest first. Never
    // raises: a failing sink loses its line, the loss is counted, and the
    // remaining lines still drain. RuntimeSession calls this before the
    // backend re-enters the alternate screen on resume.
    void drain_on_resume() noexcept;

    // Deliver one structured failure to the injected sink; a failing or
    // reentrant sink invocation is contained and counted.
    void report_failure(const avui::Error& failure);

    std::size_t queued() const;
    std::uint64_t emitted() const;
    std::uint64_t overflow_dropped() const;
    std::uint64_t drained() const;
    std::uint64_t reported_failures() const;
    std::uint64_t sink_failures() const;

private:
    WriteSink write_sink_;
    FailureSink failure_sink_;
    mutable std::mutex mutex_;
    std::deque<std::string> queue_;
    std::uint64_t emitted_ = 0;
    std::uint64_t overflow_dropped_ = 0;
    std::uint64_t drained_ = 0;
    std::uint64_t reported_failures_ = 0;
    std::uint64_t sink_failures_ = 0;
    bool sink_active_ = false;
};

} // namespace avui::runtime

#include <avui/runtime/print_above.hpp>

#include <cstdio>
#include <optional>
#include <utility>

namespace avui::runtime {

namespace {

void write_line_to_process_stdout(std::string_view line) {
    std::fwrite(line.data(), 1, line.size(), stdout);
    std::fputc('\n', stdout);
    std::fflush(stdout);
}

} // namespace

avui::Error print_above_wrong_context_failure() {
    avui::Error::Options options;
    options.code = std::string(kPrintAboveWrongContextCode);
    options.context = {{"command", "app.print_above"}};
    options.remediation =
        "Invoke app.print_above only from activity running inside "
        "suspend_for or suspend_for_async.";
    return avui::Error(
        "app.print_above emitted outside a managed suspension", options);
}

avui::Error print_above_over_budget_failure(std::size_t actual_bytes) {
    avui::Error::Options options;
    options.code = std::string(kPrintAboveOverBudgetCode);
    options.detail = "the line measures " + std::to_string(actual_bytes) +
                      " bytes; the bound is " +
                      std::to_string(kMaxPrintAboveLineBytes) + " bytes";
    options.context = {{"limitBytes", kMaxPrintAboveLineBytes},
                       {"actualBytes", actual_bytes}};
    options.remediation =
        "Split long output into bounded lines of at most 64 KiB each.";
    return avui::Error("app.print_above line exceeds the per-line byte bound",
                       options);
}

avui::Error print_above_queue_overflow_failure(std::size_t dropped_total) {
    avui::Error::Options options;
    options.code = std::string(kPrintAboveQueueOverflowCode);
    options.detail = std::to_string(dropped_total) +
                     " line(s) dropped total; the queue retains " +
                     std::to_string(kMaxPrintAboveQueue) + " newest lines";
    options.context = {{"capacity", kMaxPrintAboveQueue},
                       {"droppedTotal", dropped_total}};
    options.remediation =
        "Emit fewer lines during one suspension, or resume the runtime "
        "so queued lines can drain.";
    return avui::Error(
        "app.print_above queue is full; the oldest queued line was dropped",
        options);
}

print_above_t::print_above_t()
    : write_sink_(&write_line_to_process_stdout) {}

print_above_t::print_above_t(WriteSink write_sink, FailureSink failure_sink)
    : write_sink_(write_sink ? std::move(write_sink)
                             : WriteSink(&write_line_to_process_stdout)),
      failure_sink_(std::move(failure_sink)) {}

bool print_above_t::emit(std::string_view line) {
    if (line.size() > kMaxPrintAboveLineBytes) {
        report_failure(print_above_over_budget_failure(line.size()));
        return false;
    }
    std::optional<avui::Error> pending_report;
    {
        std::lock_guard<std::mutex> guard(mutex_);
        if (queue_.size() >= kMaxPrintAboveQueue) {
            queue_.pop_front();
            ++overflow_dropped_;
            pending_report =
                print_above_queue_overflow_failure(overflow_dropped_);
        }
        queue_.emplace_back(line);
        ++emitted_;
    }
    if (pending_report.has_value()) {
        report_failure(*pending_report);
    }
    return true;
}

void print_above_t::drain_on_resume() noexcept {
    std::deque<std::string> batch;
    {
        std::lock_guard<std::mutex> guard(mutex_);
        batch.swap(queue_);
    }
    for (const std::string& line : batch) {
        try {
            write_sink_(line);
        } catch (...) {
            std::lock_guard<std::mutex> guard(mutex_);
            ++sink_failures_;
            continue;
        }
        std::lock_guard<std::mutex> guard(mutex_);
        ++drained_;
    }
}

void print_above_t::report_failure(const avui::Error& failure) {
    {
        std::lock_guard<std::mutex> guard(mutex_);
        ++reported_failures_;
        if (!failure_sink_ || sink_active_) {
            return;
        }
        sink_active_ = true;
    }
    try {
        failure_sink_(failure);
    } catch (...) {
        std::lock_guard<std::mutex> guard(mutex_);
        ++sink_failures_;
    }
    std::lock_guard<std::mutex> guard(mutex_);
    sink_active_ = false;
}

std::size_t print_above_t::queued() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return queue_.size();
}

std::uint64_t print_above_t::emitted() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return emitted_;
}

std::uint64_t print_above_t::overflow_dropped() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return overflow_dropped_;
}

std::uint64_t print_above_t::drained() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return drained_;
}

std::uint64_t print_above_t::reported_failures() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return reported_failures_;
}

std::uint64_t print_above_t::sink_failures() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return sink_failures_;
}

} // namespace avui::runtime

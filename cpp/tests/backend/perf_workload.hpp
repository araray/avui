// Shared per-backend performance workload + gate arithmetic (AVUI-BCK-022).
//
// One workload definition serves the native probe binary
// (perf_probe_main.cpp) and its gtest mirror
// (test_backend_performance_rows.cpp); the Python harness
// (tests/portability/backend_performance.py) mirrors the same constants,
// metric semantics, ceilings and gate arithmetic:
//
// - workload: 80x24 full-frame churn — five text widgets whose content
//   changes at every cell every frame (the text alternates direction),
//   each frame invalidated wholesale, so every commit carries a complete
//   frame;
// - first_frame_latency_s: wall clock from backend initialize() to the
//   first successfully committed frame;
// - commits_per_s: successful steady-state commits per wall-clock second
//   (steady commits go through render_frame_now(), which bypasses the
//   target_fps pacing gate, so the row measures raw commit throughput);
// - bytes_per_frame: transport write bytes per steady commit for the
//   emitting backend, canonical serialized committed-frame snapshot bytes
//   for the in-memory backend.
//
// Ceilings are provisional local budgets in the ADR-0010 sense (~2x the
// worst observed value on the development host); headless is the
// denominator row. Unmeasurable backends publish a concrete reason — an
// unmeasurable row without a reason fails the gate.
#pragma once

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/backend/ansi_vt.hpp>
#include <avui/backend/ansi_vt/transport.hpp>
#include <avui/backend/capabilities.hpp>
#include <avui/backend/headless.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/scheduler.hpp>

#if defined(AVUI_PERF_HAS_NCURSES_BACKEND)
#include <avui/backend/ncurses.hpp>
#endif

namespace avui_perf {

// --- shared workload constants (mirror backend_performance.py) --------------

inline constexpr int kWorkloadWidth = 80;
inline constexpr int kWorkloadHeight = 24;
inline constexpr int kWorkloadWidgets = 5;
inline constexpr std::string_view kWorkloadText = "perf-0123456789";
inline constexpr std::int64_t kDefaultCommits = 40;

// --- provisional ceilings (AVUI-BCK-022, ADR-0010 recalibration pattern) --
// Calibrated to the development host's measured values (commits=40 rows):
// floors at ~0.55x the worst observed commits/s, latency/bytes ceilings
// just under 2x the worst observed value, so a 2x regression still fails
// while run-to-run noise does not. Revisable when hosts change.

struct RowCeilings {
    double commits_per_s_min = 0.0;
    double first_frame_latency_s_max = 0.0;
    double bytes_per_frame_max = 0.0;
    // Headless-denominator ratio limits; zero means "no ratio check".
    double commits_ratio_vs_headless_min = 0.0;
    double latency_ratio_vs_headless_max = 0.0;
    double bytes_ratio_vs_headless_max = 0.0;
};

inline constexpr RowCeilings kHeadlessCeilings{
    300.0, 0.0036, 13700.0, 0.0, 0.0, 0.0};
inline constexpr RowCeilings kAnsiVtCeilings{
    450.0, 0.0018, 300.0, 0.15, 4.0, 3.0};

inline const RowCeilings* ceilings_for(const std::string& backend) {
    if (backend == "headless") {
        return &kHeadlessCeilings;
    }
    if (backend == "ansi-vt") {
        return &kAnsiVtCeilings;
    }
    return nullptr;
}

// --- one published row ------------------------------------------------------

struct PerfRow {
    std::string backend;
    bool measured = false;
    double commits_per_s = 0.0;
    double bytes_per_frame = 0.0;
    double first_frame_latency_s = 0.0;
    std::int64_t commits = 0;
    std::string reason;
};

// Unmeasurable-row reasons. The ncurses reason depends on whether the
// optional backend target was compiled into this probe; the Windows
// console backends are Windows-only by construction.
inline std::string ncurses_unmeasurable_reason() {
#if defined(AVUI_PERF_HAS_NCURSES_BACKEND)
    const avui::backend::ncurses::AvailabilityInfo info =
        avui::backend::ncurses::inspect_ncurses_availability();
    return "ncurses backend requires a real curses screen (a controlling "
           "TTY); the probe subprocess will not rebind process stdio "
           "mid-corpus (availability: usable=" +
           std::to_string(info.usable ? 1 : 0) + ", detail=" + info.detail +
           ")";
#else
    return "backend target not built (AVUI_BACKEND_NCURSES off); enable "
           "the option to compile it";
#endif
}

inline const std::pair<const char*, const char*>& windows_console_row() {
    static const std::pair<const char*, const char*> row{
        "windows-console",
        "Windows-only console backend; host is not Windows"};
    return row;
}
inline const std::pair<const char*, const char*>&
windows_console_legacy_row() {
    static const std::pair<const char*, const char*> row{
        "windows-console-legacy",
        "Windows-only legacy console backend; host is not Windows"};
    return row;
}
inline const std::pair<const char*, const char*>& windows_conpty_row() {
    static const std::pair<const char*, const char*> row{
        "windows-conpty",
        "hosted ConPTY session backend (Windows only); host is not "
        "Windows"};
    return row;
}

// --- the gate (mirror of evaluate_gate() in backend_performance.py) ---------

inline std::vector<std::string> evaluate_rows(
    const std::vector<PerfRow>& rows) {
    std::vector<std::string> violations;
    const PerfRow* denominator = nullptr;
    for (const PerfRow& row : rows) {
        if (row.backend == "headless" && row.measured) {
            denominator = &row;
        }
    }
    for (const PerfRow& row : rows) {
        const std::string where = "cpp/" + row.backend;
        if (!row.measured) {
            const std::string reason = row.reason;
            if (reason.empty()) {
                violations.push_back(where +
                                     ": unmeasurable without a reason");
            }
            continue;
        }
        const RowCeilings* limits = ceilings_for(row.backend);
        if (limits == nullptr) {
            violations.push_back(where + ": no ceilings declared");
            continue;
        }
        if (row.commits_per_s < limits->commits_per_s_min) {
            violations.push_back(
                where + ": commits_per_s below floor " +
                std::to_string(limits->commits_per_s_min));
        }
        if (row.first_frame_latency_s > limits->first_frame_latency_s_max) {
            violations.push_back(
                where + ": first-frame latency above ceiling " +
                std::to_string(limits->first_frame_latency_s_max));
        }
        if (row.bytes_per_frame > limits->bytes_per_frame_max) {
            violations.push_back(
                where + ": bytes/frame above ceiling " +
                std::to_string(limits->bytes_per_frame_max));
        }
        if (row.backend == "headless" || denominator == nullptr) {
            continue;
        }
        if (limits->commits_ratio_vs_headless_min > 0.0) {
            const double ratio = row.commits_per_s /
                                 std::max(denominator->commits_per_s, 1e-9);
            if (ratio < limits->commits_ratio_vs_headless_min) {
                violations.push_back(
                    where + ": commits/s ratio vs headless below floor");
            }
        }
        if (limits->latency_ratio_vs_headless_max > 0.0) {
            const double ratio =
                row.first_frame_latency_s /
                std::max(denominator->first_frame_latency_s, 1e-9);
            if (ratio > limits->latency_ratio_vs_headless_max) {
                violations.push_back(
                    where + ": first-frame latency ratio vs headless above "
                            "cap");
            }
        }
        if (limits->bytes_ratio_vs_headless_max > 0.0) {
            const double ratio = row.bytes_per_frame /
                                 std::max(denominator->bytes_per_frame, 1e-9);
            if (ratio > limits->bytes_ratio_vs_headless_max) {
                violations.push_back(
                    where + ": bytes/frame ratio vs headless above cap");
            }
        }
    }
    return violations;
}

// A value that breaches exactly the named ceiling by a wide margin
// (mirror of _seeded_breach() in backend_performance.py: the seed is
// derived from the ceiling itself, so the proof holds under any
// calibration).
inline double seeded_breach(const std::string& field,
                             const RowCeilings& limits) {
    if (field == "commits_per_s") {
        return limits.commits_per_s_min * 0.25;
    }
    if (field == "first_frame_latency_s") {
        return limits.first_frame_latency_s_max * 4.0 + 1.0;
    }
    return limits.bytes_per_frame_max * 4.0 + 4096.0;
}

// --- the shared workload -----------------------------------------------------

class CountingSinkTransport final
    : public avui::backend::ansi_vt::TerminalTransport {
public:
    explicit CountingSinkTransport(avui::Size size) : size_(size) {}

    void acquire() override { acquired_ = true; }
    void restore_input() noexcept override { acquired_ = false; }
    void release() noexcept override { acquired_ = false; }
    bool acquired() const noexcept override { return acquired_; }

    avui::Size query_size() const override { return size_; }
    avui::backend::TerminfoHints terminfo_hints() const override {
        return {};
    }

    avui::backend::ansi_vt::ReadResult read(std::size_t) override {
        return {avui::backend::ansi_vt::ReadStatus::WouldBlock, {}};
    }
    bool wait_readable(std::int64_t) override { return false; }
    bool wait_for_activity(std::int64_t) override { return false; }
    bool write_all(std::string_view bytes) override {
        written_bytes_ += static_cast<std::uint64_t>(bytes.size());
        ++write_calls_;
        return true;
    }
    bool consume_resize_notification() override { return false; }

    std::uint64_t written_bytes() const noexcept { return written_bytes_; }
    std::uint64_t write_calls() const noexcept { return write_calls_; }

private:
    avui::Size size_;
    bool acquired_ = false;
    std::uint64_t written_bytes_ = 0;
    std::uint64_t write_calls_ = 0;
};

class PerfText final : public avui::render::Paintable {
public:
    PerfText(std::string body, avui::Point at)
        : body_(std::move(body)), at_(at) {}

    void set_body(std::string body) { body_ = std::move(body); }

    avui::Size measure(avui::Size available) override {
        return avui::Size{
            std::min<std::int32_t>(
                static_cast<std::int32_t>(body_.size()), available.width),
            1};
    }
    void arrange(avui::Rect) override {}
    void paint(avui::Painter& painter) const override {
        painter.write_text(at_, body_, avui::Style{});
    }

private:
    std::string body_;
    avui::Point at_;
};

inline std::string reversed_text() {
    return std::string{kWorkloadText.rbegin(), kWorkloadText.rend()};
}

inline std::string steady_body(int iteration, int index) {
    const std::string seed =
        iteration % 2 == 0 ? std::string{kWorkloadText} : reversed_text();
    char suffix[16];
    std::snprintf(suffix, sizeof(suffix), "%04d-%02d", iteration, index);
    return seed + suffix;
}

// Measure one C++ backend in-process with the shared workload; throws
// std::runtime_error when the workload cannot run.
inline PerfRow measure_backend(const std::string& name,
                               std::int64_t commits) {
    using avui::VirtualClock;
    using avui::backend::Backend;
    using avui::backend::HeadlessBackend;
    using avui::backend::ansi_vt::AnsiVtBackend;
    using avui::render::FramePipeline;

    PerfRow row;
    row.backend = name;
    row.measured = true;
    row.commits = commits;

    const avui::Size size{kWorkloadWidth, kWorkloadHeight};
    VirtualClock clock;
    // The backend retains its sequence callback through shutdown.
    std::uint64_t sequence = 0;
    std::unique_ptr<Backend> backend;
    HeadlessBackend* headless = nullptr;
    CountingSinkTransport* sink = nullptr;
    if (name == "headless") {
        auto owned = std::make_unique<HeadlessBackend>(
            HeadlessBackend::Config{size});
        headless = owned.get();
        backend = std::move(owned);
    } else if (name == "ansi-vt") {
        auto owned_sink = std::make_unique<CountingSinkTransport>(size);
        sink = owned_sink.get();
        avui::backend::EnvHints environment;
        environment.term = "xterm-256color";
        environment.lang = "en_US.UTF-8";
        AnsiVtBackend::Config config;
        config.environment = environment;
        config.enable_active_probes = false;
        config.enable_probe_cache = false;
        backend = std::make_unique<AnsiVtBackend>(
            std::move(owned_sink), clock,
            [&sequence] { return ++sequence; }, config);
    } else {
        throw std::runtime_error("no in-process measurement for backend " + name);
    }

    try {
        FramePipeline pipeline{*backend, clock};
        std::vector<PerfText*> nodes;
        for (int index = 0; index < kWorkloadWidgets; ++index) {
            const int row_at = index % std::max(1, kWorkloadHeight - 1);
            const int column =
                (index * 13) %
                std::max(1, kWorkloadWidth - static_cast<int>(kWorkloadText.size()));
            char suffix[8];
            std::snprintf(suffix, sizeof(suffix), "%02d", index);
            auto node = std::make_unique<PerfText>(
                reversed_text() + suffix, avui::Point{column, row_at});
            nodes.push_back(node.get());
            pipeline.mount("w" + std::to_string(index), std::move(node));
        }

        const auto start = std::chrono::steady_clock::now();
        backend->initialize();
        pipeline.invalidate_all();
        auto metrics = pipeline.render_frame_now();
        if (!metrics.has_value() || !metrics->commit_succeeded) {
            throw std::runtime_error(
                "performance workload failed its warm-up frame");
        }
        const auto warmup_end = std::chrono::steady_clock::now();
        row.first_frame_latency_s =
            std::chrono::duration<double>(warmup_end - start).count();

        const std::uint64_t baseline_bytes =
            sink != nullptr ? sink->written_bytes() : 0;

        for (std::int64_t iteration = 0; iteration < commits; ++iteration) {
            clock.advance_ms(16);
            for (std::size_t index = 0; index < nodes.size(); ++index) {
                nodes[index]->set_body(
                    steady_body(static_cast<int>(iteration),
                    static_cast<int>(index)));
            }
            pipeline.invalidate_all();
            metrics = pipeline.render_frame_now();
            if (!metrics.has_value() || !metrics->commit_succeeded) {
                throw std::runtime_error(
                    "performance workload failed a steady commit");
            }
        }
        const auto steady_end = std::chrono::steady_clock::now();
        const double elapsed_s =
            std::chrono::duration<double>(steady_end - warmup_end).count();

        row.commits_per_s =
            elapsed_s > 0.0
                ? static_cast<double>(commits) / elapsed_s
                : std::numeric_limits<double>::infinity();
        if (sink != nullptr) {
            row.bytes_per_frame =
                static_cast<double>(sink->written_bytes() - baseline_bytes) /
                static_cast<double>(commits);
        } else if (headless != nullptr) {
            row.bytes_per_frame = static_cast<double>(
                headless->snapshot().serialize().size());
        }
    } catch (...) {
        backend->shutdown();
        throw;
    }
    backend->shutdown();
    return row;
}

} // namespace avui_perf

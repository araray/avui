// Per-backend performance rows, gtest mirror (AVUI-BCK-022).
//
// The C++ leg of the same evidence the Python harness
// (tests/portability/backend_performance.py + its pytest mirror) produces:
// a real bounded measurement of every compiled, measurable backend against
// the shared ceilings (headless as the denominator), a deterministic
// seeded-regression proof that the gate trips, and the requirement that
// unmeasurable backends publish a concrete reason.
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include "perf_workload.hpp"

namespace {

using avui_perf::PerfRow;

std::vector<PerfRow> unmeasurable_rows_with_reasons() {
    std::vector<PerfRow> rows;
    PerfRow ncurses;
    ncurses.backend = "ncurses";
    ncurses.measured = false;
    ncurses.reason = avui_perf::ncurses_unmeasurable_reason();
    rows.push_back(ncurses);
    for (const auto& spec :
         {avui_perf::windows_console_row(),
          avui_perf::windows_console_legacy_row(),
          avui_perf::windows_conpty_row()}) {
        PerfRow row;
        row.backend = spec.first;
        row.measured = false;
        row.reason = spec.second;
        rows.push_back(row);
    }
    return rows;
}

PerfRow fabricated_row(const std::string& backend,
                       double commits_per_s,
                       double first_frame_latency_s,
                       double bytes_per_frame) {
    PerfRow row;
    row.backend = backend;
    row.measured = true;
    row.commits_per_s = commits_per_s;
    row.first_frame_latency_s = first_frame_latency_s;
    row.bytes_per_frame = bytes_per_frame;
    row.commits = 24;
    return row;
}

// In-budget fabricated baseline (no timing involved), derived from the
// ceilings so it stays in-budget under any future calibration: headless
// sits at floor*2 / ceiling/2, ansi-vt at a clamped 2x of headless.
std::vector<PerfRow> fabricated_baseline() {
    const avui_perf::RowCeilings* headless_limits =
        avui_perf::ceilings_for("headless");
    const avui_perf::RowCeilings* ansi_limits =
        avui_perf::ceilings_for("ansi-vt");
    const PerfRow headless = fabricated_row(
        "headless",
        headless_limits->commits_per_s_min * 2.0,
        headless_limits->first_frame_latency_s_max / 2.0,
        headless_limits->bytes_per_frame_max / 2.0);
    return {
        headless,
        fabricated_row(
            "ansi-vt",
            std::max(
                std::min(headless.commits_per_s * 2.0,
                         ansi_limits->commits_per_s_min * 2.0),
                ansi_limits->commits_per_s_min),
            std::min(headless.first_frame_latency_s * 2.0,
                     ansi_limits->first_frame_latency_s_max / 2.0),
            std::min(headless.bytes_per_frame * 2.0,
                     ansi_limits->bytes_per_frame_max / 2.0)),
    };
}

} // namespace

TEST(BackendPerformanceRows, MeasuredRowsHoldCeilingsAndHeadlessRatios) {
    std::vector<PerfRow> rows;
    rows.push_back(avui_perf::measure_backend("headless", 24));
    rows.push_back(avui_perf::measure_backend("ansi-vt", 24));
    for (const PerfRow& row : unmeasurable_rows_with_reasons()) {
        rows.push_back(row);
    }

    for (const PerfRow& row : rows) {
        if (!row.measured) {
            continue;
        }
        EXPECT_GT(row.commits_per_s, 0.0) << row.backend;
        EXPECT_GT(row.bytes_per_frame, 0.0) << row.backend;
        EXPECT_GE(row.first_frame_latency_s, 0.0) << row.backend;
        EXPECT_EQ(row.commits, 24) << row.backend;
    }
    for (const std::string& violation : avui_perf::evaluate_rows(rows)) {
        ADD_FAILURE() << violation;
    }
}

TEST(BackendPerformanceRows, SeededRegressionTripsGate) {
    const std::vector<PerfRow> baseline = fabricated_baseline();
    ASSERT_TRUE(avui_perf::evaluate_rows(baseline).empty())
        << "fabricated baseline must pass before seeding";

    for (const char* backend_name : {"headless", "ansi-vt"}) {
        const avui_perf::RowCeilings* limits =
            avui_perf::ceilings_for(backend_name);
        ASSERT_NE(limits, nullptr);
        for (const char* field :
             {"commits_per_s", "first_frame_latency_s", "bytes_per_frame"}) {
            std::vector<PerfRow> seeded = baseline;
            PerfRow& victim = seeded.front().backend == backend_name
                                  ? seeded.front()
                                  : seeded.back();
            const double breach = avui_perf::seeded_breach(field, *limits);
            if (std::string(field) == "commits_per_s") {
                victim.commits_per_s = breach;
            } else if (std::string(field) == "first_frame_latency_s") {
                victim.first_frame_latency_s = breach;
            } else {
                victim.bytes_per_frame = breach;
            }
            const std::vector<std::string> violations =
                avui_perf::evaluate_rows(seeded);
            EXPECT_FALSE(violations.empty())
                << backend_name << "/" << field
                << ": seeded breach did not trip the gate";
        }
    }
}

TEST(BackendPerformanceRows, UnmeasurableBackendsReportReasons) {
    for (const PerfRow& row : unmeasurable_rows_with_reasons()) {
        EXPECT_FALSE(row.reason.empty()) << row.backend;
        EXPECT_TRUE(avui_perf::evaluate_rows({row}).empty())
            << row.backend << ": reasoned unmeasurable row must pass";
    }

    PerfRow reasonless;
    reasonless.backend = "ncurses";
    reasonless.measured = false;
    const std::vector<std::string> violations =
        avui_perf::evaluate_rows({reasonless});
    ASSERT_EQ(violations.size(), 1u);
    EXPECT_NE(violations.front().find("unmeasurable without a reason"),
              std::string::npos);
}

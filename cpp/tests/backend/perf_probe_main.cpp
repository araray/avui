// Native per-backend performance probe (AVUI-BCK-022), the C++ runtime's
// row producer. The Python harness (tests/portability/backend_performance.py)
// spawns this binary, ingests its JSON-lines rows, and folds them into the
// same gate evaluation as its own in-process rows.
//
// Semantics are the shared ones of cpp/tests/backend/perf_workload.hpp
// (which this probe and its gtest mirror both use). Backends that cannot be
// measured on this host are still published, with a concrete reason; a
// measurement that cannot run at all aborts the probe (non-zero exit), which
// the harness reports. Exit 0 otherwise: the publication gate — not this
// process — decides pass/fail.
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "perf_workload.hpp"

namespace {

std::int64_t parse_commits(int argc, char** argv) {
    for (int index = 1; index < argc; ++index) {
        if (std::strcmp(argv[index], "--commits") == 0 &&
            index + 1 < argc) {
            return std::atoll(argv[++index]);
        }
    }
    return avui_perf::kDefaultCommits;
}

void emit(const nlohmann::json& row) {
    std::printf("%s\n", row.dump().c_str());
}

void emit_measured(const avui_perf::PerfRow& row) {
    nlohmann::json record;
    record["kind"] = "backend-perf";
    record["runtime"] = "cpp";
    record["backend"] = row.backend;
    record["measured"] = true;
    record["commits_per_s"] = row.commits_per_s;
    record["bytes_per_frame"] = row.bytes_per_frame;
    record["first_frame_latency_s"] = row.first_frame_latency_s;
    record["commits"] = row.commits;
    emit(record);
}

void emit_unmeasurable(const std::string& backend, const std::string& reason) {
    nlohmann::json record;
    record["kind"] = "backend-perf";
    record["runtime"] = "cpp";
    record["backend"] = backend;
    record["measured"] = false;
    record["reason"] = reason;
    emit(record);
}

} // namespace

int main(int argc, char** argv) {
    const std::int64_t commits = parse_commits(argc, argv);

    for (const char* backend : {"headless", "ansi-vt"}) {
        emit_measured(avui_perf::measure_backend(backend, commits));
    }

    emit_unmeasurable("ncurses", avui_perf::ncurses_unmeasurable_reason());
    emit_unmeasurable(avui_perf::windows_console_row().first,
                       avui_perf::windows_console_row().second);
    emit_unmeasurable(avui_perf::windows_console_legacy_row().first,
                       avui_perf::windows_console_legacy_row().second);
    emit_unmeasurable(avui_perf::windows_conpty_row().first,
                       avui_perf::windows_conpty_row().second);
    return 0;
}

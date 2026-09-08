// Load/construction invariant harness (AVUI-CPP-016/017), run as a dedicated
// subprocess by test_embedding_no_side_effects.cpp: from a clean process,
// exercising the embedding API must leave the host's locale, signal
// dispositions, thread census, and stdout/stderr byte streams untouched, and
// must not install any signal handler — the only permitted signal interaction
// is the transient chained SIGWINCH handler of the ANSI/VT backend while a
// real terminal session is active (not exercised here; headless backend).
//
// The harness redirects stdout/stderr to temporary files for the duration of
// the AVUI work, verifies they stayed byte-empty, then reports through saved
// copies of the original descriptors. Exit status is the failure count.
#include <clocale>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#if defined(_WIN32)
int main() {
    std::cout << "SKIP windows host\n";
    return 0;
}
#else

#include <csignal>
#include <fcntl.h>
#include <unistd.h>

#include <avui/backend/headless.hpp>
#include <avui/runtime/embedding.hpp>
#include <avui/runtime/terminal_session.hpp>

namespace {

struct SignalSnapshot {
    int signal = 0;
    struct sigaction action {};
};

int thread_count() {
    std::ifstream status("/proc/self/status");
    std::string line;
    while (std::getline(status, line)) {
        if (line.rfind("Threads:", 0) == 0) {
            return std::atoi(line.c_str() + 8);
        }
    }
    return -1;
}

std::vector<SignalSnapshot> snapshot_signals() {
    const int watched[] = {SIGWINCH, SIGINT, SIGTERM, SIGHUP,
                           SIGPIPE,  SIGTSTP, SIGCHLD};
    std::vector<SignalSnapshot> snapshots;
    for (const int signal : watched) {
        SignalSnapshot snapshot;
        snapshot.signal = signal;
        if (sigaction(signal, nullptr, &snapshot.action) == 0) {
            snapshots.push_back(snapshot);
        }
    }
    return snapshots;
}

bool same_disposition(const struct sigaction& a, const struct sigaction& b) {
    return a.sa_handler == b.sa_handler && a.sa_flags == b.sa_flags;
}

std::string describe_signal(int signal) {
    switch (signal) {
    case SIGWINCH: return "SIGWINCH";
    case SIGINT: return "SIGINT";
    case SIGTERM: return "SIGTERM";
    case SIGHUP: return "SIGHUP";
    case SIGPIPE: return "SIGPIPE";
    case SIGTSTP: return "SIGTSTP";
    case SIGCHLD: return "SIGCHLD";
    default: return "signal";
    }
}

} // namespace

int main() {
    int failures = 0;
    std::vector<std::string> report;

    // Redirect stdout/stderr so any AVUI write to the host streams is
    // observable as bytes in the capture files.
    std::fflush(nullptr);
    const int saved_out = dup(STDOUT_FILENO);
    const int saved_err = dup(STDERR_FILENO);
    char out_template[] = "/tmp/avui_e1_stdout_XXXXXX";
    char err_template[] = "/tmp/avui_e1_stderr_XXXXXX";
    const int captured_out = mkstemp(out_template);
    const int captured_err = mkstemp(err_template);
    if (saved_out < 0 || saved_err < 0 || captured_out < 0 ||
        captured_err < 0) {
        std::cerr << "harness setup failure\n";
        return 64;
    }
    dup2(captured_out, STDOUT_FILENO);
    dup2(captured_err, STDERR_FILENO);

    const std::string locale_before =
        std::setlocale(LC_ALL, nullptr) == nullptr
            ? std::string()
            : std::string(std::setlocale(LC_ALL, nullptr));
    const std::vector<SignalSnapshot> signals_before = snapshot_signals();
    const int threads_before = thread_count();

    // Exercise the embedding surface: construction, cross-thread posting,
    // headless acquisition, bounded cycles, worker completion, release.
    {
        avui::RuntimeOptions options;
        options.app_id = "harness.no_side_effects";
        options.log_sink = [](const avui::observability::LogRecord&) {};
        avui::Runtime runtime(std::move(options));

        avui::backend::HeadlessBackend backend{
            avui::backend::HeadlessBackend::Config{avui::Size{24, 8}, "probe",
                                                   8}};
        avui::TerminalOptions terminal_options;
        terminal_options.external_backend = &backend;
        avui::TerminalSession terminal(runtime, terminal_options);

        bool posted = false;
        (void)runtime.post_to_ui([&] { posted = true; });
        (void)runtime.run_loop_once();
        if (!posted) {
            ++failures;
            report.push_back("post_to_ui did not drain");
        }

        bool worker_done = false;
        const avui::WorkerHandle worker =
            runtime.spawn_worker([] {}, [&](const avui::WorkerOutcome&) {
                worker_done = true;
            });
        for (int attempt = 0; attempt < 2000 && !worker_done; ++attempt) {
            (void)runtime.run_loop_once();
            usleep(1000);
        }
        if (!worker_done || !worker.done()) {
            ++failures;
            report.push_back("spawn_worker completion missing");
        }

        (void)runtime.request_shutdown("harness done");
        (void)runtime.run_loop_once();
        terminal.release();
        terminal.release(); // idempotent
    }

    // Invariants after all AVUI objects are gone.
    std::fflush(nullptr);
    if (lseek(captured_out, 0, SEEK_END) != 0) {
        ++failures;
        report.push_back("stdout received bytes");
    }
    if (lseek(captured_err, 0, SEEK_END) != 0) {
        ++failures;
        report.push_back("stderr received bytes");
    }

    const char* locale_after = std::setlocale(LC_ALL, nullptr);
    if (locale_after == nullptr || locale_before != locale_after) {
        ++failures;
        report.push_back("locale mutated");
    }

    const std::vector<SignalSnapshot> signals_after = snapshot_signals();
    for (const SignalSnapshot& before : signals_before) {
        bool matched = false;
        for (const SignalSnapshot& after : signals_after) {
            if (before.signal == after.signal) {
                matched = true;
                if (!same_disposition(before.action, after.action)) {
                    ++failures;
                    report.push_back("signal disposition changed: " +
                                     describe_signal(before.signal));
                }
            }
        }
        if (!matched) {
            ++failures;
            report.push_back("signal snapshot lost: " +
                             describe_signal(before.signal));
        }
    }

    // Worker threads must be joined when the runtime is gone.
    const int threads_after = thread_count();
    if (threads_before > 0 && threads_after != threads_before) {
        ++failures;
        report.push_back("thread census changed: " +
                         std::to_string(threads_before) + " -> " +
                         std::to_string(threads_after));
    }

    // Report through the saved host descriptors.
    dup2(saved_out, STDOUT_FILENO);
    dup2(saved_err, STDERR_FILENO);
    close(saved_out);
    close(saved_err);
    close(captured_out);
    close(captured_err);
    unlink(out_template);
    unlink(err_template);

    for (const std::string& line : report) {
        std::cout << "FAIL " << line << "\n";
    }
    std::cout << (failures == 0 ? "PASS" : "FAIL") << " failures=" << failures
              << "\n";
    return failures;
}

#endif

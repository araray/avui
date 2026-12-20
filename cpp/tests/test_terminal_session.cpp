// TerminalSession RAII matrix — acquisition ownership, structured
// terminal.already_acquired, move semantics, idempotent release,
// same-runtime re-acquisition (lifecycle rebirth), host-driven resize,
// and restoration-before-error ordering on every failure path
// (AVUI-CPP-018/019, AVUI-REL-011/012).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/core/error.hpp>
#include <avui/runtime/embedding.hpp>
#include <avui/runtime/terminal_session.hpp>

namespace {

using avui::Error;
using avui::ErrorCategory;
using avui::ErrorScope;

// Records the order of restoration and diagnostic events.
struct OrderingLog {
    std::vector<std::string> events;
    std::size_t index_of(const std::string& needle) const {
        for (std::size_t i = 0; i < events.size(); ++i) {
            if (events[i].find(needle) != std::string::npos) {
                return i;
            }
        }
        return events.size();
    }
};

class ScriptedBackend : public avui::backend::HeadlessBackend {
public:
    ScriptedBackend(OrderingLog& log, avui::Size size = {40, 10})
        : HeadlessBackend(Config{size, "test", 32}), log_(log) {}

    const avui::backend::CapabilityProfile& initialize() override {
        ++initialize_calls;
        if (fail_initialize) {
            log_.events.push_back("initialize:throw");
            throw avui::backend::BackendError(
                avui::backend::BackendErrorKind::Fatal, "initialize",
                "injected acquisition failure");
        }
        return HeadlessBackend::initialize();
    }

    void shutdown() override {
        ++shutdown_calls;
        log_.events.push_back("restored");
        HeadlessBackend::shutdown();
    }

    bool commit() override {
        if (fail_fatal_commit) {
            log_.events.push_back("commit:fatal");
            throw avui::backend::BackendError(
                avui::backend::BackendErrorKind::Fatal, "commit",
                "injected terminal loss");
        }
        return HeadlessBackend::commit();
    }

    bool resize(avui::Size new_size) override {
        return refuse_resize ? false : HeadlessBackend::resize(new_size);
    }

    int initialize_calls = 0;
    int shutdown_calls = 0;
    bool fail_initialize = false;
    bool fail_fatal_commit = false;
    bool refuse_resize = false;

private:
    OrderingLog& log_;
};

struct Fixture {
    OrderingLog log;
    avui::RuntimeOptions options;
    ScriptedBackend backend{log};

    Fixture() {
        options.app_id = "test.terminal";
        options.log_sink = [&](const avui::observability::LogRecord& record) {
            log.events.push_back(std::string("diagnostic:") +
                                 std::string(record.message));
        };
    }

    avui::TerminalOptions terminal_options() {
        avui::TerminalOptions terminal;
        terminal.external_backend = &backend;
        return terminal;
    }
};

TEST(TerminalSession, AcquisitionNegotiatesThroughFirstFrame) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);
    {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        ASSERT_TRUE(terminal.acquired());
        EXPECT_EQ(terminal.capabilities(), &fixture.backend.capabilities());
        EXPECT_TRUE(fixture.backend.initialized());
        EXPECT_TRUE(runtime.writer_bound());
        EXPECT_TRUE(runtime.is_writer_thread());
        EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
        EXPECT_EQ(&terminal.runtime(), &runtime);
    }
    // Destruction released and restored the terminal exactly once.
    EXPECT_EQ(fixture.backend.shutdown_calls, 1);
    EXPECT_FALSE(runtime.writer_bound());
}

// Covers AVUI-BCK-001: duplicate terminal acquisition is a structured
// error; the single-writer terminal owner stays intact.
TEST(TerminalSession, DuplicateAcquisitionIsStructuredError) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession first(runtime, fixture.terminal_options());

    // AVUI-PLG-025. Repeat the refusal before inspecting the live state.
    for (int attempt = 0; attempt < 2; ++attempt) {
        try {
            avui::TerminalSession second(runtime, fixture.terminal_options());
            FAIL() << "second acquisition must throw";
        } catch (const Error& error) {
            EXPECT_EQ(error.code(), "terminal.already_acquired");
            EXPECT_EQ(error.category(), ErrorCategory::Runtime);
            EXPECT_TRUE(error.retry_safe());
            EXPECT_EQ(error.context().at("reason"), "runtime_terminal_acquired");
        }
    }
    // The active session is untouched: no abort, no corruption, still usable.
    EXPECT_TRUE(first.acquired());
    EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    EXPECT_EQ(fixture.backend.shutdown_calls, 0);
    EXPECT_NO_THROW((void)runtime.run_loop_once());

    // Acquiring again on the same session object is the same error class.
    try {
        first.acquire(runtime, fixture.terminal_options());
        FAIL() << "re-acquire on an active session must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.already_acquired");
        EXPECT_EQ(error.context().at("reason"), "session_already_acquired");
    }
    EXPECT_TRUE(first.acquired());
}

TEST(TerminalSession, MoveTransfersOwnershipAndMovedFromIsEmpty) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession source(runtime, fixture.terminal_options());

    avui::TerminalSession moved(std::move(source));
    EXPECT_FALSE(source.acquired());
    EXPECT_TRUE(moved.acquired());
    // The moved-from shell is inert: no release, no restoration yet.
    EXPECT_EQ(fixture.backend.shutdown_calls, 0);
    try {
        (void)source.session();
        FAIL() << "moved-from session access must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.not_acquired");
    }
    // The moved-to session is fully functional.
    EXPECT_NO_THROW((void)runtime.run_loop_once());

    // Move-assigning over an acquired session releases the current one first.
    Fixture second_fixture;
    avui::Runtime second_runtime(second_fixture.options);
    avui::TerminalSession target(second_runtime,
                                 second_fixture.terminal_options());
    target = std::move(moved);
    EXPECT_EQ(second_fixture.backend.shutdown_calls, 1); // target released
    EXPECT_FALSE(moved.acquired());
    EXPECT_TRUE(target.acquired());
    EXPECT_EQ(&target.runtime(), &runtime);
}

TEST(TerminalSession, ReleaseIsIdempotentAndReacquisitionWorks) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal;
    EXPECT_FALSE(terminal.acquired());
    terminal.release(); // idempotent on an empty session: no-op
    EXPECT_EQ(fixture.backend.shutdown_calls, 0);

    terminal.acquire(runtime, fixture.terminal_options());
    ASSERT_TRUE(terminal.acquired());
    terminal.release();
    EXPECT_FALSE(terminal.acquired());
    EXPECT_EQ(fixture.backend.shutdown_calls, 1);
    EXPECT_TRUE(fixture.backend.shutdown_called());
    // Orderly release ends the application TERMINATED, not FAILED.
    EXPECT_EQ(runtime.application().state(), avui::AppState::TERMINATED);
    EXPECT_EQ(runtime.application().shutdown_reason(),
              "terminal session released");
    terminal.release(); // repeated release stays a no-op
    EXPECT_EQ(fixture.backend.shutdown_calls, 1);

    // The runtime claim is free and Runtime::ensure_live_application
    // rebirths the dead lifecycle, so a same-runtime re-acquisition
    // acquires cleanly: a fresh Application with the same identity in
    // the same storage — proven by the restarted lifecycle fields.
    avui::TerminalSession again(runtime, fixture.terminal_options());
    EXPECT_TRUE(again.acquired());
    EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
    EXPECT_EQ(runtime.application().shutdown_reason(), ""); // fresh lifecycle
    EXPECT_EQ(runtime.application().app_id(), "test.terminal");
    EXPECT_EQ(fixture.backend.initialize_calls, 2);

    // The rebirth note was emitted after restoration and before the new
    // acquisition diagnostic.
    const std::size_t restored = fixture.log.index_of("restored");
    const std::size_t reborn = fixture.log.index_of("reborn");
    ASSERT_NE(restored, fixture.log.events.size());
    ASSERT_NE(reborn, fixture.log.events.size());
    EXPECT_LT(restored, reborn);
    bool acquired_after_rebirth = false;
    for (std::size_t i = reborn + 1; i < fixture.log.events.size(); ++i) {
        if (fixture.log.events[i].find("terminal session acquired") !=
            std::string::npos) {
            acquired_after_rebirth = true;
            break;
        }
    }
    EXPECT_TRUE(acquired_after_rebirth);

    again.release();
    EXPECT_EQ(fixture.backend.shutdown_calls, 2);

    // A fresh runtime acquires the released terminal cleanly.
    avui::Runtime second_runtime(fixture.options);
    avui::TerminalSession next(second_runtime, fixture.terminal_options());
    EXPECT_TRUE(next.acquired());
    EXPECT_EQ(fixture.backend.initialize_calls, 3);
    next.release();
    EXPECT_EQ(fixture.backend.shutdown_calls, 3);
}

// Host-driven resize (AVUI-BCK-011): the session routes the backend resize,
// notifies with the harness-identical view.resized event, settles before
// returning, and reports the effective size; refusals and released
// sessions are structured errors.
TEST(TerminalSession, HostDrivenResizeSettlesAndReports) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);

    // An empty session resizes nothing.
    avui::TerminalSession empty;
    try {
        (void)empty.resize(avui::Size{80, 24});
        FAIL() << "resize on an empty session must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.not_acquired");
    }

    avui::TerminalSession terminal(runtime, fixture.terminal_options());
    std::vector<avui::Event> seen;
    (void)terminal.session().set_event_handler(
        [&seen](avui::Event& event) { seen.push_back(event); });

    const avui::Size reported = terminal.resize(avui::Size{100, 30});
    EXPECT_EQ(reported.width, 100);
    EXPECT_EQ(reported.height, 30);
    EXPECT_EQ(fixture.backend.size().width, 100);
    EXPECT_EQ(fixture.backend.size().height, 30);

    // Exactly one notification, in the harness-identical shape.
    ASSERT_EQ(seen.size(), 1u);
    EXPECT_EQ(seen[0].type, "view.resized");
    EXPECT_EQ(seen[0].source, "backend:headless");
    EXPECT_EQ(seen[0].phase, avui::EventPhase::Direct);
    ASSERT_TRUE(seen[0].payload.contains("old"));
    ASSERT_TRUE(seen[0].payload.contains("new"));
    EXPECT_EQ(seen[0].payload["old"]["width"], 40);
    EXPECT_EQ(seen[0].payload["old"]["height"], 10);
    EXPECT_EQ(seen[0].payload["new"]["width"], 100);
    EXPECT_EQ(seen[0].payload["new"]["height"], 30);

    // A refusing backend declines host-driven resize structurally.
    fixture.backend.refuse_resize = true;
    // AVUI-PLG-025. Repeat the refusal before inspecting the live state.
    for (int attempt = 0; attempt < 2; ++attempt) {
        try {
            (void)terminal.resize(avui::Size{80, 24});
            FAIL() << "refused resize must throw";
        } catch (const Error& error) {
            EXPECT_EQ(error.code(), "terminal.resize_unsupported");
            EXPECT_TRUE(error.retry_safe());
        }
    }
    EXPECT_EQ(fixture.backend.size().width, 100); // size unchanged

    // A released session resizes nothing.
    terminal.release();
    try {
        (void)terminal.resize(avui::Size{80, 24});
        FAIL() << "resize after release must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.not_acquired");
    }
}

TEST(TerminalSession, UnavailableBackendIsStructuredError) {
    avui::Runtime runtime; // no factory injected anywhere
    try {
        avui::TerminalSession terminal(runtime);
        FAIL() << "acquisition without a backend source must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.unavailable");
        EXPECT_EQ(error.category(), ErrorCategory::Runtime);
    }

    avui::RuntimeOptions options;
    options.backend_factory = [] { return nullptr; };
    avui::Runtime null_factory_runtime(std::move(options));
    try {
        avui::TerminalSession terminal(null_factory_runtime);
        FAIL() << "null factory result must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.unavailable");
    }
    // The failed runtimes stay acquirable once a backend is supplied.
    Fixture fixture;
    avui::TerminalSession recovered(null_factory_runtime,
                                    fixture.terminal_options());
    EXPECT_TRUE(recovered.acquired());
}

TEST(TerminalSession, StartupFailureRestoresBeforeErrorAndDiagnostics) {
    Fixture fixture;
    fixture.backend.fail_initialize = true;
    avui::Runtime runtime(fixture.options);

    try {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        FAIL() << "acquisition must fail";
    } catch (const Error& error) {
        // Restoration already happened when the error reached the host.
        EXPECT_EQ(fixture.backend.shutdown_calls, 1);
        EXPECT_EQ(error.code(), "terminal.acquisition_failed");
        EXPECT_EQ(error.category(), ErrorCategory::Runtime);
        ASSERT_FALSE(error.causes().empty());
        EXPECT_EQ(error.causes().front().type, "BackendError");
        EXPECT_NE(error.what(), nullptr);
    }
    // Ordering (AVUI-REL-012): restoration precedes the failure diagnostic.
    const std::size_t restored = fixture.log.index_of("restored");
    const std::size_t diagnostic =
        fixture.log.index_of("diagnostic:terminal session acquisition failed");
    ASSERT_NE(restored, fixture.log.events.size());
    ASSERT_NE(diagnostic, fixture.log.events.size());
    EXPECT_LT(restored, diagnostic);

    // The runtime claim was released: a fresh runtime acquires cleanly.
    fixture.backend.fail_initialize = false;
    avui::Runtime recovered_runtime(fixture.options);
    avui::TerminalSession recovered(recovered_runtime,
                                    fixture.terminal_options());
    EXPECT_TRUE(recovered.acquired());
}

TEST(TerminalSession, PartialStartupFailureRestoresTerminal) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);
    // The backend acquires but the mandatory first frame never commits.
    fixture.backend.fail_next_commits(1);

    try {
        avui::TerminalSession terminal(runtime, fixture.terminal_options());
        FAIL() << "partial startup failure must throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "terminal.acquisition_failed");
        EXPECT_EQ(fixture.backend.shutdown_calls, 1);
        ASSERT_FALSE(error.causes().empty());
        EXPECT_EQ(error.causes().front().type, "RuntimeSessionError");
    }
    EXPECT_EQ(runtime.application().state(), avui::AppState::TERMINATED);
    // Recovery path stays open for a fresh runtime.
    avui::Runtime recovered_runtime(fixture.options);
    avui::TerminalSession recovered(recovered_runtime,
                                    fixture.terminal_options());
    EXPECT_TRUE(recovered.acquired());
}

TEST(TerminalSession, FatalLoopFailureRestoresBeforePropagation) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());

    fixture.backend.fail_fatal_commit = true;
    terminal.pipeline().invalidate_all();

    try {
        (void)runtime.run_loop();
        FAIL() << "fatal backend failure must propagate";
    } catch (const avui::backend::BackendError&) {
        // Restoration preceded propagation (AVUI-REL-011/012).
        EXPECT_EQ(fixture.backend.shutdown_calls, 1);
    }
    EXPECT_LT(fixture.log.index_of("commit:fatal"),
              fixture.log.index_of("restored"));
    EXPECT_NE(runtime.application().state(), avui::AppState::RUNNING);

    // Idempotent release after a fatal path: restoration already ran.
    terminal.release();
    EXPECT_EQ(fixture.backend.shutdown_calls, 1);
}

TEST(TerminalSession, SuspendResumeRoundTripsThroughSession) {
    Fixture fixture;
    avui::Runtime runtime(fixture.options);
    avui::TerminalSession terminal(runtime, fixture.terminal_options());
    ASSERT_EQ(fixture.backend.initialize_calls, 1);

    bool external_ran = false;
    terminal.suspend_for([&] {
        external_ran = true;
        // Terminal ownership is released inside the suspension window.
        EXPECT_TRUE(fixture.backend.shutdown_called());
    });
    EXPECT_TRUE(external_ran);
    EXPECT_EQ(fixture.backend.initialize_calls, 2); // reacquired
    EXPECT_EQ(runtime.application().state(), avui::AppState::RUNNING);
}

} // namespace

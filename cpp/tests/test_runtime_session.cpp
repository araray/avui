// Executable runtime seam: ordered backend acquisition/first-frame/restore,
// queue-mediated normalized input, bounded cycles, host/EOF shutdown, and
// exception-safe single-writer behavior (AVUI-RUN-004/007/029/030/033/039).
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#if !defined(_WIN32)
#include <sys/stat.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#endif

#include <avui/backend/headless.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/session.hpp>

namespace {

class TextRoot final : public avui::render::Paintable {
public:
    avui::Size measure(avui::Size available) override { return available; }
    void arrange(avui::Rect final_rect) override { rect_ = final_rect; }
    void paint(avui::Painter& painter) const override {
        painter.write_text(rect_.origin, text, avui::Style{});
    }

    std::string text = "ready";

private:
    avui::Rect rect_;
};

class ResumeFailBackend final : public avui::backend::HeadlessBackend {
public:
    using HeadlessBackend::HeadlessBackend;

    const avui::backend::CapabilityProfile& initialize() override {
        if (++initialize_calls_ == 2) {
            throw avui::backend::BackendError(
                avui::backend::BackendErrorKind::Fatal, "initialize",
                "injected resume failure");
        }
        return HeadlessBackend::initialize();
    }

private:
    int initialize_calls_ = 0;
};

avui::Event input_text(std::string text) {
    avui::Event event;
    event.type = "input.text";
    event.source = "backend:headless";
    event.payload = {{"text", std::move(text)}};
    return event;
}

avui::Event resized(int width) {
    avui::Event event;
    event.type = "view.resized";
    event.source = "backend:headless";
    event.phase = avui::EventPhase::Direct;
    event.payload = {{"old", {{"width", width - 1}, {"height", 5}}},
                     {"new", {{"width", width}, {"height", 5}}}};
    return event;
}

struct Fixture {
    avui::VirtualClock clock;
    avui::Application app{"runtime", clock};
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{20, 5}, "test", 32}};
    avui::render::FramePipeline pipeline{backend, clock};
    TextRoot root;

    Fixture() { pipeline.mount_ref("root", &root); }
};

TEST(RuntimeSession, ConstructionIsInertAndStartupCommitsBeforeRunning) {
    Fixture fixture;
    bool committed_at_running = false;
    fixture.app.add_lifecycle_observer(
        [&](const avui::LifecycleNotification& note) {
            if (note.to == avui::AppState::RUNNING) {
                committed_at_running = fixture.backend.commits_succeeded() == 1;
            }
        });

    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    EXPECT_FALSE(fixture.backend.initialized());

    session.start();
    EXPECT_EQ(fixture.app.state(), avui::AppState::RUNNING);
    EXPECT_TRUE(fixture.backend.initialized());
    EXPECT_TRUE(committed_at_running);
    ASSERT_NE(session.capabilities(), nullptr);
    EXPECT_EQ(session.capabilities()->size, (avui::Size{20, 5}));
    EXPECT_EQ(fixture.backend.plain_text(), "ready\n\n\n\n");

    EXPECT_EQ(session.request_shutdown("host request"),
              avui::PostResult::Accepted);
    const avui::RuntimeCycle stopped = session.run_cycle();
    EXPECT_EQ(stopped.queue_messages, 1u);
    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(fixture.backend.shutdown_called());
}

TEST(RuntimeSession, SuccessfulFrameAppliesDeferredViewRemoval) {
    Fixture fixture;
    fixture.app.views().add("main");
    ASSERT_TRUE(fixture.app.views().activate("main", "startup"));
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    session.start();

    fixture.app.views().terminate("main", "closed");
    EXPECT_TRUE(fixture.app.views().contains("main"));
    fixture.clock.advance_ms(34); // pass the default 30 fps frame gate
    const avui::RuntimeCycle cycle = session.run_cycle();
    EXPECT_TRUE(cycle.frame_committed);
    EXPECT_FALSE(fixture.app.views().contains("main"));

    EXPECT_EQ(session.request_shutdown("done"), avui::PostResult::Accepted);
    (void)session.run_cycle();
}

TEST(RuntimeSession, ApplicationRejectsTwoLiveRuntimeOwners) {
    Fixture fixture;
    avui::RuntimeSession first{fixture.app, fixture.backend, fixture.pipeline};
    EXPECT_THROW((avui::RuntimeSession{fixture.app, fixture.backend,
                                       fixture.pipeline}),
                 avui::RuntimeSessionError);
}

TEST(RuntimeSession, UnstartedDestructionRemovesLifecycleHooks) {
    Fixture fixture;
    {
        avui::RuntimeSession unused{fixture.app, fixture.backend,
                                    fixture.pipeline};
    }
    (void)fixture.app.set_step_hook(
        "commit_first_frame", [](avui::Application& app) {
            app.confirm_first_frame_committed();
        });
    EXPECT_NO_THROW(fixture.app.run_startup());
    EXPECT_FALSE(fixture.backend.initialized());
    fixture.app.run_shutdown("lifecycle only");
}

TEST(RuntimeSession, FullRunRoutesInputThroughQueueThenHonorsRequestedStop) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    std::vector<avui::Event> delivered;
    session.set_event_handler([&](avui::Event& event) {
        delivered.push_back(event);
        fixture.root.text = event.payload.at("text").get<std::string>();
        fixture.pipeline.invalidate_all();
        (void)session.request_shutdown("input handler quit");
    });
    fixture.backend.push_event(input_text("done"));

    session.run();

    ASSERT_EQ(delivered.size(), 1u);
    EXPECT_GT(delivered.front().seq, 0u);
    EXPECT_EQ(delivered.front().ts_ms, 0);
    EXPECT_EQ(fixture.app.shutdown_reason(), "input handler quit");
    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(fixture.backend.shutdown_called());
}

TEST(RuntimeSession, ResizeCoalescingDeliversTheLatestPayload) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    std::vector<int> widths;
    session.set_event_handler([&](avui::Event& event) {
        widths.push_back(event.payload.at("new").at("width").get<int>());
    });
    fixture.backend.push_event(resized(21));
    fixture.backend.push_event(resized(22));
    session.start();

    const avui::RuntimeCycle cycle = session.run_cycle();
    EXPECT_EQ(cycle.backend_events, 2u);
    EXPECT_EQ(widths, (std::vector<int>{22}));
    EXPECT_EQ(fixture.app.queue().counters(avui::Lane::Input).coalesced, 1u);

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimeSession, BackendEndOfInputBecomesPreemptiveLaneZeroShutdown) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    session.start();
    fixture.backend.request_shutdown();

    const avui::RuntimeCycle cycle = session.run_cycle();
    EXPECT_TRUE(cycle.shutdown_requested);
    EXPECT_EQ(cycle.queue_messages, 1u);
    EXPECT_EQ(fixture.app.shutdown_reason(), "end of input");
    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(fixture.backend.shutdown_called());
}

TEST(RuntimeSession, FailedFirstCommitRestoresBeforeErrorEscapes) {
    Fixture fixture;
    fixture.backend.fail_next_commits(1);
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};

    EXPECT_THROW(session.start(), avui::RuntimeSessionError);
    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(fixture.backend.shutdown_called());
    EXPECT_EQ(fixture.backend.commits_succeeded(), 0u);
}

TEST(RuntimeSession, DestructionOfStartedSessionPerformsOrderedRestore) {
    Fixture fixture;
    {
        avui::RuntimeSession session{fixture.app, fixture.backend,
                                     fixture.pipeline};
        session.start();
        ASSERT_TRUE(fixture.backend.initialized());
    }
    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    EXPECT_EQ(fixture.app.shutdown_reason(), "runtime session destroyed");
    EXPECT_TRUE(fixture.backend.shutdown_called());
}

TEST(RuntimeSession, HandlerFailureRestoresBeforeErrorEscapes) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    session.set_event_handler([](avui::Event&) {
        throw std::runtime_error("handler failed");
    });
    fixture.backend.push_event(input_text("boom"));
    session.start();

    EXPECT_THROW((void)session.run_cycle(), std::runtime_error);
    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(fixture.backend.shutdown_called());
}

TEST(RuntimeSession, OnlyStartingThreadMayDriveBackendAndFrames) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    session.start();

    std::atomic<bool> rejected{false};
    std::thread worker([&] {
        try {
            (void)session.run_cycle();
        } catch (const avui::RuntimeSessionError&) {
            rejected = true;
        }
    });
    worker.join();

    EXPECT_TRUE(rejected.load());
    EXPECT_EQ(fixture.app.state(), avui::AppState::RUNNING);
    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimeSession, PumpBoundPreservesBackendBackpressureAcrossCycles) {
    Fixture fixture;
    avui::RuntimeSessionConfig config;
    config.max_backend_events_per_cycle = 3;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline,
                                 config};
    std::size_t delivered = 0;
    session.set_event_handler([&](avui::Event&) { ++delivered; });
    for (int i = 0; i < 8; ++i) {
        fixture.backend.push_event(input_text(std::to_string(i)));
    }
    session.start();

    EXPECT_EQ(session.run_cycle().backend_events, 3u);
    EXPECT_EQ(delivered, 3u);
    EXPECT_EQ(session.run_cycle().backend_events, 3u);
    EXPECT_EQ(delivered, 6u);
    EXPECT_EQ(session.run_cycle().backend_events, 2u);
    EXPECT_EQ(delivered, 8u);

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimeSession, ManagedSuspensionReacquiresAndRepairsInOrder) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    std::vector<std::string> order;
    std::vector<std::string> provider_deliveries;
    session.set_suspension_hooks(avui::RuntimeSuspensionHooks{
        [&] { order.push_back("pause"); },
        [&](const avui::backend::CapabilityProfile& profile) {
            order.push_back("reacquired:" + std::to_string(profile.size.width) +
                            "x" + std::to_string(profile.size.height));
        },
        [&] { order.push_back("resume"); },
    });
    session.start();

    session.suspend_for([&] {
        order.push_back("activity");
        EXPECT_EQ(fixture.app.state(), avui::AppState::SUSPENDED);
        EXPECT_TRUE(fixture.app.queue().runtime_suspended());
        EXPECT_FALSE(fixture.backend.initialized());

        avui::Message provider;
        provider.lane = avui::Lane::Provider;
        provider.fn = [&] { provider_deliveries.push_back("delivered"); };
        EXPECT_EQ(fixture.app.queue().post(std::move(provider)),
                  avui::PostResult::Accepted);
        EXPECT_EQ(fixture.app.drain_once(), 0u);
        EXPECT_TRUE(provider_deliveries.empty());

        fixture.backend.resize(avui::Size{24, 6});
        fixture.root.text = "resumed";
    });

    EXPECT_EQ(order, (std::vector<std::string>{"pause", "activity",
                                                "reacquired:24x6", "resume"}));
    EXPECT_EQ(fixture.app.state(), avui::AppState::RUNNING);
    EXPECT_FALSE(fixture.app.queue().runtime_suspended());
    EXPECT_TRUE(session.backend_started());
    EXPECT_FALSE(session.suspension_in_progress());
    ASSERT_NE(session.capabilities(), nullptr);
    EXPECT_EQ(session.capabilities()->size, (avui::Size{24, 6}));
    EXPECT_EQ(fixture.pipeline.viewport(), (avui::Size{24, 6}));
    EXPECT_EQ(fixture.backend.plain_text().substr(0, 7), "resumed");
    EXPECT_EQ(fixture.backend.commits_succeeded(), 2u);
    EXPECT_EQ(session.run_cycle().queue_messages, 1u);
    EXPECT_EQ(provider_deliveries, (std::vector<std::string>{"delivered"}));

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimeSession, SuspensionHookMayReplaceItselfDuringDelivery) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    std::size_t calls = 0;
    auto lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_lifetime = lifetime;
    session.set_suspension_hooks(avui::RuntimeSuspensionHooks{
        [&session, &calls, held = lifetime, weak_lifetime] {
            ++calls;
            session.set_suspension_hooks({});
            EXPECT_FALSE(weak_lifetime.expired());
            EXPECT_EQ(*held, 1);
        },
        {},
        {},
    });
    lifetime.reset();
    session.start();

    session.suspend_for([] {});
    EXPECT_EQ(calls, 1u);
    EXPECT_TRUE(weak_lifetime.expired());

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimeSession, ClearPolicyRepairsAfterSuspendedActivityFailure) {
    Fixture fixture;
    avui::RuntimeSessionConfig config;
    config.suspend_frame_policy = avui::SuspendFramePolicy::Clear;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline,
                                 config};
    session.start();

    try {
        session.suspend_for([&] {
            EXPECT_EQ(fixture.backend.plain_text(), "\n\n\n\n");
            EXPECT_THROW(session.suspend_for([] {}),
                         avui::RuntimeSessionError);
            throw std::runtime_error("editor failed");
        });
        FAIL() << "expected suspended activity failure";
    } catch (const std::runtime_error& error) {
        EXPECT_STREQ(error.what(), "editor failed");
    }

    EXPECT_EQ(fixture.app.state(), avui::AppState::RUNNING);
    EXPECT_EQ(fixture.backend.plain_text().substr(0, 5), "ready");
    EXPECT_EQ(fixture.backend.commits_succeeded(), 3u);
    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

TEST(RuntimeSession, ResumeFailureRestoresAndTerminatesBeforeEscaping) {
    avui::VirtualClock clock;
    avui::Application app{"resume-failure", clock};
    ResumeFailBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{20, 5}, "test", 8}};
    avui::render::FramePipeline pipeline{backend, clock};
    TextRoot root;
    pipeline.mount_ref("root", &root);
    avui::RuntimeSession session{app, backend, pipeline};
    session.start();

    EXPECT_THROW(session.suspend_for([] {}), avui::backend::BackendError);
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(backend.shutdown_called());
    EXPECT_FALSE(session.backend_started());
    EXPECT_FALSE(session.suspension_in_progress());
}

TEST(RuntimeSession, LifecycleShutdownDuringSuspensionDoesNotReacquire) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    session.start();

    session.suspend_for([&] {
        EXPECT_EQ(session.request_shutdown("stop while suspended"),
                  avui::PostResult::Accepted);
        EXPECT_EQ(fixture.app.drain_once(), 1u);
        EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    });

    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(fixture.backend.shutdown_called());
    EXPECT_FALSE(fixture.backend.initialized());
    EXPECT_FALSE(session.backend_started());
    EXPECT_FALSE(session.suspension_in_progress());
    EXPECT_EQ(fixture.backend.commits_succeeded(), 1u);
}

#if !defined(_WIN32)
// ---------------------------------------------------------------------------
// Strict-stdio session wiring (AVUI-PLG-026/027/028), POSIX-only: the guard's
// descriptor layer is compile-deferred on Windows exactly as in
// test_stdio_guard.cpp. A scripted non-headless profile drives the
// install/release decisions deterministically — the headless transport
// itself never writes to the raw descriptors, so no real terminal exists.
// ---------------------------------------------------------------------------

// Redirects fds 1/2 onto a private temp file standing in for the terminal,
// so a test can prove byte-exactly what reached the raw descriptors.
// `restore()` puts the real descriptors back so gtest failure output is
// visible while the temp file stays available for content assertions.
class FakeTerminal {
public:
    FakeTerminal() {
        char pattern[] = "/tmp/avui_runtime_session_XXXXXX";
        file_fd_ = ::mkstemp(pattern);
        // The scratch lives only as its descriptor: unlink now so no name
        // is ever left behind in /tmp, while dup2/read keep working on
        // the open inode for as long as the object lives.
        ::unlink(pattern);
        real_out_ = ::dup(1);
        real_err_ = ::dup(2);
        ::dup2(file_fd_, 1);
        ::dup2(file_fd_, 2);
    }

    ~FakeTerminal() {
        restore();
        ::close(file_fd_);
        file_fd_ = -1;
    }

    void restore() {
        if (restored_) {
            return;
        }
        restored_ = true;
        ::dup2(real_out_, 1);
        ::dup2(real_err_, 2);
        ::close(real_out_);
        ::close(real_err_);
        real_out_ = -1;
        real_err_ = -1;
    }

    std::string content() {
        std::string out;
        char buffer[4096];
        ::lseek(file_fd_, 0, SEEK_SET);
        for (;;) {
            const long received =
                static_cast<long>(::read(file_fd_, buffer, sizeof(buffer)));
            if (received <= 0) {
                break;
            }
            out.append(buffer, static_cast<std::size_t>(received));
        }
        ::lseek(file_fd_, 0, SEEK_END);
        return out;
    }

private:
    int real_out_ = -1;
    int real_err_ = -1;
    int file_fd_ = -1;
    bool restored_ = false;
};

// The headless transport carrying a scripted identity: initialize() hands
// the session a profile whose backend name is not "headless", so the
// strict-stdio install decision sees a terminal-owning backend while
// every frame write stays in memory (the scripted-profile ctor forces
// the "headless" backend name, so this override is the seam that
// carries a non-headless identity).
class ScriptedTerminalBackend final : public avui::backend::HeadlessBackend {
public:
    explicit ScriptedTerminalBackend(
        avui::backend::HeadlessBackend::Config config)
        : HeadlessBackend(std::move(config)) {}

    const avui::backend::CapabilityProfile& initialize() override {
        HeadlessBackend::initialize();
        scripted_ = HeadlessBackend::capabilities();
        scripted_.backend.name = "scripted-terminal";
        return scripted_;
    }

private:
    avui::backend::CapabilityProfile scripted_;
};

TEST(RuntimeSession, StrictStdioGuardIsSkippedOnHeadlessBackends) {
    Fixture fixture;
    avui::RuntimeSessionConfig config;
    config.strict_stdio = true;
    avui::RuntimeSession session{fixture.app, fixture.backend,
                                 fixture.pipeline, config};
    session.start();

    FakeTerminal terminal;
    EXPECT_FALSE(session.stdio_capture_active());
    std::cout << "stray on headless\n"; // no guard: reaches the terminal
    std::cout.flush();
    terminal.restore();

    EXPECT_NE(terminal.content().find("stray on headless"),
              std::string::npos);
    EXPECT_EQ(session.request_shutdown("done"), avui::PostResult::Accepted);
    (void)session.run_cycle();
    EXPECT_EQ(fixture.app.state(), avui::AppState::TERMINATED);
}

TEST(RuntimeSession, StrictStdioGuardEscalatesIostreamWrites) {
    avui::VirtualClock clock;
    avui::Application app{"strict-iostream", clock};
    ScriptedTerminalBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{20, 5}}};
    avui::render::FramePipeline pipeline{backend, clock};
    TextRoot root;
    pipeline.mount_ref("root", &root);
    avui::RuntimeSessionConfig config;
    config.strict_stdio = true;
    avui::RuntimeSession session{app, backend, pipeline, config};

    FakeTerminal terminal;
    session.start();
    EXPECT_TRUE(session.stdio_capture_active());
    bool escalated = false;
    std::string violation_code;
    try {
        std::cout << "stray iostream write\n";
    } catch (const avui::Error& violation) {
        escalated = true;
        violation_code = std::string(violation.code());
    }
    std::cout.clear();
    EXPECT_EQ(session.request_shutdown("done"), avui::PostResult::Accepted);
    (void)session.run_cycle();
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(backend.shutdown_called());
    EXPECT_FALSE(session.stdio_capture_active());
    terminal.restore();

    ASSERT_TRUE(escalated) << "expected the strict stdio violation";
    EXPECT_EQ(violation_code, "runtime.strict_stdio_write");
    EXPECT_EQ(terminal.content().find("stray iostream write"),
              std::string::npos);
}

TEST(RuntimeSession, StrictStdioGuardEscalatesDescriptorWritesThroughTheQueue) {
    avui::VirtualClock clock;
    avui::Application app{"strict-descriptor", clock};
    ScriptedTerminalBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{20, 5}}};
    avui::render::FramePipeline pipeline{backend, clock};
    TextRoot root;
    pipeline.mount_ref("root", &root);
    avui::RuntimeSessionConfig config;
    config.strict_stdio = true;
    avui::RuntimeSession session{app, backend, pipeline, config};

    FakeTerminal terminal;
    session.start();
    EXPECT_TRUE(session.stdio_capture_active());
    const std::string stray = "stray descriptor write\n";
    (void)::write(1, stray.data(), stray.size());

    // The guard's reader thread delivers the violation through the posted
    // lifecycle-lane escalation; the writer thread raises it on the next
    // cycle (python parity: the scheduled pending failure).
    bool escalated = false;
    std::string violation_code;
    for (int attempt = 0; attempt < 200 && !escalated; ++attempt) {
        if (app.queue().depth(avui::Lane::Lifecycle) > 0) {
            try {
                (void)session.run_cycle();
            } catch (const avui::Error& violation) {
                escalated = true;
                violation_code = std::string(violation.code());
            }
        } else {
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }
    }
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(backend.shutdown_called());
    EXPECT_FALSE(session.stdio_capture_active());
    terminal.restore();

    ASSERT_TRUE(escalated) << "expected the scheduled strict stdio failure";
    EXPECT_EQ(violation_code, "runtime.strict_stdio_write");
    EXPECT_EQ(terminal.content().find("stray descriptor write"),
              std::string::npos);
}

TEST(RuntimeSession, StrictStdioGuardReleasesAcrossManagedSuspension) {
    avui::VirtualClock clock;
    avui::Application app{"strict-suspension", clock};
    ScriptedTerminalBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{20, 5}}};
    avui::render::FramePipeline pipeline{backend, clock};
    TextRoot root;
    pipeline.mount_ref("root", &root);
    avui::RuntimeSessionConfig config;
    config.strict_stdio = true;
    avui::RuntimeSession session{app, backend, pipeline, config};
    session.start();
    EXPECT_TRUE(session.stdio_capture_active());

    bool released_during_activity = false;
    session.suspend_for(
        [&] { released_during_activity = !session.stdio_capture_active(); });
    EXPECT_TRUE(released_during_activity);
    EXPECT_TRUE(session.stdio_capture_active());
    EXPECT_EQ(app.state(), avui::AppState::RUNNING);

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_FALSE(session.stdio_capture_active());
}
#endif

} // namespace

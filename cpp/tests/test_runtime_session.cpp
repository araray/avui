// Executable runtime seam: ordered backend acquisition/first-frame/restore,
// queue-mediated normalized input, bounded cycles, host/EOF shutdown, and
// exception-safe single-writer behavior (AVUI-RUN-004/007/029/030/033/039).
#include <gtest/gtest.h>

#include <atomic>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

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

} // namespace

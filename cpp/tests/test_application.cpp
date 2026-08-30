// Application FSM: legal/illegal transitions (AVUI-RUN-025),
// sequence-numbered notifications (AVUI-RUN-026), startup/shutdown step
// ordering (AVUI-RUN-029/030), cleanup aggregation (AVUI-RUN-031).
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/runtime/application.hpp>

namespace {

void confirm_first_frame(avui::Application& app) {
    (void)app.set_step_hook("commit_first_frame", [](avui::Application& owner) {
        owner.confirm_first_frame_committed();
    });
}

TEST(Application, ConstructionTouchesNoTerminal) {
    avui::Application app("test-app");
    EXPECT_EQ(app.state(), avui::AppState::CREATED);
    EXPECT_EQ(app.app_id(), "test-app");
}

TEST(Application, ConstructionAndCallbacksRejectEmptyInputs) {
    EXPECT_THROW(avui::Application(""), std::invalid_argument);
    avui::VirtualClock clock;
    EXPECT_THROW(avui::Application("", clock), std::invalid_argument);

    avui::Application app("test-app");
    EXPECT_THROW(app.add_lifecycle_observer({}), std::invalid_argument);
    EXPECT_THROW(app.set_step_hook("", [](avui::Application&) {}),
                 std::invalid_argument);
    EXPECT_THROW(app.set_step_hook("validate_config", {}),
                 std::invalid_argument);
}

TEST(Application, LifecycleObserverRegistrationUsesAStableSnapshot) {
    avui::Application app("test-app");
    int late_calls = 0;
    bool installed = false;
    app.add_lifecycle_observer(
        [&](const avui::LifecycleNotification&) {
            if (!installed) {
                installed = true;
                app.add_lifecycle_observer(
                    [&](const avui::LifecycleNotification&) { ++late_calls; });
            }
        });

    app.transition(avui::AppState::VALIDATING, "validate");
    EXPECT_EQ(late_calls, 0);
    app.transition(avui::AppState::STARTING, "validated");
    EXPECT_EQ(late_calls, 1);
}

TEST(Application, StepHookMutationUsesAStableSnapshot) {
    avui::Application app("test-app");
    int removed_calls = 0;
    int late_calls = 0;
    avui::Application::StepHookId removed = 0;
    app.set_step_hook("validate_config", [&](avui::Application& owner) {
        EXPECT_TRUE(owner.remove_step_hook(removed));
        owner.set_step_hook("validate_config",
                            [&](avui::Application&) { ++late_calls; });
    });
    removed = app.set_step_hook(
        "validate_config", [&](avui::Application&) { ++removed_calls; });
    confirm_first_frame(app);

    app.run_startup();
    EXPECT_EQ(removed_calls, 1);
    EXPECT_EQ(late_calls, 0);
    app.run_shutdown("done");
}

TEST(Application, StartupRunsStepsInSpecOrder) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    app.run_startup();
    EXPECT_EQ(app.state(), avui::AppState::RUNNING);
    // AVUI-RUN-029: the fixed 11-step ordering of §4.3.3.
    EXPECT_EQ(app.executed_steps(), avui::Application::startup_step_names());
    ASSERT_EQ(app.executed_steps().size(), 11u);
    // Steps 1-3 (validation) precede backend acquisition (step 5).
    EXPECT_EQ(app.executed_steps()[0], "validate_config");
    EXPECT_EQ(app.executed_steps()[4], "acquire_backend");
}

TEST(Application, StartupCannotEnterRunningWithoutCommittedFirstFrame) {
    avui::Application app("test-app");
    EXPECT_THROW(app.run_startup(), avui::LifecycleError);
    EXPECT_EQ(app.state(), avui::AppState::FAILED);
    app.run_shutdown("failed startup cleanup");
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
}

TEST(Application, ShutdownRunsStepsInSpecOrder) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    app.run_startup();
    app.run_shutdown("user quit");
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_EQ(app.shutdown_reason(), "user quit");

    const auto& executed = app.executed_steps();
    std::vector<std::string> shutdown_steps(
        executed.begin() + 11, executed.end());
    EXPECT_EQ(shutdown_steps, avui::Application::shutdown_step_names());
    // Queue rejects new non-lane-0 work after shutdown admission.
    avui::Message msg;
    msg.lane = avui::Lane::Input;
    msg.fn = [] {};
    EXPECT_EQ(app.queue().post(std::move(msg)), avui::PostResult::Rejected);
    // Root scope cancelled and torn down by steps 4-5.
    EXPECT_TRUE(app.root_scope().torn_down());
}

TEST(Application, ShutdownFromCreatedSkipsRestoration) {
    // §4.3.1 rule 7: CREATED -> TERMINATED abandons before terminal
    // acquisition and requires no restoration.
    avui::Application app("test-app");
    bool cleaned = false;
    app.root_scope().on_cleanup([&] { cleaned = true; });
    avui::Message queued;
    queued.lane = avui::Lane::Input;
    queued.fn = [] {};
    ASSERT_EQ(app.queue().post(std::move(queued)), avui::PostResult::Accepted);
    app.run_shutdown("never started");
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(app.cleanup_errors().empty());
    EXPECT_TRUE(cleaned);
    EXPECT_TRUE(app.root_scope().torn_down());
    EXPECT_EQ(app.queue().depth(avui::Lane::Input), 0u);
    avui::Message rejected;
    rejected.lane = avui::Lane::Input;
    rejected.fn = [] {};
    EXPECT_EQ(app.queue().post(std::move(rejected)),
              avui::PostResult::Rejected);
}

TEST(Application, ShutdownCancelsTimersOwnedByTheRootScope) {
    avui::VirtualClock clock;
    avui::Application app("test-app", clock);
    int fired = 0;
    app.scheduler().call_later(50, [&] { ++fired; });
    app.scheduler().call_every(25, [&] { ++fired; });
    ASSERT_EQ(app.scheduler().pending_count(), 2u);

    app.run_shutdown("timer ownership test");

    EXPECT_TRUE(app.root_scope().torn_down());
    EXPECT_EQ(app.scheduler().pending_count(), 0u);
    clock.advance_ms(100);
    EXPECT_EQ(app.drain_once(), 0u);
    EXPECT_EQ(fired, 0);
}

TEST(Application, ShutdownFromValidatingAlsoClosesRuntimeOwnership) {
    avui::Application app("test-app");
    bool cleaned = false;
    app.root_scope().on_cleanup([&] { cleaned = true; });
    app.transition(avui::AppState::VALIDATING, "validate");

    app.run_shutdown("validation abandoned");
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(cleaned);
    EXPECT_TRUE(app.root_scope().torn_down());
    EXPECT_TRUE(app.queue().shutdown_admission());
}

TEST(Application, IllegalTransitionsThrowTypedError) {
    avui::Application app("test-app");
    EXPECT_TRUE(app.can_transition(avui::AppState::VALIDATING));
    EXPECT_FALSE(app.can_transition(avui::AppState::RUNNING));
    try {
        app.transition(avui::AppState::RUNNING, "skip validation");
        FAIL() << "expected LifecycleError";
    } catch (const avui::LifecycleError& e) {
        EXPECT_EQ(e.current_state(), avui::AppState::CREATED);
        EXPECT_EQ(e.app_id(), "test-app");
        EXPECT_FALSE(e.operation().empty());
    }
    // TERMINATED is absorbing.
    app.transition(avui::AppState::TERMINATED, "abandon");
    EXPECT_THROW(app.transition(avui::AppState::RUNNING, "revive"),
                 avui::LifecycleError);
}

TEST(Application, FullLegalPathThroughTheMatrix) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    app.run_startup();
    app.transition(avui::AppState::SUSPENDED, "host suspend");
    app.transition(avui::AppState::RUNNING, "resume");
    app.transition(avui::AppState::FAILED, "fatal");
    app.run_shutdown("cleanup after failure"); // FAILED -> STOPPING -> ...
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
}

TEST(Application, SuspensionGatesOrdinaryQueuesAndDueTimersUntilResume) {
    avui::VirtualClock clock;
    avui::Application app("test-app", clock);
    confirm_first_frame(app);
    app.run_startup();
    std::vector<std::string> log;

    avui::Message provider;
    provider.lane = avui::Lane::Provider;
    provider.fn = [&] { log.push_back("provider"); };
    ASSERT_EQ(app.queue().post(std::move(provider)),
              avui::PostResult::Accepted);
    app.scheduler().call_later(0, [&] { log.push_back("timer"); });
    avui::Message lifecycle;
    lifecycle.lane = avui::Lane::Lifecycle;
    lifecycle.fn = [&] { log.push_back("lifecycle"); };
    ASSERT_EQ(app.queue().post(std::move(lifecycle)),
              avui::PostResult::Accepted);

    app.transition(avui::AppState::SUSPENDED, "managed suspension");
    EXPECT_TRUE(app.queue().runtime_suspended());
    EXPECT_EQ(app.drain_once(), 1u);
    EXPECT_EQ(log, (std::vector<std::string>{"lifecycle"}));
    EXPECT_EQ(app.queue().depth(avui::Lane::Provider), 1u);

    app.transition(avui::AppState::RUNNING, "resume");
    EXPECT_FALSE(app.queue().runtime_suspended());
    EXPECT_EQ(app.drain_once(), 2u);
    EXPECT_EQ(log, (std::vector<std::string>{"lifecycle", "provider", "timer"}));
    app.run_shutdown("done");
}

TEST(Application, NotificationsAreSequenceNumberedAndMonotonic) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    std::vector<avui::LifecycleNotification> notes;
    app.add_lifecycle_observer(
        [&](const avui::LifecycleNotification& n) { notes.push_back(n); });

    app.run_startup();
    app.run_shutdown("done");

    ASSERT_EQ(notes.size(), 5u); // ->VALIDATING ->STARTING ->RUNNING ->STOPPING ->TERMINATED
    EXPECT_EQ(notes[0].from, avui::AppState::CREATED);
    EXPECT_EQ(notes[0].to, avui::AppState::VALIDATING);
    EXPECT_EQ(notes[4].from, avui::AppState::STOPPING);
    EXPECT_EQ(notes[4].to, avui::AppState::TERMINATED);
    for (std::size_t i = 1; i < notes.size(); ++i) {
        EXPECT_GT(notes[i].sequence, notes[i - 1].sequence);
    }
}

TEST(Application, RepeatedStopRequestsCreateNoNewTransitions) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    std::vector<avui::LifecycleNotification> notes;
    app.add_lifecycle_observer(
        [&](const avui::LifecycleNotification& n) { notes.push_back(n); });
    app.run_startup();
    app.run_shutdown("first");
    app.run_shutdown("second"); // AVUI-RUN-026 rule 6
    app.run_shutdown("third");
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_EQ(app.shutdown_reason(), "first"); // immutable reason
    const auto count = std::count_if(
        notes.begin(), notes.end(), [](const avui::LifecycleNotification& n) {
            return n.to == avui::AppState::STOPPING ||
                   n.to == avui::AppState::TERMINATED;
        });
    EXPECT_EQ(count, 2u); // one STOPPING, one TERMINATED
}

TEST(Application, CleanupErrorsAreAggregatedNotFatal) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    app.run_startup();
    // A failing unmount hook is recorded and cleanup proceeds
    // (AVUI-RUN-031): the termination marker still lands.
    app.set_step_hook("unmount_tree", [](avui::Application&) {
        throw std::runtime_error("unmount hook exploded");
    });
    app.run_shutdown("quit");
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    ASSERT_EQ(app.cleanup_errors().size(), 1u);
    EXPECT_NE(app.cleanup_errors()[0].find("unmount_tree"),
              std::string::npos);
    const auto& executed = app.executed_steps();
    EXPECT_EQ(executed.back(), "apply_exit_policy");
}

TEST(Application, UnmountHooksRunBeforeViewAndRootScopeFinalization) {
    avui::Application app("test-app");
    app.views().add("main");
    avui::Scope& view_scope = app.views().lifecycle_scope("main");
    confirm_first_frame(app);
    app.run_startup();
    bool hook_saw_live_scopes = false;
    app.set_step_hook("unmount_tree", [&](avui::Application& owner) {
        hook_saw_live_scopes = !owner.root_scope().torn_down() &&
                               !view_scope.torn_down() &&
                               owner.views().contains("main");
    });

    app.run_shutdown("quit");

    EXPECT_TRUE(hook_saw_live_scopes);
    EXPECT_TRUE(app.root_scope().torn_down());
    EXPECT_FALSE(app.views().contains("main"));
}

TEST(Application, ShutdownObserverFailureCannotSkipCleanup) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    app.add_lifecycle_observer([](const avui::LifecycleNotification& note) {
        if (note.to == avui::AppState::STOPPING) {
            throw std::runtime_error("observer exploded");
        }
    });
    app.run_startup();

    EXPECT_NO_THROW(app.run_shutdown("quit"));
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(app.root_scope().torn_down());
    ASSERT_EQ(app.cleanup_errors().size(), 1u);
    EXPECT_NE(app.cleanup_errors()[0].find("transition observer"),
              std::string::npos);
}

TEST(Application, ScopeCleanupAggregateRetainsEveryFailure) {
    avui::Application app("test-app");
    confirm_first_frame(app);
    app.run_startup();
    app.root_scope().on_cleanup(
        [] { throw std::runtime_error("first cleanup"); });
    app.root_scope().on_cleanup(
        [] { throw std::invalid_argument("second cleanup"); });
    bool restored = false;
    app.set_step_hook("restore_terminal",
                      [&](avui::Application&) { restored = true; });

    EXPECT_NO_THROW(app.run_shutdown("quit"));
    EXPECT_EQ(app.state(), avui::AppState::TERMINATED);
    EXPECT_TRUE(restored);
    ASSERT_EQ(app.cleanup_errors().size(), 2u);
    EXPECT_NE(app.cleanup_errors()[0].find("second cleanup"),
              std::string::npos);
    EXPECT_NE(app.cleanup_errors()[1].find("first cleanup"),
              std::string::npos);
}

TEST(Application, DrainOnceDrivesQueueAndScheduler) {
    avui::VirtualClock clock;
    avui::Application app("test-app", clock);
    std::vector<std::string> log;

    avui::Message msg;
    msg.lane = avui::Lane::Input;
    msg.fn = [&] { log.push_back("input"); };
    ASSERT_EQ(app.queue().post(std::move(msg)), avui::PostResult::Accepted);
    app.scheduler().call_later(50, [&] { log.push_back("timer"); });

    EXPECT_EQ(app.drain_once(), 1u); // timer not due yet
    EXPECT_EQ(log, (std::vector<std::string>{"input"}));

    clock.advance_ms(50);
    app.drain(100);
    EXPECT_EQ(log, (std::vector<std::string>{"input", "timer"}));
}

TEST(Application, QueueAndNotificationsShareSequenceDomain) {
    avui::Application app("test-app");
    std::vector<std::uint64_t> observed;
    app.add_lifecycle_observer(
        [&](const avui::LifecycleNotification& n) {
            observed.push_back(n.sequence);
        });
    // Accept one queue message first; lifecycle notifications must number
    // higher (one total order, AVUI-RUN-033).
    avui::Message msg;
    msg.lane = avui::Lane::Internal;
    msg.fn = [] {};
    ASSERT_EQ(app.queue().post(std::move(msg)), avui::PostResult::Accepted);
    app.transition(avui::AppState::VALIDATING, "go");
    ASSERT_EQ(observed.size(), 1u);
    EXPECT_EQ(observed[0], 2u);
}

} // namespace

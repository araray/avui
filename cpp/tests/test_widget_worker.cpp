// Qualified-name custom-widget worker tests — AVUI-WID-034.
#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <thread>
#include <type_traits>
#include <vector>

#include <avui/core/error.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/widget_worker.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::test {
namespace {

std::mutex blocker_mutex;
std::condition_variable blocker_cv;
bool blocker_started = false;
bool blocker_release = false;

nlohmann::json double_payload(const nlohmann::json& input) {
    return {{"value", input.at("value").get<int>() * 2}};
}

nlohmann::json throwing_payload(const nlohmann::json&) {
    throw std::runtime_error("private worker failure");
}

nlohmann::json binary_payload(const nlohmann::json&) {
    return nlohmann::json::binary({1, 2, 3});
}

nlohmann::json blocking_payload(const nlohmann::json& input) {
    std::unique_lock<std::mutex> lock(blocker_mutex);
    blocker_started = true;
    blocker_cv.notify_all();
    blocker_cv.wait(lock, [] { return blocker_release; });
    return input;
}

void reset_blocker() {
    std::lock_guard<std::mutex> lock(blocker_mutex);
    blocker_started = false;
    blocker_release = false;
}

void release_blocker() {
    {
        std::lock_guard<std::mutex> lock(blocker_mutex);
        blocker_release = true;
    }
    blocker_cv.notify_all();
}

bool wait_for_blocker() {
    std::unique_lock<std::mutex> lock(blocker_mutex);
    return blocker_cv.wait_for(lock, std::chrono::seconds(5),
                               [] { return blocker_started; });
}

bool wait_for_provider_depth(Queue& queue, std::size_t depth) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(5);
    while (queue.depth(Lane::Provider) < depth &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::yield();
    }
    return queue.depth(Lane::Provider) >= depth;
}

bool wait_for_worker_state(WidgetWorkerFacility& facility,
                           Queue& queue, std::uint64_t task_id,
                           WorkerState state) {
    // Poll the snapshot while draining so every observed state is already
    // backed by a queued record before the next drain collects it.
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(5);
    while (std::chrono::steady_clock::now() < deadline) {
        (void)queue.drain(256);
        const auto snapshot = facility.snapshot(task_id);
        if (snapshot.has_value() && snapshot->state == state) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return false;
}

std::vector<std::string> sorted_keys(const nlohmann::json& object) {
    std::vector<std::string> keys;
    for (auto it = object.begin(); it != object.end(); ++it) {
        keys.push_back(it.key());
    }
    std::sort(keys.begin(), keys.end());
    return keys;
}

// One record posted mid-drain (e.g. by a timer callback running inside the
// same drain cycle) is only delivered by a second pass — the corpus
// driver drains twice per drain op for exactly this reason.
void drain_all(Queue& queue) {
    (void)queue.drain(256);
    (void)queue.drain(256);
}

TEST(WidgetWorker, RegistryRequiresQualifiedFreeFunctionsAndBothOrigins) {
    WidgetWorkerRegistry registry;
    EXPECT_FALSE(
        registry.add<double_payload>("double", "test").ok);

    ASSERT_TRUE(registry.add<double_payload>("test::double_payload", "first")
                    .ok);
    const auto duplicate = registry.add<double_payload>(
        "test::double_payload", "second");
    EXPECT_FALSE(duplicate.ok);
    EXPECT_NE(duplicate.diagnostic.find("first"), std::string::npos);
    EXPECT_NE(duplicate.diagnostic.find("second"), std::string::npos);
    const auto replaced = registry.add<double_payload>(
        "test::double_payload", "second", true);
    EXPECT_TRUE(replaced.ok);
    EXPECT_NE(replaced.diagnostic.find("first"), std::string::npos);
    EXPECT_NE(replaced.diagnostic.find("second"), std::string::npos);

    const int offset = 1;
    const auto closure = [offset](const nlohmann::json& input) {
        return input.at("value").get<int>() + offset;
    };
    static_assert(!std::is_convertible_v<decltype(closure),
                                         WidgetWorkerFunction>);
    EXPECT_EQ(registry.names(),
              std::vector<std::string>{"test::double_payload"});
}

TEST(WidgetWorker, WorkRunsOffWriterAndCompletionReturnsThroughLaneTwo) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    WidgetWorkerFacility facility(queue, scheduler, executor);
    ASSERT_TRUE(facility.registry()
                    .add<double_payload>("test::double_payload", "test")
                    .ok);
    const std::thread::id writer = std::this_thread::get_id();
    std::vector<WidgetWorkerCompletion> completions;
    bool delivered_on_writer = false;
    const auto submission = facility.submit(
        "test::double_payload", {{"value", 21}},
        [&](const WidgetWorkerCompletion& completion) {
            delivered_on_writer = std::this_thread::get_id() == writer;
            completions.push_back(completion);
        });
    ASSERT_TRUE(submission.accepted);
    // The provider lane also carries the lifecycle records, so exact drain
    // counts are not deterministic; what is deterministic is that nothing
    // delivers before a drain and the completion only appears once the
    // executor thread has run the work.
    ASSERT_TRUE(wait_for_provider_depth(queue, 1));
    EXPECT_TRUE(completions.empty());
    const auto completion_deadline = std::chrono::steady_clock::now() +
                                    std::chrono::seconds(5);
    while (completions.empty() &&
           std::chrono::steady_clock::now() < completion_deadline) {
        (void)queue.drain(256);
        if (completions.empty()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
    ASSERT_EQ(completions.size(), 1u);
    EXPECT_TRUE(delivered_on_writer);
    EXPECT_TRUE(completions[0].ok);
    EXPECT_EQ(completions[0].result, nlohmann::json({{"value", 42}}));
    EXPECT_EQ(facility.counters().submitted, 1u);
    EXPECT_EQ(facility.counters().delivered, 1u);
    EXPECT_EQ(facility.inspect()["registered_functions"],
              nlohmann::json::array({"test::double_payload"}));
    facility.close();
    executor->shutdown();
}

TEST(WidgetWorker, FailuresAreTypedAndCancelledScopesSuppressDelivery) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    WidgetWorkerFacility facility(queue, scheduler, executor);
    ASSERT_TRUE(facility.registry()
                    .add<throwing_payload>("test::throwing_payload", "test")
                    .ok);
    ASSERT_TRUE(facility.registry()
                    .add<binary_payload>("test::binary_payload", "test")
                    .ok);
    ASSERT_TRUE(facility.registry()
                    .add<blocking_payload>("test::blocking_payload", "test")
                    .ok);
    std::vector<WidgetWorkerCompletion> completions;
    ASSERT_TRUE(facility
                    .submit("test::throwing_payload", nullptr,
                            [&](const auto& value) {
                                completions.push_back(value);
                            })
                    .accepted);
    ASSERT_TRUE(facility
                    .submit("test::binary_payload", nullptr,
                            [&](const auto& value) {
                                completions.push_back(value);
                            })
                    .accepted);
    // Drain until both typed completions arrive; exact drain counts are not
    // deterministic because the lifecycle records share the provider lane.
    const auto completion_deadline = std::chrono::steady_clock::now() +
                                    std::chrono::seconds(5);
    while (completions.size() < 2 &&
           std::chrono::steady_clock::now() < completion_deadline) {
        (void)queue.drain(256);
        if (completions.size() < 2) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
    ASSERT_EQ(completions.size(), 2u);
    EXPECT_EQ(completions[0].error,
              WidgetWorkerErrorCode::FunctionFailure);
    EXPECT_EQ(completions[1].error, WidgetWorkerErrorCode::InvalidResult);

    reset_blocker();
    Scope widget_scope(ScopeKind::Widget, "custom");
    bool cancelled_callback = false;
    ASSERT_TRUE(facility
                    .submit("test::blocking_payload", {{"value", 1}},
                            [&](const auto&) { cancelled_callback = true; },
                            &widget_scope)
                    .accepted);
    ASSERT_TRUE(wait_for_blocker());
    ASSERT_EQ(scheduler.pending_count(), 1u);
    widget_scope.teardown();
    EXPECT_EQ(scheduler.pending_count(), 0u);
    release_blocker();
    executor->shutdown();
    queue.drain();
    EXPECT_FALSE(cancelled_callback);
    EXPECT_EQ(facility.counters().function_failures, 1u);
    EXPECT_EQ(facility.counters().invalid_results, 1u);
    EXPECT_EQ(facility.counters().cancelled, 1u);
    facility.close();
}

TEST(WidgetWorker, SubmissionIsBoundedAndApplicationOwnsShutdown) {
    reset_blocker();
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    WidgetWorkerFacility facility(queue, scheduler, executor);
    ASSERT_TRUE(facility.registry()
                    .add<blocking_payload>("test::blocking_payload", "test")
                    .ok);
    const auto ignore = [](const WidgetWorkerCompletion&) {};
    const auto first = facility.submit("test::blocking_payload", nullptr,
                                       ignore);
    ASSERT_TRUE(first.accepted);
    ASSERT_TRUE(wait_for_blocker());
    const auto second = facility.submit("test::blocking_payload", nullptr,
                                        ignore);
    ASSERT_TRUE(second.accepted);
    const auto third = facility.submit("test::blocking_payload", nullptr,
                                       ignore);
    EXPECT_FALSE(third.accepted);
    EXPECT_EQ(third.error, WidgetWorkerErrorCode::Saturated);
    EXPECT_TRUE(facility.cancel(first.task_id));
    EXPECT_TRUE(facility.cancel(second.task_id));
    release_blocker();
    executor->shutdown();
    facility.close();

    Application app("widget-workers");
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.widget_workers = &app.widget_workers();
    WidgetTree tree(config);
    EXPECT_EQ(tree.widget_worker_facility(), &app.widget_workers());
    EXPECT_FALSE(app.widget_workers().closed());
    app.run_shutdown("not started");
    EXPECT_TRUE(app.widget_workers().closed());
}

TEST(WidgetWorker, EvictedCompletionDeliversTypedTimeoutAndClearsTask) {
    reset_blocker();
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 2);
    WidgetWorkerFacility facility(queue, scheduler, executor, 0, 2, 25);
    ASSERT_TRUE(facility.registry()
                    .add<blocking_payload>("test::blocking_payload", "test")
                    .ok);
    std::vector<WidgetWorkerCompletion> completions;
    const WidgetWorkerSubmission submission = facility.submit(
        "test::blocking_payload", nullptr,
        [&](const WidgetWorkerCompletion& completion) {
            completions.push_back(completion);
        });
    ASSERT_TRUE(submission.accepted);
    // Park the executor thread inside the payload before saturating the
    // lane, so the real completion cannot be posted before the deadline.
    ASSERT_TRUE(wait_for_worker_state(facility, queue, submission.task_id,
                                     WorkerState::Running));
    drain_all(queue);

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key =
            "evict-worker-completion:" + std::to_string(index);
        filler.fn = [] {};
        EXPECT_NE(queue.post(std::move(filler)), PostResult::Rejected);
    }

    // The late completion post is rejected by the saturated lane, so only
    // the deadline timer can deliver the typed timeout.
    release_blocker();
    const auto rejected_deadline = std::chrono::steady_clock::now() +
                                  std::chrono::seconds(5);
    while (facility.counters().queue_rejected < 1 &&
           std::chrono::steady_clock::now() < rejected_deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    EXPECT_EQ(facility.counters().queue_rejected, 1u);
    EXPECT_TRUE(completions.empty());

    clock.advance_ms(25);
    scheduler.run_due();
    // run_due only posts the timer callback to the timer lane; the typed
    // completion is delivered while draining that message.
    drain_all(queue);
    ASSERT_EQ(completions.size(), 1u);
    EXPECT_FALSE(completions[0].ok);
    EXPECT_EQ(completions[0].error,
              WidgetWorkerErrorCode::CompletionTimeout);
    EXPECT_EQ(facility.snapshot(submission.task_id)->state,
              WorkerState::Failed);
    EXPECT_EQ(facility.counters().timed_out, 1u);
    EXPECT_EQ(facility.counters().late_discarded, 1u);
    EXPECT_EQ(facility.counters().delivered, 1u);
    EXPECT_EQ(facility.counters().outstanding, 0u);
    facility.close();
    executor->shutdown();
}

TEST(WidgetWorker, LifecycleRecordsStreamOnTheProviderLane) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    WidgetWorkerFacility facility(queue, scheduler, executor);
    ASSERT_TRUE(facility.registry()
                    .add<double_payload>("test::double_payload", "test")
                    .ok);
    ASSERT_TRUE(facility.registry()
                    .add<throwing_payload>("test::throwing_payload", "test")
                    .ok);
    std::vector<WorkerLifecycleRecord> records;
    const int token = facility.add_worker_observer(
        [&records](const WorkerLifecycleRecord& record) {
            records.push_back(record);
        });
    ASSERT_GT(token, 0);

    const auto first = facility.submit("test::double_payload",
                                    {{"value", 21}},
                                    [](const WidgetWorkerCompletion&) {}, nullptr,
                                    "probe", false, "worker-1");
    ASSERT_TRUE(first.accepted);
    ASSERT_TRUE(wait_for_worker_state(facility, queue, first.task_id,
                                     WorkerState::Completed));
    drain_all(queue);
    ASSERT_EQ(records.size(), 3u);
    EXPECT_EQ(canonical_worker_event(records[0]),
              "{\"exceptionKind\":\"\",\"group\":\"probe\",\"name\":"
              "\"worker-1\",\"newState\":\"pending\",\"priorState\":null,"
              "\"scopeKind\":\"\",\"scopeName\":\"\",\"workerId\":1}");
    EXPECT_EQ(canonical_worker_event(records[1]),
              "{\"exceptionKind\":\"\",\"group\":\"probe\",\"name\":"
              "\"worker-1\",\"newState\":\"running\",\"priorState\":"
              "\"pending\",\"scopeKind\":\"\",\"scopeName\":\"\","
              "\"workerId\":1}");
    EXPECT_EQ(canonical_worker_event(records[2]),
              "{\"exceptionKind\":\"\",\"group\":\"probe\",\"name\":"
              "\"worker-1\",\"newState\":\"completed\",\"priorState\":"
              "\"running\",\"scopeKind\":\"\",\"scopeName\":\"\","
              "\"workerId\":1}");
    EXPECT_EQ(facility.event_counters().emitted, 3u);
    EXPECT_EQ(facility.event_counters().overflow, 0u);
    EXPECT_EQ(facility.event_counters().observer_failures, 0u);

    const auto failing = facility.submit("test::throwing_payload", nullptr,
                                       [](const WidgetWorkerCompletion&) {},
                                       nullptr, "", false, "worker-2");
    ASSERT_TRUE(failing.accepted);
    ASSERT_TRUE(wait_for_worker_state(facility, queue, failing.task_id,
                                     WorkerState::Failed));
    drain_all(queue);
    ASSERT_EQ(records.size(), 6u);
    EXPECT_EQ(canonical_worker_event(records[5]),
              "{\"exceptionKind\":\"error\",\"group\":\"\",\"name\":"
              "\"worker-2\",\"newState\":\"failed\",\"priorState\":"
              "\"running\",\"scopeKind\":\"\",\"scopeName\":\"\","
              "\"workerId\":2}");
    EXPECT_EQ(facility.event_counters().emitted, 6u);
    EXPECT_TRUE(facility.remove_worker_observer(token));
    EXPECT_FALSE(facility.remove_worker_observer(token));
    facility.close();
    executor->shutdown();
}

TEST(WidgetWorker, SnapshotProjectsBoundedIdentity) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    WidgetWorkerFacility facility(queue, scheduler, executor);
    ASSERT_TRUE(facility.registry()
                    .add<double_payload>("test::double_payload", "test")
                    .ok);
    const auto ignore = [](const WidgetWorkerCompletion&) {};

    const auto named = facility.submit("test::double_payload",
                                      {{"value", 1}}, ignore, nullptr, "g",
                                      false, "display");
    ASSERT_TRUE(named.accepted);
    ASSERT_TRUE(wait_for_worker_state(facility, queue, named.task_id,
                                     WorkerState::Completed));
    const auto named_snapshot = facility.snapshot(named.task_id);
    ASSERT_TRUE(named_snapshot.has_value());
    EXPECT_EQ(named_snapshot->name, "display");
    EXPECT_EQ(named_snapshot->group, "g");
    EXPECT_EQ(named_snapshot->state, WorkerState::Completed);
    EXPECT_FALSE(facility.snapshot(0).has_value());
    EXPECT_FALSE(facility.snapshot(9999).has_value());

    const auto defaulted = facility.submit("test::double_payload",
                                          {{"value", 2}}, ignore);
    ASSERT_TRUE(defaulted.accepted);
    ASSERT_TRUE(wait_for_worker_state(facility, queue, defaulted.task_id,
                                     WorkerState::Completed));
    const auto default_snapshot = facility.snapshot(defaulted.task_id);
    ASSERT_TRUE(default_snapshot.has_value());
    EXPECT_EQ(default_snapshot->name, "test::double_payload");

    const auto truncated = facility.submit("test::double_payload",
                                          {{"value", 3}}, ignore, nullptr,
                                          std::string(80, 'g'), false,
                                          std::string(400, 'n'));
    ASSERT_TRUE(truncated.accepted);
    ASSERT_TRUE(wait_for_worker_state(facility, queue, truncated.task_id,
                                     WorkerState::Completed));
    const auto truncated_snapshot = facility.snapshot(truncated.task_id);
    ASSERT_TRUE(truncated_snapshot.has_value());
    EXPECT_EQ(truncated_snapshot->name,
              std::string(253, 'n') + "\xE2\x80\xA6");
    EXPECT_EQ(truncated_snapshot->group,
             std::string(61, 'g') + "\xE2\x80\xA6");
    facility.close();
    executor->shutdown();
}

TEST(WidgetWorker, CancelGroupEndsSameScopeLiveMembers) {
    reset_blocker();
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 8);
    WidgetWorkerFacility facility(queue, scheduler, executor);
    ASSERT_TRUE(facility.registry()
                    .add<blocking_payload>("test::blocking_payload", "test")
                    .ok);
    const auto ignore = [](const WidgetWorkerCompletion&) {};
    Scope root(ScopeKind::Application, "app");
    Scope& child = root.create_child(ScopeKind::Widget, "custom");

    const auto unscoped = facility.submit("test::blocking_payload",
                                         nullptr, ignore, nullptr,
                                         "refresh");
    const auto scoped = facility.submit("test::blocking_payload",
                                       nullptr, ignore, &child, "refresh");
    const auto elsewhere = facility.submit("test::blocking_payload",
                                          nullptr, ignore, nullptr,
                                          "other");
    ASSERT_TRUE(unscoped.accepted);
    ASSERT_TRUE(scoped.accepted);
    ASSERT_TRUE(elsewhere.accepted);
    ASSERT_TRUE(wait_for_worker_state(facility, queue, unscoped.task_id,
                                     WorkerState::Running));

    // The scope filter matches only same-scope members (RUN-050/053).
    EXPECT_EQ(facility.cancel_group("refresh"), 1u);
    EXPECT_EQ(facility.cancel_group("refresh", &child), 1u);
    EXPECT_EQ(facility.cancel_group("other"), 1u);
    EXPECT_EQ(facility.cancel_group(""), 0u);
    EXPECT_EQ(facility.cancel_group("missing"), 0u);
    EXPECT_EQ(facility.cancel_group("refresh"), 0u);
    EXPECT_EQ(facility.live_worker_count(), 0u);
    release_blocker();
    executor->shutdown();
    facility.close();
}

TEST(WidgetWorker, ExclusiveSubmissionCancelsGroupPredecessors) {
    reset_blocker();
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 8);
    WidgetWorkerFacility facility(queue, scheduler, executor);
    ASSERT_TRUE(facility.registry()
                    .add<blocking_payload>("test::blocking_payload", "test")
                    .ok);
    const auto ignore = [](const WidgetWorkerCompletion&) {};

    const auto first = facility.submit("test::blocking_payload", nullptr,
                                       ignore, nullptr, "refresh");
    ASSERT_TRUE(first.accepted);
    // Park the executor thread inside the first payload before the rest are
    // submitted, so the exclusive submission deterministically cancels a
    // RUNNING member and its still-queued group predecessor.
    ASSERT_TRUE(wait_for_worker_state(facility, queue, first.task_id,
                                     WorkerState::Running));
    const auto second = facility.submit("test::blocking_payload",
                                       nullptr, ignore, nullptr, "refresh");
    const auto elsewhere = facility.submit("test::blocking_payload",
                                          nullptr, ignore, nullptr,
                                          "stats");
    const auto exclusive = facility.submit("test::blocking_payload",
                                          nullptr, ignore, nullptr, "refresh",
                                          true);
    ASSERT_TRUE(second.accepted);
    ASSERT_TRUE(elsewhere.accepted);
    ASSERT_TRUE(exclusive.accepted);

    ASSERT_TRUE(wait_for_worker_state(facility, queue, first.task_id,
                                     WorkerState::Cancelled));
    ASSERT_TRUE(wait_for_worker_state(facility, queue, second.task_id,
                                     WorkerState::Cancelled));
    EXPECT_EQ(facility.snapshot(elsewhere.task_id)->state,
              WorkerState::Pending);
    EXPECT_EQ(facility.snapshot(exclusive.task_id)->state,
              WorkerState::Pending);
    EXPECT_EQ(facility.live_worker_count(), 2u);
    EXPECT_EQ(facility.cancel_group("refresh"), 1u);
    EXPECT_EQ(facility.live_worker_count(), 1u);
    release_blocker();
    executor->shutdown();
    facility.close();
}

TEST(WidgetWorker, ObserverBoundIsClosedWithTypedError) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetWorkerFacility facility(queue, scheduler);
    const auto noop_observer = [](const WorkerLifecycleRecord&) {};
    std::vector<int> tokens;
    for (std::size_t index = 0; index < kMaxWorkerObservers; ++index) {
        tokens.push_back(facility.add_worker_observer(noop_observer));
    }
    ASSERT_EQ(tokens.size(), kMaxWorkerObservers);
    bool threw = false;
    std::string code;
    try {
        (void)facility.add_worker_observer(noop_observer);
    } catch (const Error& error) {
        threw = true;
        code = error.code();
    }
    EXPECT_TRUE(threw);
    EXPECT_EQ(code, "runtime.worker_observer_capacity_exhausted");
    EXPECT_TRUE(facility.remove_worker_observer(tokens[0]));
    EXPECT_GT(facility.add_worker_observer(noop_observer), 0);
    EXPECT_FALSE(facility.remove_worker_observer(tokens[0]));
    EXPECT_FALSE(facility.remove_worker_observer(0));
    facility.close();
}

TEST(WidgetWorker, CompletionTimeoutFailsTheWorkerWithTimeoutKind) {
    reset_blocker();
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 4);
    WidgetWorkerFacility facility(queue, scheduler, executor, 0, 4, 25);
    ASSERT_TRUE(facility.registry()
                    .add<blocking_payload>("test::blocking_payload", "test")
                    .ok);
    std::vector<WorkerLifecycleRecord> records;
    facility.add_worker_observer(
        [&records](const WorkerLifecycleRecord& record) {
            records.push_back(record);
        });
    const auto submission =
        facility.submit("test::blocking_payload", nullptr,
                        [](const WidgetWorkerCompletion&) {}, nullptr, "",
                        false, "worker-1");
    ASSERT_TRUE(submission.accepted);
    ASSERT_TRUE(wait_for_worker_state(facility, queue, submission.task_id,
                                     WorkerState::Running));
    // Both the admission and the running record must have been observed
    // before the clock advances: the running record is posted by the
    // executor thread microseconds after the state flips, so a fixed
    // number of drains can still miss it.
    const auto running_records_deadline = std::chrono::steady_clock::now() +
                                        std::chrono::seconds(5);
    while (records.size() < 2 &&
           std::chrono::steady_clock::now() < running_records_deadline) {
        drain_all(queue);
        if (records.size() < 2) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
    ASSERT_EQ(records.size(), 2u);

    clock.advance_ms(25);
    scheduler.run_due();
    ASSERT_TRUE(wait_for_worker_state(facility, queue, submission.task_id,
                                     WorkerState::Failed));
    drain_all(queue);
    ASSERT_EQ(records.size(), 3u);
    EXPECT_EQ(canonical_worker_event(records[2]),
              "{\"exceptionKind\":\"timeout\",\"group\":\"\",\"name\":"
              "\"worker-1\",\"newState\":\"failed\",\"priorState\":"
              "\"running\",\"scopeKind\":\"\",\"scopeName\":\"\","
              "\"workerId\":1}");
    EXPECT_EQ(facility.counters().timed_out, 1u);
    EXPECT_EQ(facility.counters().late_discarded, 1u);
    EXPECT_EQ(facility.event_counters().emitted, 3u);
    release_blocker();
    executor->shutdown();
    facility.close();
}

TEST(WidgetWorker, CensusCountsLiveEntriesAndCapsTheProjection) {
    reset_blocker();
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 512);
    WidgetWorkerFacility facility(queue, scheduler, executor, 0, 512, 30000);
    ASSERT_TRUE(facility.registry()
                    .add<blocking_payload>("test::blocking_payload", "test")
                    .ok);
    const auto ignore = [](const WidgetWorkerCompletion&) {};
    for (int index = 0; index < 257; ++index) {
        const auto submission =
            facility.submit("test::blocking_payload", nullptr, ignore,
                            nullptr, "census");
        ASSERT_TRUE(submission.accepted) << "submit " << index;
    }
    EXPECT_EQ(facility.live_worker_count(), 257u);
    const nlohmann::json census = facility.worker_census();
    EXPECT_EQ(census["entries"].size(), kWorkerCensusBound);
    EXPECT_EQ(census["config"]["completionTimeoutMs"], 30000);
    EXPECT_EQ(census["config"]["maxPending"], 512u);
    EXPECT_EQ(sorted_keys(census), std::vector<std::string>(
                                      {"config", "counters", "entries"}));
    EXPECT_EQ(sorted_keys(census["entries"][0]),
              std::vector<std::string>({"group", "id", "name", "state"}));
    EXPECT_EQ(census["entries"][0]["group"], "census");
    EXPECT_EQ(sorted_keys(census["counters"]),
              std::vector<std::string>(
                  {"callbackFailures", "cancelled", "completed",
                   "delivered", "functionFailures", "invalidResults",
                   "lateDiscarded", "outstanding", "queueRejected",
                   "rejected", "submitted", "timedOut"}));
    release_blocker();
    executor->shutdown();
    facility.close();
    EXPECT_EQ(facility.live_worker_count(), 0u);
}

} // namespace
} // namespace avui::test

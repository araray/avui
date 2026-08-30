// Qualified-name custom-widget worker tests — AVUI-WID-034.
#include <gtest/gtest.h>

#include <chrono>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <thread>
#include <type_traits>
#include <vector>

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
    ASSERT_TRUE(wait_for_provider_depth(queue, 1));
    EXPECT_TRUE(completions.empty());
    EXPECT_EQ(queue.drain(), 1u);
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
    ASSERT_TRUE(wait_for_provider_depth(queue, 2));
    EXPECT_EQ(queue.drain(), 2u);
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
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    auto executor = std::make_shared<ThreadExecutor>(1, 2);
    WidgetWorkerFacility facility(queue, scheduler, executor, 0, 2, 25);
    ASSERT_TRUE(facility.registry()
                    .add<double_payload>("test::double_payload", "test")
                    .ok);
    std::vector<WidgetWorkerCompletion> completions;
    const WidgetWorkerSubmission submission = facility.submit(
        "test::double_payload", {{"value", 21}},
        [&](const WidgetWorkerCompletion& completion) {
            completions.push_back(completion);
        });
    ASSERT_TRUE(submission.accepted);
    ASSERT_TRUE(wait_for_provider_depth(queue, 1));

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key =
            "evict-worker-completion:" + std::to_string(index);
        filler.fn = [] {};
        EXPECT_NE(queue.post(std::move(filler)), PostResult::Rejected);
    }
    EXPECT_TRUE(completions.empty());

    clock.advance_ms(25);
    scheduler.run_due();
    queue.drain();
    ASSERT_EQ(completions.size(), 1u);
    EXPECT_FALSE(completions[0].ok);
    EXPECT_EQ(completions[0].error,
              WidgetWorkerErrorCode::CompletionTimeout);
    EXPECT_EQ(facility.counters().timed_out, 1u);
    EXPECT_EQ(facility.counters().late_discarded, 1u);
    EXPECT_EQ(facility.counters().delivered, 1u);
    EXPECT_EQ(facility.counters().outstanding, 0u);
    facility.close();
    executor->shutdown();
}

} // namespace
} // namespace avui::test

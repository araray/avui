#include <avui/control/dispatcher.hpp>
#include <avui/control/runtime_objects.hpp>

#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include <avui/runtime/application.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

namespace {

avui::control::ControlEnvelope
envelope(std::string method, std::string target,
         nlohmann::json arguments = nlohmann::json::object(),
         std::string id = "request-1",
         std::optional<std::uint32_t> timeout_ms = std::nullopt) {
  if (arguments.is_null()) {
    arguments = nlohmann::json::object();
  }
  nlohmann::json document = {
      {"envelope", "avui.control/v1"},     {"id", id},
      {"method", std::move(method)},       {"target", std::move(target)},
      {"arguments", std::move(arguments)}, {"traceId", "trace-" + id}};
  if (timeout_ms) {
    document["timeoutMs"] = *timeout_ms;
  }
  return avui::control::ControlEnvelope::from_json(document);
}

avui::WidgetConfig widget_config(std::string id, std::string type_name) {
  avui::WidgetConfig result;
  result.id = std::move(id);
  result.type_name = std::move(type_name);
  return result;
}

class ControlDispatcherFixture : public ::testing::Test {
protected:
  ControlDispatcherFixture() : application("demo", clock) {
    application.views().add("main");
    application.views().add("metrics");
    avui::WidgetTree::Config config;
    config.queue = &application.queue();
    config.address_prefix = "avui://app/demo/view/main/widget/";
    tree = std::make_unique<avui::WidgetTree>(config);
    auto root = std::make_unique<avui::Widget>(widget_config("root", "Stack"));
    root->add_child(
        std::make_unique<avui::Widget>(widget_config("child", "Label")));
    tree->mount_root(std::move(root));
    application.queue().drain(4096);
    resolver = std::make_shared<avui::control::RuntimeControlObjectResolver>(
        application, *tree, "main");
    dispatcher = std::make_unique<avui::control::ControlDispatcher>(
        application.queue(), clock, resolver);
  }

  void TearDown() override {
    dispatcher->close();
    tree.reset();
    application.queue().drain(4096);
  }

  avui::VirtualClock clock;
  avui::Application application;
  std::unique_ptr<avui::WidgetTree> tree;
  std::shared_ptr<avui::control::RuntimeControlObjectResolver> resolver;
  std::unique_ptr<avui::control::ControlDispatcher> dispatcher;
};

TEST_F(ControlDispatcherFixture, ResolvesLiveHierarchy) {
  const auto app = resolver->inspect("avui://app/demo");
  ASSERT_TRUE(app.has_value());
  EXPECT_EQ(app->to_json(),
            (nlohmann::json{{"class", "app"},
                            {"id", "demo"},
                            {"summary", "application demo [CREATED]"},
                            {"childAddresses",
                             {"avui://app/demo/view/main",
                              "avui://app/demo/view/metrics"}}}));

  const auto view = resolver->inspect("avui://app/demo/view/main");
  ASSERT_TRUE(view.has_value());
  EXPECT_EQ(
      view->child_addresses,
      (std::vector<std::string>{"avui://app/demo/view/main/widget/root"}));
  const auto root = resolver->inspect("avui://app/demo/view/main/widget/root");
  ASSERT_TRUE(root.has_value());
  EXPECT_EQ(
      root->child_addresses,
      (std::vector<std::string>{"avui://app/demo/view/main/widget/child"}));
  EXPECT_FALSE(resolver->inspect("avui://app/other").has_value());
}

TEST_F(ControlDispatcherFixture, InspectionRunsOnlyThroughCentralQueue) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(
      dispatcher->submit(envelope("inspect", "avui://app/demo"),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  EXPECT_TRUE(outcomes.empty());
  EXPECT_EQ(application.queue().drain(4096), 1u);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].ok());
  EXPECT_EQ(outcomes[0].result->at("class"), "app");
  EXPECT_EQ(dispatcher->counters().completed, 1u);
}

TEST_F(ControlDispatcherFixture, ListIsDeterministicAndPaginated) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(
      dispatcher->submit(envelope("list", "avui://app/demo", {{"pageSize", 1}}),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{{"addresses", {"avui://app/demo/view/main"}},
                            {"cursor", "1"}}));

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("list", "avui://app/demo", {{"pageSize", 1}, {"cursor", "1"}}),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(*outcomes[0].result,
            (nlohmann::json{{"addresses", {"avui://app/demo/view/metrics"}},
                            {"cursor", nullptr}}));
}

TEST_F(ControlDispatcherFixture, LivenessAndDeadlineAreCheckedAtExecution) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(dispatcher->submit(
      envelope("inspect", "avui://app/demo/view/main/widget/root"),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  ASSERT_NE(tree->unmount("root"), nullptr);
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::AddressUnresolvable);

  outcomes.clear();
  ASSERT_TRUE(dispatcher->submit(
      envelope("inspect", "avui://app/demo", {}, "timeout", 500),
      [&outcomes](avui::control::ControlOutcome outcome) {
        outcomes.push_back(std::move(outcome));
      }));
  clock.advance_ms(500);
  application.queue().drain(4096);
  ASSERT_EQ(outcomes.size(), 1u);
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::OperationTimeout);
}

TEST_F(ControlDispatcherFixture, InvalidArgumentsFailBeforeAdmission) {
  const std::size_t depth = application.queue().depth(avui::Lane::Internal);
  EXPECT_THROW(
      dispatcher->submit(envelope("inspect", "avui://app/demo", {{"depth", 1}}),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(envelope("list", "avui://app/demo", {{"pageSize", 0}}),
                         [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_THROW(
      dispatcher->submit(
          envelope("list", "avui://app/demo",
                   {{"cursor", std::string(257, '1')}}),
          [](avui::control::ControlOutcome) {}),
      avui::control::ControlEnvelopeError);
  EXPECT_EQ(application.queue().depth(avui::Lane::Internal), depth);
}

TEST_F(ControlDispatcherFixture, CloseCancelsPendingWithOriginalCorrelation) {
  std::vector<avui::control::ControlOutcome> outcomes;
  ASSERT_TRUE(
      dispatcher->submit(envelope("inspect", "avui://app/demo", {}, "closing"),
                         [&outcomes](avui::control::ControlOutcome outcome) {
                           outcomes.push_back(std::move(outcome));
                         }));
  dispatcher->close();
  ASSERT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(outcomes[0].id, "closing");
  EXPECT_EQ(outcomes[0].trace_id, "trace-closing");
  ASSERT_TRUE(outcomes[0].error.has_value());
  EXPECT_EQ(outcomes[0].error->code,
            avui::control::ControlErrorCode::OperationCancelled);
  application.queue().drain(4096);
  EXPECT_EQ(outcomes.size(), 1u);
  EXPECT_EQ(dispatcher->counters().cancelled_on_close, 1u);
}

TEST_F(ControlDispatcherFixture, BackpressureAndCompletionFailureAreContained) {
  for (std::size_t index = 0; index < avui::lane_capacity(avui::Lane::Internal);
       ++index) {
    ASSERT_EQ(application.queue().post(
                  {[] {}, avui::Lane::Internal, "", false, 0, false}),
              avui::PostResult::Accepted);
  }
  EXPECT_FALSE(
      dispatcher->submit(envelope("inspect", "avui://app/demo", {}, "rejected"),
                         [](avui::control::ControlOutcome) {}));
  EXPECT_EQ(dispatcher->counters().rejected, 1u);
  while (application.queue().depth(avui::Lane::Internal) != 0) {
    application.queue().drain(4096);
  }

  ASSERT_TRUE(
      dispatcher->submit(envelope("inspect", "avui://app/demo", {}, "callback"),
                         [](avui::control::ControlOutcome) {
                           throw std::runtime_error("consumer failed");
                         }));
  application.queue().drain(4096);
  EXPECT_EQ(dispatcher->counters().completed, 1u);
  EXPECT_EQ(dispatcher->counters().completion_failures, 1u);
}

} // namespace

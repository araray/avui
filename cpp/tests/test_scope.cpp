// Scope tree: child-first teardown, cancellation propagation, cleanup
// callbacks (AVUI-RUN-035/036, Table 4.8).
#include <gtest/gtest.h>

#include <stdexcept>
#include <string>
#include <vector>

#include <avui/runtime/scope.hpp>

namespace {

TEST(Scope, CancellationPropagatesToDescendants) {
    avui::Scope app(avui::ScopeKind::Application, "app");
    auto& view = app.create_child(avui::ScopeKind::View, "v");
    auto& widget = view.create_child(avui::ScopeKind::Widget, "w");

    view.cancel();
    EXPECT_FALSE(app.cancel_requested()); // never upward (AVUI-RUN-036)
    EXPECT_TRUE(view.cancel_requested());
    EXPECT_TRUE(widget.cancel_requested());
}

TEST(Scope, ChildFirstTeardownOrder) {
    avui::Scope app(avui::ScopeKind::Application, "app");
    auto& view = app.create_child(avui::ScopeKind::View, "v");
    auto& widget = view.create_child(avui::ScopeKind::Widget, "w");

    std::vector<std::string> order;
    app.on_cleanup([&] { order.push_back("app"); });
    view.on_cleanup([&] { order.push_back("view"); });
    widget.on_cleanup([&] { order.push_back("widget"); });

    app.teardown();
    // Children tear down before their parent's cleanup (§4.4.2).
    EXPECT_EQ(order,
              (std::vector<std::string>{"widget", "view", "app"}));
    EXPECT_TRUE(app.torn_down());
    EXPECT_TRUE(app.cancel_requested());
}

TEST(Scope, CleanupCallbacksRunInReverseRegistrationOrder) {
    avui::Scope widget(avui::ScopeKind::Widget, "w");
    std::vector<int> order;
    widget.on_cleanup([&] { order.push_back(1); });
    widget.on_cleanup([&] { order.push_back(2); });
    widget.on_cleanup([&] { order.push_back(3); });
    widget.teardown();
    EXPECT_EQ(order, (std::vector<int>{3, 2, 1}));
}

TEST(Scope, TeardownIsIdempotent) {
    avui::Scope app(avui::ScopeKind::Application, "app");
    int runs = 0;
    app.on_cleanup([&] { ++runs; });
    app.teardown();
    app.teardown();
    EXPECT_EQ(runs, 1);
}

TEST(Scope, CleanupCanBeRemovedBeforeTeardown) {
    avui::Scope command(avui::ScopeKind::Command, "command");
    int runs = 0;
    const auto removed = command.on_cleanup([&] { ++runs; });
    EXPECT_TRUE(command.remove_cleanup(removed));
    EXPECT_FALSE(command.remove_cleanup(removed));
    command.on_cleanup([&] { ++runs; });
    command.teardown();
    EXPECT_EQ(runs, 1);
}

TEST(Scope, CleanupErrorsAggregateAfterEveryArtifactUnwinds) {
    avui::Scope app(avui::ScopeKind::Application, "app");
    auto& child = app.create_child(avui::ScopeKind::Provider, "provider");
    std::vector<std::string> ran;
    child.on_cleanup([&] {
        ran.push_back("child");
        throw std::invalid_argument("child failed");
    });
    app.on_cleanup([&] {
        ran.push_back("parent");
        throw std::runtime_error("parent failed");
    });

    try {
        app.teardown();
        FAIL() << "expected aggregate cleanup failure";
    } catch (const avui::ScopeCleanupError& error) {
        EXPECT_EQ(error.errors().size(), 2u);
    }
    EXPECT_EQ(ran, (std::vector<std::string>{"child", "parent"}));
    EXPECT_TRUE(app.torn_down());
    app.teardown();
}

TEST(Scope, LateChildrenInheritCancellationAndTeardownClosesOwnership) {
    avui::Scope view(avui::ScopeKind::View, "view");
    view.cancel();
    auto& child = view.create_child(avui::ScopeKind::Widget, "late");
    EXPECT_TRUE(child.cancel_requested());
    view.teardown();

    EXPECT_THROW(view.create_child(avui::ScopeKind::Widget, "too-late"),
                 std::logic_error);
    EXPECT_THROW(view.on_cleanup([] {}), std::logic_error);
    EXPECT_THROW(view.on_cleanup({}), std::invalid_argument);
}

TEST(Scope, TeardownCallbacksCannotCreateOrRemoveOwnedArtifacts) {
    avui::Scope scope(avui::ScopeKind::Application, "app");
    const auto earlier = scope.on_cleanup([] {});
    scope.on_cleanup([&] {
        EXPECT_THROW(
            scope.create_child(avui::ScopeKind::Command, "too-late"),
            std::logic_error);
        EXPECT_THROW(scope.on_cleanup([] {}), std::logic_error);
        EXPECT_THROW(scope.remove_cleanup(earlier), std::logic_error);
        EXPECT_NO_THROW(scope.teardown());
    });

    EXPECT_NO_THROW(scope.teardown());
    EXPECT_TRUE(scope.torn_down());
}

TEST(Scope, GraceDeadlineIsAccepted) {
    // The bounded-cancel-grace deadline is validated and forwarded through
    // the child-first teardown (AVUI-RUN-036).
    avui::Scope provider(avui::ScopeKind::Provider, "p");
    EXPECT_THROW(provider.teardown(-2), std::invalid_argument);
    provider.teardown(3000);
    EXPECT_TRUE(provider.torn_down());
}

} // namespace

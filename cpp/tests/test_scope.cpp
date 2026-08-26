// Scope tree: child-first teardown, cancellation propagation, cleanup
// callbacks (AVUI-RUN-035/036, Table 4.8).
#include <gtest/gtest.h>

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

TEST(Scope, GraceDeadlineIsAccepted) {
    // Bounded-cancel-grace hook point (AVUI-RUN-036): the deadline
    // parameter is plumbed through; M0 owns no threads to force-kill.
    avui::Scope provider(avui::ScopeKind::Provider, "p");
    provider.teardown(3000);
    EXPECT_TRUE(provider.torn_down());
}

} // namespace

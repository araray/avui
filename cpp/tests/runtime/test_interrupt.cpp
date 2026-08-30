// Staged interrupt policy parity and escalation tests (AVUI-RUN-032,
// AVUI-AGT-016/017).
#include <gtest/gtest.h>

#include <functional>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/runtime/interrupt.hpp>

namespace avui::test {
namespace {

TEST(InterruptController, ValidatesPolicyAndForegroundOwnership) {
    VirtualClock clock;
    Application app("interrupt", clock);

    InterruptPolicyConfig invalid;
    invalid.double_press_window_ms = 0;
    EXPECT_THROW(InterruptController(app, invalid), std::invalid_argument);

    InterruptController controller(app);
    Application foreign("foreign", clock);
    Scope& foreign_scope = foreign.root_scope().create_child(
        ScopeKind::Command, "foreign-command");
    EXPECT_THROW(controller.register_foreground(foreign_scope, "foreign"),
                 std::invalid_argument);

    Scope& cancelled = app.root_scope().create_child(ScopeKind::Command,
                                                      "cancelled-command");
    cancelled.cancel();
    EXPECT_THROW(controller.register_foreground(cancelled, "cancelled"),
                 std::invalid_argument);
}

TEST(InterruptController, FirstPressCancelsEveryLiveForegroundScope) {
    VirtualClock clock;
    Application app("interrupt", clock);
    std::vector<std::string> diagnostics;
    InterruptHooks hooks;
    hooks.diagnostic = [&diagnostics](const std::string& message) {
        diagnostics.push_back(message);
    };
    InterruptController controller(app, {}, std::move(hooks));
    Scope& first = app.root_scope().create_child(ScopeKind::Command, "first");
    Scope& nested = first.create_child(ScopeKind::Provider, "nested");
    Scope& second =
        app.root_scope().create_child(ScopeKind::Command, "second");
    std::size_t marked = 0;
    controller.register_foreground(first, "agent turn", [&marked] { ++marked; });
    controller.register_foreground(second, "foreground command", [] {
        throw std::runtime_error("transcript unavailable");
    });

    EXPECT_EQ(controller.interrupt(), InterruptOutcome::ForegroundCancelled);
    EXPECT_TRUE(first.cancel_requested());
    EXPECT_TRUE(nested.cancel_requested());
    EXPECT_TRUE(second.cancel_requested());
    EXPECT_EQ(marked, 1u);
    EXPECT_EQ(controller.foreground_count(), 0u);
    EXPECT_EQ(controller.counters().foreground_scopes_cancelled, 2u);
    EXPECT_EQ(controller.counters().callback_failures, 1u);
    ASSERT_EQ(diagnostics.size(), 1u);
    EXPECT_NE(diagnostics.front().find("foreground command"),
              std::string::npos);
}

TEST(InterruptController, IdleDoublePressUsesMonotonicWindowAndConfirmation) {
    VirtualClock clock;
    Application app("interrupt", clock);
    std::vector<std::string> hints;
    std::vector<std::string> prompts;
    std::vector<std::string> shutdowns;
    InterruptHooks::ConfirmationResolution resolution;
    InterruptHooks hooks;
    hooks.status_hint = [&hints](const std::string& message) {
        hints.push_back(message);
    };
    hooks.request_confirmation =
        [&prompts, &resolution](
            const std::string& prompt,
            InterruptHooks::ConfirmationResolution callback) {
            prompts.push_back(prompt);
            resolution = std::move(callback);
            return true;
        };
    hooks.request_shutdown = [&shutdowns](const std::string& reason) {
        shutdowns.push_back(reason);
        return true;
    };
    InterruptController controller(app, {}, std::move(hooks));

    EXPECT_EQ(controller.interrupt(), InterruptOutcome::IdleHint);
    ASSERT_EQ(hints.size(), 1u);
    EXPECT_EQ(hints.front(),
              "nothing to interrupt; press again within 1 s to force-quit");
    clock.advance_ms(1000);
    EXPECT_EQ(controller.interrupt(), InterruptOutcome::ConfirmationRequested);
    EXPECT_TRUE(controller.confirmation_pending());
    EXPECT_EQ(controller.interrupt(), InterruptOutcome::ConfirmationPending);
    ASSERT_EQ(prompts.size(), 1u);

    ASSERT_TRUE(static_cast<bool>(resolution));
    resolution(false);
    EXPECT_FALSE(controller.confirmation_pending());
    EXPECT_TRUE(shutdowns.empty());

    clock.advance_ms(1001);
    EXPECT_EQ(controller.interrupt(), InterruptOutcome::IdleHint);
    clock.advance_ms(1);
    EXPECT_EQ(controller.interrupt(), InterruptOutcome::ConfirmationRequested);
    resolution(true);
    ASSERT_EQ(shutdowns.size(), 1u);
    EXPECT_EQ(shutdowns.front(), "force-quit confirmed");
    EXPECT_EQ(controller.counters().shutdown_requests, 1u);
}

TEST(InterruptController, LastResortUsesOrderlyShutdownWhenDialogUnavailable) {
    VirtualClock clock;
    Application app("interrupt", clock);
    std::vector<std::string> shutdowns;
    InterruptHooks hooks;
    hooks.request_confirmation =
        [](const std::string&, InterruptHooks::ConfirmationResolution) {
            return false;
        };
    hooks.request_shutdown = [&shutdowns](const std::string& reason) {
        shutdowns.push_back(reason);
        return true;
    };
    InterruptController controller(app, {}, std::move(hooks));

    EXPECT_EQ(controller.request_force_quit(false),
              InterruptOutcome::ConfirmationUnavailable);
    EXPECT_TRUE(shutdowns.empty());
    EXPECT_EQ(controller.request_force_quit(true),
              InterruptOutcome::ShutdownRequested);
    ASSERT_EQ(shutdowns.size(), 1u);
    EXPECT_NE(shutdowns.front().find("confirmation unavailable"),
              std::string::npos);
    EXPECT_EQ(controller.counters().confirmations_unavailable, 2u);
}

TEST(InterruptController, DisabledPolicyNeverInvokesHooks) {
    VirtualClock clock;
    Application app("interrupt", clock);
    InterruptPolicyConfig config;
    config.enabled = false;
    std::size_t calls = 0;
    InterruptHooks hooks;
    hooks.status_hint = [&calls](const std::string&) { ++calls; };
    hooks.request_confirmation =
        [&calls](const std::string&, InterruptHooks::ConfirmationResolution) {
            ++calls;
            return true;
        };
    hooks.request_shutdown = [&calls](const std::string&) {
        ++calls;
        return true;
    };
    InterruptController controller(app, config, std::move(hooks));

    EXPECT_EQ(controller.interrupt(), InterruptOutcome::Disabled);
    EXPECT_EQ(controller.request_force_quit(true), InterruptOutcome::Disabled);
    EXPECT_EQ(calls, 0u);
}

} // namespace
} // namespace avui::test

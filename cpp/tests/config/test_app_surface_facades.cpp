// DeclarativeRuntimeHost application surface facades — AVUI-WID-058, AVUI-WID-059.
// Mirrors python/tests/test_app_notify_dialog.py: notify routing, dialog
// handles, the pending bound, typed failures, and shutdown discards.
#include <gtest/gtest.h>

#include <atomic>
#include <memory>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/status_surfaces.hpp>

namespace avui::config::test {
namespace {

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed = parse_app_source(source, "app-surface-test.yaml");
    if (!parsed.document.has_value()) {
        throw std::runtime_error("test source did not parse");
    }
    ConstructionResult built =
        build_app_construction_plan(std::move(*parsed.document));
    if (!built.ok()) {
        std::string detail = "test source did not produce a clean plan";
        if (!built.source.diagnostics.empty()) {
            detail += ": " + built.source.diagnostics.front().message;
        }
        throw std::runtime_error(detail);
    }
    return std::move(*built.plan);
}

// `trusted` is the minimal profile whose widget allowlist covers both the
// notification-center and the facade-mounted dialog hosts.
ConstructionPlan surface_plan(bool with_center) {
    std::string source = R"yaml(
schema: avui.app/v1
application: {name: Surface Host, id: com.example.surface-host, profile: trusted}
settings: {target_fps: 60}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: title, text: Waiting}
)yaml";
    if (with_center) {
        source += "\n          - {type: notification-center, id: notices}";
    }
    return plan_from(source);
}

WidgetConfig widget_config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

struct SurfaceHost {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    // Declared last so the host (and its session) die before the clock and
    // backend it borrowed.
    std::unique_ptr<DeclarativeRuntimeHost> host;

    explicit SurfaceHost(bool with_center = true)
        : backend({{60, 12}, "1.0", 16}),
          host(std::make_unique<DeclarativeRuntimeHost>(
              surface_plan(with_center), backend, clock)) {
        host->start();
        pump();
    }

    void pump(int cycles = 4) {
        for (int cycle = 0; cycle < cycles; ++cycle) {
            (void)host->run_cycle();
        }
    }

    widgets::NotificationCenter* center() const {
        return dynamic_cast<widgets::NotificationCenter*>(
            host->tree().find("notices"));
    }

    widgets::Dialog* wait_open(std::uint64_t serial) {
        const std::string id =
            "root/__app_dialog_" + std::to_string(serial);
        for (int cycle = 0; cycle < 32; ++cycle) {
            auto* dialog =
                dynamic_cast<widgets::Dialog*>(host->tree().find(id));
            if (dialog != nullptr && dialog->is_open()) {
                return dialog;
            }
            (void)host->run_cycle();
        }
        return dynamic_cast<widgets::Dialog*>(host->tree().find(id));
    }

    bool has_typed_record(std::string_view code) const {
        for (const std::string& message : host->diagnostics()) {
            const nlohmann::json parsed = nlohmann::json::parse(
                message, nullptr, false);
            if (parsed.is_object() &&
                parsed.value("schema", "") == "avui.error/v1" &&
                parsed.value("code", "") == code) {
                return true;
            }
        }
        return false;
    }
};

TEST(AppSurfaceFacades, NotifyWithoutMountedCenterThrowsTypedError) {
    SurfaceHost surface(false);
    try {
        (void)surface.host->notify("hello");
        FAIL() << "notify without a center should throw";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "application.notify.no_center");
    }
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
}

TEST(AppSurfaceFacades, NotifyPostsTitleHistoryAndDefaultExpiry) {
    SurfaceHost surface;
    widgets::NotificationCenter* center = surface.center();
    ASSERT_NE(center, nullptr);

    auto future = surface.host->notify(
        "deployment finished", "Build", widgets::NotificationSeverity::Success);
    widgets::NotificationPostResult result = future.get();
    EXPECT_EQ(result.status, widgets::NotificationPostStatus::Visible);
    EXPECT_TRUE(result.accepted());
    EXPECT_FALSE(result.id.empty());
    EXPECT_EQ(center->active_count(), 1u);
    EXPECT_EQ(center->history_json()[0]["title"], "Build");
    EXPECT_EQ(center->history_json()[0]["status"], "visible");
    EXPECT_NE(center->history_text().find("Build: deployment finished [visible]"),
              std::string::npos);

    surface.clock.advance_ms(5000);
    EXPECT_EQ(surface.host->application().scheduler().run_due(), 1u);
    surface.pump();
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(center->history_json()[0]["status"], "expired");
    EXPECT_EQ(center->history_json()[0]["title"], "Build");
}

TEST(AppSurfaceFacades, NotifyPersistsUntilAcknowledgedWhenDurationIsNone) {
    SurfaceHost surface;
    widgets::NotificationCenter* center = surface.center();
    ASSERT_NE(center, nullptr);

    widgets::NotificationPostResult result =
        surface.host
            ->notify("save your work", "", widgets::NotificationSeverity::Info,
                     std::nullopt)
            .get();
    EXPECT_EQ(result.status, widgets::NotificationPostStatus::Visible);

    surface.clock.advance_ms(3600000);
    EXPECT_EQ(surface.host->application().scheduler().run_due(), 0u);
    surface.pump();
    EXPECT_EQ(center->active_count(), 1u);
    EXPECT_TRUE(center->acknowledge(result.id, "test"));
    surface.pump();
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(center->history_json()[0]["status"], "acknowledged");
}

TEST(AppSurfaceFacades, NotifyDurationOverrideExpiresOnTheVirtualClock) {
    SurfaceHost surface;
    widgets::NotificationCenter* center = surface.center();
    ASSERT_NE(center, nullptr);

    widgets::NotificationPostResult result =
        surface.host
            ->notify("flash", "", widgets::NotificationSeverity::Info,
                     std::optional<std::int64_t>(1200))
            .get();
    EXPECT_EQ(result.status, widgets::NotificationPostStatus::Visible);

    surface.clock.advance_ms(1300);
    EXPECT_EQ(surface.host->application().scheduler().run_due(), 1u);
    surface.pump();
    EXPECT_EQ(center->active_count(), 0u);
    EXPECT_EQ(center->history_json()[0]["status"], "expired");
}

TEST(AppSurfaceFacades, NotifyFromAForeignThreadRoutesThroughTheQueue) {
    SurfaceHost surface;
    widgets::NotificationCenter* center = surface.center();
    ASSERT_NE(center, nullptr);

    std::atomic<bool> posted{false};
    std::atomic<bool> done{false};
    widgets::NotificationPostResult delivered;
    std::thread worker([&] {
        auto future = surface.host->notify("from a worker", "Worker");
        posted.store(true);
        delivered = future.get();
        done.store(true);
    });
    while (!posted.load()) {
        std::this_thread::yield();
    }
    for (int cycle = 0; cycle < 64 && !done.load(); ++cycle) {
        (void)surface.host->run_cycle();
    }
    worker.join();
    ASSERT_TRUE(done.load());
    EXPECT_EQ(delivered.status, widgets::NotificationPostStatus::Visible);
    EXPECT_EQ(center->history_json()[0]["title"], "Worker");
}

TEST(AppSurfaceFacades, ShowDialogBeforeStartupFailsVisibly) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(surface_plan(true), backend, clock);
    auto handle =
        host.show_dialog("Not ready", "no tree yet", {}, "reject", "pre");
    ASSERT_NE(handle, nullptr);
    EXPECT_TRUE(handle->completed());
    EXPECT_EQ(handle->correlation_id(), "pre");
    try {
        (void)handle->consume();
        FAIL() << "consume should throw the typed mount failure";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "application.dialog.mount_failed");
    }
    EXPECT_EQ(host.pending_dialog_count(), 0u);
}

TEST(AppSurfaceFacades, ShowDialogHandleConsumesOnceAndRecordsDiscard) {
    SurfaceHost surface;
    auto handle =
        surface.host->show_dialog("Save changes?", "Unsaved work", {}, "reject",
                                  "q1", nullptr);
    ASSERT_NE(handle, nullptr);
    EXPECT_EQ(handle->correlation_id(), "q1");
    EXPECT_EQ(surface.host->pending_dialog_count(), 1u);
    EXPECT_FALSE(handle->completed());
    widgets::Dialog* dialog = surface.wait_open(1);
    ASSERT_NE(dialog, nullptr);
    EXPECT_TRUE(dialog->is_open());

    EXPECT_TRUE(dialog->dismiss());
    surface.pump();
    EXPECT_TRUE(handle->completed());
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
    const std::optional<widgets::DialogCloseResult> result = handle->consume();
    ASSERT_TRUE(result.has_value());
    EXPECT_EQ(result->role, "dismiss");
    EXPECT_EQ(result->correlation_id, "q1");
    EXPECT_FALSE(handle->consume().has_value());
    EXPECT_TRUE(surface.has_typed_record("application.dialog.result_discarded"));
}

TEST(AppSurfaceFacades, ShowDialogOnCloseCallbackConsumesTheResult) {
    SurfaceHost surface;
    std::vector<widgets::DialogCloseResult> received;
    auto handle = surface.host->show_dialog(
        "Proceed?", "", {}, "reject", "cb",
        [&received](const widgets::DialogCloseResult& result) {
            received.push_back(result);
        });
    widgets::Dialog* dialog = surface.wait_open(1);
    ASSERT_NE(dialog, nullptr);
    EXPECT_TRUE(dialog->accept());
    ASSERT_EQ(received.size(), 1u);
    EXPECT_EQ(received[0].role, "default");
    EXPECT_EQ(received[0].correlation_id, "cb");
    EXPECT_TRUE(handle->completed());
    EXPECT_FALSE(handle->consume().has_value());
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
}

TEST(AppSurfaceFacades, ShowDialogActionsNormalizeAndCloseWithDefaultRole) {
    SurfaceHost surface;
    std::vector<widgets::DialogAction> actions;
    actions.push_back({"Cancel", "", nlohmann::json::object(),
                      widgets::DialogActionRole::Cancel,
                      widgets::DialogActionVariant::Default});
    actions.push_back({"Delete", "", nlohmann::json::object(),
                      widgets::DialogActionRole::Default,
                      widgets::DialogActionVariant::Danger});
    auto handle = surface.host->show_dialog("Delete file?", "", actions);
    ASSERT_NE(handle, nullptr);
    widgets::Dialog* dialog = surface.wait_open(1);
    ASSERT_NE(dialog, nullptr);
    ASSERT_EQ(dialog->action_specs().size(), 2u);
    EXPECT_EQ(dialog->action_specs()[0].label, "Cancel");
    EXPECT_EQ(dialog->action_specs()[1].label, "Delete");
    EXPECT_TRUE(dialog->accept());
    const std::optional<widgets::DialogCloseResult> result = handle->consume();
    ASSERT_TRUE(result.has_value());
    EXPECT_EQ(result->role, "default");
    EXPECT_EQ(result->correlation_id, handle->correlation_id());
}

TEST(AppSurfaceFacades, ShowDialogAsyncAwaitableOnTheWriterThread) {
    SurfaceHost surface;
    auto future =
        surface.host->show_dialog_async("Restart now?", "", {}, "reject", "a1");
    EXPECT_EQ(surface.host->pending_dialog_count(), 1u);
    widgets::Dialog* dialog = surface.wait_open(1);
    ASSERT_NE(dialog, nullptr);
    EXPECT_TRUE(dialog->dismiss());
    const widgets::DialogCloseResult result = future.get();
    EXPECT_EQ(result.role, "dismiss");
    EXPECT_EQ(result.correlation_id, "a1");
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
}

TEST(AppSurfaceFacades, ShowDialogAsyncFromAForeignThread) {
    SurfaceHost surface;
    std::atomic<bool> requested{false};
    std::atomic<bool> done{false};
    widgets::DialogCloseResult delivered;
    std::thread worker([&] {
        auto future =
            surface.host->show_dialog_async("Cross-thread", "", {}, "reject",
                                            "x1");
        requested.store(true);
        delivered = future.get();
        done.store(true);
    });
    while (!requested.load()) {
        std::this_thread::yield();
    }
    for (int cycle = 0;
         cycle < 64 && surface.host->pending_dialog_count() == 0; ++cycle) {
        (void)surface.host->run_cycle();
    }
    ASSERT_EQ(surface.host->pending_dialog_count(), 1u);
    widgets::Dialog* dialog = surface.wait_open(1);
    ASSERT_NE(dialog, nullptr);
    EXPECT_TRUE(dialog->accept());
    worker.join();
    ASSERT_TRUE(done.load());
    EXPECT_EQ(delivered.role, "default");
    EXPECT_EQ(delivered.correlation_id, "x1");
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
}

TEST(AppSurfaceFacades, ShowDialogPendingBoundIsTypedAndCounted) {
    SurfaceHost surface;
    for (std::size_t index = 0;
         index < DeclarativeRuntimeHost::kMaxPendingDialogs; ++index) {
        auto handle =
            surface.host->show_dialog("Dialog " + std::to_string(index));
        EXPECT_FALSE(handle->completed());
    }
    EXPECT_EQ(surface.host->pending_dialog_count(),
              DeclarativeRuntimeHost::kMaxPendingDialogs);
    try {
        (void)surface.host->show_dialog("One too many");
        FAIL() << "the pending bound should refuse a ninth dialog";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "application.dialog.pending_overflow");
    }
    EXPECT_EQ(surface.host->pending_dialog_overflow(), 1u);
    EXPECT_EQ(surface.host->pending_dialog_count(),
              DeclarativeRuntimeHost::kMaxPendingDialogs);
    for (std::size_t index = 0;
         index < DeclarativeRuntimeHost::kMaxPendingDialogs; ++index) {
        widgets::Dialog* dialog = surface.wait_open(index + 1);
        ASSERT_NE(dialog, nullptr);
        EXPECT_TRUE(dialog->dismiss());
        surface.pump();
    }
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
    auto again = surface.host->show_dialog("After cleanup");
    EXPECT_FALSE(again->completed());
    EXPECT_EQ(surface.host->pending_dialog_overflow(), 1u);
    widgets::Dialog* ninth = surface.wait_open(9);
    ASSERT_NE(ninth, nullptr);
    EXPECT_TRUE(ninth->dismiss());
}

TEST(AppSurfaceFacades, ShowDialogMountFailureIsTypedAndVisible) {
    SurfaceHost surface;
    Widget* root = surface.host->tree().find("root");
    ASSERT_NE(root, nullptr);
    auto blocker =
        std::make_unique<widgets::Label>(widget_config("root/__app_dialog_1"));
    blocker->set_text("occupied");
    surface.host->tree().mount_owned_overlay_root(*root, std::move(blocker));

    std::vector<widgets::DialogCloseResult> received;
    auto handle = surface.host->show_dialog(
        "Blocked", "", {}, "reject", "m1",
        [&received](const widgets::DialogCloseResult& result) {
            received.push_back(result);
        });
    EXPECT_TRUE(handle->completed());
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
    EXPECT_EQ(surface.host->pending_dialog_overflow(), 0u);
    try {
        (void)handle->consume();
        FAIL() << "consume should throw the typed mount failure";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "application.dialog.mount_failed");
    }
    ASSERT_EQ(received.size(), 1u);
    EXPECT_EQ(received[0].role, "failed");
    EXPECT_EQ(received[0].correlation_id, "m1");
    EXPECT_NE(received[0].reason.find("mount-failed"), std::string::npos);
    EXPECT_TRUE(surface.has_typed_record("application.dialog.mount_failed"));
}

TEST(AppSurfaceFacades, ApplicationShutdownDiscardsUnconsumedDialogs) {
    SurfaceHost surface;
    auto bare = surface.host->show_dialog("Still open at shutdown", "", {},
                                         "reject", "late");
    auto pending = surface.host->show_dialog_async("Awaited at shutdown", "",
                                                  {}, "reject", "async-late");
    EXPECT_EQ(surface.host->pending_dialog_count(), 2u);

    ASSERT_NE(surface.host->request_shutdown("surface facade teardown test"),
             PostResult::Rejected);
    for (int cycle = 0;
         cycle < 16 &&
         surface.host->application().state() == AppState::RUNNING;
         ++cycle) {
        (void)surface.host->run_cycle();
    }
    EXPECT_NE(surface.host->application().state(), AppState::RUNNING);
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
    EXPECT_TRUE(bare->completed());
    try {
        (void)bare->consume();
        FAIL() << "consume should throw the typed discard";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "application.dialog.result_discarded");
    }
    try {
        (void)pending.get();
        FAIL() << "the awaited future should rethrow the typed discard";
    } catch (const Error& error) {
        EXPECT_EQ(error.code(), "application.dialog.result_discarded");
    }
    EXPECT_TRUE(surface.has_typed_record("application.dialog.result_discarded"));
}

TEST(AppSurfaceFacades, ShowDialogValidatesArgumentsAndWriterContext) {
    SurfaceHost surface;
    EXPECT_THROW((void)surface.host->show_dialog("Bad id", "", {}, "reject",
                                                 std::string(257, 'i')),
                 std::invalid_argument);
    EXPECT_THROW((void)surface.host->show_dialog(
                     "NUL id", "", {}, "reject", std::string("a\0b", 3)),
                 std::invalid_argument);
    EXPECT_THROW((void)surface.host->show_dialog("Bad dismiss", "", {},
                                                 "nope"),
                 PropertyError);
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);

    std::optional<std::string> failure;
    std::thread worker([&] {
        try {
            (void)surface.host->show_dialog("Off writer");
        } catch (const std::exception& error) {
            failure = error.what();
        }
    });
    worker.join();
    ASSERT_TRUE(failure.has_value());
    EXPECT_NE(failure->find("UI-writer"), std::string::npos);
    EXPECT_EQ(surface.host->pending_dialog_count(), 0u);
}

} // namespace
} // namespace avui::config::test

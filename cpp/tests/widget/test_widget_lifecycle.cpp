// Widget lifecycle tests — Table 6.1 hook set and dispatch ordering
// (AVUI-WID-003), multi-mount rejection, explicit reparent, duplicate-ID
// diagnostics (AVUI-DOM-006), and construction-failure teardown.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/layout/box.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/widget/widget_tree.hpp>

#include "test_widgets.hpp"

namespace avui::widget::test {
namespace {

struct LifecycleFixture : ::testing::Test {
    Queue queue;
};

class FootprintWidget final : public Widget {
  public:
    FootprintWidget(std::string id, std::string glyph,
                    std::vector<Point> points)
        : Widget(config(std::move(id))), glyph_(std::move(glyph)),
          points_(std::move(points)) {}

    void on_paint(Painter& painter) const override {
        for (Point point : points_) {
            painter.put(point, glyph_, 1, Style{});
        }
    }

  private:
    static WidgetConfig config(std::string id) {
        WidgetConfig result;
        result.id = std::move(id);
        result.type_name = "Footprint";
        return result;
    }

    std::string glyph_;
    std::vector<Point> points_;
};

// Build a minimal config: just the queue (hooks) — engines optional.
static WidgetTree::Config queue_only(Queue& q) {
    WidgetTree::Config c;
    c.queue = &q;
    return c;
}

TEST_F(LifecycleFixture, FullHookSequenceInExactOrder) {
    // Table 6.1: on_create (sync, before insertion) → on_mount/on_show
    // (queued) → on_ready (first committed frame) → on_hide/on_show
    // (visibility edges) → on_suspend/on_resume → on_unmount → on_dispose.
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    Widget& w = tree.mount_root(
        std::make_unique<RecordingWidget>("root", log, "View"));

    EXPECT_EQ(w.lifecycle(), Lifecycle::MOUNTED);
    // on_create ran synchronously; queued hooks wait for the drain.
    ASSERT_EQ(log.size(), 1u);
    EXPECT_EQ(log[0], "create:root");

    queue.drain();
    EXPECT_EQ(log, (std::vector<std::string>{"create:root", "mount:root",
                                             "show:root"}));

    tree.note_frame_committed(); // first frame laid out + painted
    queue.drain();
    EXPECT_EQ(log.back(), "ready:root");

    tree.note_frame_committed(); // at most once per mount (Table 6.1)
    queue.drain();
    EXPECT_EQ(std::count(log.begin(), log.end(), "ready:root"), 1);

    w.set_visibility(Visibility::HIDDEN);
    queue.drain();
    EXPECT_EQ(log.back(), "hide:root");
    w.set_visibility(Visibility::VISIBLE);
    queue.drain();
    EXPECT_EQ(log.back(), "show:root");

    tree.suspend_all();
    queue.drain();
    EXPECT_EQ(log.back(), "suspend:root");
    tree.resume_all();
    queue.drain();
    EXPECT_EQ(log.back(), "resume:root");

    auto owned = tree.unmount("root");
    ASSERT_TRUE(owned != nullptr);
    EXPECT_EQ(owned->lifecycle(), Lifecycle::DISPOSING);
    EXPECT_EQ(log.back(), "resume:root"); // on_unmount waits for the drain
    queue.drain();
    EXPECT_EQ(log.back(), "unmount:root");

    tree.dispose(*owned); // synchronous (Table 6.1)
    EXPECT_EQ(owned->lifecycle(), Lifecycle::DISPOSED);
    EXPECT_EQ(log.back(), "dispose:root");

    // The exact full sequence.
    EXPECT_EQ(log, (std::vector<std::string>{
                       "create:root", "mount:root", "show:root",
                       "ready:root", "hide:root", "show:root",
                       "suspend:root", "resume:root", "unmount:root",
                       "dispose:root"}));
}

TEST_F(LifecycleFixture, SubtreeHooksDispatchParentBeforeChildren) {
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    auto root = std::make_unique<RecordingWidget>("root", log, "View");
    root->add_child(std::make_unique<RecordingWidget>("child-a", log));
    root->add_child(std::make_unique<RecordingWidget>("child-b", log));
    tree.mount_root(std::move(root));
    queue.drain();
    EXPECT_EQ(log, (std::vector<std::string>{
                       "create:root", "create:child-a", "create:child-b",
                       "mount:root", "mount:child-a", "mount:child-b",
                       "show:root", "show:child-a", "show:child-b"}));
}

TEST_F(LifecycleFixture, LargeSubtreeLifecycleUsesBoundedLosslessBatches) {
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    auto root = std::make_unique<TestStack>("root");
    constexpr std::size_t kChildren = 600;
    for (std::size_t index = 0; index < kChildren; ++index) {
        root->add_child(std::make_unique<RecordingWidget>(
            "child-" + std::to_string(index), log));
    }
    Widget& mounted = tree.mount_root(std::move(root));

    // One chained batch is resident instead of overflowing the 512-message
    // internal lane with 2*(root+children) independent hook messages.
    EXPECT_LE(queue.depth(Lane::Internal), 1u);
    queue.drain(4096);
    EXPECT_EQ(std::count_if(log.begin(), log.end(), [](const std::string& item) {
                  return item.rfind("mount:", 0) == 0;
              }),
              static_cast<std::ptrdiff_t>(kChildren));
    EXPECT_EQ(std::count_if(log.begin(), log.end(), [](const std::string& item) {
                  return item.rfind("show:", 0) == 0;
              }),
              static_cast<std::ptrdiff_t>(kChildren));
    for (Widget* widget : tree.preorder()) {
        EXPECT_EQ(widget->dropped_hooks(), 0u);
    }
    EXPECT_EQ(mounted.lifecycle(), Lifecycle::MOUNTED);
}

TEST_F(LifecycleFixture, RejectedHookBatchRecoversWithoutDroppingHooks) {
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config config = queue_only(queue);
    config.scheduler = &scheduler;
    WidgetTree tree(config);
    for (std::size_t index = 0; index < lane_capacity(Lane::Internal);
         ++index) {
        Message filler;
        filler.lane = Lane::Internal;
        filler.fn = [] {};
        ASSERT_EQ(queue.post(std::move(filler)), PostResult::Accepted);
    }

    std::vector<std::string> log;
    Widget& mounted = tree.mount_root(
        std::make_unique<RecordingWidget>("root", log, "View"));
    EXPECT_EQ(tree.hook_queue_rejected(), 1u);
    EXPECT_EQ(log, (std::vector<std::string>{"create:root"}));

    while (queue.depth(Lane::Internal) != 0) {
        queue.drain(4096);
    }
    clock.advance_ms(kWidgetHookRecoveryMs);
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain(4096);

    EXPECT_EQ(log, (std::vector<std::string>{"create:root", "mount:root",
                                             "show:root"}));
    EXPECT_EQ(tree.hook_batches_recovered(), 1u);
    EXPECT_EQ(mounted.dropped_hooks(), 0u);
}

TEST_F(LifecycleFixture, MultiMountIsRejected) {
    // AVUI-WID-003: exactly one parent, single mount; the lifecycle gate
    // rejects every re-insertion path.
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    tree.mount_root(std::make_unique<RecordingWidget>("root", log));

    // A DISPOSED widget is never remounted.
    auto owned = tree.unmount("root");
    tree.dispose(*owned);
    EXPECT_THROW(tree.mount_root(std::move(owned)), WidgetError);

    // Mounting under an unmounted parent is rejected.
    RecordingWidget stray_parent("stray", log);
    EXPECT_THROW(
        tree.mount(stray_parent, std::make_unique<RecordingWidget>("c", log)),
        WidgetError);
}

TEST_F(LifecycleFixture, RemountAfterUnmountIsRejected) {
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    tree.mount_root(std::make_unique<RecordingWidget>("root", log));
    auto owned = tree.unmount("root");
    ASSERT_TRUE(owned != nullptr);
    // DISPOSING has no edge back to MOUNTED (file 05 §6.1.1).
    EXPECT_THROW(tree.mount_root(std::move(owned)), WidgetError);
}

TEST_F(LifecycleFixture, UnmountedNeverMountedDisposalIsLegal) {
    // UNMOUNTED → DISPOSED (constructed-but-never-mounted, file 05 §6.1.1).
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    RecordingWidget w("loose", log);
    tree.dispose(w);
    EXPECT_EQ(w.lifecycle(), Lifecycle::DISPOSED);
    // on_create never ran (construction not completed by the framework), so
    // on_dispose does not fire (§6.1.1 construction-failure rule analogue).
    EXPECT_TRUE(log.empty());
    // A DISPOSED widget is never remounted (AVUI-WID-003).
    RecordingWidget d("dead", log);
    tree.dispose(d);
    EXPECT_EQ(d.lifecycle(), Lifecycle::DISPOSED);
}

// Covers AVUI-REN-001: reparenting is explicit and keeps the tree
// rooted, acyclic, and single-parented through the move.
TEST_F(LifecycleFixture, ReparentIsExplicitAndKeepsMounted) {
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    auto root = std::make_unique<TestStack>("root");
    root->add_child(std::make_unique<RecordingWidget>("a", log));
    root->add_child(std::make_unique<RecordingWidget>("b", log));
    Widget& root_ref = tree.mount_root(std::move(root));
    Widget* b = tree.find("b");
    ASSERT_TRUE(b != nullptr);

    tree.reparent(*b, nullptr); // re-root
    EXPECT_EQ(b->parent_widget(), nullptr);
    EXPECT_EQ(b->lifecycle(), Lifecycle::MOUNTED); // no lifecycle re-entry
    ASSERT_EQ(tree.roots().size(), 2u);
    EXPECT_EQ(tree.roots()[1].get(), b);

    tree.reparent(*b, &root_ref); // and back
    EXPECT_EQ(b->parent_widget(), &root_ref);
    EXPECT_EQ(tree.roots().size(), 1u);

    // AVUI-CTL-005: the address is run-stable — it survives re-root and
    // overlay reparenting; only the structural path may change.
    const std::string view_address = b->address();
    Widget& overlay = tree.mount_overlay_root(
        std::make_unique<RecordingWidget>("palette", log));
    EXPECT_EQ(overlay.address(),
              "avui://app/avui/overlay/palette/widget/palette");
    tree.reparent(*b, &overlay);
    EXPECT_EQ(b->address(), view_address);
    tree.reparent(*b, &root_ref);
    EXPECT_EQ(b->address(), view_address);
    EXPECT_THROW(tree.reparent(overlay, &root_ref), WidgetError);

    // Cycle guard: a widget cannot be reparented under its own subtree.
    EXPECT_THROW(tree.reparent(root_ref, b), WidgetError);
}

TEST_F(LifecycleFixture, DuplicateIdDiagnosticNamesBothClaimants) {
    // AVUI-DOM-006: the diagnostic names both claimants and their
    // provenance.
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    tree.mount_root(std::make_unique<RecordingWidget>("dup", log)); // Code

    WidgetConfig cfg;
    cfg.id = "dup";
    cfg.type_name = "Table";
    cfg.id_provenance = tags::Provenance::Config;
    try {
        tree.mount_root(std::make_unique<Widget>(std::move(cfg)));
        FAIL() << "duplicate ID must be rejected";
    } catch (const DuplicateIdError& e) {
        EXPECT_EQ(e.duplicate_id(), "dup");
        EXPECT_EQ(e.existing_provenance(), "code");
        EXPECT_EQ(e.incoming_provenance(), "config");
        const std::string what = e.what();
        EXPECT_NE(what.find("dup"), std::string::npos);
        EXPECT_NE(what.find("code"), std::string::npos);
        EXPECT_NE(what.find("config"), std::string::npos);
    }
    EXPECT_EQ(tree.mounted_count(), 1u); // the tree is unchanged
}

TEST_F(LifecycleFixture, DuplicateIdWithinIncomingSubtreeRejected) {
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    auto root = std::make_unique<TestStack>("root");
    root->add_child(std::make_unique<RecordingWidget>("same", log));
    root->add_child(std::make_unique<RecordingWidget>("same", log));
    EXPECT_THROW(tree.mount_root(std::move(root)), DuplicateIdError);
    EXPECT_EQ(tree.mounted_count(), 0u);
}

TEST_F(LifecycleFixture, ConstructionFailureTransitionsToDisposed) {
    // §6.1.1: on_create failure → never MOUNTED, direct UNMOUNTED →
    // DISPOSED, on_unmount does not fire; the diagnostic names the
    // registered type name and config source location.
    struct Failing final : Widget {
        Failing() : Widget(make_config()) {}
        void on_create() override { throw std::runtime_error("boom"); }
        static WidgetConfig make_config() {
            WidgetConfig c;
            c.id = "bad";
            c.type_name = "Sparkline";
            c.source_location = "app.yaml:12:5";
            return c;
        }
    };
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    try {
        tree.mount_root(std::make_unique<Failing>());
        FAIL() << "construction failure must fail the mount";
    } catch (const WidgetError& e) {
        const std::string what = e.what();
        EXPECT_NE(what.find("Sparkline"), std::string::npos);
        EXPECT_NE(what.find("app.yaml:12:5"), std::string::npos);
        EXPECT_NE(what.find("boom"), std::string::npos);
    }
    EXPECT_EQ(tree.mounted_count(), 0u);
    EXPECT_EQ(tree.find("bad"), nullptr);
    queue.drain(); // no on_unmount/on_dispose was ever queued
    EXPECT_TRUE(log.empty());
}

TEST_F(LifecycleFixture, HooksQueuedAfterUnmountAreDroppedAndCounted) {
    // Table 6.1 (on_unmount row): hooks queued after this point are dropped
    // and counted.
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    tree.mount_root(std::make_unique<RecordingWidget>("root", log));
    auto owned = tree.unmount("root");  // posts on_unmount
    tree.dispose(*owned);               // on_dispose first: DISPOSED
    queue.drain();                      // the queued on_unmount now drops
    EXPECT_EQ(owned->dropped_hooks(), 1u);
    EXPECT_EQ(std::count(log.begin(), log.end(), "unmount:root"), 0);
    EXPECT_EQ(std::count(log.begin(), log.end(), "dispose:root"), 1);
}

TEST_F(LifecycleFixture, WidgetScopeCancelledOnUnmount) {
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    Widget& w = tree.mount_root(
        std::make_unique<RecordingWidget>("root", log));
    Scope* scope = w.widget_scope();
    ASSERT_TRUE(scope != nullptr);
    EXPECT_EQ(scope->kind(), ScopeKind::Widget);
    EXPECT_FALSE(scope->cancel_requested());
    auto owned = tree.unmount("root");
    queue.drain(); // on_unmount cancels the widget scope (Table 6.1)
    EXPECT_TRUE(scope->cancel_requested());
    tree.dispose(*owned);
    EXPECT_TRUE(scope->torn_down());
}

TEST_F(LifecycleFixture,
       OwnerUnmountRetainsDependentOverlayThroughQueuedCleanup) {
    class HostileOverlay final : public RecordingWidget {
      public:
        HostileOverlay(std::string id, std::vector<std::string>& log)
            : RecordingWidget(std::move(id), log, "Dialog") {}

        void on_unmount() override {
            RecordingWidget::on_unmount();
            throw std::runtime_error("overlay unmount failed");
        }
        void on_dispose() override {
            RecordingWidget::on_dispose();
            throw std::runtime_error("overlay dispose failed");
        }
    };

    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    Widget& owner = tree.mount_root(
        std::make_unique<RecordingWidget>("owner", log, "View"));
    auto overlay = std::make_unique<HostileOverlay>("overlay", log);
    overlay->add_child(
        std::make_unique<RecordingWidget>("overlay-child", log));
    Widget& mounted_overlay =
        tree.mount_owned_overlay_root(owner, std::move(overlay));
    Widget* overlay_child = tree.find("overlay-child");
    ASSERT_NE(overlay_child, nullptr);
    Scope* overlay_scope = mounted_overlay.widget_scope();
    Scope* child_scope = overlay_child->widget_scope();
    ASSERT_NE(overlay_scope, nullptr);
    ASSERT_NE(child_scope, nullptr);
    queue.drain();
    log.clear();

    auto owned = tree.unmount("owner");
    ASSERT_NE(owned, nullptr);
    EXPECT_EQ(tree.mounted_count(), 0u);
    EXPECT_FALSE(overlay_scope->cancel_requested());

    try {
        queue.drain();
        FAIL() << "dependent overlay cleanup failures must be aggregated";
    } catch (const ScopeCleanupError& error) {
        EXPECT_EQ(error.errors().size(), 2u);
    }
    EXPECT_EQ(log, (std::vector<std::string>{
                       "unmount:overlay", "unmount:overlay-child",
                       "dispose:overlay-child", "dispose:overlay"}));
    EXPECT_TRUE(overlay_scope->cancel_requested());
    EXPECT_TRUE(overlay_scope->torn_down());
    EXPECT_TRUE(child_scope->cancel_requested());
    EXPECT_TRUE(child_scope->torn_down());

    queue.drain();
    EXPECT_EQ(log.back(), "unmount:owner");
    tree.dispose(*owned);
    EXPECT_EQ(log.back(), "dispose:owner");
}

TEST_F(LifecycleFixture, OwnerUnmountClosesDependentOverlaysTopmostFirst) {
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    Widget& owner = tree.mount_root(
        std::make_unique<RecordingWidget>("owner", log, "View"));
    tree.mount_owned_overlay_root(
        owner, std::make_unique<RecordingWidget>("lower", log, "Dialog"));
    tree.mount_owned_overlay_root(
        owner, std::make_unique<RecordingWidget>("upper", log, "Dialog"));
    queue.drain();
    log.clear();

    auto owned = tree.unmount("owner");
    ASSERT_NE(owned, nullptr);
    queue.drain();

    EXPECT_EQ(log, (std::vector<std::string>{
                       "unmount:upper", "dispose:upper", "unmount:lower",
                       "dispose:lower", "unmount:owner"}));
    tree.dispose(*owned);
}

TEST_F(LifecycleFixture,
       ShutdownDrainsAcceptedOverlayCleanupAfterInternalQueueDiscard) {
    class HostileOverlay final : public RecordingWidget {
      public:
        HostileOverlay(std::string id, std::vector<std::string>& log)
            : RecordingWidget(std::move(id), log, "Dialog") {}

        void on_unmount() override {
            RecordingWidget::on_unmount();
            throw std::runtime_error("overlay unmount failed");
        }
        void on_dispose() override {
            RecordingWidget::on_dispose();
            throw std::runtime_error("overlay dispose failed");
        }
    };

    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    Widget& owner = tree.mount_root(
        std::make_unique<RecordingWidget>("owner", log, "View"));
    auto overlay = std::make_unique<HostileOverlay>("overlay", log);
    overlay->add_child(
        std::make_unique<RecordingWidget>("overlay-child", log));
    tree.mount_owned_overlay_root(owner, std::move(overlay));
    queue.drain();
    log.clear();

    auto owned = tree.unmount("owner");
    ASSERT_NE(owned, nullptr);
    queue.set_shutdown_admission(true);
    EXPECT_EQ(queue.discard_non_lifecycle(), 2u);

    try {
        tree.shutdown_unmount_all();
        FAIL() << "discarded hostile cleanup must still be aggregated";
    } catch (const ScopeCleanupError& error) {
        EXPECT_EQ(error.errors().size(), 2u);
    }
    EXPECT_EQ(log, (std::vector<std::string>{
                       "unmount:overlay", "unmount:overlay-child",
                       "dispose:overlay-child", "dispose:overlay",
                       "unmount:owner"}));
    tree.dispose(*owned);
    EXPECT_EQ(log.back(), "dispose:owner");
    EXPECT_NO_THROW(tree.shutdown_unmount_all());
}

TEST_F(LifecycleFixture,
       ShutdownDrainsRecoveryPendingOverlayCleanupAndCancelsRetry) {
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config config = queue_only(queue);
    config.scheduler = &scheduler;
    WidgetTree tree(config);
    std::vector<std::string> log;
    Widget& owner = tree.mount_root(
        std::make_unique<RecordingWidget>("owner", log, "View"));
    tree.mount_owned_overlay_root(
        owner,
        std::make_unique<RecordingWidget>("overlay", log, "Dialog"));
    queue.drain();
    log.clear();
    for (std::size_t index = 0; index < lane_capacity(Lane::Internal);
         ++index) {
        Message filler;
        filler.lane = Lane::Internal;
        filler.fn = [] {};
        ASSERT_EQ(queue.post(std::move(filler)), PostResult::Accepted);
    }

    auto owned = tree.unmount("owner");
    ASSERT_NE(owned, nullptr);
    ASSERT_EQ(scheduler.pending_count(), 1u);
    queue.set_shutdown_admission(true);
    EXPECT_EQ(queue.discard_non_lifecycle(),
              lane_capacity(Lane::Internal));

    EXPECT_NO_THROW(tree.shutdown_unmount_all());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    EXPECT_EQ(log, (std::vector<std::string>{
                       "unmount:overlay", "dispose:overlay",
                       "unmount:owner"}));
    tree.dispose(*owned);
}

TEST_F(LifecycleFixture,
       ShutdownAdmissionDropsRejectedOverlayCleanupWithoutRetry) {
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config config = queue_only(queue);
    config.scheduler = &scheduler;
    WidgetTree tree(config);
    std::vector<std::string> log;
    Widget& owner = tree.mount_root(
        std::make_unique<RecordingWidget>("owner", log, "View"));
    tree.mount_owned_overlay_root(
        owner,
        std::make_unique<RecordingWidget>("overlay", log, "Dialog"));
    queue.drain();
    log.clear();
    queue.set_shutdown_admission(true);

    auto owned = tree.unmount("owner");
    ASSERT_NE(owned, nullptr);
    EXPECT_EQ(scheduler.pending_count(), 0u);
    EXPECT_EQ(log, (std::vector<std::string>{"dispose:overlay"}));
    tree.dispose(*owned);
}

TEST_F(LifecycleFixture,
       RecoveryBacklogOverflowFinalizesRetiredOverlayImmediately) {
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config config = queue_only(queue);
    config.scheduler = &scheduler;
    WidgetTree tree(config);
    for (std::size_t index = 0; index < lane_capacity(Lane::Internal);
         ++index) {
        Message filler;
        filler.lane = Lane::Internal;
        filler.fn = [] {};
        ASSERT_EQ(queue.post(std::move(filler)), PostResult::Accepted);
    }

    std::vector<std::string> log;
    for (std::size_t index = 0; index < kWidgetHookRecoveryBacklog; ++index) {
        tree.mount_root(std::make_unique<RecordingWidget>(
            "pending-" + std::to_string(index), log));
    }
    Widget& owner = tree.mount_root(
        std::make_unique<RecordingWidget>("owner", log, "View"));
    tree.mount_owned_overlay_root(
        owner,
        std::make_unique<RecordingWidget>("overlay", log, "Dialog"));
    log.clear();

    auto owned = tree.unmount("owner");
    ASSERT_NE(owned, nullptr);
    EXPECT_EQ(log, (std::vector<std::string>{"dispose:overlay"}));
    EXPECT_EQ(scheduler.pending_count(), 1u);

    queue.set_shutdown_admission(true);
    EXPECT_EQ(queue.discard_non_lifecycle(),
              lane_capacity(Lane::Internal));
    EXPECT_NO_THROW(tree.shutdown_unmount_all());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    tree.dispose(*owned);
}

TEST_F(LifecycleFixture,
       ShutdownUnmountsAndDisposesEveryWidgetBeforeScopeTeardown) {
    class HostileCleanup final : public RecordingWidget {
      public:
        HostileCleanup(std::string id, std::vector<std::string>& log)
            : RecordingWidget(std::move(id), log, "View") {}

        void on_unmount() override {
            RecordingWidget::on_unmount();
            throw std::runtime_error("unmount failed");
        }
        void on_dispose() override {
            RecordingWidget::on_dispose();
            throw std::runtime_error("dispose failed");
        }
    };

    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    auto root = std::make_unique<HostileCleanup>("root", log);
    root->add_child(std::make_unique<RecordingWidget>("child", log));
    Widget& mounted = tree.mount_root(std::move(root));
    Widget* child = tree.find("child");
    ASSERT_NE(child, nullptr);
    Scope* root_scope = mounted.widget_scope();
    Scope* child_scope = child->widget_scope();
    ASSERT_NE(root_scope, nullptr);
    ASSERT_NE(child_scope, nullptr);
    queue.drain();
    log.clear();
    queue.set_shutdown_admission(true);

    try {
        tree.shutdown_unmount_all();
        FAIL() << "hostile cleanup must be aggregated";
    } catch (const ScopeCleanupError& error) {
        EXPECT_EQ(error.errors().size(), 2u);
    }

    EXPECT_EQ(log, (std::vector<std::string>{"unmount:root",
                                             "unmount:child",
                                             "dispose:child",
                                             "dispose:root"}));
    EXPECT_EQ(tree.mounted_count(), 0u);
    EXPECT_TRUE(tree.roots().empty());
    EXPECT_TRUE(root_scope->cancel_requested());
    EXPECT_TRUE(root_scope->torn_down());
    EXPECT_TRUE(child_scope->cancel_requested());
    EXPECT_TRUE(child_scope->torn_down());
    EXPECT_NO_THROW(tree.shutdown_unmount_all());
}

TEST_F(LifecycleFixture, StructuralPathIsDiagnosticOnly) {
    // file 02 §3.3.1 item 3 (AVUI-DOM-007): paths exist for diagnostics and
    // change under reparenting.
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    auto root = std::make_unique<TestStack>("root");
    root->add_child(std::make_unique<RecordingWidget>("a", log));
    root->add_child(std::make_unique<RecordingWidget>("b", log));
    tree.mount_root(std::move(root));
    Widget* b = tree.find("b");
    ASSERT_TRUE(b != nullptr);
    EXPECT_EQ(b->structural_path(), "root/child[1]");
    tree.reparent(*b, nullptr);
    EXPECT_EQ(b->structural_path(), "b"); // changed under reparenting
}

TEST_F(LifecycleFixture, AddressSatisfiesSchema) {
    // events::Node::address() must satisfy core/address validation
    // (Schema 3.1, Table 3.10 chain).
    std::vector<std::string> log;
    WidgetTree::Config c = queue_only(queue);
    c.address_prefix = "avui://app/myapp/view/main/widget/";
    WidgetTree tree(std::move(c));
    Widget& w = tree.mount_root(
        std::make_unique<RecordingWidget>("w1", log));
    EXPECT_TRUE(avui::validate(w.address()));
    EXPECT_EQ(w.address(), "avui://app/myapp/view/main/widget/w1");
}

TEST_F(LifecycleFixture, InspectionIsReadOnlyAndComplete) {
    // AVUI-WID-005: ID, tags, dimensions, geometry, style role, persistence
    // fields — read-only.
    std::vector<std::string> log;
    WidgetTree tree(queue_only(queue));
    Widget& w = tree.mount_root(
        std::make_unique<TestLabel>("title", "hello", log, true));
    w.declare_persistence_field(PersistenceField{
        "text", "string", nlohmann::json(""), Sensitivity::Public, "v1: none"});
    const nlohmann::json before = w.inspect();
    EXPECT_EQ(before.at("id"), "title");
    EXPECT_EQ(before.at("type"), "Label");
    EXPECT_EQ(before.at("lifecycle"), "MOUNTED");
    EXPECT_EQ(before.at("visibility"), "VISIBLE");
    EXPECT_EQ(before.at("style_role"), "label");
    EXPECT_TRUE(before.at("focusable").get<bool>());
    ASSERT_EQ(before.at("persistence_fields").size(), 1u);
    EXPECT_EQ(before.at("persistence_fields")[0].at("key"), "text");
    EXPECT_EQ(before.at("persistence_fields")[0].at("sensitivity"), "public");
    EXPECT_STREQ(to_string(Sensitivity::Public), "public");
    EXPECT_STREQ(to_string(Sensitivity::Internal), "internal");
    EXPECT_STREQ(to_string(Sensitivity::Sensitive), "sensitive");
    EXPECT_STREQ(to_string(Sensitivity::Secret), "secret");
    // The style-role tag is carried as a Code-provenance bare tag.
    bool role_tag_found = false;
    for (const auto& t : before.at("tags")) {
        if (t.at("tag") == "label") {
            role_tag_found = true;
            EXPECT_EQ(t.at("provenance"), "code");
        }
    }
    EXPECT_TRUE(role_tag_found);
    // Read-only: inspecting twice yields identical output and no marks.
    EXPECT_EQ(w.inspect(), before);

    layout::BoxModel box;
    box.border = layout::EdgeSizes::uniform(1);
    w.set_box_model(box);
    layout::LayoutContext context;
    w.arrange(context, Rect{0, 0, 1, 1});
    EXPECT_TRUE(w.collapsed());
    EXPECT_TRUE(w.inspect().at("too_small").get<bool>());
}

TEST_F(LifecycleFixture, InteractionDimensionsValidateDeclaredValues) {
    // AVUI-WID-004: declared per-type dimensions; values outside the
    // declared set are rejected at validation time.
    std::vector<std::string> log;
    RecordingWidget w("btn", log, "Button");
    w.declare_interaction_dimension("press", {"idle", "pressed"}, "idle");
    EXPECT_TRUE(w.set_interaction("press", "pressed"));
    EXPECT_TRUE(w.pseudo_state("pressed"));
    EXPECT_FALSE(w.set_interaction("press", "pressed")); // no-op
    EXPECT_THROW(w.set_interaction("press", "exploded"), WidgetError);
    EXPECT_THROW(w.set_interaction("undeclared", "x"), WidgetError);
    EXPECT_EQ(*w.interaction("press"), "pressed");
    EXPECT_EQ(w.interaction("nope"), nullptr);
    // Undeclared initial value / empty value set are construction errors.
    EXPECT_THROW(w.declare_interaction_dimension("bad", {}, "x"), WidgetError);
    EXPECT_THROW(w.declare_interaction_dimension("bad2", {"a"}, "b"),
                 WidgetError);
}

TEST_F(LifecycleFixture, PaintIsBoundedByMarginWidgetAndAncestorContent) {
    auto parent = std::make_unique<FootprintWidget>(
        "parent", "p", std::vector<Point>{{0, 2}, {2, 2}});
    auto child = std::make_unique<FootprintWidget>(
        "child", "c",
        std::vector<Point>{{1, 1}, {2, 1}, {3, 1}, {4, 1}, {5, 1}});
    FootprintWidget* child_ptr = child.get();
    parent->add_child(std::move(child));

    layout::BoxModel box;
    box.margin.left = 1;
    box.padding.left = 1;
    box.padding.right = 1;
    parent->set_box_model(box);
    layout::LayoutContext context;
    parent->arrange(context, Rect{0, 1, 6, 2});
    child_ptr->arrange(context, Rect{1, 1, 5, 1});

    Canvas clipped_canvas(Size{7, 4});
    Painter clipped(clipped_canvas, Rect{0, 0, 7, 4});
    parent->paint(clipped);
    // Parent x=0 is outside its content surface. Child x=1 and x=5 are
    // inside its own frame but outside the parent's content rect. All are
    // rejected and counted through the complete nested chain.
    EXPECT_EQ(clipped.dropped_writes(), 3u);
    EXPECT_EQ(clipped_canvas.cell(Point{0, 1}).grapheme, " ");
    EXPECT_EQ(clipped_canvas.cell(Point{1, 1}).grapheme, " ");
    EXPECT_EQ(clipped_canvas.cell(Point{2, 1}).grapheme, "c");
    EXPECT_EQ(clipped_canvas.cell(Point{3, 1}).grapheme, "c");
    EXPECT_EQ(clipped_canvas.cell(Point{4, 1}).grapheme, "c");
    EXPECT_EQ(clipped_canvas.cell(Point{5, 1}).grapheme, " ");
    EXPECT_EQ(clipped_canvas.cell(Point{2, 2}).grapheme, "p");
    EXPECT_TRUE(parent->inspect()["clips_children"]);
    EXPECT_EQ(parent->inspect()["content"]["x"], 2);
    EXPECT_EQ(parent->inspect()["content"]["width"], 3);

    // The explicit overflow opt-out relaxes only the ancestor content clip;
    // the parent's margin and every widget's own bordered rect remain hard.
    EXPECT_TRUE(parent->set_clips_children(false));
    EXPECT_FALSE(parent->set_clips_children(false));
    Canvas overflow_canvas(Size{7, 4});
    Painter overflow(overflow_canvas, Rect{0, 0, 7, 4});
    parent->paint(overflow);
    EXPECT_EQ(overflow.dropped_writes(), 1u);
    EXPECT_EQ(overflow_canvas.cell(Point{1, 1}).grapheme, "c");
    EXPECT_EQ(overflow_canvas.cell(Point{5, 1}).grapheme, "c");
}

TEST_F(LifecycleFixture, StrictPaintRejectsAncestorClipViolation) {
    auto parent = std::make_unique<FootprintWidget>(
        "strict-parent", "p", std::vector<Point>{{2, 1}});
    auto child = std::make_unique<FootprintWidget>(
        "strict-child", "c", std::vector<Point>{{1, 1}});
    FootprintWidget* child_ptr = child.get();
    parent->add_child(std::move(child));
    layout::BoxModel box;
    box.padding.left = 1;
    parent->set_box_model(box);
    layout::LayoutContext context;
    parent->arrange(context, Rect{1, 1, 4, 2});
    child_ptr->arrange(context, Rect{1, 1, 4, 1});

    Canvas canvas(Size{7, 4});
    Painter strict(canvas, Rect{0, 0, 7, 4}, PainterMode::Strict);
    EXPECT_THROW(parent->paint(strict), PaintError);
}

} // namespace
} // namespace avui::widget::test

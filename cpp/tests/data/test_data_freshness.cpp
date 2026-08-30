// Freshness presentation tests — Table 7.20 (AVUI-DAT-038/039): the
// four-state mapping, the no-sample-yet → loading rule, binding-level
// stale_after precedence, and the provisional DataWidget wiring with a
// canvas-level stale-crossing check.
#include <gtest/gtest.h>

#include <memory>
#include <optional>
#include <string>
#include <utility>

#include <avui/data/freshness.hpp>
#include <avui/data/providers.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/application.hpp>

#include "../widget/test_widgets.hpp"
#include "../test_async.hpp"

namespace avui::data::test {
namespace {

using avui::widget::test::TestData;

TEST(FreshnessMapping, Table720Rows) {
    const std::int64_t now = 10000;
    const std::int64_t last_good = 8000;
    const std::optional<std::int64_t> none;
    const std::optional<std::int64_t> window = 5000;

    // No-sample-yet rows (Table 7.20 row 1): CREATED, STARTING, and READY
    // before the first good sample are all loading, never stale.
    for (const ProviderState s :
         {ProviderState::CREATED, ProviderState::STARTING}) {
        EXPECT_TRUE(evaluate_freshness(s, false, 0, now, none, window)
                        .no_sample)
            << to_string(s);
    }
    EXPECT_TRUE(
        evaluate_freshness(ProviderState::READY, false, 0, now, none, window)
            .no_sample);

    // Good: READY with a fresh last-good sample.
    {
        const FreshnessEvaluation e = evaluate_freshness(
            ProviderState::READY, true, last_good, now, none, window);
        ASSERT_FALSE(e.no_sample);
        EXPECT_EQ(e.freshness, Freshness::Good);
        EXPECT_EQ(e.age_ms, 2000);
    }
    // Stale: age beyond the provider window, or provider STALE.
    EXPECT_EQ(evaluate_freshness(ProviderState::READY, true, last_good,
                                 last_good + 5001, none, window)
                  .freshness,
              Freshness::Stale);
    EXPECT_EQ(evaluate_freshness(ProviderState::STALE, true, last_good, now,
                                 none, none)
                  .freshness,
              Freshness::Stale);
    // Degraded and error map directly from lifecycle state.
    EXPECT_EQ(evaluate_freshness(ProviderState::DEGRADED, true, last_good,
                                 now, none, window)
                  .freshness,
              Freshness::Degraded);
    EXPECT_EQ(evaluate_freshness(ProviderState::FAILED, true, last_good, now,
                                 none, window)
                  .freshness,
              Freshness::Error);
    // FAILED without any last-good is still the error row (placeholder).
    EXPECT_EQ(evaluate_freshness(ProviderState::FAILED, false, 0, now, none,
                                 window)
                  .freshness,
              Freshness::Error);
    // No window anywhere: never auto-stales (Table 7.9 stale_after note).
    EXPECT_EQ(evaluate_freshness(ProviderState::READY, true, last_good,
                                 now + 1000000, none, none)
                  .freshness,
              Freshness::Good);
}

TEST(FreshnessMapping, BindingStaleAfterTakesPrecedence) {
    // AVUI-DAT-039: a declared binding value wins over the provider window.
    const std::int64_t last_good = 0;
    const std::optional<std::int64_t> binding_window = 1000;
    const std::optional<std::int64_t> provider_window = 10000;
    const FreshnessEvaluation e =
        evaluate_freshness(ProviderState::READY, true, last_good, 5000,
                           binding_window, provider_window);
    EXPECT_EQ(e.effective_stale_after_ms, binding_window);
    EXPECT_EQ(e.freshness, Freshness::Stale); // 5000 > 1000 (binding)
    // Without the binding value the provider window applies.
    EXPECT_EQ(evaluate_freshness(ProviderState::READY, true, last_good, 5000,
                                 std::nullopt, provider_window)
                  .freshness,
              Freshness::Good);
}

TEST(FreshnessMapping, PresentationStates) {
    FreshnessEvaluation eval;
    // The no-sample-yet row maps onto loading rather than adding a fifth
    // freshness value (Table 7.20).
    EXPECT_EQ(presentation_for_evaluation(eval), PresentationState::Loading);
    eval.no_sample = false;
    eval.freshness = Freshness::Good;
    EXPECT_EQ(presentation_for_evaluation(eval), PresentationState::Normal);
    eval.freshness = Freshness::Stale;
    EXPECT_EQ(presentation_for_evaluation(eval), PresentationState::Stale);
    eval.freshness = Freshness::Degraded;
    EXPECT_EQ(presentation_for_evaluation(eval), PresentationState::Degraded);
    eval.freshness = Freshness::Error;
    EXPECT_EQ(presentation_for_evaluation(eval), PresentationState::Error);
}

struct FreshnessFixture : ::testing::Test {
    VirtualClock clock;
    Application app{"fresh", clock};
    ProviderManager manager{app};

    void pump() { app.drain(4096); }
    void advance_to(std::int64_t now_ms) {
        clock.set_ms(now_ms);
        pump();
    }

    // Canvas-level render of row 0 (the M3a test pattern).
    std::string paint_row0(Widget& w, std::int32_t width = 40,
                           std::int32_t height = 3) {
        layout::LayoutContext ctx;
        w.measure(ctx, Size{width, height});
        w.arrange(ctx, Rect{0, 0, width, height});
        Canvas canvas(Size{width, height});
        Painter painter(canvas, Rect{0, 0, width, height});
        w.paint(painter);
        std::string row;
        for (std::int32_t x = 0; x < width; ++x) {
            row += canvas.cell(Point{x, 0}).grapheme;
        }
        while (!row.empty() && row.back() == ' ') {
            row.pop_back();
        }
        return row;
    }
};

TEST_F(FreshnessFixture, DataWidgetFollowsProviderFreshnessLifecycle) {
    // AVUI-DAT-038 end to end (provisional attach, TODO M3d bindings):
    // loading → good → stale-after crossing flips to the `(stale)` marker.
    ProviderConfig config;
    config.id = "metrics";
    config.interval_ms = 60000;
    config.jitter = 0.0;
    config.stale_after_ms = 5000;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config), [] { return PollResult::good("ok"); }));

    TestData widget("panel", "rows-here");
    FreshnessAttachment attach(manager, "metrics", widget);
    // CREATED before start: the no-sample-yet row → loading.
    EXPECT_EQ(widget.presentation_state(), PresentationState::Loading);
    EXPECT_EQ(paint_row0(widget), "loading\xE2\x80\xA6");

    manager.start("metrics");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] {
            return widget.presentation_state() == PresentationState::Normal;
        }));
    EXPECT_EQ(widget.presentation_state(), PresentationState::Normal);
    EXPECT_EQ(paint_row0(widget), "rows-here");
    EXPECT_FALSE(widget.stale());

    advance_to(4999);
    EXPECT_EQ(widget.presentation_state(), PresentationState::Normal);
    advance_to(5001); // last-good(0) + stale_after(5000) crossed
    EXPECT_EQ(manager.lookup("metrics")->state(), ProviderState::STALE);
    EXPECT_EQ(widget.presentation_state(), PresentationState::Stale);
    // The non-color marker survives mono terminals (AVUI-WID-008).
    EXPECT_EQ(paint_row0(widget), "(stale)");
    EXPECT_TRUE(widget.stale()); // stale projection feeds the style overlay
}

TEST_F(FreshnessFixture, BindingOverrideStalesWidgetWhileProviderStaysReady) {
    // AVUI-DAT-039 through the attachment: the binding-level window crosses
    // earlier than the provider's own stale_after; the attachment's
    // scheduler timer flips the widget even though the provider is READY.
    ProviderConfig config;
    config.id = "feed";
    config.interval_ms = 60000;
    config.jitter = 0.0;
    config.stale_after_ms = 10000;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config), [] { return PollResult::good("ok"); }));

    TestData widget("panel", "rows-here");
    FreshnessAttachment attach(manager, "feed", widget,
                               /*binding_stale_after_ms=*/2000);
    manager.start("feed");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] {
            return widget.presentation_state() == PresentationState::Normal;
        }));
    ASSERT_EQ(widget.presentation_state(), PresentationState::Normal);

    advance_to(2001); // binding window crossed; provider window is 10000
    EXPECT_EQ(manager.lookup("feed")->state(), ProviderState::READY);
    EXPECT_EQ(widget.presentation_state(), PresentationState::Stale);
    EXPECT_EQ(paint_row0(widget), "(stale)");
}

TEST_F(FreshnessFixture, ErrorPresentationCarriesDisplaySafeSummary) {
    // Table 7.20 Error row: error placeholder with a display-safe summary.
    ProviderConfig config;
    config.id = "bad";
    config.jitter = 0.0;
    config.retry.max = 1;
    config.retry.cap_ms = 60000;
    manager.add(std::make_unique<CallableProvider>(
        std::move(config),
        [] { return PollResult::failure("connection refused"); }));

    TestData widget("panel", "rows-here");
    FreshnessAttachment attach(manager, "bad", widget);
    manager.start("bad");
    ASSERT_TRUE(test_support::wait_until(
        app, [&] {
            return widget.presentation_state() == PresentationState::Error;
        }));
    EXPECT_EQ(widget.presentation_state(), PresentationState::Error);
    EXPECT_EQ(paint_row0(widget), "(error) connection refused");
    EXPECT_EQ(widget.availability(), Availability::ERROR);
}

} // namespace
} // namespace avui::data::test

// Presentation-state tests — Table 6.4 (AVUI-WID-007…010): the seven states,
// golden-exact placeholder strings, availability/stale projections, the
// freshness mapping hook, and focus containment.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/render/canvas.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget_tree.hpp>

#include "test_widgets.hpp"

namespace avui::widget::test {
namespace {

struct PresentationFixture : ::testing::Test {
    Queue queue;

    // Paint a widget into a fresh canvas of the given size and return the
    // text of row 0 (grapheme per cell, trailing blanks trimmed).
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

TEST_F(PresentationFixture, EmptyRendersGoldenExactPlaceholder) {
    // Table 6.4: the default empty placeholder is the exact fixed string
    // `(empty)` (golden determinism, AVUI-WID-007).
    TestData w("data", "rows-here");
    w.set_presentation_state(PresentationState::Empty);
    EXPECT_EQ(w.presentation().placeholder_text(), "(empty)");
    EXPECT_EQ(paint_row0(w), "(empty)");
}

TEST_F(PresentationFixture, LoadingRendersGoldenExactMarker) {
    // The reduced-motion static marker `loading…` (file 04 §5.3.5) with the
    // U+2026 ellipsis — byte-exact for golden tests.
    TestData w("data", "rows-here");
    w.set_presentation_state(PresentationState::Loading);
    EXPECT_EQ(w.presentation().placeholder_text(), "loading\xE2\x80\xA6");
    EXPECT_EQ(paint_row0(w), "loading\xE2\x80\xA6");
}

TEST_F(PresentationFixture, AllSevenStatesAreDistinctNonColorMarked) {
    // AVUI-WID-008: every state carries a non-color text marker, distinct
    // from normal content and from each other.
    TestData w("data", "rows-here");
    EXPECT_EQ(paint_row0(w), "rows-here"); // Normal: content

    const PresentationState states[] = {
        PresentationState::Empty,       PresentationState::Loading,
        PresentationState::Stale,       PresentationState::Degraded,
        PresentationState::Error,       PresentationState::Unavailable,
        PresentationState::PermissionDenied,
    };
    std::vector<std::string> rendered;
    for (const PresentationState s : states) {
        TestData fresh("data", "rows-here");
        fresh.set_presentation_state(s);
        rendered.push_back(paint_row0(fresh));
        EXPECT_NE(rendered.back(), "rows-here")
            << "state " << to_string(s) << " must differ from content";
    }
    for (std::size_t i = 0; i < rendered.size(); ++i) {
        for (std::size_t j = i + 1; j < rendered.size(); ++j) {
            EXPECT_NE(rendered[i], rendered[j])
                << "states " << i << " and " << j << " must be distinct";
        }
    }
}

TEST_F(PresentationFixture, ConfiguredEmptyTextOverridesDefault) {
    TestData w("data", "rows");
    w.set_empty_text("nothing to show");
    w.set_presentation_state(PresentationState::Empty);
    EXPECT_EQ(paint_row0(w), "nothing to show");
}

TEST_F(PresentationFixture, ErrorPlaceholderCarriesDisplaySafeSummary) {
    TestData w("data", "rows");
    PresentationStateMachine::Context ctx;
    ctx.message = "timeout";
    w.set_presentation_state(PresentationState::Error, ctx);
    EXPECT_EQ(paint_row0(w), "(error) timeout");
}

TEST_F(PresentationFixture, StateTransitionProjections) {
    // The machine projects onto the orthogonal dimensions (Table 3.7) —
    // availability values come from file 02; the stale projection feeds the
    // style overlay (file 06 §7.6.5).
    TestData w("data", "rows");
    std::vector<std::pair<PresentationState, PresentationState>> transitions;
    w.presentation().on_transition =
        [&transitions](PresentationState from, PresentationState to) {
            transitions.emplace_back(from, to);
        };

    w.set_presentation_state(PresentationState::Loading);
    EXPECT_EQ(w.availability(), Availability::LOADING);
    EXPECT_TRUE(w.pseudo_state("loading"));

    w.set_presentation_state(PresentationState::Stale);
    EXPECT_EQ(w.availability(), Availability::AVAILABLE);
    EXPECT_TRUE(w.stale()); // TaggableNode freshness projection

    w.set_presentation_state(PresentationState::Error);
    EXPECT_EQ(w.availability(), Availability::ERROR);
    EXPECT_FALSE(w.stale());
    EXPECT_TRUE(w.pseudo_state("error"));

    w.set_presentation_state(PresentationState::Normal);
    EXPECT_EQ(w.availability(), Availability::AVAILABLE);

    ASSERT_EQ(transitions.size(), 4u);
    EXPECT_EQ(transitions[0].first, PresentationState::Normal);
    EXPECT_EQ(transitions[0].second, PresentationState::Loading);
    EXPECT_EQ(transitions[3].second, PresentationState::Normal);

    // Same-state set is a no-op (AVUI-STA-006 analogue).
    const std::size_t before = transitions.size();
    w.set_presentation_state(PresentationState::Normal);
    EXPECT_EQ(transitions.size(), before);
}

TEST_F(PresentationFixture, FreshnessMappingHook) {
    // AVUI-WID-009: the four freshness values of file 06 §7.6.5 map onto
    // the widget-side states (full provider mapping lands in M3b).
    EXPECT_EQ(presentation_for_freshness(Freshness::Good),
              PresentationState::Normal);
    EXPECT_EQ(presentation_for_freshness(Freshness::Stale),
              PresentationState::Stale);
    EXPECT_EQ(presentation_for_freshness(Freshness::Degraded),
              PresentationState::Degraded);
    EXPECT_EQ(presentation_for_freshness(Freshness::Error),
              PresentationState::Error);

    TestData w("data", "rows");
    w.apply_freshness(Freshness::Degraded);
    EXPECT_EQ(w.presentation_state(), PresentationState::Degraded);
    EXPECT_EQ(paint_row0(w), "(degraded)");
}

TEST_F(PresentationFixture, PlaceholderStatesKeepDeclaredFocusability) {
    // AVUI-WID-010: placeholders participate in focus traversal as ordinary
    // content — the widget's declared focus policy is unchanged by states,
    // and no state traps or steals focus (no focus-manager interaction at
    // all from the machine).
    TestData w("data", "rows", /*focusable=*/true);
    w.set_presentation_state(PresentationState::Empty);
    EXPECT_TRUE(w.focusable());
    EXPECT_EQ(w.availability(),
              Availability::AVAILABLE); // Empty stays navigable/eligible
    w.set_presentation_state(PresentationState::PermissionDenied);
    EXPECT_TRUE(w.focusable()); // denied stays navigable, never traps
}

TEST_F(PresentationFixture, InspectionExposesPresentationState) {
    TestData w("data", "rows");
    w.set_presentation_state(PresentationState::Loading);
    const nlohmann::json j = w.inspect();
    EXPECT_EQ(j.at("presentation_state"), "loading");
}

} // namespace
} // namespace avui::widget::test

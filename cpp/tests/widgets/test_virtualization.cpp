// Baseline-widget virtualization primitives — stable visible windows,
// keyed cursor/scroll anchoring, and bounded selection (AVUI-WID-028,
// AVUI-WID-029, AVUI-WID-030, AVUI-WID-031).
#include <gtest/gtest.h>

#include <algorithm>
#include <cstdint>
#include <limits>
#include <string>
#include <vector>

#include <avui/widget/widget.hpp>
#include <avui/widgets/virtualization.hpp>

namespace avui::widgets::test {
namespace {

TEST(Virtualization, VisibleRangeClampsAndOverscansDeterministically) {
    EXPECT_EQ(compute_visible_range(100, 10, 5, 2),
              (VisibleRange{10, 5, 8, 9}));
    EXPECT_EQ(compute_visible_range(100, -20, 5, 2),
              (VisibleRange{0, 5, 0, 7}));
    EXPECT_EQ(compute_visible_range(100, 98, 10, 2),
              (VisibleRange{98, 2, 96, 4}));
    EXPECT_EQ(compute_visible_range(0, 4, 8, 2), VisibleRange{});
    EXPECT_EQ(compute_visible_range(20, 4, 0, 2), VisibleRange{});
}

TEST(Virtualization, RenderWindowVisitsOnlyVisibleRowsPlusOverscan) {
    const VisibleRange range =
        compute_visible_range(100000, 50000, 20, 3);
    std::vector<RowIndex> visited;
    for_each_visible_row(range, 100000,
                         [&](RowIndex row) { visited.push_back(row); });

    ASSERT_EQ(visited.size(), 26u);
    EXPECT_EQ(visited.front(), 49997u);
    EXPECT_EQ(visited.back(), 50022u);
}

TEST(Virtualization, StableKeyAnchorSurvivesInsertionAndEviction) {
    std::vector<std::string> rows{"a", "b", "c"};
    const auto key_at = [&](RowIndex row) {
        return nlohmann::json(rows.at(row));
    };
    const auto find_key = [&](const nlohmann::json& key)
        -> std::optional<RowIndex> {
        const auto it = std::find(rows.begin(), rows.end(), key.get<std::string>());
        if (it == rows.end()) {
            return std::nullopt;
        }
        return static_cast<RowIndex>(std::distance(rows.begin(), it));
    };

    KeyedScrollAnchor anchor;
    anchor.scroll_to(1, rows.size(), key_at);
    ASSERT_TRUE(anchor.key().has_value());
    EXPECT_EQ(*anchor.key(), "b");

    rows.insert(rows.begin(), "x");
    anchor.reanchor(rows.size(), key_at, find_key);
    EXPECT_EQ(anchor.row(), 2u);
    EXPECT_EQ(*anchor.key(), "b");

    rows.erase(std::find(rows.begin(), rows.end(), "b"));
    anchor.reanchor(rows.size(), key_at, find_key);
    EXPECT_EQ(anchor.row(), 2u);
    EXPECT_EQ(*anchor.key(), "c");

    rows.clear();
    anchor.reanchor(0, key_at, find_key);
    EXPECT_EQ(anchor.row(), 0u);
    EXPECT_FALSE(anchor.key().has_value());
}

TEST(Virtualization, SelectionUsesStableKeysAndEnforcesItsBound) {
    SelectionSet selected;
    EXPECT_TRUE(selected.select("b"));
    EXPECT_TRUE(selected.select("a"));
    EXPECT_FALSE(selected.select("a"));
    EXPECT_EQ(selected.keys(),
              (std::vector<nlohmann::json>{"a", "b"}));

    bool now_selected = false;
    EXPECT_TRUE(selected.toggle("a", now_selected));
    EXPECT_FALSE(now_selected);
    EXPECT_TRUE(selected.toggle("c", now_selected));
    EXPECT_TRUE(now_selected);
    EXPECT_EQ(selected.prune([](const nlohmann::json& key) {
                  return key == "b";
              }),
              1u);
    EXPECT_EQ(selected.keys(), (std::vector<nlohmann::json>{"b"}));

    selected.clear();
    for (std::size_t i = 0; i < SelectionSet::kMaxSelections; ++i) {
        ASSERT_TRUE(selected.select(i));
    }
    EXPECT_FALSE(selected.select(SelectionSet::kMaxSelections));
    EXPECT_EQ(selected.size(), SelectionSet::kMaxSelections);
}

TEST(Virtualization, EvictionMarkerRaisesHoldsAndClearsDeterministically) {
    EvictionMarker marker;
    EXPECT_FALSE(marker.active());
    EXPECT_EQ(marker.events(), 0u);
    EXPECT_EQ(marker.under_scroll(), 0u);

    marker.observe_update(nlohmann::json("a"), 3, false, false);
    EXPECT_TRUE(marker.active());
    EXPECT_EQ(marker.anchor_key(), "a");
    EXPECT_EQ(marker.events(), 1u);
    EXPECT_EQ(marker.under_scroll(), 3u);

    // Off-tail loss without anchor loss grows only the loss counter.
    marker.observe_update(nlohmann::json(), 2, false, false);
    EXPECT_TRUE(marker.active());
    EXPECT_EQ(marker.events(), 1u);
    EXPECT_EQ(marker.under_scroll(), 5u);

    // Buffer-neutral rebuilds (filter/sort/replace) change nothing.
    marker.observe_update(nlohmann::json(), 0, false, false);
    EXPECT_EQ(marker.events(), 1u);
    EXPECT_EQ(marker.under_scroll(), 5u);

    // Reaching the tail clears the marker; counters remain truthful.
    marker.observe_scroll(true);
    EXPECT_FALSE(marker.active());
    EXPECT_TRUE(marker.anchor_key().is_null());
    EXPECT_EQ(marker.events(), 1u);
    EXPECT_EQ(marker.under_scroll(), 5u);

    // Tail-pinned evictions neither raise the marker nor count as losses.
    marker.observe_update(nlohmann::json("b"), 4, true, false);
    EXPECT_FALSE(marker.active());
    EXPECT_EQ(marker.events(), 1u);
    EXPECT_EQ(marker.under_scroll(), 5u);

    // An emptied model clears the marker; the loss history is retained.
    marker.observe_update(nlohmann::json("c"), 1, false, false);
    EXPECT_TRUE(marker.active());
    marker.observe_update(nlohmann::json(), 0, false, true);
    EXPECT_FALSE(marker.active());
    EXPECT_TRUE(marker.anchor_key().is_null());
    EXPECT_EQ(marker.events(), 2u);
    EXPECT_EQ(marker.under_scroll(), 6u);

    // Surrogate buffer identity is accepted and isolated from the caller.
    marker.observe_update(nlohmann::json{{"$seq", 7}}, 1, false, false);
    EXPECT_TRUE(marker.active());
    EXPECT_EQ(marker.anchor_key(), (nlohmann::json{{"$seq", 7}}));
    nlohmann::json surrogate = marker.anchor_key();
    surrogate["$seq"] = 99;
    EXPECT_EQ(marker.anchor_key(), (nlohmann::json{{"$seq", 7}}));

    // Rejects non-scalar identities with the structured widget error.
    EXPECT_THROW(
        marker.observe_update(nlohmann::json{{"seq", {1, 2}}}, 1, false, false),
        WidgetError);
    EXPECT_THROW(
        marker.observe_update(nlohmann::json{{"seq", nullptr}}, 1, false,
                              false),
        WidgetError);
}

TEST(Virtualization, EvictionMarkerCountersSaturateWithoutOverflow) {
    EvictionMarker marker;
    const std::uint64_t saturation = std::numeric_limits<std::uint64_t>::max();
    marker.observe_update(nlohmann::json("x"), saturation, false, false);
    EXPECT_EQ(marker.under_scroll(), saturation);
    marker.observe_update(nlohmann::json("y"), saturation, false, false);
    EXPECT_EQ(marker.events(), 2u);
    EXPECT_EQ(marker.under_scroll(), saturation);
}

} // namespace
} // namespace avui::widgets::test

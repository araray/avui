// Layout inspection record tests (§5.4.6, AVUI-LAY-010): per-widget
// constraint -> measurement -> arrangement chains as deterministic JSON,
// sufficient for the `explain-layout` CLI without re-running layout.
#include <gtest/gtest.h>

#include <string>

#include <avui/layout/engine.hpp>
#include <avui/layout/inspect.hpp>

#include "mock_layout_node.hpp"

namespace avui::layout::test {
namespace {

// Two-level tree: a vertical stack root (header auto, body fr) whose body
// is a dock container (left rail + fill). One leaf carries a declarative
// source location.
struct Fixture {
    MockContainer root{"root", StackLayout{}};
    MockContainer* body;
    MockLeaf* header;
    MockLeaf* rail;
    MockLeaf* main;

    Fixture() {
        root.policy<StackLayout>().tracks = {Length::auto_(), Length::fr(1)};
        header = &root.add_leaf("header", Size{10, 2});
        auto body_owned = std::make_unique<MockContainer>(
            "body", DockLayout{});
        body_owned->policy<DockLayout>().edges = {DockEdge::Left,
                                                  DockEdge::Fill};
        rail = &body_owned->add_leaf("rail", Size{6, 9});
        rail->source = "app.avui:14:5";
        main = &body_owned->add_leaf("main", Size{9, 9});
        body = &root.add_container(std::move(body_owned));
    }

    LayoutRecorder recorder;

    LayoutResult run(LayoutEngine& engine, std::uint64_t epoch) {
        LayoutContext ctx;
        ctx.epoch = epoch;
        ctx.cause = epoch == 1 ? InvalidationCause::Initial
                               : InvalidationCause::Resize;
        ctx.recorder = &recorder;
        return engine.run(ctx, root, Size{40, 12});
    }
};

TEST(LayoutInspect, RecordsChainCompleteness) {
    Fixture f;
    LayoutEngine engine;
    const LayoutResult r = f.run(engine, 1);
    ASSERT_TRUE(r.settled);

    // Records cover the root and arranged children at both levels (the final
    // settle pass), in document/preorder arrangement order.
    std::vector<std::string> ids;
    for (const LayoutRecord& rec : f.recorder.records()) {
        ids.push_back(rec.node_id);
    }
    EXPECT_EQ(ids, (std::vector<std::string>{"root", "header", "body",
                                             "rail", "main"}));

    const LayoutRecord& root = f.recorder.records()[0];
    EXPECT_EQ(root.arranged_by, "root");
    EXPECT_TRUE(root.requested_unit.is_null());
    EXPECT_EQ(root.constraint, (Size{40, 12}));
    EXPECT_EQ(root.arranged, (Rect{0, 0, 40, 12}));

    const LayoutRecord& header = f.recorder.records()[1];
    // The full derivation chain (AVUI-LAY-010): requested constraint,
    // measured result, arranged rect, clipping, overflow, cause.
    EXPECT_EQ(header.arranged_by, "stack:vertical");
    EXPECT_EQ(header.requested_unit, nlohmann::json("auto"));
    EXPECT_EQ(header.constraint, (Size{40, 12}));
    EXPECT_EQ(header.measured, (Size{10, 2}));
    EXPECT_EQ(header.arranged, (Rect{0, 0, 40, 2}));
    EXPECT_EQ(header.content, header.arranged); // no box model
    EXPECT_FALSE(header.too_small);
    EXPECT_FALSE(header.clipped);
    EXPECT_EQ(header.overflow.policy_x, OverflowPolicy::Clip);
    EXPECT_EQ(header.cause, InvalidationCause::Initial);
    EXPECT_EQ(header.epoch, 1u);
    EXPECT_GT(header.pass, 0u);
    EXPECT_TRUE(header.source_location.empty());

    const LayoutRecord& body = f.recorder.records()[2];
    EXPECT_EQ(body.requested_unit, nlohmann::json("*")); // 1fr canonical
    EXPECT_EQ(body.arranged, (Rect{0, 2, 40, 10}));

    // Nested records carry their own container's derivation.
    const LayoutRecord& rail = f.recorder.records()[3];
    EXPECT_EQ(rail.arranged_by, "dock");
    EXPECT_EQ(rail.arranged, (Rect{0, 2, 6, 10}));
    EXPECT_EQ(rail.source_location, "app.avui:14:5");
    const LayoutRecord& main = f.recorder.records()[4];
    EXPECT_EQ(main.arranged, (Rect{6, 2, 34, 10}));
}

TEST(LayoutInspect, JsonIsDeterministicAndSchemaComplete) {
    Fixture f;
    LayoutEngine engine;
    ASSERT_TRUE(f.run(engine, 1).settled);
    const std::string first = f.recorder.serialize(1, 2);

    // Re-run the identical layout into a fresh recorder: byte-identical.
    Fixture f2;
    LayoutEngine engine2;
    ASSERT_TRUE(f2.run(engine2, 1).settled);
    const std::string second = f2.recorder.serialize(1, 2);
    EXPECT_EQ(first, second);

    const nlohmann::json j = f.recorder.to_json(1, 2);
    ASSERT_EQ(j.at("records").size(), 5u);
    for (const auto& rec : j.at("records")) {
        // The recorder fields consumed by `explain-layout` (AVUI-LAY-010).
        for (const char* key :
             {"node", "arranged_by", "requested_unit", "constraint",
              "measured", "arranged", "content", "box", "too_small",
              "clipped", "overflow", "cause", "source_location", "epoch",
              "pass"}) {
            EXPECT_TRUE(rec.contains(key)) << key;
        }
        EXPECT_TRUE(rec.at("constraint").at("width").is_number_integer());
        EXPECT_TRUE(rec.at("arranged").at("origin").at("x").is_number_integer());
    }
    // The overlay/absolute-style null: rail/main have requested units only
    // if configured; the dock records null without configured extents.
    EXPECT_TRUE(j.at("records").at(3).at("requested_unit").is_null());
    // Source location is null when absent, the string when present.
    EXPECT_TRUE(j.at("records").at(0).at("source_location").is_null());
    EXPECT_EQ(j.at("records").at(3).at("source_location"), "app.avui:14:5");
}

TEST(LayoutInspect, RecordsReflectTheFinalSettlePass) {
    Fixture f;
    LayoutEngine engine;
    ASSERT_TRUE(f.run(engine, 1).settled);
    // Every record carries the same epoch and the settle pass number (the
    // recorder is cleared per pass so stale records never linger).
    const std::uint32_t pass = f.recorder.records().front().pass;
    for (const LayoutRecord& rec : f.recorder.records()) {
        EXPECT_EQ(rec.epoch, 1u);
        EXPECT_EQ(rec.pass, pass);
    }
}

} // namespace
} // namespace avui::layout::test

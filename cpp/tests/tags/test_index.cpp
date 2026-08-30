// Live tag index tests — incremental maintenance and transactionality
// (AVUI-TAG-013), the query planner and tree-scan fallback (AVUI-TAG-014),
// plan diagnostics (AVUI-TAG-015), and document-order determinism
// (AVUI-DOM-008). Uses the shared mock tree from mock_node.hpp.

#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/runtime/queue.hpp>
#include <avui/tags/index.hpp>

#include "mock_node.hpp"

namespace {

using avui::Queue;
using avui::tags::Provenance;
using avui::tags::Tag;
using avui::tags::TagIndex;
using avui::tags::compile_query;
using avui::tags::test::Fixture;
using avui::tags::test::MockNode;
using avui::tags::test::apply_tag_added;
using avui::tags::test::apply_tag_removed;
using avui::tags::test::make_fixture;

// Compile-or-fail helper bound to the fixture's type registry.
avui::tags::Matcher must_compile(const Fixture& f, const std::string& q) {
    avui::tags::CompileResult r = compile_query(q, &f.types);
    EXPECT_TRUE(r.ok()) << "query: " << q;
    return std::move(*r.matcher);
}

std::vector<std::string> ids(const avui::tags::QueryResult& r) {
    return r.ids();
}

class DrainPoisonNode final : public avui::tags::TaggableNode {
  public:
    void poison() { poisoned_ = true; }

    std::string_view id() const override {
        check();
        return "poison";
    }
    std::string_view type_name() const override {
        check();
        return "View";
    }
    const std::vector<avui::tags::TagAssignment>&
    tag_assignments() const override {
        check();
        return assignments_;
    }
    bool pseudo_state(std::string_view) const override {
        check();
        return false;
    }
    const avui::tags::TaggableNode* parent() const override {
        check();
        return nullptr;
    }
    std::size_t child_count() const override {
        check();
        return 0;
    }
    const avui::tags::TaggableNode* child(std::size_t) const override {
        check();
        return nullptr;
    }

  private:
    void check() const {
        if (poisoned_) {
            throw std::runtime_error("destroyed index touched queued node");
        }
    }

    bool poisoned_ = false;
    std::vector<avui::tags::TagAssignment> assignments_;
};

TEST(TagIndex, MountThroughQueueVisibleAfterDrain) {
    Fixture f = make_fixture();
    Queue q;
    TagIndex index;

    EXPECT_EQ(index.post_mounted(q, *f.tree), avui::PostResult::Accepted);
    EXPECT_EQ(index.post_mounted(q, *f.overlay), avui::PostResult::Accepted);
    // Not yet applied: updates apply when the queue drains (AVUI-TAG-013).
    EXPECT_EQ(index.mounted_count(), 0u);
    EXPECT_EQ(index.generation(), 0u);

    q.drain();
    EXPECT_EQ(index.mounted_count(), 10u);
    EXPECT_EQ(index.generation(), 2u); // one bump per transaction

    auto r = index.query(must_compile(f, "prod"));
    EXPECT_EQ(ids(r), (std::vector<std::string>{"header", "metrics", "alerts",
                                                 "refresh", "confirm"}));
}

TEST(TagIndex, QueuedNotificationIsInertAfterIndexDestruction) {
    Queue queue;
    DrainPoisonNode node;
    {
        auto index = std::make_unique<TagIndex>();
        ASSERT_EQ(index->post_mounted(queue, node),
                  avui::PostResult::Accepted);
    }
    node.poison();

    EXPECT_NO_THROW(queue.drain());
}

TEST(TagIndex, IncrementalTagUpdatesVisibleAfterDrain) {
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    index.notify_mounted(*f.overlay);

    MockNode* help = f.find("help");
    Queue q;
    const Tag focus_tag = Tag::parse("focus-candidate");
    ASSERT_EQ(apply_tag_added(q, index, *help, focus_tag, Provenance::Code),
              avui::PostResult::Accepted);

    // Before the drain: stale membership is not observable from queries at
    // this generation — the mutation and index update land together.
    const std::uint64_t g = index.generation();
    EXPECT_TRUE(index.query(must_compile(f, "focus-candidate")).nodes.empty());
    EXPECT_EQ(index.generation(), g);

    q.drain();
    EXPECT_EQ(index.generation(), g + 1);
    EXPECT_EQ(ids(index.query(must_compile(f, "focus-candidate"))),
              std::vector<std::string>{"help"});

    // Removal via the same transaction pattern.
    ASSERT_EQ(apply_tag_removed(q, index, *help, focus_tag, Provenance::Code),
              avui::PostResult::Accepted);
    EXPECT_EQ(index.generation(), g + 1); // not yet
    q.drain();
    EXPECT_EQ(index.generation(), g + 2);
    EXPECT_TRUE(index.query(must_compile(f, "focus-candidate")).nodes.empty());
}

TEST(TagIndex, GenerationMonotonicAndNoOpMutations) {
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    const std::uint64_t g0 = index.generation();

    MockNode* help = f.find("help");
    index.notify_tag_added(*help, Tag::parse("a1"), Provenance::Code);
    EXPECT_EQ(index.generation(), g0 + 1);
    index.notify_tag_added(*help, Tag::parse("a2"), Provenance::Code);
    EXPECT_EQ(index.generation(), g0 + 2);

    // No-ops do not bump: removing an absent assignment; touching an
    // unmounted node; double-mount.
    MockNode stray("stray", "View");
    index.notify_tag_removed(*help, Tag::parse("absent"), Provenance::Code);
    index.notify_tag_added(stray, Tag::parse("a3"), Provenance::Code);
    index.notify_mounted(*f.tree);
    EXPECT_EQ(index.generation(), g0 + 2);
    EXPECT_FALSE(index.is_mounted(stray));
}

TEST(TagIndex, MultiProvenanceRemovalSemantics) {
    // AVUI-TAG-005 via the index: the tag persists while any authority's
    // assignment remains; from(...) sees the surviving provenance.
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    index.notify_mounted(*f.overlay);

    MockNode* help = f.find("help");
    const Tag t = Tag::parse("shared");
    index.notify_tag_added(*help, t, Provenance::Config);
    help->assign(t, Provenance::Config);
    index.notify_tag_added(*help, t, Provenance::Plugin);
    help->assign(t, Provenance::Plugin);

    EXPECT_EQ(index.tag_cardinality("shared"), 1u); // one holder, two
                                                    // assignments
    ASSERT_TRUE(index.assignments(*help) != nullptr);
    EXPECT_EQ(index.assignments(*help)->size(), 2u);

    index.notify_tag_removed(*help, t, Provenance::Config);
    help->unassign(t, Provenance::Config);
    EXPECT_EQ(ids(index.query(must_compile(f, "shared"))),
              std::vector<std::string>{"help"});
    EXPECT_EQ(ids(index.query(must_compile(f, "shared,from(plugin)"))),
              std::vector<std::string>{"help"});
    EXPECT_TRUE(
        index.query(must_compile(f, "shared,from(config)")).nodes.empty());

    index.notify_tag_removed(*help, t, Provenance::Plugin);
    help->unassign(t, Provenance::Plugin);
    EXPECT_TRUE(index.query(must_compile(f, "shared")).nodes.empty());
    EXPECT_EQ(index.tag_cardinality("shared"), 0u);
}

TEST(TagIndex, UnmountRemovesSubtreeMembership) {
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    index.notify_mounted(*f.overlay);
    const std::uint64_t g = index.generation();

    index.notify_unmounted(*f.find("main"));
    EXPECT_EQ(index.generation(), g + 1);
    // No stale membership: the unmounted subtree never appears (AVUI-TAG-013).
    EXPECT_EQ(ids(index.query(must_compile(f, "prod"))),
              (std::vector<std::string>{"header", "confirm"}));
    EXPECT_TRUE(index.query(must_compile(f, "metrics")).nodes.empty());
    EXPECT_TRUE(index.query(must_compile(f, "#refresh")).nodes.empty());
    EXPECT_EQ(index.mounted_count(), 5u);
}

TEST(TagIndex, PlannerPicksSmallestCandidateSet) {
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    index.notify_mounted(*f.overlay);

    // prod: 5 holders; metrics: 1 → driving term is tag:metrics (AVUI-TAG-014).
    auto r = index.query(must_compile(f, "prod,metrics"));
    EXPECT_EQ(r.plan.driving_term, "tag:metrics");
    EXPECT_FALSE(r.plan.tree_scan_fallback);
    EXPECT_EQ(ids(r), std::vector<std::string>{"metrics"});
    ASSERT_EQ(r.plan.term_candidates.size(), 2u);
    // Per-term candidate counts are surfaced (order = term order).
    std::size_t prod_count = 0, metrics_count = 0;
    for (const auto& [term, count] : r.plan.term_candidates) {
        if (term == "tag:prod") prod_count = count;
        if (term == "tag:metrics") metrics_count = count;
    }
    EXPECT_EQ(prod_count, 5u);
    EXPECT_EQ(metrics_count, 1u);
    // The non-driving indexable term is evaluated as a residual.
    EXPECT_EQ(r.plan.residual_filters,
              std::vector<std::string>{"tag:prod"});

    // Filter-only terms (state, provenance, negation) are residuals.
    auto r2 = index.query(must_compile(f, "metrics,from(plugin)"));
    EXPECT_EQ(r2.plan.driving_term, "tag:metrics");
    EXPECT_EQ(r2.plan.residual_filters,
              std::vector<std::string>{"from:plugin"});
}

TEST(TagIndex, PlannerIndexableTerms) {
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    index.notify_mounted(*f.overlay);

    auto prefix = index.query(must_compile(f, "agent:*"));
    EXPECT_EQ(prefix.plan.driving_term, "prefix:agent");
    EXPECT_EQ(ids(prefix), std::vector<std::string>{"metrics"});

    auto id = index.query(must_compile(f, "#refresh"));
    EXPECT_EQ(id.plan.driving_term, "id:refresh");
    EXPECT_EQ(ids(id), std::vector<std::string>{"refresh"});

    auto type = index.query(must_compile(f, "Table"));
    EXPECT_EQ(type.plan.driving_term, "type:Table");
    EXPECT_EQ(ids(type), (std::vector<std::string>{"metrics", "alerts"}));

    // OR unions the per-branch driving sets.
    auto disj = index.query(must_compile(f, "metrics|alerts"));
    EXPECT_EQ(disj.plan.driving_term, "or(tag:metrics,tag:alerts)");
    EXPECT_FALSE(disj.plan.tree_scan_fallback);
    EXPECT_EQ(ids(disj), (std::vector<std::string>{"metrics", "alerts"}));
}

TEST(TagIndex, TreeScanFallback) {
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    index.notify_mounted(*f.overlay);

    // No indexable positive term → documented fallback (AVUI-TAG-014).
    auto r = index.query(must_compile(f, "!deprecated"));
    EXPECT_TRUE(r.plan.tree_scan_fallback);
    EXPECT_TRUE(r.plan.driving_term.empty());
    EXPECT_EQ(ids(r), (std::vector<std::string>{"root", "header", "main",
                                                "metrics", "refresh", "help",
                                                "footer", "overlay-root",
                                                "confirm"}));

    // Provenance-only query is filter-only → fallback too, still correct.
    auto rp = index.query(must_compile(f, "from(plugin)"));
    EXPECT_TRUE(rp.plan.tree_scan_fallback);
    EXPECT_EQ(ids(rp), (std::vector<std::string>{"metrics", "refresh"}));

    // An OR with an unplannable branch falls back as a whole.
    auto ro = index.query(must_compile(f, "metrics|!prod"));
    EXPECT_TRUE(ro.plan.tree_scan_fallback);
    EXPECT_EQ(ids(ro), (std::vector<std::string>{"root", "main", "metrics",
                                                 "help", "footer",
                                                 "overlay-root"}));
}

TEST(TagIndex, PlanDiagnosticsJson) {
    Fixture f = make_fixture();
    TagIndex index;
    index.notify_mounted(*f.tree);
    index.notify_mounted(*f.overlay);

    auto r = index.query(must_compile(f, "prod,!deprecated"));
    const nlohmann::json j = r.plan.to_json();
    EXPECT_EQ(j.at("driving_term"), "tag:prod");
    EXPECT_EQ(j.at("generation"), index.generation());
    EXPECT_EQ(j.at("tree_scan_fallback"), false);
    EXPECT_EQ(j.at("result_count"), 4u);
    ASSERT_EQ(j.at("term_candidates").size(), 1u);
    EXPECT_EQ(j.at("term_candidates")[0].at("term"), "tag:prod");
    EXPECT_EQ(j.at("term_candidates")[0].at("candidates"), 5u);
    EXPECT_EQ(j.at("residual_filters"),
              std::vector<std::string>{"not(tag:deprecated)"});
    // Deterministic serialization (nlohmann orders object keys).
    EXPECT_EQ(j.dump(), r.plan.to_json().dump());

    auto fb = index.query(must_compile(f, "!prod"));
    EXPECT_TRUE(fb.plan.to_json().at("driving_term").is_null());
    EXPECT_EQ(fb.plan.to_json().at("tree_scan_fallback"), true);
}

TEST(TagIndex, DocumentOrderDeterminism) {
    // AVUI-DOM-008: identical trees produce identical result sequences.
    Fixture a = make_fixture();
    Fixture b = make_fixture();
    TagIndex ia, ib;
    ia.notify_mounted(*a.tree);
    ia.notify_mounted(*a.overlay);
    ib.notify_mounted(*b.tree);
    ib.notify_mounted(*b.overlay);

    for (const char* q : {"prod", "*", "metrics|alerts|os:linux",
                          "!deprecated", "Button", "from(config)"}) {
        EXPECT_EQ(ids(ia.query(must_compile(a, q))),
                  ids(ib.query(must_compile(b, q))))
            << "query: " << q;
    }
    // And the sequence is the reference preorder of the fixture.
    EXPECT_EQ(ids(ia.query(must_compile(a, "*"))),
              (std::vector<std::string>{"root", "header", "main", "metrics",
                                        "alerts", "refresh", "help", "footer",
                                        "overlay-root", "confirm"}));
}

TEST(TagIndex, OverlayOrderFollowsMountOrder) {
    // Root order (= overlay-stack order) is mount order (M2a interpretation
    // of AVUI-DOM-008's "overlay subtrees ordered by the overlay stack").
    Fixture a = make_fixture();
    Fixture b = make_fixture();
    TagIndex ia, ib;
    ia.notify_mounted(*a.tree);
    ia.notify_mounted(*a.overlay); // tree first, overlay on top
    ib.notify_mounted(*b.overlay); // overlay first
    ib.notify_mounted(*b.tree);

    const std::vector<std::string> ta = ids(ia.query(must_compile(a, "prod")));
    const std::vector<std::string> tb = ids(ib.query(must_compile(b, "prod")));
    EXPECT_EQ(ta.back(), "confirm");   // overlay last
    EXPECT_EQ(tb.front(), "confirm");  // overlay first
}

} // namespace

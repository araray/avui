// Named selection-set conformance — file 08 §9.4
// (AVUI-TAG-016/017/018).

#include <string>
#include <vector>

#include <gtest/gtest.h>

#include <avui/core/address.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/tags/selection.hpp>

#include "mock_node.hpp"

namespace {

using avui::Application;
using avui::VirtualClock;
using avui::tags::Provenance;
using avui::tags::SelectionError;
using avui::tags::SelectionManager;
using avui::tags::SelectionMember;
using avui::tags::SelectionMode;
using avui::tags::SelectionSet;
using avui::tags::Tag;
using avui::tags::TagIndex;
using avui::tags::test::Fixture;
using avui::tags::test::MockNode;
using avui::tags::test::make_fixture;

std::string address_of(const avui::tags::TaggableNode& node) {
    return "avui://app/fleet/view/main/widget/" +
           avui::encode_segment(node.id());
}

std::vector<std::string>
member_ids(const std::vector<SelectionMember>& members) {
    std::vector<std::string> ids;
    for (const SelectionMember& member : members)
        ids.push_back(member.widget);
    return ids;
}

struct Harness {
    Fixture fixture = make_fixture();
    TagIndex index;
    VirtualClock clock;
    Application app{"fleet", clock};
    SelectionManager selections{app, index, address_of};

    Harness() {
        index.types() = fixture.types;
        index.notify_mounted(*fixture.tree);
        index.notify_mounted(*fixture.overlay);
    }
};

TEST(SelectionSet, FrozenSchemaAddressOrderReasonsAndCreationStamp) {
    Harness h;
    h.clock.set_ms(42);
    SelectionSet& set =
        h.selections.freeze("quarantine-wave", "*@prod,!deprecated");

    EXPECT_EQ(set.id(), "quarantine-wave");
    EXPECT_EQ(set.name(), "quarantine-wave");
    EXPECT_EQ(set.address(),
              "avui://app/fleet/selection/quarantine-wave");
    EXPECT_EQ(avui::canonicalize(set.address()), set.address());
    EXPECT_EQ(set.mode(), SelectionMode::Frozen);
    EXPECT_EQ(set.query(), "prod,!deprecated");
    EXPECT_EQ(set.provenance(), Provenance::Code);
    EXPECT_EQ(set.created_sequence(), 1u);
    EXPECT_EQ(set.created_timestamp_ms(), 42);
    EXPECT_EQ(set.revision(), 0u);
    EXPECT_EQ(set.generation(), h.index.generation());
    EXPECT_EQ(set.query_plan().driving_term, "tag:prod");

    const auto& members = set.members();
    EXPECT_EQ(member_ids(members),
              (std::vector<std::string>{"header", "metrics", "refresh",
                                        "confirm"}));
    ASSERT_EQ(members.size(), 4u);
    EXPECT_EQ(members[0].rank, 1u);
    EXPECT_EQ(members[1].rank, 3u);
    EXPECT_EQ(members[2].rank, 5u);
    EXPECT_EQ(members[3].rank, 9u);
    for (const SelectionMember& member : members) {
        EXPECT_EQ(member.reasons, std::vector<std::string>{"tag:prod"});
        EXPECT_TRUE(avui::validate(member.address));
    }

    const nlohmann::json json = set.to_json();
    EXPECT_EQ(json.size(), 12u);
    EXPECT_EQ(json.at("$schema"), "avui.selection/v1");
    EXPECT_EQ(json.at("id"), "quarantine-wave");
    EXPECT_EQ(json.at("name"), "quarantine-wave");
    EXPECT_EQ(json.at("address"), set.address());
    EXPECT_EQ(json.at("mode"), "frozen");
    EXPECT_EQ(json.at("query"), "prod,!deprecated");
    EXPECT_EQ(json.at("provenance"), "code");
    EXPECT_EQ(json.at("created").at("seq"), 1u);
    EXPECT_EQ(json.at("created").at("ts_ms"), 42);
    EXPECT_EQ(json.at("revision"), 0u);
    EXPECT_EQ(json.at("generation"), h.index.generation());
    EXPECT_EQ(json.at("stats").at("matched"), 4u);
    EXPECT_EQ(json.at("stats").at("dangling"), 0u);
    ASSERT_EQ(json.at("members").size(), 4u);
    EXPECT_EQ(json.at("members")[0].size(), 4u);
    EXPECT_EQ(json.at("members")[1].at("widget"), "metrics");
    EXPECT_EQ(json.at("members")[1].at("rank"), 3u);
    EXPECT_EQ(json.at("members")[1].at("reasons"),
              std::vector<std::string>{"tag:prod"});
}

TEST(SelectionSet, FrozenMembershipNeverChangesAndUnmountsBecomeDangling) {
    Harness h;
    SelectionSet& set = h.selections.freeze("wave", "prod,!deprecated");
    const std::uint64_t captured_generation = set.generation();

    h.index.notify_unmounted(*h.fixture.find("main"));
    EXPECT_GT(h.index.generation(), captured_generation);

    EXPECT_EQ(member_ids(set.members()),
              (std::vector<std::string>{"header", "metrics", "refresh",
                                        "confirm"}));
    EXPECT_EQ(set.generation(), captured_generation);
    EXPECT_EQ(set.revision(), 0u);
    const auto stats = set.stats();
    EXPECT_EQ(stats.matched, 2u);
    EXPECT_EQ(stats.dangling, 2u);
    EXPECT_EQ(set.to_json().at("stats").at("dangling"), 2u);
}

TEST(SelectionSet, LiveResolutionBumpsRevisionExactlyOnMembershipChange) {
    Harness h;
    SelectionSet& set = h.selections.live("production", "prod");
    EXPECT_EQ(set.revision(), 0u);
    EXPECT_EQ(set.members().size(), 5u);

    // A generation change that leaves membership untouched refreshes the
    // cached plan/records but not the membership revision.
    MockNode* help = h.fixture.find("help");
    const Tag unrelated = Tag::parse("unrelated");
    help->assign(unrelated, Provenance::Code);
    h.index.notify_tag_added(*help, unrelated, Provenance::Code);
    EXPECT_EQ(set.revision(), 0u);
    EXPECT_EQ(set.generation(), h.index.generation());

    // Membership grows: one bump.
    const Tag prod = Tag::parse("prod");
    help->assign(prod, Provenance::Code);
    h.index.notify_tag_added(*help, prod, Provenance::Code);
    EXPECT_EQ(set.revision(), 1u);
    EXPECT_TRUE(set.contains("help"));
    EXPECT_EQ(set.revision(), 1u); // repeated access at one generation

    // A second provenance assignment does not change the ID membership.
    help->assign(prod, Provenance::Plugin);
    h.index.notify_tag_added(*help, prod, Provenance::Plugin);
    EXPECT_EQ(set.revision(), 1u);

    // Structural removal drops several IDs but is one membership change and
    // therefore one further revision.
    h.index.notify_unmounted(*h.fixture.find("main"));
    EXPECT_EQ(set.revision(), 2u);
    EXPECT_EQ(member_ids(set.members()),
              (std::vector<std::string>{"header", "confirm"}));
    EXPECT_EQ(set.stats().dangling, 0u);
}

TEST(SelectionSet, LiveReorderingUpdatesRanksWithoutChangingMembershipRevision) {
    Harness h;
    SelectionSet& set = h.selections.live("production-order", "prod");
    EXPECT_EQ(member_ids(set.members()),
              (std::vector<std::string>{"header", "metrics", "alerts",
                                        "refresh", "confirm"}));

    // Move the first root behind the overlay root in the index's root order.
    // The same IDs remain selected, so only output order/ranks change.
    h.index.notify_unmounted(*h.fixture.tree);
    h.index.notify_mounted(*h.fixture.tree);
    EXPECT_EQ(set.revision(), 0u);
    EXPECT_EQ(member_ids(set.members()),
              (std::vector<std::string>{"confirm", "header", "metrics",
                                        "alerts", "refresh"}));
    EXPECT_EQ(set.members()[0].rank, 1u);
}

TEST(SelectionSet, ReasonsCoverDisjunctionAndPureNegationDeterministically) {
    Harness h;
    SelectionSet& either = h.selections.freeze("either", "metrics|alerts");
    ASSERT_EQ(either.members().size(), 2u);
    EXPECT_EQ(either.members()[0].reasons,
              std::vector<std::string>{"tag:metrics"});
    EXPECT_EQ(either.members()[1].reasons,
              std::vector<std::string>{"tag:alerts"});

    SelectionSet& negative = h.selections.freeze("current", "!deprecated");
    ASSERT_FALSE(negative.members().empty());
    for (const SelectionMember& member : negative.members())
        EXPECT_EQ(member.reasons,
                  std::vector<std::string>{"not(tag:deprecated)"});
}

TEST(SelectionManager, EnforcesUniqueIdsAndNamesWithBothClaimants) {
    Harness h;
    h.selections.create("set-1", "operators", SelectionMode::Frozen, "prod",
                        Provenance::Config);

    try {
        (void)h.selections.create("set-2", "operators", SelectionMode::Live,
                                  "metrics", Provenance::Code);
        FAIL() << "expected duplicate-name rejection";
    } catch (const SelectionError& error) {
        const std::string message = error.what();
        EXPECT_NE(message.find("selection.duplicate-name"), std::string::npos);
        EXPECT_NE(message.find("set-1"), std::string::npos);
        EXPECT_NE(message.find("set-2"), std::string::npos);
    }

    try {
        (void)h.selections.create("set-1", "reviewers", SelectionMode::Live,
                                  "metrics", Provenance::Code);
        FAIL() << "expected duplicate-id rejection";
    } catch (const SelectionError& error) {
        const std::string message = error.what();
        EXPECT_NE(message.find("selection.duplicate-id"), std::string::npos);
        EXPECT_NE(message.find("operators"), std::string::npos);
        EXPECT_NE(message.find("reviewers"), std::string::npos);
    }

    EXPECT_EQ(h.selections.size(), 1u);
    EXPECT_EQ(h.selections.find_by_id("set-1"),
              h.selections.find_by_name("operators"));
    EXPECT_TRUE(h.selections.remove_by_id("set-1"));
    EXPECT_FALSE(h.selections.remove_by_id("set-1"));
    EXPECT_EQ(h.selections.size(), 0u);
}

TEST(SelectionManager, ApplicationAdmitsExactlyOneSelectionRegistry) {
    VirtualClock clock;
    Application app{"fleet", clock};
    TagIndex index;
    {
        SelectionManager first{app, index, address_of};
        EXPECT_THROW((SelectionManager{app, index, address_of}),
                     SelectionError);
    }
    EXPECT_NO_THROW((SelectionManager{app, index, address_of}));
}

TEST(SelectionManager, RejectsInvalidQueriesAndResolverOutputWithoutInsertion) {
    Harness h;
    EXPECT_THROW(h.selections.freeze("bad", "table.*@prod"), SelectionError);
    EXPECT_THROW(h.selections.create("", "empty", SelectionMode::Frozen,
                                     "prod"),
                 SelectionError);
    EXPECT_THROW(h.selections.create("bad-name", std::string("\xFF", 1),
                                     SelectionMode::Frozen, "prod"),
                 SelectionError);
    EXPECT_EQ(h.selections.size(), 0u);

    VirtualClock other_clock;
    Application other_app{"other", other_clock};
    SelectionManager invalid_addresses{
        other_app, h.index,
        [](const avui::tags::TaggableNode&) { return std::string("not-avui"); }};
    EXPECT_THROW(invalid_addresses.freeze("bad-address", "prod"),
                 SelectionError);
    EXPECT_EQ(invalid_addresses.size(), 0u);

    VirtualClock wrong_clock;
    Application wrong_app{"fleet", wrong_clock};
    SelectionManager wrong_object{
        wrong_app, h.index, [](const avui::tags::TaggableNode& node) {
            return "avui://app/fleet/provider/" +
                   avui::encode_segment(node.id());
        }};
    EXPECT_THROW(wrong_object.freeze("wrong-object", "prod"),
                 SelectionError);

    VirtualClock cross_clock;
    Application cross_app{"fleet", cross_clock};
    SelectionManager cross_application{
        cross_app, h.index, [](const avui::tags::TaggableNode& node) {
            return "avui://app/other/view/main/widget/" +
                   avui::encode_segment(node.id());
        }};
    EXPECT_THROW(cross_application.freeze("cross-application", "prod"),
                 SelectionError);
}

TEST(SelectionManager, PercentEncodesSetIdentityExactlyOnce) {
    Harness h;
    SelectionSet& set = h.selections.freeze("wave/a", "metrics");
    EXPECT_EQ(set.address(), "avui://app/fleet/selection/wave%2Fa");
    EXPECT_EQ(avui::parse(set.address()).chain.back().second, "wave/a");
    EXPECT_EQ(h.selections.at_id("wave/a").name(), "wave/a");
    EXPECT_EQ(h.selections.at_name("wave/a").id(), "wave/a");
}

} // namespace

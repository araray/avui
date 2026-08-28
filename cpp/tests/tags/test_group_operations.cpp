// Group-operation conformance — file 08 §9.5, Table 9.8
// (AVUI-TAG-019 visibility/enablement foundation).

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/tags/group_operations.hpp>
#include <avui/tags/selection.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

namespace {

using avui::Application;
using avui::Enablement;
using avui::Queue;
using avui::VirtualClock;
using avui::Visibility;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::tags::GroupOperationError;
using avui::tags::GroupOperations;
using avui::tags::GroupResult;
using avui::tags::GroupTargetStatus;
using avui::tags::Provenance;
using avui::tags::SelectionAddressResolver;
using avui::tags::SelectionManager;
using avui::tags::SelectionSet;
using avui::tags::Tag;
using avui::tags::TagAssignment;
using avui::tags::TagIndex;

WidgetTree::Config tree_config(Queue& queue, TagIndex& index) {
    WidgetTree::Config config;
    config.queue = &queue;
    config.tag_index = &index;
    config.address_prefix = "avui://app/fleet/view/main/widget/";
    return config;
}

std::unique_ptr<Widget> make_widget(std::string id, bool production = false,
                                    bool focusable = false) {
    WidgetConfig config;
    config.id = std::move(id);
    config.focusable = focusable;
    if (production) {
        config.tags.push_back(
            TagAssignment{Tag::parse("prod"), Provenance::Code});
    }
    return std::make_unique<Widget>(std::move(config));
}

std::string widget_address(const avui::tags::TaggableNode& node) {
    return dynamic_cast<const Widget&>(node).address();
}

struct Harness {
    Queue queue;
    TagIndex index;
    WidgetTree tree{tree_config(queue, index)};
    VirtualClock clock;
    Application app{"fleet", clock};
    SelectionManager selections;
    GroupOperations groups{tree};
    Widget* first = nullptr;
    Widget* second = nullptr;

    explicit Harness(SelectionAddressResolver resolver = widget_address)
        : selections(app, index, std::move(resolver)) {
        auto root = make_widget("root");
        first = &root->add_child(make_widget("first", true));
        second = &root->add_child(make_widget("second", true));
        tree.mount_root(std::move(root));
    }
};

void expect_all_applied(const GroupResult& result, std::size_t count) {
    EXPECT_EQ(result.requested, count);
    EXPECT_EQ(result.applied, count);
    EXPECT_EQ(result.skipped, 0u);
    EXPECT_EQ(result.failed, 0u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), count);
    for (const auto& record : result.records) {
        EXPECT_EQ(record.status, GroupTargetStatus::Applied);
        EXPECT_EQ(record.code, "tag.group.applied");
        EXPECT_FALSE(record.message.empty());
    }
}

TEST(GroupOperations, FrozenDanglingTargetsAreSkippedAndFullyAccounted) {
    Harness harness;
    SelectionSet& set = harness.selections.freeze("production", "prod");
    ASSERT_EQ(set.members().size(), 2u);
    const std::string first_address = set.members()[0].address;
    const std::string second_address = set.members()[1].address;

    std::unique_ptr<Widget> detached = harness.tree.unmount("first");
    ASSERT_NE(detached, nullptr);
    GroupResult result = harness.groups.hide(set);

    EXPECT_EQ(result.requested, 2u);
    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.skipped, 1u);
    EXPECT_EQ(result.failed, 0u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 2u);
    EXPECT_EQ(result.records[0].address, first_address);
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Skipped);
    EXPECT_EQ(result.records[0].code, "tag.group.target_unmounted");
    EXPECT_EQ(result.records[1].address, second_address);
    EXPECT_EQ(result.records[1].status, GroupTargetStatus::Applied);
    EXPECT_EQ(detached->visibility(), Visibility::VISIBLE);
    EXPECT_EQ(harness.second->visibility(), Visibility::HIDDEN);

    const nlohmann::json json = result.to_json();
    EXPECT_EQ(json.size(), 5u);
    EXPECT_EQ(json.at("requested"), 2u);
    EXPECT_EQ(json.at("applied"), 1u);
    EXPECT_EQ(json.at("skipped"), 1u);
    EXPECT_EQ(json.at("failed"), 0u);
    ASSERT_EQ(json.at("records").size(), 2u);
    EXPECT_EQ(json.at("records")[0].size(), 4u);
    EXPECT_EQ(json.at("records")[0].at("status"), "skipped");
    EXPECT_EQ(json.at("records")[1].at("status"), "applied");
}

TEST(GroupOperations, QueryAliasesApplyInDocumentOrderAndAreTotal) {
    Harness harness;

    GroupResult collapsed = harness.groups.collapse("*@prod");
    expect_all_applied(collapsed, 2u);
    EXPECT_EQ(collapsed.records[0].address, harness.first->address());
    EXPECT_EQ(collapsed.records[1].address, harness.second->address());
    EXPECT_EQ(harness.first->visibility(), Visibility::COLLAPSED);
    EXPECT_EQ(harness.second->visibility(), Visibility::COLLAPSED);

    expect_all_applied(harness.groups.show("prod"), 2u);
    EXPECT_EQ(harness.first->visibility(), Visibility::VISIBLE);
    EXPECT_EQ(harness.second->visibility(), Visibility::VISIBLE);

    expect_all_applied(harness.groups.disable("prod"), 2u);
    EXPECT_EQ(harness.first->enablement(), Enablement::DISABLED);
    EXPECT_EQ(harness.second->enablement(), Enablement::DISABLED);

    // Resolution snapshots both state-filter matches before the first
    // mutation changes that same predicate.
    expect_all_applied(harness.groups.enable(":disabled"), 2u);
    EXPECT_EQ(harness.first->enablement(), Enablement::ENABLED);
    EXPECT_EQ(harness.second->enablement(), Enablement::ENABLED);
}

TEST(GroupOperations, StateSensitiveLiveSetRefreshesAtSameIndexGeneration) {
    Harness harness;
    harness.first->set_enablement(Enablement::DISABLED);
    harness.second->set_enablement(Enablement::DISABLED);
    SelectionSet& disabled = harness.selections.live("disabled", ":disabled");
    ASSERT_EQ(disabled.members().size(), 2u);
    const std::uint64_t generation = disabled.generation();

    expect_all_applied(harness.groups.enable(disabled), 2u);

    EXPECT_EQ(harness.index.generation(), generation);
    EXPECT_TRUE(disabled.members().empty());
    EXPECT_EQ(disabled.revision(), 1u);
}

TEST(GroupOperations, HidingFocusedTargetUsesDeterministicRelocation) {
    VirtualClock clock;
    Application app{"fleet", clock};
    avui::EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                               "fleet"};
    avui::focus::FocusManager focus{emitter};
    TagIndex index;
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &index;
    config.focus = &focus;
    config.address_prefix = "avui://app/fleet/view/main/widget/";
    WidgetTree tree{std::move(config)};
    SelectionManager selections{app, index, widget_address};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    Widget* first = &root->add_child(make_widget("first", false, true));
    Widget* second = &root->add_child(make_widget("second", false, true));
    Widget& mounted_root = tree.mount_root(std::move(root));
    avui::focus::ScopeConfig scope;
    scope.id = "main";
    scope.root = &mounted_root;
    focus.push_scope(scope);
    ASSERT_TRUE(focus.request_focus(*first, "test"));
    ASSERT_EQ(focus.focused(), first);
    SelectionSet& set = selections.freeze("focused", "#first");

    expect_all_applied(groups.hide(set), 1u);

    EXPECT_EQ(first->visibility(), Visibility::HIDDEN);
    EXPECT_EQ(focus.focused(), second);
}

TEST(GroupOperations, PerTargetAddressFailureDoesNotAbortLaterTargets) {
    SelectionAddressResolver one_bad_address =
        [](const avui::tags::TaggableNode& node) {
            if (node.id() == "first") {
                return std::string("avui://app/fleet/view/other/widget/first");
            }
            return dynamic_cast<const Widget&>(node).address();
        };
    Harness harness{std::move(one_bad_address)};
    SelectionSet& set = harness.selections.freeze("production", "prod");

    GroupResult result = harness.groups.disable(set);

    EXPECT_EQ(result.requested, 2u);
    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.skipped, 0u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 2u);
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Failed);
    EXPECT_EQ(result.records[0].code, "tag.group.address_mismatch");
    EXPECT_EQ(result.records[1].status, GroupTargetStatus::Applied);
    EXPECT_EQ(harness.first->enablement(), Enablement::ENABLED);
    EXPECT_EQ(harness.second->enablement(), Enablement::DISABLED);
}

TEST(GroupOperations, RequestValidationHappensBeforeAnyMutation) {
    Harness harness;
    SelectionSet& set = harness.selections.freeze("production", "prod");

    EXPECT_THROW(
        harness.groups.set_visibility(set, static_cast<Visibility>(0xFF)),
        GroupOperationError);
    EXPECT_THROW(
        harness.groups.set_enablement(set, static_cast<Enablement>(0xFF)),
        GroupOperationError);
    EXPECT_THROW(harness.groups.hide("event.key@prod"), GroupOperationError);

    EXPECT_EQ(harness.first->visibility(), Visibility::VISIBLE);
    EXPECT_EQ(harness.second->visibility(), Visibility::VISIBLE);
    EXPECT_EQ(harness.first->enablement(), Enablement::ENABLED);
    EXPECT_EQ(harness.second->enablement(), Enablement::ENABLED);
}

TEST(GroupOperations, QueryRequiresTheTreesTransactionalTagIndex) {
    Queue queue;
    WidgetTree::Config config;
    config.queue = &queue;
    WidgetTree tree{std::move(config)};
    GroupOperations groups{tree};

    EXPECT_THROW(groups.show("prod"), GroupOperationError);
}

} // namespace

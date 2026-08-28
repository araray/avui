// Group-operation conformance — file 08 §9.5, Table 9.8
// (AVUI-TAG-019 visibility/enablement foundation).

#include <cstdint>
#include <memory>
#include <stdexcept>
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
using avui::Property;
using avui::PropertyDeclaration;
using avui::PropertyError;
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

WidgetConfig property_widget_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    config.tags.push_back(TagAssignment{Tag::parse("batch"), Provenance::Code});
    return config;
}

class NumericPropertyWidget : public Widget {
public:
    NumericPropertyWidget(std::string id, std::int64_t maximum)
        : Widget(property_widget_config(std::move(id))),
          setting_(&properties(), "setting", [maximum] {
              PropertyDeclaration<std::int64_t> declaration;
              declaration.initial = 1;
              declaration.normalize = [maximum](std::int64_t value) {
                  if (value < 0 || value > maximum) {
                      throw PropertyError("setting outside [0, " +
                                          std::to_string(maximum) + "]");
                  }
                  return value;
              };
              return declaration;
          }()) {}

    Property<std::int64_t>& setting() { return setting_; }

private:
    Property<std::int64_t> setting_;
};

class StringPropertyWidget : public Widget {
public:
    explicit StringPropertyWidget(std::string id)
        : Widget(property_widget_config(std::move(id))),
          setting_(&properties(), "setting", [] {
              PropertyDeclaration<std::string> declaration;
              declaration.initial = "original";
              return declaration;
          }()) {}

    Property<std::string>& setting() { return setting_; }

private:
    Property<std::string> setting_;
};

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

TEST(GroupOperations, PropertySetValidatesHeterogeneousTargetsIndependently) {
    Queue queue;
    TagIndex index;
    WidgetTree tree{tree_config(queue, index)};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    auto text_owned = std::make_unique<StringPropertyWidget>("text");
    StringPropertyWidget* text = text_owned.get();
    root->add_child(std::move(text_owned));
    auto number_owned = std::make_unique<NumericPropertyWidget>("number", 100);
    NumericPropertyWidget* number = number_owned.get();
    root->add_child(std::move(number_owned));
    auto missing = make_widget("missing");
    missing->assign_tag("batch", Provenance::Code);
    root->add_child(std::move(missing));
    tree.mount_root(std::move(root));

    GroupResult result = groups.set_property("*@batch", "setting", 7);

    EXPECT_EQ(result.requested, 3u);
    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.skipped, 1u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 3u);
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Failed);
    EXPECT_EQ(result.records[0].code, "tag.group.property_invalid");
    EXPECT_EQ(result.records[1].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[2].status, GroupTargetStatus::Skipped);
    EXPECT_EQ(result.records[2].code, "tag.group.property_missing");
    EXPECT_EQ(text->setting().get(), "original");
    EXPECT_EQ(number->setting().get(), 7);
    EXPECT_FALSE(number->setting().config_eligible());
}

TEST(GroupOperations, PropertySetIsAtomicPerTargetAndContinuesAfterFaults) {
    Queue queue;
    TagIndex index;
    WidgetTree tree{tree_config(queue, index)};
    VirtualClock clock;
    Application app{"fleet", clock};
    SelectionManager selections{app, index, widget_address};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    auto bounded_owned = std::make_unique<NumericPropertyWidget>("bounded", 10);
    NumericPropertyWidget* bounded = bounded_owned.get();
    root->add_child(std::move(bounded_owned));
    auto open_owned = std::make_unique<NumericPropertyWidget>("open", 100);
    NumericPropertyWidget* open = open_owned.get();
    root->add_child(std::move(open_owned));
    tree.mount_root(std::move(root));
    SelectionSet& set = selections.freeze("batch", "batch");

    GroupResult validation = groups.set_property(set, "setting", 50);
    EXPECT_EQ(validation.applied, 1u);
    EXPECT_EQ(validation.failed, 1u);
    EXPECT_EQ(bounded->setting().get(), 1);
    EXPECT_EQ(open->setting().get(), 50);

    bool throw_now = true;
    bounded->setting().add_observer(
        [&throw_now](const std::int64_t&, const std::int64_t&) {
            if (throw_now) {
                throw std::runtime_error("observer fault");
            }
        });
    GroupResult observer_fault = groups.set_property(set, "setting", 8);
    EXPECT_EQ(observer_fault.applied, 1u);
    EXPECT_EQ(observer_fault.failed, 1u);
    EXPECT_EQ(observer_fault.records[0].code, "tag.group.target_error");
    EXPECT_EQ(observer_fault.records[1].status, GroupTargetStatus::Applied);
    EXPECT_EQ(bounded->setting().get(), 1);
    EXPECT_EQ(open->setting().get(), 8);

    GroupResult unchanged = groups.set_property("#open", "setting", 8);
    expect_all_applied(unchanged, 1u);
    EXPECT_NE(unchanged.records[0].message.find("already held"),
              std::string::npos);

    throw_now = false;
    EXPECT_TRUE(bounded->setting().set(3));
    EXPECT_EQ(bounded->setting().get(), 3);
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
    EXPECT_THROW(harness.groups.set_property(set, "", 1), GroupOperationError);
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

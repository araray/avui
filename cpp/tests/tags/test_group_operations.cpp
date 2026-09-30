// Group-operation conformance — file 08 §9.5, Table 9.8
// (AVUI-TAG-019…023 implemented local-authority rows).

#include <atomic>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <gtest/gtest.h>

#include <avui/commands/commands.hpp>
#include <avui/control/audit.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/models.hpp>
#include <avui/data/providers.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/persistence/export.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scope.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/group_operations.hpp>
#include <avui/tags/selection.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/table.hpp>

#include "../test_async.hpp"

namespace {

using avui::Application;
using avui::Availability;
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
using avui::commands::ArgField;
using avui::commands::ArgKind;
using avui::commands::CommandContext;
using avui::commands::CommandRegistry;
using avui::commands::CommandResult;
using avui::commands::HandlerTier;
using avui::data::BindingContext;
using avui::data::BindingDeclaration;
using avui::data::BindingEngine;
using avui::data::CallableProvider;
using avui::data::ModelRegistry;
using avui::data::PollResult;
using avui::data::ProviderConfig;
using avui::data::ProviderManager;
using avui::data::TimerProvider;
using avui::data::TransformRegistry;
using avui::data::WidgetBindingRegistry;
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

WidgetTree::Config focus_tree_config(Application& app, TagIndex& index,
                                     avui::focus::FocusManager& focus,
                                     std::vector<std::string>& diagnostics) {
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &index;
    config.focus = &focus;
    config.address_prefix = "avui://app/fleet/view/main/widget/";
    config.diagnostic_sink = [&diagnostics](std::string message) {
        diagnostics.push_back(std::move(message));
    };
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

std::unique_ptr<Widget> make_batch_widget(std::string id,
                                          bool focusable = false) {
    auto widget = make_widget(std::move(id), false, focusable);
    widget->assign_tag("batch", Provenance::Code);
    return widget;
}

std::string widget_address(const avui::tags::TaggableNode& node) {
    return dynamic_cast<const Widget&>(node).address();
}

bool has_assignment(const Widget& widget, std::string_view tag,
                    Provenance provenance) {
    const Tag parsed = Tag::parse(tag);
    for (const TagAssignment& assignment : widget.tag_assignments()) {
        if (assignment.tag == parsed && assignment.provenance == provenance) {
            return true;
        }
    }
    return false;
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

TEST(GroupOperations, FocusFirstEligibleUsesDocumentOrderAndFullEligibility) {
    VirtualClock clock;
    Application app{"fleet", clock};
    avui::EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                               "fleet"};
    avui::focus::FocusManager focus{emitter};
    TagIndex index;
    std::vector<std::string> diagnostics;
    WidgetTree tree{focus_tree_config(app, index, focus, diagnostics)};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    root->add_child(make_batch_widget("outside", true));
    auto scope_owned = make_widget("scope");
    Widget* scope = scope_owned.get();
    Widget* existing =
        &scope_owned->add_child(make_widget("existing", false, true));

    auto disabled = make_batch_widget("disabled", true);
    disabled->set_enablement(Enablement::DISABLED);
    scope_owned->add_child(std::move(disabled));

    auto hidden_parent = make_widget("hidden-parent");
    hidden_parent->set_visibility(Visibility::HIDDEN);
    hidden_parent->add_child(make_batch_widget("hidden", true));
    scope_owned->add_child(std::move(hidden_parent));

    auto unavailable = make_batch_widget("unavailable", true);
    unavailable->set_availability(Availability::UNAVAILABLE);
    scope_owned->add_child(std::move(unavailable));
    scope_owned->add_child(make_batch_widget("not-focusable"));

    auto first_owned = make_batch_widget("first-eligible", true);
    first_owned->set_tab_index(8);
    Widget* first = first_owned.get();
    scope_owned->add_child(std::move(first_owned));
    auto second_owned = make_batch_widget("second-eligible", true);
    second_owned->set_tab_index(1);
    scope_owned->add_child(std::move(second_owned));
    root->add_child(std::move(scope_owned));
    tree.mount_root(std::move(root));

    avui::focus::ScopeConfig active;
    active.id = "main";
    active.root = scope;
    focus.push_scope(active);
    ASSERT_TRUE(focus.request_focus(*existing, "test-baseline"));

    GroupResult result = groups.focus_first_eligible("*@batch");

    EXPECT_EQ(result.requested, 7u);
    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.skipped, 6u);
    EXPECT_EQ(result.failed, 0u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 7u);
    for (std::size_t i = 0; i < 5; ++i) {
        EXPECT_EQ(result.records[i].status, GroupTargetStatus::Skipped);
        EXPECT_EQ(result.records[i].code, "tag.group.focus_ineligible");
    }
    EXPECT_EQ(result.records[5].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[6].status, GroupTargetStatus::Skipped);
    EXPECT_EQ(result.records[6].code, "tag.group.focus_not_selected");
    EXPECT_EQ(focus.focused(), first);
    EXPECT_TRUE(diagnostics.empty());
}

TEST(GroupOperations, FocusFirstEligibleNoMatchKeepsFocusAndDiagnoses) {
    VirtualClock clock;
    Application app{"fleet", clock};
    avui::EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                               "fleet"};
    avui::focus::FocusManager focus{emitter};
    TagIndex index;
    std::vector<std::string> diagnostics;
    WidgetTree tree{focus_tree_config(app, index, focus, diagnostics)};
    SelectionManager selections{app, index, widget_address};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    Widget* existing = &root->add_child(make_widget("existing", false, true));
    auto disabled = make_batch_widget("disabled", true);
    disabled->set_enablement(Enablement::DISABLED);
    root->add_child(std::move(disabled));
    tree.mount_root(std::move(root));
    avui::focus::ScopeConfig active;
    active.id = "main";
    active.root = tree.find("root");
    focus.push_scope(active);
    ASSERT_EQ(focus.focused(), existing);
    SelectionSet& set = selections.freeze("batch", "batch");

    GroupResult result = groups.focus_first_eligible(set);

    EXPECT_EQ(result.requested, 1u);
    EXPECT_EQ(result.applied, 0u);
    EXPECT_EQ(result.skipped, 1u);
    EXPECT_EQ(result.failed, 0u);
    EXPECT_TRUE(result.fully_accounted());
    EXPECT_EQ(focus.focused(), existing);
    EXPECT_EQ(diagnostics,
              (std::vector<std::string>{"tag.group.no_eligible_focus"}));

    GroupResult empty = groups.focus_first_eligible("#absent");
    EXPECT_EQ(empty.requested, 0u);
    EXPECT_TRUE(empty.fully_accounted());
    ASSERT_EQ(diagnostics.size(), 2u);
    EXPECT_EQ(diagnostics.back(), "tag.group.no_eligible_focus");
}

TEST(GroupOperations, FocusFirstEligibleRequiresScopeAndHonorsVeto) {
    VirtualClock clock;
    Application app{"fleet", clock};
    avui::EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                               "fleet"};
    avui::focus::FocusManager focus{emitter};
    TagIndex index;
    std::vector<std::string> diagnostics;
    WidgetTree tree{focus_tree_config(app, index, focus, diagnostics)};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    Widget* existing = &root->add_child(make_widget("existing", false, true));
    root->add_child(make_batch_widget("first", true));
    root->add_child(make_batch_widget("second", true));
    Widget& mounted_root = tree.mount_root(std::move(root));

    EXPECT_THROW(groups.focus_first_eligible("batch"), GroupOperationError);

    avui::focus::ScopeConfig active;
    active.id = "main";
    active.root = &mounted_root;
    focus.push_scope(active);
    ASSERT_TRUE(focus.request_focus(*existing, "test-baseline"));
    focus.set_delivery([](const avui::Event& event, const avui::events::Node*) {
        return event.type != "focus.request";
    });

    GroupResult result = groups.focus_first_eligible("batch");

    EXPECT_EQ(result.requested, 2u);
    EXPECT_EQ(result.applied, 0u);
    EXPECT_EQ(result.skipped, 1u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_EQ(result.records[0].code, "tag.group.focus_rejected");
    EXPECT_EQ(result.records[1].code, "tag.group.focus_not_selected");
    EXPECT_EQ(focus.focused(), existing);
    EXPECT_TRUE(diagnostics.empty());
}

TEST(GroupOperations,
     StyleClassesAreNormalizedProvenancedIdempotentAndRestyled) {
    VirtualClock clock;
    Application app{"fleet", clock};
    TagIndex index;
    avui::style::Theme theme;
    theme.name = "group-style";
    theme.version = "1.0.0";
    theme.defaults.fg =
        avui::style::ColorRef{avui::Color::named(1), std::nullopt};
    avui::style::ClassRule attention;
    attention.class_name = "attention";
    attention.style.fg =
        avui::style::ColorRef{avui::Color::named(2), std::nullopt};
    theme.class_rules.push_back(std::move(attention));
    avui::tags::TypeRegistry types;
    types.register_type("Widget");
    avui::style::ThemeCompileResult compiled =
        avui::style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    avui::backend::CapabilityProfile capabilities;
    capabilities.color.level = avui::ColorLevel::TrueColor;
    capabilities.unicode.utf8 = true;
    avui::style::StyleEngine styles(std::move(*compiled.theme), capabilities);

    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &index;
    config.style_engine = &styles;
    config.address_prefix = "avui://app/fleet/view/main/widget/";
    WidgetTree tree{std::move(config)};
    SelectionManager selections{app, index, widget_address};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    auto first_owned = make_batch_widget("first");
    first_owned->assign_tag("attention", Provenance::Theme);
    Widget* first = first_owned.get();
    root->add_child(std::move(first_owned));
    auto second_owned = make_batch_widget("second");
    Widget* second = second_owned.get();
    root->add_child(std::move(second_owned));
    tree.mount_root(std::move(root));
    SelectionSet& set = selections.freeze("batch", "batch");

    EXPECT_EQ(styles.resolve(*first).fg, avui::Color::named(2));
    EXPECT_EQ(styles.resolve(*second).fg, avui::Color::named(1));
    const std::uint64_t generation_before = index.generation();
    const std::uint64_t invalidations_before =
        styles.stats().subtree_invalidations;

    expect_all_applied(groups.apply_style_class("*@batch", " Attention "), 2u);
    EXPECT_TRUE(has_assignment(*first, "attention", Provenance::Theme));
    EXPECT_TRUE(has_assignment(*first, "attention", Provenance::Code));
    EXPECT_TRUE(has_assignment(*second, "attention", Provenance::Code));
    EXPECT_EQ(index.generation(), generation_before + 2);
    EXPECT_GT(styles.stats().subtree_invalidations, invalidations_before);
    EXPECT_EQ(styles.resolve(*first).fg, avui::Color::named(2));
    EXPECT_EQ(styles.resolve(*second).fg, avui::Color::named(2));

    const std::uint64_t generation_after_apply = index.generation();
    const std::uint64_t invalidations_after_apply =
        styles.stats().subtree_invalidations;
    expect_all_applied(groups.apply_style_class(set, "attention"), 2u);
    EXPECT_EQ(index.generation(), generation_after_apply);
    EXPECT_EQ(styles.stats().subtree_invalidations, invalidations_after_apply);

    expect_all_applied(groups.remove_style_class("attention", "ATTENTION"), 2u);
    EXPECT_TRUE(has_assignment(*first, "attention", Provenance::Theme));
    EXPECT_FALSE(has_assignment(*first, "attention", Provenance::Code));
    EXPECT_FALSE(has_assignment(*second, "attention", Provenance::Code));
    EXPECT_EQ(index.generation(), generation_after_apply + 2);
    EXPECT_EQ(styles.resolve(*first).fg, avui::Color::named(2));
    EXPECT_EQ(styles.resolve(*second).fg, avui::Color::named(1));

    const std::uint64_t generation_after_remove = index.generation();
    const std::uint64_t invalidations_after_remove =
        styles.stats().subtree_invalidations;
    expect_all_applied(groups.remove_style_class(set, "attention"), 2u);
    EXPECT_EQ(index.generation(), generation_after_remove);
    EXPECT_EQ(styles.stats().subtree_invalidations, invalidations_after_remove);
}

TEST(GroupOperations, InvalidStyleClassRejectsTheWholeRequest) {
    Harness harness;
    SelectionSet& set = harness.selections.freeze("production", "prod");
    const std::uint64_t generation = harness.index.generation();

    EXPECT_THROW(harness.groups.apply_style_class(set, "sys:busy"),
                 avui::tags::TagError);
    EXPECT_THROW(harness.groups.remove_style_class("*@prod", "bad tag"),
                 avui::tags::TagError);

    EXPECT_EQ(harness.index.generation(), generation);
    EXPECT_FALSE(has_assignment(*harness.first, "sys:busy", Provenance::Code));
    EXPECT_FALSE(has_assignment(*harness.second, "sys:busy", Provenance::Code));
}

TEST(GroupOperations, CommandInvocationPassesContextAndIsolatesOutcomes) {
    VirtualClock clock;
    Application app{"fleet", clock};
    avui::EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                               "fleet"};
    CommandRegistry commands{emitter};
    ASSERT_TRUE(
        commands.register_command("group.run", "Run group action",
                                  {ArgField{"value", ArgKind::Integer, true}}));
    std::vector<CommandContext> received;
    int disabled_handler_calls = 0;
    commands.add_handler("group.run", HandlerTier::WidgetLocal, "first",
                         nullptr, [&received](const CommandContext& context) {
                             received.push_back(context);
                             return CommandResult::completed();
                         });
    commands.add_handler(
        "group.run", HandlerTier::WidgetLocal, "disabled",
        [](const CommandContext&) { return false; },
        [&disabled_handler_calls](const CommandContext&) {
            ++disabled_handler_calls;
            return CommandResult::completed();
        });
    commands.add_handler("group.run", HandlerTier::WidgetLocal, "fault",
                         nullptr, [](const CommandContext&) -> CommandResult {
                             throw std::runtime_error("command fault");
                         });
    commands.add_handler("group.run", HandlerTier::WidgetLocal, "later",
                         nullptr, [&received](const CommandContext& context) {
                             received.push_back(context);
                             return CommandResult::pending();
                         });

    TagIndex index;
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &index;
    config.commands = &commands;
    config.address_prefix = "avui://app/fleet/view/main/widget/";
    WidgetTree tree{std::move(config)};
    SelectionManager selections{app, index, widget_address};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    root->add_child(make_batch_widget("first"));
    root->add_child(make_batch_widget("disabled"));
    root->add_child(make_batch_widget("fault"));
    root->add_child(make_batch_widget("later"));
    tree.mount_root(std::move(root));
    SelectionSet& set = selections.freeze("batch", "batch");

    GroupResult result =
        groups.invoke_command(set, "group.run", {{"value", 7}});

    EXPECT_EQ(result.requested, 4u);
    EXPECT_EQ(result.applied, 2u);
    EXPECT_EQ(result.skipped, 1u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 4u);
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[1].code, "tag.group.command_disabled");
    EXPECT_EQ(result.records[2].code, "tag.group.command_failed");
    EXPECT_EQ(result.records[3].status, GroupTargetStatus::Applied);
    EXPECT_EQ(disabled_handler_calls, 0);
    EXPECT_EQ(commands.pending_count(), 1u);

    ASSERT_EQ(received.size(), 2u);
    const auto& members = set.members();
    ASSERT_EQ(members.size(), 4u);
    for (std::size_t index = 0; index < received.size(); ++index) {
        const CommandContext& context = received[index];
        ASSERT_TRUE(context.group_member.has_value());
        const std::size_t member_index = index == 0 ? 0 : 3;
        EXPECT_EQ(context.target->id(), members[member_index].widget);
        EXPECT_EQ(context.group_member->target_address,
                  members[member_index].address);
        EXPECT_EQ(context.group_member->member_rank,
                  members[member_index].rank);
        ASSERT_TRUE(context.group_member->selection_address.has_value());
        EXPECT_EQ(*context.group_member->selection_address, set.address());
        EXPECT_EQ(context.view_id, "main");
        EXPECT_EQ(context.args, nlohmann::json({{"value", 7}}));
    }

    GroupResult query_result =
        groups.invoke_command("#first", "group.run", {{"value", 8}});
    expect_all_applied(query_result, 1u);
    ASSERT_EQ(received.size(), 3u);
    ASSERT_TRUE(received.back().group_member.has_value());
    EXPECT_FALSE(received.back().group_member->selection_address.has_value());
    EXPECT_EQ(received.back().group_member->member_rank, members[0].rank);
}

TEST(GroupOperations, CommandInvocationPreflightsTheWholeRequest) {
    VirtualClock clock;
    Application app{"fleet", clock};
    avui::EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                               "fleet"};
    CommandRegistry commands{emitter};
    ASSERT_TRUE(
        commands.register_command("group.run", "Run group action",
                                  {ArgField{"value", ArgKind::Integer, true}}));
    int handler_calls = 0;
    commands.add_handler("group.run", HandlerTier::Application, "", nullptr,
                         [&handler_calls](const CommandContext&) {
                             ++handler_calls;
                             return CommandResult::completed();
                         });
    std::vector<avui::Event> events;
    commands.set_event_sink(
        [&events](const avui::Event& event) { events.push_back(event); });

    TagIndex index;
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &index;
    config.commands = &commands;
    WidgetTree tree{std::move(config)};
    GroupOperations groups{tree};
    auto root = make_batch_widget("root");
    tree.mount_root(std::move(root));

    EXPECT_THROW(
        groups.invoke_command("batch", "group.run", {{"value", "invalid"}}),
        GroupOperationError);
    EXPECT_THROW(groups.invoke_command("batch", "unknown.command", nullptr),
                 GroupOperationError);
    EXPECT_THROW(groups.invoke_command("batch", "", {{"value", 1}}),
                 GroupOperationError);
    EXPECT_EQ(handler_calls, 0);
    EXPECT_TRUE(events.empty());

    Harness without_commands;
    EXPECT_THROW(without_commands.groups.invoke_command("prod", "group.run",
                                                        {{"value", 1}}),
                 GroupOperationError);
}

TEST(GroupOperations, ProviderRefreshUsesBindingsLifecycleAndFailureIsolation) {
    VirtualClock clock;
    Application app{"fleet", clock};
    ProviderManager providers{app};
    ModelRegistry models{app};
    WidgetBindingRegistry binding_widgets;
    auto bindings = std::make_unique<BindingEngine>(
        app, BindingContext{&providers, &models, &binding_widgets},
        TransformRegistry::with_builtins());

    int good_polls = 0;
    int failed_polls = 0;
    ProviderConfig good_config;
    good_config.id = "good";
    good_config.run_on_start = false;
    good_config.initial_delay_ms = 60000;
    good_config.jitter = 0.0;
    providers.add(std::make_unique<CallableProvider>(
        std::move(good_config), [&good_polls] {
            return PollResult::good(++good_polls);
        }));
    ProviderConfig failed_config;
    failed_config.id = "fault";
    failed_config.run_on_start = false;
    failed_config.initial_delay_ms = 60000;
    failed_config.jitter = 0.0;
    providers.add(std::make_unique<CallableProvider>(
        std::move(failed_config), [&failed_polls] {
            ++failed_polls;
            return PollResult::failure("refresh fault");
        }));
    ProviderConfig push_config;
    push_config.id = "push";
    push_config.interval_ms = 1000;
    providers.add(std::make_unique<TimerProvider>(std::move(push_config)));

    TagIndex index;
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &index;
    config.bindings = bindings.get();
    config.providers = &providers;
    config.address_prefix = "avui://app/fleet/view/main/widget/";
    WidgetTree tree{std::move(config)};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    const auto add_target = [&root, &binding_widgets](const std::string& id) {
        auto owned = std::make_unique<NumericPropertyWidget>(id, 100);
        NumericPropertyWidget* target = owned.get();
        root->add_child(std::move(owned));
        binding_widgets.register_widget(id, target);
        binding_widgets.expose(
            id, "setting",
            avui::data::make_property_adapter(target->setting()));
        return target;
    };
    add_target("first");
    add_target("shared");
    add_target("failed");
    add_target("push");
    add_target("unbound");
    tree.mount_root(std::move(root));

    const auto bind = [&bindings](std::string id, std::string provider,
                                  std::string widget) {
        BindingDeclaration declaration;
        declaration.id = std::move(id);
        declaration.source = "provider:" + provider;
        declaration.target = "widget:" + widget + ".setting";
        bindings->add(std::move(declaration));
    };
    bind("good-first", "good", "first");
    bind("good-shared", "good", "shared");
    bind("fault-failed", "fault", "failed");
    bind("push-push", "push", "push");

    GroupResult result = groups.refresh_providers("batch");

    EXPECT_EQ(result.requested, 5u);
    EXPECT_EQ(result.applied, 3u);
    EXPECT_EQ(result.skipped, 1u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 5u);
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[1].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[2].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[3].code, "tag.group.provider_refresh_failed");
    EXPECT_EQ(result.records[4].code, "tag.group.provider_missing");
    ASSERT_TRUE(avui::test_support::wait_until(
        app, [&] { return good_polls == 1 && failed_polls == 1; }));
    EXPECT_EQ(good_polls, 1); // shared provider refreshed once per request
    EXPECT_EQ(failed_polls, 1);

    SelectionManager selections{app, index, widget_address};
    SelectionSet& frozen = selections.freeze("refresh", "batch");
    GroupResult selection_result = groups.refresh_providers(frozen);
    EXPECT_EQ(selection_result.requested, 5u);
    EXPECT_EQ(selection_result.applied, 3u);
    EXPECT_EQ(selection_result.skipped, 1u);
    EXPECT_EQ(selection_result.failed, 1u);
    EXPECT_TRUE(selection_result.fully_accounted());
    ASSERT_TRUE(avui::test_support::wait_until(
        app, [&] { return good_polls == 2 && failed_polls == 2; }));
    EXPECT_EQ(good_polls, 2);
    EXPECT_EQ(failed_polls, 2);

    bindings.reset(); // detach while the target widgets are still mounted
}

TEST(GroupOperations, ProviderRefreshRequiresRuntimeServices) {
    Harness harness;
    EXPECT_THROW(harness.groups.refresh_providers("prod"),
                 GroupOperationError);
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

// --- AVUI-TAG-022: externally initiated group command authority ---

using avui::tags::GroupAuthorityVerdict;
using avui::tags::GroupAuthorizationDecision;
using avui::tags::GroupCommandAuthority;
using avui::tags::GroupTargetRecord;
using avui::tags::ScopedGroupAuthority;
using avui::tags::kGrantCommandInvoke;
using avui::tags::kGrantProviderExec;
using avui::tags::kMaxGroupCommandTargets;
using avui::tags::required_group_grant;

std::function<std::uint64_t()> sequence_source(Application& app) {
    return [&app] { return app.next_sequence(); };
}

WidgetTree::Config
command_tree_config(Application& app, TagIndex& index,
                    avui::commands::CommandRegistry& commands) {
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &index;
    config.commands = &commands;
    config.address_prefix = "avui://app/fleet/view/main/widget/";
    return config;
}

struct CommandHarness {
    VirtualClock clock;
    Application app{"fleet", clock};
    avui::EventEmitter emitter{sequence_source(app), clock, "fleet"};
    avui::commands::CommandRegistry commands{emitter};
    TagIndex index;
    WidgetTree tree{command_tree_config(app, index, commands)};
    GroupOperations groups{tree};
    Widget* first = nullptr;
    Widget* second = nullptr;
    std::vector<avui::commands::CommandContext> received;
    std::uint64_t default_registration = 0;

    explicit CommandHarness(
        avui::commands::CommandExposure exposure =
            avui::commands::CommandExposure::local_only(),
        std::size_t extra_members = 0)
        : emitter(sequence_source(app), clock, "fleet"), commands{emitter},
          tree{command_tree_config(app, index, commands)}, groups{tree} {
        commands.register_command(
            "group.run", "Run group action",
            {ArgField{"value", ArgKind::Integer}}, exposure);
        default_registration = commands.add_handler(
            "group.run", HandlerTier::Application, "", nullptr,
            [this](const avui::commands::CommandContext& context) {
                received.push_back(context);
                return CommandResult::completed();
            });
        auto root = make_widget("root");
        first = &root->add_child(make_batch_widget("first"));
        second = &root->add_child(make_batch_widget("second"));
        for (std::size_t i = 0; i < extra_members; ++i) {
            root->add_child(make_batch_widget("w" + std::to_string(i)));
        }
        tree.mount_root(std::move(root));
    }

    void
    replace_handler(avui::commands::CommandHandler handler) {
        EXPECT_TRUE(commands.remove_handler(default_registration));
        commands.add_handler("group.run", HandlerTier::Application, "",
                             nullptr, std::move(handler));
    }
};

TEST(GroupOperations, ScopedAuthorityAllowsAndDeniesPerTargetInOrder) {
    CommandHarness harness{avui::commands::CommandExposure::safe()};
    ScopedGroupAuthority scoped{
        "agent-1", {{kGrantCommandInvoke, harness.first->address()}}};
    GroupCommandAuthority authority{scoped};

    GroupResult result = harness.groups.invoke_command(
        "*@batch", "group.run", {{"value", 1}}, authority);

    EXPECT_EQ(result.requested, 2u);
    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.skipped, 0u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 2u);
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[0].address, harness.first->address());
    EXPECT_EQ(result.records[1].status, GroupTargetStatus::Failed);
    EXPECT_EQ(result.records[1].code, "tag.group.capability_denied");
    EXPECT_EQ(result.records[1].address, harness.second->address());
    ASSERT_EQ(harness.received.size(), 1u);
    EXPECT_EQ(harness.received[0].target->id(), "first");
    ASSERT_TRUE(harness.received[0].group_member.has_value());
    EXPECT_EQ(harness.received[0].group_member->target_address,
              harness.first->address());
}

TEST(GroupOperations, LocalExposureRejectsExternalRequestBeforeExecution) {
    CommandHarness harness;
    ScopedGroupAuthority scoped{"agent-1", {{kGrantCommandInvoke, "*"}}};

    EXPECT_THROW(harness.groups.invoke_command("*@batch", "group.run",
                                               {{"value", 1}},
                                               GroupCommandAuthority{scoped}),
                 GroupOperationError);
    EXPECT_TRUE(harness.received.empty());
}

TEST(GroupOperations, DefaultAuthorityKeepsLocalApplicationBehavior) {
    CommandHarness harness;

    GroupResult result =
        harness.groups.invoke_command("*@batch", "group.run", {{"value", 1}});

    expect_all_applied(result, 2u);
    EXPECT_EQ(harness.received.size(), 2u);

    GroupResult local_authority_result = harness.groups.invoke_command(
        "*@batch", "group.run", {{"value", 2}}, GroupCommandAuthority{});
    expect_all_applied(local_authority_result, 2u);
    EXPECT_EQ(harness.received.size(), 4u);
}

TEST(GroupOperations, ProviderExposureDerivesTheProviderExecGrant) {
    CommandHarness harness{avui::commands::CommandExposure::provider("fleet-p")};
    EXPECT_EQ(required_group_grant(harness.commands, "group.run"),
              std::string{kGrantProviderExec});

    ScopedGroupAuthority invoke_only{"agent-1",
                                     {{kGrantCommandInvoke, "*"}}};
    GroupResult denied = harness.groups.invoke_command(
        "#first", "group.run", nlohmann::json::object(),
        GroupCommandAuthority{invoke_only});
    ASSERT_EQ(denied.records.size(), 1u);
    EXPECT_EQ(denied.records[0].code, "tag.group.capability_denied");
    EXPECT_TRUE(harness.received.empty());

    ScopedGroupAuthority provider_granted{"agent-2",
                                          {{kGrantProviderExec, "*"}}};
    GroupResult allowed = harness.groups.invoke_command(
        "#first", "group.run", nlohmann::json::object(),
        GroupCommandAuthority{provider_granted});
    expect_all_applied(allowed, 1u);
    EXPECT_EQ(harness.received.size(), 1u);
}

TEST(GroupOperations, ConsentRequiredTargetsAreRecordedAndNeverExecute) {
    CommandHarness harness{avui::commands::CommandExposure::safe()};
    ScopedGroupAuthority scoped{"agent-1",
                                {{kGrantCommandInvoke, "*"}},
                                {kGrantCommandInvoke}};

    GroupResult result = harness.groups.invoke_command(
        "*@batch", "group.run", {{"value", 3}}, GroupCommandAuthority{scoped});

    EXPECT_EQ(result.requested, 2u);
    EXPECT_EQ(result.applied, 0u);
    EXPECT_EQ(result.failed, 2u);
    EXPECT_TRUE(result.fully_accounted());
    for (const GroupTargetRecord& record : result.records) {
        EXPECT_EQ(record.code, "tag.group.consent_required");
        EXPECT_FALSE(record.message.empty());
    }
    EXPECT_TRUE(harness.received.empty());
}

TEST(GroupOperations, RevocationBetweenPlanAndMutationDeniesLaterTargets) {
    CommandHarness harness{avui::commands::CommandExposure::safe()};
    ScopedGroupAuthority scoped{"agent-1", {{kGrantCommandInvoke, "*"}}};
    const std::string first_address = harness.first->address();
    const std::string second_address = harness.second->address();

    harness.replace_handler([&scoped, &harness](const CommandContext&) {
        scoped.revoke_all();
        return CommandResult::completed();
    });

    GroupResult result = harness.groups.invoke_command(
        "*@batch", "group.run", {{"value", 4}}, GroupCommandAuthority{scoped});

    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[0].address, first_address);
    EXPECT_EQ(result.records[1].code, "tag.group.capability_denied");
    EXPECT_EQ(result.records[1].address, second_address);
    EXPECT_NE(result.records[1].message.find("revoked"), std::string::npos);
}

TEST(GroupOperations, MidBatchWideningNeverResurrectsADeniedPlan) {
    CommandHarness harness{avui::commands::CommandExposure::safe()};
    ScopedGroupAuthority scoped{
        "agent-1", {{kGrantCommandInvoke, harness.first->address()}}};
    const std::string second_address = harness.second->address();

    harness.replace_handler([&scoped](const CommandContext&) {
        scoped.grant(kGrantCommandInvoke, "*");
        return CommandResult::completed();
    });

    GroupResult result = harness.groups.invoke_command(
        "*@batch", "group.run", {{"value", 5}}, GroupCommandAuthority{scoped});

    EXPECT_EQ(result.applied, 1u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[1].code, "tag.group.capability_denied");
    EXPECT_EQ(result.records[1].address, second_address);
}

TEST(GroupOperations, BoundedGroupSizeRejectsTheRequestBeforeMutation) {
    {
        CommandHarness bounded{
            avui::commands::CommandExposure::safe(),
            kMaxGroupCommandTargets - 2};
        ScopedGroupAuthority scoped{"agent-1", {{kGrantCommandInvoke, "*"}}};

        GroupResult result = bounded.groups.invoke_command(
            "*@batch", "group.run", {{"value", 6}},
            GroupCommandAuthority{scoped});
        EXPECT_EQ(result.applied, kMaxGroupCommandTargets);
        EXPECT_TRUE(result.fully_accounted());
        EXPECT_EQ(bounded.received.size(), kMaxGroupCommandTargets);
    }

    CommandHarness over{avui::commands::CommandExposure::safe(),
                        kMaxGroupCommandTargets - 1};
    ScopedGroupAuthority scoped{"agent-1", {{kGrantCommandInvoke, "*"}}};

    EXPECT_THROW(over.groups.invoke_command("*@batch", "group.run",
                                            {{"value", 7}},
                                            GroupCommandAuthority{scoped}),
                 GroupOperationError);
    EXPECT_TRUE(over.received.empty());
}

TEST(GroupOperations, GrantQualifierScopesMembersByViewVisibility) {
    CommandHarness harness{avui::commands::CommandExposure::safe()};
    avui::Scope other_view(avui::ScopeKind::View, "other");
    auto other_root = make_widget("other-root");
    other_root->add_child(make_batch_widget("other-member"));
    harness.tree.mount_view_root(std::move(other_root), other_view,
                                 "avui://app/fleet/view/other/widget/",
                                 false);

    // The grant is scoped to the main view; members of other views are out
    // of scope for this session (file 10 §11.7.1 address patterns).
    ScopedGroupAuthority scoped{
        "agent-1", {{kGrantCommandInvoke, "avui://app/fleet/view/main/*"}}};

    GroupResult result = harness.groups.invoke_command(
        "*@batch", "group.run", {{"value", 8}}, GroupCommandAuthority{scoped});

    EXPECT_EQ(result.requested, 3u);
    EXPECT_EQ(result.applied, 2u);
    EXPECT_EQ(result.skipped, 0u);
    EXPECT_EQ(result.failed, 1u);
    EXPECT_TRUE(result.fully_accounted());
    ASSERT_EQ(result.records.size(), 3u);
    EXPECT_EQ(result.records[0].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[0].address,
              "avui://app/fleet/view/main/widget/first");
    EXPECT_EQ(result.records[1].status, GroupTargetStatus::Applied);
    EXPECT_EQ(result.records[1].address,
              "avui://app/fleet/view/main/widget/second");
    EXPECT_EQ(result.records[2].status, GroupTargetStatus::Failed);
    EXPECT_EQ(result.records[2].code, "tag.group.capability_denied");
    EXPECT_EQ(result.records[2].address,
              "avui://app/fleet/view/other/widget/other-member");
    ASSERT_EQ(harness.received.size(), 2u);
    EXPECT_EQ(harness.received[0].target->id(), "first");
    EXPECT_EQ(harness.received[1].target->id(), "second");
}

TEST(GroupOperations, ScopedAuthorityMatchingRevocationAndValidation) {
    EXPECT_THROW(ScopedGroupAuthority("internal", {{kGrantCommandInvoke, "*"}}),
                 GroupOperationError);
    EXPECT_THROW(ScopedGroupAuthority("agent-1", {{kGrantCommandInvoke, ""}}),
                 GroupOperationError);

    ScopedGroupAuthority scoped{
        "agent-1", {{kGrantCommandInvoke, "avui://app/fleet/*"}}};
    EXPECT_EQ(scoped
                  .authorize(kGrantCommandInvoke,
                             "avui://app/fleet/view/main/widget/first")
                  .verdict,
              GroupAuthorityVerdict::Granted);
    EXPECT_EQ(
        scoped.authorize(kGrantCommandInvoke, "avui://app/other/x").verdict,
        GroupAuthorityVerdict::Denied);
    EXPECT_EQ(scoped.authorize("fs.write", "avui://app/fleet/x").verdict,
              GroupAuthorityVerdict::Denied);

    EXPECT_FALSE(scoped.revoke("provider.exec"));
    EXPECT_TRUE(scoped.revoke(kGrantCommandInvoke));
    EXPECT_EQ(
        scoped.authorize(kGrantCommandInvoke, "avui://app/fleet/x").verdict,
        GroupAuthorityVerdict::Denied);
    EXPECT_TRUE(scoped.grant(kGrantCommandInvoke, "*"));
    EXPECT_EQ(scoped.authorize(kGrantCommandInvoke, "anywhere").verdict,
              GroupAuthorityVerdict::Granted);
    scoped.revoke_all();
    EXPECT_EQ(scoped.authorize(kGrantCommandInvoke, "anywhere").verdict,
              GroupAuthorityVerdict::Denied);
    EXPECT_FALSE(scoped.grant(kGrantCommandInvoke, "*"));

    ScopedGroupAuthority consented{"agent-2",
                                   {{kGrantCommandInvoke, "*"}},
                                   {kGrantCommandInvoke}};
    const GroupAuthorizationDecision decision =
        consented.authorize(kGrantCommandInvoke, "target");
    EXPECT_EQ(decision.verdict, GroupAuthorityVerdict::ConsentRequired);
    EXPECT_FALSE(decision.reason.empty());
}

} // namespace

// --- Table 9.8 export-models and snapshot-selected-state rows (AVUI-TAG-023) ---

using avui::EventEmitter;
using avui::PersistenceField;
using avui::Sensitivity;
using avui::widgets::Table;
using avui::control::AuditLog;
using avui::data::ColumnMeta;
using avui::data::MergePolicy;
using avui::persistence::ExportFormat;
using avui::persistence::ExportRequest;
using avui::persistence::ExportScope;
using avui::persistence::ExportService;
using avui::tags::GroupSnapshotResult;
using avui::tags::GroupTargetRecord;

namespace {

namespace control = avui::control;
namespace data = avui::data;
namespace persistence = avui::persistence;

namespace control = avui::control;
namespace data = avui::data;
namespace persistence = avui::persistence;

template <typename Predicate>
bool drain_until(Queue& queue, Predicate predicate) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::seconds(2);
    do {
        queue.drain();
        if (predicate()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    } while (deadline > std::chrono::steady_clock::now());
    queue.drain();
    return predicate();
}

WidgetConfig group_widget_config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

std::filesystem::path group_export_path(std::string_view name) {
    static std::atomic<std::uint64_t> sequence{0};
    return std::filesystem::temp_directory_path() /
           ("avui-group-export-" + std::string(name) + "-" +
            std::to_string(
                std::chrono::steady_clock::now().time_since_epoch().count()) +
            "-" + std::to_string(++sequence));
}

std::string group_read_file(const std::filesystem::path& path) {
    std::ifstream input(path, std::ios::binary);
    return {std::istreambuf_iterator<char>(input),
            std::istreambuf_iterator<char>()};
}

std::vector<data::ColumnMeta> group_export_columns() {
    return {{"id", "string", "fixed(4)", true, true},
            {"name", "string", "fixed(8)", true, true}};
}

std::unique_ptr<Table> make_export_table(std::string id, std::string tag,
                                         data::TableModel& model) {
    auto table = std::make_unique<Table>(group_widget_config(std::move(id)),
                                         model);
    table->assign_tag(tag, Provenance::Code);
    return table;
}

class SnapshotWidget : public Widget {
public:
    SnapshotWidget(std::string id, std::string tag)
        : Widget(property_widget_config(std::move(id))),
          cursor_(&properties(), "cursor", PropertyDeclaration<std::int64_t>{}),
          draft_(&properties(), "draft", PropertyDeclaration<std::string>{}),
          token_(&properties(), "token", PropertyDeclaration<std::string>{}) {
        assign_tag(tag, Provenance::Code);
    }

    Property<std::int64_t>& cursor() { return cursor_; }
    Property<std::string>& draft() { return draft_; }
    Property<std::string>& token() { return token_; }

private:
    Property<std::int64_t> cursor_;
    Property<std::string> draft_;
    Property<std::string> token_;
};

std::unique_ptr<data::TableModel> group_export_model(
    const std::vector<nlohmann::json>& records) {
    auto model = std::make_unique<data::TableModel>(
        "rows", "id", group_export_columns(), 16);
    const data::MergeOutcome outcome =
        model->apply_merge(records, data::MergePolicy::Replace);
    if (!outcome.ok()) {
        throw std::runtime_error("group export test model is invalid");
    }
    return model;
}

std::size_t group_audit_count(const control::AuditLog& audit) {
    std::size_t count = 0;
    for (const control::AuditRecord& record : audit.records()) {
        if (record.event == "data.export") {
            ++count;
        }
    }
    return count;
}

} // namespace

TEST(GroupOperations, ExportAdmitsMembersSharesTraceAndCompletes) {
    Queue queue;
    TagIndex index;
    persistence::ExportService exports;
    control::AuditLog audit;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{
        [&sequence] { return ++sequence; }, clock, "group-export-test"};
    CommandRegistry commands{emitter};
    WidgetTree::Config export_config;
    export_config.queue = &queue;
    export_config.tag_index = &index;
    export_config.commands = &commands;
    export_config.exports = &exports;
    export_config.operator_audit = &audit;
    export_config.address_prefix = "avui://app/fleet/view/main/widget/";
    // Models before the tree: reverse declaration order would free them
    // before the tree releases the mounted Tables (their destructors
    // unsubscribe from the models).
    const auto first_model = group_export_model(
        {{{"id", "a"}, {"name", "alpha"}}, {{"id", "b"}, {"name", "beta"}}});
    const auto second_model =
        group_export_model({{{"id", "c"}, {"name", "gamma"}}});
    WidgetTree tree{std::move(export_config)};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    auto first_owned = make_export_table("first", "export", *first_model);
    Table* first = first_owned.get();
    auto second_owned =
        make_export_table("second", "export", *second_model);
    Table* second = second_owned.get();
    root->add_child(std::move(first_owned));
    root->add_child(std::move(second_owned));
    tree.mount_root(std::move(root));
    queue.drain();

    const std::filesystem::path first_path = group_export_path("first");
    const std::filesystem::path second_path = group_export_path("second");
    persistence::ExportRequest request;
    request.format = persistence::ExportFormat::Json;
    request.destination = group_export_path("unused");
    request.scope = persistence::ExportScope::All;

    const std::map<std::string, std::filesystem::path> destinations{
        {"first", first_path}, {"second", second_path}};
    const GroupResult result = groups.export_models(
        "export", request, &destinations, "trace-group-1");

    EXPECT_EQ(result.requested, 2u);
    EXPECT_EQ(result.applied, 2u);
    EXPECT_EQ(result.skipped, 0u);
    EXPECT_EQ(result.failed, 0u);
    EXPECT_TRUE(result.fully_accounted());
    for (const GroupTargetRecord& record : result.records) {
        EXPECT_EQ(record.code, "tag.group.export_started");
    }
    ASSERT_TRUE(drain_until(queue, [&] { return group_audit_count(audit) == 2u; }));
    const auto audit_records = audit.records();
    std::set<std::string> traces;
    std::set<std::string> targets;
    for (const auto& record : audit_records) {
        if (record.event != "data.export") {
            continue;
        }
        traces.insert(record.trace_id);
        targets.insert(record.target.value_or(""));
        EXPECT_EQ(record.status, "succeeded");
    }
    EXPECT_EQ(traces, std::set<std::string>{"trace-group-1"});
    EXPECT_EQ(targets,
              (std::set<std::string>{first->address(), second->address()}));
    const nlohmann::json first_rows =
        nlohmann::json::parse(group_read_file(first_path));
    ASSERT_EQ(first_rows.size(), 2u);
    EXPECT_EQ(first_rows[0]["name"], "alpha");
    const nlohmann::json second_rows =
        nlohmann::json::parse(group_read_file(second_path));
    ASSERT_EQ(second_rows.size(), 1u);
    EXPECT_EQ(second_rows[0]["name"], "gamma");
    std::filesystem::remove(first_path);
    std::filesystem::remove(second_path);
}

TEST(GroupOperations, ExportWithoutForceNeverSilentlyOverwrites) {
    Queue queue;
    TagIndex index;
    persistence::ExportService exports;
    control::AuditLog audit;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{
        [&sequence] { return ++sequence; }, clock, "group-export-solo-test"};
    CommandRegistry commands{emitter};
    WidgetTree::Config export_config;
    export_config.queue = &queue;
    export_config.tag_index = &index;
    export_config.commands = &commands;
    export_config.exports = &exports;
    export_config.operator_audit = &audit;
    export_config.address_prefix = "avui://app/fleet/view/main/widget/";
    // Models before the tree: reverse declaration order would free them
    // before the tree releases the mounted Tables (their destructors
    // unsubscribe from the models).
    const auto model = group_export_model({{{"id", "a"}, {"name", "alpha"}}});
    WidgetTree tree{std::move(export_config)};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    root->add_child(make_export_table("solo", "solo", *model));
    tree.mount_root(std::move(root));
    queue.drain();

    const std::filesystem::path destination = group_export_path("single");
    persistence::ExportRequest request;
    request.format = persistence::ExportFormat::Json;
    request.destination = destination;
    request.scope = persistence::ExportScope::All;

    const GroupResult admitted = groups.export_models("solo", request);
    EXPECT_EQ(admitted.applied, 1u);
    ASSERT_TRUE(drain_until(queue, [&] { return group_audit_count(audit) == 1u; }));
    const std::string original = group_read_file(destination);

    const GroupResult refused = groups.export_models("solo", request);
    EXPECT_EQ(refused.applied, 1u);
    ASSERT_TRUE(drain_until(queue, [&] { return group_audit_count(audit) == 2u; }));
    EXPECT_EQ(audit.records().back().status, "failed");
    EXPECT_EQ(group_read_file(destination), original);

    persistence::ExportRequest forced = request;
    forced.force = true;
    const GroupResult overwritten = groups.export_models("solo", forced);
    EXPECT_EQ(overwritten.applied, 1u);
    ASSERT_TRUE(drain_until(queue, [&] { return group_audit_count(audit) == 3u; }));
    EXPECT_EQ(audit.records().back().status, "succeeded");
    EXPECT_EQ(group_read_file(destination), original);
    std::filesystem::remove(destination);
}

TEST(GroupOperations, ExportDestinationRulesAreRequestWide) {
    Queue queue;
    TagIndex index;
    persistence::ExportService exports;
    control::AuditLog audit;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{
        [&sequence] { return ++sequence; }, clock, "group-export-rules-test"};
    CommandRegistry commands{emitter};
    WidgetTree::Config export_config;
    export_config.queue = &queue;
    export_config.tag_index = &index;
    export_config.commands = &commands;
    export_config.exports = &exports;
    export_config.operator_audit = &audit;
    export_config.address_prefix = "avui://app/fleet/view/main/widget/";
    // Models before the tree: reverse declaration order would free them
    // before the tree releases the mounted Tables (their destructors
    // unsubscribe from the models).
    const auto model = group_export_model({{{"id", "a"}, {"name", "alpha"}}});
    const auto second_model =
        group_export_model({{{"id", "b"}, {"name", "beta"}}});
    WidgetTree tree{std::move(export_config)};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    auto plain_owned = make_widget("plain", true);
    root->add_child(make_export_table("first", "export", *model));
    root->add_child(make_export_table("second", "export", *second_model));
    root->add_child(std::move(plain_owned));
    tree.mount_root(std::move(root));
    queue.drain();

    persistence::ExportRequest request;
    request.format = persistence::ExportFormat::Json;
    request.destination = group_export_path("unused");
    request.scope = persistence::ExportScope::All;

    EXPECT_THROW(groups.export_models("export", request), GroupOperationError);
    const std::map<std::string, std::filesystem::path> partial{
        {"first", group_export_path("a")}};
    EXPECT_THROW(groups.export_models("export", request, &partial),
                 GroupOperationError);
    const std::map<std::string, std::filesystem::path> stranger{
        {"first", group_export_path("a")},
        {"second", group_export_path("b")},
        {"stranger", group_export_path("c")}};
    EXPECT_THROW(groups.export_models("export", request, &stranger),
                 GroupOperationError);
    const std::filesystem::path same = group_export_path("same");
    const std::map<std::string, std::filesystem::path> duplicate{
        {"first", same}, {"second", same}};
    EXPECT_THROW(groups.export_models("export", request, &duplicate),
                 GroupOperationError);
    EXPECT_EQ(group_audit_count(audit), 0u);

    const GroupResult unexportable = groups.export_models("prod", request);
    EXPECT_EQ(unexportable.requested, 1u);
    EXPECT_EQ(unexportable.applied, 0u);
    EXPECT_EQ(unexportable.skipped, 1u);
    EXPECT_EQ(unexportable.records[0].status, GroupTargetStatus::Skipped);
    EXPECT_EQ(unexportable.records[0].code, "tag.group.export_unavailable");
}

TEST(GroupOperations, ExportPreflightsRequestShape) {
    Queue queue;
    TagIndex index;
    persistence::ExportService exports;
    control::AuditLog audit;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{
        [&sequence] { return ++sequence; }, clock, "group-export-shape-test"};
    CommandRegistry commands{emitter};
    WidgetTree::Config export_config;
    export_config.queue = &queue;
    export_config.tag_index = &index;
    export_config.commands = &commands;
    export_config.exports = &exports;
    export_config.operator_audit = &audit;
    export_config.address_prefix = "avui://app/fleet/view/main/widget/";
    // Models before the tree: reverse declaration order would free them
    // before the tree releases the mounted Tables (their destructors
    // unsubscribe from the models).
    const auto model = group_export_model({{{"id", "a"}, {"name", "alpha"}}});
    WidgetTree tree{std::move(export_config)};
    GroupOperations groups{tree};

    auto root = make_widget("root");
    root->add_child(make_export_table("solo", "solo", *model));
    tree.mount_root(std::move(root));
    queue.drain();

    persistence::ExportRequest request;
    request.format = persistence::ExportFormat::Json;
    request.destination = group_export_path("unused");
    request.scope = persistence::ExportScope::All;
    request.presentation = "avui://app/fleet/view/main/widget/solo";
    EXPECT_THROW(groups.export_models("solo", request), GroupOperationError);

    request.presentation.reset();
    const std::string nul_trace("tr\0ace", 6);
    EXPECT_THROW(
        groups.export_models("solo", request, nullptr, nul_trace),
        GroupOperationError);
    const std::string long_trace(257, 'x');
    EXPECT_THROW(
        groups.export_models("solo", request, nullptr, long_trace),
        GroupOperationError);
    EXPECT_EQ(group_audit_count(audit), 0u);

    WidgetTree::Config registry_config;
    registry_config.queue = &queue;
    WidgetTree registry_less{std::move(registry_config)};
    GroupOperations registry_groups{registry_less};
    EXPECT_THROW(registry_groups.export_models("prod", request),
                 GroupOperationError);
}

TEST(GroupOperations, SnapshotCapturesOnlyDeclaredFieldsByStableId) {
    Queue queue;
    TagIndex index;
    WidgetTree tree{tree_config(queue, index)};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    auto first_owned = std::make_unique<SnapshotWidget>("first", "clean");
    SnapshotWidget* first = first_owned.get();
    auto second_owned = std::make_unique<SnapshotWidget>("second", "clean");
    SnapshotWidget* second = second_owned.get();
    root->add_child(std::move(first_owned));
    root->add_child(std::move(second_owned));
    tree.mount_root(std::move(root));
    queue.drain();
    first->declare_persistence_field(PersistenceField{
        "cursor", "integer", nlohmann::json(0), Sensitivity::Public, ""});
    second->declare_persistence_field(PersistenceField{
        "cursor", "integer", nlohmann::json(0), Sensitivity::Public, ""});
    ASSERT_TRUE(first->cursor().set(7));
    ASSERT_TRUE(second->cursor().set(9));

    const GroupSnapshotResult outcome =
        groups.snapshot_selected_state("clean");

    EXPECT_EQ(outcome.section.schema, "avui.widgets/v1");
    EXPECT_EQ(outcome.section.version, 1u);
    EXPECT_EQ(outcome.section.fields,
              (nlohmann::json{{"first", {{"cursor", 7}}},
                              {"second", {{"cursor", 9}}}}));
    EXPECT_EQ(outcome.accounting.requested, 2u);
    EXPECT_EQ(outcome.accounting.applied, 2u);
    EXPECT_EQ(outcome.accounting.skipped, 0u);
    EXPECT_EQ(outcome.accounting.failed, 0u);
    EXPECT_TRUE(outcome.accounting.fully_accounted());
    EXPECT_EQ(outcome.to_json()["section"]["schema"], "avui.widgets/v1");
}

TEST(GroupOperations, SnapshotSkipsMembersWithoutDeclarations) {
    Queue queue;
    TagIndex index;
    WidgetTree tree{tree_config(queue, index)};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    root->add_child(std::make_unique<SnapshotWidget>("bare", "bare"));
    tree.mount_root(std::move(root));
    queue.drain();

    const GroupSnapshotResult outcome = groups.snapshot_selected_state("bare");

    EXPECT_EQ(outcome.accounting.requested, 1u);
    EXPECT_EQ(outcome.accounting.applied, 0u);
    EXPECT_EQ(outcome.accounting.skipped, 1u);
    EXPECT_EQ(outcome.accounting.failed, 0u);
    EXPECT_EQ(outcome.accounting.records[0].code,
              "tag.group.snapshot_undeclared");
    EXPECT_TRUE(outcome.section.fields.empty());
}

TEST(GroupOperations, SnapshotIsolatesSecretValuesWithoutCapture) {
    Queue queue;
    TagIndex index;
    WidgetTree tree{tree_config(queue, index)};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    auto second_owned = std::make_unique<SnapshotWidget>("second", "mixed-op");
    SnapshotWidget* second = second_owned.get();
    auto third_owned = std::make_unique<SnapshotWidget>("third", "mixed-op");
    SnapshotWidget* third = third_owned.get();
    root->add_child(std::move(second_owned));
    root->add_child(std::move(third_owned));
    tree.mount_root(std::move(root));
    queue.drain();
    second->declare_persistence_field(PersistenceField{
        "cursor", "integer", nlohmann::json(0), Sensitivity::Public, ""});
    third->declare_persistence_field(PersistenceField{
        "token", "string", nlohmann::json(""), Sensitivity::Secret, ""});
    ASSERT_TRUE(second->cursor().set(4));
    ASSERT_TRUE(third->token().set("resolved-secret"));

    const GroupSnapshotResult outcome =
        groups.snapshot_selected_state("mixed-op");

    EXPECT_EQ(outcome.accounting.requested, 2u);
    EXPECT_EQ(outcome.accounting.applied, 1u);
    EXPECT_EQ(outcome.accounting.failed, 1u);
    EXPECT_EQ(outcome.accounting.records[0].code, "tag.group.applied");
    EXPECT_EQ(outcome.accounting.records[1].code, "tag.group.snapshot_secret");
    EXPECT_EQ(outcome.section.fields,
              (nlohmann::json{{"second", {{"cursor", 4}}}}));
    EXPECT_EQ(outcome.section.fields.dump().find("resolved-secret"),
              std::string::npos);
}

TEST(GroupOperations, SnapshotSensitiveValuesPassTheSuppliedRedactor) {
    Queue queue;
    TagIndex index;
    WidgetTree tree{tree_config(queue, index)};
    GroupOperations groups{tree};
    auto root = make_widget("root");
    auto first_owned = std::make_unique<SnapshotWidget>("first", "drafty");
    SnapshotWidget* first = first_owned.get();
    root->add_child(std::move(first_owned));
    tree.mount_root(std::move(root));
    queue.drain();
    first->declare_persistence_field(PersistenceField{
        "cursor", "integer", nlohmann::json(0), Sensitivity::Public, ""});
    first->declare_persistence_field(PersistenceField{
        "draft", "string", nlohmann::json(""), Sensitivity::Sensitive, ""});
    ASSERT_TRUE(first->cursor().set(3));
    ASSERT_TRUE(first->draft().set("password=hunter2"));

    const GroupSnapshotResult refused =
        groups.snapshot_selected_state("drafty");
    EXPECT_EQ(refused.accounting.records[0].code,
              "tag.group.snapshot_redactor");
    EXPECT_TRUE(refused.section.fields.empty());

    const GroupSnapshotResult kept = groups.snapshot_selected_state(
        "drafty",
        [](const persistence::CaptureContext&, const nlohmann::json&) {
            return persistence::RedactionResult::keep("[safe]");
        });
    EXPECT_EQ(kept.section.fields,
              (nlohmann::json{{"first", {{"cursor", 3}, {"draft", "[safe]"}}}}));

    const GroupSnapshotResult excluded = groups.snapshot_selected_state(
        "drafty",
        [](const persistence::CaptureContext&, const nlohmann::json&) {
            return persistence::RedactionResult::exclude();
        });
    EXPECT_EQ(excluded.section.fields,
              (nlohmann::json{{"first", {{"cursor", 3}}}}));
}

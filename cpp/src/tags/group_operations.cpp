// Uniform group-operation foundation — file 08 §9.5
// (AVUI-TAG-019…021 and the AVUI-TAG-023 style-class rows).

#include <avui/tags/group_operations.hpp>

#include <exception>
#include <utility>

#include <avui/core/address.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/tags/selection.hpp>
#include <avui/tags/tag.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::tags {

namespace {

std::string query_failure(const CompileResult& result) {
    for (const Diagnostic& diagnostic : result.diagnostics) {
        if (diagnostic.severity != DiagSeverity::Error)
            continue;
        const std::string position =
            diagnostic.position == kNoPosition
                ? std::string{}
                : " at " + std::to_string(diagnostic.position);
        return "tag.group.query: " + diagnostic.code + position + ": " +
               diagnostic.message;
    }
    return "tag.group.query: query compilation failed";
}

bool valid_visibility(Visibility value) noexcept {
    switch (value) {
    case Visibility::VISIBLE:
    case Visibility::HIDDEN:
    case Visibility::COLLAPSED:
        return true;
    }
    return false;
}

bool valid_enablement(Enablement value) noexcept {
    switch (value) {
    case Enablement::ENABLED:
    case Enablement::DISABLED:
        return true;
    }
    return false;
}

void append(GroupResult& result, GroupTargetRecord record) {
    switch (record.status) {
    case GroupTargetStatus::Applied:
        ++result.applied;
        break;
    case GroupTargetStatus::Skipped:
        ++result.skipped;
        break;
    case GroupTargetStatus::Failed:
        ++result.failed;
        break;
    }
    result.records.push_back(std::move(record));
}

} // namespace

const char* to_string(GroupTargetStatus status) noexcept {
    switch (status) {
    case GroupTargetStatus::Applied:
        return "applied";
    case GroupTargetStatus::Skipped:
        return "skipped";
    case GroupTargetStatus::Failed:
        return "failed";
    }
    return "failed";
}

nlohmann::json GroupTargetRecord::to_json() const {
    return nlohmann::json{{"address", address},
                          {"code", code},
                          {"message", message},
                          {"status", to_string(status)}};
}

nlohmann::json GroupResult::to_json() const {
    nlohmann::json serialized_records = nlohmann::json::array();
    for (const GroupTargetRecord& record : records)
        serialized_records.push_back(record.to_json());
    return nlohmann::json{{"applied", applied},
                          {"failed", failed},
                          {"records", std::move(serialized_records)},
                          {"requested", requested},
                          {"skipped", skipped}};
}

std::vector<GroupOperations::Target>
GroupOperations::resolve(SelectionSet& selection) const {
    const std::vector<SelectionMember>& members = selection.members();
    std::vector<Target> targets;
    targets.reserve(members.size());
    for (const SelectionMember& member : members)
        targets.push_back(Target{member.widget, member.address});
    return targets;
}

std::vector<GroupOperations::Target>
GroupOperations::resolve(std::string_view query) const {
    TagIndex* index = tree_->tag_index();
    if (index == nullptr) {
        throw GroupOperationError(
            "tag.group.index: WidgetTree has no tag index");
    }

    CompileResult compiled = compile_widget_targeting(query, &index->types());
    if (!compiled.ok())
        throw GroupOperationError(query_failure(compiled));

    const QueryResult matched = index->query(*compiled.matcher);
    std::vector<Target> targets;
    targets.reserve(matched.nodes.size());
    for (const TaggableNode* node : matched.nodes) {
        const std::string id(node->id());
        const Widget* widget = tree_->find(id);
        const std::string address =
            widget != nullptr ? widget->address()
                              : tree_->address_prefix() + encode_segment(id);
        targets.push_back(Target{id, address});
    }
    return targets;
}

GroupResult
GroupOperations::apply(const std::vector<Target>& targets,
                       std::string success_message,
                       const std::function<void(Widget&)>& operation) const {
    return apply_checked(
        targets, [&operation, &success_message](Widget& widget) {
            operation(widget);
            return TargetOutcome{GroupTargetStatus::Applied,
                                 "tag.group.applied", success_message};
        });
}

GroupResult GroupOperations::apply_checked(
    const std::vector<Target>& targets,
    const std::function<TargetOutcome(Widget&)>& operation) const {
    GroupResult result;
    result.requested = targets.size();
    result.records.reserve(targets.size());

    for (const Target& target : targets) {
        Widget* widget = tree_->find(target.id);
        if (widget == nullptr || widget->lifecycle() != Lifecycle::MOUNTED) {
            append(result,
                   GroupTargetRecord{target.address, GroupTargetStatus::Skipped,
                                     "tag.group.target_unmounted",
                                     "target is not MOUNTED; skipped"});
            continue;
        }
        if (widget->address() != target.address) {
            append(result,
                   GroupTargetRecord{
                       target.address, GroupTargetStatus::Failed,
                       "tag.group.address_mismatch",
                       "stable ID resolves to a different widget address"});
            continue;
        }

        try {
            TargetOutcome outcome = operation(*widget);
            append(result, GroupTargetRecord{target.address, outcome.status,
                                             std::move(outcome.code),
                                             std::move(outcome.message)});
        } catch (const std::exception& error) {
            append(result,
                   GroupTargetRecord{target.address, GroupTargetStatus::Failed,
                                     "tag.group.target_error",
                                     "target operation failed: " +
                                         std::string(error.what())});
        } catch (...) {
            append(result,
                   GroupTargetRecord{target.address, GroupTargetStatus::Failed,
                                     "tag.group.target_error",
                                     "target operation failed"});
        }
    }
    return result;
}

GroupResult GroupOperations::set_visibility(SelectionSet& selection,
                                            Visibility value) {
    if (!valid_visibility(value)) {
        throw GroupOperationError(
            "tag.group.invalid_visibility: value is outside the visibility "
            "dimension");
    }
    return apply(resolve(selection),
                 "visibility set to " + std::string(to_string(value)),
                 [value](Widget& widget) { widget.set_visibility(value); });
}

GroupResult GroupOperations::set_visibility(std::string_view query,
                                            Visibility value) {
    if (!valid_visibility(value)) {
        throw GroupOperationError(
            "tag.group.invalid_visibility: value is outside the visibility "
            "dimension");
    }
    return apply(resolve(query),
                 "visibility set to " + std::string(to_string(value)),
                 [value](Widget& widget) { widget.set_visibility(value); });
}

GroupResult GroupOperations::show(SelectionSet& selection) {
    return set_visibility(selection, Visibility::VISIBLE);
}

GroupResult GroupOperations::show(std::string_view query) {
    return set_visibility(query, Visibility::VISIBLE);
}

GroupResult GroupOperations::hide(SelectionSet& selection) {
    return set_visibility(selection, Visibility::HIDDEN);
}

GroupResult GroupOperations::hide(std::string_view query) {
    return set_visibility(query, Visibility::HIDDEN);
}

GroupResult GroupOperations::collapse(SelectionSet& selection) {
    return set_visibility(selection, Visibility::COLLAPSED);
}

GroupResult GroupOperations::collapse(std::string_view query) {
    return set_visibility(query, Visibility::COLLAPSED);
}

GroupResult GroupOperations::set_enablement(SelectionSet& selection,
                                            Enablement value) {
    if (!valid_enablement(value)) {
        throw GroupOperationError(
            "tag.group.invalid_enablement: value is outside the enablement "
            "dimension");
    }
    return apply(resolve(selection),
                 "enablement set to " + std::string(to_string(value)),
                 [value](Widget& widget) { widget.set_enablement(value); });
}

GroupResult GroupOperations::set_enablement(std::string_view query,
                                            Enablement value) {
    if (!valid_enablement(value)) {
        throw GroupOperationError(
            "tag.group.invalid_enablement: value is outside the enablement "
            "dimension");
    }
    return apply(resolve(query),
                 "enablement set to " + std::string(to_string(value)),
                 [value](Widget& widget) { widget.set_enablement(value); });
}

GroupResult GroupOperations::enable(SelectionSet& selection) {
    return set_enablement(selection, Enablement::ENABLED);
}

GroupResult GroupOperations::enable(std::string_view query) {
    return set_enablement(query, Enablement::ENABLED);
}

GroupResult GroupOperations::disable(SelectionSet& selection) {
    return set_enablement(selection, Enablement::DISABLED);
}

GroupResult GroupOperations::disable(std::string_view query) {
    return set_enablement(query, Enablement::DISABLED);
}

GroupResult GroupOperations::set_property(SelectionSet& selection,
                                          std::string property,
                                          nlohmann::json value) {
    if (property.empty()) {
        throw GroupOperationError(
            "tag.group.property_name: property name must be non-empty");
    }
    return set_property(resolve(selection), std::move(property),
                        std::move(value));
}

GroupResult GroupOperations::set_property(std::string_view query,
                                          std::string property,
                                          nlohmann::json value) {
    if (property.empty()) {
        throw GroupOperationError(
            "tag.group.property_name: property name must be non-empty");
    }
    return set_property(resolve(query), std::move(property), std::move(value));
}

GroupResult GroupOperations::set_property(std::vector<Target> targets,
                                          std::string property,
                                          nlohmann::json value) {
    if (property.empty()) {
        throw GroupOperationError(
            "tag.group.property_name: property name must be non-empty");
    }
    return apply_checked(
        targets,
        [property = std::move(property),
         value = std::move(value)](Widget& widget) -> TargetOutcome {
            PropertyBase* declared = widget.properties().find(property);
            if (declared == nullptr) {
                return TargetOutcome{
                    GroupTargetStatus::Skipped, "tag.group.property_missing",
                    "target does not declare property '" + property + "'"};
            }
            try {
                const PropertyAssignStatus assigned =
                    declared->assign_json(value);
                if (assigned == PropertyAssignStatus::Rejected) {
                    return TargetOutcome{
                        GroupTargetStatus::Failed,
                        "tag.group.property_rejected",
                        "property '" + property +
                            "' rejected observer notification"};
                }
                return TargetOutcome{
                    GroupTargetStatus::Applied, "tag.group.applied",
                    assigned == PropertyAssignStatus::Changed
                        ? "property '" + property + "' assigned"
                        : "property '" + property +
                              "' already held the requested value"};
            } catch (const PropertyError& error) {
                return TargetOutcome{GroupTargetStatus::Failed,
                                     "tag.group.property_invalid",
                                     error.what()};
            }
        });
}

GroupResult GroupOperations::focus_first_eligible(SelectionSet& selection) {
    return focus_first_eligible(resolve(selection));
}

GroupResult GroupOperations::focus_first_eligible(std::string_view query) {
    return focus_first_eligible(resolve(query));
}

GroupResult GroupOperations::focus_first_eligible(std::vector<Target> targets) {
    focus::FocusManager* manager = tree_->focus_manager();
    if (manager == nullptr || manager->active_scope() == nullptr ||
        manager->active_scope()->root == nullptr) {
        throw GroupOperationError(
            "tag.group.focus_scope: an active focus scope is required");
    }

    bool attempted = false;
    bool eligible_found = false;
    GroupResult result = apply_checked(targets, [manager, &attempted,
                                                 &eligible_found](
                                                    Widget& widget) {
        if (attempted) {
            return TargetOutcome{GroupTargetStatus::Skipped,
                                 "tag.group.focus_not_selected",
                                 "an earlier eligible target was selected"};
        }
        if (!manager->eligible(widget)) {
            return TargetOutcome{GroupTargetStatus::Skipped,
                                 "tag.group.focus_ineligible",
                                 "target is not focus eligible"};
        }

        eligible_found = true;
        attempted = true;
        if (!manager->request_focus(widget, "tag-group-focus-first-eligible")) {
            return TargetOutcome{GroupTargetStatus::Failed,
                                 "tag.group.focus_rejected",
                                 "the first eligible target rejected focus"};
        }
        return TargetOutcome{GroupTargetStatus::Applied, "tag.group.applied",
                             "focused the first eligible target"};
    });

    if (!eligible_found) {
        tree_->diagnose("tag.group.no_eligible_focus");
    }
    return result;
}

GroupResult GroupOperations::apply_style_class(SelectionSet& selection,
                                               std::string_view tag) {
    const Tag parsed = Tag::parse(tag, "group style class");
    validate_assignment(parsed, Provenance::Code);
    return set_style_class(resolve(selection), parsed, true);
}

GroupResult GroupOperations::apply_style_class(std::string_view query,
                                               std::string_view tag) {
    const Tag parsed = Tag::parse(tag, "group style class");
    validate_assignment(parsed, Provenance::Code);
    return set_style_class(resolve(query), parsed, true);
}

GroupResult GroupOperations::remove_style_class(SelectionSet& selection,
                                                std::string_view tag) {
    const Tag parsed = Tag::parse(tag, "group style class");
    validate_assignment(parsed, Provenance::Code);
    return set_style_class(resolve(selection), parsed, false);
}

GroupResult GroupOperations::remove_style_class(std::string_view query,
                                                std::string_view tag) {
    const Tag parsed = Tag::parse(tag, "group style class");
    validate_assignment(parsed, Provenance::Code);
    return set_style_class(resolve(query), parsed, false);
}

GroupResult GroupOperations::set_style_class(std::vector<Target> targets,
                                             const Tag& tag, bool present) {
    const std::string success_message = std::string("style class '") +
                                        tag.text() +
                                        (present ? "' applied" : "' removed");
    return apply(targets, success_message, [&tag, present](Widget& widget) {
        if (present) {
            widget.assign_tag(tag, Provenance::Code);
        } else {
            widget.unassign_tag(tag, Provenance::Code);
        }
    });
}

} // namespace avui::tags

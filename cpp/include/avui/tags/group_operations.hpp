// Uniform group-operation foundation — file 08 §9.5
// (AVUI-TAG-019…023 implemented local-authority rows).
//
// Every invocation snapshots stable widget IDs in document order before it
// mutates anything, validates and applies each target independently, and
// accounts for every target in a structured result. The implementation is
// local-application authority only; external capability policy belongs to the
// file-10 control-plane contract and is not implemented in this layer.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/state.hpp>

namespace avui {

class Widget;
class WidgetTree;

namespace tags {

class SelectionSet;
class Tag;

enum class GroupTargetStatus : std::uint8_t { Applied, Skipped, Failed };
const char* to_string(GroupTargetStatus status) noexcept;

struct GroupTargetRecord {
    std::string address;
    GroupTargetStatus status = GroupTargetStatus::Skipped;
    std::string code;
    std::string message;

    nlohmann::json to_json() const;
};

struct GroupResult {
    std::size_t requested = 0;
    std::size_t applied = 0;
    std::size_t skipped = 0;
    std::size_t failed = 0;
    std::vector<GroupTargetRecord> records;

    bool fully_accounted() const noexcept {
        return requested == applied + skipped + failed &&
               requested == records.size();
    }
    nlohmann::json to_json() const;
};

class GroupOperationError : public std::runtime_error {
public:
    explicit GroupOperationError(std::string message)
        : std::runtime_error(std::move(message)) {}
};

class GroupOperations {
public:
    explicit GroupOperations(WidgetTree& tree) : tree_(&tree) {}

    GroupResult set_visibility(SelectionSet& selection, Visibility value);
    GroupResult set_visibility(std::string_view query, Visibility value);
    GroupResult show(SelectionSet& selection);
    GroupResult show(std::string_view query);
    GroupResult hide(SelectionSet& selection);
    GroupResult hide(std::string_view query);
    GroupResult collapse(SelectionSet& selection);
    GroupResult collapse(std::string_view query);

    GroupResult set_enablement(SelectionSet& selection, Enablement value);
    GroupResult set_enablement(std::string_view query, Enablement value);
    GroupResult enable(SelectionSet& selection);
    GroupResult enable(std::string_view query);
    GroupResult disable(SelectionSet& selection);
    GroupResult disable(std::string_view query);

    GroupResult set_property(SelectionSet& selection, std::string property,
                             nlohmann::json value);
    GroupResult set_property(std::string_view query, std::string property,
                             nlohmann::json value);

    GroupResult focus_first_eligible(SelectionSet& selection);
    GroupResult focus_first_eligible(std::string_view query);

    GroupResult apply_style_class(SelectionSet& selection,
                                  std::string_view tag);
    GroupResult apply_style_class(std::string_view query, std::string_view tag);
    GroupResult remove_style_class(SelectionSet& selection,
                                   std::string_view tag);
    GroupResult remove_style_class(std::string_view query,
                                   std::string_view tag);

    GroupResult invoke_command(SelectionSet& selection, std::string command,
                               nlohmann::json args = nullptr);
    GroupResult invoke_command(std::string_view query, std::string command,
                               nlohmann::json args = nullptr);
    GroupResult refresh_providers(SelectionSet& selection);
    GroupResult refresh_providers(std::string_view query);

private:
    struct Target {
        std::string id;
        std::string address;
        std::uint32_t rank = 0;
        std::optional<std::string> selection_address;
    };

    struct TargetOutcome {
        GroupTargetStatus status;
        std::string code;
        std::string message;
    };

    std::vector<Target> resolve(SelectionSet& selection) const;
    std::vector<Target> resolve(std::string_view query) const;
    GroupResult apply(const std::vector<Target>& targets,
                      std::string success_message,
                      const std::function<void(Widget&)>& operation) const;
    GroupResult
    apply_checked(const std::vector<Target>& targets,
                  const std::function<TargetOutcome(Widget&, const Target&)>&
                      operation) const;
    GroupResult set_property(std::vector<Target> targets, std::string property,
                             nlohmann::json value);
    GroupResult focus_first_eligible(std::vector<Target> targets);
    GroupResult set_style_class(std::vector<Target> targets, const Tag& tag,
                                bool present);
    GroupResult invoke_command(std::vector<Target> targets, std::string command,
                               nlohmann::json args);
    GroupResult refresh_providers(std::vector<Target> targets);

    WidgetTree* tree_ = nullptr;
};

} // namespace tags
} // namespace avui

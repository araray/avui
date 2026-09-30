#include <avui/widgets/agent_graph.hpp>

#include <algorithm>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>

#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

std::string safe_text(std::string_view value, bool one_line = false) {
    std::string safe = text::sanitize(value);
    if (one_line) {
        std::replace(safe.begin(), safe.end(), '\n', ' ');
        std::replace(safe.begin(), safe.end(), '\r', ' ');
    }
    return safe;
}

bool valid_state(AgentTaskState state) noexcept {
    switch (state) {
    case AgentTaskState::Pending:
    case AgentTaskState::Running:
    case AgentTaskState::WaitingApproval:
    case AgentTaskState::Succeeded:
    case AgentTaskState::Failed:
    case AgentTaskState::Cancelled:
        return true;
    }
    return false;
}

bool valid_kind(AgentGraphNodeKind kind) noexcept {
    return kind == AgentGraphNodeKind::Agent ||
           kind == AgentGraphNodeKind::Task;
}

bool valid_provenance(tags::Provenance provenance) noexcept {
    switch (provenance) {
    case tags::Provenance::Config:
    case tags::Provenance::Code:
    case tags::Provenance::Theme:
    case tags::Provenance::Plugin:
        return true;
    }
    return false;
}

void saturating_increment(std::uint64_t& value) noexcept {
    if (value != std::numeric_limits<std::uint64_t>::max()) {
        ++value;
    }
}

bool unique_strings(const std::vector<std::string>& values) {
    std::set<std::string, std::less<>> seen;
    return std::all_of(values.begin(), values.end(),
                       [&seen](const std::string& value) {
                           return seen.insert(value).second;
                       });
}

bool same_node(const AgentGraphNode& left, const AgentGraphNode& right) {
    return left.task_id == right.task_id && left.label == right.label &&
           left.kind == right.kind && left.state == right.state &&
           left.delegated_by == right.delegated_by &&
           left.dependencies == right.dependencies &&
           left.log_link == right.log_link && left.origin == right.origin &&
           left.approval_id == right.approval_id &&
           left.detail == right.detail && left.tags == right.tags &&
           left.started_ms == right.started_ms &&
           left.finished_ms == right.finished_ms;
}

std::string join(const std::vector<std::string>& values,
                 std::string_view separator) {
    std::ostringstream out;
    for (std::size_t index = 0; index < values.size(); ++index) {
        if (index != 0) {
            out << separator;
        }
        out << values[index];
    }
    return out.str();
}

WidgetConfig tree_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "TreeView";
    config.style_role = "agent-graph-tree";
    config.focusable = false;
    return config;
}

WidgetConfig detail_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "TextView";
    config.style_role = "agent-graph-detail";
    config.focusable = false;
    return config;
}

// The composite owns all graph navigation. Suppressing TreeView's ordinary
// runtime handlers prevents Enter from toggling a branch when the profile
// contract requires it to move focus into the detail pane.
class GraphTreePane final : public TreeView {
  public:
    GraphTreePane(WidgetConfig config, data::TreeModel& model)
        : TreeView(std::move(config), model) {}
    void on_mount() override {}
    void on_unmount() override {}
};

class AgentTaskTarget final : public Widget {
  public:
    AgentTaskTarget(WidgetConfig config, const AgentGraphNode& node)
        : Widget(std::move(config)), task_id_(node.task_id) {
        set_visibility(Visibility::COLLAPSED);
        sync(node);
    }

    const std::string& task_id() const noexcept { return task_id_; }

    void sync(const AgentGraphNode& node) {
        std::vector<tags::TagAssignment> desired = node.tags;
        desired.push_back({tags::Tag::parse(
                               std::string("task-state:") +
                                   to_string(node.state),
                               "agent graph task state"),
                           tags::Provenance::Code});
        desired.push_back({tags::Tag::parse(
                               std::string("task-kind:") +
                                   to_string(node.kind),
                               "agent graph task kind"),
                           tags::Provenance::Code});
        std::sort(desired.begin(), desired.end(),
                  [](const auto& left, const auto& right) {
                      if (left.tag.text() != right.tag.text()) {
                          return left.tag.text() < right.tag.text();
                      }
                      return static_cast<int>(left.provenance) <
                             static_cast<int>(right.provenance);
                  });
        desired.erase(std::unique(desired.begin(), desired.end()),
                      desired.end());
        for (const auto& old : managed_) {
            if (std::find(desired.begin(), desired.end(), old) ==
                desired.end()) {
                unassign_tag(old.tag, old.provenance);
            }
        }
        for (const auto& selected : desired) {
            if (std::find(managed_.begin(), managed_.end(), selected) ==
                managed_.end()) {
                assign_tag(selected.tag, selected.provenance);
            }
        }
        managed_ = std::move(desired);
        state_ = node.state;
    }

    nlohmann::json inspect() const override {
        nlohmann::json out = Widget::inspect();
        out["logical_task_id"] = task_id_;
        out["task_state"] = to_string(state_);
        out["render_target"] = false;
        return out;
    }

    Size on_measure(layout::LayoutContext&, Size) override { return {0, 0}; }
    void on_arrange(layout::LayoutContext&, Rect) override {}

  private:
    std::string task_id_;
    AgentTaskState state_ = AgentTaskState::Pending;
    std::vector<tags::TagAssignment> managed_;
};

WidgetConfig target_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "AgentTaskTarget";
    config.style_role = "agent-task-target";
    config.focusable = false;
    return config;
}

bool is_terminal(AgentTaskState state) noexcept {
    return state == AgentTaskState::Succeeded ||
           state == AgentTaskState::Failed ||
           state == AgentTaskState::Cancelled;
}

std::string command_error(std::string_view action, std::string_view detail) {
    return "agent-graph." + std::string(action) + ": " +
           std::string(detail);
}

} // namespace

const char* to_string(AgentTaskState state) noexcept {
    switch (state) {
    case AgentTaskState::Pending:
        return "pending";
    case AgentTaskState::Running:
        return "running";
    case AgentTaskState::WaitingApproval:
        return "waiting-approval";
    case AgentTaskState::Succeeded:
        return "succeeded";
    case AgentTaskState::Failed:
        return "failed";
    case AgentTaskState::Cancelled:
        return "cancelled";
    }
    return "pending";
}

std::optional<AgentTaskState>
agent_task_state_from_string(std::string_view value) noexcept {
    if (value == "pending")
        return AgentTaskState::Pending;
    if (value == "running")
        return AgentTaskState::Running;
    if (value == "waiting-approval")
        return AgentTaskState::WaitingApproval;
    if (value == "succeeded")
        return AgentTaskState::Succeeded;
    if (value == "failed")
        return AgentTaskState::Failed;
    if (value == "cancelled")
        return AgentTaskState::Cancelled;
    return std::nullopt;
}

std::string_view agent_task_state_marker(AgentTaskState state) noexcept {
    switch (state) {
    case AgentTaskState::Pending:
        return "[ ]";
    case AgentTaskState::Running:
        return "[>]";
    case AgentTaskState::WaitingApproval:
        return "[?]";
    case AgentTaskState::Succeeded:
        return "[+]";
    case AgentTaskState::Failed:
        return "[!]";
    case AgentTaskState::Cancelled:
        return "[-]";
    }
    return "[ ]";
}

const char* to_string(AgentGraphNodeKind kind) noexcept {
    return kind == AgentGraphNodeKind::Agent ? "agent" : "task";
}

AgentGraphModel::AgentGraphModel(AgentGraphConfig config) : config_(config) {
    if (config_.max_nodes == 0 || config_.max_nodes > kMaxAgentGraphNodes) {
        throw std::invalid_argument(
            "agent-graph max_nodes must be in [1, 100000]");
    }
    if (config_.max_edges == 0 || config_.max_edges > kMaxAgentGraphEdges) {
        throw std::invalid_argument(
            "agent-graph max_edges must be in [1, 1000000]");
    }
    if (config_.max_node_bytes == 0 ||
        config_.max_node_bytes > kMaxAgentGraphNodeBytes) {
        throw std::invalid_argument(
            "agent-graph max_node_bytes must be in [1, 4194304]");
    }
    if (config_.max_total_bytes < config_.max_node_bytes ||
        config_.max_total_bytes > kMaxAgentGraphTotalBytes) {
        throw std::invalid_argument(
            "agent-graph max_total_bytes must contain one maximum node and "
            "not exceed 268435456");
    }
}

const AgentGraphNode*
AgentGraphModel::node(std::string_view task_id) const noexcept {
    if (task_id.size() > kMaxAgentGraphIdentityBytes) {
        return nullptr;
    }
    const auto found = index_.find(task_id);
    return found == index_.end() ? nullptr : &nodes_[found->second];
}

bool AgentGraphModel::normalize(AgentGraphNode& selected,
                                std::string& error) const {
    if (!valid_kind(selected.kind)) {
        error = "agent-graph node kind is invalid";
        return false;
    }
    if (!valid_state(selected.state)) {
        error = "agent-graph node state is invalid";
        return false;
    }
    if (selected.dependencies.size() > config_.max_edges) {
        error = "agent-graph node dependencies exceed max_edges";
        return false;
    }
    if (selected.tags.size() > kMaxAgentGraphTagsPerNode) {
        error = "agent-graph node tags exceed their declared ceiling";
        return false;
    }

    std::size_t input_bytes = 0;
    const auto include_input = [&input_bytes](std::size_t bytes) {
        if (bytes > kMaxAgentGraphNodeBytes - input_bytes) {
            return false;
        }
        input_bytes += bytes;
        return true;
    };
    const auto include_identity = [&include_input](std::string_view value) {
        return value.size() <= kMaxAgentGraphIdentityBytes &&
               include_input(value.size());
    };
    if (!include_identity(selected.task_id) ||
        !include_input(selected.label.size()) ||
        !include_input(selected.log_link.size()) ||
        !include_input(selected.origin.size()) ||
        !include_identity(selected.approval_id) ||
        !include_input(selected.detail.size())) {
        error = "agent-graph node input exceeds its declared byte bound";
        return false;
    }
    if (selected.delegated_by.has_value() &&
        !include_identity(*selected.delegated_by)) {
        error = "agent-graph delegation parent exceeds its identity bound";
        return false;
    }
    for (const std::string& dependency : selected.dependencies) {
        if (!include_identity(dependency)) {
            error = "agent-graph dependency ID exceeds its identity bound";
            return false;
        }
    }
    for (const auto& assignment : selected.tags) {
        if (!valid_provenance(assignment.provenance) ||
            !include_input(assignment.tag.text().size()) ||
            !include_input(1)) {
            error = "agent-graph node tag input exceeds its declared bound";
            return false;
        }
    }

    selected.task_id = safe_text(selected.task_id, true);
    if (selected.task_id.size() > kMaxAgentGraphIdentityBytes) {
        error = "agent-graph node task_id exceeds its identity bound";
        return false;
    }
    if (selected.task_id.empty()) {
        error = "agent-graph node task_id must be non-empty";
        return false;
    }
    selected.label = safe_text(selected.label, true);
    if (selected.label.empty()) {
        error = "agent-graph node label must be non-empty";
        return false;
    }
    selected.origin = safe_text(selected.origin, true);
    selected.log_link = safe_text(selected.log_link, true);
    selected.approval_id = safe_text(selected.approval_id, true);
    if (selected.approval_id.size() > kMaxAgentGraphIdentityBytes) {
        error = "agent-graph approval_id exceeds its identity bound";
        return false;
    }
    selected.detail = safe_text(selected.detail);
    if (selected.delegated_by.has_value()) {
        *selected.delegated_by = safe_text(*selected.delegated_by, true);
        if (selected.delegated_by->size() >
            kMaxAgentGraphIdentityBytes) {
            error = "agent-graph delegation parent exceeds its identity bound";
            return false;
        }
        if (selected.delegated_by->empty()) {
            selected.delegated_by.reset();
        }
    }
    for (std::string& dependency : selected.dependencies) {
        dependency = safe_text(dependency, true);
        if (dependency.size() > kMaxAgentGraphIdentityBytes) {
            error = "agent-graph dependency ID exceeds its identity bound";
            return false;
        }
        if (dependency.empty()) {
            error = "agent-graph dependency IDs must be non-empty";
            return false;
        }
    }
    if (!unique_strings(selected.dependencies)) {
        error = "agent-graph dependencies must be unique";
        return false;
    }
    std::sort(selected.tags.begin(), selected.tags.end(),
              [](const auto& left, const auto& right) {
                  if (left.tag.text() != right.tag.text()) {
                      return left.tag.text() < right.tag.text();
                  }
                  return static_cast<int>(left.provenance) <
                         static_cast<int>(right.provenance);
              });
    selected.tags.erase(
        std::unique(selected.tags.begin(), selected.tags.end()),
        selected.tags.end());
    try {
        for (const auto& assignment : selected.tags) {
            if (!valid_provenance(assignment.provenance)) {
                error = "agent-graph tag provenance is invalid";
                return false;
            }
            tags::validate_assignment(assignment.tag, assignment.provenance);
        }
    } catch (const std::exception& exception) {
        error = exception.what();
        return false;
    }
    if (selected.started_ms.has_value() && *selected.started_ms < 0) {
        error = "agent-graph started_ms must be non-negative";
        return false;
    }
    if (selected.finished_ms.has_value() &&
        (!selected.started_ms.has_value() ||
         *selected.finished_ms < *selected.started_ms)) {
        error = "agent-graph finished_ms must follow started_ms";
        return false;
    }
    if (node_bytes(selected) > config_.max_node_bytes) {
        error = "agent-graph node exceeds max_node_bytes";
        return false;
    }
    return true;
}

bool AgentGraphModel::dependency_reaches(std::string_view from,
                                         std::string_view target) const {
    std::vector<std::string> stack{std::string(from)};
    std::set<std::string, std::less<>> visited;
    while (!stack.empty()) {
        std::string current = std::move(stack.back());
        stack.pop_back();
        if (!visited.insert(current).second) {
            continue;
        }
        if (current == target) {
            return true;
        }
        const AgentGraphNode* selected = node(current);
        if (selected != nullptr) {
            stack.insert(stack.end(), selected->dependencies.begin(),
                         selected->dependencies.end());
        }
    }
    return false;
}

bool AgentGraphModel::validate_links(const AgentGraphNode& selected,
                                     bool replacing,
                                     std::string& error) const {
    if (selected.delegated_by.has_value()) {
        if (*selected.delegated_by == selected.task_id) {
            error = "agent-graph node cannot delegate itself";
            return false;
        }
        if (node(*selected.delegated_by) == nullptr) {
            error = "agent-graph delegation parent not found";
            return false;
        }
    }
    for (const std::string& dependency : selected.dependencies) {
        if (dependency == selected.task_id) {
            error = "agent-graph node cannot depend on itself";
            return false;
        }
        if (node(dependency) == nullptr) {
            error = "agent-graph dependency not found: " + dependency;
            return false;
        }
        if (replacing && dependency_reaches(dependency, selected.task_id)) {
            error = "agent-graph dependency update would create a cycle";
            return false;
        }
    }
    return true;
}

bool AgentGraphModel::legal_transition(AgentTaskState from,
                                       AgentTaskState to) const noexcept {
    if (from == to)
        return true;
    if (from == AgentTaskState::Succeeded)
        return false;
    if (from == AgentTaskState::Failed || from == AgentTaskState::Cancelled) {
        return to == AgentTaskState::Pending ||
               to == AgentTaskState::Running;
    }
    return true;
}

std::size_t AgentGraphModel::node_bytes(const AgentGraphNode& selected) const {
    std::size_t total = selected.task_id.size() + selected.label.size() +
                        selected.log_link.size() + selected.origin.size() +
                        selected.approval_id.size() + selected.detail.size();
    if (selected.delegated_by.has_value())
        total += selected.delegated_by->size();
    for (const auto& dependency : selected.dependencies)
        total += dependency.size();
    for (const auto& assignment : selected.tags)
        total += assignment.tag.text().size() + 1;
    return total;
}

nlohmann::json
AgentGraphModel::tree_value(const AgentGraphNode& selected) const {
    std::string label = std::string(agent_task_state_marker(selected.state)) +
                        " " + to_string(selected.state) + " · " +
                        selected.label;
    if (!selected.dependencies.empty()) {
        label += "  ← " + join(selected.dependencies, ", ");
    }
    nlohmann::json tags = nlohmann::json::array();
    for (const auto& assignment : selected.tags)
        tags.push_back(assignment.tag.text());
    return {{"id", selected.task_id},
            {"label", label},
            {"state", to_string(selected.state)},
            {"kind", to_string(selected.kind)},
            {"dependencies", selected.dependencies},
            {"origin", selected.origin},
            {"log_link", selected.log_link},
            {"tags", std::move(tags)}};
}

void AgentGraphModel::rebuild_index() {
    index_.clear();
    dependency_edges_ = 0;
    delegation_edges_ = 0;
    retained_bytes_ = 0;
    for (std::size_t offset = 0; offset < nodes_.size(); ++offset) {
        index_.emplace(nodes_[offset].task_id, offset);
        dependency_edges_ += nodes_[offset].dependencies.size();
        delegation_edges_ += nodes_[offset].delegated_by.has_value() ? 1 : 0;
        retained_bytes_ += node_bytes(nodes_[offset]);
    }
}

void AgentGraphModel::changed() {
    rebuild_index();
    if (revision_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent graph revision exhausted");
    }
    ++revision_;
    const auto snapshot = observers_;
    for (const auto& [id, observer] : snapshot) {
        (void)id;
        observer();
    }
}

bool AgentGraphModel::add_node(AgentGraphNode selected, std::string& error) {
    if (nodes_.size() >= config_.max_nodes) {
        saturating_increment(rejected_nodes_);
        error = "agent-graph node bound reached";
        return false;
    }
    if (!normalize(selected, error)) {
        saturating_increment(rejected_nodes_);
        return false;
    }
    if (node(selected.task_id) != nullptr) {
        saturating_increment(rejected_nodes_);
        error = "agent-graph duplicate task_id";
        return false;
    }
    if (!validate_links(selected, false, error)) {
        saturating_increment(rejected_edges_);
        return false;
    }
    const std::size_t edges = dependency_edges_ + delegation_edges_ +
                              selected.dependencies.size() +
                              (selected.delegated_by.has_value() ? 1 : 0);
    if (edges > config_.max_edges) {
        saturating_increment(rejected_edges_);
        error = "agent-graph edge bound reached";
        return false;
    }
    if (retained_bytes_ + node_bytes(selected) > config_.max_total_bytes) {
        saturating_increment(rejected_nodes_);
        error = "agent-graph total byte bound reached";
        return false;
    }
    if (revision_ == std::numeric_limits<std::uint64_t>::max()) {
        error = "agent-graph revision exhausted";
        return false;
    }
    std::string tree_error;
    const nlohmann::json parent = selected.delegated_by.has_value()
                                      ? nlohmann::json(*selected.delegated_by)
                                      : nlohmann::json(nullptr);
    if (!tree_model_.add_node(tree_value(selected), parent, tree_error)) {
        saturating_increment(rejected_nodes_);
        error = tree_error;
        return false;
    }
    nodes_.push_back(std::move(selected));
    changed();
    return true;
}

bool AgentGraphModel::replace_node(AgentGraphNode selected,
                                   std::string& error) {
    if (!normalize(selected, error)) {
        saturating_increment(rejected_nodes_);
        return false;
    }
    const auto found = index_.find(selected.task_id);
    if (found == index_.end()) {
        saturating_increment(rejected_nodes_);
        error = "agent-graph task_id not found";
        return false;
    }
    const AgentGraphNode& old = nodes_[found->second];
    if (!legal_transition(old.state, selected.state)) {
        error = "agent-graph illegal terminal state transition";
        return false;
    }
    if (same_node(old, selected)) {
        return false;
    }
    if (!validate_links(selected, true, error)) {
        saturating_increment(rejected_edges_);
        return false;
    }
    const std::size_t old_edges = old.dependencies.size() +
                                  (old.delegated_by.has_value() ? 1 : 0);
    const std::size_t new_edges = selected.dependencies.size() +
                                  (selected.delegated_by.has_value() ? 1 : 0);
    if (dependency_edges_ + delegation_edges_ - old_edges + new_edges >
        config_.max_edges) {
        saturating_increment(rejected_edges_);
        error = "agent-graph edge bound reached";
        return false;
    }
    if (retained_bytes_ - node_bytes(old) + node_bytes(selected) >
        config_.max_total_bytes) {
        saturating_increment(rejected_nodes_);
        error = "agent-graph total byte bound reached";
        return false;
    }
    if (revision_ == std::numeric_limits<std::uint64_t>::max()) {
        error = "agent-graph revision exhausted";
        return false;
    }
    std::string tree_error;
    const nlohmann::json old_parent = old.delegated_by.has_value()
                                          ? nlohmann::json(*old.delegated_by)
                                          : nlohmann::json(nullptr);
    const nlohmann::json new_parent = selected.delegated_by.has_value()
                                          ? nlohmann::json(*selected.delegated_by)
                                          : nlohmann::json(nullptr);
    if (old_parent != new_parent &&
        !tree_model_.move_node(selected.task_id, new_parent, tree_error)) {
        error = tree_error;
        return false;
    }
    if (!tree_model_.update_node(selected.task_id, tree_value(selected),
                                 tree_error)) {
        error = tree_error;
        return false;
    }
    nodes_[found->second] = std::move(selected);
    changed();
    return true;
}

bool AgentGraphModel::set_state(std::string_view task_id,
                                AgentTaskState state,
                                std::int64_t monotonic_ms,
                                std::string& error) {
    if (!valid_state(state)) {
        error = "agent-graph state is invalid";
        return false;
    }
    const AgentGraphNode* current = node(task_id);
    if (current == nullptr) {
        error = "agent-graph task_id not found";
        return false;
    }
    if (monotonic_ms < 0) {
        error = "agent-graph monotonic time must be non-negative";
        return false;
    }
    AgentGraphNode updated = *current;
    if (!legal_transition(updated.state, state)) {
        error = "agent-graph illegal terminal state transition";
        return false;
    }
    updated.state = state;
    if (state == AgentTaskState::Pending) {
        updated.started_ms.reset();
        updated.finished_ms.reset();
    } else if (state == AgentTaskState::Running) {
        if (!updated.started_ms.has_value() || is_terminal(current->state))
            updated.started_ms = monotonic_ms;
        updated.finished_ms.reset();
    } else if (is_terminal(state)) {
        if (!updated.started_ms.has_value())
            updated.started_ms = monotonic_ms;
        updated.finished_ms = monotonic_ms;
    }
    return replace_node(std::move(updated), error);
}

std::size_t AgentGraphModel::remove_node(std::string_view task_id) {
    const AgentGraphNode* root = node(task_id);
    if (root == nullptr)
        return 0;
    if (revision_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent graph revision exhausted");
    }
    std::set<std::string, std::less<>> doomed;
    std::vector<std::string> stack{std::string(task_id)};
    while (!stack.empty()) {
        std::string current = std::move(stack.back());
        stack.pop_back();
        if (!doomed.insert(current).second)
            continue;
        for (const auto& child : tree_model_.children_of(current)) {
            if (child.is_string()) {
                stack.push_back(child.get<std::string>());
            }
        }
    }
    tree_model_.remove_node(std::string(task_id));
    nodes_.erase(std::remove_if(nodes_.begin(), nodes_.end(),
                                [&doomed](AgentGraphNode& selected) {
                                    if (doomed.count(selected.task_id) != 0)
                                        return true;
                                    selected.dependencies.erase(
                                        std::remove_if(
                                            selected.dependencies.begin(),
                                            selected.dependencies.end(),
                                            [&doomed](const std::string& dep) {
                                                return doomed.count(dep) != 0;
                                            }),
                                        selected.dependencies.end());
                                    return false;
                                }),
                 nodes_.end());
    // Surviving labels may have lost dependency-edge annotations.
    std::string ignored;
    for (const auto& selected : nodes_)
        tree_model_.update_node(selected.task_id, tree_value(selected), ignored);
    changed();
    return doomed.size();
}

void AgentGraphModel::clear() {
    if (nodes_.empty())
        return;
    if (revision_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent graph revision exhausted");
    }
    const auto roots = tree_model_.roots();
    for (const auto& root : roots)
        tree_model_.remove_node(root);
    nodes_.clear();
    changed();
}

std::int64_t AgentGraphModel::duration_ms(const AgentGraphNode& selected,
                                          std::int64_t now_ms) const noexcept {
    if (!selected.started_ms.has_value())
        return 0;
    const std::int64_t end = selected.finished_ms.value_or(now_ms);
    return end <= *selected.started_ms ? 0 : end - *selected.started_ms;
}

std::uint64_t AgentGraphModel::add_observer(Observer observer) {
    if (!observer) {
        throw std::invalid_argument("agent graph observer must be callable");
    }
    if (observers_.size() >= kMaxAgentGraphObservers) {
        throw std::overflow_error("agent graph observer capacity exhausted");
    }
    if (next_observer_id_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent graph observer ID exhausted");
    }
    const std::uint64_t id = next_observer_id_++;
    observers_.emplace_back(id, std::move(observer));
    return id;
}

bool AgentGraphModel::remove_observer(std::uint64_t id) {
    const auto found = std::find_if(observers_.begin(), observers_.end(),
                                    [id](const auto& item) {
                                        return item.first == id;
                                    });
    if (found == observers_.end())
        return false;
    observers_.erase(found);
    return true;
}

nlohmann::json AgentGraphModel::inspect() const {
    nlohmann::json states = {{"pending", 0},
                             {"running", 0},
                             {"waiting-approval", 0},
                             {"succeeded", 0},
                             {"failed", 0},
                             {"cancelled", 0}};
    nlohmann::json nodes = nlohmann::json::array();
    for (const auto& selected : nodes_) {
        states[to_string(selected.state)] =
            states[to_string(selected.state)].get<std::size_t>() + 1;
        nlohmann::json tags = nlohmann::json::array();
        for (const auto& assignment : selected.tags) {
            tags.push_back({{"tag", assignment.tag.text()},
                            {"provenance",
                             tags::to_string(assignment.provenance)}});
        }
        nodes.push_back({
            {"task_id", selected.task_id},
            {"label", selected.label},
            {"kind", to_string(selected.kind)},
            {"state", to_string(selected.state)},
            {"delegated_by",
             selected.delegated_by.has_value()
                 ? nlohmann::json(*selected.delegated_by)
                 : nlohmann::json(nullptr)},
            {"dependencies", selected.dependencies},
            {"log_link", selected.log_link},
            {"origin", selected.origin},
            {"approval_id", selected.approval_id},
            {"tags", std::move(tags)},
        });
    }
    return {{"node_count", nodes_.size()},
            {"dependency_edges", dependency_edges_},
            {"delegation_edges", delegation_edges_},
            {"retained_bytes", retained_bytes_},
            {"revision", revision_},
            {"rejected_nodes", rejected_nodes_},
            {"rejected_edges", rejected_edges_},
            {"observer_count", observers_.size()},
            {"states", std::move(states)},
            {"nodes", std::move(nodes)},
            {"bounds",
             {{"max_nodes", config_.max_nodes},
              {"max_edges", config_.max_edges},
              {"max_node_bytes", config_.max_node_bytes},
              {"max_total_bytes", config_.max_total_bytes},
              {"max_identity_bytes", kMaxAgentGraphIdentityBytes},
              {"max_tags_per_node", kMaxAgentGraphTagsPerNode},
              {"max_observers", kMaxAgentGraphObservers},
              {"detail_max_lines", kAgentGraphDetailMaxLines},
              {"detail_min_line_bytes", kAgentGraphDetailMinLineBytes}}}};
}

WidgetConfig AgentGraph::graph_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget")
        config.type_name = "AgentGraph";
    if (config.style_role.empty())
        config.style_role = "agent-graph";
    config.focusable = true;
    return config;
}

AgentGraph::AgentGraph(WidgetConfig config, AgentGraphConfig model_config)
    : AgentGraph(std::move(config),
                 std::make_shared<AgentGraphModel>(model_config)) {}

AgentGraph::AgentGraph(WidgetConfig config,
                       std::shared_ptr<AgentGraphModel> owned_model)
    : AgentGraph(std::move(config), owned_model, *owned_model) {}

AgentGraph::AgentGraph(WidgetConfig config, AgentGraphModel& model)
    : AgentGraph(std::move(config), nullptr, model) {}

AgentGraph::AgentGraph(WidgetConfig config,
                       std::shared_ptr<AgentGraphModel> owned_model,
                       AgentGraphModel& model)
    : DataWidget(graph_config(std::move(config))),
      owned_model_(std::move(owned_model)), model_(model),
      detail_buffer_(std::make_shared<TextBuffer>(TextBuffer::Config{
          kAgentGraphDetailMaxLines,
          std::max(kAgentGraphDetailMinLineBytes,
                   model.config().max_node_bytes)})) {
    auto tree = std::make_unique<GraphTreePane>(
        tree_config(std::string(id()) + ".tree"), model_.tree_model());
    tree_view_ = tree.get();
    add_child(std::move(tree));
    auto detail = std::make_unique<TextView>(
        detail_config(std::string(id()) + ".detail"), detail_buffer_);
    detail_view_ = detail.get();
    add_child(std::move(detail));
    declare_interaction_dimension("detail", {"inactive", "focused"},
                                  "inactive");
    model_observer_ = model_.add_observer([this] { model_changed(); });
    reconcile_targets();
    model_changed();
}

AgentGraph::~AgentGraph() {
    *alive_ = 1;
    detach_services();
    model_.remove_observer(model_observer_);
    // The child panes subscribe to the owned model. Members (including
    // owned_model_) are destroyed before the base destroys children_, so
    // the panes must go first or their destructors unsubscribe from a
    // freed Model (caught by MSVC's poisoned debug heap, 2026-09-30).
    destroy_children();
}

const AgentGraphNode* AgentGraph::selected_node() const noexcept {
    const auto& key = tree_view_->cursor_key();
    if (!key.has_value() || !key->is_string())
        return nullptr;
    return model_.node(key->get<std::string>());
}

std::vector<std::string> AgentGraph::selected_task_ids() const {
    std::vector<std::string> output;
    for (const auto& key : tree_view_->selection().keys()) {
        if (key.is_string() && model_.node(key.get<std::string>()) != nullptr)
            output.push_back(key.get<std::string>());
    }
    return output;
}

Widget* AgentGraph::task_target(std::string_view task_id) const noexcept {
    if (task_id.size() > kMaxAgentGraphIdentityBytes) {
        return nullptr;
    }
    const auto found = task_targets_.find(task_id);
    return found == task_targets_.end() ? nullptr : found->second;
}

void AgentGraph::reconcile_targets() {
    std::set<std::string, std::less<>> retained;
    for (const auto& selected : model_.nodes()) {
        retained.insert(selected.task_id);
        const auto found = task_targets_.find(selected.task_id);
        if (found != task_targets_.end()) {
            static_cast<AgentTaskTarget*>(found->second)->sync(selected);
            continue;
        }
        if (next_target_id_ == std::numeric_limits<std::uint64_t>::max()) {
            throw std::overflow_error("agent graph logical target ID exhausted");
        }
        const std::string proxy_id = std::string(id()) + ".target." +
                                     std::to_string(next_target_id_);
        auto proxy = std::make_unique<AgentTaskTarget>(target_config(proxy_id),
                                                       selected);
        Widget* raw = proxy.get();
        if (tree() == nullptr) {
            add_child(std::move(proxy));
        } else {
            tree()->mount(*this, std::move(proxy));
        }
        ++next_target_id_;
        task_targets_.emplace(selected.task_id, raw);
        target_tasks_.emplace(raw, selected.task_id);
    }
    for (auto it = task_targets_.begin(); it != task_targets_.end();) {
        if (retained.count(it->first) != 0) {
            ++it;
            continue;
        }
        Widget* proxy = it->second;
        target_tasks_.erase(proxy);
        if (tree() != nullptr) {
            (void)tree()->unmount(proxy->id());
        }
        it = task_targets_.erase(it);
    }
}

void AgentGraph::model_changed() {
    reconcile_targets();
    if (model_.size() == 0) {
        set_presentation_state(PresentationState::Empty,
                               PresentationStateMachine::Context{
                                   "No agents or tasks"});
    } else if (presentation_state() == PresentationState::Empty) {
        set_presentation_state(PresentationState::Normal);
    }
    rebuild_detail();
    mark_invalidated(InvalidationClass::Paint);
}

void AgentGraph::rebuild_detail() {
    const AgentGraphNode* selected = selected_node();
    if (selected == nullptr) {
        detail_view_->set_text("No task selected");
        return;
    }
    const std::int64_t now = scheduler_ != nullptr
                                 ? scheduler_->now_ms()
                                 : selected->started_ms.value_or(0);
    std::ostringstream out;
    out << selected->label << '\n'
        << "State: " << agent_task_state_marker(selected->state) << ' '
        << to_string(selected->state) << '\n'
        << "Kind: " << to_string(selected->kind) << '\n'
        << "Duration: " << model_.duration_ms(*selected, now) << " ms\n"
        << "Origin: "
        << (selected->origin.empty() ? "(empty)" : selected->origin) << '\n'
        << "Delegated by: "
        << (selected->delegated_by.has_value() ? *selected->delegated_by
                                                : "(root)")
        << '\n'
        << "Dependencies: "
        << (selected->dependencies.empty()
                ? "(none)"
                : join(selected->dependencies, ", "))
        << '\n'
        << "Log: "
        << (selected->log_link.empty() ? "(empty)" : selected->log_link)
        << '\n'
        << "Approval: "
        << (selected->approval_id.empty() ? "(none)"
                                           : selected->approval_id)
        << "\nTags: ";
    if (selected->tags.empty()) {
        out << "(none)";
    } else {
        std::vector<std::string> names;
        names.reserve(selected->tags.size());
        for (const auto& assignment : selected->tags)
            names.push_back(assignment.tag.text());
        out << join(names, ", ");
    }
    if (!selected->detail.empty())
        out << "\n\n" << selected->detail;
    detail_view_->set_text(out.str());
}

bool AgentGraph::focus_detail() {
    rebuild_detail();
    detail_view_->set_focusable(true);
    if (focus_ != nullptr &&
        !focus_->request_focus(*detail_view_, "agent-graph-detail")) {
        detail_view_->set_focusable(false);
        return false;
    }
    detail_focused_ = true;
    set_interaction("detail", "focused");
    return true;
}

bool AgentGraph::focus_graph() {
    if (focus_ != nullptr &&
        !focus_->request_focus(*this, "agent-graph-return")) {
        return false;
    }
    detail_view_->set_focusable(false);
    detail_focused_ = false;
    set_interaction("detail", "inactive");
    return true;
}

std::vector<std::string> AgentGraph::style_parts() const {
    return {"tree",      "detail",   "pending", "running",
            "waiting-approval",       "succeeded", "failed",
            "cancelled", "dependency", "delegation", "log-link"};
}

nlohmann::json AgentGraph::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    out["model"] = model_.inspect();
    out["selected_task"] = selected_node()
                               ? nlohmann::json(selected_node()->task_id)
                               : nlohmann::json(nullptr);
    out["selected_tasks"] = selected_task_ids();
    out["detail_focused"] = detail_focused_;
    out["actions_available"] = actions_ != nullptr;
    out["logical_targets"] = task_targets_.size();
    out["tag_selection_interop"] = true;
    out["accessibility"] = {
        {"role", "tree"},
        {"label", "Agent and task dependency graph"},
        {"node_count", model_.size()},
        {"selected_count", tree_view_->selection().size()},
        {"detail_role", "document"},
    };
    return out;
}

Size AgentGraph::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void AgentGraph::on_arrange(layout::LayoutContext& context, Rect content) {
    if (content.size.width >= 60) {
        const std::int32_t detail_width = std::max(20, content.size.width / 3);
        const std::int32_t tree_width = content.size.width - detail_width;
        tree_view_->arrange(
            context, Rect{content.origin, Size{tree_width, content.size.height}});
        detail_view_->arrange(
            context,
            Rect{Point{content.origin.x + tree_width, content.origin.y},
                 Size{detail_width, content.size.height}});
    } else {
        const std::int32_t detail_height =
            content.size.height > 3 ? std::max(1, content.size.height / 3) : 0;
        const std::int32_t tree_height = content.size.height - detail_height;
        tree_view_->arrange(
            context, Rect{content.origin, Size{content.size.width, tree_height}});
        detail_view_->arrange(
            context,
            Rect{Point{content.origin.x, content.origin.y + tree_height},
                 Size{content.size.width, detail_height}});
    }
}

void AgentGraph::paint_children(Painter& painter) const {
    if (presentation_state() == PresentationState::Normal) {
        tree_view_->paint(painter);
        detail_view_->paint(painter);
    }
}

const AgentGraphNode* AgentGraph::target_from_context(
    const commands::CommandContext& context) const {
    const auto found = target_tasks_.find(context.target);
    return found == target_tasks_.end() ? nullptr : model_.node(found->second);
}

std::vector<const AgentGraphNode*> AgentGraph::command_targets(
    const commands::CommandContext& context) const {
    if (const AgentGraphNode* direct = target_from_context(context))
        return {direct};
    std::vector<const AgentGraphNode*> output;
    std::set<std::string, std::less<>> seen;
    if (context.args.is_object() && context.args.contains("task_ids")) {
        const auto& ids = context.args["task_ids"];
        if (!ids.is_array() || ids.size() > model_.config().max_nodes)
            return {};
        for (const auto& id : ids) {
            if (!id.is_string())
                continue;
            const std::string selected = id.get<std::string>();
            if (selected.size() > kMaxAgentGraphIdentityBytes) {
                return {};
            }
            if (seen.insert(selected).second) {
                if (const AgentGraphNode* task = model_.node(selected))
                    output.push_back(task);
            }
        }
        return output;
    }
    for (const std::string& id : selected_task_ids()) {
        if (const AgentGraphNode* task = model_.node(id)) {
            seen.insert(id);
            output.push_back(task);
        }
    }
    if (output.empty()) {
        if (const AgentGraphNode* task = selected_node())
            output.push_back(task);
    }
    return output;
}

bool AgentGraph::action_enabled(
    std::string_view action, const commands::CommandContext& context) const {
    const auto targets = command_targets(context);
    return std::any_of(targets.begin(), targets.end(),
                       [this, action, &context](const AgentGraphNode* task) {
                           if (action == "cancel") {
                               const bool state_ok =
                                   task->state == AgentTaskState::Pending ||
                                   task->state == AgentTaskState::Running ||
                                   task->state ==
                                       AgentTaskState::WaitingApproval;
                               return state_ok && actions_ != nullptr &&
                                      actions_->can_cancel(*task, context);
                           }
                           if (action == "retry") {
                               const bool state_ok =
                                   task->state == AgentTaskState::Failed ||
                                   task->state == AgentTaskState::Cancelled;
                               return state_ok && actions_ != nullptr &&
                                      actions_->can_retry(*task, context);
                           }
                           if (action == "approval") {
                               return task->state ==
                                          AgentTaskState::WaitingApproval &&
                                      !task->approval_id.empty() &&
                                      actions_ != nullptr &&
                                      actions_->can_raise_approval(*task,
                                                                   context);
                           }
                           if (action == "log") {
                               return !task->log_link.empty();
                           }
                           return false;
                       });
}

commands::CommandResult
AgentGraph::act(std::string_view action,
                const commands::CommandContext& context) {
    const auto targets = command_targets(context);
    if (targets.empty())
        return commands::CommandResult::failed(
            command_error(action, "no task target selected"));
    const bool direct = target_from_context(context) != nullptr;
    nlohmann::json records = nlohmann::json::array();
    std::size_t applied = 0;
    std::size_t skipped = 0;
    std::size_t failed = 0;
    for (const AgentGraphNode* task : targets) {
        bool enabled = false;
        commands::CommandResult result;
        if (action == "log") {
            enabled = !task->log_link.empty();
            if (enabled) {
                focus_detail();
                if (actions_ != nullptr &&
                    actions_->can_open_log(*task, context)) {
                    result = actions_->open_log(*task, context);
                } else {
                    result = commands::CommandResult::completed(
                        {{"detail", true}, {"log_link", task->log_link}});
                }
            }
        } else if (action == "cancel") {
            enabled = (task->state == AgentTaskState::Pending ||
                       task->state == AgentTaskState::Running ||
                       task->state == AgentTaskState::WaitingApproval) &&
                      actions_ != nullptr &&
                      actions_->can_cancel(*task, context);
            if (enabled)
                result = actions_->cancel(*task, context);
        } else if (action == "retry") {
            enabled = (task->state == AgentTaskState::Failed ||
                       task->state == AgentTaskState::Cancelled) &&
                      actions_ != nullptr &&
                      actions_->can_retry(*task, context);
            if (enabled)
                result = actions_->retry(*task, context);
        } else if (action == "approval") {
            enabled = task->state == AgentTaskState::WaitingApproval &&
                      !task->approval_id.empty() && actions_ != nullptr &&
                      actions_->can_raise_approval(*task, context);
            if (enabled)
                result = actions_->raise_approval(*task, context);
        }
        if (!enabled) {
            ++skipped;
            records.push_back({{"task_id", task->task_id},
                               {"status", "skipped"},
                               {"message",
                                "state, capability, or approval unavailable"}});
            continue;
        }
        if (direct)
            return result;
        if (result.status == commands::CommandStatus::Completed ||
            result.status == commands::CommandStatus::Pending) {
            ++applied;
            records.push_back({{"task_id", task->task_id},
                               {"status", "applied"},
                               {"message", result.status ==
                                                   commands::CommandStatus::Pending
                                               ? "pending"
                                               : "completed"}});
        } else if (result.status == commands::CommandStatus::Disabled) {
            ++skipped;
            records.push_back({{"task_id", task->task_id},
                               {"status", "skipped"},
                               {"message", result.error}});
        } else {
            ++failed;
            records.push_back({{"task_id", task->task_id},
                               {"status", "failed"},
                               {"message", result.error}});
        }
    }
    return commands::CommandResult::completed(
        {{"requested", targets.size()},
         {"applied", applied},
         {"skipped", skipped},
         {"failed", failed},
         {"records", std::move(records)}});
}

void AgentGraph::register_commands() {
    if (commands_ == nullptr)
        return;
    const auto ensure = [this](std::string id, std::string title,
                               std::vector<commands::ArgField> schema = {}) {
        if (!commands_->is_registered(id))
            commands_->register_command(std::move(id), std::move(title),
                                        std::move(schema));
    };
    const std::vector<commands::ArgField> targets = {
        {"task_ids", commands::ArgKind::Array, false}};
    ensure("task.cancel", "Cancel selected task", targets);
    ensure("task.retry", "Retry selected task", targets);
    ensure("task.log.open", "Open selected task log", targets);
    ensure("task.approval.open", "Open selected task approval", targets);
    ensure("task.cursor.move", "Move task cursor",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("task.cursor.page", "Move task cursor by page",
           {{"pages", commands::ArgKind::Integer, true}});
    ensure("task.cursor.parent", "Move to delegating task");
    ensure("task.cursor.child", "Move to delegated task");
    ensure("task.branch.toggle", "Toggle task delegation branch");
    ensure("task.selection.toggle", "Toggle task selection");
    ensure("task.selection.clear", "Clear task selection");
    ensure("task.detail.open", "Focus task detail");
    ensure("task.detail.close", "Return focus to task graph");

    const std::weak_ptr<int> guard = alive_;
    const auto owns = [this](const commands::CommandContext& context) {
        return context.target == this || context.target == detail_view_ ||
               context.target == tree_view_ ||
               target_tasks_.find(context.target) != target_tasks_.end();
    };
    const auto add = [this, guard, owns](
                         std::string id, commands::CommandHandler handler,
                         commands::EnabledPredicate enabled = nullptr) {
        command_handlers_.push_back(commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal, "",
            [guard, owns, enabled = std::move(enabled)](
                const commands::CommandContext& context) {
                return !guard.expired() && owns(context) &&
                       (!enabled || enabled(context));
            },
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                return guard.expired()
                           ? commands::CommandResult::failed(
                                 "agent graph destroyed")
                           : handler(context);
            }));
    };
    for (const std::string action : {"cancel", "retry", "log", "approval"}) {
        const std::string command = action == "log"
                                        ? "task.log.open"
                                        : action == "approval"
                                              ? "task.approval.open"
                                              : "task." + action;
        add(command,
            [this, action](const auto& context) {
                return act(action, context);
            },
            [this, action](const auto& context) {
                return action_enabled(action, context);
            });
    }
    add("task.cursor.move", [this](const commands::CommandContext& context) {
        tree_view_->move_cursor(context.args.value<std::int64_t>("delta", 0));
        rebuild_detail();
        return commands::CommandResult::completed();
    });
    add("task.cursor.page", [this](const commands::CommandContext& context) {
        tree_view_->move_cursor_page(
            context.args.value<std::int64_t>("pages", 0));
        rebuild_detail();
        return commands::CommandResult::completed();
    });
    add("task.cursor.parent", [this](const auto&) {
        tree_view_->move_cursor_parent();
        rebuild_detail();
        return commands::CommandResult::completed();
    });
    add("task.cursor.child", [this](const auto&) {
        tree_view_->move_cursor_child();
        rebuild_detail();
        return commands::CommandResult::completed();
    });
    add("task.branch.toggle", [this](const auto&) {
        tree_view_->toggle_cursor();
        rebuild_detail();
        return commands::CommandResult::completed();
    });
    add("task.selection.toggle", [this](const auto&) {
        tree_view_->toggle_selection();
        return commands::CommandResult::completed(
            {{"selected", selected_task_ids()}});
    });
    add("task.selection.clear", [this](const auto&) {
        tree_view_->clear_selection();
        return commands::CommandResult::completed();
    });
    add("task.detail.open", [this](const auto&) {
        return focus_detail()
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed(
                         "agent-graph: detail focus rejected");
    });
    add("task.detail.close", [this](const auto&) {
        return focus_graph()
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed(
                         "agent-graph: graph focus rejected");
    });
}

void AgentGraph::register_input_handlers() {
    if (router_ == nullptr)
        return;
    const std::weak_ptr<int> guard = alive_;
    router_handlers_.push_back(router_->add_handler(
        *this, "input.key.pressed",
        [guard](events::EventContext& context) {
            if (guard.expired())
                return;
            const std::string key = context.event().payload.value("key", "");
            bool handled = true;
            if (key == "Up")
                context.dispatch_command("task.cursor.move", {{"delta", -1}});
            else if (key == "Down")
                context.dispatch_command("task.cursor.move", {{"delta", 1}});
            else if (key == "PageUp")
                context.dispatch_command("task.cursor.page", {{"pages", -1}});
            else if (key == "PageDown")
                context.dispatch_command("task.cursor.page", {{"pages", 1}});
            else if (key == "Left")
                context.dispatch_command("task.cursor.parent");
            else if (key == "Right")
                context.dispatch_command("task.cursor.child");
            else if (key == "Enter")
                context.dispatch_command("task.detail.open");
            else if (key == "Space")
                context.dispatch_command("task.selection.toggle");
            else if (key == "c")
                context.dispatch_command("task.cancel");
            else if (key == "r")
                context.dispatch_command("task.retry");
            else if (key == "a")
                context.dispatch_command("task.approval.open");
            else if (key == "l")
                context.dispatch_command("task.log.open");
            else
                handled = false;
            if (handled)
                context.mark_handled();
        }));
    router_handlers_.push_back(router_->add_handler(
        *detail_view_, "input.key.pressed",
        [guard](events::EventContext& context) {
            if (!guard.expired() &&
                context.event().payload.value("key", "") == "Esc") {
                context.dispatch_command("task.detail.close");
                context.mark_handled();
            }
        }));
}

void AgentGraph::on_mount() {
    if (tree() == nullptr)
        return;
    scheduler_ = tree()->scheduler();
    commands_ = tree()->command_registry();
    router_ = tree()->router();
    focus_ = tree()->focus_manager();
    actions_ = tree()->agent_task_action_service();
    register_commands();
    register_input_handlers();
    if (scheduler_ != nullptr) {
        const std::weak_ptr<int> guard = alive_;
        duration_timer_ = scheduler_->call_every(250, [this, guard] {
            if (!guard.expired() &&
                std::any_of(model_.nodes().begin(), model_.nodes().end(),
                            [](const AgentGraphNode& selected) {
                                return selected.state ==
                                       AgentTaskState::Running;
                            })) {
                rebuild_detail();
            }
        }, widget_scope());
    }
    reconcile_targets();
    rebuild_detail();
}

void AgentGraph::detach_services() {
    if (duration_timer_.has_value() && scheduler_ != nullptr)
        scheduler_->cancel(*duration_timer_);
    duration_timer_.reset();
    if (commands_ != nullptr) {
        for (const auto id : command_handlers_)
            commands_->remove_handler(id);
    }
    if (router_ != nullptr) {
        for (const auto id : router_handlers_)
            router_->remove_handler(id);
    }
    command_handlers_.clear();
    router_handlers_.clear();
    detail_view_->set_focusable(false);
    scheduler_ = nullptr;
    commands_ = nullptr;
    router_ = nullptr;
    focus_ = nullptr;
    actions_ = nullptr;
}

void AgentGraph::on_unmount() { detach_services(); }

} // namespace avui::widgets

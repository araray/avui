// Agent/task dependency graph (`agent-graph`) — file 09 §10.3.4,
// AVUI-AGT-003/015. The visible hierarchy is an ordinary virtualized
// TreeView with a bounded TextView detail pane. Logical task targets are
// mounted, collapsed widgets so the existing tag index, frozen selections,
// and group-command machinery operate on graph nodes without a parallel
// selector implementation.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/tags/tag.hpp>
#include <avui/widgets/text_view.hpp>
#include <avui/widgets/tree_view.hpp>

namespace avui {
namespace events {
class Router;
}
namespace focus {
class FocusManager;
}
namespace widgets {

inline constexpr std::size_t kDefaultAgentGraphMaxNodes = 10'000;
inline constexpr std::size_t kDefaultAgentGraphMaxEdges = 100'000;
inline constexpr std::size_t kDefaultAgentGraphMaxNodeBytes = 64 * 1024;
inline constexpr std::size_t kDefaultAgentGraphMaxTotalBytes = 16 * 1024 * 1024;
inline constexpr std::size_t kMaxAgentGraphNodes = 100'000;
inline constexpr std::size_t kMaxAgentGraphEdges = 1'000'000;
inline constexpr std::size_t kMaxAgentGraphNodeBytes = 4 * 1024 * 1024;
inline constexpr std::size_t kMaxAgentGraphTotalBytes = 256 * 1024 * 1024;
inline constexpr std::size_t kMaxAgentGraphIdentityBytes = 4096;
inline constexpr std::size_t kMaxAgentGraphTagsPerNode = 4096;
inline constexpr std::size_t kMaxAgentGraphObservers = 4096;
inline constexpr std::size_t kAgentGraphDetailMaxLines = 10'000;
inline constexpr std::size_t kAgentGraphDetailMinLineBytes = 64;

enum class AgentTaskState : std::uint8_t {
    Pending,
    Running,
    WaitingApproval,
    Succeeded,
    Failed,
    Cancelled,
};
const char* to_string(AgentTaskState state) noexcept;
std::optional<AgentTaskState>
agent_task_state_from_string(std::string_view value) noexcept;
std::string_view agent_task_state_marker(AgentTaskState state) noexcept;

enum class AgentGraphNodeKind : std::uint8_t { Agent, Task };
const char* to_string(AgentGraphNodeKind kind) noexcept;

struct AgentGraphConfig {
    std::size_t max_nodes = kDefaultAgentGraphMaxNodes;
    std::size_t max_edges = kDefaultAgentGraphMaxEdges;
    std::size_t max_node_bytes = kDefaultAgentGraphMaxNodeBytes;
    std::size_t max_total_bytes = kDefaultAgentGraphMaxTotalBytes;
};

struct AgentGraphNode {
    std::string task_id;
    std::string label;
    AgentGraphNodeKind kind = AgentGraphNodeKind::Task;
    AgentTaskState state = AgentTaskState::Pending;
    std::optional<std::string> delegated_by;
    std::vector<std::string> dependencies;
    std::string log_link;
    std::string origin;
    std::string approval_id;
    std::string detail;
    std::vector<tags::TagAssignment> tags;
    std::optional<std::int64_t> started_ms;
    std::optional<std::int64_t> finished_ms;
};

class AgentGraphModel {
  public:
    using Observer = std::function<void()>;

    explicit AgentGraphModel(AgentGraphConfig config = {});

    const AgentGraphConfig& config() const noexcept { return config_; }
    const std::vector<AgentGraphNode>& nodes() const noexcept { return nodes_; }
    const AgentGraphNode* node(std::string_view task_id) const noexcept;
    std::size_t size() const noexcept { return nodes_.size(); }
    std::size_t dependency_edges() const noexcept { return dependency_edges_; }
    std::size_t delegation_edges() const noexcept { return delegation_edges_; }
    std::size_t retained_bytes() const noexcept { return retained_bytes_; }
    std::uint64_t revision() const noexcept { return revision_; }
    std::uint64_t rejected_nodes() const noexcept { return rejected_nodes_; }
    std::uint64_t rejected_edges() const noexcept { return rejected_edges_; }

    data::TreeModel& tree_model() noexcept { return tree_model_; }
    const data::TreeModel& tree_model() const noexcept { return tree_model_; }

    bool add_node(AgentGraphNode node, std::string& error);
    bool replace_node(AgentGraphNode node, std::string& error);
    bool set_state(std::string_view task_id, AgentTaskState state,
                   std::int64_t monotonic_ms, std::string& error);
    std::size_t remove_node(std::string_view task_id);
    void clear();

    std::int64_t duration_ms(const AgentGraphNode& node,
                             std::int64_t now_ms) const noexcept;
    std::uint64_t add_observer(Observer observer);
    bool remove_observer(std::uint64_t id);
    nlohmann::json inspect() const;

  private:
    bool normalize(AgentGraphNode& node, std::string& error) const;
    bool validate_links(const AgentGraphNode& node, bool replacing,
                        std::string& error) const;
    bool dependency_reaches(std::string_view from,
                            std::string_view target) const;
    bool legal_transition(AgentTaskState from, AgentTaskState to) const noexcept;
    std::size_t node_bytes(const AgentGraphNode& node) const;
    nlohmann::json tree_value(const AgentGraphNode& node) const;
    void rebuild_index();
    void changed();

    AgentGraphConfig config_;
    std::vector<AgentGraphNode> nodes_;
    std::map<std::string, std::size_t, std::less<>> index_;
    data::TreeModel tree_model_{"agent-graph.tasks", "id"};
    std::size_t dependency_edges_ = 0;
    std::size_t delegation_edges_ = 0;
    std::size_t retained_bytes_ = 0;
    std::uint64_t revision_ = 0;
    mutable std::uint64_t rejected_nodes_ = 0;
    mutable std::uint64_t rejected_edges_ = 0;
    std::uint64_t next_observer_id_ = 1;
    std::vector<std::pair<std::uint64_t, Observer>> observers_;
};

// Host-owned capability seam. Scope cancellation, retry policy, transcript
// filtering, and approval-overlay presentation remain outside the widget.
class AgentTaskActionService {
  public:
    virtual ~AgentTaskActionService() = default;
    virtual bool can_cancel(const AgentGraphNode& node,
                            const commands::CommandContext& context) const = 0;
    virtual bool can_retry(const AgentGraphNode& node,
                           const commands::CommandContext& context) const = 0;
    virtual bool can_open_log(const AgentGraphNode& node,
                              const commands::CommandContext& context) const = 0;
    virtual bool can_raise_approval(
        const AgentGraphNode& node,
        const commands::CommandContext& context) const = 0;
    virtual commands::CommandResult
    cancel(const AgentGraphNode& node,
           const commands::CommandContext& context) = 0;
    virtual commands::CommandResult
    retry(const AgentGraphNode& node,
          const commands::CommandContext& context) = 0;
    virtual commands::CommandResult
    open_log(const AgentGraphNode& node,
             const commands::CommandContext& context) = 0;
    virtual commands::CommandResult
    raise_approval(const AgentGraphNode& node,
                   const commands::CommandContext& context) = 0;
};

class AgentGraph final : public DataWidget {
  public:
    explicit AgentGraph(WidgetConfig config,
                        AgentGraphConfig model_config = {});
    AgentGraph(WidgetConfig config, AgentGraphModel& model);
    ~AgentGraph() override;

    AgentGraphModel& model() noexcept { return model_; }
    const AgentGraphModel& model() const noexcept { return model_; }
    TreeView& tree_view() noexcept { return *tree_view_; }
    const TreeView& tree_view() const noexcept { return *tree_view_; }
    TextView& detail_view() noexcept { return *detail_view_; }
    const TextView& detail_view() const noexcept { return *detail_view_; }
    const AgentGraphNode* selected_node() const noexcept;
    std::vector<std::string> selected_task_ids() const;
    Widget* task_target(std::string_view task_id) const noexcept;
    bool detail_focused() const noexcept { return detail_focused_; }
    bool focus_detail();
    bool focus_graph();

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_arrange(layout::LayoutContext& context, Rect content) override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    void paint_content(Painter&) const override {}
    void paint_children(Painter& painter) const override;

  private:
    AgentGraph(WidgetConfig config,
               std::shared_ptr<AgentGraphModel> owned_model);
    AgentGraph(WidgetConfig config,
               std::shared_ptr<AgentGraphModel> owned_model,
               AgentGraphModel& model);
    static WidgetConfig graph_config(WidgetConfig config);
    void model_changed();
    void rebuild_detail();
    void reconcile_targets();
    void register_commands();
    void register_input_handlers();
    void detach_services();
    std::vector<const AgentGraphNode*>
    command_targets(const commands::CommandContext& context) const;
    const AgentGraphNode*
    target_from_context(const commands::CommandContext& context) const;
    bool action_enabled(std::string_view action,
                        const commands::CommandContext& context) const;
    commands::CommandResult
    act(std::string_view action, const commands::CommandContext& context);

    std::shared_ptr<AgentGraphModel> owned_model_;
    AgentGraphModel& model_;
    std::shared_ptr<TextBuffer> detail_buffer_;
    TreeView* tree_view_ = nullptr;
    TextView* detail_view_ = nullptr;
    std::uint64_t model_observer_ = 0;
    std::uint64_t next_target_id_ = 1;
    std::map<std::string, Widget*, std::less<>> task_targets_;
    std::map<const events::Node*, std::string> target_tasks_;
    bool detail_focused_ = false;
    Scheduler* scheduler_ = nullptr;
    std::optional<Scheduler::TimerId> duration_timer_;
    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    focus::FocusManager* focus_ = nullptr;
    AgentTaskActionService* actions_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace widgets
} // namespace avui

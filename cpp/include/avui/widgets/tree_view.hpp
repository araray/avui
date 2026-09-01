// TreeView (`tree-view`) — file 05 §6.3.1, AVUI-WID-022.
// Stable-key expansion, cursor, selection, lazy branch state, and
// O(viewport) painting over a flattened visible-node projection.
#pragma once

#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/events/router.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widgets/virtualization.hpp>

namespace avui::widgets {

enum class TreeBranchState : std::uint8_t { Ready, Loading, Error };

class TreeView : public DataWidget {
  public:
    explicit TreeView(WidgetConfig config);
    TreeView(WidgetConfig config, std::string node_key);
    TreeView(WidgetConfig config, data::TreeModel& model);
    ~TreeView() override;

    Property<bool>& lazy_property() { return lazy_; }
    Property<std::int64_t>& indent_property() { return indent_; }
    Property<std::string>& connectors_property() { return connectors_; }

    data::TreeModel& model() { return model_; }
    const data::TreeModel& model() const { return model_; }
    bool lazy() const { return lazy_.get(); }
    void set_lazy(bool value) { lazy_.set(value); }
    std::int64_t indent() const { return indent_.get(); }
    void set_indent(std::int64_t value) { indent_.set(value); }
    const std::string& connectors() const { return connectors_.get(); }
    void set_connectors(std::string value) {
        connectors_.set(std::move(value));
    }

    std::size_t visible_node_count() const { return projection_.size(); }
    std::vector<nlohmann::json> visible_keys() const;
    const std::optional<nlohmann::json>& cursor_key() const {
        return cursor_.key();
    }
    RowIndex cursor_row() const { return cursor_.row(); }
    RowIndex scroll_row() const { return scroll_.row(); }
    const std::optional<nlohmann::json>& scroll_anchor() const {
        return scroll_.key();
    }
    const SelectionSet& selection() const { return selection_; }
    std::vector<nlohmann::json> expanded_keys() const;
    bool is_expanded(const nlohmann::json& key) const;
    TreeBranchState branch_state(const nlohmann::json& key) const;
    std::string branch_error(const nlohmann::json& key) const;
    VisibleRange visible_range() const;

    bool expand(const nlohmann::json& key);
    bool collapse(const nlohmann::json& key);
    bool toggle(const nlohmann::json& key);
    bool expand_cursor();
    bool collapse_cursor();
    bool toggle_cursor();
    bool move_cursor(std::int64_t delta);
    bool move_cursor_page(std::int64_t pages);
    bool move_cursor_edge(bool end);
    bool move_cursor_parent();
    bool move_cursor_child();
    bool toggle_selection();
    bool clear_selection();
    bool replace_selection(std::vector<nlohmann::json> keys);
    void scroll_to(RowIndex row);
    bool scroll_to_anchor(const nlohmann::json& key);
    bool scroll_rows(std::int64_t delta);
    bool click_row(RowIndex visible_row, std::int32_t content_x);

    nlohmann::json
    capture_persistence_field(std::string_view key) const override;
    void restore_persistence_field(std::string_view key,
                                   const nlohmann::json& value) override;

    // Lazy-loading completion seam. A leaf-shaped node value with
    // `has_children: true` is an unresolved branch when `lazy` is enabled.
    // Applications observe `tree.node_expanded` with loading=true, fetch
    // children, then complete or fail exactly that branch. Completion is one
    // atomic model mutation; an empty completion resolves the node as a leaf.
    bool complete_branch_load(const nlohmann::json& parent,
                              std::vector<nlohmann::json> children,
                              std::string& error);
    bool fail_branch_load(const nlohmann::json& parent, std::string message);

    std::vector<std::string> style_parts() const override {
        return {"connector", "disclosure",     "cursor",
                "selected",  "branch-loading", "branch-error"};
    }
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_arrange(layout::LayoutContext& context, Rect content) override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    void paint_content(Painter& painter) const override;
    void on_enter_presentation_state(PresentationState state) override;

  private:
    struct VisibleNode {
        nlohmann::json key;
        std::uint32_t depth = 0;
        std::uint32_t position_in_set = 1;
        std::uint32_t set_size = 1;
        bool last_sibling = true;
    };

    struct BranchStatus {
        TreeBranchState state = TreeBranchState::Ready;
        std::string message;
    };

    TreeView(WidgetConfig config, std::shared_ptr<data::TreeModel> owned_model);
    static WidgetConfig tree_config(WidgetConfig config);

    nlohmann::json key_at(RowIndex row) const;
    std::optional<RowIndex> find_visible_key(const nlohmann::json& key) const;
    std::string label_for(const nlohmann::json& key) const;
    bool lazy_candidate(const nlohmann::json& key) const;
    bool expandable(const nlohmann::json& key) const;
    std::int32_t disclosure_x(const VisibleNode& node) const;
    void rebuild_projection();
    void reconcile_identity();
    void keep_cursor_visible();
    void announce_selection();
    void note_model_change(data::Model& model);
    void register_commands();
    void register_input_handlers();
    void detach_runtime_services();
    void diagnose(std::string message) const;

    std::shared_ptr<data::TreeModel> owned_model_;
    data::TreeModel& model_;
    std::uint64_t model_subscription_ = 0;
    std::vector<VisibleNode> projection_;
    std::map<nlohmann::json, RowIndex> positions_;
    std::set<nlohmann::json> expanded_;
    std::set<nlohmann::json> loaded_;
    std::map<nlohmann::json, BranchStatus> branch_status_;
    KeyedCursor cursor_;
    KeyedScrollAnchor scroll_;
    SelectionSet selection_;

    Property<bool> lazy_;
    Property<std::int64_t> indent_;
    Property<std::string> connectors_;

    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets

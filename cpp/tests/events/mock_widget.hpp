// Shared mock events::Node tree for the M2d focus/routing tests — the M2d
// stand-in for the M3 Widget (parallel to tags/tests mock_node.hpp).
#pragma once

#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/events/node.hpp>

namespace avui::events::test {

class MockWidget : public Node {
  public:
    MockWidget(std::string id, std::string type = "Widget",
               bool focusable = false)
        : id_(std::move(id)), type_(std::move(type)), focusable_(focusable) {}

    MockWidget& add_child(std::unique_ptr<MockWidget> child) {
        child->parent_ = this;
        children_.push_back(std::move(child));
        return *children_.back();
    }
    MockWidget* find(std::string_view id) {
        if (id_ == id) {
            return this;
        }
        for (auto& c : children_) {
            if (MockWidget* hit = c->find(id)) {
                return hit;
            }
        }
        return nullptr;
    }
    // Detach and destroy a direct child (unmount path; AVUI-FOC-004).
    bool remove_child(std::string_view id) {
        for (auto it = children_.begin(); it != children_.end(); ++it) {
            if ((*it)->id_ == id) {
                children_.erase(it);
                return true;
            }
        }
        return false;
    }

    void set_mounted(bool v) { mounted_ = v; }
    void set_visibility(Visibility v) { visibility_ = v; }
    void set_enablement(Enablement v) { enablement_ = v; }
    void set_availability(Availability v) { availability_ = v; }
    void set_focusable(bool v) { focusable_ = v; }
    void set_tab_index(std::int32_t v) { tab_index_ = v; }
    void set_frame(Rect r) { frame_ = r; }
    void set_pointer_policy(PointerPolicy p) { pointer_policy_ = p; }
    void set_clips_children(bool v) { clips_ = v; }
    void set_activation_command(std::string cmd) {
        activation_ = std::move(cmd);
    }

    // events::Node
    std::string_view id() const override { return id_; }
    std::string_view type_name() const override { return type_; }
    const Node* parent_node() const override { return parent_; }
    std::size_t child_count() const override { return children_.size(); }
    const Node* child_node(std::size_t i) const override {
        return children_[i].get();
    }
    bool mounted() const override { return mounted_; }
    Visibility visibility() const override { return visibility_; }
    Enablement enablement() const override { return enablement_; }
    Availability availability() const override { return availability_; }
    bool focusable() const override { return focusable_; }
    std::int32_t tab_index() const override { return tab_index_; }
    Rect frame_rect() const override { return frame_; }
    PointerPolicy pointer_policy() const override { return pointer_policy_; }
    bool clips_children() const override { return clips_; }
    std::string address() const override {
        return "avui://app/test/view/main/widget/" + id_;
    }
    std::string_view activation_command() const override { return activation_; }
    void set_pointer_hovered(bool hovered) const override {
        hovered_ = hovered;
    }
    bool pointer_hovered() const { return hovered_; }

  private:
    std::string id_;
    std::string type_;
    MockWidget* parent_ = nullptr;
    std::vector<std::unique_ptr<MockWidget>> children_;
    bool mounted_ = true;
    Visibility visibility_ = Visibility::VISIBLE;
    Enablement enablement_ = Enablement::ENABLED;
    Availability availability_ = Availability::AVAILABLE;
    bool focusable_ = false;
    std::int32_t tab_index_ = 0;
    Rect frame_{};
    PointerPolicy pointer_policy_ = PointerPolicy::Auto;
    bool clips_ = true;
    std::string activation_;
    mutable bool hovered_ = false;
};

} // namespace avui::events::test

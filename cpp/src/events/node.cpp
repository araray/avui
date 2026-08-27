// events/node.hpp implementation: chain/visibility/subtree/hit-test helpers.
#include <avui/events/node.hpp>

#include <algorithm>

namespace avui::events {

const char* to_string(PointerPolicy policy) noexcept {
    switch (policy) {
    case PointerPolicy::Auto: return "auto";
    case PointerPolicy::None: return "none";
    case PointerPolicy::ChildrenOnly: return "children-only";
    }
    return "auto";
}

Node::~Node() {
    // The derived state is already destroyed; listeners must only compare
    // the pointer, never dereference it (see node.hpp).
    for (DestroyListener* listener : destroy_listeners_) {
        listener->on_node_destroyed(this);
    }
}

void Node::add_destroy_listener(DestroyListener* listener) const {
    if (listener == nullptr ||
        std::find(destroy_listeners_.begin(), destroy_listeners_.end(),
                  listener) != destroy_listeners_.end()) {
        return;
    }
    destroy_listeners_.push_back(listener);
}

void Node::remove_destroy_listener(DestroyListener* listener) const {
    const auto it = std::find(destroy_listeners_.begin(),
                              destroy_listeners_.end(), listener);
    if (it != destroy_listeners_.end()) {
        destroy_listeners_.erase(it);
    }
}

std::vector<const Node*> chain_to(const Node& node) {
    std::vector<const Node*> chain;
    for (const Node* n = &node; n != nullptr; n = n->parent_node()) {
        chain.push_back(n);
    }
    std::reverse(chain.begin(), chain.end());
    return chain;
}

bool effectively_visible(const Node& node) {
    for (const Node* n = &node; n != nullptr; n = n->parent_node()) {
        if (n->visibility() != Visibility::VISIBLE) {
            return false;
        }
    }
    return true;
}

bool within_subtree(const Node& node, const Node& subtree_root) {
    for (const Node* n = &node; n != nullptr; n = n->parent_node()) {
        if (n == &subtree_root) {
            return true;
        }
    }
    return false;
}

std::vector<const Node*> preorder(const Node& root) {
    std::vector<const Node*> out;
    out.push_back(&root);
    for (std::size_t i = 0; i < root.child_count(); ++i) {
        std::vector<const Node*> sub = preorder(*root.child_node(i));
        out.insert(out.end(), sub.begin(), sub.end());
    }
    return out;
}

namespace {

// Returns the deepest hit within `node`'s subtree, or nullptr.
const Node* hit_subtree(const Node& node, Point p) {
    if (node.pointer_policy() == PointerPolicy::None) {
        return nullptr; // transparent subtree (AVUI-EVT-010)
    }
    if (!effectively_visible(node) || !node.mounted()) {
        return nullptr;
    }
    const Rect frame = node.frame_rect();
    const bool inside = frame.contains(p); // zero-sized never hit (DOM-003)
    if (node.clips_children() && !inside) {
        return nullptr; // clipped out entirely
    }
    // Children front-to-back: later siblings paint on top.
    for (std::size_t i = node.child_count(); i-- > 0;) {
        if (const Node* hit = hit_subtree(*node.child_node(i), p)) {
            return hit;
        }
    }
    if (inside && node.pointer_policy() != PointerPolicy::ChildrenOnly) {
        return &node;
    }
    return nullptr;
}

} // namespace

HitResult hit_test(const std::vector<const Node*>& roots, Point p) {
    HitResult result;
    // Composed frame front-to-back: topmost overlay last in `roots`.
    for (std::size_t i = roots.size(); i-- > 0;) {
        if (const Node* hit = hit_subtree(*roots[i], p)) {
            result.target = hit;
            result.chain = chain_to(*hit);
            return result;
        }
    }
    return result;
}

} // namespace avui::events

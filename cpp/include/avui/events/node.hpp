// AVUI events/focus shared tree-node contract — the M2d stand-in for the
// M3 Widget, deliberately parallel to tags::TaggableNode (identity/children,
// predicate matching) and layout::LayoutNode (geometry). Focus management
// (avui::focus), event routing, and hit testing (avui::events) all operate
// over this single abstraction so the M3 Widget implements it once.
//
// State exposure mirrors the orthogonal state dimensions of file 02 §3.4.1
// (Table 3.7, AVUI-STA-001): no combined state enum. The Focus state
// dimension is deliberately absent here — it is derived solely from the
// FocusManager (AVUI-FOC-001, core/state.hpp).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

#include <avui/core/geometry.hpp>
#include <avui/core/state.hpp>

namespace avui::events {

// Per-widget pointer policy (§5.6.3, AVUI-EVT-010).
//   Auto:         the widget is hit when the point is inside its frame;
//                 children are tested first (front-to-back).
//   None:         the widget and its whole subtree are transparent to
//                 pointer hit testing.
//   ChildrenOnly: the widget itself is never the hit target; its children
//                 are still tested. (Interpretation decision: the spec names
//                 the three policies without defining `none` vs
//                 `children-only` subtree behavior; this split matches the
//                 names literally.)
enum class PointerPolicy : std::uint8_t { Auto, None, ChildrenOnly };

const char* to_string(PointerPolicy policy) noexcept;

class Node {
  public:
    // Destruction observers (AVUI-FOC-004: removing a subtree MUST NOT leave
    // dangling focus; AVUI-EVT-011: capture is revoked on unmount). Listeners
    // are invoked from ~Node — after the derived state is already gone — so a
    // listener MUST NOT dereference the node beyond comparing the pointer.
    struct DestroyListener {
        virtual ~DestroyListener() = default;
        virtual void on_node_destroyed(const Node* node) = 0;
    };

    virtual ~Node(); // notifies destroy listeners

    // Logically const: watching does not change observable node state.
    void add_destroy_listener(DestroyListener* listener) const;
    void remove_destroy_listener(DestroyListener* listener) const;

    // Stable widget ID (AVUI-DOM-006) and registered type name (file 05).
    virtual std::string_view id() const = 0;
    virtual std::string_view type_name() const = 0;

    // Tree links; document order derives from a preorder walk (AVUI-DOM-008).
    // Named parent_node/child_node (not parent/child) so a single Widget class
    // can also implement tags::TaggableNode, whose parent()/child() differ
    // only in return type.
    virtual const Node* parent_node() const = 0;
    virtual std::size_t child_count() const = 0;
    virtual const Node* child_node(std::size_t index) const = 0;

    // --- Orthogonal state dimensions (Table 3.7, AVUI-STA-001) ---
    virtual bool mounted() const = 0; // Lifecycle::MOUNTED
    virtual Visibility visibility() const = 0;
    virtual Enablement enablement() const = 0;
    virtual Availability availability() const = 0;

    // --- Focus policy (§5.6.1/5.6.2) ---
    // Widget-type policy term of the AVUI-FOC-002 eligibility 6-tuple.
    virtual bool focusable() const = 0;
    // Explicit traversal hint (AVUI-FOC-003): positive values order first,
    // ascending; 0 (default) orders by tree/declaration order.
    virtual std::int32_t tab_index() const { return 0; }

    // --- Geometry for hit testing (AVUI-EVT-010) ---
    // The arranged frame rect (screen coordinates). Zero-sized widgets are
    // never hit (AVUI-DOM-003).
    virtual Rect frame_rect() const = 0;
    virtual PointerPolicy pointer_policy() const { return PointerPolicy::Auto; }
    // When true, descendants outside this node's frame are not hit (the
    // default clip of §5.4.5 projected onto hit testing).
    virtual bool clips_children() const { return true; }

    // The avui:// address used as the event `target` (Schema 5.3); must
    // satisfy core/address validation (Table 3.10 chain).
    virtual std::string address() const = 0;

    // Activation convergence (AVUI-EVT-012): the semantic command that both
    // Enter/Space and a pointer click dispatch through the command system;
    // empty means the widget is not activatable.
    virtual std::string_view activation_command() const { return {}; }

    // Password editors request text/paste payload redaction at the Router's
    // recording boundary. Routing handlers still observe the original event.
    virtual bool redacts_text_input() const { return false; }

    // Pointer-position projection for the closed `:hover` pseudo-state.
    // Routing owns this transient state: it updates the physical hit target
    // even while another node holds pointer capture. Logically const because
    // it changes presentation state, not identity/tree structure.
    virtual void set_pointer_hovered(bool) const {}

  private:
    mutable std::vector<DestroyListener*> destroy_listeners_;
};

// Root→node ancestor chain, inclusive of `node` (the routing path of
// §5.6.6 and the capture chain of §5.6.3).
std::vector<const Node*> chain_to(const Node& node);

// Effective visibility (AVUI-FOC-002): no HIDDEN or COLLAPSED ancestor,
// including the node itself.
bool effectively_visible(const Node& node);

// True when `node` lies within the subtree rooted at `subtree_root`
// (inclusive).
bool within_subtree(const Node& node, const Node& subtree_root);

// Preorder (document order, AVUI-DOM-008) walk of the subtree.
std::vector<const Node*> preorder(const Node& root);

// --- hit testing (§5.6.3, AVUI-EVT-010) ---

struct HitResult {
    const Node* target = nullptr;   // nullptr: nothing hit
    std::vector<const Node*> chain; // root→target capture chain
};

// Front-to-back hit test over the composed frame: `roots` in stacking order
// (base view first, topmost overlay LAST), each walked children-last-first
// (later siblings paint on top). Respects z-order, clipping
// (Node::clips_children), effective visibility, and the pointer policy of
// every widget on the path (AVUI-EVT-010). Zero-sized widgets are never hit
// (AVUI-DOM-003). HIDDEN/COLLAPSED subtrees are skipped.
HitResult hit_test(const std::vector<const Node*>& roots, Point p);

} // namespace avui::events

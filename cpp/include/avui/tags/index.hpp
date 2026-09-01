// Live tag index — file 08 §9.3 (AVUI-TAG-013/014/015).
//
// Maintained alongside the Application's ID index, updated incrementally in
// the same runtime-queue transaction as the causing mutation, with a
// monotonic generation counter (AVUI-TAG-013). Structures (§9.3.1): exact-tag
// map, namespace map, per-widget tag+provenance list, generation counter;
// plus the M2a stand-ins for the consumed indexes it deliberately does not
// duplicate in the final architecture — the ID index (file 02 §3.3.1) and
// the per-registered-type membership (file 05, AVUI-WID-002).
//
// Document order (AVUI-DOM-008) derives from the node tree: preorder
// traversal of the mounted roots, with root (overlay-stack) order equal to
// mount order. Ranks are cached per structural generation: mount/unmount
// invalidates the cache; tag-only mutations do not. Indexed sets are sorted
// by rank at query time, so result emission needs no final sort beyond the
// candidate ranking (documented interpretation for M2a).
#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/queue.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/tags/tag.hpp>

namespace avui::tags {

// Query-plan diagnostics (AVUI-TAG-015): driving term, per-term candidate
// counts, residual filters, generation evaluated, tree-scan fallback flag.
struct QueryPlan {
    std::string driving_term; // empty iff tree_scan_fallback
    std::vector<std::pair<std::string, std::size_t>> term_candidates;
    std::vector<std::string> residual_filters;
    std::uint64_t generation = 0;
    bool tree_scan_fallback = false;
    std::size_t result_count = 0;

    // Feeds `inspect --format json` (AVUI-TAG-015); keys ordered
    // lexicographically by nlohmann::json for deterministic output.
    nlohmann::json to_json() const;
};

struct QueryResult {
    std::vector<const TaggableNode*> nodes; // document order (AVUI-DOM-008)
    QueryPlan plan;
    std::vector<std::string> ids() const;
};

class TagIndex {
public:
    TagIndex() = default;

    TagIndex(const TagIndex&) = delete;
    TagIndex& operator=(const TagIndex&) = delete;
    TagIndex(TagIndex&&) = delete;
    TagIndex& operator=(TagIndex&&) = delete;

    // The type registry type atoms resolve against (file 05 stand-in).
    TypeRegistry& types() noexcept { return types_; }
    const TypeRegistry& types() const noexcept { return types_; }

    // --- Incremental maintenance (AVUI-TAG-013) ---
    // Apply on the UI thread; each call is one queue-transaction unit and
    // bumps the generation exactly once. `notify_mounted` registers the whole
    // subtree rooted at `root` (root order = document/overlay-stack order);
    // `notify_unmounted` removes it. Tag notifications mirror the node's own
    // mutation, which the caller performs in the same transaction. Tag
    // notifications for unmounted nodes are no-ops (no generation bump).
    void notify_mounted(const TaggableNode& root);
    void notify_unmounted(const TaggableNode& root);
    void notify_tag_added(const TaggableNode& node, const Tag& tag,
                          Provenance provenance);
    void notify_tag_removed(const TaggableNode& node, const Tag& tag,
                            Provenance provenance);

    // Queue-facing helpers: post the notify to Lane::Internal so the index
    // update applies under the runtime-queue transaction discipline of
    // AVUI-TAG-013. The referenced node must outlive the drain; destruction
    // of the index itself makes an already-queued callback inert.
    PostResult post_mounted(Queue& q, const TaggableNode& root);
    PostResult post_unmounted(Queue& q, const TaggableNode& root);
    PostResult post_tag_added(Queue& q, const TaggableNode& node, Tag tag,
                              Provenance provenance);
    PostResult post_tag_removed(Queue& q, const TaggableNode& node, Tag tag,
                                Provenance provenance);

    std::uint64_t generation() const noexcept { return generation_; }
    bool is_mounted(const TaggableNode& node) const;
    // ID lookup consumed by frozen-selection dangling checks. Returns only
    // currently mounted nodes.
    const TaggableNode* find(std::string_view id) const;
    std::size_t mounted_count() const noexcept { return by_node_.size(); }

    // Per-widget tag list with provenance (§9.3.1); nullptr when unmounted.
    const std::vector<TagAssignment>* assignments(const TaggableNode& node) const;

    // Exact-tag candidate count — maintained by the index, so the planner's
    // driving-term choice is free (§9.3.1, AVUI-TAG-014).
    std::size_t tag_cardinality(std::string_view normalized_tag) const;
    // Deterministic live registry projections used by the inspector/control
    // plane. Tags are normalized names; members follow document order.
    std::vector<std::string> tag_names() const;
    std::vector<const TaggableNode*>
    tag_members(std::string_view normalized_tag) const;

    // Evaluate a compiled matcher against the current generation; results in
    // deterministic document order (AVUI-DOM-008, AVUI-TAG-009).
    QueryResult query(const Matcher& matcher) const;

    // Global preorder rank at the current structural generation.
    std::optional<std::size_t> document_rank(const TaggableNode& node) const;

private:
    struct Planned { // one plannable term's candidate set
        std::vector<const TaggableNode*> candidates;
        std::string term;
    };

    void register_node(const TaggableNode& node);   // preorder mount walk
    void unregister_node(const TaggableNode& node); // preorder unmount walk
    void index_tag(const TaggableNode& node, const Tag& tag);
    void unindex_tag(const TaggableNode& node, const Tag& tag);

    // nullopt when the expression has no indexable positive term (state,
    // provenance, and negated terms are filter-only, §9.3.1).
    std::optional<Planned> plan_for(const Expr& expr) const;

    void ensure_order() const; // rebuilds the preorder rank cache when dirty
    std::size_t rank_of(const TaggableNode& node) const;

    TypeRegistry types_;

    std::vector<const TaggableNode*> roots_; // mount order = document order
    std::unordered_map<const TaggableNode*, std::vector<TagAssignment>> by_node_;
    std::unordered_map<std::string, std::vector<const TaggableNode*>> by_tag_;
    std::unordered_map<std::string, std::vector<std::string>> ns_members_; // ns → tags
    std::unordered_map<std::string, const TaggableNode*> by_id_;   // file 02 stand-in
    std::unordered_map<std::string, std::vector<const TaggableNode*>> by_type_; // file 05 stand-in
    std::uint64_t generation_ = 0;

    mutable bool order_dirty_ = true;
    mutable std::vector<const TaggableNode*> doc_order_;
    mutable std::unordered_map<const TaggableNode*, std::size_t> rank_;
    // Queue callbacks must become inert before any other member is destroyed.
    // Declared last so its weak observers expire first during destruction.
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::tags

// Live tag index implementation — file 08 §9.3 (AVUI-TAG-013/014/015).
// See the header for structure notes and the M2a ranking interpretation.

#include <avui/tags/index.hpp>

#include <algorithm>
#include <set>
#include <utility>

namespace avui::tags {

// --- QueryPlan diagnostics (AVUI-TAG-015) ---

nlohmann::json QueryPlan::to_json() const {
    nlohmann::json terms = nlohmann::json::array();
    for (const auto& [term, count] : term_candidates)
        terms.push_back({{"term", term}, {"candidates", count}});
    return nlohmann::json{
        {"driving_term", driving_term.empty() ? nlohmann::json(nullptr)
                                              : nlohmann::json(driving_term)},
        {"generation", generation},
        {"residual_filters", residual_filters},
        {"result_count", result_count},
        {"term_candidates", std::move(terms)},
        {"tree_scan_fallback", tree_scan_fallback},
    };
}

std::vector<std::string> QueryResult::ids() const {
    std::vector<std::string> out;
    out.reserve(nodes.size());
    for (const TaggableNode* n : nodes)
        out.emplace_back(n->id());
    return out;
}

// --- incremental maintenance (AVUI-TAG-013) ---

void TagIndex::index_tag(const TaggableNode& node, const Tag& tag) {
    std::vector<const TaggableNode*>& holders = by_tag_[tag.text()];
    if (std::find(holders.begin(), holders.end(), &node) == holders.end()) {
        holders.push_back(&node);
        if (!tag.bare()) {
            // Namespace map: namespace → member tags (§9.3.1), so prefix
            // queries are index-driven rather than scanning.
            std::vector<std::string>& members =
                ns_members_[std::string(tag.ns())];
            if (std::find(members.begin(), members.end(), tag.text()) ==
                members.end())
                members.push_back(tag.text());
        }
    }
}

void TagIndex::unindex_tag(const TaggableNode& node, const Tag& tag) {
    const auto it = by_tag_.find(tag.text());
    if (it == by_tag_.end())
        return;
    std::vector<const TaggableNode*>& holders = it->second;
    holders.erase(std::remove(holders.begin(), holders.end(), &node),
                  holders.end());
    if (holders.empty()) {
        by_tag_.erase(it);
        if (!tag.bare()) {
            const auto ns_it = ns_members_.find(std::string(tag.ns()));
            if (ns_it != ns_members_.end()) {
                std::vector<std::string>& members = ns_it->second;
                members.erase(
                    std::remove(members.begin(), members.end(), tag.text()),
                    members.end());
                if (members.empty())
                    ns_members_.erase(ns_it);
            }
        }
    }
}

void TagIndex::register_node(const TaggableNode& node) {
    by_node_[&node] = node.tag_assignments();
    // ID index stand-in (file 02 §3.3.1); uniqueness itself is enforced at
    // mount by the Application per AVUI-DOM-006.
    by_id_[std::string(node.id())] = &node;
    // Per-registered-type membership stand-in (file 05, AVUI-WID-002).
    by_type_[std::string(node.type_name())].push_back(&node);
    for (const TagAssignment& as : node.tag_assignments())
        index_tag(node, as.tag);
    for (std::size_t i = 0; i < node.child_count(); ++i)
        register_node(*node.child(i));
}

void TagIndex::unregister_node(const TaggableNode& node) {
    const auto it = by_node_.find(&node);
    if (it == by_node_.end())
        return;
    std::set<std::string> distinct_tags;
    for (const TagAssignment& as : it->second)
        distinct_tags.insert(as.tag.text());
    for (const std::string& t : distinct_tags)
        unindex_tag(node, Tag::parse(t));
    by_node_.erase(it);
    by_id_.erase(std::string(node.id()));
    const auto type_it = by_type_.find(std::string(node.type_name()));
    if (type_it != by_type_.end()) {
        std::vector<const TaggableNode*>& v = type_it->second;
        v.erase(std::remove(v.begin(), v.end(), &node), v.end());
        if (v.empty())
            by_type_.erase(type_it);
    }
    for (std::size_t i = 0; i < node.child_count(); ++i)
        unregister_node(*node.child(i));
}

void TagIndex::notify_mounted(const TaggableNode& root) {
    if (by_node_.find(&root) != by_node_.end())
        return; // already mounted; idempotent no-op
    if (root.parent() == nullptr)
        roots_.push_back(&root);
    register_node(root);
    order_dirty_ = true;
    ++generation_; // exactly one bump per transaction (AVUI-TAG-013)
}

void TagIndex::notify_unmounted(const TaggableNode& root) {
    if (by_node_.find(&root) == by_node_.end())
        return;
    if (root.parent() == nullptr)
        roots_.erase(std::remove(roots_.begin(), roots_.end(), &root),
                     roots_.end());
    unregister_node(root);
    order_dirty_ = true;
    ++generation_;
}

void TagIndex::notify_tag_added(const TaggableNode& node, const Tag& tag,
                                Provenance provenance) {
    const auto it = by_node_.find(&node);
    if (it == by_node_.end())
        return; // unmounted node: no-op, no generation bump
    it->second.push_back(TagAssignment{tag, provenance});
    index_tag(node, tag);
    ++generation_;
}

void TagIndex::notify_tag_removed(const TaggableNode& node, const Tag& tag,
                                  Provenance provenance) {
    const auto it = by_node_.find(&node);
    if (it == by_node_.end())
        return;
    std::vector<TagAssignment>& list = it->second;
    const auto pos =
        std::find(list.begin(), list.end(), TagAssignment{tag, provenance});
    if (pos == list.end())
        return;
    list.erase(pos); // removal by one authority removes only its own
                     // assignment (AVUI-TAG-005)
    const bool still_held =
        std::any_of(list.begin(), list.end(), [&](const TagAssignment& as) {
            return as.tag == tag;
        });
    if (!still_held)
        unindex_tag(node, tag);
    ++generation_;
}

// --- queue-facing helpers (AVUI-TAG-013) ---

namespace {

PostResult post_notify(Queue& q, std::function<void()> fn) {
    Message m;
    m.lane = Lane::Internal; // structural/tag mutations are internal work
    m.fn = std::move(fn);
    return q.post(std::move(m));
}

} // namespace

PostResult TagIndex::post_mounted(Queue& q, const TaggableNode& root) {
    std::weak_ptr<int> alive = alive_;
    return post_notify(q, [this, alive = std::move(alive), &root] {
        if (alive.lock()) {
            notify_mounted(root);
        }
    });
}

PostResult TagIndex::post_unmounted(Queue& q, const TaggableNode& root) {
    std::weak_ptr<int> alive = alive_;
    return post_notify(q, [this, alive = std::move(alive), &root] {
        if (alive.lock()) {
            notify_unmounted(root);
        }
    });
}

PostResult TagIndex::post_tag_added(Queue& q, const TaggableNode& node,
                                    Tag tag, Provenance provenance) {
    std::weak_ptr<int> alive = alive_;
    return post_notify(q, [this, alive = std::move(alive), &node,
                           tag = std::move(tag), provenance] {
        if (alive.lock()) {
            notify_tag_added(node, tag, provenance);
        }
    });
}

PostResult TagIndex::post_tag_removed(Queue& q, const TaggableNode& node,
                                      Tag tag, Provenance provenance) {
    std::weak_ptr<int> alive = alive_;
    return post_notify(q, [this, alive = std::move(alive), &node,
                           tag = std::move(tag), provenance] {
        if (alive.lock()) {
            notify_tag_removed(node, tag, provenance);
        }
    });
}

// --- inspection ---

bool TagIndex::is_mounted(const TaggableNode& node) const {
    return by_node_.find(&node) != by_node_.end();
}

const TaggableNode* TagIndex::find(std::string_view id) const {
    const auto it = by_id_.find(std::string(id));
    return it == by_id_.end() ? nullptr : it->second;
}

const std::vector<TagAssignment>*
TagIndex::assignments(const TaggableNode& node) const {
    const auto it = by_node_.find(&node);
    return it == by_node_.end() ? nullptr : &it->second;
}

std::size_t TagIndex::tag_cardinality(std::string_view normalized_tag) const {
    const auto it = by_tag_.find(std::string(normalized_tag));
    return it == by_tag_.end() ? 0 : it->second.size();
}

std::vector<std::string> TagIndex::tag_names() const {
    std::vector<std::string> result;
    result.reserve(by_tag_.size());
    for (const auto& [name, ignored] : by_tag_) {
        (void)ignored;
        result.push_back(name);
    }
    std::sort(result.begin(), result.end());
    return result;
}

std::vector<const TaggableNode*>
TagIndex::tag_members(std::string_view normalized_tag) const {
    const auto found = by_tag_.find(std::string(normalized_tag));
    if (found == by_tag_.end()) {
        return {};
    }
    ensure_order();
    std::vector<const TaggableNode*> result = found->second;
    std::sort(result.begin(), result.end(), [this](const TaggableNode* left,
                                                   const TaggableNode* right) {
        return rank_of(*left) < rank_of(*right);
    });
    return result;
}

// --- document order (AVUI-DOM-008) ---

void TagIndex::ensure_order() const {
    if (!order_dirty_)
        return;
    doc_order_.clear();
    rank_.clear();
    // Preorder traversal of the mounted roots; root order (= overlay-stack
    // order) is mount order.
    std::vector<const TaggableNode*> stack;
    for (const TaggableNode* root : roots_) {
        stack.push_back(root);
        while (!stack.empty()) {
            const TaggableNode* n = stack.back();
            stack.pop_back();
            rank_[n] = doc_order_.size();
            doc_order_.push_back(n);
            for (std::size_t i = n->child_count(); i-- > 0;)
                stack.push_back(n->child(i));
        }
    }
    order_dirty_ = false;
}

std::size_t TagIndex::rank_of(const TaggableNode& node) const {
    const auto it = rank_.find(&node);
    return it == rank_.end() ? ~std::size_t{0} : it->second;
}

std::optional<std::size_t>
TagIndex::document_rank(const TaggableNode& node) const {
    ensure_order();
    const auto it = rank_.find(&node);
    if (it == rank_.end())
        return std::nullopt;
    return it->second;
}

// --- query planning (AVUI-TAG-014) ---

std::optional<TagIndex::Planned> TagIndex::plan_for(const Expr& expr) const {
    switch (expr.kind) {
    case Expr::Kind::Atom: {
        const Atom& a = expr.atom;
        Planned p;
        p.term = describe(a);
        switch (a.kind) {
        case AtomKind::Tag: {
            const auto it = by_tag_.find(a.value);
            if (it != by_tag_.end())
                p.candidates = it->second; // expected O(1) lookup
            return p;
        }
        case AtomKind::Prefix: {
            // Namespace-index served (AVUI-TAG-014): cost proportional to
            // the namespace's membership.
            const auto it = ns_members_.find(a.value);
            if (it != ns_members_.end()) {
                for (const std::string& member : it->second) {
                    const auto holders = by_tag_.find(member);
                    if (holders != by_tag_.end())
                        p.candidates.insert(p.candidates.end(),
                                            holders->second.begin(),
                                            holders->second.end());
                }
                std::sort(p.candidates.begin(), p.candidates.end());
                p.candidates.erase(
                    std::unique(p.candidates.begin(), p.candidates.end()),
                    p.candidates.end());
            }
            return p;
        }
        case AtomKind::Id: {
            const auto it = by_id_.find(a.value);
            if (it != by_id_.end())
                p.candidates.push_back(it->second);
            return p;
        }
        case AtomKind::Type: {
            if (a.type_known) {
                const auto it = by_type_.find(a.value);
                if (it != by_type_.end())
                    p.candidates = it->second;
            }
            return p; // unknown type: empty candidate set, matches nothing
        }
        case AtomKind::Any:
            p.candidates = doc_order_; // requires ensure_order() (query does)
            return p;
        case AtomKind::State:
        case AtomKind::From:
            return std::nullopt; // filter-only (§9.3.1)
        }
        return std::nullopt;
    }
    case Expr::Kind::Not:
        return std::nullopt; // negated terms are filter-only (§9.3.1)
    case Expr::Kind::And: {
        // Driving term: the indexable AND-member with the smallest known
        // candidate count; counts are maintained by the index, so the choice
        // is free (AVUI-TAG-014).
        std::optional<Planned> best;
        for (const Expr& child : expr.children) {
            std::optional<Planned> p = plan_for(child);
            if (p && (!best || p->candidates.size() < best->candidates.size()))
                best = std::move(p);
        }
        return best;
    }
    case Expr::Kind::Or: {
        // Union of per-branch driving sets; if any branch has no indexable
        // positive term, the whole query falls back to a tree scan.
        Planned p;
        p.term = "or(";
        bool first = true;
        for (const Expr& child : expr.children) {
            std::optional<Planned> branch = plan_for(child);
            if (!branch)
                return std::nullopt;
            if (!first)
                p.term += ',';
            p.term += branch->term;
            first = false;
            p.candidates.insert(p.candidates.end(), branch->candidates.begin(),
                                branch->candidates.end());
        }
        p.term += ')';
        std::sort(p.candidates.begin(), p.candidates.end());
        p.candidates.erase(
            std::unique(p.candidates.begin(), p.candidates.end()),
            p.candidates.end());
        return p;
    }
    }
    return std::nullopt;
}

QueryResult TagIndex::query(const Matcher& matcher) const {
    ensure_order();
    QueryResult r;
    r.plan.generation = generation_;

    const Expr& root = matcher.root();
    std::vector<const TaggableNode*> candidates;

    if (root.kind == Expr::Kind::And) {
        // Per-term diagnostics at the top level (AVUI-TAG-015).
        std::vector<std::optional<Planned>> planned(root.children.size());
        std::optional<std::size_t> best_idx;
        for (std::size_t i = 0; i < root.children.size(); ++i) {
            planned[i] = plan_for(root.children[i]);
            if (!planned[i])
                continue;
            r.plan.term_candidates.emplace_back(planned[i]->term,
                                                planned[i]->candidates.size());
            if (!best_idx || planned[i]->candidates.size() <
                                 planned[*best_idx]->candidates.size())
                best_idx = i;
        }
        if (best_idx) {
            r.plan.driving_term = planned[*best_idx]->term;
            candidates = std::move(planned[*best_idx]->candidates);
            for (std::size_t i = 0; i < root.children.size(); ++i)
                if (i != *best_idx)
                    r.plan.residual_filters.push_back(describe(root.children[i]));
        } else {
            r.plan.tree_scan_fallback = true; // documented fallback (§9.3.1)
            candidates = doc_order_;
            for (const Expr& child : root.children)
                r.plan.residual_filters.push_back(describe(child));
        }
    } else if (std::optional<Planned> p = plan_for(root)) {
        r.plan.driving_term = p->term;
        r.plan.term_candidates.emplace_back(p->term, p->candidates.size());
        candidates = std::move(p->candidates);
    } else {
        r.plan.tree_scan_fallback = true;
        candidates = doc_order_;
        r.plan.residual_filters.push_back(describe(root));
    }

    // Residuals are evaluated by the full compiled matcher per candidate —
    // cost is bounded by the driving term's candidate count plus result
    // size, not the tree size (AVUI-TAG-014), except on the named fallback.
    std::vector<const TaggableNode*> survivors;
    for (const TaggableNode* n : candidates)
        if (matcher.matches(*n))
            survivors.push_back(n);

    // Document-order emission (AVUI-DOM-008): sort by preorder rank; no
    // final global sort is needed beyond ranking the survivors.
    std::sort(survivors.begin(), survivors.end(),
              [this](const TaggableNode* a, const TaggableNode* b) {
                  return rank_of(*a) < rank_of(*b);
              });
    r.nodes = std::move(survivors);
    r.plan.result_count = r.nodes.size();
    return r;
}

} // namespace avui::tags

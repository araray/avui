// Shared mock TaggableNode tree for the tags tests — the M2a stand-in for
// the M3 Widget. Also hosts the canonical fixture tree consumed by the
// selector conformance corpus (data/selector_corpus.jsonl) and the index
// tests, plus the AVUI-TAG-013 queue-transaction mutation helpers.
#pragma once

#include <cstddef>
#include <functional>
#include <memory>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/tags/index.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/tags/tag.hpp>

namespace avui::tags::test {

class MockNode : public TaggableNode {
public:
    MockNode(std::string id, std::string type_name)
        : id_(std::move(id)), type_(std::move(type_name)) {}

    MockNode& add_child(std::unique_ptr<MockNode> child) {
        child->parent_ = this;
        children_.push_back(std::move(child));
        return *children_.back();
    }

    void assign(const Tag& tag, Provenance p) {
        assignments_.push_back(TagAssignment{tag, p});
    }
    void assign(std::string_view raw, Provenance p) {
        assign(Tag::parse(raw), p);
    }
    bool unassign(const Tag& tag, Provenance p) {
        const auto it = std::find(assignments_.begin(), assignments_.end(),
                                  TagAssignment{tag, p});
        if (it == assignments_.end())
            return false;
        assignments_.erase(it);
        return true;
    }
    void set_pseudo_state(std::string name) { states_.insert(std::move(name)); }

    // TaggableNode
    std::string_view id() const override { return id_; }
    std::string_view type_name() const override { return type_; }
    const std::vector<TagAssignment>& tag_assignments() const override {
        return assignments_;
    }
    bool pseudo_state(std::string_view name) const override {
        return states_.count(std::string(name)) != 0;
    }
    const TaggableNode* parent() const override { return parent_; }
    std::size_t child_count() const override { return children_.size(); }
    const TaggableNode* child(std::size_t i) const override {
        return children_[i].get();
    }

private:
    std::string id_;
    std::string type_;
    MockNode* parent_ = nullptr;
    std::vector<std::unique_ptr<MockNode>> children_;
    std::vector<TagAssignment> assignments_;
    std::set<std::string> states_;
};

// Preorder walk of a forest — the reference document order (AVUI-DOM-008)
// used by the corpus driver and the determinism tests.
inline std::vector<const MockNode*>
preorder(const std::vector<const MockNode*>& roots) {
    std::vector<const MockNode*> out;
    const std::function<void(const MockNode*)> walk = [&](const MockNode* n) {
        out.push_back(n);
        for (std::size_t i = 0; i < n->child_count(); ++i)
            walk(static_cast<const MockNode*>(n->child(i)));
    };
    for (const MockNode* r : roots)
        walk(r);
    return out;
}

// The canonical fixture tree shared by the conformance corpus and the index
// tests. Document order:
//   root, header, main, metrics, alerts, refresh, help, footer,
//   overlay-root, confirm
struct Fixture {
    std::unique_ptr<MockNode> tree;    // "root"
    std::unique_ptr<MockNode> overlay; // "overlay-root" (second mounted root)
    TypeRegistry types;                // file 05 stand-in

    std::vector<const MockNode*> roots() const {
        return {tree.get(), overlay.get()};
    }
    std::vector<const MockNode*> doc_order() const { return preorder(roots()); }

    MockNode* find(std::string_view id) const {
        for (const MockNode* n : doc_order())
            if (n->id() == id)
                return const_cast<MockNode*>(n);
        return nullptr;
    }
};

inline Fixture make_fixture() {
    Fixture f;
    for (const char* t : {"View", "Label", "Table", "Button", "Dialog"})
        f.types.register_type(t);

    f.tree = std::make_unique<MockNode>("root", "View");
    MockNode& header = f.tree->add_child(std::make_unique<MockNode>("header", "Label"));
    header.assign("prod", Provenance::Config);

    MockNode& main = f.tree->add_child(std::make_unique<MockNode>("main", "View"));

    MockNode& metrics = main.add_child(std::make_unique<MockNode>("metrics", "Table"));
    metrics.assign("prod", Provenance::Config);
    metrics.assign("metrics", Provenance::Code);
    metrics.assign("agent:planner", Provenance::Plugin);
    metrics.set_pseudo_state("loading");

    MockNode& alerts = main.add_child(std::make_unique<MockNode>("alerts", "Table"));
    alerts.assign("prod", Provenance::Config);
    alerts.assign("alerts", Provenance::Code);
    alerts.assign("deprecated", Provenance::Theme);

    MockNode& refresh = main.add_child(std::make_unique<MockNode>("refresh", "Button"));
    refresh.assign("prod", Provenance::Plugin);
    refresh.set_pseudo_state("disabled");

    main.add_child(std::make_unique<MockNode>("help", "Button")); // no tags

    MockNode& footer = f.tree->add_child(std::make_unique<MockNode>("footer", "Label"));
    footer.assign("os:linux", Provenance::Code);

    f.overlay = std::make_unique<MockNode>("overlay-root", "Dialog");
    MockNode& confirm = f.overlay->add_child(std::make_unique<MockNode>("confirm", "Button"));
    confirm.assign("prod", Provenance::Config);
    confirm.set_pseudo_state("pressed");

    return f;
}

// --- AVUI-TAG-013 queue-transaction pattern: the node mutation and the
// index update ride in ONE queue message, so the index can never observe
// the mutation late. Tests drain the queue manually.

inline PostResult apply_tag_added(Queue& q, TagIndex& index, MockNode& node,
                                  Tag tag, Provenance provenance) {
    Message m;
    m.lane = Lane::Internal;
    m.fn = [&node, &index, tag = std::move(tag), provenance] {
        node.assign(tag, provenance);
        index.notify_tag_added(node, tag, provenance);
    };
    return q.post(std::move(m));
}

inline PostResult apply_tag_removed(Queue& q, TagIndex& index, MockNode& node,
                                    Tag tag, Provenance provenance) {
    Message m;
    m.lane = Lane::Internal;
    m.fn = [&node, &index, tag = std::move(tag), provenance] {
        node.unassign(tag, provenance);
        index.notify_tag_removed(node, tag, provenance);
    };
    return q.post(std::move(m));
}

} // namespace avui::tags::test

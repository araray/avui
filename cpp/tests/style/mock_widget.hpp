// Shared mock node for the style tests — implements the M2a TaggableNode
// contract plus the M2b style accessors (instance style, freshness
// projection). The M3 Widget will implement the same surface for real.
#pragma once

#include <cstddef>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/style/tokens.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/tags/tag.hpp>

namespace avui::style::test {

class MockWidget : public tags::TaggableNode {
public:
    MockWidget(std::string id, std::string type_name)
        : id_(std::move(id)), type_(std::move(type_name)) {}

    MockWidget& add_child(std::unique_ptr<MockWidget> child) {
        child->parent_ = this;
        children_.push_back(std::move(child));
        return *children_.back();
    }

    void assign(std::string_view raw) {
        assignments_.push_back(
            tags::TagAssignment{tags::Tag::parse(raw), tags::Provenance::Code});
    }
    void set_state(std::string name) { states_.insert(std::move(name)); }
    void clear_state(std::string_view name) { states_.erase(std::string(name)); }
    void set_instance_style(Style s) { instance_ = s; }
    void set_stale(bool v) { stale_ = v; }

    // TaggableNode
    std::string_view id() const override { return id_; }
    std::string_view type_name() const override { return type_; }
    const std::vector<tags::TagAssignment>& tag_assignments() const override {
        return assignments_;
    }
    bool pseudo_state(std::string_view name) const override {
        return states_.count(std::string(name)) != 0;
    }
    const tags::TaggableNode* parent() const override { return parent_; }
    std::size_t child_count() const override { return children_.size(); }
    const tags::TaggableNode* child(std::size_t i) const override {
        return children_[i].get();
    }
    const Style* instance_style() const override {
        return instance_ ? &*instance_ : nullptr;
    }
    bool stale() const override { return stale_; }

private:
    std::string id_;
    std::string type_;
    MockWidget* parent_ = nullptr;
    std::vector<std::unique_ptr<MockWidget>> children_;
    std::vector<tags::TagAssignment> assignments_;
    std::set<std::string> states_;
    std::optional<Style> instance_;
    bool stale_ = false;
};

inline StylePatch concrete_fg(Color c) {
    StylePatch p;
    p.fg = ColorRef{c, std::nullopt};
    return p;
}

} // namespace avui::style::test

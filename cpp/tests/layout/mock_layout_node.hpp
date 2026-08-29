// Shared mock LayoutNode tree for the layout tests — the M2c stand-in for
// the M3 Widget. MockLeaf is a scripted-intrinsic leaf; MockContainer
// delegates measure/arrange to one of the Table 5.6 core-1.0 policies.
#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <variant>
#include <vector>

#include <avui/layout/containers.hpp>
#include <avui/layout/node.hpp>

namespace avui::layout::test {

class MockLeaf : public LayoutNode {
public:
    MockLeaf(std::string id, Size intrinsic)
        : id_(std::move(id)), intrinsic_(intrinsic) {}

    // Scripted intrinsic measurement (default: the intrinsic clamped to the
    // available extent per axis). Used to engineer oscillation/feedback.
    std::function<Size(Size available, const MockLeaf& self)> measure_fn;

    Visibility visibility_ = Visibility::VISIBLE;
    BoxModel box;
    OverflowPolicy policy_x = OverflowPolicy::Clip;
    OverflowPolicy policy_y = OverflowPolicy::Clip;
    EllipsisPlacement placement = EllipsisPlacement::End;
    std::string source;

    // LayoutNode
    std::string_view id() const override { return id_; }
    Visibility visibility() const override { return visibility_; }
    Size measure(LayoutContext&, Size available) override {
        last_constraint = available;
        measured_ = measure_fn ? measure_fn(available, *this)
                               : Size{std::min(intrinsic_.width, available.width),
                                      std::min(intrinsic_.height, available.height)};
        return measured_;
    }
    void arrange(LayoutContext&, Rect frame) override {
        arranged_ = frame;
        const BoxRects b = resolve_box(frame, box);
        content_ = b.content;
        collapsed_ = b.collapsed;
    }
    Size measured_size() const override { return measured_; }
    Rect arranged_rect() const override { return arranged_; }
    std::size_t child_count() const override { return 0; }
    LayoutNode* child(std::size_t) override { return nullptr; }
    const BoxModel& box_model() const override { return box; }
    OverflowPolicy overflow_policy(Axis a) const override {
        return a == Axis::Horizontal ? policy_x : policy_y;
    }
    EllipsisPlacement ellipsis_placement() const override { return placement; }
    bool collapsed() const override { return collapsed_; }
    std::string_view source_location() const override { return source; }

    Size last_constraint{};
    Rect content() const { return content_; }

private:
    std::string id_;
    Size intrinsic_;
    Size measured_{};
    Rect arranged_{};
    Rect content_{};
    bool collapsed_ = false;
};

class MockContainer : public LayoutNode {
public:
    using Policy = std::variant<StackLayout, DockLayout, OverlayLayout,
                                ScrollLayout, FlexLayout, GridLayout,
                                FrameLayout, ViewStackLayout, SplitPaneLayout>;

    MockContainer(std::string id, Policy policy)
        : id_(std::move(id)), policy_(std::move(policy)) {}

    template <typename T>
    T& policy() {
        return std::get<T>(policy_);
    }

    MockLeaf& add_leaf(std::string id, Size intrinsic) {
        children_.push_back(
            std::make_unique<MockLeaf>(std::move(id), intrinsic));
        return static_cast<MockLeaf&>(*children_.back());
    }
    MockContainer& add_container(std::unique_ptr<MockContainer> c) {
        children_.push_back(std::move(c));
        return static_cast<MockContainer&>(*children_.back());
    }
    void children_push(std::unique_ptr<LayoutNode> c) {
        children_.push_back(std::move(c));
    }

    Visibility visibility_ = Visibility::VISIBLE;
    BoxModel box;

    // LayoutNode
    std::string_view id() const override { return id_; }
    Visibility visibility() const override { return visibility_; }
    Size measure(LayoutContext& ctx, Size available) override {
        measured_ = std::visit(
            [&](auto& p) { return p.measure(ctx, *this, available); }, policy_);
        return measured_;
    }
    void arrange(LayoutContext& ctx, Rect frame) override {
        arranged_ = frame;
        std::visit([&](auto& p) { p.arrange(ctx, *this, frame); }, policy_);
    }
    Size measured_size() const override { return measured_; }
    Rect arranged_rect() const override { return arranged_; }
    std::size_t child_count() const override { return children_.size(); }
    LayoutNode* child(std::size_t i) override { return children_[i].get(); }
    const BoxModel& box_model() const override { return box; }

private:
    std::string id_;
    Policy policy_;
    std::vector<std::unique_ptr<LayoutNode>> children_;
    Size measured_{};
    Rect arranged_{};
};

} // namespace avui::layout::test

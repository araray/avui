// Serializable semantic/accessibility projection of a live widget tree.
#pragma once

#include <string>
#include <string_view>

#include <nlohmann/json.hpp>

namespace avui {

class Widget;
class WidgetTree;

inline constexpr std::string_view kSemanticTreeSchema = "avui.semantic/v1";

// Read-only projection tracking one live view's widget tree
// (AVUI-A11Y-003/005). The projection owns no widget state.
class SemanticTree {
  public:
    explicit SemanticTree(const WidgetTree& tree);

    const std::string& address() const noexcept { return address_; }
    const std::string& view_address() const noexcept { return view_address_; }

    nlohmann::json snapshot() const;
    std::string serialize() const;

  private:
    nlohmann::json widget_node(const Widget& widget) const;

    const WidgetTree* tree_ = nullptr;
    std::string address_;
    std::string view_address_;
};

} // namespace avui

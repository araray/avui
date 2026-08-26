// Fixed style resolution chain implementation — file 04 §5.5.2
// (AVUI-STY-003).
#include <avui/style/resolve.hpp>

namespace avui::style {

bool overlay_holds(StateOverlay overlay, const tags::TaggableNode& node) {
    switch (overlay) {
    case StateOverlay::Disabled: return node.pseudo_state("disabled");
    case StateOverlay::Stale:    return node.stale(); // freshness projection
    case StateOverlay::Error:    return node.pseudo_state("error");
    case StateOverlay::Selected: return node.pseudo_state("selected");
    case StateOverlay::Focus:    return node.pseudo_state("focus");
    }
    return false;
}

Style resolve_base(const CompiledTheme& theme, const tags::TaggableNode& node) {
    // AVUI-STY-003 fixed chain; each stage merges field-wise, later wins.
    Style s = theme.defaults;                              // theme.defaults
    for (const auto& [selector, patch] : theme.class_rules) // class rules
        if (selector.matches(node))
            s = s.merge(patch);
    for (const auto& [selector, patch] : theme.tag_rules) // tag rules, decl order
        if (selector.matches(node))
            s = s.merge(patch);
    if (const Style* instance = node.instance_style())    // instance style
        s = s.merge(*instance);
    // State overlays in the fixed order disabled → stale → error →
    // selected → focus (enum declaration order IS the application order).
    for (std::size_t i = 0; i < kStateOverlayCount; ++i) {
        const auto overlay = static_cast<StateOverlay>(i);
        if (overlay_holds(overlay, node))
            s = s.merge(theme.overlays[i]);
    }
    return s;
}

Style resolve_part(const CompiledTheme& theme, const tags::TaggableNode& node,
                   std::string_view part) {
    // The part style derives from the node's resolved base; the class.part
    // tier then merges in declaration order (AVUI-STY-003).
    Style s = resolve_base(theme, node);
    for (const auto& rule : theme.class_part_rules)
        if (rule.part == part && rule.selector.matches(node))
            s = s.merge(rule.style);
    return s;
}

} // namespace avui::style

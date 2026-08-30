// Style resolution service implementation — file 04 §5.5.2 (AVUI-STY-003/
// 004/007, AVUI-STA-006).
#include <avui/style/engine.hpp>

#include <utility>

namespace avui::style {

StyleEngine::StyleEngine(CompiledTheme theme, backend::CapabilityProfile caps)
    : theme_(std::move(theme)), caps_(std::move(caps)) {}

Style StyleEngine::apply_motion_policy(Style style) const {
    if (reduced_motion_) {
        style.attrs = style.attrs.without(Attr::Blink);
    }
    return style;
}

const Style& StyleEngine::resolve(const tags::TaggableNode& node) {
    CacheEntry& entry = cache_[&node];
    if (entry.base_valid) {
        ++stats_.hits;
        return entry.base;
    }
    ++stats_.misses;
    // Resolve through the fixed chain (AVUI-STY-003), then degrade to the
    // capability profile's color level (AVUI-STY-004).
    entry.base = apply_motion_policy(
        degrade_style(resolve_base(theme_, node), effective_level()));
    entry.base_valid = true;
    return entry.base;
}

const Style& StyleEngine::resolve_part(const tags::TaggableNode& node,
                                       std::string_view part) {
    CacheEntry& entry = cache_[&node];
    const std::string key(part);
    auto it = entry.parts.find(key);
    if (it != entry.parts.end()) {
        ++stats_.hits;
        return it->second;
    }
    ++stats_.misses;
    Style s = apply_motion_policy(degrade_style(
        style::resolve_part(theme_, node, part), effective_level()));
    return entry.parts.emplace(std::move(key), std::move(s)).first->second;
}

void StyleEngine::erase_subtree(const tags::TaggableNode& node) {
    cache_.erase(&node);
    for (std::size_t i = 0; i < node.child_count(); ++i)
        erase_subtree(*node.child(i));
}

void StyleEngine::invalidate_state(const tags::TaggableNode& node) {
    // The node and its descendants: descendant selectors may carry
    // pseudo-states on ancestor compounds, so an ancestor's state change can
    // change descendant matches (AVUI-STA-006 explicit dependency).
    erase_subtree(node);
    ++stats_.subtree_invalidations;
}

void StyleEngine::invalidate_tree() {
    cache_.clear();
    ++stats_.full_invalidations;
}

void StyleEngine::set_capabilities(backend::CapabilityProfile caps) {
    caps_ = std::move(caps);
    cache_.clear(); // the degradation ladder re-runs (AVUI-STY-004)
    ++stats_.full_invalidations;
}

void StyleEngine::set_reduced_motion(bool on) {
    if (on == reduced_motion_) {
        return;
    }
    reduced_motion_ = on;
    cache_.clear();
    ++stats_.full_invalidations;
}

void StyleEngine::apply_theme_change(CompiledTheme theme, DamageSet* damage) {
    // Atomic style invalidation (AVUI-STY-007): swap theme + drop the style
    // cache + bump the epoch + full-frame damage. The backend's color-pair
    // cache drop (AVUI-BCK-012) keys off theme_epoch().
    theme_ = std::move(theme);
    cache_.clear();
    ++theme_epoch_;
    ++stats_.full_invalidations;
    if (damage)
        damage->promote_full();
}

PostResult StyleEngine::post_theme_change(Queue& queue, CompiledTheme theme,
                                          DamageSet* damage) {
    std::weak_ptr<int> alive = alive_;
    const std::weak_ptr<int> damage_alive =
        damage != nullptr ? damage->lifetime_token() : std::weak_ptr<int>{};
    Message m;
    m.lane = Lane::Internal;
    m.fn = [this, alive = std::move(alive), theme = std::move(theme),
            damage, damage_alive]() mutable {
        if (alive.lock()) {
            DamageSet* live_damage =
                damage != nullptr && !damage_alive.lock() ? nullptr : damage;
            apply_theme_change(std::move(theme), live_damage);
        }
    };
    return queue.post(std::move(m));
}

const GlyphSet& StyleEngine::glyphs(bool force_ascii) const {
    return select_glyph_set(theme_.glyph_sets, theme_.requested_glyph_set,
                            caps_, force_ascii);
}

StateIndicator StyleEngine::indicator(StateOverlay state,
                                      bool force_ascii) const {
    StateIndicator ind = theme_.indicators[static_cast<std::size_t>(state)];
    if (!ind.glyph) {
        const GlyphSet& g = glyphs(force_ascii);
        switch (state) {
        case StateOverlay::Error:    ind.glyph = g.error_mark; break;
        case StateOverlay::Stale:    ind.glyph = g.stale_mark; break;
        case StateOverlay::Selected: ind.glyph = g.selected_mark; break;
        case StateOverlay::Disabled: // attribute-only by default
        case StateOverlay::Focus:    // border-weight indicator
            break;
        }
    }
    if (reduced_motion_) {
        ind.attrs = ind.attrs.without(Attr::Blink);
    }
    return ind;
}

} // namespace avui::style

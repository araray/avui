// AVUI style resolution service — the style stage of the frame pipeline
// (file 04 §5.2.5 stage 2, "Style resolution"; AVUI-STY-003/004/007,
// AVUI-STA-006).
//
// Given the node tree (TaggableNode), a compiled theme, and the capability
// profile, the engine produces frozen resolved Styles per node. Results are
// cached with explicit invalidation dependencies (AVUI-STA-006):
//   - state change  → invalidate_state(node): the node and its descendants
//     (descendant selectors can carry pseudo-states on ancestor compounds,
//     so an ancestor's state change can change descendant matches);
//   - tree change   → invalidate_tree(): ancestor chains change;
//   - theme change  → the atomic swap of AVUI-STY-007;
//   - capability change → set_capabilities(): the degradation ladder
//     (AVUI-STY-004) and glyph-set selection (AVUI-STY-006) re-run.
//
// Theme scopes (AVUI-STY-012; file 11 §F6): a subtree may pin an alternate
// compiled theme (set_theme_scope); resolution then answers from the
// nearest scoped ancestor's theme, falling back to the global theme.
//
// Theme changes are one runtime-queue transaction (Lane::Internal): swap
// theme + drop the style cache + bump the theme epoch + promote the
// DamageSet to full frame, atomically from the pipeline's point of view
// (AVUI-STY-007 [DS:THEME-011]). The backend color-pair cache drop
// (AVUI-BCK-012) keys off the theme epoch at the backend.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <map>
#include <memory>
#include <string>
#include <string_view>
#include <unordered_map>

#include <avui/render/damage.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/style/resolve.hpp>

namespace avui::style {

// --- Theme scopes (AVUI-STY-012; file 11 §F6) ---
// Closed bounds: the scope registry is capped with visible overflow
// (drop-newest, diagnostic + counter), and the ancestor walk is
// depth-bounded so a malformed parent chain cannot spin.
inline constexpr std::size_t kMaxThemeScopes = 1024;
inline constexpr std::size_t kMaxThemeScopeDepth = 64;
inline constexpr std::size_t kMaxScopeOverflowDiagnostics = 64;

class StyleEngine {
public:
    StyleEngine(CompiledTheme theme, backend::CapabilityProfile caps);

    StyleEngine(const StyleEngine&) = delete;
    StyleEngine& operator=(const StyleEngine&) = delete;
    StyleEngine(StyleEngine&&) = delete;
    StyleEngine& operator=(StyleEngine&&) = delete;

    const CompiledTheme& theme() const noexcept { return theme_; }
    const backend::CapabilityProfile& capabilities() const noexcept {
        return caps_;
    }
    bool reduced_motion() const noexcept { return reduced_motion_; }
    // Bumped once per applied theme change (AVUI-STY-007); the pipeline and
    // backends key theme-dependent caches (e.g. the color-pair cache,
    // AVUI-BCK-012) off this epoch.
    std::uint64_t theme_epoch() const noexcept { return theme_epoch_; }

    // Frozen resolved style for the node (cached). The reference is stable
    // until the next invalidation touching the node.
    const Style& resolve(const tags::TaggableNode& node);
    const Style& resolve_part(const tags::TaggableNode& node,
                              std::string_view part);

    // --- explicit invalidation dependencies (AVUI-STA-006) ---
    void invalidate_state(const tags::TaggableNode& node); // node + subtree
    void invalidate_tree();
    void set_capabilities(backend::CapabilityProfile caps); // invalidates all
    // AVUI-TXT-007: blinking styles resolve steady while enabled. Changing
    // the preference drops the cache so base and part styles recompute.
    void set_reduced_motion(bool on);

    // --- atomic theme change (AVUI-STY-007) ---
    // Apply a compiled (validated) theme: swap, drop the style cache, bump
    // the theme epoch, and promote `damage` (when given) to full frame.
    // Callers obtain the CompiledTheme from compile_theme; a theme that
    // failed validation never reaches here, so the previous theme stays in
    // force (AVUI-CFG-022 analogue).
    void apply_theme_change(CompiledTheme theme, DamageSet* damage);
    // The same as one runtime-queue transaction (Lane::Internal) — the
    // production path (single-writer discipline, P-1). Destroying this
    // engine makes an accepted callback inert; a destroyed optional damage
    // target is skipped while the theme still applies to a live engine.
    PostResult post_theme_change(Queue& queue, CompiledTheme theme,
                                 DamageSet* damage);

    // --- theme scopes (AVUI-STY-012; file 11 §F6) ---
    // Pin (non-null) or release (null) a subtree's theme: writer-side. The
    // nearest scoped ancestor wins on resolution; releasing an unscoped
    // subtree is an inert no-op. Registry growth beyond kMaxThemeScopes
    // is refused drop-newest with a visible diagnostic and counter. Every
    // effective change invalidates the node's subtree and promotes
    // `damage` (when given) to full frame. The shared pointer is the
    // scope's identity: re-pinning the same theme object is a no-op.
    void set_theme_scope(const tags::TaggableNode& node,
                        std::shared_ptr<const CompiledTheme> theme,
                        DamageSet* damage = nullptr);
    // Registry-only removal for destruction; idempotent, no side effects.
    void release_theme_scope(const tags::TaggableNode& node);
    // The node's own scope registration, if any.
    std::shared_ptr<const CompiledTheme>
    theme_scope(const tags::TaggableNode& node) const;
    // Registered scope count (bounded by kMaxThemeScopes).
    std::size_t theme_scope_count() const noexcept {
        return theme_scopes_.size();
    }
    // The retained overflow diagnostics, most recent last (cap
    // kMaxScopeOverflowDiagnostics).
    const std::vector<Diagnostic>& scope_overflow_diagnostics() const {
        return scope_overflow_diagnostics_;
    }
    // The same as one runtime-queue transaction (Lane::Internal) — the
    // production path (single-writer discipline, P-1), with the STY-007
    // alive/damage token idiom: a destroyed engine makes an accepted
    // callback inert; a destroyed optional damage target is skipped.
    PostResult post_theme_scope_change(Queue& queue,
                                      const tags::TaggableNode& node,
                                      std::shared_ptr<const CompiledTheme> theme,
                                      DamageSet* damage = nullptr);
    // The global theme's token vocabulary (markup consumers, STY-012).
    const TokenTable& tokens() const noexcept { return theme_.tokens; }

    // Capability-gated glyph set of the current theme (AVUI-STY-006).
    const GlyphSet& glyphs(bool force_ascii = false) const;
    // The state's non-color indicator (AVUI-STY-005): the theme's indicator
    // with the glyph resolved against the selected glyph set's mark when the
    // theme did not spell one explicitly (error/stale/selected only).
    StateIndicator indicator(StateOverlay state, bool force_ascii = false) const;

    struct CacheStats {
        std::uint64_t hits = 0;
        std::uint64_t misses = 0;
        std::uint64_t subtree_invalidations = 0;
        std::uint64_t full_invalidations = 0;
        std::uint64_t scope_overflows = 0;
    };
    const CacheStats& stats() const noexcept { return stats_; }
    std::size_t cached_nodes() const noexcept { return cache_.size(); }

private:
    struct CacheEntry {
        Style base;
        bool base_valid = false;
        std::map<std::string, Style> parts;
    };

    // Effective level of the degradation ladder (AVUI-STY-004): NO_COLOR
    // yields mono. CLICOLOR_FORCE and --colors are discovery-layer inputs
    // already folded into the profile (M1b, §5.1.3).
    ColorLevel effective_level() const noexcept {
        return caps_.color.no_color ? ColorLevel::Mono : caps_.color.level;
    }

    void erase_subtree(const tags::TaggableNode& node);
    Style apply_motion_policy(Style style) const;
    // Nearest scoped ancestor's theme (STY-012 §F6), depth-bounded;
    // null when no ancestor holds a scope.
    const CompiledTheme* scoped_theme_for(const tags::TaggableNode& node) const;
    const CompiledTheme& theme_for(const tags::TaggableNode& node) const;
    void record_scope_overflow(const tags::TaggableNode& node);

    CompiledTheme theme_;
    backend::CapabilityProfile caps_;
    bool reduced_motion_ = false;
    std::uint64_t theme_epoch_ = 0;
    std::unordered_map<const tags::TaggableNode*, CacheEntry> cache_;
    CacheStats stats_;
    std::unordered_map<const tags::TaggableNode*,
                       std::shared_ptr<const CompiledTheme>>
        theme_scopes_;
    std::vector<Diagnostic> scope_overflow_diagnostics_;
    // Queue callbacks must become inert before any other member is destroyed.
    // Declared last so its weak observers expire first during destruction.
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::style

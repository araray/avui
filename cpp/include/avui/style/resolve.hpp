// AVUI fixed style resolution chain — file 04 §5.5.2 (AVUI-STY-003).
//
// The one authoritative cascade [DS:THEME-010, SRC-A §19.4]:
//   theme.defaults → theme class rules → theme class.part rules → theme tag
//   rules in declaration order → instance style → state overlays in the
//   fixed order disabled → stale → error → selected → focus.
// Later chain stages win field-wise (Style::merge, AVUI-STY-001); there is
// no specificity computation — declaration order replaces specificity wars.
// Pure functions: resolution is deterministic, so the inspector can answer
// "why this color" with a derivation, not a guess.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <string_view>

#include <avui/style/theme.hpp>

namespace avui::style {

// Which state overlay applies to a node right now: pseudo-state projections
// for disabled/error/selected/focus (closed set, file 04 §5.5.1) and the
// provider-freshness projection for stale (file 06 §7.6.5). Projections only
// — no new state storage (AVUI-STY-002).
bool overlay_holds(StateOverlay overlay, const tags::TaggableNode& node);

// Resolve the node's base style through the fixed chain (tiers 1, 2, 4, 5,
// 6 of AVUI-STY-003). Deterministic: same (theme, node) → identical Style.
Style resolve_base(const CompiledTheme& theme, const tags::TaggableNode& node);

// Resolve a named sub-target (part) of the node — the chain tier
// "class.part" of AVUI-STY-003. The part style derives from the node's
// resolved base, then matching class.part rules merge in declaration order.
// (Re-applying state overlays would be a merge-idempotent no-op.)
Style resolve_part(const CompiledTheme& theme, const tags::TaggableNode& node,
                   std::string_view part);

} // namespace avui::style

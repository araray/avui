// Debug-overlay render decorator (AVUI-OBS-005): projects a frame-local
// OverlayFrame onto a committed Canvas as ordinary styled cells, through the
// capability-aware degradation ladder and the accessibility rules.
//
// The decorator is a pure post-composition function: it reads the composed
// frame, writes overlay cells, and returns the count of overlay cells
// written. It never mutates layout or hit testing, never touches the diff
// base before the caller re-commits, and honors the closed presentation
// modes:
//
//   * `color` (default): overlay semantics carried by background color plus
//     glyph, per the capability profile's color level;
//   * `mono`: colors dropped; every overlay kind keeps its attribute set and
//     glyph so state stays distinguishable (AVUI-STY-005, AVUI-A11Y-007);
//   * `ascii`: glyphs degrade to the ASCII set; wide-character markers use
//     ASCII spellings (AVUI-STY-006, AVUI-I18N-004);
//   * `reduced_motion`: blink/animated overlay attributes render steady
//     (AVUI-A11Y-006 / AVUI-TXT-007).
//
// Disabled overlays write nothing: zero ordinary-output change while the
// feature is off is a precondition, so the decorator is only invoked by the
// caller when overlays are explicitly enabled.
//
// Parity contract with python/avui/observability/overlay_render.py: identical
// glyph tables, attribute assignments, degradation ladder, and composition
// discipline; goldens are shared through the headless corpus.
#pragma once

#include <cstdint>

#include <avui/backend/capabilities.hpp>
#include <avui/observability/overlay.hpp>
#include <avui/render/canvas.hpp>

namespace avui::observability {

// Closed presentation modes (§14.4.1 debug-overlay row + Table 15.17
// profiles: color, monochrome, ASCII).
enum class OverlayPresentation : std::uint8_t {
    Color, // full glyphs + background colors per the capability level
    Mono,  // colors dropped; attributes + glyphs carry the semantics
    Ascii, // ASCII glyph set; colors dropped
};

// Select the presentation for a capability profile: unicode.utf8 false or
// color level Mono forces the ASCII/mono degradations (AVUI-I18N-004,
// AVUI-STY-004). Deterministic.
OverlayPresentation overlay_presentation_for(
    const backend::CapabilityProfile &profile, OverlayPresentation requested);

// One overlay configuration: which kinds are drawn, and how. Explicit
// enablement lives here — an all-kinds-disabled configuration writes zero
// cells (the "zero ordinary-output change while disabled" gate).
struct OverlayConfig {
    bool layout_boxes = false;
    bool clip_rectangles = false;
    bool focusability = false;
    bool damaged_regions = false;
    bool repaint_heatmap = false;
    bool cell_width_anomalies = false;
    bool z_order = false;
    bool hit_test_targets = false;
    OverlayPresentation presentation = OverlayPresentation::Color;
    bool reduced_motion = false; // AVUI-A11Y-006: steady rendering

    bool any_enabled() const;
};

// Project `frame` onto `canvas` (the composed frame) as overlay cells.
// Returns the number of cells actually written. The frame's geometry must
// already be clamped to the canvas size (collectors do this).
std::uint64_t apply_overlays(Canvas &canvas, const OverlayFrame &frame,
                             const OverlayConfig &config,
                             const backend::CapabilityProfile &profile,
                             const OverlayRepaintWindow *heat = nullptr);

} // namespace avui::observability

// The debug-overlay signal of Table 14.20 (AVUI-OBS-005): the bounded,
// frame-local model behind the visual debug overlays.
//
// One `OverlayFrame` carries the frame-local geometry of the eight required
// overlay sets — layout boxes, clip rectangles, focusability/tab order,
// dirty/damaged regions, repaint-frequency heatmap, cell-width anomalies,
// z-order, and hit-test targets — in overlay coordinates (cell space).
// Retention is bounded and opt-in: a frame model retains only geometry
// (labels are bounded, sanitized names), never application payload text, and
// the whole record lives for exactly one frame (Table 14.20 "Frame-local; no
// retention").
//
// The repaint-frequency heatmap is a two-stage signal: per-cell frame-local
// repaint counts are collected every frame (bounded by the frame size), and
// the sliding `OverlayRepaintWindow` folds the last N frames into a
// per-cell heat level bounded by the window capacity. Overflow is visible:
// each frame's anomaly report carries a truncated-count, and heat levels
// saturate rather than grow unboundedly.
//
// Capability awareness and accessibility are projection concerns: the
// renderer consumes the frame plus the capability profile and degrades
// glyphs/colors per AVUI-STY-004/005/006, AVUI-A11Y-006/007 (reduced motion,
// non-color distinguishability), and AVUI-I18N-004 (ASCII degradation).
//
// Parity contract with python/avui/observability/overlay.py: identical
// overlay kinds and closed constants, identical per-cell model semantics,
// identical canonical JSON projection of the shared overlay corpus at
// tests/observability/avui_debug_overlay_v1.json.
#pragma once

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/geometry.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/cell.hpp>

namespace avui {

class Clock; // avui/runtime/scheduler.hpp

// Point needs a strict weak order for the per-cell repaint count map.
inline bool operator<(const Point &a, const Point &b) {
    if (a.y != b.y) {
        return a.y < b.y;
    }
    return a.x < b.x;
}

} // namespace avui

namespace avui::observability {

// The closed eight-kind overlay set (Table 14.20 debug-overlay row).
enum class OverlayKind : std::uint8_t {
    LayoutBoxes,
    ClipRectangles,
    Focusability,
    DamagedRegions,
    RepaintHeatmap,
    CellWidthAnomalies,
    ZOrder,
    HitTestTargets,
};

const char *to_string(OverlayKind kind) noexcept;
// Parse the closed data-form spellings: layout-boxes | clip-rectangles |
// focusability | damaged-regions | repaint-heatmap | cell-width-anomalies |
// z-order | hit-test-targets. Returns false on unknown text.
bool overlay_kind_from_string(std::string_view text, OverlayKind &out);

// Closed heat level for the repaint-frequency heatmap (bounded, saturating).
inline constexpr std::uint8_t kHeatLevelMax = 3;
// Cell-width anomaly reporting cap: a frame keeps at most this many anomaly
// reports; the remainder is counted in `width_anomalies_truncated`.
inline constexpr std::size_t kMaxAnomalyReportsPerFrame = 1024;
inline constexpr std::size_t kMaxOverlayLabelBytes = 64;
inline constexpr std::size_t kMaxNodesPerFrame = 4096;
inline constexpr std::size_t kDefaultRepaintWindowCapacity = 8;
inline constexpr std::size_t kMaxRepaintWindowCapacity = 240;

// One labeled rectangle in overlay coordinates. `label` is a bounded
// sanitized name (a stable widget ID, a tab index, or a z-order spelling);
// application payload text is never carried here.
struct OverlayRegion {
    Rect rect;
    std::string label;
    std::uint32_t depth = 0; // tree depth / z-order rank
};

// One focusability entry: the traversal position of a focusable node.
struct OverlayFocusEntry {
    Rect rect;
    std::string node_id;
    std::int32_t tab_index = 0;
    std::uint32_t traversal_position = 0;
    bool focused = false;
};

// One cell-width anomaly: a wide-grapheme lead (or an orphan continuation).
struct OverlayWidthAnomaly {
    Point at;
    std::uint8_t width = 0; // the cell's own width (2 lead, 0 orphan)
    bool orphan_continuation = false;
};

// One hit-test target with its composed-frame front-to-back rank.
struct OverlayHitTarget {
    Rect rect;
    std::string node_id;
    std::string address; // avui:// target address (bounded)
    std::uint32_t z_rank = 0;
};

// The frame-local overlay model. One instance is produced per committed
// frame while overlays are enabled; it is consumed by the renderer and
// dropped at the frame boundary (no retention).
struct OverlayFrame {
    Size size; // frame size in cells; all geometry is clamped to it
    std::vector<OverlayRegion> layout_boxes;
    std::vector<OverlayRegion> clip_rectangles;
    std::vector<OverlayFocusEntry> focus_entries;
    std::vector<Rect> damaged_regions; // clipped to the frame
    // Per-cell repaint counts for this frame (frame-local; sparse).
    std::map<Point, std::uint64_t> repaint_counts;
    std::vector<OverlayWidthAnomaly> width_anomalies;
    std::uint64_t width_anomalies_truncated = 0;
    std::vector<OverlayRegion> z_order_regions;
    std::vector<OverlayHitTarget> hit_targets;
    std::uint64_t seq = 0; // the committed frame's DisplayList sequence

    // Total retained regions/entries; bounded by kMaxNodesPerFrame per kind.
    std::size_t retained_count() const;
    // Clamp every stored rect to the frame; truncate over-bound collections
    // with visible counters. Called by the collector before publication.
    void clamp_and_bound(Size frame_size);
};

// Per-cell heatmap projection over a bounded sliding window of frames:
// `record(frame)` folds one frame-local count map (the oldest frame is
// evicted when the window is full, counted in `evicted`), and `level(point)`
// reduces the window to a closed 0..kHeatLevelMax level for the overlay
// renderer. All operations are deterministic; there is no clock dependence.
class OverlayRepaintWindow {
public:
    explicit OverlayRepaintWindow(
        std::size_t capacity = kDefaultRepaintWindowCapacity);

    std::size_t capacity() const { return capacity_; }
    std::uint64_t evicted() const { return evicted_; }
    std::size_t size() const { return frames_.size(); }
    // The per-cell counts of one retained frame (bounds-checked).
    const std::map<Point, std::uint64_t> &frame_counts(std::size_t index) const;

    // Fold one frame's per-cell counts. Returns the number of evicted frames.
    std::uint64_t record(const std::map<Point, std::uint64_t> &counts);
    // Bounded 0..kHeatLevelMax level at `point` over the window. Level 0
    // means "no repaint observed"; levels rise with the count of frames in
    // which the cell repainted, saturating at kHeatLevelMax.
    std::uint8_t level(Point point) const;
    void clear();

private:
    std::size_t capacity_;
    std::vector<std::map<Point, std::uint64_t>> frames_;
    std::uint64_t evicted_ = 0;
};

// --- collectors (frame-local, deterministic, side-effect-free) ---

// A node identity supplied by the collector: stable ID, tree depth, and
// arranged frame. The tree walk that produces these is the caller's.
struct OverlayNodeIdentity {
    std::string id;
    Rect frame;
    std::uint32_t depth = 0;
};

// Layout boxes: one region per arranged node, labeled with its stable ID.
void collect_layout_boxes(const std::vector<OverlayNodeIdentity> &nodes,
                          OverlayFrame &frame);

// Clip rectangles: the applied content clips of the arranged nodes.
void collect_clip_rectangles(
    const std::vector<std::pair<OverlayNodeIdentity, Rect>> &clips,
    OverlayFrame &frame);

// Focusability/tab order: traversal order arrives precomputed from the
// FocusManager (explicit tab_index ascending, then document order).
void collect_focusability(const std::vector<OverlayFocusEntry> &entries,
                          OverlayFrame &frame);

// Damaged regions: the frame's damage rectangles, clipped to the frame.
void collect_damaged_regions(const std::vector<Rect> &damage, Size frame_size,
                             OverlayFrame &frame);

// Cell-width anomalies: the wide/continuation cells of the committed canvas.
void collect_width_anomalies(const Canvas &canvas, OverlayFrame &frame);

// Z-order: regions in composed painting order (rank = mount/stack order).
void collect_z_order(const std::vector<OverlayRegion> &stacked,
                     OverlayFrame &frame);

// Hit-test targets: the resolved per-cell target of the frame's hit-test
// walk, deduplicated per node, keeping the first (highest) z-rank.
void collect_hit_targets(
    const std::vector<std::pair<OverlayNodeIdentity, std::uint32_t>> &targets,
    OverlayFrame &frame);

// --- canonical projection ---

// Deterministic JSON projection of one frame (closed members; sorted keys;
// integers only). Unknown overlay kinds are never emitted.
nlohmann::json overlay_frame_to_json(const OverlayFrame &frame);

// Deterministic JSON of a heat window snapshot (capacity, evicted count,
// per-cell levels over the closed bounding box of recorded points).
nlohmann::json overlay_repaint_window_to_json(const OverlayRepaintWindow &window);

} // namespace avui::observability

// AVUI render frame pipeline — the ten stages of §5.2.5 (AVUI-REN-007):
// invalidation -> style -> measure -> arrange -> paint -> overlay compose ->
// cursor/title -> diff -> commit -> metrics. Exactly one backend output
// transaction per frame; frames are produced only when damage is non-empty
// (idle = zero work, AVUI-REN-008) and frame frequency is bounded by
// `target_fps` (default 30, range [1, 120]).
//
// The pipeline lives in avui::render because it is the rendering-domain
// subject of AVUI-REN-007; it consumes only the avui::backend::Backend
// contract interface — no terminal I/O (AVUI-BCK-005). It is drivable
// entirely on a VirtualClock plus the headless backend for golden tests.
//
// `Paintable` is the stable minimal embedding/test boundary implemented by the
// full Widget contract. Style/layout wiring, the composition-time overlay
// stack (AVUI-REN-013), and focus-aware Widget cursor requests converge here.
// Structural mutations are queued and applied at the next frame boundary
// (AVUI-REN-009).
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/backend/backend.hpp>
#include <avui/layout/inspect.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/damage.hpp>
#include <avui/render/diff.hpp>
#include <avui/render/display_list.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::tags {
class TaggableNode;
}
namespace avui::layout {
class LayoutNode;
class LayoutEngine;
} // namespace avui::layout
namespace avui::style {
class StyleEngine;
} // namespace avui::style

namespace avui::render {

// Minimal paintable tree node used by direct embeddings and pipeline tests.
// The retained Widget implements this interface alongside its layout, event,
// and tag surfaces. measure() and paint() must be pure and idempotent
// (AVUI-REN-006); paint performs no backend I/O and no state mutation
// (AVUI-REN-004).
class Paintable {
  public:
    virtual ~Paintable() = default;

    // Bottom-up intrinsic measurement under constraints (stage 3).
    virtual Size measure(Size available) = 0;
    // Top-down final rect assignment (stage 4). Standalone roots receive the
    // viewport; retained trees distribute it through avui::layout policies.
    virtual void arrange(Rect final_rect) = 0;
    // Paint through a bounded Painter clipped to the terminal bounds. A full
    // Widget narrows this again to its bordered box and the complete ancestor
    // content chain before any extension callback runs (AVUI-REN-004).
    virtual void paint(Painter& painter) const = 0;

    // --- M2d pipeline wiring (style stage 2 / layout stages 3-4) ---
    // Dual-interface hooks: a node that also implements tags::TaggableNode
    // takes part in StyleEngine resolution (AVUI-STY-003); a tree rooted in
    // a layout::LayoutNode is measured/arranged by the LayoutEngine
    // (AVUI-LAY-009) instead of the legacy per-node viewport calls.
    // Defaults keep minimal direct Paintables valid. Widget implements both
    // hooks directly; retaining them preserves the small embedding boundary.
    virtual tags::TaggableNode* taggable_node() { return nullptr; }
    virtual layout::LayoutNode* layout_node() { return nullptr; }

    // Stage-7 requests (§5.2.8). Widget implementations expose only their
    // FocusManager-focused descendant's request; the pipeline then resolves
    // the highest unobscured overlay/base request and clips it to the
    // viewport (AVUI-REN-014). Legacy Paintables remain deterministic.
    virtual std::optional<Cursor> cursor_request() const {
        return std::nullopt;
    }
    virtual std::optional<std::string> title_request() const {
        return std::nullopt;
    }
};

struct PipelineConfig {
    // Render cap (AVUI-REN-008): default 30, valid range [1, 120].
    std::uint32_t target_fps = 30;
    static constexpr std::uint32_t kMinTargetFps = 1;
    static constexpr std::uint32_t kMaxTargetFps = 120;

    // Application-level too-small gate (§5.4.4, AVUI-LAY-007): when set and
    // the viewport falls below it (default constant 20x5 lives in
    // avui::layout::kDefaultMinSize), normal painting is suspended and a
    // centered too-small message is committed instead; recovery resumes
    // with a full frame. std::nullopt (default) keeps M1b behavior.
    std::optional<Size> min_size;

    // Development/conformance audit mode (AVUI-REN-004): the first paint
    // outside a painter's effective clip raises PaintError. Production keeps
    // the default clip-and-count behavior surfaced by FrameMetrics.
    bool strict_paint = false;
};

// One entry on the §5.2.8 overlay stack. Mount order is z-order low→high.
// Untouched cells in an overlay's private paint Canvas are transparent during
// composition; explicitly painted blanks are opaque. A modal entry merges its
// dim_style over every already-composed lower layer before its own content is
// applied. The non-color Dim default keeps modal state visible in mono.
struct OverlayOptions {
    bool modal = false;
    Style dim_style;

    OverlayOptions() { dim_style.attrs = dim_style.attrs.with(Attr::Dim); }
};

// Per-stage timings in milliseconds (stage 10, AVUI-REN-007). Measured with
// the pipeline's Clock — zero under a VirtualClock that does not advance
// during the frame, real milliseconds under SystemClock.
struct StageTimings {
    std::int64_t invalidation_ms = 0;
    std::int64_t style_ms = 0;
    std::int64_t measure_ms = 0;
    std::int64_t arrange_ms = 0;
    std::int64_t paint_ms = 0;
    std::int64_t compose_ms = 0;
    std::int64_t cursor_ms = 0;
    std::int64_t diff_ms = 0;
    std::int64_t commit_ms = 0;
    std::int64_t metrics_ms = 0;
};

// Per-frame metrics (§5.2.5 stage 10; the observability sink of file 13 is
// TODO(spec file 13)).
struct FrameMetrics {
    std::uint64_t seq = 0;   // DisplayList seq (application sequence domain)
    std::uint64_t epoch = 0; // geometry epoch
    StageTimings stages;
    std::size_t damage_rects = 0;
    std::int64_t damaged_area = 0;
    std::uint64_t cells_written = 0;   // cells emitted to the backend
    std::uint64_t painter_dropped = 0; // out-of-clip writes (AVUI-REN-004)
    std::size_t diff_runs = 0;
    std::size_t diff_moves = 0;
    bool commit_succeeded = false;
    // True when the frame carried the too-small fallback message instead of
    // normal painting (§5.4.4, AVUI-LAY-007; gated on PipelineConfig).
    bool too_small = false;
    // Layout settle-loop observability (AVUI-LAY-009/010) when a layout root
    // is wired; zero/false for the legacy per-node path.
    std::uint32_t layout_passes = 0;
    bool layout_oscillated = false;
};

class FramePipeline {
  public:
    FramePipeline(backend::Backend& backend, Clock& clock,
                  PipelineConfig config = {});

    FramePipeline(const FramePipeline&) = delete;
    FramePipeline& operator=(const FramePipeline&) = delete;

    // Wire the Application sequence domain (§5.2.2: DisplayList seq shares
    // one total order with queue messages and event records). Default: an
    // internal counter starting at 1 (tests without an Application).
    void set_sequence_source(std::function<std::uint64_t()> seq_source) {
        if (!seq_source) {
            throw std::invalid_argument("sequence source must be callable");
        }
        seq_source_ = std::move(seq_source);
    }

    // Structural mutations (AVUI-REN-009): queued and applied at the next
    // frame boundary, never between layout and commit. Base-root structural
    // changes conservatively promote full-frame damage; overlay removal uses
    // its last exact footprint (AVUI-REN-010/013).
    void mount(std::string id, std::unique_ptr<Paintable> node);
    // Overlay roots use the same structural boundary but paint into private
    // transparent layers composed low→high at stage 6 (AVUI-REN-013).
    void mount_overlay(std::string id, std::unique_ptr<Paintable> node,
                       OverlayOptions options = {});
    bool unmount(const std::string& id);

    // Non-owning mount for externally-owned trees (M3a: the WidgetTree owns
    // the widget tree; the pipeline observes it). A non-owned node is
    // dropped from the paint list synchronously on unmount — its lifetime
    // is external, so the pipeline must never retain a dangling pointer.
    // Structural damage accounting still applies at the frame boundary.
    void mount_ref(std::string id, Paintable* node);
    void mount_overlay_ref(std::string id, Paintable* node,
                           OverlayOptions options = {});

    // Paint-class invalidation in screen coordinates (stage 1 input).
    void invalidate(Rect r) { pending_damage_.add(r); }
    void invalidate_all() { pending_damage_.promote_full(); }
    // AVUI-TXT-007 projection for layout overflow decisions. Preference
    // edges repaint because marquee fallback geometry/presentation changes.
    bool reduced_motion() const noexcept { return reduced_motion_; }
    void set_reduced_motion(bool on) {
        if (on == reduced_motion_) {
            return;
        }
        reduced_motion_ = on;
        pending_damage_.promote_full();
    }
    bool damage_pending() const { return !pending_damage_.empty(); }
    // Runtime-loop scheduling seam: includes queued structural changes and
    // backend size changes, not only explicit DamageSet entries.
    bool work_pending() const;
    // Earliest monotonic time at which pending work may pass the FPS gate;
    // -1 means no frame work is pending.
    std::int64_t next_frame_deadline_ms() const;

    // One pipeline pass over the ten stages. Returns std::nullopt — with no
    // backend interaction — when idle (no damage, AVUI-REN-008) or when the
    // target_fps cap has not yet elapsed under the pipeline clock.
    std::optional<FrameMetrics> render_frame();

    // Lifecycle-only rendering seam. It bypasses the FPS gate while keeping
    // every ordinary pipeline stage and transaction invariant. Managed
    // suspension uses it to commit pending state before terminal release and
    // to complete the mandatory repair before RUNNING is restored.
    std::optional<FrameMetrics> render_frame_now();

    // The physical terminal contents are unknown after an external activity.
    // Forget the diff base, promote full damage, and make the next transaction
    // clear the viewport before replaying the complete frame.
    void request_full_repair();

    // Frame observer: invoked with the composed DisplayList after every
    // successful commit (the recording/replay hook, SRC-C N-35; golden
    // tests capture the DisplayList stream here).
    void set_frame_observer(std::function<void(const DisplayList&)> observer) {
        frame_observer_ = std::move(observer);
    }

    // --- M2d engine wiring (minimal; the real Widget contract lands in M3) ---

    // Style stage 2 (AVUI-STY-003): when set, every mounted Paintable with a
    // taggable_node() dual is resolved through the engine each frame (the
    // engine's cache makes unchanged nodes cheap); structural mutations
    // trigger invalidate_tree(). Nodes pull their resolved style in paint().
    void set_style_engine(style::StyleEngine* engine) {
        style_engine_ = engine;
    }

    // Layout stages 3/4 (AVUI-LAY-009): when set, measure/arrange run
    // through the LayoutEngine settle loop over `root` (whose nodes are the
    // layout_node() duals of the mounted Paintables) instead of the legacy
    // per-node full-viewport measure/arrange. The engine's own min_size gate
    // should be disabled (Config::min_size = std::nullopt) — the pipeline's
    // PipelineConfig::min_size owns the too-small fallback presentation.
    //
    // Root and engine attach and detach together (both null = detach).
    // Wiring a different pair — or detaching — resets the settle
    // bookkeeping (ran-once state and the inspection recorder) and promotes
    // full-frame damage so the new tree paints from scratch; re-asserting
    // the current pair is a no-op (Python parity, avui.render.pipeline).
    void set_layout_root(layout::LayoutNode* root,
                         layout::LayoutEngine* engine) {
        if ((root == nullptr) != (engine == nullptr)) {
            throw std::invalid_argument(
                "layout root and engine must be attached together");
        }
        if (root == layout_root_ && engine == layout_engine_) {
            return;
        }
        layout_root_ = root;
        layout_engine_ = engine;
        layout_ran_once_ = false;
        layout_recorder_.clear();
        pending_damage_.promote_full();
    }

    layout::LayoutNode* layout_root() const { return layout_root_; }
    layout::LayoutEngine* layout_engine() const { return layout_engine_; }

    // Compare-and-swap seam for reactive root swaps: applies the replacement
    // pair only when the current pair is exactly the expected one, so racing
    // writers never clobber each other's attach. The replacement pair is
    // validated by set_layout_root itself.
    bool replace_layout_root_if(layout::LayoutNode* expected_root,
                               layout::LayoutEngine* expected_engine,
                               layout::LayoutNode* replacement_root,
                               layout::LayoutEngine* replacement_engine) {
        if ((expected_root == nullptr) != (expected_engine == nullptr)) {
            throw std::invalid_argument(
                "expected layout root and engine must be paired");
        }
        if (layout_root_ != expected_root ||
            layout_engine_ != expected_engine) {
            return false;
        }
        set_layout_root(replacement_root, replacement_engine);
        return true;
    }

    const std::optional<FrameMetrics>& last_metrics() const {
        return last_metrics_;
    }
    // Final settle-pass derivations for the most recent frame. The recorder
    // is wired by the pipeline itself so tooling never re-runs layout with a
    // second, potentially divergent path (AVUI-LAY-010).
    const layout::LayoutRecorder& layout_recorder() const {
        return layout_recorder_;
    }
    std::uint64_t epoch() const { return epoch_; }
    std::uint64_t frames_committed() const { return frames_committed_; }
    std::size_t overlay_count() const;
    // Damage accumulated since the last frame (test/introspection hook).
    const DamageSet& pending_damage() const { return pending_damage_; }
    Size viewport() const { return viewport_; }

  private:
    std::optional<FrameMetrics> run_pipeline();

    backend::Backend& backend_;
    Clock& clock_;
    PipelineConfig config_;
    std::function<std::uint64_t()> seq_source_;
    std::uint64_t local_seq_ = 0;

    Size viewport_;
    std::uint64_t epoch_ = 0;
    DamageSet pending_damage_;

    // Base entries paint first. Overlay entries paint to private layers and
    // compose in their mount order. `owner` null = non-owning mount_ref.
    struct NodeEntry {
        std::string id;
        Paintable* node = nullptr;
        std::unique_ptr<Paintable> owner;
        bool overlay = false;
        OverlayOptions overlay_options;
        std::optional<Rect> last_overlay_damage;
    };
    struct PendingUnmount {
        std::string id;
        Paintable* node = nullptr;
        bool overlay = false;
        std::optional<Rect> damage;
    };
    std::vector<NodeEntry> nodes_;
    std::vector<NodeEntry> pending_mounts_;
    std::vector<PendingUnmount> pending_unmounts_;

    // M2d wiring (see set_style_engine/set_layout_root).
    style::StyleEngine* style_engine_ = nullptr;
    layout::LayoutNode* layout_root_ = nullptr;
    layout::LayoutEngine* layout_engine_ = nullptr;
    layout::LayoutRecorder layout_recorder_;
    bool layout_ran_once_ = false;
    bool reduced_motion_ = false;

    std::optional<Canvas> committed_;  // diff base; advances only on a
                                       // successful commit (AVUI-REN-012)
    bool full_repair_pending_ = false;
    std::int64_t last_commit_ms_ = -1; // -1: no frame committed yet
    std::uint64_t frames_committed_ = 0;
    std::optional<FrameMetrics> last_metrics_;
    std::function<void(const DisplayList&)> frame_observer_;
};

} // namespace avui::render

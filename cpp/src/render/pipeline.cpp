// Frame pipeline implementation (AVUI-REN-007/008/012, §5.2.5).
#include <avui/render/pipeline.hpp>

#include <stdexcept>

#include <avui/layout/engine.hpp>
#include <avui/layout/fallback.hpp>
#include <avui/style/engine.hpp>

namespace avui::render {
namespace {

// Millisecond stopwatch over the pipeline's Clock (VirtualClock-friendly:
// a clock that does not advance reports 0 ms per stage).
class StageTimer {
  public:
    explicit StageTimer(const Clock& clock)
        : clock_(clock), start_(clock.now_ms()) {}
    std::int64_t elapsed_ms() const { return clock_.now_ms() - start_; }

  private:
    const Clock& clock_;
    std::int64_t start_;
};

// Apply the AVUI-LAY-009 data-level fallback geometry to the tree (the
// engine retains the last stable snapshot; the pipeline presents it).
void apply_fallback_geometry(layout::LayoutNode& node,
                             layout::LayoutContext& ctx,
                             const std::map<std::string, Rect>& geometry) {
    const auto it = geometry.find(std::string(node.id()));
    if (it != geometry.end()) {
        node.arrange(ctx, it->second);
    }
    for (std::size_t i = 0; i < node.child_count(); ++i) {
        if (layout::LayoutNode* child = node.child(i)) {
            apply_fallback_geometry(*child, ctx, geometry);
        }
    }
}

// Untouched overlay cells are transparent; touched cells (including explicit
// blanks) replace lower content. Continuations are installed with their wide
// lead so Canvas::set_cell never sees an orphan width-0 cell.
void composite_overlay(Canvas& destination, const Canvas& overlay) {
    for (std::int32_t y = 0; y < destination.size().height; ++y) {
        for (std::int32_t x = 0; x < destination.size().width; ++x) {
            const Point point{x, y};
            if (!overlay.touched(point)) {
                continue;
            }
            const Cell& cell = overlay.cell(point);
            if (!cell.continuation) {
                destination.set_cell(point, cell);
            }
        }
    }
}

} // namespace

FramePipeline::FramePipeline(backend::Backend& backend, Clock& clock,
                             PipelineConfig config)
    : backend_(backend),
      clock_(clock),
      config_(config),
      viewport_(backend.size()),
      pending_damage_(viewport_) {
    if (config_.target_fps < PipelineConfig::kMinTargetFps ||
        config_.target_fps > PipelineConfig::kMaxTargetFps) {
        throw std::invalid_argument(
            "avui::render::FramePipeline: target_fps out of range [1, 120] "
            "(AVUI-REN-008)");
    }
    seq_source_ = [this] { return ++local_seq_; };
}

void FramePipeline::mount(std::string id, std::unique_ptr<Paintable> node) {
    if (node == nullptr) {
        throw std::invalid_argument(
            "avui::render::FramePipeline::mount: null node");
    }
    pending_mounts_.push_back(NodeEntry{std::move(id), node.get(),
                                        std::move(node), false,
                                        OverlayOptions{}, std::nullopt});
}

void FramePipeline::mount_overlay(std::string id,
                                  std::unique_ptr<Paintable> node,
                                  OverlayOptions options) {
    if (node == nullptr) {
        throw std::invalid_argument(
            "avui::render::FramePipeline::mount_overlay: null node");
    }
    pending_mounts_.push_back(NodeEntry{
        std::move(id), node.get(), std::move(node), true, std::move(options),
        std::nullopt});
}

void FramePipeline::mount_ref(std::string id, Paintable* node) {
    if (node == nullptr) {
        throw std::invalid_argument(
            "avui::render::FramePipeline::mount_ref: null node");
    }
    pending_mounts_.push_back(NodeEntry{std::move(id), node, nullptr, false,
                                        OverlayOptions{}, std::nullopt});
}

void FramePipeline::mount_overlay_ref(std::string id, Paintable* node,
                                      OverlayOptions options) {
    if (node == nullptr) {
        throw std::invalid_argument(
            "avui::render::FramePipeline::mount_overlay_ref: null node");
    }
    pending_mounts_.push_back(NodeEntry{std::move(id), node, nullptr, true,
                                        std::move(options), std::nullopt});
}

bool FramePipeline::unmount(const std::string& id) {
    for (auto it = nodes_.begin(); it != nodes_.end(); ++it) {
        if (it->id == id) {
            if (it->node->layout_node() == layout_root_) {
                layout_root_ = nullptr;
                layout_engine_ = nullptr;
                layout_ran_once_ = false;
                layout_recorder_.clear();
            }
            PendingUnmount pending{id, it->node, it->overlay,
                                     it->last_overlay_damage};
            if (it->owner == nullptr) {
                // Non-owned (mount_ref): drop synchronously so the pipeline
                // never retains a dangling pointer; the pending_unmounts_
                // record below keeps structural damage accounting intact.
                nodes_.erase(it);
            }
            pending_unmounts_.push_back(std::move(pending));
            return true;
        }
    }
    for (auto it = pending_mounts_.begin(); it != pending_mounts_.end();
         ++it) {
        if (it->id == id) {
            // Never entered the paint list: cancel the mount outright.
            if (it->node->layout_node() == layout_root_) {
                layout_root_ = nullptr;
                layout_engine_ = nullptr;
                layout_ran_once_ = false;
                layout_recorder_.clear();
            }
            pending_mounts_.erase(it);
            return true;
        }
    }
    return false;
}

std::size_t FramePipeline::overlay_count() const {
    std::size_t count = 0;
    for (const NodeEntry& node : nodes_) {
        count += node.overlay ? 1u : 0u;
    }
    return count;
}

bool FramePipeline::work_pending() const {
    return !pending_damage_.empty() || !pending_mounts_.empty() ||
           !pending_unmounts_.empty() || backend_.size() != viewport_ ||
           full_repair_pending_ || backend_.full_damage_requested();
}

std::int64_t FramePipeline::next_frame_deadline_ms() const {
    if (!work_pending()) {
        return -1;
    }
    if (last_commit_ms_ < 0) {
        return clock_.now_ms();
    }
    return last_commit_ms_ +
           static_cast<std::int64_t>(1000 / config_.target_fps);
}

std::optional<FrameMetrics> FramePipeline::render_frame() {
    // Idle = zero work (AVUI-REN-008): no damage and no queued structural
    // mutation means no frame, and the backend is never touched. A pending
    // backend full-damage request (AVUI-PORT-012) counts as work but is
    // consumed only where a frame actually runs, below.
    const bool structural =
        !pending_mounts_.empty() || !pending_unmounts_.empty();
    if (pending_damage_.empty() && !structural &&
        backend_.size() == viewport_ && !full_repair_pending_ &&
        !backend_.full_damage_requested()) {
        return std::nullopt;
    }
    // Render cap (AVUI-REN-008): at most one frame per 1000/target_fps ms.
    if (last_commit_ms_ >= 0) {
        const std::int64_t min_interval_ms =
            static_cast<std::int64_t>(1000 / config_.target_fps);
        if (clock_.now_ms() - last_commit_ms_ < min_interval_ms) {
            return std::nullopt;
        }
    }
    return run_pipeline();
}

std::optional<FrameMetrics> FramePipeline::render_frame_now() {
    if (!work_pending()) {
        return std::nullopt;
    }
    return run_pipeline();
}

void FramePipeline::request_full_repair() {
    committed_.reset();
    pending_damage_.promote_full();
    full_repair_pending_ = true;
    // A lifecycle repair is not an ordinary animation frame and must not be
    // delayed by the pre-suspend frame's rate-limit timestamp.
    last_commit_ms_ = -1;
}

std::optional<FrameMetrics> FramePipeline::run_pipeline() {
    FrameMetrics metrics;

    // --- Stage 1: invalidation collection (§5.2.5, AVUI-REN-007) ---
    StageTimer timer(clock_);
    // Backend-local cache invalidation (AVUI-PORT-012): consume the
    // backend's full-repaint request through the existing channel — never
    // a fabricated event — and promote full-frame damage.
    if (backend_.take_full_damage_request()) {
        pending_damage_.promote_full();
    }
    // Structural mutations apply at the frame boundary (AVUI-REN-009).
    const bool structural =
        !pending_mounts_.empty() || !pending_unmounts_.empty();
    bool full_structural_damage = !pending_mounts_.empty();
    for (auto& m : pending_mounts_) {
        nodes_.push_back(std::move(m));
    }
    pending_mounts_.clear();
    for (const PendingUnmount& pending : pending_unmounts_) {
        if (pending.overlay) {
            if (pending.damage.has_value()) {
                pending_damage_.add(*pending.damage);
            }
        } else {
            full_structural_damage = true;
        }
        for (auto it = nodes_.begin(); it != nodes_.end(); ++it) {
            if (it->id == pending.id && it->node == pending.node) {
                nodes_.erase(it);
                break;
            }
        }
    }
    pending_unmounts_.clear();

    // Resize settle (AVUI-BCK-011): re-read dimensions, refresh the profile
    // size fields (the backend already did), bump the geometry epoch, and
    // promote full-frame damage.
    const Size backend_size = backend_.size();
    const bool size_changed = backend_size != viewport_;
    if (size_changed) {
        viewport_ = backend_size;
        ++epoch_;
        pending_damage_ = DamageSet(viewport_);
        pending_damage_.promote_full(); // epoch bump forces full damage
        committed_.reset();             // size mismatch: no valid diff base
    }
    if (full_structural_damage) {
        pending_damage_.promote_full();
    }

    DamageSet frame_damage = pending_damage_;
    pending_damage_.reset();
    metrics.epoch = epoch_;
    metrics.damage_rects = frame_damage.rects().size();
    metrics.damaged_area = frame_damage.damaged_area();
    metrics.stages.invalidation_ms = timer.elapsed_ms();

    // Application-level too-small gate (§5.4.4, AVUI-LAY-007): below the
    // configured `layout.min_size`, normal painting is suspended and a
    // centered too-small message is committed instead. Input routing and
    // shutdown are unaffected (the pipeline owns neither); recovery after a
    // resize passes through the AVUI-BCK-011 full-frame path above.
    bool too_small = config_.min_size.has_value() &&
                     layout::below_min_size(viewport_, *config_.min_size);
    metrics.too_small = too_small;

    // --- Stage 2: style resolution (AVUI-STY-003) ---
    // M2d wiring: when a StyleEngine is attached, every mounted node with a
    // taggable dual is (re)resolved under the engine's cache; structural
    // mutations invalidate the tree (ancestor chains changed, AVUI-STA-006).
    if (style_engine_ != nullptr) {
        if (structural) {
            style_engine_->invalidate_tree();
        }
        for (const auto& node : nodes_) {
            if (tags::TaggableNode* taggable = node.node->taggable_node()) {
                (void)style_engine_->resolve(*taggable);
            }
        }
    }
    metrics.stages.style_ms =
        timer.elapsed_ms() - metrics.stages.invalidation_ms;

    // --- Stage 3: measure (bottom-up) + Stage 4: arrange (top-down) ---
    // M2d wiring: with a layout root attached, both stages run through the
    // LayoutEngine settle loop (AVUI-LAY-009); otherwise the legacy per-node
    // full-viewport measure/arrange of M1b applies.
    const std::int64_t measure_start = timer.elapsed_ms();
    bool layout_too_small = false;
    if (!too_small && layout_engine_ != nullptr && layout_root_ != nullptr) {
        layout::LayoutContext ctx;
        ctx.recorder = &layout_recorder_;
        ctx.epoch = epoch_;
        ctx.reduced_motion = reduced_motion_;
        ctx.cause = !layout_ran_once_ ? layout::InvalidationCause::Initial
                    : size_changed    ? layout::InvalidationCause::Resize
                    : structural      ? layout::InvalidationCause::Mount
                                 : layout::InvalidationCause::ContentChange;
        const layout::LayoutResult result =
            layout_engine_->run(ctx, *layout_root_, viewport_);
        layout_ran_once_ = true;
        metrics.layout_passes = result.passes;
        metrics.layout_oscillated = result.oscillated;
        if (result.oscillated) {
            // Present the deterministic fallback geometry (AVUI-LAY-009).
            // Keep the recorder as the engine's final bounded settle pass;
            // fallback arrangement must not append duplicate derivations.
            ctx.recorder = nullptr;
            apply_fallback_geometry(*layout_root_, ctx, result.geometry);
        }
        layout_too_small = result.too_small;
        // Additional base roots and overlay roots are separate from the
        // configured base layout tree. Each root receives the viewport and
        // arranges its own descendants.
        for (const NodeEntry& node : nodes_) {
            if (node.node->layout_node() != layout_root_) {
                (void)node.node->measure(viewport_);
                node.node->arrange(
                    Rect{0, 0, viewport_.width, viewport_.height});
            }
        }
    } else {
        // A too-small or legacy frame has no current layout derivation; do
        // not expose stale records from a preceding ordinary frame.
        layout_recorder_.clear();
    }
    metrics.stages.measure_ms = timer.elapsed_ms() - measure_start;
    const std::int64_t arrange_start = timer.elapsed_ms();
    if (!too_small && layout_engine_ == nullptr) {
        for (const auto& node : nodes_) {
            (void)node.node->measure(viewport_);
            node.node->arrange(Rect{0, 0, viewport_.width, viewport_.height});
        }
    }
    metrics.stages.arrange_ms = timer.elapsed_ms() - arrange_start;
    // The engine's gate should be disabled when the pipeline gate is used
    // (set_layout_root contract); honor either signal.
    if (layout_too_small && !too_small) {
        too_small = true;
        metrics.too_small = true;
    }

    // --- Stage 5: paint ---
    const std::int64_t paint_start = timer.elapsed_ms();
    Canvas next(viewport_);
    struct PaintedOverlay {
        NodeEntry* entry = nullptr;
        Canvas canvas;
    };
    std::vector<PaintedOverlay> overlays;
    if (too_small) {
        // The §5.4.4 fallback presentation: the centered message, clipped
        // when even it does not fit.
        Painter painter(next, Rect{0, 0, viewport_.width, viewport_.height},
                        config_.strict_paint ? PainterMode::Strict
                                             : PainterMode::ClipAndCount);
        const Rect where = layout::centered_message_rect(
            viewport_,
            static_cast<std::int32_t>(layout::kTooSmallMessage.size()));
        if (!where.empty()) {
            painter.write_text(
                Point{where.origin.x, where.origin.y},
                layout::kTooSmallMessage.substr(
                    0, static_cast<std::size_t>(where.size.width)),
                Style{});
        }
    } else {
        for (const auto& node : nodes_) {
            if (node.overlay) {
                continue;
            }
            // Bounded painter clipped to the terminal bounds (AVUI-REN-004);
            Painter painter(next,
                            Rect{0, 0, viewport_.width, viewport_.height},
                            config_.strict_paint ? PainterMode::Strict
                                                 : PainterMode::ClipAndCount);
            node.node->paint(painter);
            metrics.painter_dropped += painter.dropped_writes();
        }
        overlays.reserve(nodes_.size());
        for (NodeEntry& node : nodes_) {
            if (!node.overlay) {
                continue;
            }
            overlays.push_back(PaintedOverlay{&node, Canvas(viewport_)});
            Canvas& layer = overlays.back().canvas;
            Painter painter(layer,
                            Rect{0, 0, viewport_.width, viewport_.height},
                            config_.strict_paint ? PainterMode::Strict
                                                 : PainterMode::ClipAndCount);
            node.node->paint(painter);
            metrics.painter_dropped += painter.dropped_writes();
            node.last_overlay_damage =
                node.overlay_options.modal
                    ? std::optional<Rect>{Rect{0, 0, viewport_.width,
                                               viewport_.height}}
                    : layer.touched_bounds();
        }
    }
    metrics.stages.paint_ms = timer.elapsed_ms() - paint_start;

    // --- Stage 6: overlay compose ---
    const std::int64_t compose_start = timer.elapsed_ms();
    for (const PaintedOverlay& overlay : overlays) {
        if (overlay.entry->overlay_options.modal) {
            next.merge_style(overlay.entry->overlay_options.dim_style);
        }
        composite_overlay(next, overlay.canvas);
    }
    const auto sequence_source = seq_source_;
    metrics.seq = sequence_source();
    metrics.stages.compose_ms = timer.elapsed_ms() - compose_start;

    // --- Stage 7: cursor/title resolution (§5.2.8) ---
    const std::int64_t cursor_start = timer.elapsed_ms();
    const auto& caps = backend_.capabilities();
    std::optional<Cursor> cursor;
    const auto cursor_in_viewport = [this](const Cursor& request) {
        const Point point = request.at;
        return point.x >= 0 && point.y >= 0 && point.x < viewport_.width &&
               point.y < viewport_.height;
    };
    const auto obscured_by_overlays =
        [&overlays](Point point, std::size_t first) {
            for (std::size_t index = first; index < overlays.size(); ++index) {
                if (overlays[index].entry->overlay_options.modal ||
                    overlays[index].canvas.touched(point)) {
                    return true;
                }
            }
            return false;
        };
    if (!too_small && caps.output.cursor_control) {
        // Highest unobscured overlay request wins. Widget::cursor_request()
        // already filters to the FocusManager's focused descendant; the
        // explicit ordering also keeps legacy Paintables deterministic.
        for (std::size_t i = overlays.size(); i > 0; --i) {
            const std::optional<Cursor> request =
                overlays[i - 1].entry->node->cursor_request();
            if (request.has_value() && cursor_in_viewport(*request) &&
                !obscured_by_overlays(request->at, i)) {
                cursor = request;
                break;
            }
        }
        if (!cursor.has_value()) {
            for (const NodeEntry& node : nodes_) {
                if (node.overlay) {
                    continue;
                }
                const std::optional<Cursor> request =
                    node.node->cursor_request();
                if (request.has_value() && cursor_in_viewport(*request) &&
                    !obscured_by_overlays(request->at, 0)) {
                    cursor = request;
                    break;
                }
            }
        }
    }
    std::optional<std::string> requested_title;
    for (std::size_t i = overlays.size(); i > 0; --i) {
        if (auto title = overlays[i - 1].entry->node->title_request()) {
            requested_title = std::move(title);
            break;
        }
    }
    for (const NodeEntry& node : nodes_) {
        if (!requested_title.has_value() && !node.overlay) {
            if (auto title = node.node->title_request()) {
                // Dropped silently (and counted by the backend) when
                // output.title is unadvertised (Table 5.1).
                requested_title = std::move(title);
                break;
            }
        }
    }
    metrics.stages.cursor_ms = timer.elapsed_ms() - cursor_start;

    // --- Stage 8: diff (§5.2.7, AVUI-REN-011) ---
    const std::int64_t diff_start = timer.elapsed_ms();
    // Only a first frame or repair needs a blank base. The diff reads
    // committed_ in place before any transaction can replace it.
    std::optional<Canvas> blank;
    const Canvas& base = committed_ ? *committed_ : blank.emplace(viewport_);
    const DiffTransaction tx = frame_damage.full()
                                   ? diff_frames(base, next)
                                   : diff_frames(base, next, frame_damage);
    metrics.diff_runs = tx.runs.size();
    metrics.diff_moves = tx.move_count();
    for (const DiffRun& run : tx.runs) {
        metrics.cells_written += run.cells.size();
    }
    metrics.stages.diff_ms = timer.elapsed_ms() - diff_start;

    // --- Stage 9: commit — exactly one backend transaction per frame ---
    const std::int64_t commit_start = timer.elapsed_ms();
    backend_.begin_transaction();
    if (full_repair_pending_) {
        const Rect viewport_rect{0, 0, viewport_.width, viewport_.height};
        backend_.clear_region(viewport_rect, Style{});
        metrics.cells_written +=
            static_cast<std::uint64_t>(viewport_.width) *
            static_cast<std::uint64_t>(viewport_.height);
    }
    for (const DiffRun& run : tx.runs) {
        backend_.write_run(run.at, run.style, run.cells);
    }
    if (cursor.has_value()) {
        backend_.set_cursor(*cursor);
    } else {
        backend_.hide_cursor();
    }
    if (requested_title.has_value()) {
        backend_.set_title(*requested_title);
    }
    const bool committed = backend_.commit();
    metrics.commit_succeeded = committed;
    metrics.stages.commit_ms = timer.elapsed_ms() - commit_start;

    // --- Stage 10: metrics emission (§5.2.5; sink TODO(spec file 13)) ---
    const std::int64_t metrics_start = timer.elapsed_ms();
    if (committed) {
        // The committed canvas advances only after the backend reports a
        // successful commit (AVUI-REN-012).
        // An undamaged sibling may already paint the next model state.
        // Keep its previous cells until the backend receives those writes.
        if (frame_damage.full()) {
            committed_ = std::move(next);
        } else {
            if (!committed_) {
                committed_.emplace(viewport_);
            }
            apply_transaction(*committed_, tx);
        }
        full_repair_pending_ = false;
        last_commit_ms_ = clock_.now_ms();
        ++frames_committed_;
        const auto observer = frame_observer_;
        if (observer) {
            // Only observers consume the complete display list. Ordinary
            // output already received the diff, cursor and title above.
            DisplayList frame = display_list_from_canvas(*committed_);
            frame.seq = metrics.seq;
            frame.epoch = metrics.epoch;
            frame.cursor = cursor;
            frame.title = std::move(requested_title);
            observer(frame);
        }
    } else {
        // Recoverable output error (AVUI-BCK-013): invalidate the affected
        // region and retry on the next frame; the previous frame stays the
        // diff base (AVUI-REN-012).
        for (const Rect& r : frame_damage.rects()) {
            pending_damage_.add(r);
        }
        if (frame_damage.full()) {
            pending_damage_.promote_full();
        }
    }
    metrics.stages.metrics_ms = timer.elapsed_ms() - metrics_start;
    last_metrics_ = metrics;
    return metrics;
}

} // namespace avui::render

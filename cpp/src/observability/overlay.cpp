// Debug-overlay signal implementation (AVUI-OBS-005; Table 14.20).
#include <avui/observability/overlay.hpp>

#include <algorithm>
#include <set>
#include <stdexcept>
#include <unordered_set>
#include <utility>

#include <avui/observability/fields.hpp>

namespace avui::observability {
namespace {

Rect clamp_rect(Rect r, Size frame) {
    if (r.empty()) {
        return r;
    }
    const std::int32_t left = std::max<std::int32_t>(0, r.left());
    const std::int32_t top = std::max<std::int32_t>(0, r.top());
    const std::int32_t right = std::min<std::int32_t>(frame.width, r.right());
    const std::int32_t bottom = std::min<std::int32_t>(frame.height, r.bottom());
    if (right <= left || bottom <= top) {
        return Rect{Point{left, top}, Size{0, 0}};
    }
    return Rect{Point{left, top}, Size{right - left, bottom - top}};
}

std::string bounded_label(const std::string &label) {
    if (label.size() > kMaxOverlayLabelBytes) {
        return label.substr(0, kMaxOverlayLabelBytes);
    }
    return label;
}

} // namespace

const char *to_string(OverlayKind kind) noexcept {
    switch (kind) {
    case OverlayKind::LayoutBoxes:
        return "layout-boxes";
    case OverlayKind::ClipRectangles:
        return "clip-rectangles";
    case OverlayKind::Focusability:
        return "focusability";
    case OverlayKind::DamagedRegions:
        return "damaged-regions";
    case OverlayKind::RepaintHeatmap:
        return "repaint-heatmap";
    case OverlayKind::CellWidthAnomalies:
        return "cell-width-anomalies";
    case OverlayKind::ZOrder:
        return "z-order";
    case OverlayKind::HitTestTargets:
        return "hit-test-targets";
    }
    return "unknown";
}

bool overlay_kind_from_string(std::string_view text, OverlayKind &out) {
    static const std::pair<std::string_view, OverlayKind> kTable[] = {
        {"layout-boxes", OverlayKind::LayoutBoxes},
        {"clip-rectangles", OverlayKind::ClipRectangles},
        {"focusability", OverlayKind::Focusability},
        {"damaged-regions", OverlayKind::DamagedRegions},
        {"repaint-heatmap", OverlayKind::RepaintHeatmap},
        {"cell-width-anomalies", OverlayKind::CellWidthAnomalies},
        {"z-order", OverlayKind::ZOrder},
        {"hit-test-targets", OverlayKind::HitTestTargets},
    };
    for (const auto &entry : kTable) {
        if (entry.first == text) {
            out = entry.second;
            return true;
        }
    }
    return false;
}

std::size_t OverlayFrame::retained_count() const {
    return layout_boxes.size() + clip_rectangles.size() +
           focus_entries.size() + damaged_regions.size() +
           width_anomalies.size() + z_order_regions.size() +
           hit_targets.size() + repaint_counts.size();
}

void OverlayFrame::clamp_and_bound(Size frame_size) {
    size = frame_size;

    const auto bound_regions = [frame_size](std::vector<OverlayRegion> &regions) {
        if (regions.size() > kMaxNodesPerFrame) {
            regions.resize(kMaxNodesPerFrame);
        }
        for (OverlayRegion &region : regions) {
            region.rect = clamp_rect(region.rect, frame_size);
            region.label = bounded_label(region.label);
        }
    };
    bound_regions(layout_boxes);
    bound_regions(clip_rectangles);
    bound_regions(z_order_regions);

    if (focus_entries.size() > kMaxNodesPerFrame) {
        focus_entries.resize(kMaxNodesPerFrame);
    }
    for (OverlayFocusEntry &entry : focus_entries) {
        entry.rect = clamp_rect(entry.rect, frame_size);
        entry.node_id = bounded_label(entry.node_id);
    }

    if (damaged_regions.size() > kMaxNodesPerFrame) {
        damaged_regions.resize(kMaxNodesPerFrame);
    }
    for (Rect &rect : damaged_regions) {
        rect = clamp_rect(rect, frame_size);
    }

    if (hit_targets.size() > kMaxNodesPerFrame) {
        hit_targets.resize(kMaxNodesPerFrame);
    }
    for (OverlayHitTarget &target : hit_targets) {
        target.rect = clamp_rect(target.rect, frame_size);
        target.node_id = bounded_label(target.node_id);
        if (target.address.size() > kMaxOverlayLabelBytes) {
            target.address.resize(kMaxOverlayLabelBytes);
        }
    }

    if (width_anomalies.size() > kMaxAnomalyReportsPerFrame) {
        width_anomalies_truncated +=
            width_anomalies.size() - kMaxAnomalyReportsPerFrame;
        width_anomalies.resize(kMaxAnomalyReportsPerFrame);
    }
    std::vector<OverlayWidthAnomaly> in_frame;
    in_frame.reserve(width_anomalies.size());
    for (OverlayWidthAnomaly &anomaly : width_anomalies) {
        if (anomaly.at.x < 0 || anomaly.at.y < 0 ||
            anomaly.at.x >= frame_size.width ||
            anomaly.at.y >= frame_size.height) {
            continue; // out-of-frame anomalies are dropped, never clamped in
        }
        in_frame.push_back(anomaly);
    }
    width_anomalies = std::move(in_frame);

    std::map<Point, std::uint64_t> bounded_counts;
    for (const auto &[point, count] : repaint_counts) {
        if (point.x < 0 || point.y < 0 || point.x >= frame_size.width ||
            point.y >= frame_size.height) {
            continue;
        }
        bounded_counts[point] = count;
    }
    repaint_counts = std::move(bounded_counts);
}

OverlayRepaintWindow::OverlayRepaintWindow(std::size_t capacity)
    : capacity_(capacity == 0 ? kDefaultRepaintWindowCapacity : capacity) {
    if (capacity_ > kMaxRepaintWindowCapacity) {
        throw ObservabilityError(
            "overlay repaint window capacity exceeds the closed maximum");
    }
}

std::uint64_t OverlayRepaintWindow::record(
    const std::map<Point, std::uint64_t> &counts) {
    frames_.push_back(counts);
    if (frames_.size() > capacity_) {
        frames_.erase(frames_.begin());
        ++evicted_;
    }
    return evicted_;
}

std::uint8_t OverlayRepaintWindow::level(Point point) const {
    std::uint64_t frames_with_repaint = 0;
    for (const std::map<Point, std::uint64_t> &frame : frames_) {
        const auto it = frame.find(point);
        if (it != frame.end() && it->second > 0) {
            ++frames_with_repaint;
        }
    }
    if (frames_with_repaint == 0) {
        return 0;
    }
    if (frames_with_repaint >= kHeatLevelMax) {
        return kHeatLevelMax;
    }
    return static_cast<std::uint8_t>(frames_with_repaint);
}

void OverlayRepaintWindow::clear() {
    frames_.clear();
    evicted_ = 0;
}

const std::map<Point, std::uint64_t> &
OverlayRepaintWindow::frame_counts(std::size_t index) const {
    return frames_.at(index);
}

void collect_layout_boxes(const std::vector<OverlayNodeIdentity> &nodes,
                          OverlayFrame &frame) {
    for (const OverlayNodeIdentity &node : nodes) {
        if (node.frame.empty()) {
            continue;
        }
        OverlayRegion region;
        region.rect = node.frame;
        region.label = bounded_label(node.id);
        region.depth = node.depth;
        frame.layout_boxes.push_back(std::move(region));
        if (frame.layout_boxes.size() >= kMaxNodesPerFrame) {
            break;
        }
    }
}

void collect_clip_rectangles(
    const std::vector<std::pair<OverlayNodeIdentity, Rect>> &clips,
    OverlayFrame &frame) {
    for (const auto &entry : clips) {
        if (entry.second.empty()) {
            continue;
        }
        OverlayRegion region;
        region.rect = entry.second;
        region.label = bounded_label(entry.first.id);
        region.depth = entry.first.depth;
        frame.clip_rectangles.push_back(std::move(region));
        if (frame.clip_rectangles.size() >= kMaxNodesPerFrame) {
            break;
        }
    }
}

void collect_focusability(const std::vector<OverlayFocusEntry> &entries,
                          OverlayFrame &frame) {
    for (const OverlayFocusEntry &entry : entries) {
        frame.focus_entries.push_back(entry);
        if (frame.focus_entries.size() >= kMaxNodesPerFrame) {
            break;
        }
    }
}

void collect_damaged_regions(const std::vector<Rect> &damage, Size,
                             OverlayFrame &frame) {
    for (const Rect &rect : damage) {
        if (rect.empty()) {
            continue;
        }
        frame.damaged_regions.push_back(rect);
        if (frame.damaged_regions.size() >= kMaxNodesPerFrame) {
            break;
        }
    }
}

void collect_width_anomalies(const Canvas &canvas,
                             OverlayFrame &frame) {
    const Size canvas_size = canvas.size();
    for (std::int32_t y = 0; y < canvas_size.height; ++y) {
        for (std::int32_t x = 0; x < canvas_size.width; ++x) {
            const Cell &cell = canvas.cell(Point{x, y});
            if (cell.width == 1 && !cell.continuation) {
                continue;
            }
            OverlayWidthAnomaly anomaly;
            anomaly.at = Point{x, y};
            anomaly.width = cell.width;
            if (cell.continuation) {
                bool orphan = true;
                if (x > 0) {
                    const Cell &lead = canvas.cell(Point{x - 1, y});
                    orphan = !(lead.width == 2 && !lead.continuation);
                }
                if (!orphan) {
                    continue; // healthy wide pair: not an anomaly
                }
                anomaly.orphan_continuation = true;
            }
            frame.width_anomalies.push_back(anomaly);
        }
    }
}

void collect_z_order(const std::vector<OverlayRegion> &stacked,
                     OverlayFrame &frame) {
    for (const OverlayRegion &region : stacked) {
        OverlayRegion entry = region;
        entry.depth = static_cast<std::uint32_t>(frame.z_order_regions.size());
        frame.z_order_regions.push_back(std::move(entry));
        if (frame.z_order_regions.size() >= kMaxNodesPerFrame) {
            break;
        }
    }
}

void collect_hit_targets(
    const std::vector<std::pair<OverlayNodeIdentity, std::uint32_t>> &targets,
    OverlayFrame &frame) {
    std::unordered_set<std::string> seen;
    for (const auto &entry : targets) {
        if (entry.first.frame.empty()) {
            continue;
        }
        if (!seen.insert(entry.first.id).second) {
            continue; // keep only the highest (first) rank per node
        }
        OverlayHitTarget target;
        target.rect = entry.first.frame;
        target.node_id = bounded_label(entry.first.id);
        target.address = bounded_label(entry.first.id);
        target.z_rank = entry.second;
        frame.hit_targets.push_back(std::move(target));
        if (frame.hit_targets.size() >= kMaxNodesPerFrame) {
            break;
        }
    }
}

namespace {

nlohmann::json point_to_overlay_json(Point p) {
    return nlohmann::json{{"x", p.x}, {"y", p.y}};
}

nlohmann::json rect_to_overlay_json(Rect r) {
    return nlohmann::json{
        {"origin", point_to_overlay_json(r.origin)},
        {"size",
         nlohmann::json{{"width", r.size.width}, {"height", r.size.height}}}};
}

} // namespace

nlohmann::json overlay_frame_to_json(const OverlayFrame &frame) {
    nlohmann::json document;
    document["seq"] = frame.seq;
    document["size"] =
        nlohmann::json{{"width", frame.size.width},
                       {"height", frame.size.height}};

    nlohmann::json layout = nlohmann::json::array();
    for (const OverlayRegion &region : frame.layout_boxes) {
        layout.push_back(nlohmann::json{{"rect", rect_to_overlay_json(region.rect)},
                                        {"label", region.label},
                                        {"depth", region.depth}});
    }
    document["layoutBoxes"] = std::move(layout);

    nlohmann::json clips = nlohmann::json::array();
    for (const OverlayRegion &region : frame.clip_rectangles) {
        clips.push_back(nlohmann::json{{"rect", rect_to_overlay_json(region.rect)},
                                       {"label", region.label},
                                       {"depth", region.depth}});
    }
    document["clipRectangles"] = std::move(clips);

    nlohmann::json focus = nlohmann::json::array();
    for (const OverlayFocusEntry &entry : frame.focus_entries) {
        focus.push_back(nlohmann::json{{"rect", rect_to_overlay_json(entry.rect)},
                                       {"nodeId", entry.node_id},
                                       {"tabIndex", entry.tab_index},
                                       {"traversalPosition",
                                        entry.traversal_position},
                                       {"focused", entry.focused}});
    }
    document["focusEntries"] = std::move(focus);

    nlohmann::json damage = nlohmann::json::array();
    for (const Rect &rect : frame.damaged_regions) {
        damage.push_back(rect_to_overlay_json(rect));
    }
    document["damagedRegions"] = std::move(damage);

    nlohmann::json counts = nlohmann::json::array();
    for (const auto &entry : frame.repaint_counts) {
        counts.push_back(nlohmann::json{{"at", point_to_overlay_json(entry.first)},
                                        {"count", entry.second}});
    }
    document["repaintCounts"] = std::move(counts);

    nlohmann::json anomalies = nlohmann::json::array();
    for (const OverlayWidthAnomaly &anomaly : frame.width_anomalies) {
        anomalies.push_back(
            nlohmann::json{{"at", point_to_overlay_json(anomaly.at)},
                           {"width", anomaly.width},
                           {"orphanContinuation", anomaly.orphan_continuation}});
    }
    document["widthAnomalies"] = std::move(anomalies);
    document["widthAnomaliesTruncated"] = frame.width_anomalies_truncated;

    nlohmann::json z_order = nlohmann::json::array();
    for (const OverlayRegion &region : frame.z_order_regions) {
        z_order.push_back(nlohmann::json{{"rect", rect_to_overlay_json(region.rect)},
                                         {"label", region.label},
                                         {"rank", region.depth}});
    }
    document["zOrder"] = std::move(z_order);

    nlohmann::json hits = nlohmann::json::array();
    for (const OverlayHitTarget &target : frame.hit_targets) {
        hits.push_back(nlohmann::json{{"rect", rect_to_overlay_json(target.rect)},
                                      {"nodeId", target.node_id},
                                      {"address", target.address},
                                      {"zRank", target.z_rank}});
    }
    document["hitTargets"] = std::move(hits);

    return document;
}

nlohmann::json
overlay_repaint_window_to_json(const OverlayRepaintWindow &window) {
    nlohmann::json document;
    document["capacity"] = window.capacity();
    document["evicted"] = window.evicted();
    document["size"] = window.size();

    std::set<std::pair<std::int32_t, std::int32_t>> points;
    for (std::size_t frame_index = 0; frame_index < window.size();
         ++frame_index) {
        for (const auto &entry : window.frame_counts(frame_index)) {
            points.insert({entry.first.x, entry.first.y});
        }
    }

    bool any = false;
    std::int32_t min_x = 0, min_y = 0, max_x = 0, max_y = 0;
    std::map<std::pair<std::int32_t, std::int32_t>, int> levels;
    for (const auto &point : points) {
        const std::uint8_t level = window.level(Point{point.first, point.second});
        if (level == 0) {
            continue;
        }
        if (!any) {
            min_x = max_x = point.first;
            min_y = max_y = point.second;
            any = true;
        } else {
            min_x = std::min(min_x, point.first);
            min_y = std::min(min_y, point.second);
            max_x = std::max(max_x, point.first);
            max_y = std::max(max_y, point.second);
        }
        levels[point] = level;
    }
    document["bounds"] =
        any ? nlohmann::json{{"minX", min_x},
                             {"minY", min_y},
                             {"maxX", max_x},
                             {"maxY", max_y}}
            : nlohmann::json(nullptr);

    nlohmann::json cells = nlohmann::json::array();
    for (const auto &entry : levels) {
        cells.push_back(nlohmann::json{{"x", entry.first.first},
                                       {"y", entry.first.second},
                                       {"level", entry.second}});
    }
    document["cells"] = std::move(cells);
    return document;
}

} // namespace avui::observability

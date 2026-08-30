// Layout engine driver (§5.4.6, AVUI-LAY-009/010).
#include <avui/layout/engine.hpp>

namespace avui::layout {

bool operator==(const PassSample& a, const PassSample& b) {
    return a.pass == b.pass && a.measured == b.measured && a.arranged == b.arranged;
}

nlohmann::json OscillationDiagnostic::to_json() const {
    nlohmann::json parts = nlohmann::json::array();
    for (const OscillationParticipant& p : participants) {
        nlohmann::json samples = nlohmann::json::array();
        for (const PassSample& s : p.samples) {
            samples.push_back(nlohmann::json{
                {"pass", s.pass},
                {"measured",
                 {{"width", s.measured.width}, {"height", s.measured.height}}},
                {"arranged",
                 {{"origin", {{"x", s.arranged.origin.x},
                              {"y", s.arranged.origin.y}}},
                  {"size",
                   {{"width", s.arranged.size.width},
                    {"height", s.arranged.size.height}}}}}});
        }
        parts.push_back(nlohmann::json{{"node", p.node_id},
                                       {"samples", std::move(samples)}});
    }
    return nlohmann::json{{"epoch", epoch},
                          {"passes", passes},
                          {"participants", std::move(parts)}};
}

namespace {

using Snapshot = std::map<std::string, PassSample>;

// Document-order (preorder) snapshot of every node's measured/arranged
// pair — the fixed-point criterion of AVUI-LAY-009.
void snapshot_into(LayoutNode& n, Snapshot& out) {
    PassSample s;
    s.measured = n.measured_size();
    s.arranged = n.arranged_rect();
    out[std::string(n.id())] = s;
    for (std::size_t i = 0; i < n.child_count(); ++i) {
        snapshot_into(*n.child(i), out);
    }
}

bool same_geometry(const Snapshot& a, const Snapshot& b) {
    if (a.size() != b.size()) {
        return false;
    }
    auto ia = a.begin();
    auto ib = b.begin();
    for (; ia != a.end(); ++ia, ++ib) {
        if (ia->first != ib->first || ia->second.measured != ib->second.measured ||
            ia->second.arranged != ib->second.arranged) {
            return false;
        }
    }
    return true;
}

void collect_collapsed(LayoutNode& n, std::vector<std::string>& out) {
    if (n.collapsed()) {
        out.emplace_back(n.id());
    }
    for (std::size_t i = 0; i < n.child_count(); ++i) {
        collect_collapsed(*n.child(i), out);
    }
}

// The root has no arranging parent, but it is still a laid-out widget and
// therefore owns a complete derivation record (AVUI-LAY-010).
void record_root(LayoutContext& ctx, LayoutNode& root, Size constraint,
                 Rect frame) {
    if (ctx.recorder == nullptr) {
        return;
    }
    LayoutRecord record;
    record.node_id = std::string(root.id());
    record.arranged_by = "root";
    record.constraint = constraint;
    record.measured = root.measured_size();
    record.arranged = frame;
    record.box = root.box_model();
    const BoxRects box = resolve_box(frame, record.box);
    record.content = box.content;
    record.too_small = box.collapsed;
    record.overflow =
        resolve_overflow(root.overflow_policy(Axis::Horizontal),
                         root.overflow_policy(Axis::Vertical),
                         root.measured_size(), box.content.size,
                         root.ellipsis_placement(), ctx.reduced_motion);
    record.clipped = record.overflow.clipped_x || record.overflow.clipped_y;
    record.cause = ctx.cause;
    record.source_location = std::string(root.source_location());
    record.epoch = ctx.epoch;
    record.pass = ctx.pass;
    ctx.recorder->record(std::move(record));
}

} // namespace

LayoutResult LayoutEngine::run(LayoutContext& ctx, LayoutNode& root,
                               Size viewport) {
    LayoutResult result;
    result.epoch = ctx.epoch;

    // Application-level too-small gate (AVUI-LAY-007): the runtime suspends
    // normal painting; layout does not run at all.
    if (config_.min_size.has_value() &&
        below_min_size(viewport, *config_.min_size)) {
        result.too_small = true;
        return result;
    }

    const std::uint32_t max_passes =
        config_.max_passes == 0 ? 1 : config_.max_passes;
    std::vector<Snapshot> passes;
    passes.reserve(max_passes);

    bool settled = false;
    for (std::uint32_t pass = 1; pass <= max_passes; ++pass) {
        ctx.pass = pass;
        if (ctx.recorder != nullptr) {
            ctx.recorder->clear();
        }
        root.measure(ctx, viewport);
        const Rect root_frame{Point{0, 0}, viewport};
        record_root(ctx, root, viewport, root_frame);
        root.arrange(ctx, root_frame);
        Snapshot snap;
        snapshot_into(root, snap);
        if (!passes.empty() && same_geometry(snap, passes.back())) {
            // Fixed point: this pass reproduced the previous geometry.
            settled = true;
            passes.push_back(std::move(snap));
            break;
        }
        passes.push_back(std::move(snap));
    }
    result.passes = static_cast<std::uint32_t>(passes.size());
    result.settled = settled;

    if (settled) {
        last_stable_.clear();
        for (const auto& [id, s] : passes.back()) {
            last_stable_[id] = s.arranged;
        }
        result.geometry = last_stable_;
    } else {
        // AVUI-LAY-009: keep the last stable geometry; fall back to the
        // first pass's result when no stable geometry exists yet.
        result.oscillated = true;
        if (!last_stable_.empty()) {
            result.geometry = last_stable_;
        } else {
            for (const auto& [id, s] : passes.front()) {
                result.geometry[id] = s.arranged;
            }
        }
        // The diagnostic names the participating widgets and their
        // requested/measured values per pass (Table 5.9).
        OscillationDiagnostic diag;
        diag.epoch = ctx.epoch;
        diag.passes = max_passes;
        // Participants: nodes whose geometry differs between any two
        // consecutive passes.
        for (const auto& [id, sample] : passes.back()) {
            bool differs = false;
            for (std::size_t p = 1; p < passes.size() && !differs; ++p) {
                const auto it = passes[p - 1].find(id);
                if (it == passes[p - 1].end() ||
                    it->second.measured != sample.measured ||
                    it->second.arranged != sample.arranged) {
                    differs = true;
                }
            }
            if (!differs) {
                continue;
            }
            OscillationParticipant part;
            part.node_id = id;
            for (std::size_t p = 0; p < passes.size(); ++p) {
                const auto it = passes[p].find(id);
                if (it != passes[p].end()) {
                    PassSample s = it->second;
                    s.pass = static_cast<std::uint32_t>(p + 1);
                    part.samples.push_back(s);
                }
            }
            diag.participants.push_back(std::move(part));
        }
        const auto sink = sink_;
        if (sink) {
            sink(diag);
        }
    }

    // `widget.collapsed` once per geometry epoch (AVUI-LAY-006).
    std::vector<std::string> collapsed;
    collect_collapsed(root, collapsed);
    for (const std::string& id : collapsed) {
        if (collapse_tracker_.note(id, ctx.epoch, true)) {
            result.collapsed_nodes.push_back(id);
            const auto sink = collapse_sink_;
            if (sink) {
                sink(id, ctx.epoch);
            }
        }
    }
    return result;
}

} // namespace avui::layout

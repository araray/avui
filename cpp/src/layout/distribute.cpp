// Integer-only deterministic track distribution (§5.4.3, AVUI-LAY-003/004).
#include <avui/layout/distribute.hpp>

#include <algorithm>

namespace avui::layout {
namespace {

struct Resolved {
    std::int32_t desired = 0;  // pre-shrink claim (elastic: the base minimum)
    std::int32_t minimum = 0;  // declared minimum (minmax min bound, else 0)
    std::int32_t cap = -1;     // elastic only: minmax max bound, else -1
    std::int32_t weight = 0;   // elastic share weight (fill -> kFillWeight)
    // Constant per-track shrink weight: the DECLARED size (cells n, percent
    // p, auto intrinsic), never the resolved claim. Resolved claims vary
    // with the available extent (percent floors), and varying apportionment
    // weights break prefix-consistency — and with it the AVUI-LAY-004
    // monotonicity property.
    std::int32_t claim_weight = 0;
    LengthKind cls = LengthKind::Cells; // effective (unwrapped) kind
    bool elastic = false;      // fr/fill: claims a share of the remainder
};

// Resolve a track's claim against the ORIGINAL available extent (percent
// units and percent bounds apply to it, §5.4.1/§5.4.3).
Resolved resolve_track(const Track& t, std::int32_t available) {
    Resolved r;
    const Length& l = t.length;
    r.cls = l.effective_kind();
    const std::int64_t avail = std::max<std::int64_t>(available, 0);
    std::int64_t desired = 0;
    switch (r.cls) {
    case LengthKind::Cells:
        desired = l.effective_value();
        r.claim_weight = l.effective_value();
        break;
    case LengthKind::Percent:
        desired = (static_cast<std::int64_t>(l.effective_value()) * avail) / 100;
        r.claim_weight = l.effective_value();
        break;
    case LengthKind::Auto:
        desired = std::max<std::int64_t>(t.intrinsic, 0);
        r.claim_weight = static_cast<std::int32_t>(desired);
        break;
    case LengthKind::Fr:
        r.elastic = true;
        r.weight = l.effective_value();
        desired = 0;
        break;
    case LengthKind::Fill:
        r.elastic = true;
        r.weight = kFillWeight;
        desired = 0;
        break;
    case LengthKind::MinMax:
        break; // unreachable: effective_kind unwraps MinMax
    }
    desired = std::max<std::int64_t>(desired, 0);
    if (l.kind == LengthKind::MinMax) {
        const std::int64_t lo = resolve_bound(l.min, available);
        const std::int64_t hi = resolve_bound(l.max, available);
        desired = std::min(std::max(desired, lo), hi);
        // Cross-unit inversion (lo > hi after resolution) resolves to hi.
        r.minimum = static_cast<std::int32_t>(std::min(lo, desired));
        if (r.elastic) {
            r.cap = static_cast<std::int32_t>(std::max(hi, desired));
        }
    }
    r.desired = static_cast<std::int32_t>(desired);
    if (r.elastic) {
        // The elastic base is the declared minimum; shares add on top.
        r.desired = r.minimum;
        if (r.cap >= 0) {
            r.cap = std::max(r.cap, r.minimum);
        }
    }
    return r;
}

// Distribute `cells` among the given tracks by weight, one cell at a time,
// capped at each track's cap (absolute extent; -1 = uncapped). The rotation
// is a smooth weighted walk (ties break in declaration order).
//
// NOTE (AVUI-LAY-003 vs AVUI-LAY-004): the spec text says shares resolve
// "with the integer remainder distributed one cell at a time in declaration
// order". A literal floor-share + declaration-order-leftover rounding is NOT
// monotonic (weights 3,1,1,3: cells 5 -> [2,1,1,1], cells 6 -> [3,1,0,2];
// track 2 shrinks as space grows), violating the AVUI-LAY-004 monotonicity
// property, which is the normative invariant. With fixed weights this walk
// is prefix-consistent — allocation(B) is always a prefix of allocation(B+1)
// — so monotonicity holds by construction; for equal weights it coincides
// exactly with the spec's floor + leftover rule.
// Returns the residue that could not be placed (every claimant capped).
std::int32_t apportion(std::vector<std::int32_t>& extents,
                       const std::vector<std::size_t>& idx,
                       const std::vector<std::int32_t>& weight,
                       const std::vector<std::int32_t>& cap,
                       std::int32_t cells) {
    const std::size_t n = idx.size();
    std::vector<std::int64_t> counter(n, 0);
    std::vector<bool> capped(n, false);
    std::int64_t total_weight = 0;
    bool any = false;
    for (std::size_t k = 0; k < n; ++k) {
        if (weight[k] <= 0 || (cap[k] >= 0 && extents[idx[k]] >= cap[k])) {
            capped[k] = true;
            continue;
        }
        total_weight += weight[k];
        any = true;
    }
    while (cells > 0 && any) {
        // One smooth-weighted step: accumulate, pick the max counter
        // (ties -> lowest index, i.e. declaration order), subtract the total.
        std::size_t pick = n;
        for (std::size_t k = 0; k < n; ++k) {
            if (capped[k]) {
                continue;
            }
            counter[k] += weight[k];
            if (pick == n || counter[k] > counter[pick]) {
                pick = k;
            }
        }
        counter[pick] -= total_weight;
        ++extents[idx[pick]];
        --cells;
        if (cap[pick] >= 0 && extents[idx[pick]] >= cap[pick]) {
            capped[pick] = true;
            total_weight -= weight[pick];
            any = false;
            for (std::size_t k = 0; k < n; ++k) {
                if (!capped[k]) {
                    any = true;
                    break;
                }
            }
        }
    }
    return cells; // residue
}

} // namespace

Distribution distribute(const std::vector<Track>& tracks,
                        std::int32_t available, std::int32_t gap) {
    const std::size_t n = tracks.size();
    Distribution out;
    out.extents.assign(n, 0);
    available = std::max(available, 0);
    gap = std::max(gap, 0);

    // Gaps are fixed; tracks absorb all slack and shortfall (§5.4.3).
    const std::int64_t gap_total =
        n > 0 ? static_cast<std::int64_t>(gap) * (n - 1) : 0;
    const std::int32_t avail_tracks = static_cast<std::int32_t>(
        std::max<std::int64_t>(available - gap_total, 0));

    std::vector<Resolved> rs(n);
    for (std::size_t i = 0; i < n; ++i) {
        rs[i] = resolve_track(tracks[i], available);
    }

    // Unified class-priority allocation — allocation order fixed -> percent
    // -> auto -> elastic is exactly the reverse of the §5.4.3 shrink order
    // (fr -> auto -> percent -> fixed): each class claims its desires while
    // space remains; the first class that does not fit shares what is left
    // in proportion to its shrinkable claims (weights: desired - minimum;
    // declaration-order ties), and every lower-priority class sits at its
    // declared minimum. If a class's declared MINIMA alone exceed what
    // remains, the layout reports too-small (§5.4.4) and minima are kept.
    if (gap_total > available) {
        out.over_constrained = true;
        for (std::size_t i = 0; i < n; ++i) {
            out.extents[i] = rs[i].minimum;
        }
        return out;
    }
    const LengthKind order[] = {LengthKind::Cells, LengthKind::Percent,
                                LengthKind::Auto, LengthKind::Fr};
    std::int32_t remaining = avail_tracks;
    bool over = false;
    for (const LengthKind cls : order) {
        std::vector<std::size_t> idx;
        std::int64_t min_sum = 0, desired_sum = 0;
        for (std::size_t i = 0; i < n; ++i) {
            const bool member =
                rs[i].elastic ? cls == LengthKind::Fr : rs[i].cls == cls;
            if (member) {
                idx.push_back(i);
                min_sum += rs[i].minimum;
                desired_sum += rs[i].desired;
            }
        }
        if (idx.empty()) {
            continue;
        }
        if (over || min_sum > remaining) {
            // Lower-priority classes sit at their minima after a shrink.
            // Only declared minima exceeding what remains reports too-small
            // (§5.4.4).
            if (min_sum > remaining) {
                out.over_constrained = true;
            }
            over = true;
            for (const std::size_t i : idx) {
                out.extents[i] = rs[i].minimum;
            }
            continue;
        }
        if (desired_sum <= remaining) {
            for (const std::size_t i : idx) {
                out.extents[i] = rs[i].desired;
            }
            remaining -= static_cast<std::int32_t>(desired_sum);
            continue;
        }
        // The class over-claims: minima first, then the leftover shared in
        // proportion to the DECLARED sizes (constant weights; see the
        // claim_weight note), capped at each track's resolved claim.
        out.shrunk = true;
        std::vector<std::int32_t> weight, cap;
        weight.reserve(idx.size());
        cap.reserve(idx.size());
        for (const std::size_t i : idx) {
            out.extents[i] = rs[i].minimum;
            std::int32_t w = rs[i].claim_weight;
            if (w <= 0 && rs[i].desired > rs[i].minimum) {
                w = 1; // min-boosted claims (minmax min above a zero
                       // declared size) share the leftover equally
            }
            weight.push_back(w);
            cap.push_back(rs[i].desired);
        }
        apportion(out.extents, idx, weight, cap,
                  remaining - static_cast<std::int32_t>(min_sum));
        remaining = 0;
        over = true; // lower-priority classes sit at their minima
    }
    if (!out.over_constrained && remaining > 0) {
        // fr/fill shares of what remains (§5.4.3), capped by minmax max.
        std::vector<std::size_t> idx;
        std::vector<std::int32_t> weight, cap;
        for (std::size_t i = 0; i < n; ++i) {
            if (rs[i].elastic && rs[i].weight > 0) {
                idx.push_back(i);
                weight.push_back(rs[i].weight);
                cap.push_back(rs[i].cap);
            }
        }
        out.trailing_slack = apportion(out.extents, idx, weight, cap, remaining);
    }
    return out;
}

} // namespace avui::layout

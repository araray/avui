// AVUI integer-only deterministic track distribution (§5.4.3,
// AVUI-LAY-003/004).
//
// Resolution order within an axis: fixed cells tracks first; then percent
// tracks (floor of the percentage of the ORIGINAL available extent); then
// auto tracks by intrinsic measurement clamped to their minmax bounds; then
// fr/fill shares of what remains. Over-constrained layouts shrink in the
// order fr -> auto -> percent -> fixed, each down to its declared minimum
// (the minmax min bound; 0 otherwise), and only then report too-small.
//
// Normative algebra (AVUI-LAY-004): for feasible inputs the sum of assigned
// track extents plus gaps plus trailing slack equals the available extent
// exactly, and assigned extents are monotonic non-decreasing in the
// available extent. See distribute.cpp for the remainder-apportionment
// note (deviation from a naive floor+leftover reading, which violates the
// monotonicity property).
#pragma once

#include <cstdint>
#include <vector>

#include <avui/layout/units.hpp>

namespace avui::layout {

// One track in a container axis.
struct Track {
    Length length = Length::auto_();
    // Measured intrinsic extent for auto tracks (already clamped to the
    // measure constraint; AVUI-LAY-005). Ignored for other units.
    std::int32_t intrinsic = 0;
};

struct Distribution {
    // Per-track assigned extents (input order), always non-negative.
    std::vector<std::int32_t> extents;
    // Extent claimed by no track (no fr/fill claimant, or every claimant hit
    // its minmax max bound). Counted as a trailing gap for the AVUI-LAY-004
    // sum-exactness accounting: sum(extents) + gap*gaps + slack == available.
    std::int32_t trailing_slack = 0;
    // True when any track was forced below its desired extent (shrink path).
    bool shrunk = false;
    // True when the declared minima plus gaps exceed the available extent —
    // the container reports too-small and the §5.4.4 fallback applies.
    // extents hold the clamped minima; sum-exactness does not apply.
    bool over_constrained = false;
};

// fill's weight (§5.4.1: "equivalent to a large weight"): large enough that
// practical fr weights (< kMaxFrWeight) receive nothing while a fill claims.
inline constexpr std::int32_t kFillWeight = 1 << 20;

// Distribute `available` cells of one axis across `tracks` with `gap` cells
// between adjacent tracks. `available` is the ORIGINAL extent of the axis
// (percent units and percent bounds resolve against it). Deterministic and
// integer-only (AVUI-LAY-003).
Distribution distribute(const std::vector<Track>& tracks, std::int32_t available,
                        std::int32_t gap = 0);

} // namespace avui::layout

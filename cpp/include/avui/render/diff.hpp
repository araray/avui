// AVUI render diff engine — bounded differential transactions between two
// frame buffers (AVUI-REN-011; Table 5.4). Emission rules:
//   - maximal styled runs: adjacent cells with equal style merge;
//   - absolute cursor moves only (one move per run, so the move count never
//     exceeds the run count); no relative cursor motion (AVUI-TXT-003);
//   - changed cells separated by at most `diff.gap_tolerance` (default 4)
//     unchanged cells merge into one run;
//   - runs never split a wide grapheme, and differing regions extend to cover
//     the full footprint of any overlapped old wide grapheme;
//   - applying the transaction to the old frame reproduces the new frame
//     exactly (the normative correctness invariant).
// Pure functions, no terminal I/O (AVUI-BCK-005). The diff base advances only
// after a successful backend commit (AVUI-REN-012) — that bookkeeping lives
// in the frame pipeline (TODO(AVUI-REN-012, M1b)).
#pragma once

#include <cstdint>
#include <vector>

#include <avui/render/canvas.hpp>
#include <avui/render/damage.hpp>

namespace avui {

// diff.gap_tolerance default (AVUI-REN-011).
inline constexpr std::int32_t kDiffGapTolerance = 4;

// One styled run at an absolute position; the move to `at` is implicit, so
// each run costs exactly one absolute cursor move.
struct DiffRun {
    Point at;
    Style style;
    std::vector<Cell> cells; // horizontally contiguous on one row
};

struct DiffTransaction {
    std::vector<DiffRun> runs;

    bool empty() const { return runs.empty(); }
    std::size_t move_count() const { return runs.size(); }
};

// Diff two same-sized frames over the whole viewport.
DiffTransaction diff_frames(const Canvas& old_frame, const Canvas& new_frame);

// Diff restricted to the damaged rects (§5.2.6: the diff compares within the
// DamageSet). Cells outside the damage must already compare equal.
DiffTransaction diff_frames(const Canvas& old_frame, const Canvas& new_frame,
                            const DamageSet& damage);

// Apply a transaction to a base frame with full wide-grapheme footprint
// semantics. Postcondition (AVUI-REN-011): if tx = diff_frames(old, next)
// then apply_transaction(old, tx) leaves old == next exactly.
void apply_transaction(Canvas& base, const DiffTransaction& tx);

} // namespace avui

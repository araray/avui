// Diff engine implementation (AVUI-REN-011; worked example in spec §5.2.7).
#include <avui/render/diff.hpp>

#include <stdexcept>

namespace avui {
namespace {

// Extend the changed-cell flags of one row so that no differing region
// begins or ends inside a wide-grapheme footprint — against the old frame
// (full-footprint rewrite) and against the new frame (no split runs).
// Iterates to a fixpoint; each pass only extends the flagged range, so this
// terminates within a row's width.
void extend_wide_footprints(std::vector<char>& changed, const Canvas& oldf,
                            const Canvas& newf, std::int32_t y) {
    const std::int32_t w = oldf.size().width;
    bool again = true;
    while (again) {
        again = false;
        for (std::int32_t x = 0; x < w; ++x) {
            if (!changed[static_cast<std::size_t>(x)]) {
                continue;
            }
            const Cell& oc = oldf.cell(Point{x, y});
            const Cell& nc = newf.cell(Point{x, y});
            if (x > 0 && (oc.continuation || nc.continuation) &&
                !changed[static_cast<std::size_t>(x - 1)]) {
                changed[static_cast<std::size_t>(x - 1)] = 1;
                again = true;
            }
            if (x + 1 < w && (oc.width == 2 || nc.width == 2) &&
                !changed[static_cast<std::size_t>(x + 1)]) {
                changed[static_cast<std::size_t>(x + 1)] = 1;
                again = true;
            }
        }
    }
}

// Emit the maximal styled runs covering [begin, end] of one row, taking all
// content from the new frame. Runs split on style change but never at a
// continuation cell (never split a new wide grapheme, AVUI-REN-011).
void emit_runs(DiffTransaction& tx, const Canvas& newf, std::int32_t y,
               std::int32_t begin, std::int32_t end) {
    std::int32_t run_begin = begin;
    for (std::int32_t x = begin + 1; x <= end; ++x) {
        const bool split =
            x == end || (!newf.cell(Point{x, y}).continuation &&
                         newf.cell(Point{x, y}).style !=
                             newf.cell(Point{run_begin, y}).style);
        if (!split) {
            continue;
        }
        DiffRun run;
        run.at = Point{run_begin, y};
        run.style = newf.cell(Point{run_begin, y}).style;
        for (std::int32_t i = run_begin; i < x; ++i) {
            run.cells.push_back(newf.cell(Point{i, y}));
        }
        tx.runs.push_back(std::move(run));
        run_begin = x;
    }
}

void diff_row(DiffTransaction& tx, const Canvas& oldf, const Canvas& newf,
              std::int32_t y, std::int32_t x_begin, std::int32_t x_end) {
    const std::int32_t w = oldf.size().width;
    std::vector<char> changed(static_cast<std::size_t>(w), 0);
    bool any = false;
    for (std::int32_t x = x_begin; x < x_end; ++x) {
        if (oldf.cell(Point{x, y}) != newf.cell(Point{x, y})) {
            changed[static_cast<std::size_t>(x)] = 1;
            any = true;
        }
    }
    if (!any) {
        return;
    }
    extend_wide_footprints(changed, oldf, newf, y);

    // Group changed cells into segments, merging across gaps of at most
    // diff.gap_tolerance unchanged cells (AVUI-REN-011).
    std::int32_t x = 0;
    while (x < w) {
        if (!changed[static_cast<std::size_t>(x)]) {
            ++x;
            continue;
        }
        std::int32_t end = x; // last changed cell of the segment
        for (std::int32_t nx = x + 1; nx < w; ++nx) {
            if (changed[static_cast<std::size_t>(nx)]) {
                end = nx;
            } else if (nx - end > kDiffGapTolerance) {
                break;
            }
        }
        // The segment [x, end] may stop short of a wide continuation marked
        // at end; extension already guarantees footprints are fully flagged.
        emit_runs(tx, newf, y, x, end + 1);
        x = end + 1;
    }
}

DiffTransaction diff_impl(const Canvas& oldf, const Canvas& newf,
                          const std::vector<Rect>& rects) {
    if (oldf.size() != newf.size()) {
        throw std::invalid_argument(
            "avui::diff_frames: frame sizes must match (epoch bumps promote "
            "full damage instead; AVUI-BCK-011)");
    }
    DiffTransaction tx;
    for (const Rect& r : rects) {
        for (std::int32_t y = r.top(); y < r.bottom(); ++y) {
            diff_row(tx, oldf, newf, y, r.left(), r.right());
        }
    }
    return tx;
}

} // namespace

DiffTransaction diff_frames(const Canvas& old_frame, const Canvas& new_frame) {
    const Size s = old_frame.size();
    return diff_impl(old_frame, new_frame, {Rect{0, 0, s.width, s.height}});
}

DiffTransaction diff_frames(const Canvas& old_frame, const Canvas& new_frame,
                            const DamageSet& damage) {
    return diff_impl(old_frame, new_frame, damage.rects());
}

void apply_transaction(Canvas& base, const DiffTransaction& tx) {
    for (const DiffRun& run : tx.runs) {
        for (std::size_t i = 0; i < run.cells.size(); ++i) {
            const Point p{run.at.x + static_cast<std::int32_t>(i), run.at.y};
            if (run.cells[i].continuation) {
                continue; // written implicitly by the preceding width-2 lead
            }
            base.set_cell(p, run.cells[i]);
        }
    }
}

} // namespace avui

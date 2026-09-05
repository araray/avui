// AVUI virtualization engine — file 05 §6.4 (AVUI-WID-028…031).
// Virtualization separates the logical model from rendered rows: a
// virtualized widget computes the visible range from viewport geometry and
// item metrics, materializes render fragments only for that range plus a
// small overscan margin, and treats selection, cursor, and scroll position
// as logical model state addressed by stable keys — never as properties of
// rendered fragments.
//
// Index-width assumption (§6.4.2): row indices are 32-bit
// (avui::widgets::RowIndex); the contract holds while a model holds fewer
// than 2^32 rows. Keys are nlohmann::json values (equality-comparable);
// models declare their key field (file 06 Table 7.18).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <algorithm>
#include <cstdint>
#include <functional>
#include <optional>
#include <set>
#include <vector>

#include <nlohmann/json.hpp>

namespace avui::widgets {

// 32-bit row indices (§6.4.2 index-width assumption, AVUI-WID-031).
using RowIndex = std::uint32_t;

// One visible-range computation result: the rows inside the viewport plus
// the render window extended by the overscan margin (§6.4.1).
struct VisibleRange {
    RowIndex first = 0;          // first row inside the viewport
    RowIndex count = 0;          // rows inside the viewport
    RowIndex overscan_first = 0; // render window start (first - overscan)
    RowIndex overscan_count = 0; // render window size

    RowIndex overscan_end() const { return overscan_first + overscan_count; }
    RowIndex end() const { return first + count; }
    // C++17 floor (D-04): no defaulted comparison operators.
    bool operator==(const VisibleRange& o) const {
        return first == o.first && count == o.count &&
               overscan_first == o.overscan_first &&
               overscan_count == o.overscan_count;
    }
    bool operator!=(const VisibleRange& o) const { return !(*this == o); }
};

// The pure visible-range function (AVUI-WID-031): a function of viewport
// geometry (scroll offset + viewport rows), item metrics (uniform 1-row
// items), and model state (row count) only — same inputs produce the same
// range, so headless tests are deterministic. Out-of-range scroll offsets
// clamp into [0, row_count).
VisibleRange compute_visible_range(std::uint64_t row_count,
                                   std::int64_t scroll_row,
                                   std::int64_t viewport_rows,
                                   std::uint32_t overscan = 2) noexcept;

// Render-window iteration (AVUI-WID-028): invokes `fn(row)` for exactly the
// rows of the render window [overscan_first, overscan_end) clamped to the
// model — fragment materialization and paint stay O(visible rows +
// overscan) per frame by construction; the logical model is never walked
// beyond the window. Semantic operations (selection, accessibility set
// size, export) operate on the model, not on this window.
template <typename Fn>
void for_each_visible_row(const VisibleRange& range, std::uint64_t row_count,
                          Fn&& fn) {
    const RowIndex last =
        static_cast<RowIndex>(std::min<std::uint64_t>(range.overscan_end(),
                                                      row_count));
    for (RowIndex row = range.overscan_first; row < last; ++row) {
        fn(row);
    }
}

// Stable-key scroll anchor (AVUI-WID-030): the scroll position is anchored
// to a stable record key so prepends, evictions, and insertions above the
// viewport shift content without visibly jumping it. When the anchor key is
// evicted the anchor re-anchors to the nearest surviving row (clamped from
// the anchor's last position) and adopts that row's key — it never resets
// to row zero unless the model is empty (§6.4.2 step 3).
//
// Key lookup is injectable: widgets backed by a keyed model pass `find_key`
// (an O(1)/O(log n) key → row resolution, e.g. KeyedListModel::find);
// without it the anchor falls back to a positional clamp (documented
// interpretation: "nearest surviving key" = the surviving row nearest the
// anchor's last position, which then becomes the new anchor).
class KeyedScrollAnchor {
  public:
    // Logical row → stable key for that row's record.
    using KeyAt = std::function<nlohmann::json(RowIndex row)>;
    // Stable key → current logical row, when the model can resolve keys.
    using FindKey = std::function<std::optional<RowIndex>(const nlohmann::json&)>;

    // The anchored row (first visible row) and its record key.
    RowIndex row() const noexcept { return row_; }
    const std::optional<nlohmann::json>& key() const noexcept { return key_; }

    // Position the anchor at `row` (clamped), adopting that row's key.
    void scroll_to(std::int64_t row, std::uint64_t row_count,
                   const KeyAt& key_at);
    // Move by `delta` rows (clamped); returns the new anchored row.
    RowIndex scroll_by(std::int64_t delta, std::uint64_t row_count,
                       const KeyAt& key_at);

    // Re-resolve the anchor after a model update (sorting, filtering,
    // replacement, provider upsert): the anchor key's new position is used
    // when it survives; when evicted, the row nearest the last position
    // becomes the new anchor (never a reset to row zero unless empty).
    void reanchor(std::uint64_t row_count, const KeyAt& key_at,
                  const FindKey& find_key = {});

  private:
    std::optional<nlohmann::json> key_;
    RowIndex row_ = 0;
};

// The logical cursor of a virtualized widget (AVUI-WID-029): cursor identity
// follows the same stable-key rule as the scroll anchor — a key that
// survives a sort/filter/replacement keeps the cursor on the same record;
// an evicted key clamps to the nearest surviving row. Same mechanics as the
// scroll anchor, hence the alias.
using KeyedCursor = KeyedScrollAnchor;

// The exact eviction-under-scroll marker text of file 06 §7.5 (DS:CMP-022,
// AVUI-DAT-026); UTF-8 for the upward arrow.
inline constexpr const char* kEvictionMarkerText =
    "\xE2\x86\x91 older data evicted";

// Eviction-under-scroll marker state (AVUI-DAT-026, DS:CMP-022). The
// widgets own rendering; this class owns the deterministic state machine.
//
// Raised when a model update both increases the buffer's cumulative
// `dropped` counter and removes the scroll-anchor record while the viewport
// is scrolled away from the tail (the newest record is not visible); the
// widget then clamps the view and pins one marker row above the data rows.
// Cleared when the view returns to the tail, when the model empties, or
// when the evicted anchor record is restored (e.g. by a replacement batch).
// A viewport pinned at the tail never raises the marker — tail evictions
// remain visible through the buffer's `dropped` footer counters.
// Index-vector rebuilds without buffer loss (filtering, sorting,
// replacement) never raise or clear the marker. Counters saturate at the
// 64-bit domain; nothing is unbounded.
class EvictionMarker {
  public:
    // The evicted-anchor identity domain: a JSON scalar or a flat JSON
    // object of scalars (the buffer-identity surrogate).
    using AnchorToken = nlohmann::json;

    bool active() const noexcept { return active_; }
    const AnchorToken& anchor_key() const noexcept { return anchor_key_; }
    std::uint64_t events() const noexcept { return events_; }
    std::uint64_t under_scroll() const noexcept { return under_scroll_; }

    // Fold one model update in. `evicted_anchor` is null or the identity of
    // the scroll-anchor record this update evicted (validated JSON scalar
    // or flat scalar object); `dropped_delta` the non-negative increase of
    // the buffer's cumulative dropped counter; `at_tail` whether the view
    // is pinned to the newest record after the update; `model_empty` where
    // the update left no rows.
    void observe_update(const AnchorToken& evicted_anchor,
                        std::uint64_t dropped_delta, bool at_tail,
                        bool model_empty);
    // Fold a scroll movement in; reaching the tail clears the marker.
    void observe_scroll(bool at_tail);
    // Clear the marker; the saturating counters are retained.
    void clear() noexcept;

  private:
    bool active_ = false;
    AnchorToken anchor_key_ = nlohmann::json();
    std::uint64_t events_ = 0;
    std::uint64_t under_scroll_ = 0;
};

// Stable-key selection set (AVUI-WID-029): selection is logical model state
// — a set of record keys, never row indices — preserved verbatim across
// sorting, filtering, model replacement, and provider updates. Bounded
// (P-7; the SelectionModel bound of Table 7.18). Iteration is deterministic
// (ordered by key) for inspection and snapshots.
class SelectionSet {
  public:
    static constexpr std::size_t kMaxSelections = 4096; // Table 7.18 bound

    // False when the key was already selected or the bound is reached.
    bool select(nlohmann::json key);
    bool deselect(const nlohmann::json& key);
    // True → now selected, false → now deselected (or rejected at bound).
    bool toggle(nlohmann::json key, bool& now_selected);
    void clear();

    bool contains(const nlohmann::json& key) const {
        return keys_.find(key) != keys_.end();
    }
    std::size_t size() const { return keys_.size(); }
    bool empty() const { return keys_.empty(); }
    // Deterministic (key-ordered) snapshot for inspection/persistence.
    std::vector<nlohmann::json> keys() const;

    // Drop keys no longer present in the model (`contains_key` predicate);
    // returns the number pruned. Called on model change so a stale anchor
    // never dangles (AVUI-DAT-031 analogue).
    std::size_t prune(
        const std::function<bool(const nlohmann::json&)>& contains_key);

  private:
    std::set<nlohmann::json> keys_;
};

} // namespace avui::widgets

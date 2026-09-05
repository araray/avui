// AVUI virtualization engine — file 05 §6.4 (AVUI-WID-028…031).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#include <avui/widgets/virtualization.hpp>

#include <algorithm>
#include <cmath>
#include <limits>

#include <avui/widget/widget.hpp>

namespace avui::widgets {
namespace {

std::uint64_t saturating_add(std::uint64_t value, std::uint64_t delta) noexcept {
    const std::uint64_t room =
        std::numeric_limits<std::uint64_t>::max() - value;
    return delta > room ? std::numeric_limits<std::uint64_t>::max()
                        : value + delta;
}

bool is_scalar_json(const nlohmann::json& value) noexcept {
    return value.is_boolean() || value.is_number_integer() ||
           value.is_number_float() || value.is_string();
}

} // namespace

VisibleRange compute_visible_range(std::uint64_t row_count,
                                   std::int64_t scroll_row,
                                   std::int64_t viewport_rows,
                                   std::uint32_t overscan) noexcept {
    VisibleRange r;
    if (row_count == 0 || viewport_rows <= 0) {
        return r; // nothing visible
    }
    const std::int64_t count = static_cast<std::int64_t>(row_count);
    const std::int64_t first = std::clamp(scroll_row, std::int64_t{0}, count - 1);
    const std::int64_t last = std::min(count, first + viewport_rows);
    r.first = static_cast<RowIndex>(first);
    r.count = static_cast<RowIndex>(last - first);
    const std::int64_t os_first =
        std::max(std::int64_t{0}, first - static_cast<std::int64_t>(overscan));
    const std::int64_t os_last =
        std::min(count, last + static_cast<std::int64_t>(overscan));
    r.overscan_first = static_cast<RowIndex>(os_first);
    r.overscan_count = static_cast<RowIndex>(os_last - os_first);
    return r;
}

void KeyedScrollAnchor::scroll_to(std::int64_t row, std::uint64_t row_count,
                                  const KeyAt& key_at) {
    if (row_count == 0) {
        row_ = 0;
        key_.reset();
        return;
    }
    const std::int64_t count = static_cast<std::int64_t>(row_count);
    row_ = static_cast<RowIndex>(std::clamp(row, std::int64_t{0}, count - 1));
    if (key_at) {
        key_ = key_at(row_);
    } else {
        key_.reset();
    }
}

RowIndex KeyedScrollAnchor::scroll_by(std::int64_t delta,
                                      std::uint64_t row_count,
                                      const KeyAt& key_at) {
    scroll_to(static_cast<std::int64_t>(row_) + delta, row_count, key_at);
    return row_;
}

void KeyedScrollAnchor::reanchor(std::uint64_t row_count, const KeyAt& key_at,
                                 const FindKey& find_key) {
    if (row_count == 0) {
        row_ = 0;
        key_.reset();
        return;
    }
    // The anchor key survives: adopt its new position (AVUI-WID-030 —
    // prepends/evictions above the viewport must not visibly jump it).
    if (key_.has_value() && find_key) {
        if (const std::optional<RowIndex> at = find_key(*key_)) {
            row_ = *at;
            return;
        }
    }
    // Anchor evicted (or keys unresolvable): re-anchor to the surviving row
    // nearest the anchor's last position — never a reset to row zero.
    const std::int64_t count = static_cast<std::int64_t>(row_count);
    row_ = static_cast<RowIndex>(
        std::min<std::int64_t>(row_, count - 1));
    if (key_at) {
        key_ = key_at(row_);
    } else {
        key_.reset();
    }
}

bool SelectionSet::select(nlohmann::json key) {
    if (keys_.find(key) != keys_.end()) {
        return false;
    }
    if (keys_.size() >= kMaxSelections) {
        return false; // bounded (P-7); the refusal is visible via size()
    }
    keys_.insert(std::move(key));
    return true;
}

bool SelectionSet::deselect(const nlohmann::json& key) {
    return keys_.erase(key) != 0;
}

bool SelectionSet::toggle(nlohmann::json key, bool& now_selected) {
    if (keys_.erase(key) != 0) {
        now_selected = false;
        return true;
    }
    if (keys_.size() >= kMaxSelections) {
        now_selected = false;
        return false;
    }
    keys_.insert(std::move(key));
    now_selected = true;
    return true;
}

void SelectionSet::clear() { keys_.clear(); }

std::vector<nlohmann::json> SelectionSet::keys() const {
    return std::vector<nlohmann::json>(keys_.begin(), keys_.end());
}

std::size_t SelectionSet::prune(
    const std::function<bool(const nlohmann::json&)>& contains_key) {
    std::size_t pruned = 0;
    for (auto it = keys_.begin(); it != keys_.end();) {
        if (!contains_key(*it)) {
            it = keys_.erase(it);
            ++pruned;
        } else {
            ++it;
        }
    }
    return pruned;
}

void EvictionMarker::observe_update(const AnchorToken& evicted_anchor,
                                    std::uint64_t dropped_delta, bool at_tail,
                                    bool model_empty) {
    if (!evicted_anchor.is_null()) {
        const bool scalar = is_scalar_json(evicted_anchor);
        bool flat_object = false;
        if (evicted_anchor.is_object() && !evicted_anchor.empty()) {
            flat_object = true;
            for (auto it = evicted_anchor.begin();
                 it != evicted_anchor.end(); ++it) {
                if (!is_scalar_json(it.value())) {
                    flat_object = false;
                    break;
                }
            }
        }
        if (!scalar && !flat_object) {
            throw WidgetError(
                "eviction marker anchor identity must be a JSON scalar or a "
                "flat object of scalars");
        }
        if (evicted_anchor.is_number_float() &&
            !std::isfinite(evicted_anchor.get<double>())) {
            throw WidgetError(
                "eviction marker anchor identity must be finite JSON");
        }
    }
    if (model_empty) {
        active_ = false;
        anchor_key_ = nlohmann::json();
        return;
    }
    if (dropped_delta == 0) {
        return;
    }
    if (at_tail) {
        active_ = false;
        anchor_key_ = nlohmann::json();
        return;
    }
    under_scroll_ = saturating_add(under_scroll_, dropped_delta);
    if (!evicted_anchor.is_null()) {
        events_ = saturating_add(events_, 1);
        active_ = true;
        anchor_key_ = evicted_anchor;
    }
}

void EvictionMarker::observe_scroll(bool at_tail) {
    if (at_tail) {
        active_ = false;
        anchor_key_ = nlohmann::json();
    }
}

void EvictionMarker::clear() noexcept {
    active_ = false;
    anchor_key_ = nlohmann::json();
}

} // namespace avui::widgets

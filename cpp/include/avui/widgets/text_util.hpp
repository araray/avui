// Shared text helpers for the baseline widgets (file 05 §6.2): grapheme-
// boundary truncation with an ellipsis marker (file 04 §5.3.3, AVUI-TXT-005)
// and first-line extraction (file 05 §6.2.1 failure states).
//
// Header-only over the M1c text engine. Backend-neutral (AVUI-BCK-005).
// Natural sorting, JSON cell formatting, and revisioned wrap caches live with
// their ListView/Table/TextArea/TextView consumers; this header contains only
// the shared grapheme/display-width primitives they reuse.
#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/layout/overflow.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/width.hpp>

namespace avui::widgets {

// The ellipsis/truncation marker (file 04 §5.3.3); one display cell.
inline constexpr const char* kEllipsis = "\xE2\x80\xA6"; // U+2026

// The first line of `text` (up to '\n'); `truncated` is set when more
// lines follow (file 05 §6.2.1: embedded newlines render the first line
// with a truncation marker).
inline std::string_view first_line(std::string_view text,
                                   bool* truncated = nullptr) {
    const std::size_t nl = text.find('\n');
    if (truncated != nullptr) {
        *truncated = nl != std::string_view::npos;
    }
    return nl == std::string_view::npos ? text : text.substr(0, nl);
}

// Grapheme-cluster prefix map entry over a measured string.
struct ClusterSpan {
    std::size_t byte = 0;   // cluster byte offset
    std::uint32_t cell = 0; // cluster cell offset
    std::uint8_t width = 0; // cluster width in cells
};

inline std::vector<ClusterSpan> cluster_spans(std::string_view text,
                                              const text::TextPolicy& policy) {
    std::vector<ClusterSpan> spans;
    std::uint32_t cell = 0;
    for (const text::GraphemeCluster& c : text::grapheme_clusters(text)) {
        const std::string_view g = text.substr(c.byte_offset, c.byte_length);
        const std::uint8_t w = text::grapheme_width(g, policy);
        spans.push_back({c.byte_offset, cell, w});
        cell += w;
    }
    return spans;
}

// Total display-cell width of the spanned text.
inline std::uint32_t spans_cells(const std::vector<ClusterSpan>& spans) {
    return spans.empty() ? 0 : spans.back().cell + spans.back().width;
}

// Truncate to at most `max_clusters` grapheme clusters (the `max_length`
// bound of §6.2.1 — counted in clusters, never bytes). `max_clusters` == 0
// means unbounded (the property default).
inline std::string_view truncate_clusters(std::string_view text,
                                          std::size_t max_clusters) {
    if (max_clusters == 0) {
        return text;
    }
    std::size_t count = 0;
    for (const text::GraphemeCluster& c : text::grapheme_clusters(text)) {
        ++count;
        if (count == max_clusters) {
            return text.substr(0, c.byte_offset + c.byte_length);
        }
    }
    return text;
}

// Truncate `text` to `max_cells` display cells at grapheme boundaries with
// the ellipsis marker per `placement` (file 04 §5.3.3); `placement` null =
// plain clip (no marker). Text already fitting is returned unchanged.
inline std::string ellipsize(std::string_view text, std::int32_t max_cells,
                             std::optional<layout::EllipsisPlacement> placement,
                             const text::TextPolicy& policy = {}) {
    if (max_cells < 0) {
        max_cells = 0;
    }
    const std::vector<ClusterSpan> spans = cluster_spans(text, policy);
    if (spans_cells(spans) <= static_cast<std::uint32_t>(max_cells)) {
        return std::string(text);
    }
    // Byte offset just past the last cluster whose footprint fits in `cells`.
    const auto prefix_fitting = [&](std::uint32_t cells) -> std::size_t {
        std::size_t end = 0;
        for (std::size_t i = 0; i < spans.size(); ++i) {
            if (spans[i].cell + spans[i].width > cells) {
                break;
            }
            end = (i + 1 < spans.size()) ? spans[i + 1].byte : text.size();
        }
        return end;
    };
    if (!placement.has_value() || max_cells == 0) {
        // Hard clip at the last cluster whose footprint fits (never split a
        // cluster, AVUI-TXT-005).
        return std::string(
            text.substr(0, prefix_fitting(static_cast<std::uint32_t>(max_cells))));
    }
    const std::uint32_t budget = static_cast<std::uint32_t>(max_cells - 1);
    const auto suffix_start = [&](std::uint32_t cells) -> std::size_t {
        std::size_t start = text.size();
        std::uint32_t used = 0;
        for (std::size_t i = spans.size(); i-- > 0;) {
            if (used + spans[i].width > cells) {
                break;
            }
            used += spans[i].width;
            start = spans[i].byte;
        }
        return start;
    };
    switch (*placement) {
    case layout::EllipsisPlacement::End:
        return std::string(text.substr(0, prefix_fitting(budget))) + kEllipsis;
    case layout::EllipsisPlacement::Start:
        return std::string(kEllipsis) +
               std::string(text.substr(suffix_start(budget)));
    case layout::EllipsisPlacement::Middle: {
        const std::uint32_t head = budget / 2 + (budget % 2);
        const std::uint32_t tail = budget / 2;
        return std::string(text.substr(0, prefix_fitting(head))) + kEllipsis +
               std::string(text.substr(suffix_start(tail)));
    }
    }
    return std::string(text);
}

} // namespace avui::widgets

// AVUI text engine — the four text index domains of Table 3.4
// (AVUI-API-001/002, AVUI-DOM-005, AVUI-TXT-004). Byte offset, code-point
// index, grapheme index, and display-cell index are distinct strong types
// with NO implicit conversions: converting between domains requires the text
// content (and, for the cell domain, the width policy) and can fail, so
// every conversion is an explicit function returning PositionResult.
// ByteIndex exists for storage/serialization only — cursor and selection
// APIs use the grapheme or cell domains (byte-offset-only cursors are
// forbidden, AVUI-API-002).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <string_view>
#include <vector>

#include <avui/text/grapheme.hpp>
#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>

namespace avui::text {

// Strong index wrapper; Tag makes each domain a distinct type. Explicit
// construction from size_t only; comparable within the same domain.
template <typename Tag>
class TextIndex {
public:
    constexpr TextIndex() = default;
    explicit constexpr TextIndex(std::size_t v) : value_(v) {}
    constexpr std::size_t value() const { return value_; }

    friend constexpr bool operator==(TextIndex a, TextIndex b) {
        return a.value_ == b.value_;
    }
    friend constexpr bool operator!=(TextIndex a, TextIndex b) {
        return !(a == b);
    }
    friend constexpr bool operator<(TextIndex a, TextIndex b) {
        return a.value_ < b.value_;
    }
    friend constexpr bool operator<=(TextIndex a, TextIndex b) {
        return a.value_ <= b.value_;
    }
    friend constexpr bool operator>(TextIndex a, TextIndex b) {
        return b < a;
    }
    friend constexpr bool operator>=(TextIndex a, TextIndex b) {
        return b <= a;
    }

private:
    std::size_t value_ = 0;
};

struct ByteDomain {};      // Table 3.4: storage/serialization only
struct CodePointDomain {}; // stable across encodings, splits clusters
struct GraphemeDomain {};  // cursor/selection semantics (UAX #29 clusters)
struct CellDomain {};      // hit-testing/painting; a wide grapheme spans 2

using ByteIndex = TextIndex<ByteDomain>;
using CodePointIndex = TextIndex<CodePointDomain>;
using GraphemeIndex = TextIndex<GraphemeDomain>;
using CellIndex = TextIndex<CellDomain>;

enum class PositionError {
    None,
    OutOfRange,  // index beyond the (inclusive) end of the text
    MidCodePoint, // byte index lands inside a UTF-8 sequence
    MidGrapheme, // index lands inside a grapheme cluster
};

// Result of an explicit, potentially failing domain conversion
// (AVUI-API-001). `index` is valid only when ok().
template <typename T>
struct PositionResult {
    T index{};
    PositionError error = PositionError::None;
    bool ok() const { return error == PositionError::None; }
};

namespace detail {

// Per-cluster prefix map: where each cluster starts in every domain.
struct ClusterMapEntry {
    std::size_t byte = 0;
    std::size_t code_point = 0;
    std::uint32_t cell = 0;
    std::uint8_t width = 0; // cluster width in cells
};

inline std::vector<ClusterMapEntry> cluster_map(std::string_view text,
                                                const TextPolicy& policy) {
    std::vector<ClusterMapEntry> map;
    std::size_t cp_count = 0;
    std::uint32_t cell_count = 0;
    for (const GraphemeCluster& c : grapheme_clusters(text)) {
        const std::string_view g = text.substr(c.byte_offset, c.byte_length);
        map.push_back({c.byte_offset, cp_count, cell_count,
                       grapheme_width(g, policy)});
        // Code points per cluster, ill-formed subparts counting as one
        // (U+FFFD substitution semantics, matching grapheme_clusters()).
        std::size_t i = 0;
        while (i < g.size()) {
            const DecodeResult r = decode_one(g, i);
            i += r.status == DecodeStatus::Ok
                     ? r.length
                     : (r.status == DecodeStatus::Invalid ? r.length : 1);
            ++cp_count;
        }
        cell_count += map.back().width;
    }
    return map;
}

template <typename T>
PositionResult<T> fail(PositionError e) {
    return {T{}, e};
}

} // namespace detail

// --- byte <-> code point ---

inline PositionResult<CodePointIndex> byte_to_code_point(std::string_view text,
                                                         ByteIndex idx) {
    if (idx.value() > text.size()) {
        return detail::fail<CodePointIndex>(PositionError::OutOfRange);
    }
    if (idx.value() < text.size()) {
        const auto b = static_cast<unsigned char>(text[idx.value()]);
        if (b >= 0x80 && b <= 0xBF) {
            return detail::fail<CodePointIndex>(PositionError::MidCodePoint);
        }
    }
    std::size_t count = 0, i = 0;
    while (i < idx.value()) {
        const DecodeResult r = decode_one(text, i);
        i += r.status == DecodeStatus::Ok
                 ? r.length
                 : (r.status == DecodeStatus::Invalid ? r.length : 1);
        ++count;
    }
    return {CodePointIndex{count}, PositionError::None};
}

inline PositionResult<ByteIndex> code_point_to_byte(std::string_view text,
                                                    CodePointIndex idx) {
    std::size_t count = 0, i = 0;
    while (i < text.size()) {
        if (count == idx.value()) {
            return {ByteIndex{i}, PositionError::None};
        }
        const DecodeResult r = decode_one(text, i);
        i += r.status == DecodeStatus::Ok
                 ? r.length
                 : (r.status == DecodeStatus::Invalid ? r.length : 1);
        ++count;
    }
    if (count == idx.value()) {
        return {ByteIndex{text.size()}, PositionError::None}; // end position
    }
    return detail::fail<ByteIndex>(PositionError::OutOfRange);
}

// --- byte <-> grapheme ---

inline PositionResult<GraphemeIndex> byte_to_grapheme(std::string_view text,
                                                      ByteIndex idx) {
    if (idx.value() > text.size()) {
        return detail::fail<GraphemeIndex>(PositionError::OutOfRange);
    }
    if (idx.value() < text.size()) {
        const auto b = static_cast<unsigned char>(text[idx.value()]);
        if (b >= 0x80 && b <= 0xBF) {
            return detail::fail<GraphemeIndex>(PositionError::MidCodePoint);
        }
    }
    const std::vector<GraphemeCluster> clusters = grapheme_clusters(text);
    for (std::size_t k = 0; k < clusters.size(); ++k) {
        if (clusters[k].byte_offset == idx.value()) {
            return {GraphemeIndex{k}, PositionError::None};
        }
        if (clusters[k].byte_offset > idx.value()) {
            return detail::fail<GraphemeIndex>(PositionError::MidGrapheme);
        }
    }
    if (idx.value() == text.size()) {
        return {GraphemeIndex{clusters.size()}, PositionError::None};
    }
    return detail::fail<GraphemeIndex>(PositionError::MidGrapheme);
}

inline PositionResult<ByteIndex> grapheme_to_byte(std::string_view text,
                                                  GraphemeIndex idx) {
    const std::vector<GraphemeCluster> clusters = grapheme_clusters(text);
    if (idx.value() < clusters.size()) {
        return {ByteIndex{clusters[idx.value()].byte_offset},
                PositionError::None};
    }
    if (idx.value() == clusters.size()) {
        return {ByteIndex{text.size()}, PositionError::None}; // end position
    }
    return detail::fail<ByteIndex>(PositionError::OutOfRange);
}

// --- code point <-> grapheme (via the byte domain) ---

inline PositionResult<GraphemeIndex>
code_point_to_grapheme(std::string_view text, CodePointIndex idx) {
    const PositionResult<ByteIndex> b = code_point_to_byte(text, idx);
    if (!b.ok()) {
        return detail::fail<GraphemeIndex>(b.error);
    }
    const PositionResult<GraphemeIndex> g = byte_to_grapheme(text, b.index);
    if (!g.ok() && g.error == PositionError::MidCodePoint) {
        // Cannot happen: code_point_to_byte only yields char boundaries.
        return detail::fail<GraphemeIndex>(PositionError::MidGrapheme);
    }
    return g;
}

inline PositionResult<CodePointIndex>
grapheme_to_code_point(std::string_view text, GraphemeIndex idx) {
    const PositionResult<ByteIndex> b = grapheme_to_byte(text, idx);
    if (!b.ok()) {
        return detail::fail<CodePointIndex>(b.error);
    }
    return byte_to_code_point(text, b.index);
}

// --- byte/grapheme <-> display cell (width policy required) ---

inline PositionResult<CellIndex> byte_to_cell(std::string_view text,
                                              ByteIndex idx,
                                              const TextPolicy& policy = {}) {
    if (idx.value() > text.size()) {
        return detail::fail<CellIndex>(PositionError::OutOfRange);
    }
    if (idx.value() < text.size()) {
        const auto b = static_cast<unsigned char>(text[idx.value()]);
        if (b >= 0x80 && b <= 0xBF) {
            return detail::fail<CellIndex>(PositionError::MidCodePoint);
        }
    }
    const std::vector<detail::ClusterMapEntry> map =
        detail::cluster_map(text, policy);
    for (const detail::ClusterMapEntry& e : map) {
        if (e.byte == idx.value()) {
            return {CellIndex{e.cell}, PositionError::None};
        }
        if (e.byte > idx.value()) {
            return detail::fail<CellIndex>(PositionError::MidGrapheme);
        }
    }
    if (idx.value() == text.size()) {
        const std::uint32_t total =
            map.empty() ? 0 : map.back().cell + map.back().width;
        return {CellIndex{total}, PositionError::None};
    }
    return detail::fail<CellIndex>(PositionError::MidGrapheme);
}

// Cell -> byte: hit-testing semantics — a cell index naming the second half
// of a wide grapheme maps to that grapheme's byte offset (the cluster owning
// the cell), it is not an error.
inline PositionResult<ByteIndex> cell_to_byte(std::string_view text,
                                              CellIndex idx,
                                              const TextPolicy& policy = {}) {
    const std::vector<detail::ClusterMapEntry> map =
        detail::cluster_map(text, policy);
    for (const detail::ClusterMapEntry& e : map) {
        if (idx.value() >= e.cell && idx.value() < e.cell + e.width) {
            return {ByteIndex{e.byte}, PositionError::None};
        }
    }
    const std::uint32_t total =
        map.empty() ? 0 : map.back().cell + map.back().width;
    if (idx.value() == total) {
        return {ByteIndex{text.size()}, PositionError::None}; // end position
    }
    return detail::fail<ByteIndex>(PositionError::OutOfRange);
}

inline PositionResult<CellIndex>
grapheme_to_cell(std::string_view text, GraphemeIndex idx,
                 const TextPolicy& policy = {}) {
    const PositionResult<ByteIndex> b = grapheme_to_byte(text, idx);
    if (!b.ok()) {
        return detail::fail<CellIndex>(b.error);
    }
    return byte_to_cell(text, b.index, policy);
}

inline PositionResult<GraphemeIndex>
cell_to_grapheme(std::string_view text, CellIndex idx,
                 const TextPolicy& policy = {}) {
    const PositionResult<ByteIndex> b = cell_to_byte(text, idx, policy);
    if (!b.ok()) {
        return detail::fail<GraphemeIndex>(b.error);
    }
    return byte_to_grapheme(text, b.index);
}

} // namespace avui::text

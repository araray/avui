// AVUI render DisplayList — the serializable, backend-neutral description of
// one committed frame (Schema 5.2 `avui.display/v1`, AVUI-REN-003; Table 3.1).
// Styled cell runs with absolute positioning; THE golden-test artifact, so
// serialization is deterministic (stable key order, integer-only numbers).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <variant>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/geometry.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/cell.hpp>

namespace avui {

// Op: { op: "run", at: Point, style: Style, cells: [Cell] } (Schema 5.2).
// Cells are horizontally contiguous on one row; the style applies to every
// cell of the run.
struct RunOp {
    Point at;
    Style style;
    std::vector<Cell> cells;
};

// Op: { op: "clear", rect: Rect, style: Style } (Schema 5.2).
struct ClearOp {
    Rect rect;
    Style style;
};

using Op = std::variant<RunOp, ClearOp>;

enum class CursorShape : std::uint8_t { Block, Bar, Underline };

// The single effective cursor of §5.2.8 (AVUI-REN-014).
struct Cursor {
    Point at;
    CursorShape shape = CursorShape::Block;
    bool visible = true;
    bool blink = false;
};

inline bool operator==(const Cursor& a, const Cursor& b) {
    return a.at == b.at && a.shape == b.shape && a.visible == b.visible &&
           a.blink == b.blink;
}
inline bool operator!=(const Cursor& a, const Cursor& b) { return !(a == b); }

struct DisplayList {
    static constexpr const char* kSchema = "avui.display/v1";

    std::uint64_t seq = 0;   // Application sequence domain; monotonic w/ gaps
    std::uint64_t epoch = 0; // geometry epoch, bumped on resize settle
    Size size;               // frame dimensions in cells
    std::vector<Op> ops;     // paint order: base view, then overlays low->high
    std::optional<Cursor> cursor;
    std::optional<std::string> title;

    // Canonical JSON (Schema 5.2). nlohmann::json orders object keys
    // lexicographically and no floats are emitted, so serialize() output is
    // deterministic and byte-stable across runs and languages.
    nlohmann::json to_json() const;
    std::string serialize() const { return to_json().dump(); }

    // Parse + validate. Throws std::invalid_argument on schema mismatch or
    // invariant violations (continuation without a lead in the same run,
    // width/continuation inconsistency, run extending beyond `size`).
    static DisplayList from_json(const nlohmann::json& j);
    static DisplayList deserialize(const std::string& bytes);

    bool operator==(const DisplayList& other) const;
    bool operator!=(const DisplayList& other) const { return !(*this == other); }
};

// Schema 5.2 cell/run JSON helpers (exposed for backends and golden tests).
// Note: the serialized Cell carries no style; the run's style field owns it.
nlohmann::json cell_to_json(const Cell& c);
nlohmann::json style_to_json(const Style& s);
nlohmann::json color_to_json(const Color& c); // Default serializes as null
Color color_from_json(const nlohmann::json& j); // null -> Color::default_color()
Style style_from_json(const nlohmann::json& j);

// Compose a full-frame DisplayList from a canvas: one maximal styled run per
// row per style change, default-blank cells skipped, wide graphemes never
// split (a continuation cell is always emitted inside its lead's run).
// seq/epoch/cursor/title are left at their defaults for the caller to fill
// (frame pipeline stage 6, §5.2.5; headless-backend snapshots, AVUI-BCK-008).
DisplayList display_list_from_canvas(const Canvas& canvas);

} // namespace avui

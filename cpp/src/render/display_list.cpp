// DisplayList canonical JSON (Schema 5.2 `avui.display/v1`, AVUI-REN-003).
// Determinism: nlohmann::json objects are std::map-backed (keys serialize in
// lexicographic order) and only integer numbers are emitted, so dump() is a
// pure function of the structure.
#include <avui/render/display_list.hpp>

#include <stdexcept>

namespace avui {
namespace {

[[noreturn]] void fail(const std::string& what) {
    throw std::invalid_argument("avui::DisplayList: " + what);
}

std::string require_string(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_string()) {
        fail(std::string("field '") + key + "' must be a string");
    }
    return v.get<std::string>();
}

std::int32_t require_int(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_number_integer()) {
        fail(std::string("field '") + key + "' must be an integer");
    }
    return v.get<std::int32_t>();
}

bool require_bool(const nlohmann::json& j, const char* key) {
    const auto& v = j.at(key);
    if (!v.is_boolean()) {
        fail(std::string("field '") + key + "' must be a boolean");
    }
    return v.get<bool>();
}

nlohmann::json point_to_json(Point p) {
    return nlohmann::json{{"x", p.x}, {"y", p.y}};
}

Point point_from_json(const nlohmann::json& j) {
    return Point{require_int(j, "x"), require_int(j, "y")};
}

const char* shape_name(CursorShape s) {
    switch (s) {
    case CursorShape::Block:
        return "block";
    case CursorShape::Bar:
        return "bar";
    case CursorShape::Underline:
        return "underline";
    }
    return "block";
}

} // namespace

nlohmann::json color_to_json(const Color& c) {
    switch (c.kind) {
    case Color::Kind::Default:
        return nullptr;
    case Color::Kind::Named:
        return nlohmann::json{{"n", c.index}};
    case Color::Kind::Indexed:
        return nlohmann::json{{"i", c.index}};
    case Color::Kind::Rgb:
        return nlohmann::json{{"r", c.r}, {"g", c.g}, {"b", c.b}};
    }
    return nullptr;
}

Color color_from_json(const nlohmann::json& j) {
    if (j.is_null()) {
        return Color::default_color();
    }
    if (!j.is_object()) {
        fail("color must be an object or null");
    }
    if (j.contains("n")) {
        return Color::named(static_cast<std::uint8_t>(require_int(j, "n")));
    }
    if (j.contains("i")) {
        const auto v = require_int(j, "i");
        if (v < 0 || v > 255) {
            fail("indexed color out of range 0-255");
        }
        return Color::indexed(static_cast<std::uint8_t>(v));
    }
    if (j.contains("r") && j.contains("g") && j.contains("b")) {
        auto chan = [](const nlohmann::json& c, const char* k) {
            const auto v = require_int(c, k);
            if (v < 0 || v > 255) {
                fail("RGB channel out of range 0-255");
            }
            return static_cast<std::uint8_t>(v);
        };
        return Color::rgb(chan(j, "r"), chan(j, "g"), chan(j, "b"));
    }
    fail("unrecognized color encoding");
}

nlohmann::json style_to_json(const Style& s) {
    nlohmann::json attrs{
        {"bold", s.attrs.has(Attr::Bold)},
        {"dim", s.attrs.has(Attr::Dim)},
        {"italic", s.attrs.has(Attr::Italic)},
        {"underline", s.attrs.has(Attr::Underline)},
        {"reverse", s.attrs.has(Attr::Reverse)},
        {"blink", s.attrs.has(Attr::Blink)},
        {"strike", s.attrs.has(Attr::Strike)}};
    if (s.attrs.has(Attr::UnderlineDouble)) {
        attrs["underline-double"] = true;
    }
    if (s.attrs.has(Attr::Conceal)) {
        attrs["conceal"] = true;
    }
    nlohmann::json encoded{
        {"fg", s.fg.has_value() ? color_to_json(*s.fg) : nlohmann::json(nullptr)},
        {"bg", s.bg.has_value() ? color_to_json(*s.bg) : nlohmann::json(nullptr)},
        {"attrs", attrs}};
    // The hyperlink attribute is emitted only when set, so hyperlink-free
    // display lists stay byte-identical (AVUI-REN-002).
    if (s.link.has_value()) {
        encoded["link"] = nlohmann::json{
            {"uri", s.link->uri},
            {"id", s.link->id.has_value() ? nlohmann::json(*s.link->id)
                                          : nlohmann::json(nullptr)}};
    }
    return encoded;
}

Style style_from_json(const nlohmann::json& j) {
    if (!j.is_object()) {
        fail("style must be an object");
    }
    Style s;
    if (!j.at("fg").is_null()) {
        s.fg = color_from_json(j.at("fg"));
    }
    if (!j.at("bg").is_null()) {
        s.bg = color_from_json(j.at("bg"));
    }
    const auto& a = j.at("attrs");
    if (!a.is_object()) {
        fail("style.attrs must be an object");
    }
    Attrs attrs;
    if (require_bool(a, "bold")) {
        attrs = attrs | Attr::Bold;
    }
    if (require_bool(a, "dim")) {
        attrs = attrs | Attr::Dim;
    }
    if (require_bool(a, "italic")) {
        attrs = attrs | Attr::Italic;
    }
    if (require_bool(a, "underline")) {
        attrs = attrs | Attr::Underline;
    }
    if (require_bool(a, "reverse")) {
        attrs = attrs | Attr::Reverse;
    }
    if (require_bool(a, "blink")) {
        attrs = attrs | Attr::Blink;
    }
    if (require_bool(a, "strike")) {
        attrs = attrs | Attr::Strike;
    }
    if (a.contains("underline-double") && require_bool(a, "underline-double")) {
        attrs = attrs | Attr::UnderlineDouble;
    }
    if (a.contains("conceal") && require_bool(a, "conceal")) {
        attrs = attrs | Attr::Conceal;
    }
    s.attrs = attrs;
    if (j.contains("link") && !j.at("link").is_null()) {
        const auto& l = j.at("link");
        if (!l.is_object()) {
            fail("style link must be an object");
        }
        const std::string uri = require_string(l, "uri");
        if (uri.empty()) {
            fail("style link uri must be a non-empty string");
        }
        const auto& id_field = l.at("id");
        std::optional<std::string> id;
        if (!id_field.is_null()) {
            if (!id_field.is_string()) {
                fail("style link id must be a string or null");
            }
            id = id_field.get<std::string>();
        }
        s.link = Hyperlink(uri, id);
    }
    return s;
}

nlohmann::json cell_to_json(const Cell& c) {
    return nlohmann::json{{"g", c.grapheme},
                          {"w", c.width},
                          {"cont", c.continuation},
                          {"link", c.link.has_value() ? nlohmann::json(*c.link)
                                                      : nlohmann::json(nullptr)},
                          {"meta", c.meta}};
}

namespace {

Cell cell_from_json(const nlohmann::json& j) {
    if (!j.is_object()) {
        fail("cell must be an object");
    }
    Cell c;
    c.grapheme = require_string(j, "g");
    const auto w = require_int(j, "w");
    if (w < 0 || w > 2) {
        fail("cell width must be 0, 1, or 2 (Schema 5.2)");
    }
    c.width = static_cast<std::uint8_t>(w);
    c.continuation = require_bool(j, "cont");
    const auto& link = j.at("link");
    if (!link.is_null()) {
        if (!link.is_string()) {
            fail("cell link must be a string or null");
        }
        c.link = link.get<std::string>();
    }
    c.meta = j.at("meta");
    if (!c.well_formed()) {
        fail("cell violates Schema 5.2 (width/continuation/grapheme mismatch)");
    }
    return c;
}

nlohmann::json op_to_json(const Op& op) {
    if (const auto* run = std::get_if<RunOp>(&op)) {
        nlohmann::json cells = nlohmann::json::array();
        for (const Cell& c : run->cells) {
            cells.push_back(cell_to_json(c));
        }
        return nlohmann::json{{"op", "run"},
                              {"at", point_to_json(run->at)},
                              {"style", style_to_json(run->style)},
                              {"cells", std::move(cells)}};
    }
    const auto& clear = std::get<ClearOp>(op);
    return nlohmann::json{{"op", "clear"},
                          {"rect",
                           {{"x", clear.rect.origin.x},
                            {"y", clear.rect.origin.y},
                            {"width", clear.rect.size.width},
                            {"height", clear.rect.size.height}}},
                          {"style", style_to_json(clear.style)}};
}

Op op_from_json(const nlohmann::json& j) {
    const auto kind = require_string(j, "op");
    if (kind == "run") {
        RunOp run;
        run.at = point_from_json(j.at("at"));
        run.style = style_from_json(j.at("style"));
        for (const auto& cj : j.at("cells")) {
            Cell c = cell_from_json(cj);
            c.style = run.style; // the run's style owns every cell (Schema 5.2)
            run.cells.push_back(std::move(c));
        }
        if (run.cells.empty()) {
            fail("run must contain at least one cell");
        }
        if (run.cells.front().continuation) {
            fail("continuation cell without its lead in the same run");
        }
        return Op{std::move(run)};
    }
    if (kind == "clear") {
        ClearOp clear;
        const auto& r = j.at("rect");
        clear.rect = Rect{require_int(r, "x"), require_int(r, "y"),
                          require_int(r, "width"), require_int(r, "height")};
        clear.style = style_from_json(j.at("style"));
        return Op{clear};
    }
    fail("unknown op kind '" + kind + "'");
}

bool op_equal(const Op& a, const Op& b) {
    if (a.index() != b.index()) {
        return false;
    }
    if (const auto* ra = std::get_if<RunOp>(&a)) {
        const auto& rb = std::get<RunOp>(b);
        return ra->at == rb.at && ra->style == rb.style && ra->cells == rb.cells;
    }
    const auto& ca = std::get<ClearOp>(a);
    const auto& cb = std::get<ClearOp>(b);
    return ca.rect == cb.rect && ca.style == cb.style;
}

} // namespace

nlohmann::json DisplayList::to_json() const {
    nlohmann::json ops_json = nlohmann::json::array();
    for (const Op& op : ops) {
        ops_json.push_back(op_to_json(op));
    }
    nlohmann::json cursor_json = nullptr;
    if (cursor.has_value()) {
        cursor_json = nlohmann::json{{"at", point_to_json(cursor->at)},
                                     {"shape", shape_name(cursor->shape)},
                                     {"visible", cursor->visible},
                                     {"blink", cursor->blink}};
    }
    return nlohmann::json{
        {"schema", kSchema},
        {"seq", seq},
        {"epoch", epoch},
        {"size", {{"width", size.width}, {"height", size.height}}},
        {"ops", std::move(ops_json)},
        {"cursor", std::move(cursor_json)},
        {"title",
         title.has_value() ? nlohmann::json(*title) : nlohmann::json(nullptr)}};
}

DisplayList DisplayList::from_json(const nlohmann::json& j) {
    if (!j.is_object()) {
        fail("display list must be an object");
    }
    if (require_string(j, "schema") != kSchema) {
        fail("schema must be 'avui.display/v1'");
    }
    DisplayList dl;
    const auto seq = j.at("seq");
    const auto epoch = j.at("epoch");
    if (!seq.is_number_unsigned() || !epoch.is_number_unsigned()) {
        fail("seq and epoch must be unsigned integers");
    }
    dl.seq = seq.get<std::uint64_t>();
    dl.epoch = epoch.get<std::uint64_t>();
    dl.size = Size{require_int(j.at("size"), "width"),
                   require_int(j.at("size"), "height")};
    for (const auto& oj : j.at("ops")) {
        dl.ops.push_back(op_from_json(oj));
    }
    // Schema 5.2 invariant: no run extends beyond `size`.
    for (const auto& op : dl.ops) {
        if (const auto* run = std::get_if<RunOp>(&op)) {
            const auto end = run->at.x + static_cast<std::int32_t>(run->cells.size());
            if (run->at.y < 0 || run->at.y >= dl.size.height || run->at.x < 0 ||
                end > dl.size.width) {
                fail("run extends beyond the frame size");
            }
        }
    }
    const auto& cursor = j.at("cursor");
    if (!cursor.is_null()) {
        Cursor c;
        c.at = point_from_json(cursor.at("at"));
        const auto shape = require_string(cursor, "shape");
        if (shape == "block") {
            c.shape = CursorShape::Block;
        } else if (shape == "bar") {
            c.shape = CursorShape::Bar;
        } else if (shape == "underline") {
            c.shape = CursorShape::Underline;
        } else {
            fail("unknown cursor shape '" + shape + "'");
        }
        c.visible = require_bool(cursor, "visible");
        c.blink = require_bool(cursor, "blink");
        dl.cursor = c;
    }
    const auto& title = j.at("title");
    if (!title.is_null()) {
        if (!title.is_string()) {
            fail("title must be a string or null");
        }
        dl.title = title.get<std::string>();
    }
    return dl;
}

DisplayList DisplayList::deserialize(const std::string& bytes) {
    return from_json(nlohmann::json::parse(bytes));
}

bool DisplayList::operator==(const DisplayList& other) const {
    if (seq != other.seq || epoch != other.epoch || size != other.size ||
        cursor != other.cursor || title != other.title ||
        ops.size() != other.ops.size()) {
        return false;
    }
    for (std::size_t i = 0; i < ops.size(); ++i) {
        if (!op_equal(ops[i], other.ops[i])) {
            return false;
        }
    }
    return true;
}

DisplayList display_list_from_canvas(const Canvas& canvas) {
    DisplayList dl;
    dl.size = canvas.size();
    for (std::int32_t y = 0; y < canvas.size().height; ++y) {
        std::int32_t x = 0;
        while (x < canvas.size().width) {
            const Cell& lead = canvas.cell(Point{x, y});
            if (lead == Cell::blank() && !lead.continuation) {
                ++x;
                continue;
            }
            RunOp run;
            run.at = Point{x, y};
            run.style = lead.style;
            run.cells.push_back(lead);
            ++x;
            // Extend the run while the style holds; a continuation cell is
            // always included (never split a wide grapheme, AVUI-REN-011),
            // and default-blank cells close the run.
            while (x < canvas.size().width) {
                const Cell& c = canvas.cell(Point{x, y});
                if (c.continuation) {
                    run.cells.push_back(c);
                    ++x;
                    continue;
                }
                if (c == Cell::blank() || c.style != run.style) {
                    break;
                }
                run.cells.push_back(c);
                ++x;
            }
            dl.ops.push_back(std::move(run));
        }
    }
    return dl;
}

} // namespace avui

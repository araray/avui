// DisplayList: Schema 5.2 (`avui.display/v1`) JSON shape, deterministic
// canonical serialization, byte-identical round-trip (AVUI-REN-003).
#include <gtest/gtest.h>

#include <avui/render/display_list.hpp>

namespace {

using avui::Attr;
using avui::Cell;
using avui::ClearOp;
using avui::Color;
using avui::Cursor;
using avui::CursorShape;
using avui::DisplayList;
using avui::Point;
using avui::Rect;
using avui::RunOp;
using avui::Size;
using avui::Style;

DisplayList sample() {
    DisplayList dl;
    dl.seq = 42;
    dl.epoch = 3;
    dl.size = Size{80, 24};

    Style s;
    s.fg = Color::rgb(200, 60, 120);
    s.bg = Color::indexed(244);
    s.attrs = Attr::Bold | Attr::Underline;

    RunOp run;
    run.at = Point{2, 3};
    run.style = s;
    Cell a;
    a.grapheme = "h";
    a.style = s;
    Cell b = a;
    b.grapheme = "i";
    Cell lead = Cell::wide_lead("你", s);
    lead.link = std::string{"https://example.com/x"};
    lead.meta = nlohmann::json{{"role", "greeting"}};
    Cell cont = Cell::wide_continuation(s);
    cont.link = lead.link;
    cont.meta = lead.meta;
    run.cells = {a, b, lead, cont};
    dl.ops.push_back(run);

    ClearOp clear;
    clear.rect = Rect{0, 0, 80, 1};
    clear.style = Style{};
    dl.ops.push_back(clear);

    dl.cursor = Cursor{Point{4, 3}, CursorShape::Bar, true, false};
    dl.title = std::string{"avui demo"};
    return dl;
}

TEST(RenderDisplayList, SchemaShapeIsStable) {
    DisplayList dl;
    dl.seq = 1;
    dl.epoch = 0;
    dl.size = Size{4, 2};
    Style s;
    s.fg = Color::named(2);
    RunOp run;
    run.at = Point{1, 1};
    run.style = s;
    Cell c;
    c.grapheme = "x";
    c.style = s;
    run.cells = {c};
    dl.ops.push_back(run);

    // Golden byte-level expectation: stable key order, integers only.
    const std::string expected =
        R"({"cursor":null,"epoch":0,"ops":[{"at":{"x":1,"y":1},)"
        R"("cells":[{"cont":false,"g":"x","link":null,"meta":null,"w":1}],)"
        R"("op":"run","style":{"attrs":{"blink":false,"bold":false,"dim":false,)"
        R"("italic":false,"reverse":false,"strike":false,"underline":false},)"
        R"("bg":null,"fg":{"n":2}}}],"schema":"avui.display/v1","seq":1,)"
        R"("size":{"height":2,"width":4},"title":null})";
    EXPECT_EQ(dl.serialize(), expected);
}

TEST(RenderDisplayList, SerializeIsDeterministic) {
    const DisplayList dl = sample();
    EXPECT_EQ(dl.serialize(), dl.serialize());
    EXPECT_EQ(dl.to_json().dump(), dl.to_json().dump());
}

TEST(RenderDisplayList, RoundTripIsByteIdentical) {
    const DisplayList dl = sample();
    const std::string bytes = dl.serialize();
    const DisplayList back = DisplayList::deserialize(bytes);
    EXPECT_EQ(back, dl);
    EXPECT_EQ(back.serialize(), bytes); // canonical: byte-identical
}

TEST(RenderDisplayList, NullCursorAndTitleRoundTrip) {
    DisplayList dl;
    dl.size = Size{1, 1};
    const DisplayList back = DisplayList::deserialize(dl.serialize());
    EXPECT_EQ(back, dl);
    EXPECT_FALSE(back.cursor.has_value());
    EXPECT_FALSE(back.title.has_value());
}

TEST(RenderDisplayList, RejectsWrongSchema) {
    auto j = sample().to_json();
    j["schema"] = "avui.display/v2";
    EXPECT_THROW(DisplayList::from_json(j), std::invalid_argument);
}

TEST(RenderDisplayList, RejectsContinuationWithoutLead) {
    auto j = sample().to_json();
    // First cell of the run becomes a bare continuation.
    j["ops"][0]["cells"][0]["g"] = "";
    j["ops"][0]["cells"][0]["w"] = 0;
    j["ops"][0]["cells"][0]["cont"] = true;
    EXPECT_THROW(DisplayList::from_json(j), std::invalid_argument);
}

TEST(RenderDisplayList, RejectsMalformedCellWidth) {
    auto j = sample().to_json();
    j["ops"][0]["cells"][0]["w"] = 3;
    EXPECT_THROW(DisplayList::from_json(j), std::invalid_argument);
    j["ops"][0]["cells"][0]["w"] = 0; // w=0 but cont=false
    EXPECT_THROW(DisplayList::from_json(j), std::invalid_argument);
}

TEST(RenderDisplayList, RejectsRunBeyondSize) {
    DisplayList dl = sample();
    auto& run = std::get<RunOp>(dl.ops[0]);
    run.at = Point{78, 3}; // 78 + 4 cells > 80
    dl.ops[0] = run;
    EXPECT_THROW(DisplayList::from_json(dl.to_json()), std::invalid_argument);
}

TEST(RenderDisplayList, ColorEncodings) {
    const nlohmann::json named_json = nlohmann::json::parse(R"({"n":9})");
    const nlohmann::json indexed_json = nlohmann::json::parse(R"({"i":200})");
    const nlohmann::json rgb_json =
        nlohmann::json::parse(R"({"r":1,"g":2,"b":3})");
    EXPECT_EQ(avui::color_to_json(Color::default_color()), nlohmann::json(nullptr));
    EXPECT_EQ(avui::color_to_json(Color::named(9)), named_json);
    EXPECT_EQ(avui::color_to_json(Color::indexed(200)), indexed_json);
    EXPECT_EQ(avui::color_to_json(Color::rgb(1, 2, 3)), rgb_json);
    EXPECT_EQ(avui::color_from_json(nullptr), Color::default_color());
    EXPECT_EQ(avui::color_from_json(named_json), Color::named(9));
    EXPECT_EQ(avui::color_from_json(indexed_json), Color::indexed(200));
    EXPECT_EQ(avui::color_from_json(rgb_json), Color::rgb(1, 2, 3));
    EXPECT_THROW(avui::color_from_json(nlohmann::json::parse(R"({"i":300})")),
                 std::invalid_argument);
    EXPECT_THROW(avui::color_from_json(nlohmann::json::parse(R"({"n":16})")),
                 std::invalid_argument);
}

} // namespace

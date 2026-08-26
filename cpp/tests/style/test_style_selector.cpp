// Style selector surface tests — file 04 §5.5.1 (AVUI-STY-002): every
// bounded form compiles through the shared predicate core; everything beyond
// the surface is a parse error.
#include <gtest/gtest.h>

#include <memory>

#include <avui/style/selector.hpp>

#include "mock_widget.hpp"

namespace avui::style {
namespace {

using test::MockWidget;

struct SelectorFixture {
    tags::TypeRegistry types;
    std::unique_ptr<MockWidget> root; // View "root"
    MockWidget* dialog = nullptr;     // Dialog "dlg"
    MockWidget* save = nullptr;       // Button "save", tag metrics, :disabled
    MockWidget* cancel = nullptr;     // Button "cancel"

    SelectorFixture() {
        for (const char* t : {"View", "Dialog", "Button"})
            types.register_type(t);
        root = std::make_unique<MockWidget>("root", "View");
        dialog = &root->add_child(std::make_unique<MockWidget>("dlg", "Dialog"));
        save = &dialog->add_child(std::make_unique<MockWidget>("save", "Button"));
        save->assign("metrics");
        save->set_state("disabled");
        cancel = &dialog->add_child(std::make_unique<MockWidget>("cancel", "Button"));
    }
};

TEST(StyleSelector, BoundedFormsCompile) {
    SelectorFixture f;
    for (const char* text : {
             "Button",                  // type
             ".metrics",                // class
             "#save",                   // ID
             ":disabled",               // pseudo-state
             "Button.metrics",          // type + class
             "Button:disabled",         // type + pseudo-state
             "Button#save.metrics:disabled", // full compound
             ".a.b",                    // multiple classes
             "Dialog Button",           // descendant
             "View Dialog Button.metrics:disabled", // descendant chain
         }) {
        SelectorResult r = compile_selector(text, &f.types);
        EXPECT_TRUE(r.ok()) << text << " → "
                            << (r.diagnostics.empty() ? "?"
                                                      : r.diagnostics[0].message);
    }
}

TEST(StyleSelector, OutOfSurfaceConstructsRejected) {
    SelectorFixture f;
    for (const char* text : {
             "Dialog > Button",   // child combinator
             "A + B",             // sibling combinator
             "A ~ B",             // general sibling
             "Button, Label",     // OR/group list
             "Button | Label",    // query-surface OR
             "!Button",           // negation
             "*",                 // universal selector
             "agent:*",           // namespace prefix
             "from(code)",        // provenance atom
             "(Button)",          // grouping
             "type:Button",       // explicit query-surface type form
             "ev.* @ Button",     // combined event selector
             "Button::label",     // pseudo-element spelling
             "Button[data-x]",    // attribute selector
             "Button:nth-child(2)", // CSS pseudo-class
             "",                  // empty
             "   ",               // whitespace only
             "Button:",           // dangling state delimiter
             ".a..b",             // dangling class delimiter
         }) {
        SelectorResult r = compile_selector(text, &f.types);
        EXPECT_FALSE(r.ok()) << "accepted out-of-surface: " << text;
        EXPECT_FALSE(r.diagnostics.empty()) << text;
    }
}

TEST(StyleSelector, UnknownPseudoStateRejectedByCore) {
    SelectorFixture f;
    SelectorResult r = compile_selector(":bogus", &f.types);
    ASSERT_FALSE(r.ok());
    bool unknown_state = false;
    for (const auto& d : r.diagnostics)
        if (d.code == "tag.query.unknown_state")
            unknown_state = true;
    EXPECT_TRUE(unknown_state);
}

TEST(StyleSelector, DescendantDepthBound) {
    SelectorFixture f;
    // 9 compounds exceed the depth bound (8, AVUI-TAG-008 analogue).
    SelectorResult r = compile_selector("A A A A A A A A A", &f.types);
    ASSERT_FALSE(r.ok());
    bool depth = false;
    for (const auto& d : r.diagnostics)
        if (d.code == "style.selector.depth")
            depth = true;
    EXPECT_TRUE(depth);
}

TEST(StyleSelector, TruthTable) {
    SelectorFixture f;
    auto matches = [&](std::string_view text, const MockWidget& n) {
        SelectorResult r = compile_selector(text, &f.types);
        EXPECT_TRUE(r.ok()) << text;
        return r.ok() && r.selector->matches(n);
    };

    EXPECT_TRUE(matches("Button", *f.save));
    EXPECT_FALSE(matches("Button", *f.dialog));
    EXPECT_TRUE(matches(".metrics", *f.save));
    EXPECT_FALSE(matches(".metrics", *f.cancel));
    EXPECT_TRUE(matches("#save", *f.save));
    EXPECT_FALSE(matches("#save", *f.cancel));
    EXPECT_TRUE(matches(":disabled", *f.save));
    EXPECT_FALSE(matches(":disabled", *f.cancel));
    EXPECT_TRUE(matches("Button.metrics:disabled", *f.save));
    EXPECT_FALSE(matches("Button.metrics:disabled", *f.cancel));

    // Descendant composition (style-only combinator).
    EXPECT_TRUE(matches("Dialog Button", *f.save));      // direct parent
    EXPECT_TRUE(matches("View Button", *f.save));        // grandparent
    EXPECT_TRUE(matches("View Dialog Button", *f.save)); // full chain
    EXPECT_TRUE(matches("#root .metrics", *f.save));     // id ancestor
    EXPECT_FALSE(matches("Button Dialog", *f.save));     // wrong order
    EXPECT_FALSE(matches("Button Button", *f.save));     // no Button ancestor
    EXPECT_FALSE(matches("Dialog Dialog", *f.save));

    // Pseudo-state is a live projection.
    f.cancel->set_state("disabled");
    EXPECT_TRUE(matches(":disabled", *f.cancel));

    // Unknown type: lint warning, matches nothing (AVUI-TAG-010).
    SelectorResult r = compile_selector("Widget", &f.types);
    ASSERT_TRUE(r.ok());
    EXPECT_FALSE(r.diagnostics.empty()); // tag.query.unknown_type warning
    EXPECT_FALSE(r.selector->matches(*f.save));
}

} // namespace
} // namespace avui::style

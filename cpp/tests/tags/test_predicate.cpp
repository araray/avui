// Predicate core tests — §9.2 grammar/precedence (AVUI-TAG-007), complexity
// envelope (AVUI-TAG-008), compile-once immutable matchers (AVUI-TAG-009),
// reserved-selector diagnostics (AVUI-TAG-010), and the combined selector
// (AVUI-TAG-012). The truth-table corpus is the committed
// data/selector_corpus.jsonl — the shared conformance corpus of AVUI-TAG-011,
// in JSONL so a cross-language driver can consume it later.

#include <fstream>
#include <string>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/tags/predicate.hpp>

#include "mock_node.hpp"

namespace {

using avui::tags::CombinedResult;
using avui::tags::CompileResult;
using avui::tags::DiagSeverity;
using avui::tags::Diagnostic;
using avui::tags::Matcher;
using avui::tags::Provenance;
using avui::tags::Tag;
using avui::tags::compile_combined;
using avui::tags::compile_query;
using avui::tags::compile_widget_targeting;
using avui::tags::test::Fixture;
using avui::tags::test::make_fixture;

std::string data_path(const std::string& name) {
    return std::string(AVUI_TAGS_DATA_DIR) + "/" + name;
}

std::string dump_diags(const std::vector<Diagnostic>& diags) {
    std::string out;
    for (const Diagnostic& d : diags) {
        out += "\n  [" + std::string(d.severity == DiagSeverity::Error
                                          ? "error" : "warning") +
               "] " + d.code + " @" + std::to_string(d.position) + ": " +
               d.message + " (hint: " + d.hint + ")";
    }
    return out;
}

bool has_diag(const std::vector<Diagnostic>& diags, const std::string& code,
              DiagSeverity sev) {
    for (const Diagnostic& d : diags)
        if (d.code == code && d.severity == sev)
            return true;
    return false;
}

std::vector<std::string> match_ids(const Matcher& m,
                                   const std::vector<const avui::tags::test::MockNode*>& nodes) {
    std::vector<std::string> out;
    for (const auto* n : nodes)
        if (m.matches(*n))
            out.emplace_back(n->id());
    return out;
}

TEST(PredicateCore, SelectorCorpus) {
    Fixture f = make_fixture();
    const auto nodes = f.doc_order();

    std::ifstream in(data_path("selector_corpus.jsonl"));
    ASSERT_TRUE(in) << "corpus file missing";
    std::string line;
    std::size_t cases = 0, errors = 0, warns = 0;
    while (std::getline(in, line)) {
        if (line.empty())
            continue;
        ++cases;
        const nlohmann::json j = nlohmann::json::parse(line);
        const std::string q = j.at("q").get<std::string>();
        const std::string comment = j.value("comment", "");
        CompileResult r = compile_query(q, &f.types);

        if (j.count("error")) {
            ++errors;
            EXPECT_FALSE(r.ok()) << "case: " << comment << dump_diags(r.diagnostics);
            EXPECT_TRUE(has_diag(r.diagnostics, j.at("error").get<std::string>(),
                                 DiagSeverity::Error))
                << "case: " << comment << dump_diags(r.diagnostics);
            if (j.count("at")) {
                bool position_ok = false;
                for (const Diagnostic& d : r.diagnostics)
                    if (d.code == j.at("error").get<std::string>() &&
                        d.position == j.at("at").get<std::size_t>())
                        position_ok = true;
                EXPECT_TRUE(position_ok)
                    << "case: " << comment << dump_diags(r.diagnostics);
            }
            // AVUI-TAG-007: diagnostics carry the selector text and a hint.
            for (const Diagnostic& d : r.diagnostics) {
                EXPECT_EQ(d.text, q);
                EXPECT_FALSE(d.hint.empty()) << "case: " << comment;
            }
            continue;
        }
        ASSERT_TRUE(r.ok()) << "case: " << comment << dump_diags(r.diagnostics);
        if (j.count("warn")) {
            ++warns;
            EXPECT_TRUE(has_diag(r.diagnostics, j.at("warn").get<std::string>(),
                                 DiagSeverity::Warning))
                << "case: " << comment << dump_diags(r.diagnostics);
        }
        std::vector<std::string> expect =
            j.at("expect").get<std::vector<std::string>>();
        EXPECT_EQ(match_ids(*r.matcher, nodes), expect)
            << "case: " << comment << dump_diags(r.diagnostics);
    }
    EXPECT_GE(cases, 55u); // corpus shrink guard
    EXPECT_GE(errors, 15u);
    EXPECT_GE(warns, 5u);
}

TEST(PredicateCore, NormalizedTextAndAstEquivalence) {
    // Two selector texts that normalize to the same AST compile to the same
    // matcher (§9.2.1): compact sugar vs explicit AND.
    CompileResult a = compile_query("Table.metrics");
    CompileResult b = compile_query("Table,metrics");
    ASSERT_TRUE(a.ok() && b.ok());
    EXPECT_EQ(avui::tags::describe(a.matcher->root()),
              avui::tags::describe(b.matcher->root()));

    CompileResult c = compile_query("prod , !deprecated");
    ASSERT_TRUE(c.ok());
    EXPECT_EQ(c.normalized_text, "prod , !deprecated"); // interior ws kept
    CompileResult d = compile_query("  prod,!deprecated  ");
    ASSERT_TRUE(d.ok());
    EXPECT_EQ(d.normalized_text, "prod,!deprecated"); // surrounding trimmed
    EXPECT_EQ(avui::tags::describe(c.matcher->root()),
              avui::tags::describe(d.matcher->root()));
}

TEST(PredicateCore, LengthBound) {
    // ≤512 normalized chars (AVUI-TAG-008); 32 tag atoms of 15 chars joined
    // by commas = 511 chars; +1 char = 512 (ok); +2 = 513 (error).
    const std::string atom(15, 'a');
    std::string q511, q512, q513;
    for (int i = 0; i < 32; ++i) {
        if (i) { q511 += ','; q512 += ','; q513 += ','; }
        q511 += atom;
        q512 += atom + (i == 0 ? "b" : "");
        q513 += atom + (i == 0 ? "bc" : "");
    }
    ASSERT_EQ(q511.size(), 511u);
    ASSERT_EQ(q512.size(), 512u);
    ASSERT_EQ(q513.size(), 513u);
    EXPECT_TRUE(compile_query(q511).ok());
    EXPECT_TRUE(compile_query(q512).ok());
    CompileResult r = compile_query(q513);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_diag(r.diagnostics, "tag.query.length", DiagSeverity::Error));
}

TEST(PredicateCore, AtomBound) {
    std::string q64, q65;
    for (int i = 0; i < 65; ++i) {
        if (i) q65 += ',';
        q65 += 'a';
        if (i < 64) {
            if (i) q64 += ',';
            q64 += 'a';
        }
    }
    EXPECT_TRUE(compile_query(q64).ok()) << "64 atoms allowed";
    CompileResult r = compile_query(q65);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_diag(r.diagnostics, "tag.query.atoms", DiagSeverity::Error));
}

TEST(PredicateCore, OrFanoutBound) {
    std::string q16, q17, q17nested = "(";
    for (int i = 0; i < 17; ++i) {
        const std::string t = "a" + std::to_string(i);
        if (i) { q17 += '|'; q17nested += '|'; }
        q17 += t;
        q17nested += t;
        if (i < 16) {
            if (i) q16 += '|';
            q16 += t;
        }
    }
    q17nested += ')';
    EXPECT_TRUE(compile_query(q16).ok()) << "16 OR alternatives allowed";
    CompileResult r = compile_query(q17);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_diag(r.diagnostics, "tag.query.or_fanout", DiagSeverity::Error));
    // The bound is per level: 17 alternatives inside a group also error.
    CompileResult rn = compile_query(q17nested);
    EXPECT_FALSE(rn.ok());
    EXPECT_TRUE(has_diag(rn.diagnostics, "tag.query.or_fanout", DiagSeverity::Error));
}

TEST(PredicateCore, DepthBound) {
    const std::string open8(8, '('), close8(8, ')');
    EXPECT_TRUE(compile_query(open8 + "prod" + close8).ok())
        << "8 levels of parentheses allowed";
    const std::string open9(9, '('), close9(9, ')');
    CompileResult r = compile_query(open9 + "prod" + close9);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_diag(r.diagnostics, "tag.query.depth", DiagSeverity::Error));
}

TEST(PredicateCore, DesugaredAtomsCountAgainstTheBound) {
    // Table.x desugars to 2 atoms; 32 compact forms = 64 atoms (ok), 33 = 65.
    std::string q32, q33;
    for (int i = 0; i < 33; ++i) {
        const std::string t = "Table.t" + std::to_string(i);
        if (i) q33 += ',';
        q33 += t;
        if (i < 32) {
            if (i) q32 += ',';
            q32 += t;
        }
    }
    avui::tags::TypeRegistry types;
    types.register_type("Table");
    EXPECT_TRUE(compile_query(q32, &types).ok());
    CompileResult r = compile_query(q33, &types);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_diag(r.diagnostics, "tag.query.atoms", DiagSeverity::Error));
}

TEST(PredicateCore, CompileOnceImmutableMatcher) {
    // AVUI-TAG-009: the matcher is compiled once and reused; evaluation is a
    // pure function of (matcher, node) — mutating the node is observed, the
    // matcher never changes.
    avui::tags::test::MockNode node("w", "Button");
    CompileResult r = compile_query("prod");
    ASSERT_TRUE(r.ok());
    const Matcher m = *r.matcher; // copyable, immutable value
    EXPECT_FALSE(m.matches(node));
    node.assign("prod", Provenance::Code);
    EXPECT_TRUE(m.matches(node));
    node.unassign(Tag::parse("prod"), Provenance::Code);
    EXPECT_FALSE(m.matches(node));
    EXPECT_EQ(m.normalized_text(), "prod");
    EXPECT_EQ(m.atom_count(), 1u);
}

// --- combined selector (AVUI-TAG-012) ---

avui::Event make_event(const std::string& type) {
    avui::Event e;
    e.type = type;
    e.validate();
    return e;
}

TEST(CombinedSelector, ParseAndEvaluate) {
    Fixture f = make_fixture();
    avui::tags::test::MockNode* metrics = f.find("metrics");
    const avui::tags::test::MockNode* help = f.find("help");
    metrics->assign("hosts", Provenance::Code);

    CombinedResult r = compile_combined("table.cell_activated@hosts", &f.types);
    ASSERT_TRUE(r.ok()) << dump_diags(r.diagnostics);
    EXPECT_FALSE(r.selector->widget_targeting_valid());
    EXPECT_TRUE(r.selector->matches(make_event("table.cell_activated"), metrics));
    EXPECT_FALSE(r.selector->matches(make_event("table.cell_activated"), help));
    EXPECT_FALSE(r.selector->matches(make_event("widget.activated"), metrics));
    // A present query requires a non-null origin.
    EXPECT_FALSE(r.selector->matches(make_event("table.cell_activated"), nullptr));
}

TEST(CombinedSelector, TrailingGlob) {
    Fixture f = make_fixture();
    CombinedResult r = compile_combined("table.*", &f.types);
    ASSERT_TRUE(r.ok());
    EXPECT_TRUE(r.selector->matches(make_event("table.cell_activated"), nullptr));
    EXPECT_FALSE(r.selector->matches(make_event("timer.fired"), nullptr));
    EXPECT_FALSE(r.selector->matches(make_event("widget.activated"), nullptr));
    // A glob pattern is not '*' — invalid for widget-targeting use.
    EXPECT_FALSE(r.selector->widget_targeting_valid());
}

TEST(CombinedSelector, WidgetTargetingRule) {
    Fixture f = make_fixture();
    // In widget-targeting surfaces the event pattern must be '*' or absent
    // (AVUI-TAG-012).
    CombinedResult glob = compile_combined("table.*", &f.types);
    ASSERT_TRUE(glob.ok());
    EXPECT_FALSE(glob.selector->widget_targeting_valid());

    CombinedResult star = compile_combined("*@prod,!deprecated", &f.types);
    ASSERT_TRUE(star.ok());
    EXPECT_TRUE(star.selector->widget_targeting_valid());
    const avui::tags::test::MockNode* header = f.find("header");
    EXPECT_TRUE(star.selector->matches(make_event("timer.fired"), header));
    // A present query requires a non-null origin.
    EXPECT_FALSE(star.selector->matches(make_event("user.custom"), nullptr));

    CompileResult plain = compile_widget_targeting("prod,!deprecated", &f.types);
    ASSERT_TRUE(plain.ok());
    CompileResult starred =
        compile_widget_targeting("*@prod,!deprecated", &f.types);
    ASSERT_TRUE(starred.ok());
    EXPECT_EQ(avui::tags::describe(plain.matcher->root()),
              avui::tags::describe(starred.matcher->root()));

    CompileResult bad = compile_widget_targeting("table.*@prod", &f.types);
    EXPECT_FALSE(bad.ok());
    EXPECT_TRUE(
        has_diag(bad.diagnostics, "tag.query.widget_targeting", DiagSeverity::Error));
}

TEST(CombinedSelector, ParseErrors) {
    EXPECT_FALSE(compile_combined("").ok());
    CombinedResult no_pattern = compile_combined("@prod");
    EXPECT_FALSE(no_pattern.ok());
    EXPECT_TRUE(has_diag(no_pattern.diagnostics, "tag.query.event_pattern",
                         DiagSeverity::Error));
    CombinedResult bad_pattern = compile_combined("bad name@prod");
    EXPECT_FALSE(bad_pattern.ok());
    // A second '@' lands in the query half, which rejects it.
    CombinedResult two_at = compile_combined("a@b@c");
    EXPECT_FALSE(two_at.ok());
    // Query-half diagnostics propagate.
    CombinedResult bad_state = compile_combined("*@:bogus");
    EXPECT_FALSE(bad_state.ok());
    EXPECT_TRUE(has_diag(bad_state.diagnostics, "tag.query.unknown_state",
                         DiagSeverity::Error));
}

} // namespace

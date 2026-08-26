// Tag model tests — §9.1.1 normalization/grammar (AVUI-TAG-003), reserved
// namespaces (Table 9.1, AVUI-TAG-001/004), provenance (AVUI-TAG-002/005).
// The normalization table is the committed corpus data/tag_normalization.jsonl
// (JSONL so a cross-language conformance driver can consume it later).

#include <fstream>
#include <sstream>
#include <string>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/tags/tag.hpp>

#include "mock_node.hpp"

namespace {

using avui::tags::Provenance;
using avui::tags::Tag;
using avui::tags::TagError;
using avui::tags::to_string;

std::string data_path(const std::string& name) {
    return std::string(AVUI_TAGS_DATA_DIR) + "/" + name;
}

TagError::Reason reason_from_name(const std::string& s) {
    using R = TagError::Reason;
    if (s == "Empty") return R::Empty;
    if (s == "TooLong") return R::TooLong;
    if (s == "SegmentTooLong") return R::SegmentTooLong;
    if (s == "EmptySegment") return R::EmptySegment;
    if (s == "TooManySegments") return R::TooManySegments;
    if (s == "InvalidCharacter") return R::InvalidCharacter;
    if (s == "InvalidUtf8") return R::InvalidUtf8;
    if (s == "ReservedNamespace") return R::ReservedNamespace;
    ADD_FAILURE() << "unknown reason name in corpus: " << s;
    return R::Empty;
}

TEST(TagModel, NormalizationCorpus) {
    std::ifstream in(data_path("tag_normalization.jsonl"));
    ASSERT_TRUE(in) << "corpus file missing: " << data_path("tag_normalization.jsonl");
    std::string line;
    std::size_t cases = 0, errors = 0;
    while (std::getline(in, line)) {
        if (line.empty())
            continue;
        ++cases;
        const nlohmann::json j = nlohmann::json::parse(line);
        const std::string input = j.at("input").get<std::string>();
        const std::string comment = j.value("comment", "");
        if (j.count("expect")) {
            const std::string expect = j.at("expect").get<std::string>();
            EXPECT_NO_THROW({
                Tag t = Tag::parse(input, "corpus");
                EXPECT_EQ(t.text(), expect) << "case: " << comment;
            }) << "case: " << comment;
        } else {
            ++errors;
            const TagError::Reason want =
                reason_from_name(j.at("error").get<std::string>());
            try {
                Tag::parse(input, "corpus");
                ADD_FAILURE() << "expected error " << j.at("error")
                              << " for case: " << comment;
            } catch (const TagError& e) {
                EXPECT_EQ(e.reason(), want) << "case: " << comment;
                EXPECT_EQ(e.source(), "corpus"); // source location carried
            }
        }
    }
    EXPECT_GE(cases, 25u); // corpus shrink guard
    EXPECT_GE(errors, 10u);
}

TEST(TagModel, InvalidUtf8Rejected) {
    const std::string bad = "abc\xff\xfe"; // not well-formed UTF-8
    try {
        Tag::parse(bad);
        FAIL() << "expected TagError";
    } catch (const TagError& e) {
        EXPECT_EQ(e.reason(), TagError::Reason::InvalidUtf8);
    }
}

TEST(TagModel, NormalizationEquivalence) {
    // The normalized form is the only form ever compared (AVUI-TAG-003).
    EXPECT_EQ(Tag::parse("Agent:Planner"), Tag::parse("agent:planner"));
    EXPECT_EQ(Tag::parse("  PROD "), Tag::parse("prod"));
    EXPECT_NE(Tag::parse("prod"), Tag::parse("prod-2"));
}

TEST(TagModel, NamespaceAccessors) {
    const Tag bare = Tag::parse("prod");
    EXPECT_TRUE(bare.bare());
    EXPECT_EQ(bare.ns(), "");
    EXPECT_EQ(bare.name(), "prod");
    EXPECT_FALSE(bare.in_namespace("prod"));

    const Tag ns = Tag::parse("agent:planner");
    EXPECT_FALSE(ns.bare());
    EXPECT_EQ(ns.ns(), "agent");
    EXPECT_EQ(ns.name(), "planner");
    EXPECT_TRUE(ns.in_namespace("agent"));
    EXPECT_FALSE(ns.in_namespace("os"));
}

TEST(TagModel, ReservedNamespaces) {
    using avui::tags::is_framework_namespace;
    using avui::tags::is_reserved_namespace;
    EXPECT_TRUE(is_reserved_namespace("user"));
    EXPECT_TRUE(is_reserved_namespace("sys"));
    EXPECT_TRUE(is_reserved_namespace("avui"));
    EXPECT_FALSE(is_reserved_namespace("agent"));
    EXPECT_TRUE(is_framework_namespace("sys"));
    EXPECT_TRUE(is_framework_namespace("avui"));
    EXPECT_FALSE(is_framework_namespace("user")); // user is app-reserved

    // AVUI-TAG-004: sys/avui assignment by config/code/theme/plugin is a
    // validation error, for every authority in the closed set.
    for (Provenance p : {Provenance::Config, Provenance::Code,
                         Provenance::Theme, Provenance::Plugin}) {
        for (const char* raw : {"sys:lifecycle", "avui:future"}) {
            try {
                avui::tags::validate_assignment(Tag::parse(raw), p);
                FAIL() << "expected ReservedNamespace for " << raw;
            } catch (const TagError& e) {
                EXPECT_EQ(e.reason(), TagError::Reason::ReservedNamespace);
            }
        }
        // user.* and open namespaces are assignable by applications
        // (AVUI-TAG-001; the framework simply never assigns there).
        EXPECT_NO_THROW(avui::tags::validate_assignment(
            Tag::parse("user:mine"), p));
        EXPECT_NO_THROW(avui::tags::validate_assignment(
            Tag::parse("agent:planner"), p));
    }
}

TEST(TagModel, ProvenanceRoundTrip) {
    for (Provenance p : {Provenance::Config, Provenance::Code,
                         Provenance::Theme, Provenance::Plugin}) {
        Provenance out{};
        ASSERT_TRUE(avui::tags::provenance_from_string(to_string(p), out));
        EXPECT_EQ(out, p);
    }
    Provenance out{};
    EXPECT_FALSE(avui::tags::provenance_from_string("audit", out));
}

TEST(TagModel, MultiAuthorityAssignmentRemoval) {
    // AVUI-TAG-005: removal by one authority removes only its own
    // assignment; the tag persists while any assignment remains.
    avui::tags::test::MockNode node("w", "Button");
    const Tag t = Tag::parse("metrics");
    node.assign(t, Provenance::Config);
    node.assign(t, Provenance::Plugin);
    ASSERT_EQ(node.tag_assignments().size(), 2u);

    EXPECT_TRUE(node.unassign(t, Provenance::Config));
    ASSERT_EQ(node.tag_assignments().size(), 1u);
    EXPECT_EQ(node.tag_assignments()[0].provenance, Provenance::Plugin);

    EXPECT_FALSE(node.unassign(t, Provenance::Theme)); // no such assignment
    EXPECT_TRUE(node.unassign(t, Provenance::Plugin));
    EXPECT_TRUE(node.tag_assignments().empty());
}

} // namespace

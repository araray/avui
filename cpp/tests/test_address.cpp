// Address codec: one-pass encode/decode, canonical comparison form
// (AVUI-CTL-004), chain conformance corpus from Table 3.10 (AVUI-CTL-007).
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/core/address.hpp>

namespace {

using avui::AddressError;

TEST(Address, EncodeSegmentUnreservedPassThrough) {
    EXPECT_EQ(avui::encode_segment("abcXYZ019-._~"), "abcXYZ019-._~");
}

TEST(Address, EncodeSegmentEscapesWithUppercaseHex) {
    EXPECT_EQ(avui::encode_segment("a/b"), "a%2Fb");
    EXPECT_EQ(avui::encode_segment("100%"), "100%25");
    EXPECT_EQ(avui::encode_segment("agent:planner"), "agent%3Aplanner");
    EXPECT_EQ(avui::encode_segment(" "), "%20");
}

TEST(Address, RoundTripAdversarialIds) {
    // Note: "." and ".." are reserved segments (Schema 3.1) and therefore
    // unrepresentable as IDs; they are covered by the rejection test below.
    const std::vector<std::string> ids = {
        "log/errors", "100%", "a b", "agent:planner",
        "\xC3\xA9t\xC3\xA9",                    // "été" (non-ASCII UTF-8)
        "\xE4\xB8\xAD\xE6\x96\x87",             // "中文"
        "%2F",                                  // literal percent stays literal
        "\xF0\x9F\x9A\x80",                     // rocket emoji
    };
    for (const auto& id : ids) {
        EXPECT_EQ(avui::decode_segment(avui::encode_segment(id)), id) << id;
    }
}

TEST(Address, DecodeAcceptsLowercaseHex) {
    EXPECT_EQ(avui::decode_segment("a%2fb"), "a/b");
    EXPECT_EQ(avui::decode_segment("%3a"), ":");
}

TEST(Address, DecodeRejectsMalformedPercentSequences) {
    for (const char* bad : {"%", "%2", "%zz", "%2", "a%", "%x1"}) {
        EXPECT_THROW(avui::decode_segment(bad), AddressError) << bad;
    }
}

TEST(Address, DecodeRejectsNonUtf8Octets) {
    EXPECT_THROW(avui::decode_segment("%FF%FE"), AddressError); // invalid UTF-8
    EXPECT_THROW(avui::decode_segment("%C3"), AddressError);    // truncated
    EXPECT_THROW(avui::decode_segment("%C0%80"), AddressError); // overlong
    EXPECT_THROW(avui::decode_segment("%ED%A0%80"), AddressError); // surrogate
}

TEST(Address, DecodeRejectsReservedSegments) {
    EXPECT_THROW(avui::decode_segment("."), AddressError);
    EXPECT_THROW(avui::decode_segment(".."), AddressError);
    EXPECT_THROW(avui::decode_segment("%2E"), AddressError);
    EXPECT_THROW(avui::decode_segment("%2e%2E"), AddressError);
}

TEST(Address, NoDoubleEncodingInference) {
    // An ID may legitimately contain percent signs; after one decode the
    // remaining "%" sequences are literal (AVUI-CTL-004).
    EXPECT_EQ(avui::decode_segment("%252F"), "%2F");
    EXPECT_EQ(avui::decode_segment("%252F"), avui::decode_segment("%252F"));
    EXPECT_EQ(avui::decode_segment("%252E"), "%2E");
}

TEST(Address, CanonicalComparisonForm) {
    // Lowercase hex and unnecessary encodings canonicalize identically.
    const std::string a = "avui://app/ops/view/main/widget/log%2Ferrors";
    const std::string b = "avui://app/ops/view/main/widget/log%2ferrors";
    EXPECT_EQ(avui::canonicalize(a), avui::canonicalize(b));
    EXPECT_EQ(avui::canonicalize(a),
              "avui://app/ops/view/main/widget/log%2Ferrors");
    // Unreserved octets that were needlessly encoded decode to raw form.
    EXPECT_EQ(avui::canonicalize("avui://app/%6Fps"), "avui://app/ops");
    // Distinct objects stay distinct.
    EXPECT_NE(avui::canonicalize("avui://app/ops/view/a"),
              avui::canonicalize("avui://app/ops/view/b"));
}

TEST(Address, ValidChainCorpus) {
    // Table 3.10: every row attaches directly to the app scope except
    // widget, which needs a view/overlay parent.
    const std::vector<std::string> valid = {
        "avui://app/ops",
        "avui://app/ops/session/s1",
        "avui://app/ops/view/dashboard",
        "avui://app/ops/overlay/menu",
        "avui://app/ops/view/dashboard/widget/process_table",
        "avui://app/ops/overlay/menu/widget/item3",
        "avui://app/ops/provider/proc_poll",
        "avui://app/ops/model/metrics",
        "avui://app/ops/binding/b7",
        "avui://app/ops/command/table.sort",
        "avui://app/ops/selection/current",
        "avui://app/ops/tag/agent%3Aplanner",
        "avui://app/ops/snapshot/snap1",
        "avui://app/ops/approval/ap9",
        "avui://app/ops/diagnostic/d42",
        "avui://app/ops/semantree/dashboard",
    };
    for (const auto& addr : valid) {
        EXPECT_TRUE(avui::validate(addr)) << addr;
    }
}

TEST(Address, InvalidChainCorpus) {
    const std::vector<std::string> invalid = {
        "http://app/ops",                       // wrong scheme
        "avui://",                              // missing app scope
        "avui://view/v",                        // no app scope
        "avui://app/",                          // empty app segment
        "avui://app/ops/widget/w",              // widget without parent scope
        "avui://app/ops/provider/x/widget/y",   // wrong parent class
        "avui://app/ops/view/a/view/b",         // repeated class
        "avui://app/ops/session/a/session/b",   // repeated class
        "avui://app/ops/view/v/widget/w/tag/t", // chain too long
        "avui://app/ops/unknown/x",             // unknown class
        "avui://app/ops/view",                  // dangling class
        "avui://app/ops/view/v/extra",          // dangling segment
        "avui://app/ops//view/v",               // empty segment
        "avui://app/..",                        // reserved app segment
        "avui://app/ops/view/%zz",              // malformed escape
    };
    for (const auto& addr : invalid) {
        EXPECT_FALSE(avui::validate(addr)) << addr;
    }
}

TEST(Address, ParseYieldsDecodedSegmentsAndClass) {
    const auto addr =
        avui::parse("avui://app/ops/view/main/widget/log%2Ferrors");
    EXPECT_EQ(addr.app, "ops");
    ASSERT_EQ(addr.chain.size(), 2u);
    EXPECT_EQ(addr.chain[0], std::make_pair(std::string("view"),
                                            std::string("main")));
    EXPECT_EQ(addr.chain[1], std::make_pair(std::string("widget"),
                                            std::string("log/errors")));
    EXPECT_EQ(addr.object_class(), "widget");

    EXPECT_EQ(avui::parse("avui://app/ops").object_class(), "app");
}

TEST(Address, ErrorCarriesReason) {
    try {
        avui::parse("avui://app/ops/widget/w");
        FAIL() << "expected AddressError";
    } catch (const AddressError& e) {
        EXPECT_EQ(e.reason(), AddressError::Reason::InvalidChain);
    }
    try {
        avui::parse("avui://app/ops/view/%FF");
        FAIL() << "expected AddressError";
    } catch (const AddressError& e) {
        EXPECT_EQ(e.reason(), AddressError::Reason::InvalidUtf8);
    }
}

} // namespace

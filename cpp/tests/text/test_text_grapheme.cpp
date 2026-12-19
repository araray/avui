// Grapheme segmentation tests (AVUI-TXT-001): the full UCD
// GraphemeBreakTest.txt 15.1.0 conformance corpus plus targeted UAX #29
// rule checks.
#include <gtest/gtest.h>

#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <avui/text/grapheme.hpp>
#include <avui/text/utf8.hpp>

namespace {

using avui::text::GraphemeCluster;
using avui::text::grapheme_clusters;
using avui::text::graphemes;

std::vector<std::string> cluster_strings(std::string_view s) {
    std::vector<std::string> out;
    for (std::string_view g : graphemes(s)) {
        out.emplace_back(g);
    }
    return out;
}

TEST(TextGrapheme, AsciiRuns) {
    EXPECT_EQ(cluster_strings("hello"),
              (std::vector<std::string>{"h", "e", "l", "l", "o"}));
    EXPECT_TRUE(grapheme_clusters("").empty());
}

TEST(TextGrapheme, CombiningMarksAttach) {
    // "e" + U+0301 combining acute = one cluster.
    EXPECT_EQ(cluster_strings("e\xcc\x81"), (std::vector<std::string>{"e\xcc\x81"}));
    // Lone combining mark forms its own cluster (GB999 at sot).
    EXPECT_EQ(cluster_strings("\xcc\x81x"),
              (std::vector<std::string>{"\xcc\x81", "x"}));
}

TEST(TextGrapheme, CrLfIsOneCluster) {
    EXPECT_EQ(cluster_strings("a\r\nb"),
              (std::vector<std::string>{"a", "\r\n", "b"}));
}

TEST(TextGrapheme, RegionalIndicatorPairs) {
    const std::string ri = "\xF0\x9F\x87\xA6"; // U+1F1E6
    // Two RIs glue into one flag cluster; three break 2+1.
    EXPECT_EQ(cluster_strings(ri + ri), (std::vector<std::string>{ri + ri}));
    EXPECT_EQ(cluster_strings(ri + ri + ri),
              (std::vector<std::string>{ri + ri, ri}));
    EXPECT_EQ(cluster_strings(ri + ri + ri + ri),
              (std::vector<std::string>{ri + ri, ri + ri}));
}

TEST(TextGrapheme, ZwjEmojiSequences) {
    // 👨‍👩‍👧‍👦 = 4 pictographs joined by ZWJ: one cluster (GB11 + GB9).
    const std::string family =
        "\xF0\x9F\x91\xA8\xE2\x80\x8D\xF0\x9F\x91\xA9\xE2\x80\x8D"
        "\xF0\x9F\x91\xA7\xE2\x80\x8D\xF0\x9F\x91\xA6";
    EXPECT_EQ(cluster_strings(family), (std::vector<std::string>{family}));
}

TEST(TextGrapheme, HangulJamoSequences) {
    // L V T glue (GB6/7/8): 각
    const std::string hangul = "\xE1\x84\x80\xE1\x85\xA1\xE1\x86\xA8";
    EXPECT_EQ(cluster_strings(hangul), (std::vector<std::string>{hangul}));
}

TEST(TextGrapheme, PrependAndSpacingMark) {
    // U+0600 (Prepend) + 'a', and "a" + U+0903 (SpacingMark, Devanagari).
    EXPECT_EQ(cluster_strings("\xD8\x80" "a"),
              (std::vector<std::string>{"\xD8\x80" "a"}));
    EXPECT_EQ(cluster_strings("a\xE0\xA4\x83"),
              (std::vector<std::string>{"a\xE0\xA4\x83"}));
}

TEST(TextGrapheme, IllFormedMaximalSubpartByteExtents) {
    // An invalid maximal subpart occupies its full byte extent in the
    // cluster record (regression: it used to record length 1 while the
    // decoder advanced by the subpart extent, corrupting every later
    // cluster's byte offset). "\xE1\x80" before 'b' is one subpart of
    // extent 2; "\xF0\x90\x80" before 'c' is one of extent 3. (A surrogate
    // lead like "\xED\xA0\x80" stops at the lead alone: the second byte
    // fails the surrogate range check, so the subpart is extent 1.)
    const std::string ill = "a\xE1\x80" "b\xF0\x90\x80" "c";
    const std::vector<GraphemeCluster> clusters = grapheme_clusters(ill);
    ASSERT_EQ(clusters.size(), std::size_t{5});
    EXPECT_EQ(clusters[0].byte_offset, std::size_t{0});
    EXPECT_EQ(clusters[0].byte_length, std::size_t{1}); // "a"
    EXPECT_EQ(clusters[1].byte_offset, std::size_t{1});
    EXPECT_EQ(clusters[1].byte_length, std::size_t{2}); // E1 80 subpart
    EXPECT_EQ(clusters[2].byte_offset, std::size_t{3});
    EXPECT_EQ(clusters[2].byte_length, std::size_t{1}); // "b"
    EXPECT_EQ(clusters[3].byte_offset, std::size_t{4});
    EXPECT_EQ(clusters[3].byte_length, std::size_t{3}); // F0 90 80 subpart
    EXPECT_EQ(clusters[4].byte_offset, std::size_t{7});
    EXPECT_EQ(clusters[4].byte_length, std::size_t{1}); // "c"
    EXPECT_EQ(clusters[0].byte_offset + clusters[0].byte_length,
             clusters[1].byte_offset);
    EXPECT_EQ(clusters[4].byte_offset + clusters[4].byte_length,
             std::size_t{ill.size()});
}

// --- Full UCD conformance corpus (GraphemeBreakTest.txt, Unicode 15.1.0) ---

struct GbtCase {
    std::string text;                 // UTF-8 encoding of the code points
    std::vector<std::size_t> breaks;  // expected break BYTE offsets (incl. 0, size)
    std::string comment;
    int line = 0;
};

bool parse_gbt_line(const std::string& line, GbtCase& out) {
    const std::string body = line.substr(0, line.find('#'));
    std::istringstream in(body);
    std::string tok;
    std::string text;
    std::vector<std::size_t> breaks;
    bool expect_boundary = true; // every case starts with ÷
    while (in >> tok) {
        if (tok == "\xC3\xB7") {      // ÷ : break here
            expect_boundary = true;
        } else if (tok == "\xC3\x97") { // × : no break here
            expect_boundary = false;
        } else {
            char32_t cp = 0;
            try {
                cp = static_cast<char32_t>(std::stoul(tok, nullptr, 16));
            } catch (...) {
                return false;
            }
            if (expect_boundary) {
                breaks.push_back(text.size());
            }
            avui::text::encode_one(cp, text);
            expect_boundary = false;
        }
    }
    if (text.empty()) {
        return false;
    }
    breaks.push_back(text.size());
    out.text = std::move(text);
    out.breaks = std::move(breaks);
    out.comment = line.substr(line.find('#') + 1);
    return true;
}

TEST(TextGrapheme, GraphemeBreakTestCorpus) {
    std::ifstream f(std::string(AVUI_TEXT_DATA_DIR) + "/GraphemeBreakTest.txt");
    ASSERT_TRUE(f.is_open()) << "missing UCD corpus at " << AVUI_TEXT_DATA_DIR;
    std::string line;
    int cases = 0, line_no = 0;
    while (std::getline(f, line)) {
        ++line_no;
        GbtCase c;
        if (!parse_gbt_line(line, c)) {
            continue;
        }
        ++cases;
        c.line = line_no;
        const std::vector<GraphemeCluster> clusters = grapheme_clusters(c.text);
        std::vector<std::size_t> actual;
        actual.reserve(clusters.size() + 1);
        for (const GraphemeCluster& g : clusters) {
            actual.push_back(g.byte_offset);
        }
        actual.push_back(c.text.size());
        ASSERT_EQ(actual, c.breaks)
            << "line " << c.line << ":" << c.comment;
    }
    EXPECT_GT(cases, 1000) << "corpus should contain thousands of cases";
}

} // namespace

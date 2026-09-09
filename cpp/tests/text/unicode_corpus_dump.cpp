// Unicode mode corpus dump (AVUI-CPP-015 parity harness; task B05-U1).
// Built once per AVUI_UNICODE selection; the two dumps are compared by
// compare_unicode_dumps.py, which enforces zero deviations when the ICU UCD
// version equals the pinned bundled reference and exact equality with the
// declared deviation set otherwise.
//
// Output sections (deterministic, run-length encoded where applicable):
//   header           — implementation name + UCD/ICU versions
//   [gcb]            — grapheme cluster break property per code point range
//   [width-*]        — code_point_width under three TextPolicy variants
//   [corpus]         — GraphemeBreakTest.txt result per corpus line
//   [sanitize]       — hostile-input sanitize() output (hex) + display width
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/unicode_impl.hpp>
#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>

#include "ucd.hpp" // internal seam: property-level parity evidence

namespace {

const char* gcb_name(avui::text::tables::GraphemeBreak g) {
    using avui::text::tables::GraphemeBreak;
    switch (g) {
    case GraphemeBreak::CR: return "CR";
    case GraphemeBreak::LF: return "LF";
    case GraphemeBreak::Control: return "Control";
    case GraphemeBreak::Extend: return "Extend";
    case GraphemeBreak::ZWJ: return "ZWJ";
    case GraphemeBreak::RegionalIndicator: return "RegionalIndicator";
    case GraphemeBreak::Prepend: return "Prepend";
    case GraphemeBreak::SpacingMark: return "SpacingMark";
    case GraphemeBreak::L: return "L";
    case GraphemeBreak::V: return "V";
    case GraphemeBreak::T: return "T";
    case GraphemeBreak::LV: return "LV";
    case GraphemeBreak::LVT: return "LVT";
    case GraphemeBreak::Other: break;
    }
    return "Other";
}

template <typename F>
void dump_rle(const char* section, F value_of) {
    std::printf("[%s]\n", section);
    char32_t run_lo = 0;
    std::string run_val = value_of(0);
    for (std::uint32_t cp = 1; cp <= 0x110000; ++cp) {
        const std::string v = cp < 0x110000 ? value_of(cp) : std::string();
        if (v != run_val) {
            std::printf("0x%06X-0x%06X %s\n", run_lo, cp - 1, run_val.c_str());
            run_lo = cp;
            run_val = v;
        }
    }
}

struct GbtCase {
    std::string text;
    std::vector<std::size_t> breaks;
};

bool parse_gbt_line(const std::string& line, GbtCase& out) {
    const std::string body = line.substr(0, line.find('#'));
    std::istringstream in(body);
    std::string tok;
    std::string text;
    std::vector<std::size_t> breaks;
    bool expect_boundary = true;
    while (in >> tok) {
        if (tok == "\xC3\xB7") {
            expect_boundary = true;
        } else if (tok == "\xC3\x97") {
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
    return true;
}

void dump_corpus(const char* data_dir) {
    std::printf("[corpus]\n");
    std::ifstream f(std::string(data_dir) + "/GraphemeBreakTest.txt");
    std::string line;
    int lineno = 0;
    while (std::getline(f, line)) {
        ++lineno;
        GbtCase c;
        if (!parse_gbt_line(line, c)) {
            continue;
        }
        std::vector<std::size_t> got{0};
        for (const auto& cluster : avui::text::grapheme_clusters(c.text)) {
            got.push_back(cluster.byte_offset + cluster.byte_length);
        }
        if (got == c.breaks) {
            std::printf("L%d ok\n", lineno);
        } else {
            std::printf("L%d got=", lineno);
            for (std::size_t b : got) {
                std::printf("%zu.", b);
            }
            std::printf("\n");
        }
    }
}

// Fixed hostile-input corpus (AVUI-TXT-002/006 stress): escape injection,
// unterminated OSC, ill-formed UTF-8, tab-stop width tracking, combining
// floods, ZWJ chains, and an InCB conjunct (GB9c, UCD-15.1-only).
const std::vector<std::string>& hostile_cases() {
    static const std::vector<std::string> cases = {
        "hello",
        "\x1b[31mred\x1b[0m plain",
        "a\x1b]8;;http://example\x07link\x1b]8;;\x07z",
        "truncated-osc \x1b]0;title",
        "ok\xff\x80\xed\xa0\x80tail",
        "ab\tcd",
        "\xE4\xBD\xA0\tx", // wide char shifts the tab stop
        [] {
            std::string s = "e";
            for (int i = 0; i < 300; ++i) {
                s += "\xCC\x81"; // 300x U+0301 combining acute
            }
            return s;
        }(),
        "\xF0\x9F\x91\xA8\xE2\x80\x8D\xF0\x9F\x91\xA9\xE2\x80\x8D\xF0\x9F"
        "\x91\xA7\xE2\x80\x8D\xF0\x9F\x91\xA6 family",
        "x\x00\x01\x1B\x7F\xC2\x9Fy\nnext\tline",
        "abc\xE4\xBD", // truncated tail
        // क् + ZWJ + क (Devanagari conjunct, GB9c in UCD 15.1):
        "\xE0\xA4\x95\xE0\xA5\x8D\xE2\x80\x8D\xE0\xA4\x95 conjunct",
        std::string(1000, 'x'),
    };
    return cases;
}

void dump_sanitize() {
    std::printf("[sanitize]\n");
    std::size_t idx = 0;
    for (const std::string& input : hostile_cases()) {
        const std::string out = avui::text::sanitize(input);
        std::printf("H%zu hex=", idx);
        for (const unsigned char ch : out) {
            std::printf("%02x", ch);
        }
        std::printf(" width=%u\n", avui::text::text_width(out));
        ++idx;
    }
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 2) {
        std::fprintf(stderr, "usage: %s <text-data-dir>\n", argv[0]);
        return 2;
    }
    const auto& info = avui::text::unicode_implementation_info();
    std::printf("implementation=%.*s\n",
                static_cast<int>(info.name.size()), info.name.data());
    std::printf("unicode_version=%.*s\n",
                static_cast<int>(info.unicode_version.size()),
                info.unicode_version.data());
    std::printf("implementation_version=%.*s\n",
                static_cast<int>(info.implementation_version.size()),
                info.implementation_version.data());

    dump_rle("gcb", [](char32_t cp) {
        return std::string(gcb_name(avui::text::ucd::grapheme_break(cp)));
    });
    const avui::text::TextPolicy def;
    dump_rle("width-default", [](char32_t cp) {
        return std::to_string(avui::text::code_point_width(cp));
    });
    dump_rle("width-ambiguous_wide", [](char32_t cp) {
        avui::text::TextPolicy p;
        p.ambiguous_wide = true;
        return std::to_string(avui::text::code_point_width(cp, p));
    });
    dump_rle("width-emoji_narrow", [](char32_t cp) {
        avui::text::TextPolicy p;
        p.emoji_wide = false;
        return std::to_string(avui::text::code_point_width(cp, p));
    });
    (void)def;
    dump_corpus(argv[1]);
    dump_sanitize();
    return 0;
}

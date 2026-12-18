// AVUI golden assertions (AVUI-TEST-041) — the C++ mirror of Python's
// avui.testing.golden: canonical pretty-JSON comparisons for display
// lists and frame histories plus the headless plain-text projection,
// reporting the first mismatch as a difflib-shaped unified diff
// (expected-*/actual-* headers, @@ hunks, three context lines).
//
// The diff machinery is a bounded C++ realization of Python's
// difflib.unified_diff: common prefix/suffix trimming, an LCS table over
// the (bounded) differing middle, one opcode per gap, and the exact
// get_grouped_opcodes(3) grouping. Inputs beyond 4096 lines per side fail
// fast with a bound notice instead of an unbounded diff.
#include <avui/testing/golden.hpp>

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace avui::testing {
namespace {

constexpr std::size_t kMaxDiffLines = 4096;
constexpr std::size_t kLcsMaxLines = 1024;
constexpr std::size_t kDiffContext = 3;

// Python json.dumps(indent=2, sort_keys=True) + "\n" — nlohmann orders
// object keys lexicographically, so dump(2) is byte-equal for these shapes.
std::string pretty(const nlohmann::json& value) {
    return value.dump(2) + "\n";
}

// splitlines(keepends=True): every line keeps its '\n' except a final line
// without one; "" yields no lines.
std::vector<std::string> split_lines(const std::string& text) {
    std::vector<std::string> lines;
    std::size_t pos = 0;
    while (pos < text.size()) {
        const std::size_t newline = text.find('\n', pos);
        if (newline == std::string::npos) {
            lines.push_back(text.substr(pos));
            break;
        }
        lines.push_back(text.substr(pos, newline - pos + 1));
        pos = newline + 1;
    }
    return lines;
}

// One difflib opcode: a tag plus a range in the expected lines and one in
// the actual lines ('e' equal, 'r' replace, 'd' delete, 'i' insert).
struct Opcode {
    char tag = 'e';
    std::size_t a1 = 0, a2 = 0;
    std::size_t b1 = 0, b2 = 0;
};

char gap_tag(bool expected_moved, bool actual_moved) {
    if (expected_moved && actual_moved) return 'r';
    if (expected_moved) return 'd';
    return 'i';
}

// difflib._format_range_unified.
std::string format_range(std::size_t start, std::size_t stop) {
    const std::size_t beginning = start + 1;
    const std::size_t length = stop - start;
    if (length == 1) {
        return std::to_string(beginning);
    }
    if (length == 0) {
        return std::to_string(beginning - 1) + ",0";
    }
    return std::to_string(beginning) + "," + std::to_string(length);
}

// Monotone matched pairs over the two line sequences (suffix-LCS table;
// a match is taken whenever both heads are equal, which is always
// LCS-optimal, and ties advance the expected side like difflib does).
std::vector<std::pair<std::size_t, std::size_t>> lcs_pairs(
    const std::vector<std::string>& expected,
    const std::vector<std::string>& actual) {
    const std::size_t an = expected.size();
    const std::size_t bn = actual.size();
    // cell(i, j) = LCS length of expected[i..], actual[j..]
    std::vector<std::uint32_t> table((an + 1) * (bn + 1), 0);
    const auto cell = [&table, bn](std::size_t i, std::size_t j) {
        return table[i * (bn + 1) + j];
    };
    for (std::size_t i = an; i > 0; --i) {
        const std::size_t row = i - 1;
        for (std::size_t j = bn; j > 0; --j) {
            const std::size_t col = j - 1;
            if (expected[row] == actual[col]) {
                table[row * (bn + 1) + col] = cell(row + 1, col + 1) + 1;
            } else {
                table[row * (bn + 1) + col] =
                    std::max(cell(row + 1, col), cell(row, col + 1));
            }
        }
    }
    std::vector<std::pair<std::size_t, std::size_t>> pairs;
    std::size_t i = 0, j = 0;
    while (i < an || j < bn) {
        if (i < an && j < bn && expected[i] == actual[j]) {
            pairs.emplace_back(i, j);
            ++i;
            ++j;
        } else if (j >= bn || (i < an && cell(i + 1, j) >= cell(i, j + 1))) {
            ++i;
        } else {
            ++j;
        }
    }
    return pairs;
}

// Opcodes over the FULL line sequences: a leading equal (the common
// prefix), the middle edit script (one opcode per gap between LCS
// anchors), and a trailing equal (the common suffix). Consecutive
// equal anchors merge into one run, so the shape matches get_opcodes.
std::vector<Opcode> build_opcodes(const std::vector<std::string>& expected,
                                  const std::vector<std::string>& actual,
                                  std::size_t prefix, std::size_t suffix) {
    const std::size_t an = expected.size();
    const std::size_t bn = actual.size();
    const std::size_t mid_a = an - prefix - suffix;
    const std::size_t mid_b = bn - prefix - suffix;
    std::vector<Opcode> ops;

    const auto push_equal = [&ops](std::size_t a1, std::size_t a2,
                                   std::size_t b1, std::size_t b2) {
        if (!ops.empty() && ops.back().tag == 'e' && ops.back().a2 == a1 &&
            ops.back().b2 == b1) {
            ops.back().a2 = a2;
            ops.back().b2 = b2;
            return;
        }
        Opcode op;
        op.tag = 'e';
        op.a1 = a1;
        op.a2 = a2;
        op.b1 = b1;
        op.b2 = b2;
        ops.push_back(op);
    };
    const auto push_gap = [&ops](std::size_t a1, std::size_t a2,
                                 std::size_t b1, std::size_t b2) {
        if (a1 == a2 && b1 == b2) return;
        Opcode op;
        op.tag = gap_tag(a1 < a2, b1 < b2);
        op.a1 = a1;
        op.a2 = a2;
        op.b1 = b1;
        op.b2 = b2;
        ops.push_back(op);
    };

    if (prefix > 0) {
        push_equal(0, prefix, 0, prefix);
    }
    if (mid_a <= kLcsMaxLines && mid_b <= kLcsMaxLines) {
        const std::vector<std::string> mid_expected(expected.begin() + prefix,
                                                   expected.end() - suffix);
        const std::vector<std::string> mid_actual(actual.begin() + prefix,
                                                  actual.end() - suffix);
        std::size_t consumed_a = 0, consumed_b = 0;
        for (const auto& pair : lcs_pairs(mid_expected, mid_actual)) {
            push_gap(prefix + consumed_a, prefix + pair.first,
                     prefix + consumed_b, prefix + pair.second);
            push_equal(prefix + pair.first, prefix + pair.first + 1,
                      prefix + pair.second, prefix + pair.second + 1);
            consumed_a = pair.first + 1;
            consumed_b = pair.second + 1;
        }
        push_gap(prefix + consumed_a, prefix + mid_a,
                 prefix + consumed_b, prefix + mid_b);
    } else {
        // One whole-block replace: bounded output, still a valid script.
        push_gap(prefix, prefix + mid_a, prefix, prefix + mid_b);
    }
    if (suffix > 0) {
        push_equal(an - suffix, an, bn - suffix, bn);
    }
    return ops;
}

// The exact difflib get_grouped_opcodes(3) port: leading/trailing equal
// opcodes trim to the context window, a long equal run (> 2n) closes the
// current group on its last n lines and opens the next on its first n, and
// the final group is dropped only when it is a single equal opcode.
std::vector<std::vector<Opcode>> grouped_opcodes(std::vector<Opcode> codes) {
    const std::size_t n = kDiffContext;
    if (codes.empty()) {
        Opcode op;
        op.tag = 'e';
        op.a2 = 1;
        op.b2 = 1;
        codes.push_back(op);
    }
    if (codes.front().tag == 'e') {
        Opcode& first = codes.front();
        first.a1 = std::max(first.a1, first.a2 - n);
        first.b1 = std::max(first.b1, first.b2 - n);
    }
    if (codes.back().tag == 'e') {
        Opcode& last = codes.back();
        last.a2 = std::min(last.a2, last.a1 + n);
        last.b2 = std::min(last.b2, last.b1 + n);
    }
    const std::size_t nn = n + n;
    std::vector<std::vector<Opcode>> groups;
    std::vector<Opcode> group;
    for (const Opcode& code : codes) {
        if (code.tag == 'e' && code.a2 - code.a1 > nn) {
            Opcode head = code;
            head.a2 = std::min(code.a2, code.a1 + n);
            head.b2 = std::min(code.b2, code.b1 + n);
            group.push_back(head);
            groups.push_back(group);
            group.clear();
            Opcode tail = code;
            tail.a1 = std::max(code.a1, code.a2 - n);
            tail.b1 = std::max(code.b1, code.b2 - n);
            group.push_back(tail);
        } else {
            group.push_back(code);
        }
    }
    if (!group.empty() && !(group.size() == 1 && group.front().tag == 'e')) {
        groups.push_back(group);
    }
    return groups;
}

// The unified diff body (headers once, then one @@ hunk per group). Lines
// echo the input lines with their own endings.
std::string unified_diff(const std::vector<std::string>& expected,
                         const std::vector<std::string>& actual,
                         const std::string& label) {
    const std::size_t an = expected.size();
    const std::size_t bn = actual.size();
    const std::size_t common = std::min(an, bn);
    std::size_t prefix = 0;
    while (prefix < common && expected[prefix] == actual[prefix]) ++prefix;
    std::size_t suffix = 0;
    while (suffix < common - prefix &&
           expected[an - 1 - suffix] == actual[bn - 1 - suffix]) ++suffix;

    std::string diff;
    bool started = false;
    for (const auto& group :
         grouped_opcodes(build_opcodes(expected, actual, prefix, suffix))) {
        if (!started) {
            started = true;
            diff += "--- expected-" + label + "\n";
            diff += "+++ actual-" + label + "\n";
        }
        diff += "@@ -" + format_range(group.front().a1, group.back().a2) + " +" +
               format_range(group.front().b1, group.back().b2) + " @@\n";
        for (const Opcode& op : group) {
            if (op.tag == 'e') {
                for (std::size_t k = op.a1; k < op.a2; ++k) {
                    diff += " " + expected[k];
                }
            } else {
                if (op.tag == 'r' || op.tag == 'd') {
                    for (std::size_t k = op.a1; k < op.a2; ++k) {
                        diff += "-" + expected[k];
                    }
                }
                if (op.tag == 'r' || op.tag == 'i') {
                    for (std::size_t k = op.b1; k < op.b2; ++k) {
                        diff += "+" + actual[k];
                    }
                }
            }
        }
    }
    return diff;
}

void assert_equal(const std::string& expected_text,
                 const std::string& actual_text, const std::string& label) {
    if (expected_text == actual_text) return;
    const std::vector<std::string> expected = split_lines(expected_text);
    const std::vector<std::string> actual = split_lines(actual_text);
    if (expected.size() > kMaxDiffLines || actual.size() > kMaxDiffLines) {
        throw GoldenDiffError(label + " differs: golden diff input exceeds the " +
                             std::to_string(kMaxDiffLines) + "-line bound");
    }
    throw GoldenDiffError(label + " differs:\n" +
                         unified_diff(expected, actual, label));
}

} // namespace

void assert_plain_text(const backend::HeadlessBackend& actual,
                       std::string_view expected, TrailingSpacePolicy trailing) {
    assert_equal(std::string(expected), actual.plain_text(trailing),
                 "plain-text");
}

void assert_plain_text(std::string_view actual, std::string_view expected,
                       TrailingSpacePolicy) {
    assert_equal(std::string(expected), std::string(actual), "plain-text");
}

void assert_display_list(const DisplayList& actual, const DisplayList& expected,
                        bool ignore_sequence) {
    nlohmann::json actual_json = actual.to_json();
    nlohmann::json expected_json = expected.to_json();
    if (ignore_sequence) {
        actual_json["seq"] = 0;
        expected_json["seq"] = 0;
    }
    assert_equal(pretty(expected_json), pretty(actual_json), "display-list");
}

void assert_display_list(const DisplayList& actual,
                        const std::string& serialized_expected,
                        bool ignore_sequence) {
    assert_display_list(actual, DisplayList::deserialize(serialized_expected),
                      ignore_sequence);
}

void assert_frame_sequence(const std::vector<DisplayList>& actual,
                          const std::vector<DisplayList>& expected,
                          bool ignore_sequence) {
    if (actual.size() != expected.size()) {
        throw GoldenDiffError("frame count differs: expected " +
                             std::to_string(expected.size()) + ", got " +
                             std::to_string(actual.size()));
    }
    for (std::size_t i = 0; i < actual.size(); ++i) {
        try {
            assert_display_list(actual[i], expected[i], ignore_sequence);
        } catch (const GoldenDiffError& error) {
            throw GoldenDiffError("frame " + std::to_string(i) + ": " +
                                 error.what());
        }
    }
}

void assert_frame_sequence(const std::vector<DisplayList>& actual,
                          const std::vector<std::string>& serialized_expected,
                          bool ignore_sequence) {
    std::vector<DisplayList> expected;
    expected.reserve(serialized_expected.size());
    for (const std::string& serialized : serialized_expected) {
        expected.push_back(DisplayList::deserialize(serialized));
    }
    assert_frame_sequence(actual, expected, ignore_sequence);
}

} // namespace avui::testing

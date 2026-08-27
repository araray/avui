// input/keys.hpp implementation.
#include <avui/input/keys.hpp>

#include <algorithm>
#include <array>
#include <cctype>

namespace avui::input {
namespace {

[[noreturn]] void fail(const std::string& what) {
    throw KeyError("avui::input key: " + what);
}

// Named non-printable base keys (canonical spellings, case-insensitive on
// input). Letters/digits/F-keys are handled structurally.
constexpr std::array<const char*, 16> kNamedKeys = {
    "Space",  "Tab",  "Enter", "Esc",      "Backspace", "Delete",
    "Insert", "Home", "End",   "PageUp",   "PageDown",  "Up",
    "Down",   "Left", "Right", "Spacebar", // "Spacebar" accepted as alias
};

std::string ascii_lower(std::string_view s) {
    std::string out(s);
    for (char& c : out) {
        if (c >= 'A' && c <= 'Z') {
            c = static_cast<char>(c - 'A' + 'a');
        }
    }
    return out;
}

} // namespace

std::string KeyChord::canonical() const {
    std::string out;
    for (const std::string_view wanted : kModifierOrder) {
        for (const std::string& m : modifiers) {
            if (m == wanted) {
                if (!out.empty()) {
                    out += '+';
                }
                // Modifier names capitalize in chord spellings ("Ctrl+C").
                out += static_cast<char>(
                    std::toupper(static_cast<unsigned char>(m.front())));
                out += m.substr(1);
            }
        }
    }
    if (!out.empty()) {
        out += '+';
    }
    out += base;
    return out;
}

bool is_known_key_base(std::string_view base) {
    if (base.empty()) {
        return false;
    }
    if (base.size() == 1) {
        const char c = base.front();
        // Letters, digits, and printable punctuation are nameable.
        return c >= 0x21 && c <= 0x7E;
    }
    const std::string folded = ascii_lower(base);
    if (folded.size() >= 2 && folded.front() == 'f') {
        // F1…F24 (§5.6.5).
        int n = 0;
        for (std::size_t i = 1; i < folded.size(); ++i) {
            if (!std::isdigit(static_cast<unsigned char>(folded[i]))) {
                return false;
            }
            n = n * 10 + (folded[i] - '0');
        }
        return n >= 1 && n <= 24;
    }
    for (const char* name : kNamedKeys) {
        if (folded == ascii_lower(name)) {
            return true;
        }
    }
    return false;
}

std::string normalize_key_base(std::string_view base) {
    if (!is_known_key_base(base)) {
        fail("unknown key name '" + std::string(base) + "'");
    }
    if (base.size() == 1) {
        const char c = base.front();
        if (c >= 'a' && c <= 'z') {
            return std::string(1, static_cast<char>(c - 'a' + 'A'));
        }
        return std::string(base);
    }
    const std::string folded = ascii_lower(base);
    if (folded.front() == 'f' && folded.size() >= 2 &&
        std::isdigit(static_cast<unsigned char>(folded[1]))) {
        return "F" + folded.substr(1); // F1…F24, validated above
    }
    for (const char* name : kNamedKeys) {
        if (folded == ascii_lower(name)) {
            // Canonical spelling is the table entry; Spacebar → Space.
            return std::string(name) == "Spacebar" ? "Space" : name;
        }
    }
    fail("unknown key name '" + std::string(base) + "'");
}

KeyChord make_chord(std::string_view base, std::vector<std::string> modifiers) {
    KeyChord chord;
    chord.base = normalize_key_base(base);
    for (std::string& m : modifiers) {
        m = ascii_lower(m);
        const bool known =
            std::any_of(std::begin(kModifierOrder), std::end(kModifierOrder),
                        [&](std::string_view k) { return k == m; });
        if (!known) {
            fail("modifier '" + m + "' is not in {shift, ctrl, alt, meta}");
        }
    }
    std::sort(modifiers.begin(), modifiers.end());
    modifiers.erase(std::unique(modifiers.begin(), modifiers.end()),
                    modifiers.end());
    chord.modifiers = std::move(modifiers);
    return chord;
}

KeyChord parse_key_chord(std::string_view text) {
    if (text.empty()) {
        fail("empty chord");
    }
    // A trailing '+' names the '+' key with the preceding segments as
    // modifiers ("Ctrl++").
    std::string base;
    std::vector<std::string> modifiers;
    std::size_t pos = 0;
    while (true) {
        const std::size_t plus = text.find('+', pos);
        if (plus == std::string_view::npos) {
            base = std::string(text.substr(pos));
            break;
        }
        if (plus == text.size() - 1) {
            if (plus > pos) {
                modifiers.emplace_back(text.substr(pos, plus - pos));
            }
            base = "+";
            break;
        }
        modifiers.emplace_back(text.substr(pos, plus - pos));
        pos = plus + 1;
    }
    return make_chord(base, std::move(modifiers));
}

} // namespace avui::input

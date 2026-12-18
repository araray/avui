// AVUI input key naming — the stable key names of §5.6.5 (AVUI-EVT-004):
// keys arrive as named chords (`Enter`, `Shift+Tab`, `Ctrl+C`, `F1`…`F24`)
// with a modifier set drawn from {shift, ctrl, alt, meta}. Widgets never see
// raw escape bytes or backend key codes (AVUI-EVT-005).
//
// The spec pins the naming scheme by example only; the base-name table here
// (letters, digits, function/navigation/editing keys) is the M2d
// interpretation of "stable named keys" and is the single authority shared
// by input normalization and keymap chord parsing.
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace avui::input {

// Typed key/chord error (unknown base name or modifier, malformed chord).
class KeyError : public Error {
public:
  explicit KeyError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "config.validation_failed";
            options.category = ErrorCategory::Config;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the configuration and retry construction.";
            return options;
        }()) {}
};

// Canonical modifier order inside a chord name (spec examples: "Shift+Tab",
// "Ctrl+C"; combined order is the M2d convention below). The Event record's
// `modifiers` field stays the sorted set of Schema 5.3.
inline constexpr std::string_view kModifierOrder[] = {"ctrl", "alt", "shift",
                                                      "meta"};

// A parsed key chord: a base key name plus a modifier set.
struct KeyChord {
    std::string base;                   // canonical base name (see below)
    std::vector<std::string> modifiers; // sorted, deduplicated (Schema 5.3)

    // Canonical spelling, e.g. "Ctrl+Shift+Left", "Tab", "F5".
    std::string canonical() const;

    bool operator==(const KeyChord& o) const {
        return base == o.base && modifiers == o.modifiers;
    }
};

// Canonical base key names. Letters are uppercase ("A"…"Z"); digits "0"…"9";
// named keys: Space, Tab, Enter, Esc, Backspace, Delete, Insert, Home, End,
// PageUp, PageDown, Up, Down, Left, Right, F1…F24. Punctuation keys are named
// by their character (e.g. "-", "=", "[", "\\").
bool is_known_key_base(std::string_view base);

// Normalize a base name to its canonical spelling (ASCII case-insensitive
// for named keys; letters fold to uppercase). Throws KeyError on unknown
// names. Empty string is an error.
std::string normalize_key_base(std::string_view base);

// Build a chord from a base name and modifiers; validates and sorts the
// modifier set. Throws KeyError.
KeyChord make_chord(std::string_view base,
                    std::vector<std::string> modifiers = {});

// Parse a chord spelling like "Ctrl+Shift+A" / "Shift+Tab" / "F5" /
// "Alt+-" (the final '+'-separated segment is the base key; a trailing "+"
// names the '+' key itself). Throws KeyError on malformed input.
KeyChord parse_key_chord(std::string_view text);

} // namespace avui::input

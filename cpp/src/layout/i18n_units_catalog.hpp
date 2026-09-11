// Embedded English domain catalog for the layout-units user-visible
// messages (I1C migration of the I0 localization foundation). The library
// cannot read ``resources/i18n`` from a source path at run time, so the
// C++ realization embeds the domain slice of the canonical English catalog
// (``resources/i18n/avui.catalog.en.v1.json``, catalog ``avui.framework``)
// verbatim; python/tests/test_domain_messages.py enforces parity of the
// embedded document against the canonical entries, so the two realizations
// render identical English text and the message IDs are the shared
// semantic expectations.
//
// Internal header (avui::layout::detail): not part of the public API
// surface; hosts that want a different language inject their own catalog
// chain through avui::i18n instead.
#pragma once

#include <string_view>

namespace avui::layout::detail {

inline constexpr std::string_view kLayoutUnitsCatalogJson = R"json({
  "catalog_id": "avui.layout",
  "fallback": [],
  "language": "en",
  "messages": {
    "layout.units.empty_spelling": {
      "text": "empty length spelling"
    },
    "layout.units.invalid_length": {
      "comment": "reason is itself a catalog message passed as a text argument; the outer sentence owns the word order.",
      "text": "invalid length {text:text} at character {position:number}: {reason:text}"
    },
    "layout.units.json_spelling_required": {
      "text": "length JSON must be a spelling string"
    },
    "layout.units.minmax_clamp": {
      "text": "minmax cannot clamp another minmax"
    },
    "layout.units.minmax_nest": {
      "text": "minmax cannot nest"
    },
    "layout.units.minmax_order": {
      "text": "minmax minimum exceeds maximum"
    },
    "layout.units.no_numeric_value": {
      "text": "{kind:text} has no numeric value"
    },
    "layout.units.no_standalone_resolution": {
      "text": "{length:text} has no standalone resolution"
    },
    "layout.units.reason.expected_bound": {
      "text": "expected a minmax bound: cells(n) or percent(p)"
    },
    "layout.units.reason.expected_character": {
      "comment": "context is a machine boundary spelling (closing cells bound, ...) and stays untranslated.",
      "text": "expected {character:text} {context:text}"
    },
    "layout.units.reason.expected_integer": {
      "text": "expected a non-negative integer"
    },
    "layout.units.reason.expected_unit": {
      "text": "expected cells(n), percent(p), fr(w), '*', auto, fill, or minmax(...)"
    },
    "layout.units.reason.integer_out_of_range": {
      "text": "integer literal out of range"
    },
    "layout.units.reason.star_shorthand": {
      "text": "'*' is the complete 1fr shorthand"
    },
    "layout.units.trailing_characters": {
      "text": "trailing characters after length"
    },
    "layout.units.value_out_of_range": {
      "comment": "name is a machine unit spelling (cells, percent, fr weight) and stays untranslated.",
      "text": "{name:text} value {value:number} out of range [{minimum:number}, {maximum:number}]"
    }
  },
  "schema": "avui.catalog/v1",
  "version": "1.0.0"
})json";

} // namespace avui::layout::detail

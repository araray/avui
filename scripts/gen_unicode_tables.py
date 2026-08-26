#!/usr/bin/env python3
"""Generate AVUI's bundled Unicode tables (AVUI-TXT-001; [SRC-C D-22] permits
reviewed bundled tables instead of ICU, for cross-language parity with the
future Python port).

Downloads the pinned Unicode Character Database (UCD) 15.1.0 files from
https://www.unicode.org/Public/15.1.0/ucd/ and emits:

  cpp/src/text/unicode_tables.hpp   sorted range tables + binary search
  cpp/tests/text/data/GraphemeBreakTest.txt   UAX #29 conformance corpus

Re-runnable: downloads are cached under build/ucd/<version>/ (gitignored);
delete the cache to force a re-download. Do not edit the generated header by
hand.
"""

import hashlib
import sys
import urllib.request
from pathlib import Path

UNICODE_VERSION = "15.1.0"
BASE_URL = f"https://www.unicode.org/Public/{UNICODE_VERSION}/ucd"

REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = REPO_ROOT / "build" / "ucd" / UNICODE_VERSION
OUT_HEADER = REPO_ROOT / "cpp" / "src" / "text" / "unicode_tables.hpp"
OUT_TEST_DATA = REPO_ROOT / "cpp" / "tests" / "text" / "data" / "GraphemeBreakTest.txt"

UCD_FILES = {
    "GraphemeBreakProperty.txt": "auxiliary/GraphemeBreakProperty.txt",
    "emoji-data.txt": "emoji/emoji-data.txt",
    "EastAsianWidth.txt": "EastAsianWidth.txt",
    "DerivedGeneralCategory.txt": "extracted/DerivedGeneralCategory.txt",
    "DerivedCoreProperties.txt": "DerivedCoreProperties.txt",
    "GraphemeBreakTest.txt": "auxiliary/GraphemeBreakTest.txt",
}


def fetch(name: str, rel: str) -> str:
    """Return the text of a UCD file, using the local cache if present."""
    cache_path = CACHE_DIR / name
    if cache_path.exists():
        return cache_path.read_text(encoding="utf-8")
    url = f"{BASE_URL}/{rel}"
    print(f"downloading {url}", file=sys.stderr)
    with urllib.request.urlopen(url) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    print(f"  sha256 {digest}  ({len(data)} bytes)", file=sys.stderr)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(data)
    return data.decode("utf-8")


def parse_ranges(text: str, wanted: set[str]) -> dict[str, list[tuple[int, int]]]:
    """Parse 'XXXX..YYYY ; Prop' lines; return {prop: [(lo, hi)]} for props in
    `wanted`. Unlisted code points have no entry (default handled by caller)."""
    out: dict[str, list[tuple[int, int]]] = {p: [] for p in wanted}
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        fields = line.split(";")
        if len(fields) < 2:
            continue
        prop = fields[1].strip()
        if prop not in wanted:
            continue
        span = fields[0].strip()
        if ".." in span:
            lo_s, hi_s = span.split("..")
            lo, hi = int(lo_s, 16), int(hi_s, 16)
        else:
            lo = hi = int(span, 16)
        out[prop].append((lo, hi))
    for p in out:
        out[p].sort()
    return out


def merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge adjacent/overlapping ranges (tables are per-property, so ranges
    with the same value that touch can be coalesced)."""
    merged: list[list[int]] = []
    for lo, hi in sorted(ranges):
        if merged and lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return [(lo, hi) for lo, hi in merged]


def emit_bool_table(name: str, ranges: list[tuple[int, int]], comment: str) -> str:
    lines = [f"// {comment} ({len(ranges)} ranges)",
             f"inline constexpr Range {name}[] = {{"]
    for lo, hi in ranges:
        lines.append(f"    {{0x{lo:06X}, 0x{hi:06X}}},")
    lines.append("};")
    return "\n".join(lines)


def main() -> None:
    gbp_text = fetch("GraphemeBreakProperty.txt", UCD_FILES["GraphemeBreakProperty.txt"])
    emoji_text = fetch("emoji-data.txt", UCD_FILES["emoji-data.txt"])
    eaw_text = fetch("EastAsianWidth.txt", UCD_FILES["EastAsianWidth.txt"])
    gc_text = fetch("DerivedGeneralCategory.txt", UCD_FILES["DerivedGeneralCategory.txt"])
    gbt_text = fetch("GraphemeBreakTest.txt", UCD_FILES["GraphemeBreakTest.txt"])

    # --- grapheme break properties (UAX #29) ---
    gbp_props = [
        "CR", "LF", "Control", "Extend", "ZWJ", "Regional_Indicator",
        "Prepend", "SpacingMark", "L", "V", "T", "LV", "LVT",
    ]
    gbp = parse_ranges(gbp_text, set(gbp_props))
    gbp_enum = {  # must match enum class GraphemeBreak in the header prologue
        "Other": 0, "CR": 1, "LF": 2, "Control": 3, "Extend": 4, "ZWJ": 5,
        "Regional_Indicator": 6, "Prepend": 7, "SpacingMark": 8, "L": 9,
        "V": 10, "T": 11, "LV": 12, "LVT": 13,
    }
    gbp_rows: list[tuple[int, int, int]] = []
    for prop in gbp_props:
        for lo, hi in merge(gbp[prop]):
            gbp_rows.append((lo, hi, gbp_enum[prop]))
    gbp_rows.sort()
    # Sanity: no overlaps after per-property merge.
    for (lo1, hi1, _), (lo2, hi2, _) in zip(gbp_rows, gbp_rows[1:]):
        assert lo2 > hi1, f"overlapping GBP ranges {lo1:#x}-{hi1:#x} / {lo2:#x}-{hi2:#x}"

    # --- emoji (emoji-data.txt) ---
    emoji = parse_ranges(emoji_text, {"Extended_Pictographic", "Emoji_Presentation"})
    ext_pict = merge(emoji["Extended_Pictographic"])
    emoji_pres = merge(emoji["Emoji_Presentation"])

    # --- East Asian Width (UAX #11) ---
    eaw = parse_ranges(eaw_text, {"W", "F", "A"})
    eaw_wide = merge(eaw["W"] + eaw["F"])       # F and W both occupy 2 cells
    eaw_ambig = merge(eaw["A"])

    # --- general categories needed for width/control policy ---
    gc = parse_ranges(gc_text, {"Mn", "Me", "Cf", "Cc"})
    zero_width = merge(gc["Mn"] + gc["Me"] + gc["Cf"])
    control = merge(gc["Cc"])

    # --- Indic_Conjunct_Break (DerivedCoreProperties.txt, UAX #29 GB9c) ---
    # Lines look like '094D ; InCB; Linker # ...' (three fields).
    dcp_text = fetch("DerivedCoreProperties.txt",
                     UCD_FILES["DerivedCoreProperties.txt"])
    incb: dict[str, list[tuple[int, int]]] = {"Linker": [], "Consonant": [],
                                              "Extend": []}
    for line in dcp_text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        fields = [f.strip() for f in line.split(";")]
        if len(fields) < 3 or fields[1] != "InCB" or fields[2] not in incb:
            continue
        span = fields[0]
        if ".." in span:
            lo_s, hi_s = span.split("..")
            rng = (int(lo_s, 16), int(hi_s, 16))
        else:
            rng = (int(span, 16), int(span, 16))
        incb[fields[2]].append(rng)
    incb_linker = merge(incb["Linker"])
    incb_consonant = merge(incb["Consonant"])
    # GB9c's ExtCccZwj class = InCB=Extend plus ZWJ itself.
    incb_extend = merge(incb["Extend"] + [(0x200D, 0x200D)])

    header = f"""// AUTO-GENERATED by scripts/gen_unicode_tables.py — DO NOT EDIT.
// Unicode Character Database {UNICODE_VERSION} (pinned; [SRC-C D-22]).
// Sources: {BASE_URL}/{{auxiliary/GraphemeBreakProperty.txt,
//   emoji/emoji-data.txt, EastAsianWidth.txt, DerivedCoreProperties.txt,
//   extracted/DerivedGeneralCategory.txt}}
// Regenerate: python3 scripts/gen_unicode_tables.py
//
// Sorted, non-overlapping, merge-coalesced range tables with binary-search
// lookup. Unlisted code points take the documented default (Other / not
// emoji / neither wide nor ambiguous / not zero-width / not control).
#pragma once

#include <cstddef>
#include <cstdint>

namespace avui::text::tables {{

inline constexpr char kUnicodeVersion[] = "{UNICODE_VERSION}";

struct Range {{
    std::uint32_t lo;
    std::uint32_t hi;
}};

struct PropRange {{
    std::uint32_t lo;
    std::uint32_t hi;
    std::uint8_t value;
}};

// UAX #29 grapheme cluster break properties. The numeric values are pinned
// by the generator; Other (the default) is 0.
enum class GraphemeBreak : std::uint8_t {{
    Other = 0,
    CR = 1,
    LF = 2,
    Control = 3,
    Extend = 4,
    ZWJ = 5,
    RegionalIndicator = 6,
    Prepend = 7,
    SpacingMark = 8,
    L = 9,
    V = 10,
    T = 11,
    LV = 12,
    LVT = 13,
}};

inline bool in_ranges(const Range* table, std::size_t count, char32_t cp) {{
    std::size_t lo = 0, hi = count;
    const auto u = static_cast<std::uint32_t>(cp);
    while (lo < hi) {{
        const std::size_t mid = lo + (hi - lo) / 2;
        if (u < table[mid].lo) {{
            hi = mid;
        }} else if (u > table[mid].hi) {{
            lo = mid + 1;
        }} else {{
            return true;
        }}
    }}
    return false;
}}

inline GraphemeBreak grapheme_break(const PropRange* table, std::size_t count,
                                    char32_t cp) {{
    std::size_t lo = 0, hi = count;
    const auto u = static_cast<std::uint32_t>(cp);
    while (lo < hi) {{
        const std::size_t mid = lo + (hi - lo) / 2;
        if (u < table[mid].lo) {{
            hi = mid;
        }} else if (u > table[mid].hi) {{
            lo = mid + 1;
        }} else {{
            return static_cast<GraphemeBreak>(table[mid].value);
        }}
    }}
    return GraphemeBreak::Other;
}}

// --- UAX #29: grapheme cluster break properties ({len(gbp_rows)} ranges) ---
inline constexpr PropRange kGraphemeBreak[] = {{
"""
    for lo, hi, v in gbp_rows:
        header += f"    {{0x{lo:06X}, 0x{hi:06X}, {v}}},\n"
    header += "};\n\n"

    header += emit_bool_table("kExtendedPictographic", ext_pict,
                              "emoji-data.txt: Extended_Pictographic (UAX #29 GB11, emoji width)")
    header += "\n\n"
    header += emit_bool_table("kEmojiPresentation", emoji_pres,
                              "emoji-data.txt: Emoji_Presentation (emoji width; covers regional indicators)")
    header += "\n\n"
    header += emit_bool_table("kEawWide", eaw_wide,
                              "EastAsianWidth.txt: W and F (UAX #11: 2 display cells)")
    header += "\n\n"
    header += emit_bool_table("kEawAmbiguous", eaw_ambig,
                              "EastAsianWidth.txt: A (unicode.ambiguous_width policy, AVUI-TXT-001)")
    header += "\n\n"
    header += emit_bool_table("kZeroWidth", zero_width,
                              "DerivedGeneralCategory.txt: Mn + Me + Cf (zero display width; includes ZWJ)")
    header += "\n\n"
    header += emit_bool_table("kControl", control,
                              "DerivedGeneralCategory.txt: Cc (control chars; AVUI-TXT-002 policy)")
    header += "\n\n"
    header += emit_bool_table("kIncbLinker", incb_linker,
                              "DerivedCoreProperties.txt: InCB=Linker (UAX #29 GB9c)")
    header += "\n\n"
    header += emit_bool_table("kIncbConsonant", incb_consonant,
                              "DerivedCoreProperties.txt: InCB=Consonant (UAX #29 GB9c)")
    header += "\n\n"
    header += emit_bool_table("kIncbExtend", incb_extend,
                              "DerivedCoreProperties.txt: InCB=Extend plus ZWJ (GB9c ExtCccZwj)")
    header += f"""
inline constexpr std::size_t kGraphemeBreakCount =
    sizeof(kGraphemeBreak) / sizeof(kGraphemeBreak[0]);

inline GraphemeBreak grapheme_break(char32_t cp) {{
    return grapheme_break(kGraphemeBreak, kGraphemeBreakCount, cp);
}}
inline bool is_extended_pictographic(char32_t cp) {{
    return in_ranges(kExtendedPictographic,
                     sizeof(kExtendedPictographic) / sizeof(kExtendedPictographic[0]), cp);
}}
inline bool is_emoji_presentation(char32_t cp) {{
    return in_ranges(kEmojiPresentation,
                     sizeof(kEmojiPresentation) / sizeof(kEmojiPresentation[0]), cp);
}}
inline bool is_eaw_wide(char32_t cp) {{
    return in_ranges(kEawWide, sizeof(kEawWide) / sizeof(kEawWide[0]), cp);
}}
inline bool is_eaw_ambiguous(char32_t cp) {{
    return in_ranges(kEawAmbiguous, sizeof(kEawAmbiguous) / sizeof(kEawAmbiguous[0]), cp);
}}
inline bool is_zero_width(char32_t cp) {{
    return in_ranges(kZeroWidth, sizeof(kZeroWidth) / sizeof(kZeroWidth[0]), cp);
}}
inline bool is_control(char32_t cp) {{
    return in_ranges(kControl, sizeof(kControl) / sizeof(kControl[0]), cp);
}}
inline bool is_incb_linker(char32_t cp) {{
    return in_ranges(kIncbLinker, sizeof(kIncbLinker) / sizeof(kIncbLinker[0]), cp);
}}
inline bool is_incb_consonant(char32_t cp) {{
    return in_ranges(kIncbConsonant,
                     sizeof(kIncbConsonant) / sizeof(kIncbConsonant[0]), cp);
}}
inline bool is_incb_extend(char32_t cp) {{
    return in_ranges(kIncbExtend, sizeof(kIncbExtend) / sizeof(kIncbExtend[0]), cp);
}}

}} // namespace avui::text::tables
"""

    OUT_HEADER.parent.mkdir(parents=True, exist_ok=True)
    OUT_HEADER.write_text(header, encoding="utf-8")
    print(f"wrote {OUT_HEADER} ({len(header)} bytes)", file=sys.stderr)

    OUT_TEST_DATA.parent.mkdir(parents=True, exist_ok=True)
    OUT_TEST_DATA.write_text(gbt_text, encoding="utf-8")
    print(f"wrote {OUT_TEST_DATA}", file=sys.stderr)

    print(
        f"ranges: gbp={len(gbp_rows)} ext_pict={len(ext_pict)} "
        f"emoji_pres={len(emoji_pres)} eaw_wide={len(eaw_wide)} "
        f"eaw_ambig={len(eaw_ambig)} zero_width={len(zero_width)} "
        f"control={len(control)} incb_linker={len(incb_linker)} "
        f"incb_consonant={len(incb_consonant)} incb_extend={len(incb_extend)}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()

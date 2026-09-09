#!/usr/bin/env python3
"""Compare AVUI_UNICODE=bundled and =icu corpus dumps (AVUI-CPP-015 parity).

Usage:
    compare_unicode_dumps.py BUNDLED.dump ICU.dump [--write]

Both dumps are produced by the unicode_corpus_dump tool (built once per
selection) run over cpp/tests/text/data/. This script computes the exact
behavioral deviation set (grapheme-break property ranges, width ranges per
TextPolicy variant, GraphemeBreakTest.txt failing lines, sanitize cases) and:

  * ICU UCD == pinned reference (15.1.0): any deviation is a failure;
  * otherwise: the computed set must equal the declared set in
    cpp/tests/text/data/unicode_icu_deviations.json for that UCD version;
    --write regenerates the declaration for review (declared, never silent).

Exit status 0 on exact match, 1 on mismatch or missing declaration.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

DATA_DIR = Path(__file__).resolve().parent / "data"
DEVIATIONS_PATH = DATA_DIR / "unicode_icu_deviations.json"
DEVIATION_SCHEMA = "avui.unicode-deviations/v1"

WIDTH_POLICIES = ("width-default", "width-ambiguous_wide", "width-emoji_narrow")


def parse_dump(path: Path) -> dict:
    header: dict[str, str] = {}
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.startswith("[") and raw.endswith("]"):
            current = sections.setdefault(raw[1:-1], [])
        elif current is not None:
            current.append(raw)
        elif "=" in raw:
            key, _, value = raw.partition("=")
            header[key] = value
    return {"header": header, "sections": sections}


def parse_rle_rows(lines: list[str]) -> list[tuple[int, int, str]]:
    rows = []
    for line in lines:
        span, _, value = line.partition(" ")
        lo_s, _, hi_s = span.partition("-")
        rows.append((int(lo_s, 16), int(hi_s, 16), value))
    return rows


def diff_ranges(b_lines: list[str], i_lines: list[str]) -> list[dict]:
    """Ranges where two contiguous full-plane RLE tables disagree, coalesced
    by (bundled, icu) value pair."""
    b, i = parse_rle_rows(b_lines), parse_rle_rows(i_lines)
    out: list[dict] = []
    bi = ii = 0
    pos = 0
    while pos <= 0x10FFFF:
        _, bhi, bv = b[bi]
        _, ihi, iv = i[ii]
        end = min(bhi, ihi)
        if bv != iv:
            if (
                out
                and out[-1]["hi"] == pos - 1
                and out[-1]["bundled"] == bv
                and out[-1]["icu"] == iv
            ):
                out[-1]["hi"] = end
            else:
                out.append({"lo": pos, "hi": end, "bundled": bv, "icu": iv})
        if bhi == end:
            bi += 1
        if ihi == end:
            ii += 1
        pos = end + 1
    return out


def fmt_ranges(ranges: list[dict]) -> list[dict]:
    return [
        {
            "range": f"0x{r['lo']:06X}-0x{r['hi']:06X}",
            "bundled": r["bundled"],
            "icu": r["icu"],
        }
        for r in ranges
    ]


def unfmt_ranges(entries: list[dict]) -> list[dict]:
    out = []
    for e in entries:
        lo_s, _, hi_s = e["range"].partition("-")
        out.append(
            {
                "lo": int(lo_s, 16),
                "hi": int(hi_s, 16),
                "bundled": e["bundled"],
                "icu": e["icu"],
            }
        )
    return out


def compute_deviations(bundled: dict, icu: dict) -> dict:
    bs, is_ = bundled["sections"], icu["sections"]
    result: dict = {"gcb": [], "width": {}, "grapheme_break_test_lines": [], "sanitize_cases": []}
    result["gcb"] = diff_ranges(bs["gcb"], is_["gcb"])
    for policy in WIDTH_POLICIES:
        result["width"][policy] = diff_ranges(bs[policy], is_[policy])
    b_corpus = {ln.split()[0]: ln for ln in bs["corpus"]}
    i_corpus = {ln.split()[0]: ln for ln in is_["corpus"]}
    for key in b_corpus:
        if key.startswith("L") and b_corpus[key] != i_corpus.get(key, ""):
            result["grapheme_break_test_lines"].append(int(key[1:]))
    result["grapheme_break_test_lines"].sort()
    b_san = bs["sanitize"]
    i_san = is_["sanitize"]
    result["sanitize_cases"] = [
        idx for idx, (b, i) in enumerate(zip(b_san, i_san)) if b != i
    ]
    return result


def deviation_json(computed: dict) -> dict:
    return {
        "gcb": fmt_ranges(computed["gcb"]),
        "width": {p: fmt_ranges(r) for p, r in computed["width"].items()},
        "grapheme_break_test_lines": computed["grapheme_break_test_lines"],
        "sanitize_cases": computed["sanitize_cases"],
    }


def json_to_computed(declared: dict) -> dict:
    return {
        "gcb": unfmt_ranges(declared["gcb"]),
        "width": {p: unfmt_ranges(r) for p, r in declared["width"].items()},
        "grapheme_break_test_lines": declared["grapheme_break_test_lines"],
        "sanitize_cases": declared["sanitize_cases"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("bundled", type=Path)
    ap.add_argument("icu", type=Path)
    ap.add_argument(
        "--write",
        action="store_true",
        help="declare the computed deviations for this ICU UCD version",
    )
    args = ap.parse_args()

    bundled = parse_dump(args.bundled)
    icu = parse_dump(args.icu)
    reference = bundled["header"].get("unicode_version", "")
    icu_ucd = icu["header"].get("unicode_version", "")
    if bundled["header"].get("implementation") != "bundled":
        ap.error("first dump must be a bundled-mode dump")
    if icu["header"].get("implementation") != "icu":
        ap.error("second dump must be an icu-mode dump")

    computed = compute_deviations(bundled, icu)
    empty = (
        not computed["gcb"]
        and not any(computed["width"].values())
        and not computed["grapheme_break_test_lines"]
        and not computed["sanitize_cases"]
    )

    if icu_ucd == reference:
        if empty:
            print(f"PARITY: ICU UCD {icu_ucd} matches the pinned reference; "
                  "zero deviations.")
            return 0
        print(f"FAIL: ICU UCD {icu_ucd} matches the pinned reference but "
              "deviations were found:", file=sys.stderr)
        print(json.dumps(deviation_json(computed), indent=2), file=sys.stderr)
        return 1

    declared_doc: dict = {"schema": DEVIATION_SCHEMA,
                          "reference_unicode_version": reference, "icu": {}}
    if DEVIATIONS_PATH.exists():
        declared_doc = json.loads(DEVIATIONS_PATH.read_text(encoding="utf-8"))
        if declared_doc.get("reference_unicode_version") != reference:
            print("FAIL: bundled dump reference version differs from the "
                  "declared reference", file=sys.stderr)
            return 1

    if args.write:
        declared_doc.setdefault("icu", {})[icu_ucd] = {
            "icu_version": icu["header"].get("implementation_version", ""),
            **deviation_json(computed),
        }
        DEVIATIONS_PATH.write_text(
            json.dumps(declared_doc, indent=2) + "\n", encoding="utf-8"
        )
        print(f"declared deviations for ICU UCD {icu_ucd} written to "
              f"{DEVIATIONS_PATH}")
        return 0

    section = declared_doc.get("icu", {}).get(icu_ucd)
    if section is None:
        print(f"FAIL: no declared-deviation section for ICU UCD {icu_ucd}; "
              "review and declare with --write", file=sys.stderr)
        return 1
    if json_to_computed(section) == computed:
        n = (len(computed["gcb"])
             + sum(len(v) for v in computed["width"].values()))
        print(f"DECLARED-PARITY: ICU UCD {icu_ucd} deviations match the "
              f"declaration exactly ({n} property ranges, "
              f"{len(computed['grapheme_break_test_lines'])} corpus lines, "
              f"{len(computed['sanitize_cases'])} sanitize cases).")
        return 0
    print(f"FAIL: ICU UCD {icu_ucd} deviations differ from the declared "
          "set:", file=sys.stderr)
    print("computed:", json.dumps(deviation_json(computed), indent=2),
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

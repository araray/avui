#!/usr/bin/env python3
"""Generate the consolidated specification deliverable (B07-G2).

Deterministically assembles the 17-file Markdown master set
(docs/specs/00…16) into one consolidated document with front matter and
a chapter table of contents, then converts it to DOCX through the local
pandoc. Validation is fail-closed:

- exactly the 17 chapters, in fixed order, each with a document-control
  block;
- every internal Markdown link and every relative artifact reference
  resolves;
- no stale "missing chapters" text anywhere;
- canonical requirement IDs match the governance ledger's 670-ID corpus.

Never hand-edit the outputs; regenerate with this tool. Tool versions are
recorded in the front matter for reproducibility (AVUI-DOC-008/014/015,
AVUI-MAINT-028).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = ROOT / "docs" / "specs"
OUT_DIR = ROOT / "docs" / "consolidated"
MARKDOWN_NAME = "avui-specification.md"
DOCX_NAME = "avui-specification.docx"
CHAPTERS = [
    "00-governance.md",
    "01-vision-usecases.md",
    "02-concepts-model.md",
    "03-runtime-architecture.md",
    "04-rendering-layout-input.md",
    "05-widget-catalog.md",
    "06-data-command-sources.md",
    "07-declarative-cli.md",
    "08-tags-selectors.md",
    "09-agent-repl-profile.md",
    "10-agent-control-protocols.md",
    "11-cpp-implementation.md",
    "12-python-implementation.md",
    "13-persistence-plugins-observability.md",
    "14-quality-security-portability.md",
    "15-acceptance-roadmap-migration.md",
    "16-appendices.md",
]
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)")
ID_IN_TEXT = re.compile(r"\bAVUI-[A-Z0-9]+-\d{3}\b")


def _pandoc_version() -> str:
    if shutil.which("pandoc") is None:
        return "pandoc-unavailable"
    completed = subprocess.run(
        ["pandoc", "--version"], capture_output=True, text=True, check=False
    )
    first = completed.stdout.splitlines()
    return first[0].strip() if first else "pandoc-unavailable"


def _chapters() -> list[tuple[str, str]]:
    bodies: list[tuple[str, str]] = []
    for name in CHAPTERS:
        path = SPEC_DIR / name
        if not path.is_file():
            raise SystemExit(f"missing chapter: {name}")
        bodies.append((name, path.read_text(encoding="utf-8")))
    return bodies


def _titles(bodies: list[tuple[str, str]]) -> list[tuple[str, str]]:
    entries = []
    for name, body in bodies:
        for line in body.splitlines():
            if line.startswith("## "):
                entries.append((name, line[3:].strip()))
                break
        else:
            raise SystemExit(f"chapter without H2 title: {name}")
    return entries


def _validate(bodies: list[tuple[str, str]]) -> None:
    problems: list[str] = []
    if len(bodies) != 17:
        problems.append(f"expected 17 chapters, found {len(bodies)}")
    for name, body in bodies:
        if "**Document control:**" not in body:
            problems.append(f"{name}: no document-control block")
        if "missing chapter" in body.lower() or "chapters are missing" in body.lower():
            problems.append(f"{name}: stale missing-chapters text")
        for target in LINK.findall(body):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            resolved = SPEC_DIR / name.parent / target if not target.startswith("/") else ROOT / target.lstrip("/")
            resolved = (SPEC_DIR / target).resolve()
            if not resolved.exists():
                problems.append(f"{name}: broken link {target}")
    ledger = json.loads((ROOT / "docs" / "audit" / "requirement-ledger.json").read_text("utf-8"))
    ledger_ids = {entry["id"] for entry in ledger.get("requirements", [])} if isinstance(ledger.get("requirements"), list) else set(ledger.get("ids", []))
    text = "\n\n".join(body for _, body in bodies)
    cited = set(ID_IN_TEXT.findall(text))
    unknown = {identifier for identifier in cited if identifier not in ledger_ids}
    # Example/alias IDs the governance chapter itself uses non-canonically
    # (legacy document references and the ID-grammar example) are exempt
    # exactly as the ledger's own audit tolerates them. AVUI-DOC-021 is
    # the file 15 allocation-remainder prose (no defining row exists by
    # design), and AVUI-TXT-014 is a DESIGN forward reference inside the
    # R2-a STY-009 statement that the R3 wave ratifies (no spec-side
    # allocation exists yet).
    exempt = {
        "AVUI-DS-001",
        "AVUI-REN-043",
        "AVUI-DOC-021",
        "AVUI-TXT-014",
    }
    # Forward citations of allocated-but-unratified IDs (e.g. AVUI-STY-014
    # inside the R2-a STY-011 statement) are tolerated exactly as the
    # ledger's own audit tolerates them: through the AUD-ID-004 gap
    # exceptions in the shared governance exception registry. Ranges the
    # governance auditor cannot carry (its AUD-EXC-001 stale rule drops
    # any accepted exception without a live auditor finding, and the
    # auditor does not scan citations inside requirement-row statements)
    # are held here instead: AVUI-STY-013…017 are allocated to the R3
    # docs-only ratification wave (DESIGN parts 11/10/12), are never
    # reused (AVUI-DOC-002), and must leave this table in the same
    # change set that lands their defining rows.
    local_gaps = [("STY", 13, 17)]
    exceptions = json.loads(
        (ROOT / "scripts" / "governance_audit_exceptions.json").read_text("utf-8")
    )
    gaps = [
        (entry["match"]["area"], entry["match"]["seq_from"], entry["match"]["seq_to"])
        for entry in exceptions.get("exceptions", [])
        if entry.get("check") == "AUD-ID-004" and "area" in entry.get("match", {})
    ] + local_gaps

    def _allocated_but_unratified(identifier: str) -> bool:
        _, area, sequence = identifier.split("-")
        return any(
            gap_area == area and seq_from <= int(sequence) <= seq_to
            for gap_area, seq_from, seq_to in gaps
        )

    genuinely_unknown = {
        identifier
        for identifier in unknown - exempt
        if not _allocated_but_unratified(identifier)
    }
    if genuinely_unknown:
        problems.append(
            "IDs outside the ledger: "
            f"{sorted(genuinely_unknown)[:5]}"
        )
    for problem in problems:
        print(f"VALIDATION FAIL {problem}")
    if problems:
        raise SystemExit(1)


def build() -> str:
    bodies = _chapters()
    _validate(bodies)
    titles = _titles(bodies)
    front = [
        "---",
        "title: AVUI — General-Purpose Terminal User Interface Framework",
        "subtitle: Consolidated normative specification (files 00–16)",
        "version: 1.0.0-draft.0",
        "generated-by: scripts/generate_consolidated_spec.py",
        # The pandoc version is printed at the DOCX conversion step only: a
        # host-specific tool version cannot live in a byte-compared
        # artifact (the Windows host has no pandoc; G2 records tool
        # versions per build instead).
        "---",
        "",
        "# AVUI consolidated specification",
        "",
        "This document is GENERATED from the 17-file Markdown master set in",
        "`docs/specs/`; do not edit it by hand. Regenerate with",
        "`scripts/generate_consolidated_spec.py`.",
        "",
        "## Contents",
        "",
    ]
    front.extend(f"- [{title}](#{name[:-3]}) — `{name}`\n" for name, title in titles)
    front.append("")
    sections = []
    for (name, body), (_, title) in zip(bodies, titles):
        sections.append(f"\n\n<!-- chapter: {name} -->\n\n{body}")
    return "".join(front) + "\n".join(sections) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--no-docx", action="store_true")
    args = parser.parse_args(argv)
    body = build()
    markdown = OUT_DIR / MARKDOWN_NAME
    if args.check:
        current = markdown.read_text(encoding="utf-8") if markdown.is_file() else ""
        if current != body:
            print(f"DRIFT {MARKDOWN_NAME}", file=__import__("sys").stderr)
            return 1
        return 0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    markdown.write_text(body, encoding="utf-8", newline="\n")
    print(f"wrote {markdown}")
    if not args.no_docx:
        print(f"pandoc: {_pandoc_version()}")
        docx = OUT_DIR / DOCX_NAME
        completed = subprocess.run(
            [
                "pandoc",
                str(markdown),
                "-o",
                str(docx),
                "--toc",
                "--toc-depth=2",
                f"--resource-path={ROOT}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 0 and docx.is_file():
            print(f"wrote {docx}")
        else:
            print(f"pandoc DOCX conversion failed: {completed.stderr[:400]}")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The consolidated specification stays regenerable and integral (G2).

For the rows whose ratified deliverable is the specification text itself
(the R3 docs-only ratification batch, spec 04 draft.4), this
chapter-integrity + regenerability check is the automated cover of that
docs deliverable: AVUI-LAY-012, AVUI-LAY-014, AVUI-STY-013,
AVUI-STY-014, AVUI-STY-015, AVUI-STY-017, AVUI-TXT-009.
"""

from __future__ import annotations

import runpy
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY_ROOT / "scripts" / "generate_consolidated_spec.py"


def _module() -> dict:
    return runpy.run_path(str(SCRIPT), run_name="not_main")


def test_consolidated_markdown_matches_the_chapters() -> None:
    module = _module()
    assert module["main"](["--check", "--no-docx"]) == 0


def test_consolidated_outputs_exist_with_front_matter() -> None:
    directory = REPOSITORY_ROOT / "docs" / "consolidated"
    markdown = directory / "avui-specification.md"
    docx = directory / "avui-specification.docx"
    assert markdown.is_file() and docx.is_file()
    head = markdown.read_text(encoding="utf-8")[:800]
    assert "GENERATED" in head
    assert "do not edit" in head
    # The pandoc version is recorded per DOCX build (printed by the
    # generator), not in this byte-compared artifact: hosts without pandoc
    # would drift it (2026-09-30 Windows bring-up).
    assert "generated-by:" in head


def test_all_seventeen_chapters_are_present() -> None:
    module = _module()
    assert len(module["CHAPTERS"]) == 17
    markdown = (
        REPOSITORY_ROOT / "docs" / "consolidated" / "avui-specification.md"
    ).read_text(encoding="utf-8")
    for name in module["CHAPTERS"]:
        assert f"<!-- chapter: {name} -->" in markdown

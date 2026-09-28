"""The shared corpus manifest stays integral (B07-P1 drift gate)."""

from __future__ import annotations

import runpy
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY_ROOT / "scripts" / "check_corpus_manifest.py"


def test_corpus_manifest_is_integral() -> None:
    module = runpy.run_path(str(SCRIPT), run_name="not_main")
    assert module["main"]([]) == 0


def test_no_duplicate_shared_golden_copy_exists() -> None:
    assert not (REPOSITORY_ROOT / "cpp" / "tests" / "golden" / "data").exists()
    assert (REPOSITORY_ROOT / "tests" / "golden" / "display-lists").is_dir()

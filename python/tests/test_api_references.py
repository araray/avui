"""Drift gate: the committed API references match the surface manifests.

B07-D4: documented signatures cannot drift because the references are
generated from the same manifests the classification gates verify.
"""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY_ROOT / "scripts" / "generate_api_references.py"


def test_api_references_match_the_manifests() -> None:
    code = runpy.run_path(str(SCRIPT), run_name="not_main")
    assert code["main"](["--check"]) == 0


def test_reference_files_exist_and_declare_generation() -> None:
    for name in ("api-python.md", "api-cpp.md"):
        document = REPOSITORY_ROOT / "docs" / "reference" / name
        assert document.is_file(), name
        head = document.read_text(encoding="utf-8")[:400]
        assert "Generated from" in head
        assert "Do not edit by hand" in head


def test_python_exports_are_grouped_by_their_public_import_path() -> None:
    code = runpy.run_path(str(SCRIPT), run_name="not_main")
    manifest = json.loads(code["PYTHON_MANIFEST"].read_text(encoding="utf-8"))
    document = code["render_python"](manifest)
    sections = document.split("\n## `")[1:]
    assert len(sections) == len(manifest["curated_modules"])
    for section in sections:
        module, _, body = section.partition("`\n")
        assert module in manifest["curated_modules"]
        names = [entry["name"] for entry in manifest["symbols"]
                 if entry["name"].rpartition(".")[0] == module]
        assert names
        assert body.count("- `") == len(names)
        assert all(f"- `{name}" in body for name in names)


def test_python_signature_preserves_the_call_contract() -> None:
    render = runpy.run_path(str(SCRIPT), run_name="not_main")["_signature_text"]
    assert render({
        "parameters": [
            {"name": "x", "kind": "positional-only", "annotation": "str"},
            {"name": "target", "kind": "keyword-only", "default": None},
            {"name": "strict", "kind": "keyword-only", "default": False},
        ],
        "return": "bool",
    }) == "(x: str, /, *, target = None, strict = False) -> bool"
    assert render({
        "parameters": [
            {"name": "children", "kind": "var-positional"},
            {"name": "keys", "kind": "keyword-only", "default": {"tuple": ["a"]}},
            {"name": "options", "kind": "var-keyword"},
        ],
    }) == "(*children, keys = ('a',), **options)"


if __name__ == "__main__":  # pragma: no cover
    sys.exit(0)

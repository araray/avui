#!/usr/bin/env python3
"""Render the checked API references from the committed surface manifests.

B07-D4 deliverable: deterministic API-reference generation for both
realizations so documented signatures cannot drift from the shipped
surface (AVUI-DOC-014, AVUI-PY-005, AVUI-API-003/004). The references
are rendered ONLY from the committed manifests — the same artifacts the
drift gates verify — never from hand-edited text.

Outputs:
- docs/reference/api-python.md — one section per curated module, one
  entry per exported spelling with classification and signature
- docs/reference/api-cpp.md — one section per installed header, one
  entry per namespace-scope declaration with classification

``--check`` regenerates in memory and fails on any byte difference; the
test suite drives that mode so a manifest change without a regenerated
reference fails loudly.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PYTHON_MANIFEST = ROOT / "python" / "avui" / "api_surface.json"
CPP_MANIFEST = ROOT / "cpp" / "api_surface.json"
OUTPUT_DIR = ROOT / "docs" / "reference"

PY_DOC = "api-python.md"
CPP_DOC = "api-cpp.md"


def _signature_text(signature: Any) -> str:
    if not isinstance(signature, dict):
        return ""
    parts = []
    for parameter in signature.get("parameters", []):
        name = parameter.get("name", "?")
        annotation = parameter.get("annotation")
        default = parameter.get("default")
        rendered = name
        if annotation:
            rendered = f"{name}: {annotation}"
        if default is not None:
            rendered = f"{rendered} = {json.dumps(default)}"
        kind = parameter.get("kind", "")
        if kind == "vararg":
            rendered = f"*{name}"
        elif kind == "kwarg":
            rendered = f"**{name}"
        parts.append(rendered)
    returns = signature.get("returns")
    body = ", ".join(parts)
    return f" -> {returns}" if returns else f"({body})" if parts else "()"


def render_python(manifest: dict[str, Any]) -> str:
    lines = [
        "# Python API reference",
        "",
        "Generated from `python/avui/api_surface.json` (the same manifest",
        "shipped inside the wheel and verified by the classification gate).",
        "Do not edit by hand; regenerate with",
        "`scripts/generate_api_references.py`.",
        "",
    ]
    summary = manifest.get("summary", {})
    lines.append(
        f"{summary.get('symbols', 0)} exported spellings across"
        f" {len(manifest.get('curated_modules', []))} curated modules:"
        f" {summary.get('stable', 0)} stable,"
        f" {summary.get('provisional', 0)} provisional,"
        f" {summary.get('internal', 0)} internal."
    )
    lines.append("")
    modules: dict[str, list[dict[str, Any]]] = {}
    for entry in manifest.get("symbols", []):
        module = entry.get("module", "avui")
        modules.setdefault(module, []).append(entry)
    for module in sorted(modules):
        lines.append(f"## `{module}`")
        lines.append("")
        for entry in sorted(modules[module], key=lambda item: item["name"]):
            classification = entry.get("classification", "?")
            kind = entry.get("kind", "?")
            name = entry.get("name", "?")
            signature = _signature_text(entry.get("signature"))
            lines.append(f"- `{name}` — {kind} ({classification}){signature}")
        lines.append("")
    return "\n".join(lines)


def render_cpp(manifest: dict[str, Any]) -> str:
    lines = [
        "# C++ API reference",
        "",
        "Generated from `cpp/api_surface.json` (the classified public-surface",
        "manifest of the CMake install set). Do not edit by hand; regenerate",
        "with `scripts/generate_api_references.py`.",
        "",
    ]
    summary = manifest.get("summary", {})
    stability = summary.get("apiStability", {})
    lines.append(
        f"{summary.get('symbols', 0)} namespace-scope declarations across"
        f" {summary.get('headers', 0)} installed headers:"
        f" {stability.get('stable', 0)} stable,"
        f" {stability.get('provisional', 0)} provisional,"
        f" {stability.get('internal', 0)} internal."
    )
    lines.append("")
    headers: dict[str, list[dict[str, Any]]] = {}
    for entry in manifest.get("symbols", []):
        header = entry.get("header", "?")
        headers.setdefault(header, []).append(entry)
    for header in sorted(headers):
        lines.append(f"## `{header}`")
        lines.append("")
        for entry in sorted(headers[header], key=lambda item: item["name"]):
            classification = entry.get("apiStability", "?")
            kind = entry.get("kind", "?")
            name = entry.get("name", "?")
            lines.append(f"- `{name}` — {kind} ({classification})")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    outputs = {
        PY_DOC: render_python(json.loads(PYTHON_MANIFEST.read_text("utf-8"))),
        CPP_DOC: render_cpp(json.loads(CPP_MANIFEST.read_text("utf-8"))),
    }
    drifted = []
    for name, body in outputs.items():
        target = OUTPUT_DIR / name
        if args.check:
            if not target.is_file() or target.read_text("utf-8") != body:
                drifted.append(name)
        else:
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8", newline="\n")
            print(f"wrote {target}")
    if drifted:
        for name in drifted:
            print(f"DRIFT {name}", file=__import__("sys").stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

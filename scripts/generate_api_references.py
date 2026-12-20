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


def _default_text(value: Any) -> str:
    """Reverse the tagged defaults in generate_python_api_surface._default."""
    if not isinstance(value, dict):
        return repr(value)
    if "tuple" in value or "frozenset" in value:
        kind, values = next(iter(value.items()))
        items = ", ".join(_default_text(v) for v in values)
        literal = f"({items}{',' if len(values) == 1 else ''})"
        return literal if kind == "tuple" else f"frozenset({literal})"
    for key in ("enum", "callable", "repr"):
        if key in value:
            return str(value[key])
    raise ValueError(f"unknown API default: {value!r}")


def _signature_text(signature: Any) -> str:
    if not isinstance(signature, dict):
        return ""
    parts = []
    parameters = signature.get("parameters", [])
    keyword_section = False
    for index, parameter in enumerate(parameters):
        kind = parameter["kind"]
        if kind == "keyword-only" and not keyword_section:
            parts.append("*")
            keyword_section = True
        if kind == "var-positional":
            keyword_section = True
        prefix = {"var-positional": "*", "var-keyword": "**"}.get(kind, "")
        rendered = prefix + parameter["name"]
        if parameter.get("annotation"):
            rendered += ": " + parameter["annotation"]
        if "default" in parameter:
            rendered += " = " + _default_text(parameter["default"])
        parts.append(rendered)
        following = parameters[index + 1:index + 2]
        if kind == "positional-only" and (
            not following or following[0]["kind"] != "positional-only"
        ):
            parts.append("/")
    result = "(" + ", ".join(parts) + ")"
    if signature.get("return"):
        result += " -> " + signature["return"]
    return result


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
    lines.extend([
        "![Application ownership](../assets/diagrams/python.svg)",
        "",
        "Call signatures include keyword-only markers and defaults. Source links lead to the defining or re-exporting module. Use the public spelling shown here.",
        "",
        "[Embedding guide](../guides/python-package.md) · [Component manual](components.md) · [Quick reference](quick-reference.md)",
        "",
    ])
    modules: dict[str, list[dict[str, Any]]] = {}
    for entry in manifest.get("symbols", []):
        # The public name identifies the import site. "source" can be a
        # different module when the symbol is re-exported.
        module = entry["name"].rpartition(".")[0]
        modules.setdefault(module, []).append(entry)
    lines.extend([
        " · ".join(
            f"[`{module}`](#{module.replace('.', '')}) ({len(entries)})"
            for module, entries in sorted(modules.items())
        ),
        "",
    ])
    for module in sorted(modules):
        lines.append(f"## `{module}`")
        lines.append("")
        for entry in sorted(modules[module], key=lambda item: item["name"]):
            classification = entry.get("classification", "?")
            kind = entry.get("kind", "?")
            name = entry.get("name", "?")
            signature = _signature_text(entry.get("signature"))
            module_path = Path(*entry["source"].split("."))
            source = module_path.with_suffix(".py")
            if not (ROOT / "python" / source).is_file():
                source = module_path / "__init__.py"
            lines.append(
                f"- `{name}{signature}` — {kind} ({classification}) "
                f"[source](../../python/{source.as_posix()})"
            )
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
    lines.extend([
        "![Application ownership](../assets/diagrams/cpp.svg)",
        "",
        "Follow the header link for member signatures, lifetime rules and overloads. This index counts namespace declarations. Check the active build options before linking an optional backend.",
        "",
        "[Embedding guide](../guides/embedding-cpp.md) · [Component manual](components.md) · [Quick reference](quick-reference.md)",
        "",
    ])
    headers: dict[str, list[dict[str, Any]]] = {}
    for entry in manifest.get("symbols", []):
        header = entry.get("header", "?")
        headers.setdefault(header, []).append(entry)
    for header in sorted(headers):
        lines.append(f"## `{header}`")
        lines.append("")
        roots = ("include", "backends/ansi_vt/include", "backends/ncurses/include")
        folder = next(root for root in roots if (ROOT / "cpp" / root / header).is_file())
        lines.extend([f"[Open header](../../cpp/{folder}/{header})", ""])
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

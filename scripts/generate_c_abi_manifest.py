#!/usr/bin/env python3
"""Generate and verify the avui_c ABI symbol manifest (AVUI-ABI-009/010).

The canonical binding definition is the C facade under cpp/include/avui/c/;
this tool derives the deterministic manifest cpp/abi/avui_c_abi.json from it
mechanically, so no binding hand-encodes ABI details. The manifest records
the packed ABI version, the ELF symbol-version node of the ABI major, every
exported function signature, opaque handle, callback shape, versioned struct
field order, enum value, and public constant.

Modes:
  (default)              regenerate cpp/abi/avui_c_abi.json
  --check                fail unless the checked-in manifest is up to date
  --stdout               print the manifest instead of writing it
  --check-additive OLD NEW
                         fail unless NEW is an additive evolution of OLD
                         within one ABI major (AVUI-ABI-009): identical
                         function signatures only grow, struct fields extend
                         by appending, enum values and constants never change

The tool is a source-tree artifact generator: it compiles nothing, imports
no plugins, and touches no terminal.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HEADER_DIR = ROOT / "cpp" / "include" / "avui" / "c"
OUTPUT_PATH = ROOT / "cpp" / "abi" / "avui_c_abi.json"
MANIFEST_SCHEMA = "avui.c-abi-manifest/v1"
GENERATOR = "scripts/generate_c_abi_manifest.py"

Json = dict[str, Any]


class ManifestError(ValueError):
    """A header or manifest violated the ABI contract grammar."""


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _eval_int(expr: str, names: dict[str, int]) -> int:
    """Evaluate the closed integer grammar used by the facade's enums."""
    expr = expr.strip().rstrip(",")
    expr = re.sub(r"(\d+)[uU]+\b", r"\1", expr)
    for name, value in names.items():
        expr = re.sub(rf"\b{re.escape(name)}\b", str(value), expr)
    if not re.fullmatch(r"[0-9xXa-fA-F\s()<<|&+~>-]+", expr):
        raise ManifestError(f"unsupported integer expression: {expr!r}")
    try:
        value = eval(expr, {"__builtins__": {}}, {})  # noqa: S307 - closed grammar
    except (SyntaxError, ValueError, ArithmeticError) as error:
        raise ManifestError(f"cannot evaluate {expr!r}: {error}") from error
    if not isinstance(value, int):
        raise ManifestError(f"non-integer enum value in {expr!r}")
    return value


def _parse_enum_body(body: str, where: str) -> list[Json]:
    values: list[Json] = []
    names: dict[str, int] = {}
    next_value = 0
    for entry in body.split(","):
        entry = entry.strip()
        if not entry:
            continue
        match = re.fullmatch(r"([A-Za-z_]\w*)(?:\s*=\s*(.+))?", entry, re.S)
        if not match:
            raise ManifestError(f"unrecognized enumerator {entry!r} in {where}")
        name = match.group(1)
        value = (
            _eval_int(match.group(2), names)
            if match.group(2) is not None
            else next_value
        )
        names[name] = value
        next_value = value + 1
        values.append({"name": name, "value": value})
    return values


def _split_params(text: str) -> list[str]:
    text = text.strip()
    if text in {"", "void"}:
        return []
    parts: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return [part.strip() for part in parts]


def _parse_param(text: str, where: str) -> Json:
    match = re.fullmatch(
        r"(.+?)([A-Za-z_]\w*)", text.replace("*", " * "), re.S
    )
    if not match:
        raise ManifestError(f"unrecognized parameter {text!r} in {where}")
    type_part = re.sub(r"\s+", " ", match.group(1)).strip()
    type_part = type_part.replace(" *", "*").replace("* ", "*")
    return {"name": match.group(2), "type": type_part}


def _parse_functions(text: str, header: str) -> list[Json]:
    functions: list[Json] = []
    for match in re.finditer(r"AVUI_C_API\s+(.*?);", text, re.S):
        declaration = re.sub(r"\s+", " ", match.group(1)).strip()
        decl_match = re.fullmatch(
            r"(.+?)\s+AVUI_C_CALL\s+([A-Za-z_]\w*)\s*\((.*)\)", declaration, re.S
        )
        if not decl_match:
            raise ManifestError(
                f"unrecognized AVUI_C_API declaration in {header}: "
                f"{declaration!r}"
            )
        returns = decl_match.group(1).strip()
        name = decl_match.group(2)
        params = [
            _parse_param(part, f"{header}:{name}")
            for part in _split_params(decl_match.group(3))
        ]
        functions.append(
            {
                "header": header,
                "name": name,
                "params": params,
                "returns": returns,
            }
        )
    return functions


def generate(header_dir: Path = HEADER_DIR) -> Json:
    if not header_dir.is_dir():
        raise ManifestError(f"header directory missing: {header_dir}")
    headers = sorted(header_dir.glob("*.h"))
    if not headers:
        raise ManifestError(f"no C headers under {header_dir}")

    constants: dict[str, Any] = {}
    enums: dict[str, list[Json]] = {}
    handles: list[str] = []
    callbacks: dict[str, Json] = {}
    structs: dict[str, Json] = {}
    functions: list[Json] = []

    for path in headers:
        installed = f"avui/c/{path.name}"
        raw = path.read_text(encoding="utf-8")
        # Join backslash-continued lines so multi-line #define bodies parse.
        joined = re.sub(r"\\\n", " ", raw)
        for define in re.finditer(r"^#define\s+([A-Za-z_]\w*)(\s|\()", joined, re.M):
            name = define.group(1)
            if define.group(2) == "(" or name.endswith("_H"):
                continue  # macro function or include guard
            line = joined[define.end() : joined.index("\n", define.end())].strip()
            if name in {"AVUI_C_API", "AVUI_C_CALL"}:
                continue
            value: Any
            if line.startswith('"') and line.endswith('"'):
                value = line[1:-1]
            else:
                try:
                    value = _eval_int(line, constants)
                except ManifestError:
                    continue  # struct initializers and derived macros
            constants[name] = value

        text = _strip_comments(raw)

        for match in re.finditer(
            r"typedef\s+struct\s+([A-Za-z_]\w*)\s*\*\s*([A-Za-z_]\w*)\s*;", text
        ):
            handles.append(match.group(2))

        for match in re.finditer(
            r"typedef\s+(?:enum|struct)\s+([A-Za-z_]\w*)?\s*\{(.*?)\}\s*"
            r"(?:([A-Za-z_]\w*)\s*)?;",
            text,
            re.S,
        ):
            tag, body, alias = match.group(1), match.group(2), match.group(3)
            kind = "enum" if "enum" in match.group(0).split("{")[0] else "struct"
            name = alias or tag
            if kind == "enum":
                values = _parse_enum_body(body, installed)
                if name is None:
                    for value in values:
                        constants[value["name"]] = value["value"]
                else:
                    enums[name] = values
            else:
                if name is None:
                    raise ManifestError(f"anonymous struct in {installed}")
                fields: list[Json] = []
                for field in body.split(";"):
                    field = field.strip()
                    if not field:
                        continue
                    fields.append(
                        _parse_param(field, f"{installed}:struct {name}")
                    )
                structs[name] = {"fields": fields}

        for match in re.finditer(r"enum\s*\{(.*?)\}\s*;", text, re.S):
            for value in _parse_enum_body(match.group(1), installed):
                constants[value["name"]] = value["value"]

        for match in re.finditer(
            r"typedef\s+(\w[\w\s]*?)\s*\(\s*AVUI_C_CALL\s*\*\s*([A-Za-z_]\w*)\s*\)"
            r"\s*\((.*?)\)\s*;",
            text,
            re.S,
        ):
            returns = re.sub(r"\s+", " ", match.group(1)).strip()
            name = match.group(2)
            params = [
                _parse_param(part, f"{installed}:{name}")
                for part in _split_params(re.sub(r"\s+", " ", match.group(3)))
            ]
            callbacks[name] = {"params": params, "returns": returns}

        functions.extend(_parse_functions(text, installed))

    functions.sort(key=lambda function: function["name"])
    names = [function["name"] for function in functions]
    if len(names) != len(set(names)):
        raise ManifestError("duplicate exported function names in the facade")
    for function in functions:
        if not function["name"].startswith("avui_"):
            raise ManifestError(
                f"exported symbol {function['name']!r} violates the frozen "
                "avui_ prefix (D-35)"
            )

    major = constants.get("AVUI_C_ABI_MAJOR")
    minor = constants.get("AVUI_C_ABI_MINOR")
    node = constants.get("AVUI_C_SYMBOL_VERSION_NODE")
    if not isinstance(major, int) or not isinstance(minor, int):
        raise ManifestError("AVUI_C_ABI_MAJOR/MINOR constants are missing")
    document: Json = {
        "$schema": MANIFEST_SCHEMA,
        "generated_by": GENERATOR,
        "abi": {
            "major": major,
            "minor": minor,
            "packed": (major << 16) | minor,
            "symbol_prefix": "avui_",
            "symbol_version_node": node,
        },
        "callbacks": callbacks,
        "constants": constants,
        "enums": enums,
        "functions": functions,
        "handles": sorted(handles),
        "headers": [f"avui/c/{path.name}" for path in headers],
        "structs": structs,
    }
    return document


def serialize(document: Json) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def check_additive(old: Json, new: Json) -> list[str]:
    """AVUI-ABI-009 additive-evolution violations of NEW relative to OLD."""
    issues: list[str] = []
    if old.get("$schema") != MANIFEST_SCHEMA or new.get("$schema") != MANIFEST_SCHEMA:
        return ["both manifests must carry the avui.c-abi-manifest/v1 schema"]
    old_abi, new_abi = old.get("abi", {}), new.get("abi", {})
    if old_abi.get("major") != new_abi.get("major"):
        issues.append(
            "ABI major changed: additive evolution requires one major; a "
            "breaking change ships as a parallel symbol surface"
        )
    if (new_abi.get("packed", 0) or 0) < (old_abi.get("packed", 0) or 0):
        issues.append("packed ABI version regressed")

    old_functions = {f["name"]: f for f in old.get("functions", [])}
    for name, old_fn in old_functions.items():
        new_fn = {f["name"]: f for f in new.get("functions", [])}.get(name)
        if new_fn is None:
            issues.append(f"function removed: {name}")
        elif (new_fn["returns"], new_fn["params"]) != (
            old_fn["returns"],
            old_fn["params"],
        ):
            issues.append(f"function signature changed: {name}")

    for name, old_struct in old.get("structs", {}).items():
        new_struct = new.get("structs", {}).get(name)
        if new_struct is None:
            issues.append(f"struct removed: {name}")
            continue
        old_fields = old_struct["fields"]
        new_fields = new_struct["fields"]
        if len(new_fields) < len(old_fields) or new_fields[: len(old_fields)] != old_fields:
            issues.append(
                f"struct fields changed or reordered: {name} (fields extend "
                "only by appending, AVUI-ABI-006)"
            )

    for name, old_values in old.get("enums", {}).items():
        new_values = {
            entry["name"]: entry["value"]
            for entry in new.get("enums", {}).get(name, [])
        }
        for entry in old_values:
            if entry["name"] not in new_values:
                issues.append(f"enum value removed: {name}.{entry['name']}")
            elif new_values[entry["name"]] != entry["value"]:
                issues.append(f"enum value changed: {name}.{entry['name']}")

    for name, value in old.get("constants", {}).items():
        if name not in new.get("constants", {}):
            issues.append(f"constant removed: {name}")
        elif new["constants"][name] != value and name not in {
            "AVUI_C_ABI_MINOR",
            "AVUI_C_ABI_VERSION",
        }:
            issues.append(f"constant changed: {name}")

    for name in old.get("handles", []):
        if name not in new.get("handles", []):
            issues.append(f"handle removed: {name}")
    for name, old_cb in old.get("callbacks", {}).items():
        new_cb = new.get("callbacks", {}).get(name)
        if new_cb is None:
            issues.append(f"callback removed: {name}")
        elif new_cb != old_cb:
            issues.append(f"callback signature changed: {name}")
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--stdout", action="store_true")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--version-script", type=Path, default=None,
                        help="emit a GNU linker version script for the "
                             "manifest's symbol version node")
    parser.add_argument("--check-additive", nargs=2, metavar=("OLD", "NEW"),
                        type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        if args.check_additive:
            old = json.loads(args.check_additive[0].read_text(encoding="utf-8"))
            new = json.loads(args.check_additive[1].read_text(encoding="utf-8"))
            issues = check_additive(old, new)
            if issues:
                for issue in issues:
                    print(f"additive violation: {issue}", file=sys.stderr)
                return 1
            print(
                f"additive evolution OK: {args.check_additive[0]} -> "
                f"{args.check_additive[1]}"
            )
            return 0

        document = generate()
        text = serialize(document)
        if args.version_script is not None:
            abi = document["abi"]
            node = abi["symbol_version_node"]
            functions = document.get("functions", [])
            lines = [f"{node} {{", "  global:"]
            lines += [f"    {fn['name']};" for fn in functions]
            lines += ["  local:", "    *;", "};", ""]
            args.version_script.parent.mkdir(parents=True, exist_ok=True)
            args.version_script.write_text("\n".join(lines), encoding="utf-8", newline="\n")
            print(f"wrote {args.version_script}")
            return 0
        if args.stdout:
            sys.stdout.write(text)
            return 0
        if args.check:
            if not OUTPUT_PATH.is_file():
                print(f"manifest missing: {OUTPUT_PATH}", file=sys.stderr)
                return 1
            if OUTPUT_PATH.read_text(encoding="utf-8") != text:
                print(
                    f"manifest is stale: {OUTPUT_PATH} (regenerate with "
                    f"{GENERATOR})",
                    file=sys.stderr,
                )
                return 1
            print(f"manifest is up to date: {OUTPUT_PATH}")
            return 0
        output = args.output or OUTPUT_PATH
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {output}")
        return 0
    except (ManifestError, OSError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

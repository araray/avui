"""Explicit, local, digest-pinned package directories (AVUI-CFG-021)."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from avui.plugins.semver import framework_version_satisfies

from .source import SourceDocument, SourceLimits, parse_app_source, parse_data_source

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,127}")


def _read(path: Path, root: Path, limit: int) -> bytes:
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"missing or disallowed package file {path.name!r}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} exceeds the package file limit")
    return data


def _metadata(
    data: bytes, path: Path, schema: str, limits: SourceLimits
) -> dict[str, Any]:
    result = parse_data_source(data.decode("utf-8"), str(path), limits)
    value = result.document.value if result.ok and result.document else None
    if not isinstance(value, dict) or value.get("schema") != schema:
        raise ValueError(f"expected {schema} in {path.name}")
    return value


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a mapping")
    return value


def _bindings(manifest: dict[str, Any], declaration: dict[str, Any]) -> dict[str, Any]:
    specs = _mapping(manifest.get("parameters", {}), "parameters")
    params = _mapping(declaration.get("with", {}), "with")
    slots = manifest.get("slots", [])
    supplied = _mapping(declaration.get("slots", {}), "slots")
    if not isinstance(slots, list) or not all(isinstance(k, str) for k in slots):
        raise ValueError("manifest slots must be a list of names")
    if params.keys() - specs.keys() or supplied.keys() - set(slots):
        raise ValueError("undeclared package parameter or slot")
    values: dict[str, Any] = {}
    for name, spec in specs.items():
        kind = _mapping(spec, name).get("type")
        value = params.get(name, spec.get("default"))
        if not (
            (kind == "string" and isinstance(value, str))
            or (kind == "boolean" and isinstance(value, bool))
            or (kind == "integer" and type(value) is int)
            or (kind == "number" and type(value) in (float, int))
        ):
            raise ValueError(f"missing or mistyped parameter {name!r}")
        values["${param:" + name + "}"] = value
    for name in slots:
        content = supplied.get(name, [])
        if not isinstance(content, list) or not all(
            isinstance(v, dict) for v in content
        ):
            raise ValueError(f"slot {name!r} requires a list of widget declarations")
        values["${slot:" + name + "}"] = content
    return values


def _substitute(
    doc: SourceDocument, values: dict[str, Any], limits: SourceLimits
) -> None:
    # Count before copying. Repeating a large slot must not amplify a small
    # input beyond the expansion limit. Imported values are never re-templated.
    nodes = size = 0

    def visit(value: Any, depth: int, replace: bool) -> Any:
        nonlocal nodes, size
        if (
            replace
            and isinstance(value, str)
            and value.startswith(("${param:", "${slot:"))
        ):
            if value not in values:
                raise ValueError("unknown package placeholder")
            return visit(values[value], depth, False)
        nodes += 1
        if depth > limits.max_depth or nodes > limits.max_nodes:
            raise ValueError("package expansion exceeds depth or node limit")
        if isinstance(value, dict):
            size += sum(len(key.encode()) for key in value)
            result = {k: visit(v, depth + 1, replace) for k, v in value.items()}
        elif isinstance(value, list):
            return [visit(item, depth + 1, replace) for item in value]
        else:
            size += len(json.dumps(value, ensure_ascii=False).encode())
            if size > limits.max_bytes:
                raise ValueError("package expansion exceeds byte limit")
            return deepcopy(value)
        return result

    doc.value = visit(doc.value, 0, True)
    doc.node_count = max(doc.node_count, nodes)
    doc.source_bytes = max(doc.source_bytes, size)


def requirement(declaration: dict[str, Any]) -> tuple[str, str]:
    name, sep, version_range = declaration["from"][4:].partition("@")
    if not sep or not _NAME.fullmatch(name) or not version_range:
        raise ValueError("expected pkg:name@range")
    return name, version_range


def resolve(
    root: Path, declaration: dict[str, Any], limits: SourceLimits
) -> tuple[Path, SourceDocument]:
    lock_path = (root / "avui.lock.json").resolve()
    lock = _metadata(
        _read(lock_path, root, min(limits.max_bytes, 1048576)),
        lock_path,
        "avui.lock/v1",
        limits,
    )
    packages = _mapping(lock.get("packages"), "locked packages")
    return resolve_pin(root, declaration, limits, packages)


def resolve_pin(
    root: Path,
    declaration: dict[str, Any],
    limits: SourceLimits,
    packages: dict[str, Any],
) -> tuple[Path, SourceDocument]:
    name, version_range = requirement(declaration)
    pin = _mapping(packages.get(name), f"lock entry for {name}")
    path = pin.get("path")
    version = pin.get("version")
    if not isinstance(path, str) or not path or Path(path).is_absolute():
        raise ValueError("package path must be relative")
    if not isinstance(version, str) or not framework_version_satisfies(
        version, version_range
    ):
        raise ValueError("locked version does not satisfy the requested range")
    folder = (root / path).resolve()
    if not folder.is_relative_to(root):
        raise ValueError("package directory escapes application root")
    manifest_path = (folder / "avui.pkg.json").resolve()
    raw = _read(manifest_path, folder, min(limits.max_bytes, 65536))
    manifest = _metadata(raw, manifest_path, "avui.pkg/v1", limits)
    if manifest.get("name") != name or manifest.get("version") != version:
        raise ValueError("package identity differs from lock")
    entry = manifest.get("entry")
    if not isinstance(entry, str) or not entry or Path(entry).is_absolute():
        raise ValueError("manifest entry must be relative")
    target = (folder / entry).resolve()
    source = _read(target, folder, limits.max_bytes)
    digest = "sha256:" + sha256(raw + b"\n" + source).hexdigest()
    if digest != pin.get("digest"):
        raise ValueError("package content differs from lock")
    parsed = parse_app_source(source.decode("utf-8"), str(target), limits)
    if not parsed.ok or parsed.document is None:
        raise ValueError(f"invalid entry document {entry!r}")
    doc = parsed.document
    _substitute(doc, _bindings(manifest, declaration), limits)
    doc.source_bytes += len(raw)
    return target, doc

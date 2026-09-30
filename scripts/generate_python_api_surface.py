#!/usr/bin/env python3
"""Generate and verify AVUI/Python's classified public API manifest."""

from __future__ import annotations

import argparse
import ast
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from functools import total_ordering
import importlib
import inspect
import json
import math
from pathlib import Path
import re
import sys
import tomllib
from types import ModuleType
from typing import Any, cast


ROOT = Path(__file__).resolve().parents[1]
PYTHON_ROOT = ROOT / "python"
POLICY_PATH = PYTHON_ROOT / "api_surface_policy.toml"
OUTPUT_PATH = PYTHON_ROOT / "avui" / "api_surface.json"
POLICY_SCHEMA = "avui.python-api-policy/v1"
MANIFEST_SCHEMA = "avui.python-api-surface/v1"
GENERATOR = "scripts/generate_python_api_surface.py"
CLASSIFICATIONS = frozenset({"stable", "provisional", "internal"})
KINDS = frozenset({"async-function", "class", "function", "module", "value"})
SEMVER_PATTERN = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
ADDRESS_PATTERN = re.compile(r" at 0x[0-9A-Fa-f]+")

Json = dict[str, Any]


@dataclass(frozen=True, slots=True)
class SourceRule:
    source_prefix: str
    classification: str


@dataclass(frozen=True, slots=True)
class Deprecation:
    name: str
    replacement: str
    removal_release: str
    diagnostic_code: str


@dataclass(frozen=True, slots=True)
class Policy:
    package: str
    curated_modules: tuple[str, ...]
    defaults: dict[str, str]
    source_rules: tuple[SourceRule, ...]
    overrides: dict[str, str]
    deprecations: tuple[Deprecation, ...]


class SurfaceError(ValueError):
    """The policy, facade, or manifest is structurally invalid."""


@total_ordering
@dataclass(frozen=True, slots=True)
class SemVer:
    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] | None = None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return (
            self.major,
            self.minor,
            self.patch,
            self.prerelease,
        ) == (
            other.major,
            other.minor,
            other.patch,
            other.prerelease,
        )

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        core = self.major, self.minor, self.patch
        other_core = other.major, other.minor, other.patch
        if core != other_core:
            return core < other_core
        if self.prerelease is None:
            return False
        if other.prerelease is None:
            return True
        for left, right in zip(self.prerelease, other.prerelease):
            if left == right:
                continue
            left_numeric = left.isdigit()
            right_numeric = right.isdigit()
            if left_numeric and right_numeric:
                return int(left) < int(right)
            if left_numeric != right_numeric:
                return left_numeric
            return left < right
        return len(self.prerelease) < len(other.prerelease)


def _mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise SurfaceError(f"{label} must be a string-keyed table")
    return value


def _classification(value: object, label: str) -> str:
    if not isinstance(value, str) or value not in CLASSIFICATIONS:
        raise SurfaceError(
            f"{label} must be one of {sorted(CLASSIFICATIONS)!r}"
        )
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise SurfaceError(f"{label} must be non-empty bounded text")
    return value


def load_policy(path: Path = POLICY_PATH) -> Policy:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise SurfaceError(f"cannot read API policy {path}: {error}") from error
    expected = {
        "schema",
        "package",
        "curated_modules",
        "defaults",
        "source_rules",
        "overrides",
        "deprecations",
    }
    unknown = set(raw) - expected
    missing = expected - set(raw)
    if unknown or missing:
        raise SurfaceError(
            f"API policy keys differ: missing={sorted(missing)!r}, "
            f"unknown={sorted(unknown)!r}"
        )
    if raw["schema"] != POLICY_SCHEMA:
        raise SurfaceError(f"unsupported API policy schema {raw['schema']!r}")
    package = _text(raw["package"], "policy package")
    modules_value = raw["curated_modules"]
    if not isinstance(modules_value, list) or not modules_value:
        raise SurfaceError("curated_modules must be a non-empty array")
    modules = tuple(
        _text(value, f"curated_modules[{index}]")
        for index, value in enumerate(modules_value)
    )
    if len(set(modules)) != len(modules) or modules[0] != package:
        raise SurfaceError("curated_modules must be unique and begin with the package")
    defaults_raw = _mapping(raw["defaults"], "defaults")
    if set(defaults_raw) != set(modules):
        raise SurfaceError("defaults must classify every curated module exactly once")
    defaults = {
        module: _classification(defaults_raw[module], f"defaults.{module}")
        for module in modules
    }
    rules_value = raw["source_rules"]
    if not isinstance(rules_value, list):
        raise SurfaceError("source_rules must be an array of tables")
    rules: list[SourceRule] = []
    for index, value in enumerate(rules_value):
        item = _mapping(value, f"source_rules[{index}]")
        if set(item) != {"source_prefix", "classification"}:
            raise SurfaceError(
                f"source_rules[{index}] must contain source_prefix and classification"
            )
        rules.append(
            SourceRule(
                _text(item["source_prefix"], f"source_rules[{index}].source_prefix"),
                _classification(
                    item["classification"],
                    f"source_rules[{index}].classification",
                ),
            )
        )
    if len({rule.source_prefix for rule in rules}) != len(rules):
        raise SurfaceError("source rule prefixes must be unique")
    overrides_raw = _mapping(raw["overrides"], "overrides")
    overrides = {
        _text(name, "override name"): _classification(
            classification, f"overrides.{name}"
        )
        for name, classification in overrides_raw.items()
    }
    deprecations_value = raw["deprecations"]
    if not isinstance(deprecations_value, list):
        raise SurfaceError("deprecations must be an array of tables")
    deprecations: list[Deprecation] = []
    for index, value in enumerate(deprecations_value):
        item = _mapping(value, f"deprecations[{index}]")
        required = {"name", "replacement", "removal_release", "diagnostic_code"}
        if set(item) != required:
            raise SurfaceError(
                f"deprecations[{index}] must contain {sorted(required)!r}"
            )
        deprecations.append(
            Deprecation(
                _text(item["name"], f"deprecations[{index}].name"),
                _text(item["replacement"], f"deprecations[{index}].replacement"),
                _text(
                    item["removal_release"],
                    f"deprecations[{index}].removal_release",
                ),
                _text(
                    item["diagnostic_code"],
                    f"deprecations[{index}].diagnostic_code",
                ),
            )
        )
    if len({item.name for item in deprecations}) != len(deprecations):
        raise SurfaceError("deprecated names must be unique")
    return Policy(
        package,
        modules,
        defaults,
        tuple(rules),
        overrides,
        tuple(deprecations),
    )


def _module_path(module: str) -> Path:
    candidate = PYTHON_ROOT.joinpath(*module.split("."))
    path = candidate / "__init__.py" if candidate.is_dir() else candidate.with_suffix(".py")
    if not path.is_file():
        raise SurfaceError(f"curated module {module!r} has no source file")
    return path


def _assigned_names(target: ast.expr) -> tuple[str, ...]:
    if isinstance(target, ast.Name):
        return (target.id,)
    if isinstance(target, (ast.Tuple, ast.List)):
        return tuple(
            name for item in target.elts for name in _assigned_names(item)
        )
    return ()


def _import_source(module: str, node: ast.ImportFrom, alias: ast.alias) -> str:
    if node.level == 0:
        if node.module is None:
            raise SurfaceError(f"absolute import without a module in {module}")
        return node.module
    parts = module.split(".")
    keep = len(parts) - (node.level - 1)
    if keep <= 0:
        raise SurfaceError(f"relative import escapes package in {module}")
    base = parts[:keep]
    if node.module:
        base.extend(node.module.split("."))
    else:
        base.append(alias.name)
    return ".".join(base)


def facade_exports(module: str) -> tuple[tuple[str, str], ...]:
    path = _module_path(module)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as error:
        raise SurfaceError(f"cannot parse curated module {module}: {error}") from error
    sources: dict[str, str] = {}
    declared: set[str] = set()
    all_value: object | None = None
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    raise SurfaceError(f"curated module {module} uses a star import")
                local = alias.asname or alias.name
                sources[local] = _import_source(module, node, alias)
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            declared.add(node.name)
            continue
        if isinstance(node, ast.Assign):
            names = tuple(
                name for target in node.targets for name in _assigned_names(target)
            )
            declared.update(names)
            if "__all__" in names:
                try:
                    all_value = ast.literal_eval(node.value)
                except (ValueError, SyntaxError) as error:
                    raise SurfaceError(
                        f"{module}.__all__ must be a literal string sequence"
                    ) from error
            continue
        if isinstance(node, ast.AnnAssign):
            declared.update(_assigned_names(node.target))
    if not isinstance(all_value, (list, tuple)) or any(
        not isinstance(name, str) or not name for name in all_value
    ):
        raise SurfaceError(f"{module}.__all__ must be a non-empty string sequence")
    names = tuple(all_value)
    if len(names) != len(set(names)):
        raise SurfaceError(f"{module}.__all__ contains duplicate names")
    exports: list[tuple[str, str]] = []
    for name in names:
        if name in sources:
            source = sources[name]
        elif name in declared:
            source = module
        else:
            raise SurfaceError(
                f"{module}.__all__ exports {name!r} without importing or declaring it"
            )
        exports.append((name, source))
    return tuple(exports)


def _annotation(value: object) -> str | None:
    if value is inspect.Signature.empty:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, type):
        return f"{value.__module__}.{value.__qualname__}"
    return ADDRESS_PATTERN.sub("", str(value))


def _default(value: object) -> object:
    if value is inspect.Signature.empty:
        raise SurfaceError("internal error: missing default cannot be encoded")
    if value is None or type(value) in {bool, int, str}:
        return value
    if type(value) is float:
        return value if math.isfinite(value) else repr(value)
    if isinstance(value, Enum):
        return {
            "enum": f"{type(value).__module__}.{type(value).__qualname__}.{value.name}"
        }
    if isinstance(value, tuple):
        return {"tuple": [_default(item) for item in value]}
    if isinstance(value, frozenset):
        encoded = [_default(item) for item in value]
        return {"frozenset": sorted(encoded, key=lambda item: json.dumps(item, sort_keys=True))}
    if inspect.isfunction(value) or inspect.isclass(value):
        return {"callable": f"{value.__module__}.{value.__qualname__}"}
    return {"repr": ADDRESS_PATTERN.sub("", repr(value))}


def _signature(value: object) -> Json | None:
    try:
        signature = inspect.signature(
            cast(Callable[..., object], value), follow_wrapped=False
        )
    except (TypeError, ValueError):
        return None
    parameters: list[Json] = []
    for parameter in signature.parameters.values():
        item: Json = {
            "kind": parameter.kind.name.lower().replace("_", "-"),
            "name": parameter.name,
        }
        annotation = _annotation(parameter.annotation)
        if annotation is not None:
            item["annotation"] = annotation
        if parameter.default is not inspect.Signature.empty:
            item["default"] = _default(parameter.default)
        parameters.append(item)
    result: Json = {"parameters": parameters}
    returns = _annotation(signature.return_annotation)
    if returns is not None:
        result["return"] = returns
    return result


def _kind(value: object) -> str:
    if inspect.isclass(value):
        return "class"
    if inspect.iscoroutinefunction(value):
        return "async-function"
    if inspect.isfunction(value) or inspect.isbuiltin(value):
        return "function"
    if isinstance(value, ModuleType):
        return "module"
    return "value"


def _symbol_classification(
    policy: Policy,
    module: str,
    qualified_name: str,
    source: str,
    used_rules: set[str],
) -> str:
    classification = policy.defaults[module]
    matches = [
        rule for rule in policy.source_rules if source.startswith(rule.source_prefix)
    ]
    if matches:
        longest = max(len(rule.source_prefix) for rule in matches)
        selected = [rule for rule in matches if len(rule.source_prefix) == longest]
        if len({rule.classification for rule in selected}) != 1:
            raise SurfaceError(f"ambiguous source rules for {qualified_name}")
        for rule in matches:
            used_rules.add(rule.source_prefix)
        classification = selected[0].classification
    return policy.overrides.get(qualified_name, classification)


def generate_manifest(policy: Policy | None = None) -> Json:
    selected = policy or load_policy()
    if str(PYTHON_ROOT) not in sys.path:
        sys.path.insert(0, str(PYTHON_ROOT))
    symbols: list[Json] = []
    used_rules: set[str] = set()
    seen_overrides: set[str] = set()
    version: str | None = None
    for module_name in selected.curated_modules:
        parsed = facade_exports(module_name)
        module = importlib.import_module(module_name)
        runtime_all = getattr(module, "__all__", None)
        parsed_names = tuple(name for name, _source in parsed)
        if not isinstance(runtime_all, (list, tuple)) or tuple(runtime_all) != parsed_names:
            raise SurfaceError(f"runtime {module_name}.__all__ differs from source")
        if module_name == selected.package:
            candidate = getattr(module, "__version__", None)
            version = _text(candidate, "package __version__")
        for name, source in parsed:
            if not hasattr(module, name):
                raise SurfaceError(f"{module_name} does not expose {name!r} at runtime")
            qualified = f"{module_name}.{name}"
            if qualified in selected.overrides:
                seen_overrides.add(qualified)
            value = getattr(module, name)
            kind = _kind(value)
            classification = _symbol_classification(
                selected,
                module_name,
                qualified,
                source,
                used_rules,
            )
            # AVUI-PLG-022: the curated import surface exposes only stable
            # and provisional APIs. An internal classification inside a
            # curated facade is a policy defect, not a publishable entry.
            if classification == "internal":
                raise SurfaceError(
                    f"curated surface exposes internal symbol: {qualified} "
                    "(AVUI-PLG-022: curated facades carry stable and "
                    "provisional APIs only)"
                )
            entry: Json = {
                "classification": classification,
                "kind": kind,
                "name": qualified,
                "source": source,
            }
            if kind in {"async-function", "class", "function"}:
                signature = _signature(value)
                if signature is not None:
                    entry["signature"] = signature
            symbols.append(entry)
    unused_rules = {rule.source_prefix for rule in selected.source_rules} - used_rules
    unused_overrides = set(selected.overrides) - seen_overrides
    if unused_rules or unused_overrides:
        raise SurfaceError(
            f"unused API policy entries: rules={sorted(unused_rules)!r}, "
            f"overrides={sorted(unused_overrides)!r}"
        )
    if version is None:
        raise SurfaceError("curated package did not expose __version__")
    symbols.sort(key=lambda item: item["name"])
    counts = {classification: 0 for classification in sorted(CLASSIFICATIONS)}
    for symbol in symbols:
        counts[symbol["classification"]] += 1
    deprecations = [
        {
            "diagnostic_code": item.diagnostic_code,
            "name": item.name,
            "removal_release": item.removal_release,
            "replacement": item.replacement,
            "warning": "DeprecationWarning",
        }
        for item in sorted(selected.deprecations, key=lambda item: item.name)
    ]
    document: Json = {
        "$schema": MANIFEST_SCHEMA,
        "curated_modules": list(selected.curated_modules),
        "deprecations": deprecations,
        "generated_by": GENERATOR,
        "package": selected.package,
        "summary": {"symbols": len(symbols), **counts},
        "symbols": symbols,
        "version": version,
    }
    issues = validate_manifest(document)
    if issues:
        raise SurfaceError("generated API manifest is invalid: " + "; ".join(issues))
    return document


def _semver(value: object) -> SemVer | None:
    if not isinstance(value, str):
        return None
    match = SEMVER_PATTERN.fullmatch(value)
    if match is None:
        return None
    prerelease = (
        tuple(match.group(4).split(".")) if match.group(4) is not None else None
    )
    if prerelease is not None and any(
        part.isdigit() and len(part) > 1 and part.startswith("0")
        for part in prerelease
    ):
        return None
    return SemVer(
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        prerelease,
    )


def _manifest_symbols(document: Json) -> dict[str, Json]:
    value = document.get("symbols")
    if not isinstance(value, list):
        return {}
    return {
        item["name"]: item
        for item in value
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }


def validate_manifest(document: object) -> list[str]:
    if not isinstance(document, dict):
        return ["manifest root must be an object"]
    issues: list[str] = []
    if document.get("$schema") != MANIFEST_SCHEMA:
        issues.append("manifest schema is unsupported")
    package = document.get("package")
    if not isinstance(package, str) or not package:
        issues.append("manifest package must be non-empty text")
    version = document.get("version")
    parsed_version = _semver(version)
    if parsed_version is None:
        issues.append("manifest version must be semantic version text")
    modules = document.get("curated_modules")
    if not isinstance(modules, list) or not modules or any(
        not isinstance(module, str) or not module for module in modules
    ):
        issues.append("curated_modules must be a non-empty string array")
        module_set: set[str] = set()
    else:
        module_set = set(modules)
        if len(module_set) != len(modules):
            issues.append("curated_modules contains duplicates")
    symbols_value = document.get("symbols")
    names: list[str] = []
    counts = {classification: 0 for classification in sorted(CLASSIFICATIONS)}
    if not isinstance(symbols_value, list):
        issues.append("symbols must be an array")
        symbols_value = []
    for index, value in enumerate(symbols_value):
        if not isinstance(value, dict):
            issues.append(f"symbols[{index}] must be an object")
            continue
        name = value.get("name")
        source = value.get("source")
        classification = value.get("classification")
        kind = value.get("kind")
        if not isinstance(name, str) or not name:
            issues.append(f"symbols[{index}].name must be non-empty text")
        else:
            names.append(name)
            if module_set and name.rpartition(".")[0] not in module_set:
                issues.append(f"symbol {name} is outside curated modules")
        if not isinstance(source, str) or not source:
            issues.append(f"symbols[{index}].source must be non-empty text")
        if classification not in CLASSIFICATIONS:
            issues.append(f"symbols[{index}] has invalid classification")
        elif classification == "internal":
            issues.append(
                f"symbols[{index}] is internal: curated facades carry stable "
                "and provisional APIs only (AVUI-PLG-022)"
            )
        else:
            counts[classification] += 1
        if kind not in KINDS:
            issues.append(f"symbols[{index}] has invalid kind")
        signature = value.get("signature")
        if signature is not None and not isinstance(signature, dict):
            issues.append(f"symbols[{index}].signature must be an object")
    if names != sorted(names):
        issues.append("symbols must be sorted by name")
    if len(names) != len(set(names)):
        issues.append("symbols contains duplicate names")
    expected_summary = {"symbols": len(symbols_value), **counts}
    if document.get("summary") != expected_summary:
        issues.append("summary does not match symbol classifications")
    symbol_map = _manifest_symbols(document)
    deprecations = document.get("deprecations")
    deprecated_names: list[str] = []
    if not isinstance(deprecations, list):
        issues.append("deprecations must be an array")
        deprecations = []
    for index, value in enumerate(deprecations):
        if not isinstance(value, dict):
            issues.append(f"deprecations[{index}] must be an object")
            continue
        required = {
            "diagnostic_code",
            "name",
            "removal_release",
            "replacement",
            "warning",
        }
        if set(value) != required:
            issues.append(f"deprecations[{index}] has wrong fields")
            continue
        name = value.get("name")
        replacement = value.get("replacement")
        removal = value.get("removal_release")
        diagnostic = value.get("diagnostic_code")
        if not isinstance(name, str):
            issues.append(f"deprecations[{index}].name must be text")
            continue
        deprecated_names.append(name)
        symbol = symbol_map.get(name)
        if symbol is None or symbol.get("classification") != "stable":
            issues.append(f"deprecated symbol {name} must exist and be stable")
        replacement_symbol = symbol_map.get(replacement) if isinstance(replacement, str) else None
        if (
            replacement_symbol is None
            or replacement_symbol.get("classification") != "stable"
            or replacement == name
        ):
            issues.append(f"deprecated symbol {name} needs a distinct stable replacement")
        removal_version = _semver(removal)
        if removal_version is None or (
            parsed_version is not None and removal_version <= parsed_version
        ):
            issues.append(f"deprecated symbol {name} needs a future removal release")
        if value.get("warning") != "DeprecationWarning":
            issues.append(f"deprecated symbol {name} must use DeprecationWarning")
        if not isinstance(diagnostic, str) or not diagnostic.startswith("AVUI-"):
            issues.append(f"deprecated symbol {name} needs a structured diagnostic code")
    if deprecated_names != sorted(deprecated_names):
        issues.append("deprecations must be sorted by name")
    if len(deprecated_names) != len(set(deprecated_names)):
        issues.append("deprecations contains duplicate names")
    return issues


def compatibility_issues(previous: object, current: object) -> list[str]:
    previous_issues = validate_manifest(previous)
    current_issues = validate_manifest(current)
    if previous_issues or current_issues:
        return [
            *(f"previous: {issue}" for issue in previous_issues),
            *(f"current: {issue}" for issue in current_issues),
        ]
    assert isinstance(previous, dict)
    assert isinstance(current, dict)
    issues: list[str] = []
    if previous["package"] != current["package"]:
        return ["manifest packages differ"]
    previous_version = _semver(previous["version"])
    current_version = _semver(current["version"])
    assert previous_version is not None and current_version is not None
    if current_version < previous_version:
        issues.append("manifest version regressed")
    major_increased = current_version.major > previous_version.major
    previous_symbols = _manifest_symbols(previous)
    current_symbols = _manifest_symbols(current)
    for name, old in sorted(previous_symbols.items()):
        if old.get("classification") != "stable":
            continue
        new = current_symbols.get(name)
        if new is None:
            if not major_increased:
                issues.append(f"stable symbol removed without a major release: {name}")
            continue
        if new.get("classification") != "stable" and not major_increased:
            issues.append(f"stable symbol downgraded without a major release: {name}")
            continue
        if old.get("kind") != new.get("kind") and not major_increased:
            issues.append(
                f"stable symbol kind changed without a major release: {name}"
            )
        if (
            not _signature_is_backward_compatible(
                old.get("signature"),
                new.get("signature"),
            )
            and not major_increased
        ):
            issues.append(
                f"stable symbol signature changed without a major release: {name}"
            )
    return issues


def _signature_is_backward_compatible(previous: object, current: object) -> bool:
    """Accept an unchanged signature or optional parameters appended to it."""

    if previous == current:
        return True
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return False
    if previous.get("return") != current.get("return"):
        return False
    previous_parameters = previous.get("parameters")
    current_parameters = current.get("parameters")
    if not isinstance(previous_parameters, list) or not isinstance(
        current_parameters, list
    ):
        return False
    if current_parameters[: len(previous_parameters)] != previous_parameters:
        return False
    additions = current_parameters[len(previous_parameters) :]
    return bool(additions) and all(
        isinstance(parameter, dict) and "default" in parameter
        for parameter in additions
    )


def encoded(document: Json) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _load_json(path: Path) -> Json:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SurfaceError(f"cannot read API manifest {path}: {error}") from error
    if not isinstance(value, dict):
        raise SurfaceError(f"API manifest {path} root must be an object")
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--check", action="store_true", help="fail when the checked manifest drifts"
    )
    output.add_argument(
        "--stdout", action="store_true", help="write the generated manifest to stdout"
    )
    parser.add_argument(
        "--compare",
        type=Path,
        help="fail on a non-major breaking change from a prior manifest",
    )
    args = parser.parse_args()
    try:
        document = generate_manifest()
        artifact = encoded(document)
        if args.compare is not None:
            issues = compatibility_issues(_load_json(args.compare), document)
            if issues:
                for issue in issues:
                    print(f"incompatible API surface: {issue}", file=sys.stderr)
                return 1
        if args.stdout:
            print(artifact, end="")
            return 0
        if args.check:
            if not OUTPUT_PATH.is_file() or OUTPUT_PATH.read_text(encoding="utf-8") != artifact:
                print(
                    f"stale generated API surface: {OUTPUT_PATH.relative_to(ROOT)}",
                    file=sys.stderr,
                )
                return 1
            return 0
        if args.compare is None:
            OUTPUT_PATH.write_text(artifact, encoding="utf-8", newline="\n")
        return 0
    except SurfaceError as error:
        print(f"invalid API surface: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

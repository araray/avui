#!/usr/bin/env python3
"""Generate and verify AVUI/C++'s classified public-surface manifest.

Implements the artifact foundations of AVUI-API-003/004 and AVUI-PLG-022 for
the C++ realization (format and granularity frozen by ADR-0007 D4):

- the header inventory is the CMake install set, parsed from
  ``cpp/CMakeLists.txt`` ``install(DIRECTORY ...)`` rules (honoring
  ``PATTERN ... EXCLUDE``); an unrecognized rule is a failure, never a silent
  omission;
- every installed header is classified into exactly one Table 12.4 tier via
  longest-prefix rules in the policy; headers under ``avui/detail/`` are
  internal and MUST NOT appear in the install set;
- every installed header's ``avui/`` include graph must stay within installed
  public headers (reachability clause of AVUI-API-003);
- namespace-scope named declarations are extracted by a fail-closed scanner:
  every namespace must be inside the curated namespace roots (namespaces with
  a ``detail`` segment are explicitly internal per Table 14.17), every
  namespace-scope statement must be recognized, and every declaration must
  receive a Table 14.17 classification (header rule by default, explicit
  symbol override with unused-override detection).

Symbol granularity is namespace-scope named declarations (classes, structs,
unions, enums, type aliases, free functions, namespace-scope values); class
members ride their class. The manifest claims exactly what it checks — it is
a classification surface, not a compiler-exact AST.

The tool is a source-tree artifact generator: it compiles nothing, imports no
plugins, and touches no terminal.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "cpp" / "api_surface_policy.toml"
OUTPUT_PATH = ROOT / "cpp" / "api_surface.json"
CPP_CMAKE_PATH = ROOT / "cpp" / "CMakeLists.txt"
POLICY_SCHEMA = "avui.cpp-api-policy/v1"
MANIFEST_SCHEMA = "avui.cpp-api-surface/v1"
GENERATOR = "scripts/generate_cpp_api_surface.py"
CLASSIFICATIONS = frozenset({"stable", "provisional", "internal"})
TIERS = frozenset(
    {"stable-c-abi", "public-cpp-api", "internal", "generated-bindings"}
)
KINDS = frozenset(
    {"alias", "class", "enum", "function", "struct", "union", "value"}
)
NAMESPACE_ROOTS_KEY = "namespace_roots"

OPERATOR_TOKENS = {
    "=": "operator=",
    "==": "operator==",
    "!=": "operator!=",
    "<": "operator<",
    ">": "operator>",
    "<=": "operator<=",
    ">=": "operator>=",
    "+": "operator+",
    "-": "operator-",
    "*": "operator*",
    "/": "operator/",
    "%": "operator%",
    "<<": "operator<<",
    ">>": "operator>>",
    "()": "operator()",
    "[]": "operator[]",
    "->": "operator->",
    "++": "operator++",
    "--": "operator--",
    "!": "operator!",
    "&": "operator&",
    "|": "operator|",
    "^": "operator^",
    "~": "operator~",
    ",": "operator,",
}

Json = dict[str, Any]


class SurfaceError(ValueError):
    """The policy, the install set, a header, or the manifest is invalid."""


@dataclass(frozen=True, slots=True)
class HeaderRule:
    path_prefix: str
    tier: str
    classification: str


@dataclass(frozen=True, slots=True)
class Policy:
    project_file: str
    install_roots: tuple[str, ...]
    header_namespace: str
    namespace_roots: tuple[str, ...]
    internal_namespace_segments: tuple[str, ...]
    declaration_macros: tuple[str, ...]
    rules: tuple[HeaderRule, ...]
    symbol_overrides: dict[str, str]


@dataclass(frozen=True, slots=True)
class Symbol:
    name: str
    kind: str
    header: str
    classification: str
    line: int


# --- policy -----------------------------------------------------------------


def _mapping(value: object, label: str) -> Json:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise SurfaceError(f"{label} must be a string-keyed table")
    return value


def _text(value: object, label: str, limit: int = 1024) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise SurfaceError(f"{label} must be non-empty bounded text")
    return value


def _classification(value: object, label: str) -> str:
    if not isinstance(value, str) or value not in CLASSIFICATIONS:
        raise SurfaceError(f"{label} must be one of {sorted(CLASSIFICATIONS)!r}")
    return value


def load_policy(path: Path = POLICY_PATH) -> Policy:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise SurfaceError(f"cannot read C++ API policy {path}: {error}") from error
    expected = {
        "schema",
        "project_file",
        "install_roots",
        "header_namespace",
        NAMESPACE_ROOTS_KEY,
        "internal_namespace_segments",
        "declaration_macros",
        "header_rules",
        "symbol_overrides",
    }
    unknown = set(raw) - expected
    missing = expected - set(raw)
    if unknown or missing:
        raise SurfaceError(
            f"C++ API policy keys differ: missing={sorted(missing)!r}, "
            f"unknown={sorted(unknown)!r}"
        )
    if raw["schema"] != POLICY_SCHEMA:
        raise SurfaceError(f"unsupported C++ API policy schema {raw['schema']!r}")
    namespace_roots = _string_list(raw[NAMESPACE_ROOTS_KEY], NAMESPACE_ROOTS_KEY)
    if not namespace_roots:
        raise SurfaceError("namespace_roots must be a non-empty array")
    rules_value = raw["header_rules"]
    if not isinstance(rules_value, list) or not rules_value:
        raise SurfaceError("header_rules must be a non-empty array of tables")
    rules: list[HeaderRule] = []
    prefixes: set[str] = set()
    for index, value in enumerate(rules_value):
        item = _mapping(value, f"header_rules[{index}]")
        if set(item) != {"path_prefix", "tier", "classification"}:
            raise SurfaceError(
                f"header_rules[{index}] must contain path_prefix, tier, "
                "classification"
            )
        prefix = _text(item["path_prefix"], f"header_rules[{index}].path_prefix")
        tier = _text(item["tier"], f"header_rules[{index}].tier")
        if tier not in TIERS:
            raise SurfaceError(
                f"header_rules[{index}].tier must be one of {sorted(TIERS)!r}"
            )
        rules.append(
            HeaderRule(
                prefix,
                tier,
                _classification(
                    item["classification"], f"header_rules[{index}].classification"
                ),
            )
        )
        if prefix in prefixes:
            raise SurfaceError(f"header rule prefixes must be unique: {prefix!r}")
        prefixes.add(prefix)
    overrides_raw = _mapping(raw["symbol_overrides"], "symbol_overrides")
    overrides = {
        _text(name, "symbol override name"): _classification(
            classification, f"symbol_overrides.{name}"
        )
        for name, classification in overrides_raw.items()
    }
    return Policy(
        project_file=_text(raw["project_file"], "project_file"),
        install_roots=tuple(_string_list(raw["install_roots"], "install_roots")),
        header_namespace=_text(raw["header_namespace"], "header_namespace"),
        namespace_roots=tuple(namespace_roots),
        internal_namespace_segments=tuple(
            _string_list(
                raw["internal_namespace_segments"], "internal_namespace_segments"
            )
        ),
        declaration_macros=tuple(
            _string_list(raw["declaration_macros"], "declaration_macros")
        ),
        rules=tuple(rules),
        symbol_overrides=overrides,
    )


def _string_list(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item for item in value
    ):
        raise SurfaceError(f"{label} must be an array of non-empty strings")
    return value


# --- install set (AVUI-API-003) ---------------------------------------------


def _install_rules(project_path: Path) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Parse the C++ project's ``install(DIRECTORY ...)`` header rules."""

    try:
        text = project_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise SurfaceError(f"cannot read C++ project file {project_path}: {error}") from error
    rules: list[tuple[str, tuple[str, ...]]] = []
    for match in re.finditer(r"install\s*\(\s*DIRECTORY\b", text):
        depth = 1
        cursor = match.end()
        while depth and cursor < len(text):
            if text[cursor] == "(":
                depth += 1
            elif text[cursor] == ")":
                depth -= 1
            cursor += 1
        if depth:
            raise SurfaceError(f"unbalanced install(DIRECTORY in {project_path}")
        arguments = [token.strip('"') for token in text[match.end() : cursor - 1].split()]
        directories: list[str] = []
        excludes: list[str] = []
        index = 0
        while index < len(arguments):
            token = arguments[index]
            if index == 0 and not directories:
                directories.append(token)
                index += 1
                continue
            if token == "DESTINATION":
                index += 2
                continue
            if token == "PATTERN":
                if index + 2 >= len(arguments) or arguments[index + 2] != "EXCLUDE":
                    raise SurfaceError(
                        f"install(DIRECTORY {arguments[0]}) uses a PATTERN "
                        "without EXCLUDE — unrecognized install rule"
                    )
                excludes.append(arguments[index + 1])
                index += 3
                continue
            if token in {"OPTIONAL", "FILES_MATCHING"}:
                index += 1
                continue
            raise SurfaceError(
                f"unrecognized install(DIRECTORY) argument {token!r} — the "
                "header inventory must stay a static, reviewable rule set"
            )
        for directory in directories:
            rules.append((directory, tuple(excludes)))
    if not rules:
        raise SurfaceError(
            f"no install(DIRECTORY) header rules found in {project_path}"
        )
    return tuple(rules)


def install_set(
    project_path: Path,
    roots: tuple[str, ...],
    header_namespace: str,
    root: Path = ROOT,
) -> tuple[tuple[str, Path], ...]:
    """Return sorted (installed path, source path) pairs for installed headers.

    ``roots`` are resolved against ``root`` (the repository root), matching the
    policy file's spelling; ``project_path`` supplies the C++ project whose
    ``install(DIRECTORY ...)`` rules define the inventory.
    """

    cpp_dir = project_path.parent
    inventory: dict[str, Path] = {}
    for directory, excludes in _install_rules(project_path):
        target = (cpp_dir / directory).resolve()
        if not target.is_dir():
            raise SurfaceError(
                f"install(DIRECTORY {directory}) does not exist under the project"
            )
        owning_root: Path | None = None
        for include_root in roots:
            resolved_root = (root / include_root).resolve()
            if target.is_relative_to(resolved_root):
                owning_root = resolved_root
                break
        if owning_root is None:
            raise SurfaceError(
                f"install(DIRECTORY {directory}) lies outside every policy "
                f"install root {roots!r}"
            )
        relative = target.relative_to(owning_root).as_posix()
        if relative != header_namespace and not relative.startswith(
            f"{header_namespace}/"
        ):
            raise SurfaceError(
                f"install(DIRECTORY {directory}) installs outside the "
                f"{header_namespace!r} header namespace"
            )
        prefix = (
            ""
            if relative == header_namespace
            else relative[len(header_namespace) + 1 :] + "/"
        )
        for path in sorted(target.rglob("*.hpp")):
            installed = re.sub(
                r"/{2,}", "/", f"{header_namespace}/{prefix}{path.relative_to(target).as_posix()}"
            )
            components = installed.split("/")
            if any(component in excludes for component in components):
                continue
            previous = inventory.get(installed)
            if previous is not None and previous != path:
                raise SurfaceError(
                    f"header {installed} is installed from two sources: "
                    f"{previous} and {path}"
                )
            inventory[installed] = path
    return tuple(sorted(inventory.items(), key=lambda item: item[0]))


# --- declaration scanner ----------------------------------------------------


def strip_comments_and_literals(text: str) -> str:
    """Blank out comments and string/char literals, preserving newlines."""

    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        following = text[index + 1] if index + 1 < length else ""
        if char == "/" and following == "/":
            while index < length and text[index] != "\n":
                index += 1
            continue
        if char == "/" and following == "*":
            end = text.find("*/", index + 2)
            segment = text[index : end if end != -1 else length]
            out.append("".join(ch if ch == "\n" else " " for ch in segment))
            index = (end + 2) if end != -1 else length
            continue
        if char == '"':
            cursor = index + 1
            while cursor < length:
                if text[cursor] == "\\":
                    cursor += 2
                    continue
                if text[cursor] == '"':
                    break
                cursor += 1
            out.append('""')
            index = cursor + 1
            continue
        if char == "'":
            # A digit separator (C++14 numeric literal, e.g. 300'000) is not
            # a character-literal delimiter: it never forms 'x' or '\x'.
            if not (
                index + 3 < length
                and (
                    (text[index + 1] == "\\" and text[index + 3] == "'")
                    or text[index + 2] == "'"
                )
            ):
                out.append(char)
                index += 1
                continue
            cursor = index + 1
            while cursor < length:
                if text[cursor] == "\\":
                    cursor += 2
                    continue
                if text[cursor] == "'":
                    break
                cursor += 1
            out.append("''")
            index = cursor + 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


DECLARATION_QUALIFIERS = frozenset(
    {
        "const",
        "constexpr",
        "consteval",
        "inline",
        "extern",
        "static",
        "unsigned",
        "signed",
        "long",
        "short",
        "mutable",
        "volatile",
        "thread_local",
        "friend",
    }
)
DECLARATION_TYPE = (
    r"(?:[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*"
    r"(?:\s*<[^<>]*(?:<[^<>]*>)?[^<>]*>)?)"
)
DECLARATION_HEAD_PATTERN = re.compile(
    rf"^(?:(?:{'|'.join(sorted(DECLARATION_QUALIFIERS))})\s+)*"
    rf"(?:{DECLARATION_TYPE}\s*)?[*&\s]*$"
)


def _head_is_type_like(head: str) -> bool:
    """Whether a declaration head (name removed) is a plausible type part."""

    return DECLARATION_HEAD_PATTERN.match(head) is not None


NAMESPACE_OPEN_PATTERN = re.compile(
    r"^namespace\s+([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s*(\{)?\s*$"
)
NAMESPACE_ALIAS_PATTERN = re.compile(r"^namespace\s+[A-Za-z_]\w*\s*=\s*[\w:<>]+;$")
USING_DIRECTIVE_PATTERN = re.compile(r"^using\s+namespace\s+[\w:]+;$")
CLASS_PATTERN = re.compile(r"^(?:class|struct|union)\s+([A-Za-z_]\w*)")
ENUM_PATTERN = re.compile(r"^enum\s+(?:class|struct)?\s*([A-Za-z_]\w*)")
ALIAS_PATTERN = re.compile(r"^using\s+([A-Za-z_]\w*)\s*=")
TYPEDEF_PATTERN = re.compile(r"^typedef\s+.*?([A-Za-z_]\w*)\s*;$")
OPERATOR_PATTERN = re.compile(r"\boperator\s*([^\s(;]+|\(\)|\[\])")
FUNCTION_PATTERN = re.compile(r"([A-Za-z_]\w*)\s*\(")
VALUE_PATTERN = re.compile(r"([A-Za-z_]\w*)\s*(?:=|;|\[)")
STATIC_ASSERT_PATTERN = re.compile(r"^static_assert\s*\(")


def _skip_macro_prefix(statement: str, macros: tuple[str, ...]) -> str:
    changed = True
    while changed:
        changed = False
        for macro in macros:
            if statement.startswith(f"{macro} ") or statement.startswith(
                f"{macro}("
            ) and statement.endswith(")"):
                statement = statement[len(macro) :].lstrip()
                changed = True
    return statement


def _strip_template_prefix(statement: str) -> str:
    if not statement.startswith("template"):
        return _strip_decltype_auto_prefix(statement)
    cursor = statement.index("<")
    depth = 0
    while cursor < len(statement):
        if statement[cursor] == "<":
            depth += 1
        elif statement[cursor] == ">":
            depth -= 1
            if depth == 0:
                return _strip_decltype_auto_prefix(statement[cursor + 1 :].lstrip())
        cursor += 1
    raise SurfaceError(f"unterminated template parameter list: {statement!r}")


def _strip_decltype_auto_prefix(statement: str) -> str:
    # `decltype(auto) name(...)` declares a function with a deduced return
    # type; the decltype token is part of the return type, not the name.
    if statement.startswith("decltype(auto)"):
        return statement[len("decltype(auto)") :].lstrip()
    return statement


def extract_declaration(
    statement: str, macros: tuple[str, ...]
) -> tuple[str | None, str | None]:
    """Extract (name, kind) from one normalized namespace-scope statement.

    Returns (None, None) for recognized statements that declare no named
    symbol (static assertions, using directives, namespace aliases).
    """

    statement = _skip_macro_prefix(statement, macros)
    statement = _strip_template_prefix(statement)
    # Leading attribute specifiers ([[noreturn]], [[deprecated("...")]], …)
    # decorate the following declaration and are not part of its grammar.
    while statement.startswith("[["):
        closing = statement.find("]]")
        if closing < 0:
            break
        statement = statement[closing + 2 :].lstrip()
    if STATIC_ASSERT_PATTERN.match(statement):
        return None, None
    if NAMESPACE_ALIAS_PATTERN.match(statement):
        return None, None
    if USING_DIRECTIVE_PATTERN.match(statement):
        return None, None
    match = ALIAS_PATTERN.match(statement)
    if match:
        return match.group(1), "alias"
    match = CLASS_PATTERN.match(statement)
    if match:
        kind = CLASS_PATTERN.match(statement).group(0).split()[0]  # type: ignore[union-attr]
        return match.group(1), {"class": "class", "struct": "struct", "union": "union"}[kind]
    match = ENUM_PATTERN.match(statement)
    if match:
        return match.group(1), "enum"
    if statement.startswith("typedef"):
        match = TYPEDEF_PATTERN.match(statement)
        if match:
            return match.group(1), "alias"
        raise SurfaceError(f"unrecognized typedef: {statement!r}")
    brace_open = statement.find("{")
    paren_open = statement.find("(")
    equals_open = statement.find("=")
    operator_keyword = re.search(r"\boperator\b", statement[: paren_open + 1])
    if operator_keyword:
        operator = OPERATOR_PATTERN.search(statement, operator_keyword.start(), paren_open)
        if not operator:
            spelled_token = re.search(
                r"\boperator\s+([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s*\(?$",
                statement[: paren_open + 1] if paren_open != -1 else statement,
            )
            if spelled_token:
                return f"operator {spelled_token.group(1)}", "function"
            raise SurfaceError(f"unrecognized operator declaration: {statement!r}")
        spelled = operator.group(1)
        if spelled.startswith("("):
            spelled = "()"
        elif spelled.startswith("["):
            spelled = "[]"
        name = OPERATOR_TOKENS.get(spelled)
        if name is None:
            if re.fullmatch(r"[A-Za-z_]\w*", spelled):
                name = f"operator {spelled}"
            else:
                raise SurfaceError(
                    f"unrecognized operator declaration: {statement!r}"
                )
        return name, "function"
    # A function-type template argument (std::function<void(int)> name;)
    # puts the first '(' inside the template list; such a statement is a
    # value declaration, not a call. Find the first '(' outside template
    # brackets — operator forms above already returned before this point.
    call_paren = paren_open
    if call_paren != -1:
        template_depth = 0
        for char in statement[:call_paren]:
            if char == "<":
                template_depth += 1
            elif char == ">":
                template_depth -= 1
        if template_depth > 0:
            call_paren = -1
    if call_paren != -1 and (equals_open == -1 or paren_open < equals_open) and (
        brace_open == -1 or paren_open < brace_open
    ):
        operator_keyword = re.search(r"\boperator\b", statement[: paren_open + 1])
        if operator_keyword:
            operator = OPERATOR_PATTERN.search(
                statement, operator_keyword.start(), paren_open
            )
            if not operator:
                spelled_token = re.search(
                    r"\boperator\s+([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)\s*\(?$",
                    statement[: paren_open + 1] if paren_open != -1 else statement,
                )
                if spelled_token:
                    return f"operator {spelled_token.group(1)}", "function"
                raise SurfaceError(
                    f"unrecognized operator declaration: {statement!r}"
                )
            spelled = operator.group(1)
            if spelled.startswith("("):
                spelled = "()"
            elif spelled.startswith("["):
                spelled = "[]"
            name = OPERATOR_TOKENS.get(spelled)
            if name is None:
                if re.fullmatch(r"[A-Za-z_]\w*", spelled):
                    name = f"operator {spelled}"
                else:
                    raise SurfaceError(
                        f"unrecognized operator declaration: {statement!r}"
                    )
            return name, "function"
        head = statement[:paren_open]
        match = re.search(
            r"((?:[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*::)?)(~?)([A-Za-z_]\w*)\s*[*&\s]*$",
            head,
        )
        if match and match.group(3) not in {
            "if",
            "while",
            "for",
            "switch",
            "return",
            "sizeof",
            "alignof",
            "decltype",
            "throw",
        }:
            if not _head_is_type_like(head[: match.start()]):
                raise SurfaceError(
                    f"unrecognized call-like statement: {statement!r}"
                )
            if match.group(1):
                # Out-of-line member/namespace-qualified definition: the
                # symbol rides its class or namespace declaration, so it is
                # recognized but not listed separately.
                return None, None
            return f"{match.group(2)}{match.group(3)}", "function"
        raise SurfaceError(f"unrecognized call-like statement: {statement!r}")
    separator = min(
        (position for position in (equals_open, statement.find(";"), statement.find("[")) if position != -1),
        default=-1,
    )
    if separator != -1:
        head = statement[:separator]
        if brace_open != -1 and brace_open < separator and (
            equals_open == -1 or brace_open < equals_open
        ):
            # Brace-initialization without '=': name precedes the opening brace.
            head = statement[:brace_open]
        match = re.search(r"([A-Za-z_]\w*)\s*$", head)
        if match and _head_is_type_like(head[: match.start()]):
            return match.group(1), "value"
    raise SurfaceError(f"unrecognized namespace-scope statement: {statement!r}")


def _namespace_is_internal(namespace: str, segments: tuple[str, ...]) -> bool:
    return any(segment in namespace.split("::") for segment in segments)


def _namespace_symbol(
    namespace_stack: list[str],
    name: str,
    kind: str,
    installed: str,
    line: int,
    policy: Policy,
) -> Symbol:
    namespace = "::".join(namespace_stack)
    root = namespace.split("::")[0] if namespace else ""
    if root not in policy.namespace_roots:
        raise SurfaceError(
            f"namespace {namespace!r} is outside the curated namespace roots "
            f"{list(policy.namespace_roots)!r} in {installed}:{line} "
            f"(declaration {name})"
        )
    return Symbol(f"{namespace}::{name}", kind, installed, "internal", line)


@dataclass(frozen=True, slots=True)
class ScannedHeader:
    symbols: tuple[Symbol, ...]
    includes: tuple[str, ...]


def scan_header(
    path: Path,
    installed: str,
    policy: Policy,
) -> ScannedHeader:
    raw = path.read_text(encoding="utf-8")
    includes = tuple(
        re.findall(r'#\s*include\s+(<[^>]+>|"[^"]+")', raw)
    )
    text = strip_comments_and_literals(raw)
    symbols: list[Symbol] = []
    namespace_stack: list[str] = []
    namespace_depth: list[int] = []
    depth = 0
    buffer: list[str] = []
    buffer_line = 0
    skip_body = False
    for lineno, raw_line in enumerate(text.split("\n"), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        opens = line.count("{")
        closes = line.count("}")
        if skip_body:
            depth += opens - closes
            if depth <= namespace_depth[-1] + 1:
                skip_body = False
            continue
        pending_namespace = None
        if line.startswith("namespace"):
            match = NAMESPACE_OPEN_PATTERN.match(line)
            if match:
                pending_namespace = match.group(1)
            elif line == "namespace" and namespace_stack:
                pending_namespace = ""
            elif NAMESPACE_ALIAS_PATTERN.match(line):
                pass
            elif not line.endswith(";") and line not in {"namespace", "}"}:
                raise SurfaceError(
                    f"unrecognized namespace statement in {installed}:"
                    f"{lineno}: {line!r}"
                )
        if pending_namespace is not None:
            if not pending_namespace:
                raise SurfaceError(
                    f"anonymous namespace in installed header {installed}:"
                    f"{lineno} — TU-local declarations cannot be classified"
                )
            namespace_stack.append(pending_namespace)
            namespace_depth.append(depth)
            depth += 1
            continue
        if line.startswith("}") and depth and depth == (
            namespace_depth[-1] + 1 if namespace_depth else 0
        ):
            if namespace_stack:
                namespace_stack.pop()
                namespace_depth.pop()
            depth -= 1
            rest = line[1:].strip()
            if rest.startswith(";"):
                rest = rest[1:].strip()
            if rest:
                line = rest
                opens = line.count("{")
                closes = line.count("}")
            else:
                continue
        namespace_scope = depth == (
            namespace_depth[-1] + 1 if namespace_depth else 0
        )
        if namespace_scope:
            buffer.append(line)
            if not buffer_line:
                buffer_line = lineno
            depth += opens - closes
            statement = " ".join(buffer).strip()
            if statement.endswith(";") and depth == (
                namespace_depth[-1] + 1 if namespace_depth else 0
            ):
                normalized = re.sub(r"\s+", " ", statement)
                try:
                    name, kind = extract_declaration(
                        normalized, policy.declaration_macros
                    )
                except SurfaceError as error:
                    raise SurfaceError(
                        f"{installed}:{buffer_line}: {error}"
                    ) from error
                if name is not None and kind is not None:
                    symbols.append(
                        _namespace_symbol(
                            namespace_stack,
                            name,
                            kind,
                            installed,
                            buffer_line,
                            policy,
                        )
                    )
                buffer = []
                buffer_line = 0
            elif (
                statement.endswith("}")
                and not statement.endswith(";")
                and depth == (namespace_depth[-1] + 1 if namespace_depth else 0)
            ):
                # Complete inline definition on one or more lines with the
                # body opened and closed inside the statement.
                normalized = re.sub(r"\s+", " ", statement.split("{")[0].strip())
                try:
                    name, kind = extract_declaration(
                        normalized, policy.declaration_macros
                    )
                except SurfaceError as error:
                    raise SurfaceError(
                        f"{installed}:{buffer_line}: {error}"
                    ) from error
                if name is not None and kind is not None:
                    symbols.append(
                        _namespace_symbol(
                            namespace_stack,
                            name,
                            kind,
                            installed,
                            buffer_line,
                            policy,
                        )
                    )
                buffer = []
                buffer_line = 0
            elif opens and depth > (
                namespace_depth[-1] + 1 if namespace_depth else 0
            ):
                statement = " ".join(buffer).strip()
                if statement.endswith("{"):
                    statement = statement[:-1].strip()
                normalized = re.sub(r"\s+", " ", statement)
                try:
                    name, kind = extract_declaration(
                        normalized, policy.declaration_macros
                    )
                except SurfaceError as error:
                    raise SurfaceError(
                        f"{installed}:{buffer_line}: {error}"
                    ) from error
                if name is not None and kind is not None:
                    symbols.append(
                        _namespace_symbol(
                            namespace_stack,
                            name,
                            kind,
                            installed,
                            buffer_line,
                            policy,
                        )
                    )
                buffer = []
                buffer_line = 0
                if line.rstrip().endswith("}"):
                    depth += closes - opens
                    continue
                skip_body = True
            elif depth < (namespace_depth[-1] + 1 if namespace_depth else 0):
                raise SurfaceError(
                    f"statement crossed a namespace boundary in "
                    f"{installed}:{buffer_line}: {line!r}"
                )
        else:
            depth += opens - closes
    if depth != 0:
        raise SurfaceError(f"unbalanced braces in installed header {installed}")
    if buffer:
        raise SurfaceError(
            f"unterminated statement at end of {installed}: {' '.join(buffer)!r}"
        )
    if namespace_stack:
        raise SurfaceError(f"unclosed namespace in installed header {installed}")
    return ScannedHeader(tuple(symbols), includes)


# --- classification ---------------------------------------------------------


def _rule_for(policy: Policy, installed: str) -> HeaderRule:
    matches = [
        rule
        for rule in policy.rules
        if installed == rule.path_prefix
        or installed.startswith(rule.path_prefix)
        or f"{installed}/".startswith(rule.path_prefix)
    ]
    if not matches:
        raise SurfaceError(
            f"unclassified installed header (missing-classification): {installed}"
        )
    longest = max(len(rule.path_prefix) for rule in matches)
    selected = [rule for rule in matches if len(rule.path_prefix) == longest]
    if len({(rule.tier, rule.classification) for rule in selected}) != 1:
        raise SurfaceError(
            f"ambiguous classification rules for {installed}: "
            f"{[(rule.path_prefix, rule.tier, rule.classification) for rule in selected]!r}"
        )
    return selected[0]


def generate_manifest(
    policy: Policy | None = None,
    root: Path = ROOT,
) -> Json:
    selected = policy or load_policy()
    project_path = root / selected.project_file
    inventory = install_set(
        project_path,
        selected.install_roots,
        selected.header_namespace,
        root,
    )
    if not inventory:
        raise SurfaceError("the C++ install set is empty")
    detail_prefix = f"{selected.header_namespace}/detail/"
    for installed, _path in inventory:
        if installed.startswith(detail_prefix):
            raise SurfaceError(
                f"internal header installed (AVUI-API-003 violation): {installed}"
            )
    headers: list[Json] = []
    symbols: list[Json] = []
    used_overrides: set[str] = set()
    seen_names: dict[tuple[str, str], bool] = {}
    tier_counts = {tier: 0 for tier in sorted(TIERS)}
    classification_counts = {
        classification: 0 for classification in sorted(CLASSIFICATIONS)
    }
    for installed, path in inventory:
        rule = _rule_for(selected, installed)
        tier_counts[rule.tier] += 1
        scanned = scan_header(path, installed, selected)
        for include in scanned.includes:
            resolved = _resolve_include(include, path, selected, root)
            if resolved is None:
                continue
            if resolved not in {source for _installed, source in inventory}:
                raise SurfaceError(
                    f"installed header {installed} reaches non-installed header "
                    f"{include} (AVUI-API-003 reachability violation)"
                )
        header_symbols: list[str] = []
        for symbol in scanned.symbols:
            namespace_internal = _namespace_is_internal(
                symbol.name.rsplit("::", 1)[0]
                if "::" in symbol.name
                else symbol.name,
                selected.internal_namespace_segments,
            )
            if namespace_internal:
                classification = "internal"
            elif symbol.name in selected.symbol_overrides:
                classification = selected.symbol_overrides[symbol.name]
                used_overrides.add(symbol.name)
            else:
                classification = rule.classification
            if symbol.name not in header_symbols:
                header_symbols.append(symbol.name)
            # Overloads legitimately share one qualified name across headers;
            # symbol identity is (name, header), and repeated declarations
            # within one header deduplicate to a single manifest entry. The
            # classification counts cover exactly the manifest body.
            key = (symbol.name, symbol.header)
            if key not in seen_names:
                seen_names[key] = True
                classification_counts[classification] += 1
                symbols.append(
                    {
                        "apiStability": classification,
                        "header": symbol.header,
                        "kind": symbol.kind,
                        "name": symbol.name,
                    }
                )
        headers.append(
            {
                "apiStability": rule.classification,
                "path": installed,
                "symbols": sorted(header_symbols),
                "tier": rule.tier,
            }
        )
    unused_overrides = set(selected.symbol_overrides) - used_overrides
    if unused_overrides:
        raise SurfaceError(
            f"unused symbol overrides in policy: {sorted(unused_overrides)!r}"
        )
    version = _project_version(project_path)
    headers.sort(key=lambda header: header["path"])
    symbols.sort(key=lambda symbol: (symbol["name"], symbol["header"]))
    document: Json = {
        "$schema": MANIFEST_SCHEMA,
        "generated_by": GENERATOR,
        "headers": headers,
        "summary": {
            "apiStability": classification_counts,
            "headers": len(headers),
            "symbols": len(symbols),
            "tier": tier_counts,
        },
        "symbols": symbols,
        "version": version,
    }
    issues = validate_manifest(document)
    if issues:
        raise SurfaceError("generated C++ API manifest is invalid: " + "; ".join(issues))
    return document


def _resolve_include(
    include: str,
    from_path: Path,
    policy: Policy,
    root: Path,
) -> Path | None:
    """Resolve one include directive to an installed-header source path.

    Returns None for system includes and relative includes outside the
    policy's install roots; returns a path outside the inventory for quoted
    or ``avui/`` includes that reach a non-installed header (the caller
    rejects those).
    """

    target = include[1:-1]
    if include.startswith("<"):
        if not target.startswith(f"{policy.header_namespace}/"):
            return None
        resolved: Path | None = None
        for include_root in policy.install_roots:
            candidate = root / include_root / target
            if candidate.is_file():
                if resolved is not None and resolved != candidate:
                    raise SurfaceError(
                        f"header {target} resolves under multiple install roots"
                    )
                resolved = candidate
        if resolved is None:
            raise SurfaceError(
                f"installed header {from_path.name} includes {include}, which "
                "resolves to no header under the install roots"
            )
        return resolved
    candidate = (from_path.parent / target).resolve()
    for include_root in policy.install_roots:
        root_path = (root / include_root).resolve()
        if candidate.is_relative_to(root_path):
            return candidate
    return None


def _project_version(project_path: Path) -> str:
    try:
        text = project_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise SurfaceError(
            f"cannot read C++ project file {project_path}: {error}"
        ) from error
    match = re.search(r"^project\(avui-cpp\s+VERSION\s+(\d+\.\d+\.\d+)", text, re.MULTILINE)
    if match is None:
        raise SurfaceError(
            f"{project_path} has no project(avui-cpp VERSION x.y.z) declaration"
        )
    return match.group(1)


def validate_manifest(document: object) -> list[str]:
    if not isinstance(document, dict):
        return ["manifest root must be an object"]
    issues: list[str] = []
    if document.get("$schema") != MANIFEST_SCHEMA:
        issues.append("manifest schema is unsupported")
    if not isinstance(document.get("version"), str) or not document["version"]:
        issues.append("manifest version must be text")
    headers = document.get("headers")
    symbols = document.get("symbols")
    if not isinstance(headers, list) or not headers:
        issues.append("headers must be a non-empty array")
        headers = []
    if not isinstance(symbols, list):
        issues.append("symbols must be an array")
        symbols = []
    counts = {
        classification: 0 for classification in sorted(CLASSIFICATIONS)
    }
    keys: list[tuple[str, str]] = []
    names: list[str] = []
    for index, symbol in enumerate(symbols):
        if not isinstance(symbol, dict):
            issues.append(f"symbols[{index}] must be an object")
            continue
        if symbol.get("apiStability") not in CLASSIFICATIONS:
            issues.append(f"symbols[{index}] has invalid classification")
        else:
            counts[symbol["apiStability"]] += 1
        if symbol.get("kind") not in KINDS:
            issues.append(f"symbols[{index}] has invalid kind")
        name = symbol.get("name")
        if not isinstance(name, str) or not name:
            issues.append(f"symbols[{index}].name must be text")
        else:
            names.append(name)
        if not isinstance(symbol.get("header"), str) or not symbol["header"]:
            issues.append(f"symbols[{index}].header must be text")
        elif isinstance(name, str):
            keys.append((name, symbol["header"]))
    if names != sorted(names):
        issues.append("symbols must be sorted by name")
    if len(keys) != len(set(keys)):
        issues.append("symbols contains duplicate (name, header) pairs")
    header_paths = [
        path
        for header in headers
        if isinstance(header, dict)
        for path in [header.get("path")]
        if isinstance(path, str)
    ]
    if header_paths != sorted(header_paths):
        issues.append("headers must be sorted by path")
    summary = document.get("summary")
    if not isinstance(summary, dict):
        issues.append("summary must be an object")
    else:
        expected = {
            "apiStability": counts,
            "headers": len(headers),
            "symbols": len(symbols),
        }
        for key, value in expected.items():
            if summary.get(key) != value:
                issues.append(f"summary.{key} does not match the manifest body")
    return issues


def encoded(document: Json) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _load_json(path: Path) -> Json:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SurfaceError(f"cannot read C++ API manifest {path}: {error}") from error
    if not isinstance(value, dict):
        raise SurfaceError(f"C++ API manifest {path} root must be an object")
    return value


def main(argv: tuple[str, ...] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "--check", action="store_true", help="fail when the checked manifest drifts"
    )
    output.add_argument(
        "--stdout", action="store_true", help="write the generated manifest to stdout"
    )
    parser.add_argument("--policy", type=Path, default=POLICY_PATH)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--output",
        type=Path,
        default=OUTPUT_PATH,
        help="manifest path for the default write mode",
    )
    args = parser.parse_args(argv)
    try:
        policy = load_policy(args.policy)
        document = generate_manifest(policy, args.root)
        artifact = encoded(document)
        if args.stdout:
            print(artifact, end="")
            return 0
        if args.check:
            if (
                not args.output.is_file()
                or args.output.read_text(encoding="utf-8") != artifact
            ):
                print(
                    f"stale generated C++ API surface: {args.output}",
                    file=sys.stderr,
                )
                return 1
            return 0
        args.output.write_text(artifact, encoding="utf-8", newline="\n")
        return 0
    except SurfaceError as error:
        print(f"invalid C++ API surface: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

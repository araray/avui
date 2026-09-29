"""Safe, bounded YAML 1.2/JSON source front end (Table 8.8 stages 1-2)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

import yaml  # type: ignore[import-untyped]
from yaml.nodes import (  # type: ignore[import-untyped]
    MappingNode,
    Node,
    ScalarNode,
    SequenceNode,
)
from yaml.tokens import TagToken  # type: ignore[import-untyped]

APP_SCHEMA: Final = "avui.app/v1"

_SYNTAX = "AVC-SYNTAX"
_SCHEMA_MISSING = "AVC-SCHEMA-MISSING"
_SCHEMA_UNKNOWN = "AVC-SCHEMA-UNKNOWN"
_SOURCE_LIMIT = "AVC-SOURCE-LIMIT"
_IO_READ = "AVC-IO-READ"

_NULL_TAG = "tag:yaml.org,2002:null"
_BOOL_TAG = "tag:yaml.org,2002:bool"
_INT_TAG = "tag:yaml.org,2002:int"
_FLOAT_TAG = "tag:yaml.org,2002:float"
_STR_TAG = "tag:yaml.org,2002:str"
_SEQ_TAG = "tag:yaml.org,2002:seq"
_MAP_TAG = "tag:yaml.org,2002:map"
_STANDARD_TAGS = {
    _NULL_TAG,
    _BOOL_TAG,
    _INT_TAG,
    _FLOAT_TAG,
    _STR_TAG,
    _SEQ_TAG,
    _MAP_TAG,
}


class _Yaml12Loader(yaml.SafeLoader):  # type: ignore[misc]
    """SafeLoader syntax with YAML 1.2 core scalar resolution."""


_Yaml12Loader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern)
        for tag, pattern in resolvers
        if tag not in {_NULL_TAG, _BOOL_TAG, _INT_TAG, _FLOAT_TAG}
    ]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Yaml12Loader.add_implicit_resolver(
    _NULL_TAG, re.compile(r"^(?:~|null|Null|NULL)?$"), ["~", "n", "N", ""]
)
_Yaml12Loader.add_implicit_resolver(
    _BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)
_Yaml12Loader.add_implicit_resolver(
    _INT_TAG,
    re.compile(r"^[-+]?(?:0[oO][0-7_]+|0[xX][0-9a-fA-F_]+|[0-9_]+)$"),
    list("-+0123456789"),
)
_Yaml12Loader.add_implicit_resolver(
    _FLOAT_TAG,
    re.compile(
        r"^[-+]?(?:(?:[0-9][0-9_]*)?\.[0-9_]+(?:[eE][-+]?[0-9]+)?|"
        r"[0-9][0-9_]*(?:\.[0-9_]*)?[eE][-+]?[0-9]+|"
        r"\.(?:inf|Inf|INF|nan|NaN|NAN))$"
    ),
    list("-+0123456789."),
)


class Severity(StrEnum):
    """Stable diagnostic severities shared with AVUI/C++."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class SourceLocation:
    file: str = ""
    line: int = 1
    column: int = 1

    def to_json(self) -> dict[str, str | int]:
        return {"file": self.file, "line": self.line, "column": self.column}


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    severity: Severity
    message: str
    location: SourceLocation
    object_path: str = ""
    suggestion: str | None = None
    import_chain: tuple[SourceLocation, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "location": self.location.to_json(),
            "object_path": self.object_path,
            "suggestion": self.suggestion,
            "import_chain": [site.to_json() for site in self.import_chain],
        }


@dataclass(frozen=True, slots=True)
class SourceLimits:
    max_bytes: int = 16 * 1024 * 1024
    max_nodes: int = 100_000
    max_depth: int = 32


@dataclass(slots=True)
class SourceDocument:
    value: Any
    provenance: dict[str, SourceLocation] = field(default_factory=dict)
    import_chains: dict[str, tuple[SourceLocation, ...]] = field(
        default_factory=dict
    )
    append_sequences: set[str] = field(default_factory=set)
    secret_paths: set[str] = field(default_factory=set)
    source_bytes: int = 0
    node_count: int = 0

    def location_for(self, object_path: str) -> SourceLocation:
        path = object_path
        while True:
            if path in self.provenance:
                return self.provenance[path]
            if not path:
                return SourceLocation()
            path = path.rsplit("/", 1)[0]

    def import_chain_for(self, object_path: str) -> tuple[SourceLocation, ...]:
        path = object_path
        while True:
            if path in self.import_chains:
                return self.import_chains[path]
            if not path:
                return ()
            path = path.rsplit("/", 1)[0]


@dataclass(slots=True)
class SourceResult:
    document: SourceDocument | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)
    environment_error: bool = False
    source_fingerprint: int = 0

    @property
    def has_errors(self) -> bool:
        return any(item.severity is Severity.ERROR for item in self.diagnostics)

    @property
    def ok(self) -> bool:
        return self.document is not None and not self.has_errors


def pointer_escape(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def child_path(parent: str, key: str) -> str:
    return f"{parent}/{pointer_escape(key)}"


def index_path(parent: str, index: int) -> str:
    return f"{parent}/{index}"


def _location(source_name: str, node: Node | None) -> SourceLocation:
    if node is None:
        return SourceLocation(source_name, 1, 1)
    start_mark = getattr(node, "start_mark", None)
    if start_mark is None:
        # Synthetic nodes (an empty/blank document's synthesized scalar)
        # carry no marks; the document position is the only honest answer.
        return SourceLocation(source_name, 1, 1)
    return SourceLocation(
        source_name, start_mark.line + 1, start_mark.column + 1
    )


def _forced_string_positions(text: str) -> set[tuple[int, int]]:
    positions: set[tuple[int, int]] = set()
    for token in yaml.scan(text, Loader=_Yaml12Loader):
        if not isinstance(token, TagToken):
            continue
        handle, suffix = token.value
        if (handle, suffix) in {("!!", "str"), (None, "!")}:
            positions.add((token.start_mark.line, token.start_mark.column))
    return positions


class _Converter:
    def __init__(
        self,
        source_name: str,
        limits: SourceLimits,
        forced_strings: set[tuple[int, int]],
    ) -> None:
        self.source_name = source_name
        self.limits = limits
        self.forced_strings = forced_strings
        self.document = SourceDocument(None)
        self.diagnostics: list[Diagnostic] = []
        self.node_count = 0
        self.node_limit_hit = False
        self.active_nodes: set[int] = set()

    def error(
        self,
        code: str,
        message: str,
        node: Node | None,
        path: str,
        suggestion: str | None = None,
    ) -> None:
        self.diagnostics.append(
            Diagnostic(
                code,
                Severity.ERROR,
                message,
                _location(self.source_name, node),
                path,
                suggestion,
            )
        )

    def scalar(self, node: ScalarNode, path: str) -> Any:
        raw = node.value
        start_mark = getattr(node, "start_mark", None)
        forced = node.style is not None or (
            start_mark is not None
            and (start_mark.line, start_mark.column) in self.forced_strings
        )
        if forced:
            return raw
        lower = raw.lower()
        is_null = lower == "null" or raw == "~"
        if node.tag == _NULL_TAG and not is_null and raw:
            self.error(
                _SYNTAX,
                "explicit !!null scalar is not a YAML 1.2 core null",
                node,
                path,
            )
            return None
        if is_null or (node.tag == _NULL_TAG and not raw):
            return None
        if node.tag == _BOOL_TAG and lower not in {"true", "false"}:
            self.error(
                _SYNTAX,
                "explicit !!bool scalar must be true or false under the YAML 1.2 core schema",
                node,
                path,
            )
            return None
        if lower == "true":
            return True
        if lower == "false":
            return False
        if lower in {".inf", "+.inf", "-.inf", ".nan"}:
            self.error(
                _SYNTAX,
                "non-finite YAML numbers are not representable in the AVUI configuration data model",
                node,
                path,
            )
            return None

        compact = raw.replace("_", "")
        if re.fullmatch(r"[-+]?(?:0[xX][0-9a-fA-F]+|0[oO][0-7]+|[0-9]+)", compact):
            sign = -1 if compact.startswith("-") else 1
            unsigned = compact[1:] if compact[:1] in "+-" else compact
            base = 16 if unsigned.lower().startswith("0x") else 8 if unsigned.lower().startswith("0o") else 10
            digits = unsigned[2:] if base != 10 else unsigned
            integer = sign * int(digits, base)
            if integer < -(2**63) or integer > 2**64 - 1:
                self.error(_SYNTAX, "integer is outside the 64-bit range", node, path)
                return None
            return float(integer) if node.tag == _FLOAT_TAG else integer
        if any(marker in compact for marker in ".eE"):
            try:
                number = float(compact)
            except ValueError:
                number = math.nan
            if math.isfinite(number):
                return number
        if node.tag in {_INT_TAG, _FLOAT_TAG}:
            self.error(
                _SYNTAX,
                "explicit numeric tag does not contain a valid YAML 1.2 core number",
                node,
                path,
            )
            return None
        return raw

    def convert(self, node: Node, path: str, depth: int) -> Any:
        if self.node_limit_hit:
            return None
        self.node_count += 1
        self.document.provenance[path] = _location(self.source_name, node)
        if self.node_count > self.limits.max_nodes:
            self.node_limit_hit = True
            self.error(
                _SOURCE_LIMIT,
                f"source exceeds the configured node-count ceiling of {self.limits.max_nodes}",
                node,
                path,
            )
            return None
        if depth > self.limits.max_depth:
            self.error(
                _SOURCE_LIMIT,
                f"source exceeds the configured nesting-depth ceiling of {self.limits.max_depth}",
                node,
                path,
            )
            return None
        if id(node) in self.active_nodes:
            self.error(_SYNTAX, "recursive YAML aliases are not allowed", node, path)
            return None

        if node.tag == "!append":
            if not isinstance(node, SequenceNode):
                self.error(
                    _SYNTAX,
                    "the registered !append tag is valid only on sequences",
                    node,
                    path,
                )
            else:
                self.document.append_sequences.add(path)
        elif node.tag not in _STANDARD_TAGS:
            self.error(
                _SYNTAX,
                f"custom YAML tag '{node.tag}' is not registered; the 1.0 tag set contains only !append",
                node,
                path,
            )

        self.active_nodes.add(id(node))
        try:
            if isinstance(node, ScalarNode):
                return self.scalar(node, path)
            if isinstance(node, SequenceNode):
                return [
                    self.convert(item, index_path(path, index), depth + 1)
                    for index, item in enumerate(node.value)
                    if not self.node_limit_hit
                ]
            if isinstance(node, MappingNode):
                result: dict[str, Any] = {}
                for key_node, value_node in node.value:
                    if self.node_limit_hit:
                        break
                    if not isinstance(key_node, ScalarNode):
                        self.error(
                            _SYNTAX,
                            "mapping keys must be scalar strings",
                            key_node,
                            path,
                        )
                        continue
                    key = key_node.value
                    item_path = child_path(path, key)
                    if key in result:
                        self.error(
                            _SYNTAX,
                            f"duplicate mapping key '{key}'",
                            key_node,
                            item_path,
                        )
                        continue
                    result[key] = self.convert(value_node, item_path, depth + 1)
                return result
            self.error(_SYNTAX, "undefined YAML node", node, path)
            return None
        finally:
            self.active_nodes.remove(id(node))


def _check_schema(result: SourceResult) -> None:
    document = result.document
    if document is None:
        return
    if not isinstance(document.value, dict) or "schema" not in document.value:
        suggestion = (
            "add schema: avui.app/v1"
            if isinstance(document.value, dict)
            else "use a mapping with schema: avui.app/v1"
        )
        result.diagnostics.append(
            Diagnostic(
                _SCHEMA_MISSING,
                Severity.ERROR,
                "required key 'schema' is missing; AVUI does not infer document versions",
                document.location_for(""),
                "",
                suggestion,
            )
        )
        return
    if document.value["schema"] != APP_SCHEMA:
        result.diagnostics.append(
            Diagnostic(
                _SCHEMA_UNKNOWN,
                Severity.ERROR,
                "schema must equal the exact identifier 'avui.app/v1'",
                document.location_for("/schema"),
                "/schema",
                "replace with avui.app/v1",
            )
        )


def _source_fingerprint(raw: bytes) -> int:
    value = 14695981039346656037
    for byte in raw:
        value ^= byte
        value = value * 1099511628211 & ((1 << 64) - 1)
    return value


def parse_data_source(
    text: str,
    source_name: str = "<memory>",
    limits: SourceLimits = SourceLimits(),
) -> SourceResult:
    """Parse one bounded YAML 1.2/JSON document without schema assumptions."""

    raw = text.encode("utf-8")
    byte_count = len(raw)
    fingerprint = _source_fingerprint(raw)
    if byte_count > limits.max_bytes:
        return SourceResult(
            diagnostics=[
                Diagnostic(
                    _SOURCE_LIMIT,
                    Severity.ERROR,
                    f"source exceeds the configured byte ceiling of {limits.max_bytes}",
                    SourceLocation(source_name, 1, 1),
                )
            ],
            source_fingerprint=fingerprint,
        )
    try:
        forced_strings = _forced_string_positions(text)
        roots = list(yaml.compose_all(text, Loader=_Yaml12Loader))
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = (
            SourceLocation(source_name, mark.line + 1, mark.column + 1)
            if mark is not None
            else SourceLocation(source_name, 1, 1)
        )
        message = getattr(error, "problem", None) or str(error)
        return SourceResult(
            diagnostics=[Diagnostic(_SYNTAX, Severity.ERROR, message, location)],
            source_fingerprint=fingerprint,
        )
    if len(roots) > 1:
        return SourceResult(
            diagnostics=[
                Diagnostic(
                    _SYNTAX,
                    Severity.ERROR,
                    "an AVUI source must contain exactly one YAML/JSON document",
                    _location(source_name, roots[1]),
                )
            ],
            source_fingerprint=fingerprint,
        )
    root = roots[0] if roots else ScalarNode(_NULL_TAG, "")
    converter = _Converter(source_name, limits, forced_strings)
    converter.document.value = converter.convert(root, "", 0)
    converter.document.source_bytes = byte_count
    converter.document.node_count = converter.node_count
    return SourceResult(
        converter.document,
        converter.diagnostics,
        source_fingerprint=fingerprint,
    )


def parse_app_source(
    text: str,
    source_name: str = "<memory>",
    limits: SourceLimits = SourceLimits(),
) -> SourceResult:
    """Parse one bounded application source and require its exact schema."""

    result = parse_data_source(text, source_name, limits)
    _check_schema(result)
    return result


def load_data_source(
    path: str | Path, limits: SourceLimits = SourceLimits()
) -> SourceResult:
    """Read and parse one schema-neutral bounded YAML 1.2/JSON source."""

    source_path = Path(path)
    try:
        raw = source_path.read_bytes()
    except OSError:
        return SourceResult(
            diagnostics=[
                Diagnostic(
                    _IO_READ,
                    Severity.ERROR,
                    "cannot open source for reading",
                    SourceLocation(str(source_path), 1, 1),
                )
            ],
            environment_error=True,
        )
    if len(raw) > limits.max_bytes:
        return SourceResult(
            diagnostics=[
                Diagnostic(
                    _SOURCE_LIMIT,
                    Severity.ERROR,
                    f"source exceeds the configured byte ceiling of {limits.max_bytes}",
                    SourceLocation(str(source_path), 1, 1),
                )
            ],
            source_fingerprint=_source_fingerprint(raw),
        )
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return SourceResult(
            diagnostics=[
                Diagnostic(
                    _SYNTAX,
                    Severity.ERROR,
                    "source is not valid UTF-8",
                    SourceLocation(str(source_path), 1, 1),
                )
            ],
            source_fingerprint=_source_fingerprint(raw),
        )
    result = parse_data_source(text, str(source_path), limits)
    result.source_fingerprint = _source_fingerprint(raw)
    return result


def load_app_source(
    path: str | Path, limits: SourceLimits = SourceLimits()
) -> SourceResult:
    """Read and parse an application source; I/O/UTF-8 map to CLI exit 2/1."""

    result = load_data_source(path, limits)
    if result.environment_error and result.diagnostics:
        result.diagnostics[0] = replace(
            result.diagnostics[0],
            message="cannot open configuration source for reading",
        )
    elif (
        result.document is None
        and result.diagnostics
        and result.diagnostics[0].message == "source is not valid UTF-8"
    ):
        result.diagnostics[0] = replace(
            result.diagnostics[0],
            message="configuration source is not valid UTF-8",
        )
    _check_schema(result)
    return result

"""Bounded local composition and interpolation (Table 8.8 stages 3-4)."""

from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from .source import (
    Diagnostic,
    Severity,
    SourceDocument,
    SourceLimits,
    SourceLocation,
    SourceResult,
    child_path,
    index_path,
    load_app_source,
    pointer_escape,
)

_IMPORT_SHAPE = "AVC-IMPORT-SHAPE"
_IMPORT_PATH = "AVC-IMPORT-PATH"
_IMPORT_NETWORK = "AVC-IMPORT-NETWORK"
_IMPORT_PACKAGE = "AVC-IMPORT-PACKAGE"
_IMPORT_CYCLE = "AVC-IMPORT-CYCLE"
_IMPORT_LIMIT = "AVC-IMPORT-LIMIT"
_IMPORT_ALIAS = "AVC-IMPORT-ALIAS"
_MERGE_TYPE = "AVC-IMPORT-TYPE"
_INTERPOLATION_SYNTAX = "AVC-INTERPOLATION-SYNTAX"
_INTERPOLATION_SOURCE = "AVC-INTERPOLATION-SOURCE"
_INTERPOLATION_UNRESOLVED = "AVC-INTERPOLATION-UNRESOLVED"
_INTERPOLATION_CYCLE = "AVC-INTERPOLATION-CYCLE"
_INTERPOLATION_FILE = "AVC-INTERPOLATION-FILE"
_INTERPOLATION_PATH = "AVC-INTERPOLATION-PATH"


@dataclass(slots=True)
class CompositionOptions:
    source_limits: SourceLimits = SourceLimits()
    max_import_depth: int = 32
    max_expanded_nodes: int = 100_000
    max_expanded_bytes: int = 16 * 1024 * 1024
    max_interpolation_file_bytes: int = 64 * 1024
    arguments: dict[str, Any] = field(default_factory=dict)
    environment: Callable[[str], str | None] | None = None
    file_roots: list[Path] = field(default_factory=list)


def _path_belongs_to(path: str, root: str) -> bool:
    return not root or path == root or path.startswith(f"{root}/")


def _erase_metadata(document: SourceDocument, root: str) -> None:
    document.provenance = {
        path: value
        for path, value in document.provenance.items()
        if not _path_belongs_to(path, root)
    }
    document.import_chains = {
        path: value
        for path, value in document.import_chains.items()
        if not _path_belongs_to(path, root)
    }
    document.append_sequences = {
        path for path in document.append_sequences if not _path_belongs_to(path, root)
    }
    document.secret_paths = {
        path for path in document.secret_paths if not _path_belongs_to(path, root)
    }


def _copy_metadata(
    source: SourceDocument,
    source_root: str,
    destination: SourceDocument,
    destination_root: str,
) -> None:
    def remap(path: str) -> str:
        return f"{destination_root}{path[len(source_root) :]}"

    for path, location in source.provenance.items():
        if _path_belongs_to(path, source_root):
            destination.provenance[remap(path)] = location
    for path, chain in source.import_chains.items():
        if _path_belongs_to(path, source_root):
            destination.import_chains[remap(path)] = chain
    for path in source.append_sequences:
        if _path_belongs_to(path, source_root):
            destination.append_sequences.add(remap(path))
    for path in source.secret_paths:
        if _path_belongs_to(path, source_root):
            destination.secret_paths.add(remap(path))


def _stamp_metadata(
    document: SourceDocument,
    value: Any,
    path: str,
    location: SourceLocation,
    import_chain: tuple[SourceLocation, ...],
) -> None:
    document.provenance[path] = location
    document.import_chains[path] = import_chain
    if isinstance(value, dict):
        for key, child in value.items():
            _stamp_metadata(
                document, child, child_path(path, key), location, import_chain
            )
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _stamp_metadata(
                document, child, index_path(path, index), location, import_chain
            )


def _diagnostic(
    document: SourceDocument,
    code: str,
    message: str,
    path: str,
    suggestion: str | None = None,
) -> Diagnostic:
    return Diagnostic(
        code,
        Severity.ERROR,
        message,
        document.location_for(path),
        path,
        suggestion,
        document.import_chain_for(path),
    )


def _shape(value: Any) -> str:
    if isinstance(value, dict):
        return "mapping"
    if isinstance(value, list):
        return "sequence"
    return "scalar"


def _location_text(location: SourceLocation) -> str:
    return f"{location.file}:{location.line}:{location.column}"


def _merge_value(
    base: SourceDocument,
    base_value: Any,
    overlay: SourceDocument,
    overlay_value: Any,
    path: str,
    diagnostics: list[Diagnostic],
) -> Any:
    base_shape = _shape(base_value)
    overlay_shape = _shape(overlay_value)
    if base_shape != overlay_shape:
        old_location = base.location_for(path)
        new_location = overlay.location_for(path)
        verb = (
            "merge"
            if {base_shape, overlay_shape} == {"mapping", "sequence"}
            else "replace"
        )
        if verb == "merge":
            message = (
                f"cannot merge {overlay_shape} from {_location_text(new_location)} "
                f"over {base_shape} from {_location_text(old_location)}"
            )
        else:
            message = (
                f"cannot replace {base_shape} from {_location_text(old_location)} "
                f"with {overlay_shape} from {_location_text(new_location)}"
            )
        diagnostics.append(_diagnostic(overlay, _MERGE_TYPE, message, path))
        return base_value

    if isinstance(overlay_value, dict):
        base.provenance[path] = overlay.location_for(path)
        base.import_chains[path] = overlay.import_chain_for(path)
        assert isinstance(base_value, dict)
        for key, child in overlay_value.items():
            item_path = child_path(path, key)
            if key not in base_value:
                base_value[key] = deepcopy(child)
                _copy_metadata(overlay, item_path, base, item_path)
            else:
                base_value[key] = _merge_value(
                    base,
                    base_value[key],
                    overlay,
                    child,
                    item_path,
                    diagnostics,
                )
        return base_value

    if isinstance(overlay_value, list) and path in overlay.append_sequences:
        assert isinstance(base_value, list)
        offset = len(base_value)
        for index, child in enumerate(overlay_value):
            base_value.append(deepcopy(child))
            _copy_metadata(
                overlay,
                index_path(path, index),
                base,
                index_path(path, offset + index),
            )
        base.provenance[path] = overlay.location_for(path)
        base.import_chains[path] = overlay.import_chain_for(path)
        base.append_sequences.add(path)
        return base_value

    _erase_metadata(base, path)
    _copy_metadata(overlay, path, base, path)
    return deepcopy(overlay_value)


def _merge_document(
    base: SourceDocument,
    overlay: SourceDocument,
    diagnostics: list[Diagnostic],
) -> None:
    base.value = _merge_value(base, base.value, overlay, overlay.value, "", diagnostics)


def _remove_root_key(document: SourceDocument, key: str) -> None:
    if isinstance(document.value, dict):
        document.value.pop(key, None)
        _erase_metadata(document, child_path("", key))


def _collect_widget_ids(value: Any, output: set[str]) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and isinstance(value.get("type"), str):
            output.add(value["id"])
        for child in value.values():
            _collect_widget_ids(child, output)
    elif isinstance(value, list):
        for child in value:
            _collect_widget_ids(child, output)


def _namespaced_reference(value: str, alias: str, local_names: set[str]) -> str:
    matches = [
        name for name in local_names if value == name or value.startswith(f"{name}.")
    ]
    return f"{alias}/{value}" if matches else value


def _rewrite_references(value: Any, alias: str, registries: dict[str, set[str]]) -> Any:
    if isinstance(value, str) and ":" in value:
        prefix, body = value.split(":", 1)
        if prefix in registries:
            return f"{prefix}:{_namespaced_reference(body, alias, registries[prefix])}"
        return value
    if isinstance(value, dict):
        return {
            key: _rewrite_references(child, alias, registries)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_rewrite_references(child, alias, registries) for child in value]
    return value


def _namespace_widget_ids(value: Any, alias: str) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and isinstance(value.get("type"), str):
            value["id"] = f"{alias}/{value['id']}"
        for child in value.values():
            _namespace_widget_ids(child, alias)
    elif isinstance(value, list):
        for child in value:
            _namespace_widget_ids(child, alias)


def _mapping_names(document: SourceDocument, section: str) -> set[str]:
    value = document.value.get(section) if isinstance(document.value, dict) else None
    return set(value) if isinstance(value, dict) else set()


def _namespace_contribution(source: SourceDocument, alias: str) -> SourceDocument:
    widget_names: set[str] = set()
    views = source.value.get("views") if isinstance(source.value, dict) else None
    _collect_widget_ids(views, widget_names)
    themes = source.value.get("themes", []) if isinstance(source.value, dict) else []
    theme_names = {
        theme["name"]
        for theme in themes
        if isinstance(theme, dict) and isinstance(theme.get("name"), str)
    }
    registries = {
        "provider": _mapping_names(source, "providers"),
        "model": _mapping_names(source, "models"),
        "transform": _mapping_names(source, "transforms"),
        "command": _mapping_names(source, "commands"),
        "widget": widget_names,
        "theme": theme_names,
    }
    output = SourceDocument(
        {},
        provenance={"": source.location_for("")},
        import_chains={"": source.import_chain_for("")},
        source_bytes=source.source_bytes,
        node_count=source.node_count,
    )
    named_sections = {"providers", "models", "transforms", "commands", "views"}
    if not isinstance(source.value, dict):
        return output
    for section, value in source.value.items():
        section_path = child_path("", section)
        if section in named_sections and isinstance(value, dict):
            output.value[section] = {}
            output.provenance[section_path] = source.location_for(section_path)
            output.import_chains[section_path] = source.import_chain_for(section_path)
            for name, declaration in value.items():
                old_path = child_path(section_path, name)
                new_path = child_path(section_path, f"{alias}/{name}")
                output.value[section][f"{alias}/{name}"] = deepcopy(declaration)
                _copy_metadata(source, old_path, output, new_path)
        else:
            output.value[section] = deepcopy(value)
            _copy_metadata(source, section_path, output, section_path)

    if "views" in output.value:
        _namespace_widget_ids(output.value["views"], alias)
    for binding in output.value.get("bindings", []):
        if isinstance(binding, dict) and isinstance(binding.get("id"), str):
            binding["id"] = f"{alias}/{binding['id']}"
    for theme in output.value.get("themes", []):
        if isinstance(theme, dict) and isinstance(theme.get("name"), str):
            theme["name"] = f"{alias}/{theme['name']}"
    output.value = _rewrite_references(output.value, alias, registries)
    return output


def _resolved(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _within(path: Path, roots: list[Path]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


class _Composer:
    def __init__(self, root: Path, options: CompositionOptions) -> None:
        self.root = _resolved(root)
        self.options = options
        self.roots = (
            [_resolved(path) for path in options.file_roots]
            if options.file_roots
            else [self.root.parent]
        )
        self.stack: list[Path] = []
        self.diagnostics: list[Diagnostic] = []
        self.total_bytes = 0
        self.total_nodes = 0
        self.aggregate_limit_reached = False
        self.environment_error = False

    def run(self) -> SourceResult:
        document = self.expand(self.root, (), 0)
        result = SourceResult(document, self.diagnostics, self.environment_error)
        if document is not None:
            interpolated = interpolate_app(document, self.root, self.options)
            result.document = interpolated.document
            result.diagnostics.extend(interpolated.diagnostics)
            result.environment_error |= interpolated.environment_error
        return result

    def _resolve_package(self, declaration: dict[str, Any]) -> tuple[Path, SourceDocument]:
        from ._packages import resolve

        return resolve(self.root.parent, declaration, self.options.source_limits)

    def expand(
        self,
        path: Path,
        chain: tuple[SourceLocation, ...],
        depth: int,
        package: SourceDocument | None = None,
    ) -> SourceDocument | None:
        if depth > self.options.max_import_depth:
            self.diagnostics.append(
                Diagnostic(
                    _IMPORT_LIMIT,
                    Severity.ERROR,
                    "import graph exceeds the configured depth ceiling of "
                    f"{self.options.max_import_depth}",
                    chain[-1] if chain else SourceLocation(str(path), 1, 1),
                    import_chain=chain,
                )
            )
            return None
        canonical = _resolved(path)
        if canonical in self.stack:
            start = self.stack.index(canonical)
            cycle = " -> ".join(str(item) for item in [*self.stack[start:], canonical])
            self.diagnostics.append(
                Diagnostic(
                    _IMPORT_CYCLE,
                    Severity.ERROR,
                    f"import cycle: {cycle}",
                    chain[-1] if chain else SourceLocation(str(canonical), 1, 1),
                    import_chain=chain,
                )
            )
            return None

        self.stack.append(canonical)
        loaded = (
            SourceResult(package)
            if package is not None
            else load_app_source(canonical, self.options.source_limits)
        )
        self.environment_error |= loaded.environment_error
        self.diagnostics.extend(
            replace(diagnostic, import_chain=chain) for diagnostic in loaded.diagnostics
        )
        if loaded.document is None:
            self.stack.pop()
            return None
        local = loaded.document
        local.import_chains = {path: chain for path in local.provenance}
        self.total_bytes += local.source_bytes
        self.total_nodes += local.node_count
        if (
            self.total_bytes > self.options.max_expanded_bytes
            or self.total_nodes > self.options.max_expanded_nodes
        ):
            self.diagnostics.append(
                _diagnostic(
                    local,
                    _IMPORT_LIMIT,
                    "expanded import graph exceeds the configured total ceiling "
                    f"(bytes {self.total_bytes}/{self.options.max_expanded_bytes}, "
                    f"nodes {self.total_nodes}/{self.options.max_expanded_nodes})",
                    "",
                )
            )
            self.aggregate_limit_reached = True
            self.stack.pop()
            return None

        accumulated = SourceDocument(
            {},
            provenance={"": local.location_for("")},
            import_chains={"": chain},
        )
        imports = local.value.get("imports") if isinstance(local.value, dict) else None
        if imports is not None:
            if not isinstance(imports, list):
                self.diagnostics.append(
                    _diagnostic(
                        local, _IMPORT_SHAPE, "imports must be a sequence", "/imports"
                    )
                )
            else:
                for index, declaration in enumerate(imports):
                    import_path = index_path("/imports", index)
                    if not isinstance(declaration, dict) or not isinstance(
                        declaration.get("from"), str
                    ):
                        self.diagnostics.append(
                            _diagnostic(
                                local,
                                _IMPORT_SHAPE,
                                "each import must be a mapping with string key 'from'",
                                import_path,
                            )
                        )
                        continue
                    source = declaration["from"]
                    alias = declaration.get("as")
                    if alias is not None and (
                        not isinstance(alias, str)
                        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", alias) is None
                    ):
                        self.diagnostics.append(
                            _diagnostic(
                                local,
                                _IMPORT_ALIAS,
                                "import alias must start with a letter and contain only letters, digits, '-' or '_'",
                                child_path(import_path, "as"),
                            )
                        )
                        continue
                    prepared: SourceDocument | None = None
                    if source.startswith("pkg:"):
                        try:
                            imported_path, prepared = self._resolve_package(declaration)
                        except (ValueError, TypeError, RuntimeError, OSError) as error:
                            self.diagnostics.append(_diagnostic(
                                local, _IMPORT_PACKAGE, f"{source[:384]}: {error}",
                                child_path(import_path, "from"),
                            ))
                            continue
                    elif package is not None:
                        self.diagnostics.append(_diagnostic(
                            local, _IMPORT_PACKAGE, "package dependencies must be locked pkg: imports",
                            child_path(import_path, "from"),
                        ))
                        continue
                    else:
                        if "://" in source:
                            self.diagnostics.append(
                                _diagnostic(
                                    local,
                                    _IMPORT_NETWORK,
                                    "network imports are disabled in the core offline loader",
                                    child_path(import_path, "from"),
                                )
                            )
                            continue
                        relative = source[5:] if source.startswith("file:") else source
                        requested = Path(relative)
                        if not relative:
                            self.diagnostics.append(
                                _diagnostic(
                                    local,
                                    _IMPORT_PATH,
                                    "file import path must not be empty",
                                    child_path(import_path, "from"),
                                )
                            )
                            continue
                        if requested.is_absolute():
                            self.diagnostics.append(
                                _diagnostic(
                                    local,
                                    _IMPORT_PATH,
                                    "file import paths must be relative",
                                    child_path(import_path, "from"),
                                )
                            )
                            continue
                        imported_path = _resolved(canonical.parent / requested)
                    if not _within(imported_path, self.roots):
                        self.diagnostics.append(
                            _diagnostic(
                                local,
                                _IMPORT_PATH,
                                "file import escapes the configured roots",
                                child_path(import_path, "from"),
                            )
                        )
                        continue
                    child_chain = (*chain, local.location_for(import_path))
                    child = self.expand(imported_path, child_chain, depth + 1, prepared)
                    if child is None:
                        if self.aggregate_limit_reached:
                            break
                        continue
                    for key in ("schema", "application", "imports"):
                        _remove_root_key(child, key)
                    contribution = (
                        _namespace_contribution(child, alias)
                        if isinstance(alias, str)
                        else child
                    )
                    _merge_document(accumulated, contribution, self.diagnostics)

        _remove_root_key(local, "imports")
        _merge_document(accumulated, local, self.diagnostics)
        accumulated.source_bytes = self.total_bytes
        accumulated.node_count = self.total_nodes
        self.stack.pop()
        return accumulated


@dataclass(frozen=True, slots=True)
class _Substitution:
    begin: int
    end: int
    source: str
    payload: str
    default_value: str | None
    original: str


@dataclass(frozen=True, slots=True)
class _ResolvedValue:
    value: Any
    secret_paths: tuple[str, ...] = ()


class _Interpolator:
    def __init__(
        self, document: SourceDocument, root_path: Path, options: CompositionOptions
    ) -> None:
        self.document = document
        self.root_path = _resolved(root_path)
        self.options = options
        self.roots = (
            [_resolved(path) for path in options.file_roots]
            if options.file_roots
            else [self.root_path.parent]
        )
        self.states: dict[str, int] = {}
        self.stack: list[str] = []
        self.diagnostics: list[Diagnostic] = []
        self.environment_error = False

    def run(self) -> SourceResult:
        self.resolve_at("")
        return SourceResult(self.document, self.diagnostics, self.environment_error)

    def node_at(self, path: str) -> Any:
        value = self.document.value
        if not path:
            return value
        try:
            for raw in path.removeprefix("/").split("/"):
                segment = raw.replace("~1", "/").replace("~0", "~")
                value = (
                    value[int(segment)] if isinstance(value, list) else value[segment]
                )
        except (KeyError, IndexError, TypeError, ValueError):
            return _MISSING
        return value

    def set_node(self, path: str, value: Any) -> None:
        if not path:
            self.document.value = value
            return
        parent_path, _, raw = path.rpartition("/")
        parent = self.node_at(parent_path)
        segment = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(parent, list):
            parent[int(segment)] = value
        else:
            parent[segment] = value

    def cfg_pointer(self, path: str) -> str | None:
        if not path:
            return None
        if path.startswith("/"):
            return path
        parts = path.split(".")
        return (
            "".join(f"/{pointer_escape(part)}" for part in parts)
            if all(parts)
            else None
        )

    def substitutions(self, text: str, path: str) -> tuple[list[_Substitution], bool]:
        output: list[_Substitution] = []
        syntax_ok = True
        cursor = 0
        while True:
            begin = text.find("${", cursor)
            if begin < 0:
                break
            close = text.find("}", begin + 2)
            if close < 0:
                self.error(
                    _INTERPOLATION_SYNTAX,
                    "unterminated interpolation expression",
                    path,
                )
                return output, False
            body = text[begin + 2 : close]
            if ":" not in body:
                self.error(
                    _INTERPOLATION_SYNTAX,
                    "interpolation must use ${source:value}",
                    path,
                )
                syntax_ok = False
                cursor = close + 1
                continue
            source, payload = body.split(":", 1)
            if not source or not payload:
                self.error(
                    _INTERPOLATION_SYNTAX,
                    "interpolation must use ${source:value}",
                    path,
                )
                syntax_ok = False
                cursor = close + 1
                continue
            default_value = None
            if source in {"env", "arg"} and ":-" in payload:
                payload, default_value = payload.split(":-", 1)
            output.append(
                _Substitution(
                    begin,
                    close + 1,
                    source,
                    payload,
                    default_value,
                    text[begin : close + 1],
                )
            )
            cursor = close + 1
        return output, syntax_ok

    def read_file(self, relative: str, object_path: str) -> str | None:
        origin = self.document.location_for(object_path)
        base = self.root_path.parent
        if origin.file and not origin.file.startswith("<"):
            base = Path(origin.file).parent
        requested = Path(relative)
        if requested.is_absolute():
            self.error(
                _INTERPOLATION_PATH, "${file:} paths must be relative", object_path
            )
            return None
        resolved = _resolved(base / requested)
        if not _within(resolved, self.roots):
            self.error(
                _INTERPOLATION_PATH,
                "${file:} path escapes the configured roots",
                object_path,
            )
            return None
        try:
            raw = resolved.read_bytes()
        except OSError:
            self.environment_error = True
            self.error(
                _INTERPOLATION_FILE,
                f"cannot open ${{file:}} interpolation source '{resolved}'",
                object_path,
            )
            return None
        if len(raw) > self.options.max_interpolation_file_bytes:
            self.error(
                _INTERPOLATION_FILE,
                "${file:} source exceeds the configured byte ceiling of "
                f"{self.options.max_interpolation_file_bytes}",
                object_path,
            )
            return None
        try:
            return raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            self.error(
                _INTERPOLATION_FILE,
                "${file:} interpolation source is not valid UTF-8",
                object_path,
            )
            return None

    def resolve_expression(
        self, expression: _Substitution, object_path: str
    ) -> _ResolvedValue | None:
        if expression.source == "env":
            value = (
                self.options.environment(expression.payload)
                if self.options.environment is not None
                else os.environ.get(expression.payload)
            )
            if value is not None:
                return _ResolvedValue(value)
            if expression.default_value is not None:
                return _ResolvedValue(expression.default_value)
            self.error(
                _INTERPOLATION_UNRESOLVED,
                f"environment variable '{expression.payload}' is unset and has no default",
                object_path,
            )
            return None
        if expression.source == "arg":
            if expression.payload in self.options.arguments:
                return _ResolvedValue(
                    deepcopy(self.options.arguments[expression.payload])
                )
            if expression.default_value is not None:
                return _ResolvedValue(expression.default_value)
            self.error(
                _INTERPOLATION_UNRESOLVED,
                f"argument '{expression.payload}' was not supplied and has no default",
                object_path,
            )
            return None
        if expression.source == "file":
            value = self.read_file(expression.payload, object_path)
            return _ResolvedValue(value) if value is not None else None
        if expression.source == "cfg":
            target = self.cfg_pointer(expression.payload)
            if target is None or self.node_at(target) is _MISSING:
                self.error(
                    _INTERPOLATION_UNRESOLVED,
                    f"configuration path '{expression.payload}' does not exist",
                    object_path,
                )
                return None
            if not self.resolve_at(target):
                return None
            value = deepcopy(self.node_at(target))
            secret_paths = tuple(
                path[len(target) :]
                for path in self.document.secret_paths
                if _path_belongs_to(path, target)
            )
            return _ResolvedValue(value, secret_paths)
        if expression.source == "secret":
            provider, separator, path = expression.payload.partition("/")
            if not separator or not provider or not path:
                self.error(
                    _INTERPOLATION_SYNTAX,
                    "secret references must use ${secret:provider/path}",
                    object_path,
                )
                return None
            return _ResolvedValue(expression.original, ("",))
        self.error(
            _INTERPOLATION_SOURCE,
            f"unknown interpolation source '{expression.source}'; expected env, file, arg, cfg, or secret",
            object_path,
        )
        return None

    def resolve_string(self, path: str, text: str) -> bool:
        expressions, syntax_ok = self.substitutions(text, path)
        if not syntax_ok or not expressions:
            return syntax_ok
        if (
            len(expressions) == 1
            and expressions[0].begin == 0
            and expressions[0].end == len(text)
        ):
            origin = self.document.location_for(path)
            chain = self.document.import_chain_for(path)
            resolved = self.resolve_expression(expressions[0], path)
            if resolved is None:
                return False
            _erase_metadata(self.document, path)
            self.set_node(path, resolved.value)
            _stamp_metadata(self.document, resolved.value, path, origin, chain)
            for relative in resolved.secret_paths:
                self.document.secret_paths.add(f"{path}{relative}")
            return True

        parts: list[str] = []
        cursor = 0
        for expression in expressions:
            parts.append(text[cursor : expression.begin])
            resolved = self.resolve_expression(expression, path)
            if resolved is None:
                return False
            parts.append(
                resolved.value
                if isinstance(resolved.value, str)
                else json.dumps(
                    resolved.value, ensure_ascii=False, separators=(",", ":")
                )
            )
            if resolved.secret_paths:
                self.document.secret_paths.add(path)
            cursor = expression.end
        parts.append(text[cursor:])
        self.set_node(path, "".join(parts))
        return True

    def resolve_at(self, path: str) -> bool:
        state = self.states.get(path, 0)
        if state == 2:
            return True
        if state == 1:
            start = self.stack.index(path)
            cycle = " -> ".join(item or "/" for item in [*self.stack[start:], path])
            self.error(
                _INTERPOLATION_CYCLE,
                f"configuration interpolation cycle: {cycle}",
                path,
            )
            return False
        value = self.node_at(path)
        if value is _MISSING:
            return False
        self.states[path] = 1
        self.stack.append(path)
        ok = True
        if isinstance(value, dict):
            for key in sorted(value):
                ok = self.resolve_at(child_path(path, key)) and ok
        elif isinstance(value, list):
            for index in range(len(value)):
                ok = self.resolve_at(index_path(path, index)) and ok
        elif isinstance(value, str):
            ok = self.resolve_string(path, value) and ok
        self.stack.pop()
        self.states[path] = 2
        return ok

    def error(self, code: str, message: str, path: str) -> None:
        self.diagnostics.append(_diagnostic(self.document, code, message, path))


_MISSING = object()


def load_composed_app(
    root_path: str | Path, options: CompositionOptions | None = None
) -> SourceResult:
    """Expand local imports, merge, namespace, and interpolate one app."""

    return _Composer(Path(root_path), options or CompositionOptions()).run()


def interpolate_app(
    document: SourceDocument,
    root_path: str | Path,
    options: CompositionOptions | None = None,
) -> SourceResult:
    """Interpolate one already-expanded in-memory document."""

    return _Interpolator(
        document, Path(root_path), options or CompositionOptions()
    ).run()

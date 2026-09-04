"""Total registered transforms for native Python data/widget consumers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
import math
import time
from typing import Any
import weakref

from avui.errors import ArgumentError, ValidationError

from .models import (
    JsonPointerSegment,
    ModelError,
    ModelPathSegment,
    split_model_path,
)

MAX_TRANSFORM_NAME = 256
MAX_TRANSFORM_PATH = 512
MAX_TRANSFORM_PATH_SEGMENTS = 128
_MIN_JSON_INTEGER = -(2**63)
_MAX_JSON_INTEGER = 2**64 - 1
_MAX_TRANSFORM_JSON_DEPTH = 64
_MAX_TRANSFORM_JSON_NODES = 100_000


class TransformError(ValidationError):
    """Invalid registry mutation; transform execution errors remain values."""


def _json_copy(value: Any, path: str = "$") -> Any:
    nodes = [0]
    active: set[int] = set()

    def copy_exact(selected: Any, selected_path: str, depth: int) -> Any:
        nodes[0] += 1
        if (
            nodes[0] > _MAX_TRANSFORM_JSON_NODES
            or depth > _MAX_TRANSFORM_JSON_DEPTH
        ):
            raise TransformError("JSON value exceeds structural bounds")
        if selected is None or type(selected) is bool:
            return selected
        if type(selected) is int:
            if not _MIN_JSON_INTEGER <= selected <= _MAX_JSON_INTEGER:
                raise TransformError(
                    f"JSON integer outside the int64/uint64 domain at {selected_path}"
                )
            return selected
        if type(selected) is float:
            if not math.isfinite(selected):
                raise TransformError(
                    f"non-finite JSON number at {selected_path}"
                )
            return selected
        if type(selected) is str:
            try:
                selected.encode("utf-8")
            except UnicodeEncodeError as error:
                raise TransformError(
                    f"invalid UTF-8 JSON string at {selected_path}"
                ) from error
            return selected
        if type(selected) is list:
            identity = id(selected)
            if identity in active:
                raise TransformError(f"cyclic JSON array at {selected_path}")
            active.add(identity)
            try:
                return [
                    copy_exact(item, f"{selected_path}[{index}]", depth + 1)
                    for index, item in enumerate(selected)
                ]
            finally:
                active.remove(identity)
        if type(selected) is dict:
            identity = id(selected)
            if identity in active:
                raise TransformError(f"cyclic JSON object at {selected_path}")
            active.add(identity)
            try:
                output: dict[str, Any] = {}
                for key, item in selected.items():
                    if type(key) is not str:
                        raise TransformError(
                            f"non-string JSON object key at {selected_path}"
                        )
                    try:
                        key.encode("utf-8")
                    except UnicodeEncodeError as error:
                        raise TransformError(
                            f"invalid UTF-8 JSON object key at {selected_path}"
                        ) from error
                    output[key] = copy_exact(
                        item, f"{selected_path}.{key}", depth + 1
                    )
                return output
            finally:
                active.remove(identity)
        raise TransformError(
            f"unsupported JSON value {type(selected).__name__!r} at {selected_path}"
        )

    return copy_exact(value, path, 0)


@dataclass(frozen=True, slots=True)
class TransformResult:
    ok: bool = False
    value: Any = None
    error: str = ""

    @classmethod
    def success(cls, value: Any) -> TransformResult:
        return cls(True, deepcopy(value), "")

    @classmethod
    def failure(cls, error: str) -> TransformResult:
        if not isinstance(error, str) or not error:
            raise ArgumentError(
                "transform failure requires a non-empty diagnostic",
                parameter="error",
                source="avui.data.TransformResult.failure",
            )
        return cls(False, None, error)


TransformFn = Callable[[Any, Mapping[str, Any]], TransformResult]


class TransformPlacement(str, Enum):
    """Trusted execution placement for a registered transform."""

    INLINE = "inline"
    MANAGED_WORKER = "managed-worker"


@dataclass(frozen=True, slots=True)
class _Entry:
    function: TransformFn
    description: str
    placement: TransformPlacement


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "bool"
    if type(value) is int:
        return "int"
    if type(value) is float:
        return "float"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _is_number(value: Any) -> bool:
    return type(value) in {int, float} and math.isfinite(float(value))


def _need_number(value: Any, function: str) -> TransformResult:
    return TransformResult.failure(
        f"transform.type: {function} expects a number, got {_json_type(value)}"
    )


def _round_away(value: float) -> float:
    return float(math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5))


def _fixed(value: float, precision: int) -> str:
    bounded = min(max(precision, 0), 9)
    scale = 10.0**bounded
    rounded = _round_away(value * scale) / scale
    return f"{rounded:.{bounded}f}"


def _arg_int(args: Mapping[str, Any], key: str, fallback: int) -> int:
    value = args.get(key)
    return (
        int(value)
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        else fallback
    )


def _arg_number(args: Mapping[str, Any], key: str) -> tuple[float, bool]:
    value = args.get(key)
    return (
        (float(value), True)
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        else (0.0, False)
    )


def _arg_string(args: Mapping[str, Any], key: str) -> str:
    value = args.get(key)
    return value if isinstance(value, str) else ""


def _path_segments(path: str) -> tuple[ModelPathSegment, ...]:
    if len(path) > MAX_TRANSFORM_PATH:
        raise TransformError(f"model path exceeds {MAX_TRANSFORM_PATH} characters")
    try:
        output = split_model_path(path)
    except ModelError as error:
        raise TransformError(str(error)) from error
    if len(output) > MAX_TRANSFORM_PATH_SEGMENTS:
        raise TransformError(
            "model path exceeds the segment ceiling "
            f"({MAX_TRANSFORM_PATH_SEGMENTS})"
        )
    return output


def _path_get(value: Any, path: str) -> Any:
    current = value
    for segment in _path_segments(path):
        if isinstance(segment, JsonPointerSegment):
            if isinstance(current, Mapping):
                if segment.token not in current:
                    return None
                current = current[segment.token]
                continue
            if isinstance(current, list):
                token = segment.token
                if (
                    not token
                    or (len(token) > 1 and token.startswith("0"))
                    or not token.isascii()
                    or not token.isdigit()
                ):
                    return None
                index = int(token)
                if index >= len(current):
                    return None
                current = current[index]
                continue
            return None
        if isinstance(segment, int):
            if not isinstance(current, list) or segment >= len(current):
                return None
            current = current[segment]
        else:
            if not isinstance(current, Mapping) or segment not in current:
                return None
            current = current[segment]
    return current


class TransformRegistry:
    """Deterministic, closed-name registry whose application is total."""

    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}

    def add(
        self,
        name: str,
        function: TransformFn,
        description: str = "",
        *,
        overwrite: bool = False,
        placement: TransformPlacement = TransformPlacement.INLINE,
    ) -> None:
        if (
            not isinstance(name, str)
            or not name
            or len(name) > MAX_TRANSFORM_NAME
            or not callable(function)
        ):
            raise TransformError(
                "transform registry: bounded name and function required"
            )
        if not isinstance(description, str):
            raise ArgumentError(
                "transform description must be a string",
                parameter="description",
                source="avui.data.TransformRegistry.add",
            )
        if type(overwrite) is not bool:
            raise ArgumentError(
                "transform overwrite flag must be a boolean",
                parameter="overwrite",
                source="avui.data.TransformRegistry.add",
            )
        if not isinstance(placement, TransformPlacement):
            raise ArgumentError(
                "transform placement must be typed",
                parameter="placement",
                source="avui.data.TransformRegistry.add",
            )
        if name in self._entries and not overwrite:
            raise TransformError(f"transform registry: duplicate transform {name!r}")
        self._entries[name] = _Entry(function, description, placement)

    def lookup(self, name: str) -> TransformFn | None:
        if not isinstance(name, str):
            raise ArgumentError(
                "transform lookup name must be a string",
                parameter="name",
                source="avui.data.TransformRegistry.lookup",
            )
        entry = self._entries.get(name)
        return None if entry is None else entry.function

    def contains(self, name: str) -> bool:
        return self.lookup(name) is not None

    def placement(self, name: str) -> TransformPlacement | None:
        if not isinstance(name, str):
            raise ArgumentError(
                "transform placement name must be a string",
                parameter="name",
                source="avui.data.TransformRegistry.placement",
            )
        entry = self._entries.get(name)
        return None if entry is None else entry.placement

    def apply(
        self,
        name: str,
        value: Any,
        args: Mapping[str, Any] | None = None,
    ) -> TransformResult:
        if not isinstance(name, str):
            raise ArgumentError(
                "transform name must be a string",
                parameter="name",
                source="avui.data.TransformRegistry.apply",
            )
        function = self.lookup(name)
        if function is None:
            return TransformResult.failure(
                f"transform.unknown: no registered transform named {name!r}"
            )
        selected: Mapping[str, Any] = {} if args is None else args
        if not isinstance(selected, Mapping):
            return TransformResult.failure(
                "transform.args: transform arguments must be a string-keyed object"
            )
        try:
            input_value = _json_copy(value)
        except TransformError as error:
            return TransformResult.failure(f"transform.value: {error}")
        try:
            normalized_args: dict[str, Any] = {}
            for key in selected:
                if len(normalized_args) >= _MAX_TRANSFORM_JSON_NODES:
                    raise TransformError("JSON value exceeds structural bounds")
                if type(key) is not str:
                    return TransformResult.failure(
                        "transform.args: transform arguments must be a "
                        "string-keyed object"
                    )
                normalized_args[key] = selected[key]
            input_args = _json_copy(normalized_args)
        except TransformError as error:
            return TransformResult.failure(f"transform.args: {error}")
        except Exception as error:
            return TransformResult.failure(
                "transform.args: argument normalization raised "
                f"{type(error).__name__}: {error}"
            )
        try:
            result = function(input_value, input_args)
        except Exception as error:
            return TransformResult.failure(
                f"transform.failure: {name!r} raised {type(error).__name__}: {error}"
            )
        if not isinstance(result, TransformResult):
            return TransformResult.failure(
                f"transform.failure: {name!r} returned a non-TransformResult value"
            )
        if not result.ok:
            return (
                result
                if result.error
                else TransformResult.failure(
                    f"transform.failure: {name!r} returned no diagnostic"
                )
            )
        try:
            output = _json_copy(result.value)
        except TransformError as error:
            return TransformResult.failure(f"transform.value: {error}")
        return TransformResult.success(output)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def __len__(self) -> int:
        return len(self._entries)

    @classmethod
    def with_builtins(cls) -> TransformRegistry:
        registry = cls()

        def to_number(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            if _is_number(value):
                return TransformResult.success(value)
            if type(value) is bool:
                return TransformResult.success(1 if value else 0)
            if isinstance(value, str):
                try:
                    converted = float(value)
                except ValueError:
                    return TransformResult.failure(
                        f"transform.type: to_number cannot parse {value!r}"
                    )
                if not math.isfinite(converted):
                    return TransformResult.failure(
                        f"transform.type: to_number cannot parse {value!r}"
                    )
                return TransformResult.success(converted)
            return TransformResult.failure(
                "transform.type: to_number expects number/string/bool, got "
                + _json_type(value)
            )

        registry.add("to_number", to_number)

        def round_value(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not _is_number(value):
                return _need_number(value, "round")
            digits = min(max(_arg_int(args, "digits", 0), -308), 308)
            scale = 10.0**digits
            return TransformResult.success(_round_away(float(value) * scale) / scale)

        registry.add("round", round_value)

        def scale(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not _is_number(value):
                return _need_number(value, "scale")
            factor, has_factor = _arg_number(args, "factor")
            offset, has_offset = _arg_number(args, "offset")
            return TransformResult.success(
                float(value) * (factor if has_factor else 1.0)
                + (offset if has_offset else 0.0)
            )

        registry.add("scale", scale)

        def clamp(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not _is_number(value):
                return _need_number(value, "clamp")
            result = float(value)
            minimum, has_minimum = _arg_number(args, "min")
            maximum, has_maximum = _arg_number(args, "max")
            if has_minimum:
                result = max(result, minimum)
            if has_maximum:
                result = min(result, maximum)
            return TransformResult.success(result)

        registry.add("clamp", clamp)

        def format_fixed(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not _is_number(value):
                return _need_number(value, "format_fixed")
            return TransformResult.success(
                _fixed(float(value), _arg_int(args, "precision", 1))
            )

        registry.add("format_fixed", format_fixed)

        def percent(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not _is_number(value):
                return _need_number(value, "percent")
            total, has_total = _arg_number(args, "total")
            percentage = (
                (float(value) / total * 100.0 if total != 0 else 0.0)
                if has_total
                else float(value)
            )
            return TransformResult.success(
                _fixed(percentage, _arg_int(args, "precision", 0)) + "%"
            )

        registry.add("percent", percent)

        def format_bytes(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            if not _is_number(value):
                return _need_number(value, "format_bytes")
            units = ("B", "KiB", "MiB", "GiB", "TiB")
            converted = float(value)
            unit = 0
            while converted >= 1024.0 and unit + 1 < len(units):
                converted /= 1024.0
                unit += 1
            return TransformResult.success(
                f"{_fixed(converted, 0 if unit == 0 else 1)} {units[unit]}"
            )

        registry.add("format_bytes", format_bytes)

        def format_time(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not _is_number(value):
                return _need_number(value, "format_time")
            pattern = _arg_string(args, "format") or "%H:%M:%S"
            if len(pattern) > 128:
                return TransformResult.failure(
                    "transform.value: format_time pattern exceeds 128 characters"
                )
            try:
                output = time.strftime(pattern, time.gmtime(float(value) / 1000.0))
            except (OverflowError, OSError, ValueError) as error:
                return TransformResult.failure(
                    f"transform.value: format_time cannot convert the timestamp: {error}"
                )
            if not output:
                return TransformResult.failure(
                    "transform.value: format_time pattern produced no output"
                )
            return TransformResult.success(output)

        registry.add("format_time", format_time)

        def path(value: Any, args: Mapping[str, Any]) -> TransformResult:
            try:
                return TransformResult.success(
                    _path_get(value, _arg_string(args, "path"))
                )
            except TransformError as error:
                return TransformResult.failure(f"transform.path: {error}")

        registry.add("path", path)
        registry.add(
            "coalesce",
            lambda value, args: TransformResult.success(
                args.get("default") if value is None else value
            ),
        )

        reference = weakref.ref(registry)

        def map_values(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not isinstance(value, list):
                return TransformResult.failure(
                    "transform.type: map expects an array input"
                )
            owner = reference()
            name = _arg_string(args, "transform")
            if owner is None or not name or not owner.contains(name):
                return TransformResult.failure(
                    "transform.config: map expects args.transform naming a "
                    "registered transform"
                )
            output: list[Any] = []
            for item in value:
                result = owner.apply(name, item)
                if not result.ok:
                    return result
                output.append(result.value)
            return TransformResult.success(output)

        registry.add("map", map_values)

        def filter_values(value: Any, args: Mapping[str, Any]) -> TransformResult:
            if not isinstance(value, list):
                return TransformResult.failure(
                    "transform.type: filter expects an array input"
                )
            owner = reference()
            name = _arg_string(args, "predicate")
            if owner is None or not name or not owner.contains(name):
                return TransformResult.failure(
                    "transform.config: filter expects args.predicate naming a "
                    "registered transform"
                )
            output: list[Any] = []
            for item in value:
                result = owner.apply(name, item)
                if not result.ok:
                    return result
                keep = (
                    result.value
                    if type(result.value) is bool
                    else result.value is not None
                )
                if keep:
                    output.append(item)
            return TransformResult.success(output)

        registry.add("filter", filter_values)

        def project(value: Any, args: Mapping[str, Any]) -> TransformResult:
            columns = args.get("columns")
            if not isinstance(columns, list):
                return TransformResult.failure(
                    "transform.config: project expects args.columns (array)"
                )

            def one(row: Any) -> dict[str, Any]:
                if not isinstance(row, Mapping):
                    return {}
                return {
                    column: deepcopy(row[column])
                    for column in columns
                    if isinstance(column, str) and column in row
                }

            if isinstance(value, list):
                return TransformResult.success([one(row) for row in value])
            if isinstance(value, Mapping):
                return TransformResult.success(one(value))
            return TransformResult.failure(
                "transform.type: project expects an object or array of objects"
            )

        registry.add("project", project)
        registry.add(
            "not",
            lambda value, _args: TransformResult.success(
                not (value if type(value) is bool else value is not None)
            ),
        )
        return registry


def json_display(value: Any) -> str:
    """Render a JSON transform result without Python-specific spellings."""

    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


__all__ = [
    "MAX_TRANSFORM_NAME",
    "MAX_TRANSFORM_PATH",
    "MAX_TRANSFORM_PATH_SEGMENTS",
    "TransformError",
    "TransformFn",
    "TransformPlacement",
    "TransformRegistry",
    "TransformResult",
    "json_display",
]

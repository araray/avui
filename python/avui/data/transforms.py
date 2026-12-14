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
MAX_PRETTY_DEPTH = 8
MAX_PRETTY_BREADTH = 32
MAX_TRACEBACK_CHAIN = 16
MAX_TRACEBACK_FRAMES = 32
MAX_TRACEBACK_FRAMES_EDGE = 16
MAX_TRACEBACK_LOCALS = 10
MAX_TRACEBACK_LOCAL_BYTES = 80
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


# --- render transforms (16.4; OBS-031/032) ---------------------------
# Deterministic, monochrome, type-tagged renderers over JSON-shaped data.
# Every elision is a visible marker, never a silent truncation (DP-05),
# and both render only what the capture/ingestion path already sanitized
# (invariant 9: never widens trust).

def _display_bounded(text: str, maximum: int) -> str:
    """Clip ``text`` to at most ``maximum`` UTF-8 bytes with a visible ellipsis."""

    encoded = text.encode("utf-8")
    if len(encoded) <= maximum:
        return text
    clipped = encoded[: maximum - 3].decode("utf-8", errors="ignore")
    return clipped + "…"


def _pretty_escape(text: str) -> str:
    """Quote and escape one JSON string deterministically."""

    out: list[str] = ['"']
    for char in text:
        if char == '"':
            out.append('\\"')
        elif char == "\\":
            out.append("\\\\")
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            continue
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def _pretty_scalar(value: Any) -> str | None:
    if value is None:
        return "null"
    if type(value) is bool:
        return "bool true" if value else "bool false"
    if type(value) is int:
        return f"int {value}"
    if type(value) is float:
        return f"float {json.dumps(value, allow_nan=False)}"
    if isinstance(value, str):
        return f"string {_pretty_escape(value)}"
    return None


def _pretty_render(
    value: Any,
    depth: int,
    label: str,
    lines: list[str],
    active: set[int],
) -> None:
    scalar = _pretty_scalar(value)
    if scalar is not None:
        lines.append(label + scalar)
        return
    tag = "array" if isinstance(value, list) else "object"
    identity = id(value)
    if identity in active:
        # Repeated references collapse to a visible marker; cycles are
        # impossible in the JSON domain (16.4), this guard keeps direct
        # callers deterministic too.
        lines.append(label + "(repeat)")
        return
    if depth >= MAX_PRETTY_DEPTH:
        lines.append(label + tag + " …")
        return
    active.add(identity)
    try:
        if isinstance(value, list):
            children: list[tuple[str, Any]] = [
                (f"[{index}] ", item) for index, item in enumerate(value)
            ]
        else:
            children = [
                (f"{key}: ", item) for key, item in sorted(value.items())
            ]
        lines.append(label + f"{tag} ({len(children)})")
        child_indent = "  " * (depth + 1)
        for child_label, item in children[:MAX_PRETTY_BREADTH]:
            _pretty_render(
                item, depth + 1, child_indent + child_label, lines, active,
            )
        hidden = len(children) - MAX_PRETTY_BREADTH
        if hidden > 0:
            lines.append(child_indent + f"… +{hidden} more")
    finally:
        active.discard(identity)


_TRACEBACK_REQUIRED_STRINGS = (
    "type",
    "code",
    "category",
    "summary",
    "detail",
    "source",
    "remediation",
)
_TRACEBACK_BOOL_KEYS = ("retrySafe", "sanitized")
_TRACEBACK_OBJECT_KEYS = ("context",)
_TRACEBACK_OPTIONAL_KEYS = frozenset({"notes", "frames", "exceptions"})
_TRACEBACK_FRAME_KEYS = frozenset({"location", "function", "locals"})
_TRACEBACK_KNOWN_KEYS = (
    frozenset(_TRACEBACK_REQUIRED_STRINGS)
    | frozenset(_TRACEBACK_BOOL_KEYS)
    | frozenset(_TRACEBACK_OBJECT_KEYS)
    | _TRACEBACK_OPTIONAL_KEYS
)


def _traceback_flat_line(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ")


def _traceback_scalar_text(value: Any) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        return json.dumps(value, allow_nan=False)
    return _pretty_escape(value)


def _traceback_check_scalars(
    mapping: Any, index: int, key: str
) -> str | None:
    if not isinstance(mapping, dict):
        return (
            f"transform.type: traceback record {index} key '{key}' must "
            "be an object"
        )
    for name, item in mapping.items():
        if not isinstance(name, str):
            return (
                f"transform.type: traceback record {index} '{key}' keys "
                "must be strings"
            )
        if not (
            item is None
            or type(item) is bool
            or type(item) is int
            or type(item) is float
            or isinstance(item, str)
        ):
            return (
                f"transform.type: traceback record {index} '{key}' values "
                "must be scalars"
            )
    return None


def _traceback_check_frames(frames: Any, index: int) -> str | None:
    if not isinstance(frames, list):
        return (
            f"transform.type: traceback record {index} key 'frames' must "
            "be an array"
        )
    for frame in frames:
        if not isinstance(frame, dict):
            return (
                f"transform.type: traceback frame of record {index} must "
                "be an object"
            )
        unknown = sorted(set(frame) - _TRACEBACK_FRAME_KEYS)
        if unknown:
            return (
                f"transform.type: traceback frame of record {index} has "
                f"unknown key '{unknown[0]}'"
            )
        for key in ("location", "function"):
            if key in frame and not isinstance(frame[key], str):
                return (
                    f"transform.type: traceback frame of record {index} "
                    f"key '{key}' must be a string"
                )
        if "locals" in frame:
            failure = _traceback_check_scalars(
                frame["locals"], index, "locals"
            )
            if failure is not None:
                return failure
    return None


def _traceback_check_record(
    record: Any, index: int
) -> tuple[dict[str, Any], list[Any], str | None]:
    if not isinstance(record, dict):
        return {}, [], (
            f"transform.type: traceback record {index} must be an object"
        )
    unknown = sorted(set(record) - _TRACEBACK_KNOWN_KEYS)
    if unknown:
        return {}, [], (
            f"transform.type: traceback record {index} has unknown key "
            f"'{unknown[0]}'"
        )
    for key in _TRACEBACK_REQUIRED_STRINGS:
        if key not in record:
            return {}, [], (
                f"transform.type: traceback record {index} is missing "
                f"key '{key}'"
            )
        if not isinstance(record[key], str):
            return {}, [], (
                f"transform.type: traceback record {index} key '{key}' "
                "must be a string"
            )
    for key in _TRACEBACK_BOOL_KEYS:
        if key not in record:
            return {}, [], (
                f"transform.type: traceback record {index} is missing "
                f"key '{key}'"
            )
        if type(record[key]) is not bool:
            return {}, [], (
                f"transform.type: traceback record {index} key '{key}' "
                "must be a boolean"
            )
    if record["sanitized"] is not True:
        return {}, [], (
            f"transform.type: traceback record {index} is not marked "
            "sanitized"
        )
    failure = _traceback_check_scalars(record["context"], index, "context")
    if failure is not None:
        return {}, [], failure
    notes = record.get("notes", [])
    if not isinstance(notes, list) or not all(
        isinstance(note, str) for note in notes
    ):
        return {}, [], (
            f"transform.type: traceback record {index} key 'notes' must "
            "be an array of strings"
        )
    frames = record.get("frames", [])
    failure = _traceback_check_frames(frames, index)
    if failure is not None:
        return {}, [], failure
    nested = record.get("exceptions", [])
    if not isinstance(nested, list):
        return {}, [], (
            f"transform.type: traceback record {index} key 'exceptions' "
            "must be an array"
        )
    return record, nested, None


def _traceback_walk(
    records: list[Any],
    depth: int,
    out: list[tuple[dict[str, Any], int]],
) -> str | None:
    for record in records:
        index = len(out) + 1
        checked, nested, failure = _traceback_check_record(record, index)
        if failure is not None:
            return failure
        out.append((checked, depth))
        if len(out) > MAX_TRACEBACK_CHAIN:
            return (
                "transform.bounds: traceback chain exceeds "
                f"{MAX_TRACEBACK_CHAIN} records"
            )
        if nested:
            failure = _traceback_walk(nested, depth + 1, out)
            if failure is not None:
                return failure
    return None


def _traceback_mapping(
    mapping: dict[str, Any], depth: int, lines: list[str]
) -> None:
    pad = "  " * (depth + 1)
    keys = sorted(mapping)
    for key in keys[:MAX_TRACEBACK_LOCALS]:
        text = _display_bounded(
            _traceback_scalar_text(mapping[key]), MAX_TRACEBACK_LOCAL_BYTES
        )
        lines.append(f"{pad}{key} = {text}")
    hidden = len(keys) - MAX_TRACEBACK_LOCALS
    if hidden > 0:
        lines.append(f"{pad}… +{hidden} more")


def _traceback_frames(
    frames: list[Any], depth: int, lines: list[str]
) -> None:
    body = "  " * (depth + 1)
    total = len(frames)

    def frame_line(index: int, frame: dict[str, Any]) -> None:
        location = frame.get("location") or "-"
        function = frame.get("function") or "-"
        lines.append(f"{body}frame {index}: {location} in {function}")
        frame_locals = frame.get("locals")
        if frame_locals:
            _traceback_mapping(frame_locals, depth + 1, lines)

    if total <= MAX_TRACEBACK_FRAMES:
        for index, frame in enumerate(frames, start=1):
            frame_line(index, frame)
        return
    edge = MAX_TRACEBACK_FRAMES_EDGE
    for index, frame in enumerate(frames[:edge], start=1):
        frame_line(index, frame)
    lines.append(f"{body}… {total - 2 * edge} frames elided")
    for offset, frame in enumerate(frames[total - edge:]):
        frame_line(total - edge + offset + 1, frame)


def _traceback_result(value: Any) -> TransformResult:
    if not isinstance(value, list):
        return TransformResult.failure(
            "transform.type: traceback expects an array of exception records"
        )
    flattened: list[tuple[dict[str, Any], int]] = []
    failure = _traceback_walk(value, 0, flattened)
    if failure is not None:
        return TransformResult.failure(failure)
    count = len(flattened)
    lines: list[str] = [f"traceback ({count} exceptions)"]
    for position, (record, depth) in enumerate(flattened, start=1):
        pad = "  " * depth
        body = "  " * (depth + 1)
        lines.append(
            f"{pad}exception {position}/{count} "
            f"{record['type']} {record['code']} ({record['category']})"
        )
        lines.append(
            f"{body}summary: {_traceback_flat_line(record['summary'])}"
        )
        lines.append(
            f"{body}source: {_traceback_flat_line(record['source'])}"
        )
        detail = record["detail"]
        if detail:
            lines.append(f"{body}detail:")
            detail_lines = detail.split("\n")
            while detail_lines and not detail_lines[-1]:
                detail_lines.pop()
            for detail_line in detail_lines:
                lines.append("  " * (depth + 2) + detail_line)
        for note in record.get("notes", ()):
            lines.append(f"{body}note: {_traceback_flat_line(note)}")
        frames = record.get("frames", ())
        if frames:
            _traceback_frames(frames, depth, lines)
        context = record["context"]
        if context:
            _traceback_mapping(context, depth, lines)
        remediation = record["remediation"]
        if remediation:
            lines.append(
                f"{body}remediation: "
                f"{_traceback_flat_line(remediation)}"
            )
        nested = record.get("exceptions", ())
        if nested:
            lines.append(f"{body}group ({len(nested)} nested exceptions)")
    return TransformResult.success("\n".join(lines))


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

        # --- progress record transforms (16.2, OBS-026/028) ---
        # Each built-in formats the bounded progress record emitted by
        # ProgressBar.progress_record(); indeterminate records render the
        # absent marker, and a malformed record is a typed failure.
        def progress_fields(
            value: Any, function: str
        ) -> tuple[dict[str, Any], str | None]:
            if not isinstance(value, Mapping):
                return {}, (
                    f"transform.type: {function} expects a progress record, "
                    f"got {_json_type(value)}"
                )
            missing = [
                key
                for key in (
                    "value",
                    "minimum",
                    "maximum",
                    "indeterminate",
                    "elapsed_ms",
                    "speed",
                )
                if key not in value
            ]
            if "eta_ms" not in value:
                missing.append("eta_ms")
            if missing:
                return {}, (
                    f"transform.type: {function} expects a progress record "
                    f"with {', '.join(missing)}"
                )
            for key in ("value", "minimum", "maximum", "elapsed_ms", "speed"):
                if not _is_number(value[key]):
                    return {}, (
                        f"transform.type: {function} expects a number at "
                        f"progress record key {key!r}"
                    )
            if type(value["indeterminate"]) is not bool:
                return {}, (
                    f"transform.type: {function} expects a boolean at "
                    "progress record key 'indeterminate'"
                )
            eta = value["eta_ms"]
            if eta is not None and not _is_number(eta):
                return {}, (
                    f"transform.type: {function} expects a number or null at "
                    "progress record key 'eta_ms'"
                )
            return dict(value), None

        def progress_duration(milliseconds: Any) -> str:
            total_seconds = math.floor(max(0.0, float(milliseconds)) / 1000.0)
            seconds = int(total_seconds)
            minutes, seconds = divmod(seconds, 60)
            hours, minutes = divmod(minutes, 60)
            days, hours = divmod(hours, 24)
            if days:
                return f"{days}:{hours:02}:{minutes:02}:{seconds:02}"
            if hours:
                return f"{hours}:{minutes:02}:{seconds:02}"
            return f"{minutes}:{seconds:02}"

        def progress_compact(value: float) -> str:
            return format(value, ".12g")

        def progress_bytes_parts(value: float) -> tuple[str, str]:
            units = ("B", "KiB", "MiB", "GiB", "TiB")
            converted = float(value)
            unit = 0
            while converted >= 1024.0 and unit + 1 < len(units):
                converted /= 1024.0
                unit += 1
            return _fixed(converted, 0 if unit == 0 else 1), units[unit]

        def progress_count(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            record, error = progress_fields(value, "progress.count")
            if error:
                return TransformResult.failure(error)
            if record["indeterminate"]:
                return TransformResult.success("--")
            return TransformResult.success(
                f"{progress_compact(record['value'])} of "
                f"{progress_compact(record['maximum'])}"
            )

        registry.add("progress.count", progress_count)

        def progress_ratio(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            record, error = progress_fields(value, "progress.ratio")
            if error:
                return TransformResult.failure(error)
            if record["indeterminate"] or record["maximum"] <= record["minimum"]:
                return TransformResult.success("--")
            ratio = (record["value"] - record["minimum"]) / (
                record["maximum"] - record["minimum"]
            )
            return TransformResult.success(_fixed(ratio, 2))

        registry.add("progress.ratio", progress_ratio)

        def progress_elapsed(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            record, error = progress_fields(value, "progress.elapsed")
            if error:
                return TransformResult.failure(error)
            if record["indeterminate"]:
                return TransformResult.success("--")
            return TransformResult.success(
                progress_duration(record["elapsed_ms"])
            )

        registry.add("progress.elapsed", progress_elapsed)

        def progress_eta(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            record, error = progress_fields(value, "progress.eta")
            if error:
                return TransformResult.failure(error)
            eta = record["eta_ms"]
            if record["indeterminate"] or eta is None:
                return TransformResult.success("--")
            return TransformResult.success(progress_duration(eta))

        registry.add("progress.eta", progress_eta)

        def progress_speed(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            record, error = progress_fields(value, "progress.speed")
            if error:
                return TransformResult.failure(error)
            speed = record["speed"]
            if record["indeterminate"] or speed <= 0.0:
                return TransformResult.success("--")
            return TransformResult.success(
                _fixed(speed * 1000.0, 1) + "/s"
            )

        registry.add("progress.speed", progress_speed)

        def progress_size(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            record, error = progress_fields(value, "progress.size")
            if error:
                return TransformResult.failure(error)
            if record["indeterminate"]:
                return TransformResult.success("--")
            value_text, value_unit = progress_bytes_parts(record["value"])
            total_text, total_unit = progress_bytes_parts(record["maximum"])
            if value_unit == total_unit:
                return TransformResult.success(
                    f"{value_text}/{total_text} {value_unit}"
                )
            return TransformResult.success(
                f"{value_text} {value_unit}/{total_text} {total_unit}"
            )

        registry.add("progress.size", progress_size)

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

        # --- render transforms (16.4; OBS-031/032) ----------------------
        # `pretty`: deterministic indented type-tagged text over JSON values
        # (depth <= 8, breadth <= 32, visible "… +N more" overflow
        # markers). `traceback`: bounded traceback text over avui.crash/v1
        # exception-chain records. Both render pre-redacted data only
        # (invariant 9) and produce plain monochrome text.

        def pretty_json(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            lines: list[str] = []
            _pretty_render(value, 0, "", lines, set())
            return TransformResult.success("\n".join(lines))

        registry.add("pretty", pretty_json)

        def render_traceback(value: Any, _args: Mapping[str, Any]) -> TransformResult:
            return _traceback_result(value)

        registry.add("traceback", render_traceback)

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

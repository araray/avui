"""Immutable provider sample envelopes (Schema ``avui.sample/v1``)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
import math
import re
from typing import Any, cast
from urllib.parse import quote, unquote

from avui.errors import ArgumentError, ValidationError


class SampleError(ValidationError):
    """A sample envelope is not exact, finite Schema 7.1 data."""


class SampleQuality(str, Enum):
    GOOD = "good"
    STALE = "stale"
    DEGRADED = "degraded"
    ERROR = "error"


_PERCENT_ESCAPE = re.compile(r"%(?:[0-9A-Fa-f]{2})")


_MIN_I64 = -(2**63)
_MAX_I64 = 2**63 - 1
_MAX_U64 = 2**64 - 1


def _copy_exact_json(value: object, path: str) -> Any:
    if value is None or type(value) in {bool, int, str}:
        if type(value) is int and not _MIN_I64 <= value <= _MAX_U64:
            raise SampleError(
                f"avui.sample/v1: integer outside the JSON integer domain at {path}"
            )
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise SampleError(f"avui.sample/v1: non-finite number at {path}")
        return value
    if type(value) is list:
        return [
            _copy_exact_json(item, f"{path}[{index}]")
            for index, item in enumerate(cast(list[object], value))
        ]
    if type(value) is dict:
        result: dict[str, Any] = {}
        for key, item in cast(dict[object, object], value).items():
            if not isinstance(key, str):
                raise SampleError(
                    f"avui.sample/v1: object key at {path} must be a string"
                )
            result[key] = _copy_exact_json(item, f"{path}.{key}")
        return result
    raise SampleError(f"avui.sample/v1: unsupported {type(value).__name__} at {path}")


def _canonical_segment(segment: str) -> bool:
    offset = 0
    while offset < len(segment):
        if segment[offset] != "%":
            offset += 1
            continue
        match = _PERCENT_ESCAPE.match(segment, offset)
        if match is None:
            return False
        offset = match.end()
    try:
        decoded = unquote(segment, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return False
    return bool(decoded) and quote(decoded, safe="-._~") == segment


def valid_provider_address(address: str) -> bool:
    """Return whether *address* is a canonical provider object address."""

    if not isinstance(address, str) or not address.startswith("avui://app/"):
        return False
    path = address.removeprefix("avui://app/")
    segments = path.split("/")
    return (
        len(segments) == 3
        and _canonical_segment(segments[0])
        and segments[1] == "provider"
        and _canonical_segment(segments[2])
    )


@dataclass(frozen=True, slots=True, init=False)
class Sample:
    """A defensively copied, deterministic provider sample envelope.

    Structured values are held privately and copied on access.  One
    subscriber therefore cannot mutate the envelope observed by another.
    """

    SCHEMA = "avui.sample/v1"

    _value: Any
    timestamp_ms: int
    sequence: int
    source_id: str
    quality: SampleQuality
    _metadata: dict[str, Any]
    wall_timestamp_ms: int | None

    def __init__(
        self,
        value: Any,
        timestamp_ms: int,
        sequence: int,
        source_id: str,
        quality: SampleQuality = SampleQuality.GOOD,
        metadata: dict[str, Any] | None = None,
        wall_timestamp_ms: int | None = None,
    ) -> None:
        if type(timestamp_ms) is not int or not 0 <= timestamp_ms <= _MAX_I64:
            raise SampleError(
                "avui.sample/v1: timestamp_ms must be non-negative int64 "
                "monotonic milliseconds"
            )
        if type(sequence) is not int or not 0 <= sequence <= _MAX_U64:
            raise SampleError(
                "avui.sample/v1: sequence must be a non-negative uint64 integer"
            )
        if wall_timestamp_ms is not None and (
            type(wall_timestamp_ms) is not int or not 0 <= wall_timestamp_ms <= _MAX_I64
        ):
            raise SampleError(
                "avui.sample/v1: wall_timestamp_ms must be non-negative int64"
            )
        if not valid_provider_address(source_id):
            raise SampleError(
                f"avui.sample/v1: source_id {source_id!r} is not a "
                "canonical provider address"
            )
        if not isinstance(quality, SampleQuality):
            raise SampleError("avui.sample/v1: quality must be a SampleQuality")
        selected_metadata = {} if metadata is None else metadata
        if type(selected_metadata) is not dict:
            raise SampleError("avui.sample/v1: metadata must be an object")
        object.__setattr__(self, "_value", _copy_exact_json(value, "$.value"))
        object.__setattr__(self, "timestamp_ms", timestamp_ms)
        object.__setattr__(self, "sequence", sequence)
        object.__setattr__(self, "source_id", source_id)
        object.__setattr__(self, "quality", quality)
        object.__setattr__(
            self,
            "_metadata",
            cast(
                dict[str, Any],
                _copy_exact_json(selected_metadata, "$.metadata"),
            ),
        )
        object.__setattr__(self, "wall_timestamp_ms", wall_timestamp_ms)

    @property
    def value(self) -> Any:
        return deepcopy(self._value)

    @property
    def metadata(self) -> dict[str, Any]:
        return deepcopy(self._metadata)

    def to_json(self) -> dict[str, Any]:
        return {
            "$schema": self.SCHEMA,
            "metadata": deepcopy(self._metadata),
            "quality": self.quality.value,
            "sequence": self.sequence,
            "source_id": self.source_id,
            "timestamp_ms": self.timestamp_ms,
            "value": deepcopy(self._value),
            "wall_timestamp_ms": self.wall_timestamp_ms,
        }

    def serialize(self) -> str:
        return json.dumps(
            self.to_json(),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, document: object) -> Sample:
        if type(document) is not dict:
            raise SampleError("avui.sample/v1: sample must be an object")
        selected = cast(dict[object, object], document)
        if selected.get("$schema") != cls.SCHEMA:
            raise SampleError("avui.sample/v1: schema must be 'avui.sample/v1'")
        required = (
            "value",
            "timestamp_ms",
            "sequence",
            "source_id",
            "quality",
            "metadata",
        )
        missing = next((key for key in required if key not in selected), None)
        if missing is not None:
            raise SampleError(f"avui.sample/v1: required field {missing!r} is missing")
        quality = selected["quality"]
        try:
            parsed_quality = SampleQuality(quality)
        except (TypeError, ValueError) as error:
            raise SampleError(
                "avui.sample/v1: quality must be good|stale|degraded|error"
            ) from error
        source_id = selected["source_id"]
        if not isinstance(source_id, str):
            raise SampleError("avui.sample/v1: source_id must be a string")
        return cls(
            value=selected["value"],
            timestamp_ms=cast(int, selected["timestamp_ms"]),
            wall_timestamp_ms=cast(int | None, selected.get("wall_timestamp_ms")),
            sequence=cast(int, selected["sequence"]),
            source_id=source_id,
            quality=parsed_quality,
            metadata=cast(dict[str, Any], selected["metadata"]),
        )

    @classmethod
    def deserialize(cls, payload: str | bytes) -> Sample:
        if not isinstance(payload, (str, bytes)):
            raise ArgumentError(
                "sample payload must be text or bytes",
                parameter="payload",
                source="avui.data.Sample",
            )
        try:
            document = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SampleError(f"avui.sample/v1: invalid JSON: {error}") from error
        return cls.from_json(document)


__all__ = [
    "Sample",
    "SampleError",
    "SampleQuality",
    "valid_provider_address",
]

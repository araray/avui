"""Strict ``avui.snapshot/v1`` envelope and integrity codec.

Snapshots are JSON only.  The SHA-256 digest commits to the canonical compact
JSON serialization of every envelope member except ``integrity`` itself.
AVUI-SER-001/005.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import hashlib
import hmac
import json
import math
from types import MappingProxyType
from typing import Final, Mapping, Never, cast

from avui.errors import PersistenceError

SNAPSHOT_SCHEMA: Final = "avui.snapshot/v1"
DEFAULT_MAX_SNAPSHOT_BYTES: Final = 16 * 1024 * 1024
_MAX_JSON_DEPTH: Final = 64
_MAX_JSON_NODES: Final = 100_000
_MAX_SECTIONS: Final = 1024
_MAX_INT64: Final = 2**63 - 1
_MAX_UINT64: Final = 2**64 - 1


class SnapshotErrorCode(str, Enum):
    """Stable failure categories for snapshot decoding and validation."""

    MALFORMED_JSON = "malformed-json"
    OVERSIZE = "oversize"
    INVALID_DOCUMENT = "invalid-document"
    APP_MISMATCH = "app-mismatch"
    INTEGRITY_MISMATCH = "integrity-mismatch"


class SnapshotError(PersistenceError):
    """A snapshot was malformed, unsafe, corrupt, or bound to another app."""

    def __init__(self, code: SnapshotErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def _fail(message: str) -> Never:
    raise SnapshotError(SnapshotErrorCode.INVALID_DOCUMENT, message)


def _bounded_text(value: object, field: str, max_bytes: int) -> str:
    if not isinstance(value, str):
        _fail(f"snapshot {field} must be non-empty text")
    if not value or "\x00" in value:
        _fail(f"snapshot {field} must be non-empty text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as error:
        raise SnapshotError(
            SnapshotErrorCode.INVALID_DOCUMENT,
            f"snapshot {field} must be valid Unicode",
        ) from error
    if size > max_bytes:
        _fail(f"snapshot {field} exceeds {max_bytes} UTF-8 bytes")
    return value


def _validate_json(
    value: object,
    depth: int = 0,
    nodes: list[int] | None = None,
) -> None:
    selected_nodes = [0] if nodes is None else nodes
    selected_nodes[0] += 1
    if depth > _MAX_JSON_DEPTH or selected_nodes[0] > _MAX_JSON_NODES:
        _fail("snapshot JSON exceeds structural bounds")
    if value is None or type(value) in {bool, str}:
        if type(value) is str:
            try:
                value.encode("utf-8")
            except UnicodeError as error:
                raise SnapshotError(
                    SnapshotErrorCode.INVALID_DOCUMENT,
                    "snapshot JSON contains invalid Unicode",
                ) from error
        return
    if type(value) is int:
        if not -_MAX_INT64 - 1 <= value <= _MAX_UINT64:
            _fail("snapshot JSON integer is out of range")
        return
    if type(value) is float:
        if not math.isfinite(value):
            _fail("snapshot JSON number must be finite")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json(item, depth + 1, selected_nodes)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                _fail("snapshot JSON object keys must be strings")
            _validate_json(item, depth + 1, selected_nodes)
        return
    _fail("snapshot contains a value outside the exact JSON domain")


def _canonical_bytes(value: object) -> bytes:
    _validate_json(value)
    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise SnapshotError(
            SnapshotErrorCode.INVALID_DOCUMENT,
            "snapshot cannot be serialized as canonical JSON",
        ) from error


def _digest(unsigned_document: object) -> str:
    return "sha256:" + hashlib.sha256(_canonical_bytes(unsigned_document)).hexdigest()


def _exact_keys(value: object, expected: frozenset[str], field: str) -> dict[str, object]:
    if not isinstance(value, dict) or frozenset(value) != expected:
        _fail(f"snapshot {field} has an invalid object shape")
    return value


@dataclass(frozen=True, slots=True)
class SnapshotSection:
    """One versioned, opt-in snapshot section."""

    schema: str
    version: int
    fields: Mapping[str, object]

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", _bounded_text(self.schema, "section schema", 256))
        if type(self.version) is not int or not 1 <= self.version <= _MAX_INT64:
            _fail("snapshot section version must be a positive int64")
        if not isinstance(self.fields, Mapping):
            _fail("snapshot section fields must be an object")
        selected = deepcopy(dict(self.fields))
        _validate_json(selected)
        object.__setattr__(self, "fields", MappingProxyType(selected))

    def to_json(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "version": self.version,
            "fields": deepcopy(dict(self.fields)),
        }


@dataclass(frozen=True, slots=True)
class SnapshotEnvelope:
    """Validated in-memory representation of ``avui.snapshot/v1``."""

    snapshot_id: str
    app: str
    created_ms: int
    app_version: str
    sections: Mapping[str, SnapshotSection]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "snapshot_id", _bounded_text(self.snapshot_id, "snapshot_id", 256)
        )
        object.__setattr__(self, "app", _bounded_text(self.app, "app", 256))
        object.__setattr__(
            self,
            "app_version",
            _bounded_text(self.app_version, "app_version", 128),
        )
        if type(self.created_ms) is not int or not 0 <= self.created_ms <= _MAX_INT64:
            _fail("snapshot created_ms must be a non-negative int64")
        if not isinstance(self.sections, Mapping) or len(self.sections) > _MAX_SECTIONS:
            _fail("snapshot sections must be a bounded object")
        selected: dict[str, SnapshotSection] = {}
        for name, section in self.sections.items():
            selected_name = _bounded_text(name, "section name", 256)
            if not isinstance(section, SnapshotSection):
                _fail(f"snapshot section {selected_name!r} has an invalid value")
            selected[selected_name] = section
        object.__setattr__(self, "sections", MappingProxyType(selected))

    def unsigned_json(self) -> dict[str, object]:
        return {
            "$schema": SNAPSHOT_SCHEMA,
            "snapshot_id": self.snapshot_id,
            "app": self.app,
            "created_ms": self.created_ms,
            "app_version": self.app_version,
            "sections": {
                name: section.to_json() for name, section in self.sections.items()
            },
        }

    @property
    def digest(self) -> str:
        """Return the SHA-256 commitment for this envelope."""

        return _digest(self.unsigned_json())

    def to_json(self) -> dict[str, object]:
        document = self.unsigned_json()
        document["integrity"] = {"algorithm": "sha256", "digest": self.digest}
        return document


def encode_snapshot(
    snapshot: SnapshotEnvelope,
    *,
    max_bytes: int = DEFAULT_MAX_SNAPSHOT_BYTES,
) -> bytes:
    """Serialize *snapshot* as bounded canonical UTF-8 JSON."""

    if not isinstance(snapshot, SnapshotEnvelope):
        raise TypeError("snapshot encoder requires a SnapshotEnvelope")
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("snapshot size ceiling must be a positive integer")
    encoded = _canonical_bytes(snapshot.to_json())
    if len(encoded) > max_bytes:
        raise SnapshotError(
            SnapshotErrorCode.OVERSIZE,
            f"snapshot is {len(encoded)} bytes, exceeding the {max_bytes}-byte ceiling",
        )
    return encoded


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise SnapshotError(
                SnapshotErrorCode.MALFORMED_JSON,
                f"snapshot JSON contains duplicate key {key!r}",
            )
        result[key] = value
    return result


def decode_snapshot(
    payload: bytes,
    *,
    expected_app: str,
    max_bytes: int = DEFAULT_MAX_SNAPSHOT_BYTES,
) -> SnapshotEnvelope:
    """Decode and fully verify a snapshot before returning any state."""

    if not isinstance(payload, bytes):
        raise TypeError("snapshot decoder input must be bytes")
    selected_app = _bounded_text(expected_app, "expected app", 256)
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("snapshot size ceiling must be a positive integer")
    if len(payload) > max_bytes:
        raise SnapshotError(
            SnapshotErrorCode.OVERSIZE,
            f"snapshot is {len(payload)} bytes, exceeding the {max_bytes}-byte ceiling",
        )
    try:
        text = payload.decode("utf-8")
        document = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except SnapshotError:
        raise
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as error:
        raise SnapshotError(
            SnapshotErrorCode.MALFORMED_JSON, "snapshot is not valid UTF-8 JSON"
        ) from error

    root = _exact_keys(
        document,
        frozenset(
            {
                "$schema",
                "snapshot_id",
                "app",
                "created_ms",
                "app_version",
                "sections",
                "integrity",
            }
        ),
        "envelope",
    )
    _validate_json(root)
    if root["$schema"] != SNAPSHOT_SCHEMA:
        _fail("snapshot uses an unknown envelope schema")
    app = _bounded_text(root["app"], "app", 256)
    if app != selected_app:
        raise SnapshotError(
            SnapshotErrorCode.APP_MISMATCH,
            f"snapshot belongs to app {app!r}, not {selected_app!r}",
        )

    integrity = _exact_keys(
        root["integrity"], frozenset({"algorithm", "digest"}), "integrity"
    )
    digest = integrity["digest"]
    if integrity["algorithm"] != "sha256" or not isinstance(digest, str):
        _fail("snapshot integrity must use sha256")
    if len(digest) != 71 or not digest.startswith("sha256:") or any(
        char not in "0123456789abcdef" for char in digest[7:]
    ):
        _fail("snapshot integrity digest has an invalid shape")
    unsigned = dict(root)
    del unsigned["integrity"]
    expected_digest = _digest(unsigned)
    if not hmac.compare_digest(digest, expected_digest):
        raise SnapshotError(
            SnapshotErrorCode.INTEGRITY_MISMATCH,
            "snapshot integrity digest does not match its content",
        )

    sections_json = root["sections"]
    if not isinstance(sections_json, dict) or len(sections_json) > _MAX_SECTIONS:
        _fail("snapshot sections must be a bounded object")
    sections: dict[str, SnapshotSection] = {}
    for name, raw_section in sections_json.items():
        selected_name = _bounded_text(name, "section name", 256)
        section = _exact_keys(
            raw_section,
            frozenset({"schema", "version", "fields"}),
            f"section {selected_name!r}",
        )
        if not isinstance(section["fields"], dict):
            _fail(f"snapshot section {selected_name!r} fields must be an object")
        sections[selected_name] = SnapshotSection(
            schema=_bounded_text(section["schema"], "section schema", 256),
            version=cast(int, section["version"]),
            fields=cast(dict[str, object], section["fields"]),
        )

    return SnapshotEnvelope(
        snapshot_id=_bounded_text(root["snapshot_id"], "snapshot_id", 256),
        app=app,
        created_ms=cast(int, root["created_ms"]),
        app_version=_bounded_text(root["app_version"], "app_version", 128),
        sections=sections,
    )

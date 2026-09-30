"""Append-only, digest-chained storage for ``avui.audit/v1`` records."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import BinaryIO, Final, cast

from avui.control.audit import (
    DEFAULT_MAX_AUDIT_BYTES,
    DEFAULT_MAX_AUDIT_RECORDS,
    MIN_MAX_AUDIT_BYTES,
    AuditRecord,
)
from avui.core.persistence import JsonValue
from avui.errors import PersistenceError

AUDIT_LOG_SCHEMA: Final = "avui.auditlog/v1"
DEFAULT_MAX_SEGMENT_RECORDS: Final = 512
DEFAULT_MAX_SEGMENT_BYTES: Final = 4 * 1024 * 1024
MIN_MAX_SEGMENT_BYTES: Final = 4_096

_SEGMENT_NAME = re.compile(r"^seg_([0-9]{20})\.jsonl$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class AuditStorageError(PersistenceError):
    """The durable audit trail cannot be opened, verified, or extended."""


AuditClock = Callable[[], int]

# Windows audit-lock byte offset (see _acquire_lock).
_WINDOWS_LOCK_OFFSET = 0x7F000000



@dataclass(frozen=True, slots=True)
class AuditStorageConfig:
    app: str
    state_directory: Path
    max_records: int = DEFAULT_MAX_AUDIT_RECORDS
    max_bytes: int = DEFAULT_MAX_AUDIT_BYTES
    max_segment_records: int = DEFAULT_MAX_SEGMENT_RECORDS
    max_segment_bytes: int = DEFAULT_MAX_SEGMENT_BYTES
    clock: AuditClock | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.app, str)
            or not self.app
            or len(self.app) > 256
            or "\x00" in self.app
        ):
            raise ValueError("audit application identity must be bounded text")
        if not isinstance(self.state_directory, Path):
            raise TypeError("audit state directory must be a Path")
        if (
            type(self.max_records) is not int
            or not 2 <= self.max_records <= DEFAULT_MAX_AUDIT_RECORDS
        ):
            raise ValueError("audit storage record bound is invalid")
        if (
            type(self.max_bytes) is not int
            or not MIN_MAX_AUDIT_BYTES <= self.max_bytes <= DEFAULT_MAX_AUDIT_BYTES
        ):
            raise ValueError("audit storage byte bound is invalid")
        if (
            type(self.max_segment_records) is not int
            or not 1 <= self.max_segment_records <= self.max_records
        ):
            raise ValueError("audit segment record bound is invalid")
        if (
            type(self.max_segment_bytes) is not int
            or not MIN_MAX_SEGMENT_BYTES
            <= self.max_segment_bytes
            <= self.max_bytes
        ):
            raise ValueError("audit segment byte bound is invalid")
        if self.clock is not None and not callable(self.clock):
            raise TypeError("audit storage clock must be callable")


def _canonical_bytes(value: JsonValue) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _digest(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    output: dict[str, object] = {}
    for key, value in pairs:
        if key in output:
            raise AuditStorageError(f"duplicate JSON member {key!r}")
        output[key] = value
    return output


def _decode_line(payload: bytes, path: Path, line_number: int) -> dict[str, object]:
    try:
        value = json.loads(payload, object_pairs_hook=_json_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise AuditStorageError(
            f"{path.name}:{line_number}: invalid audit JSON: {error}"
        ) from error
    if not isinstance(value, dict):
        raise AuditStorageError(
            f"{path.name}:{line_number}: audit line must be an object"
        )
    return cast(dict[str, object], value)


def _exact(value: object, keys: frozenset[str], context: str) -> dict[str, object]:
    if not isinstance(value, dict) or frozenset(value) != keys:
        raise AuditStorageError(f"{context} has an invalid object shape")
    return cast(dict[str, object], value)


def _text(value: object, context: str, *, nullable: bool = False) -> str | None:
    if nullable and value is None:
        return None
    if not isinstance(value, str) or not value or "\x00" in value:
        raise AuditStorageError(f"{context} must be bounded text")
    return value


def _integer(value: object, context: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum or value > 2**64 - 1:
        raise AuditStorageError(f"{context} must be a bounded integer")
    return value


class AuditSegmentStore:
    """Single-writer append-only segment store with verified recovery."""

    def __init__(self, config: AuditStorageConfig) -> None:
        if not isinstance(config, AuditStorageConfig):
            raise TypeError("audit segment store requires AuditStorageConfig")
        self._config = config
        self._clock = config.clock or (lambda: time.time_ns() // 1_000_000)
        self._directory = config.state_directory / "audit"
        self._lock: BinaryIO | None = None
        self._active_stream: BinaryIO | None = None
        self._active_path: Path | None = None
        self._active_id: str | None = None
        self._active_payload = bytearray()
        self._active_records = 0
        self._active_record_bytes = 0
        self._closed = False
        self._failed = False
        self._next_segment = 0
        self._next_offset = 1
        self._previous_record_digest: str | None = None
        self._previous_segment_digest: str | None = None
        self._records: list[tuple[AuditRecord, int, Path]] = []
        self._open()

    @property
    def directory(self) -> Path:
        return self._directory

    @property
    def records(self) -> tuple[AuditRecord, ...]:
        return tuple(record for record, _size, _path in self._records)

    @property
    def count(self) -> int:
        return len(self._records)

    @property
    def retained_bytes(self) -> int:
        return sum(size for _record, size, _path in self._records)

    def _open(self) -> None:
        try:
            self._secure_directory(self._config.state_directory)
            self._secure_directory(self._directory)
            self._acquire_lock()
            self._recover()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _secure_directory(path: Path) -> None:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink() or not path.is_dir():
            raise AuditStorageError(f"audit directory is unsafe: {path}")
        if os.name == "posix":
            os.chmod(path, 0o700)

    def _acquire_lock(self) -> None:
        path = self._directory / "audit.lock"
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        stream = os.fdopen(descriptor, "r+b", closefd=True)
        try:
            if os.name == "posix":
                import fcntl

                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise AuditStorageError(
                        "audit trail is already owned by another process"
                    ) from error
                os.fchmod(stream.fileno(), 0o600)
            elif os.name == "nt":
                # flock-equivalent: a 1-byte exclusive range far past the
                # one-line owner record. msvcrt.locking blocks beyond the
                # file end only when contended, and never blocks readers
                # of the owner record (POSIX flock never blocks reads).
                import msvcrt

                try:
                    stream.seek(_WINDOWS_LOCK_OFFSET)
                    msvcrt.locking(
                        stream.fileno(), msvcrt.LK_NBLCK, 1
                    )
                except OSError as error:
                    raise AuditStorageError(
                        "audit trail is already owned by another process"
                    ) from error
            self._lock = stream
        finally:
            if self._lock is not stream:
                stream.close()

    def _recover(self) -> None:
        paths: list[tuple[int, Path]] = []
        for path in self._directory.iterdir():
            match = _SEGMENT_NAME.fullmatch(path.name)
            if match is not None:
                if path.is_symlink() or not path.is_file():
                    raise AuditStorageError(f"audit segment is unsafe: {path}")
                paths.append((int(match.group(1)), path))
        paths.sort()
        expected_number: int | None = None
        for number, path in paths:
            if expected_number is not None and number != expected_number + 1:
                raise AuditStorageError("audit segment numbering is not contiguous")
            expected_number = number
            self._recover_segment(
                number,
                path,
                number == paths[-1][0],
                number == paths[0][0],
            )
        if paths:
            self._next_segment = paths[-1][0]
        self._enforce_retention_after_recovery()

    def _recover_segment(
        self, number: int, path: Path, last: bool, first: bool
    ) -> None:
        payload = path.read_bytes()
        if len(payload) > self._config.max_bytes + self._config.max_segment_bytes:
            raise AuditStorageError(f"audit segment is unreasonably large: {path}")
        torn_tail = payload and not payload.endswith(b"\n")
        if torn_tail and not last:
            raise AuditStorageError(f"audit segment has a partial final line: {path}")
        payload = payload if not torn_tail else payload[: payload.rfind(b"\n") + 1]
        lines = payload.splitlines(keepends=True)
        if not lines:
            raise AuditStorageError(f"audit segment is empty: {path}")
        header_line = lines[0]
        header = _decode_line(header_line[:-1], path, 1)
        segment = _exact(
            _exact(header, frozenset({"segment"}), "audit header")["segment"],
            frozenset(
                {
                    "schema",
                    "segmentId",
                    "app",
                    "opened_ms",
                    "closed_ms",
                    "prevSegmentDigest",
                }
            ),
            "audit segment header",
        )
        segment_id = _text(segment["segmentId"], "audit segment id")
        expected_id = f"seg_{number:020d}"
        previous_segment = segment["prevSegmentDigest"]
        if first and previous_segment is not None:
            if not isinstance(previous_segment, str) or not _DIGEST.fullmatch(
                previous_segment
            ):
                raise AuditStorageError("audit segment chain anchor is invalid")
            self._previous_segment_digest = previous_segment
        if (
            segment["schema"] != AUDIT_LOG_SCHEMA
            or segment_id != expected_id
            or segment["app"] != self._config.app
            or segment["closed_ms"] is not None
            or previous_segment != self._previous_segment_digest
        ):
            raise AuditStorageError(f"audit segment header mismatch: {path}")
        _integer(segment["opened_ms"], "audit opened timestamp")

        segment_payload = bytearray(header_line)
        segment_records = 0
        segment_record_bytes = 0
        sealed = False
        for line_number, line in enumerate(lines[1:], 2):
            document = _decode_line(line[:-1], path, line_number)
            if "segmentClose" in document:
                if line_number != len(lines):
                    raise AuditStorageError("audit close line must be final")
                close = _exact(
                    _exact(
                        document,
                        frozenset({"segmentClose"}),
                        "audit close line",
                    )["segmentClose"],
                    frozenset({"segmentId", "closed_ms", "segmentDigest"}),
                    "audit close document",
                )
                digest = _text(close["segmentDigest"], "audit segment digest")
                if (
                    close["segmentId"] != segment_id
                    or not isinstance(digest, str)
                    or not _DIGEST.fullmatch(digest)
                    or digest != _digest(bytes(segment_payload))
                ):
                    raise AuditStorageError(f"audit segment close mismatch: {path}")
                closed_ms = _integer(
                    close["closed_ms"], "audit closed timestamp"
                )
                if closed_ms < _integer(
                    segment["opened_ms"], "audit opened timestamp"
                ):
                    raise AuditStorageError(
                        f"audit segment closed before it opened: {path}"
                    )
                self._previous_segment_digest = digest
                sealed = True
                continue
            envelope = _exact(
                document,
                frozenset(
                    {"offset", "prevRecordDigest", "record", "recordDigest"}
                ),
                "audit record line",
            )
            offset = _integer(envelope["offset"], "audit record offset", minimum=1)
            previous = envelope["prevRecordDigest"]
            if previous is not None and (
                not isinstance(previous, str) or not _DIGEST.fullmatch(previous)
            ):
                raise AuditStorageError("audit previous record digest is invalid")
            if not self._records:
                self._next_offset = offset
                self._previous_record_digest = previous
            if offset != self._next_offset or previous != self._previous_record_digest:
                raise AuditStorageError("audit record chain is discontinuous")
            material = {
                "offset": offset,
                "prevRecordDigest": previous,
                "record": envelope["record"],
            }
            record_digest = _text(envelope["recordDigest"], "audit record digest")
            if (
                not isinstance(record_digest, str)
                or not _DIGEST.fullmatch(record_digest)
                or record_digest != _digest(_canonical_bytes(cast(JsonValue, material)))
            ):
                raise AuditStorageError("audit record digest mismatch")
            try:
                record = AuditRecord.from_json(envelope["record"])
            except (TypeError, ValueError) as error:
                raise AuditStorageError(f"invalid retained audit record: {error}") from error
            record_size = len(_canonical_bytes(cast(JsonValue, record.to_json())))
            self._records.append((record, record_size, path))
            self._next_offset += 1
            self._previous_record_digest = record_digest
            segment_payload.extend(line)
            segment_records += 1
            segment_record_bytes += record_size
        if not sealed:
            if not last:
                raise AuditStorageError("only the final audit segment may be open")
            flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_CLOEXEC", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path, flags)
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)
            self._active_stream = os.fdopen(descriptor, "ab", closefd=True)
            self._active_path = path
            self._active_id = segment_id
            self._active_payload = segment_payload
            self._active_records = segment_records
            self._active_record_bytes = segment_record_bytes
        elif not isinstance(self._previous_segment_digest, str):
            raise AuditStorageError("sealed audit segment has no digest")

    def _enforce_retention_after_recovery(self) -> None:
        if (
            self.count <= self._config.max_records
            and self.retained_bytes <= self._config.max_bytes
        ):
            return
        if not self._records or self._records[-1][0].event != "replay.marker":
            raise AuditStorageError("audit retention bounds were exceeded without a marker")
        self._retire_oldest_segments()

    def _create_segment(self) -> None:
        self._next_segment += 1
        segment_id = f"seg_{self._next_segment:020d}"
        path = self._directory / f"{segment_id}.jsonl"
        header: JsonValue = {
            "segment": {
                "schema": AUDIT_LOG_SCHEMA,
                "segmentId": segment_id,
                "app": self._config.app,
                "opened_ms": self._now(),
                "closed_ms": None,
                "prevSegmentDigest": self._previous_segment_digest,
            }
        }
        line = _canonical_bytes(header) + b"\n"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        stream = os.fdopen(descriptor, "ab", closefd=True)
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
        self._sync_directory()
        self._active_stream = stream
        self._active_path = path
        self._active_id = segment_id
        self._active_payload = bytearray(line)
        self._active_records = 0
        self._active_record_bytes = 0

    def _now(self) -> int:
        value = self._clock()
        if type(value) is not int or value < 0 or value > 2**64 - 1:
            raise AuditStorageError("audit storage clock returned an invalid timestamp")
        return value

    def append(self, records: tuple[AuditRecord, ...]) -> None:
        if self._closed or self._failed:
            raise AuditStorageError("audit segment store is closed")
        if not records or not all(isinstance(record, AuditRecord) for record in records):
            raise TypeError("audit segment append requires a non-empty record tuple")
        try:
            self._append_records(records)
        except BaseException:
            self._poison()
            raise

    def _append_records(self, records: tuple[AuditRecord, ...]) -> None:
        encoded_size = sum(
            len(_canonical_bytes(cast(JsonValue, record.to_json())))
            for record in records
        )
        contains_marker = any(record.event == "replay.marker" for record in records)
        if self._active_stream is not None and (
            contains_marker
            or self._active_records + len(records) > self._config.max_segment_records
            or self._active_record_bytes + encoded_size
            > self._config.max_segment_bytes
        ):
            self._seal_active()
        if self._active_stream is None:
            self._create_segment()
        assert self._active_stream is not None
        assert self._active_path is not None
        batch = bytearray()
        additions: list[tuple[AuditRecord, int, Path]] = []
        for record in records:
            record_json = cast(JsonValue, record.to_json())
            material: JsonValue = {
                "offset": self._next_offset,
                "prevRecordDigest": self._previous_record_digest,
                "record": record_json,
            }
            record_digest = _digest(_canonical_bytes(material))
            line_value = dict(cast(dict[str, JsonValue], material))
            line_value["recordDigest"] = record_digest
            line = _canonical_bytes(cast(JsonValue, line_value)) + b"\n"
            batch.extend(line)
            size = len(_canonical_bytes(record_json))
            additions.append((record, size, self._active_path))
            self._next_offset += 1
            self._previous_record_digest = record_digest
            self._active_records += 1
            self._active_record_bytes += size
        try:
            self._active_stream.write(batch)
            self._active_stream.flush()
            os.fsync(self._active_stream.fileno())
        except OSError as error:
            raise AuditStorageError(f"cannot append audit records: {error}") from error
        self._active_payload.extend(batch)
        self._records.extend(additions)
        if contains_marker:
            self._seal_active()
            self._retire_oldest_segments()

    def _seal_active(self) -> None:
        stream = self._active_stream
        if stream is None:
            return
        assert self._active_id is not None
        digest = _digest(bytes(self._active_payload))
        close: JsonValue = {
            "segmentClose": {
                "segmentId": self._active_id,
                "closed_ms": self._now(),
                "segmentDigest": digest,
            }
        }
        line = _canonical_bytes(close) + b"\n"
        try:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        finally:
            stream.close()
            self._active_stream = None
        self._previous_segment_digest = digest
        self._active_path = None
        self._active_id = None
        self._active_payload.clear()
        self._active_records = 0
        self._active_record_bytes = 0

    def _retire_oldest_segments(self) -> None:
        while (
            self.count > self._config.max_records
            or self.retained_bytes > self._config.max_bytes
        ):
            if not self._records:
                raise AuditStorageError("audit retention cannot satisfy its bound")
            oldest = self._records[0][2]
            if oldest == self._active_path:
                raise AuditStorageError("active audit segment alone exceeds retention")
            try:
                oldest.unlink()
            except OSError as error:
                raise AuditStorageError(
                    f"cannot retire audit segment {oldest.name}: {error}"
                ) from error
            self._records[:] = [item for item in self._records if item[2] != oldest]
            self._sync_directory()

    def _poison(self) -> None:
        self._failed = True
        stream = self._active_stream
        self._active_stream = None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    def _sync_directory(self) -> None:
        if os.name != "posix":
            return
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_DIRECTORY", 0)
        descriptor = os.open(self._directory, flags)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._failed:
                self._poison()
            else:
                self._seal_active()
        finally:
            stream = self._lock
            self._lock = None
            if stream is not None:
                if os.name == "posix":
                    import fcntl

                    try:
                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                stream.close()

    def __enter__(self) -> AuditSegmentStore:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


__all__ = [
    "AUDIT_LOG_SCHEMA",
    "DEFAULT_MAX_SEGMENT_BYTES",
    "DEFAULT_MAX_SEGMENT_RECORDS",
    "AuditSegmentStore",
    "AuditStorageConfig",
    "AuditStorageError",
]

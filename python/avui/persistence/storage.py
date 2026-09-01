"""Durable atomic snapshot storage and save coalescing.

Implements AVUI-SER-009…013/027 without involving terminal or runtime state.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
import errno
import os
from pathlib import Path
import re
import sys
import tempfile
from threading import Lock
from typing import BinaryIO, Final

from .snapshot import (
    DEFAULT_MAX_SNAPSHOT_BYTES,
    SnapshotEnvelope,
    SnapshotError,
    SnapshotErrorCode,
    decode_snapshot,
    encode_snapshot,
)

DEFAULT_WRITE_INTERVAL_MS: Final = 5_000
MINIMUM_WRITE_INTERVAL_MS: Final = 1_000
MINIMUM_MAX_SNAPSHOT_BYTES: Final = 1_024

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class StoragePlatform(str, Enum):
    XDG = "xdg"
    MACOS = "macos"
    WINDOWS = "windows"


class MultiInstancePolicy(str, Enum):
    DISABLE = "disable"
    PER_INSTANCE = "per-instance"


class StorageDiagnosticCode(str, Enum):
    PERSISTENCE_DISABLED = "persistence-disabled"
    LOCK_CONTENDED = "lock-contended"
    PER_INSTANCE = "per-instance"
    OVERSIZE = "oversize"
    INVALID_SNAPSHOT = "invalid-snapshot"
    IO_ERROR = "io-error"
    PRIMARY_INVALID = "primary-invalid"
    BACKUP_FALLBACK = "backup-fallback"
    BACKUP_INVALID = "backup-invalid"
    PERMISSION_GAP = "permission-gap"


@dataclass(frozen=True, slots=True)
class StorageDiagnostic:
    code: StorageDiagnosticCode
    message: str
    path: Path | None = None


class WriteStatus(str, Enum):
    WRITTEN = "written"
    OVERSIZE = "oversize"
    DISABLED = "disabled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class WriteResult:
    status: WriteStatus
    serialized_size: int = 0
    diagnostics: tuple[StorageDiagnostic, ...] = ()

    @property
    def written(self) -> bool:
        return self.status is WriteStatus.WRITTEN


class LoadSource(str, Enum):
    NONE = "none"
    PRIMARY = "primary"
    BACKUP = "backup"


@dataclass(frozen=True, slots=True)
class LoadResult:
    snapshot: SnapshotEnvelope | None
    source: LoadSource
    diagnostics: tuple[StorageDiagnostic, ...] = ()


@dataclass(frozen=True, slots=True)
class SnapshotPaths:
    directory: Path
    primary: Path
    backup: Path
    lock: Path

    def for_instance(self, app: str, instance_id: str) -> SnapshotPaths:
        _validate_segment(app, "application identity")
        _validate_segment(instance_id, "instance identity")
        if self.primary.name == f"{app}.snapshot.json":
            primary = self.directory / f"{app}.snapshot.{instance_id}.json"
        else:
            primary = self.primary.with_name(
                f"{self.primary.stem}.{instance_id}{self.primary.suffix}"
            )
        return SnapshotPaths(
            self.directory,
            primary,
            primary.with_name(primary.name + ".bak"),
            self.directory / f"{app}.{instance_id}.lock",
        )


def _native_platform() -> StoragePlatform:
    if os.name == "nt":
        return StoragePlatform.WINDOWS
    if sys.platform == "darwin":
        return StoragePlatform.MACOS
    return StoragePlatform.XDG


def _validate_segment(value: str, label: str) -> None:
    if (
        not isinstance(value, str)
        or value in {".", ".."}
        or not _SAFE_SEGMENT.fullmatch(value)
    ):
        raise ValueError(f"{label} must be a safe bounded path segment")


def resolve_snapshot_paths(
    app: str,
    *,
    state_path: str | os.PathLike[str] | None = None,
    platform: StoragePlatform | None = None,
    environment: Mapping[str, str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> SnapshotPaths:
    """Resolve Table 14.3 paths; an explicit state path names the primary file."""

    _validate_segment(app, "application identity")
    env = os.environ if environment is None else environment
    selected_platform = _native_platform() if platform is None else platform
    if not isinstance(selected_platform, StoragePlatform):
        raise TypeError("storage platform must be a StoragePlatform")

    if state_path is not None:
        primary = Path(state_path).expanduser()
        if not primary.is_absolute():
            primary = Path.cwd() / primary
        primary = Path(os.path.normpath(primary))
        if primary.name in {"", ".", ".."}:
            raise ValueError("state path must name a snapshot file")
        directory = primary.parent
    else:
        selected_home = Path.home() if home is None else Path(home)
        if selected_platform is StoragePlatform.WINDOWS:
            local = env.get("LOCALAPPDATA")
            if not local:
                raise ValueError(
                    "LOCALAPPDATA is required for Windows snapshot storage"
                )
            root = Path(local)
            if not root.is_absolute():
                raise ValueError("LOCALAPPDATA must be absolute")
        elif selected_platform is StoragePlatform.MACOS:
            if not selected_home.is_absolute():
                raise ValueError("home directory must be absolute")
            root = selected_home / "Library" / "Application Support"
        else:
            xdg = env.get("XDG_STATE_HOME")
            if xdg:
                root = Path(xdg)
                if not root.is_absolute():
                    raise ValueError("XDG_STATE_HOME must be absolute")
            else:
                if not selected_home.is_absolute():
                    raise ValueError("home directory must be absolute")
                root = selected_home / ".local" / "state"
        directory = root / "avui" / app
        primary = directory / f"{app}.snapshot.json"

    return SnapshotPaths(
        directory,
        primary,
        primary.with_name(primary.name + ".bak"),
        directory / f"{app}.lock",
    )


class StorageFaultStep(str, Enum):
    BACKUP_TEMP_SYNCED = "backup-temp-synced"
    BEFORE_BACKUP_REPLACE = "before-backup-replace"
    PRIMARY_TEMP_SYNCED = "primary-temp-synced"
    BEFORE_PRIMARY_REPLACE = "before-primary-replace"


StorageFaultInjector = Callable[[StorageFaultStep], None]


@dataclass(frozen=True, slots=True)
class SnapshotStorageConfig:
    app: str
    instance_id: str
    state_path: str | os.PathLike[str] | None = None
    multi_instance: MultiInstancePolicy = MultiInstancePolicy.DISABLE
    max_size_bytes: int = DEFAULT_MAX_SNAPSHOT_BYTES
    fault_injector: StorageFaultInjector | None = None

    def __post_init__(self) -> None:
        _validate_segment(self.app, "application identity")
        _validate_segment(self.instance_id, "instance identity")
        if not isinstance(self.multi_instance, MultiInstancePolicy):
            raise TypeError("multi-instance policy must be a MultiInstancePolicy")
        if (
            type(self.max_size_bytes) is not int
            or self.max_size_bytes < MINIMUM_MAX_SNAPSHOT_BYTES
        ):
            raise ValueError(
                f"snapshot size ceiling must be at least {MINIMUM_MAX_SNAPSHOT_BYTES}"
            )
        if self.fault_injector is not None and not callable(self.fault_injector):
            raise TypeError("storage fault injector must be callable")


def _sync_directory(directory: Path) -> None:
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _secure_directory(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise OSError(
            errno.ELOOP, "snapshot directory must not be a symlink", directory
        )
    if os.name == "posix":
        os.chmod(directory, 0o700)


def _read_bounded(path: Path, ceiling: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        size = os.fstat(descriptor).st_size
        if size > ceiling:
            raise SnapshotError(
                SnapshotErrorCode.OVERSIZE,
                f"snapshot is {size} bytes, exceeding the {ceiling}-byte ceiling",
            )
        chunks: list[bytes] = []
        remaining = size
        while remaining:
            chunk = os.read(descriptor, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        if len(payload) != size:
            raise OSError(errno.EIO, "snapshot changed while being read", path)
        return payload
    finally:
        os.close(descriptor)


def _atomic_replace(
    target: Path,
    payload: bytes,
    *,
    temp_synced: StorageFaultStep,
    before_replace: StorageFaultStep,
    fault_injector: StorageFaultInjector | None,
) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.tmp-", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as stream:
            descriptor = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if fault_injector is not None:
            fault_injector(temp_synced)
        _sync_directory(target.parent)
        if fault_injector is not None:
            fault_injector(before_replace)
        os.replace(temporary, target)
        _sync_directory(target.parent)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


class SnapshotStore:
    """One lock-owning snapshot store with atomic primary/backup semantics."""

    def __init__(
        self,
        config: SnapshotStorageConfig,
        *,
        paths: SnapshotPaths | None = None,
    ) -> None:
        if not isinstance(config, SnapshotStorageConfig):
            raise TypeError("snapshot store requires SnapshotStorageConfig")
        self._config = config
        self._paths = paths or resolve_snapshot_paths(
            config.app, state_path=config.state_path
        )
        self._lock_file: BinaryIO | None = None
        self._active = False
        self._shared = False
        self._closed = False
        self._diagnostics: list[StorageDiagnostic] = []
        self._access_lock = Lock()
        self._open()

    @property
    def paths(self) -> SnapshotPaths:
        return self._paths

    @property
    def active(self) -> bool:
        return self._active and not self._closed

    @property
    def shared(self) -> bool:
        return self.active and self._shared

    @property
    def diagnostics(self) -> tuple[StorageDiagnostic, ...]:
        return tuple(self._diagnostics)

    def _open(self) -> None:
        try:
            _secure_directory(self._paths.directory)
            acquired = self._acquire_lock(self._paths.lock)
            if acquired:
                self._active = True
                self._shared = True
            else:
                self._diagnostics.append(
                    StorageDiagnostic(
                        StorageDiagnosticCode.LOCK_CONTENDED,
                        "shared snapshot lock is held by another instance",
                        self._paths.lock,
                    )
                )
                if self._config.multi_instance is MultiInstancePolicy.PER_INSTANCE:
                    self._paths = self._paths.for_instance(
                        self._config.app, self._config.instance_id
                    )
                    if self._acquire_lock(self._paths.lock):
                        self._active = True
                        self._diagnostics.append(
                            StorageDiagnostic(
                                StorageDiagnosticCode.PER_INSTANCE,
                                "using a per-instance snapshot after shared-lock contention",
                                self._paths.primary,
                            )
                        )
                if not self._active:
                    self._diagnostics.append(
                        StorageDiagnostic(
                            StorageDiagnosticCode.PERSISTENCE_DISABLED,
                            "snapshot persistence is disabled for this instance",
                        )
                    )
        except OSError as error:
            self._diagnostics.append(
                StorageDiagnostic(
                    StorageDiagnosticCode.IO_ERROR,
                    f"snapshot storage initialization failed: {error}",
                    self._paths.directory,
                )
            )
        if os.name != "posix":
            self._diagnostics.append(
                StorageDiagnostic(
                    StorageDiagnosticCode.PERMISSION_GAP,
                    "POSIX snapshot permission enforcement is unavailable",
                    self._paths.directory,
                )
            )

    def _acquire_lock(self, path: Path) -> bool:
        if os.name == "posix":
            flags = (
                os.O_RDWR
                | os.O_CREAT
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(path, flags, 0o600)
            stream = os.fdopen(descriptor, "r+b", closefd=True)
        else:
            if path.is_symlink():
                raise OSError(errno.ELOOP, "snapshot lock must not be a symlink", path)
            stream = path.open("a+b")
        try:
            if os.name == "posix":
                import fcntl

                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
                os.fchmod(stream.fileno(), 0o600)
            else:
                import msvcrt

                if path.stat().st_size == 0:
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                try:
                    locking: Callable[[int, int, int], None] = getattr(
                        msvcrt, "locking"
                    )
                    locking(stream.fileno(), getattr(msvcrt, "LK_NBLCK"), 1)
                except OSError as error:
                    if error.errno in {errno.EACCES, errno.EDEADLK, errno.EAGAIN}:
                        return False
                    raise
            stream.seek(0)
            stream.truncate()
            stream.write((self._config.instance_id + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
            self._lock_file = stream
            return True
        finally:
            if self._lock_file is not stream:
                stream.close()

    def close(self) -> None:
        with self._access_lock:
            self._close_unlocked()

    def _close_unlocked(self) -> None:
        if self._closed:
            return
        self._closed = True
        stream = self._lock_file
        self._lock_file = None
        self._active = False
        if stream is None:
            return
        descriptor = stream.fileno()
        try:
            if os.name == "posix":
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
            else:
                import msvcrt

                stream.seek(0)
                locking: Callable[[int, int, int], None] = getattr(msvcrt, "locking")
                locking(descriptor, getattr(msvcrt, "LK_UNLCK"), 1)
        finally:
            stream.close()

    def __enter__(self) -> SnapshotStore:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def load(self) -> LoadResult:
        with self._access_lock:
            return self._load_unlocked()

    def _load_unlocked(self) -> LoadResult:
        if not self.active:
            return LoadResult(None, LoadSource.NONE, self.diagnostics)
        diagnostics: list[StorageDiagnostic] = []
        primary_exists = self._paths.primary.exists()
        if primary_exists:
            try:
                payload = _read_bounded(
                    self._paths.primary, self._config.max_size_bytes
                )
                return LoadResult(
                    decode_snapshot(
                        payload,
                        expected_app=self._config.app,
                        max_bytes=self._config.max_size_bytes,
                    ),
                    LoadSource.PRIMARY,
                )
            except (OSError, SnapshotError) as error:
                diagnostics.append(
                    StorageDiagnostic(
                        StorageDiagnosticCode.PRIMARY_INVALID,
                        f"primary snapshot is unreadable or invalid: {error}",
                        self._paths.primary,
                    )
                )
        if self._paths.backup.exists():
            try:
                payload = _read_bounded(self._paths.backup, self._config.max_size_bytes)
                snapshot = decode_snapshot(
                    payload,
                    expected_app=self._config.app,
                    max_bytes=self._config.max_size_bytes,
                )
                diagnostics.append(
                    StorageDiagnostic(
                        StorageDiagnosticCode.BACKUP_FALLBACK,
                        "loaded last-known-good snapshot backup",
                        self._paths.backup,
                    )
                )
                return LoadResult(snapshot, LoadSource.BACKUP, tuple(diagnostics))
            except (OSError, SnapshotError) as error:
                diagnostics.append(
                    StorageDiagnostic(
                        StorageDiagnosticCode.BACKUP_INVALID,
                        f"backup snapshot is unreadable or invalid: {error}",
                        self._paths.backup,
                    )
                )
        return LoadResult(None, LoadSource.NONE, tuple(diagnostics))

    def write(self, snapshot: SnapshotEnvelope) -> WriteResult:
        with self._access_lock:
            return self._write_unlocked(snapshot)

    def _write_unlocked(self, snapshot: SnapshotEnvelope) -> WriteResult:
        if not self.active:
            return WriteResult(WriteStatus.DISABLED, diagnostics=self.diagnostics)
        try:
            payload = encode_snapshot(snapshot, max_bytes=sys.maxsize)
        except SnapshotError as error:
            return WriteResult(
                WriteStatus.FAILED,
                diagnostics=(
                    StorageDiagnostic(
                        StorageDiagnosticCode.INVALID_SNAPSHOT,
                        f"snapshot serialization failed: {error}",
                    ),
                ),
            )
        size = len(payload)
        if size > self._config.max_size_bytes:
            return WriteResult(
                WriteStatus.OVERSIZE,
                size,
                (
                    StorageDiagnostic(
                        StorageDiagnosticCode.OVERSIZE,
                        f"snapshot is {size} bytes, exceeding the "
                        f"{self._config.max_size_bytes}-byte ceiling; previous "
                        "primary and backup were preserved",
                        self._paths.primary,
                    ),
                ),
            )

        diagnostics: list[StorageDiagnostic] = []
        try:
            if self._paths.primary.exists():
                previous: bytes | None = None
                try:
                    candidate = _read_bounded(
                        self._paths.primary, self._config.max_size_bytes
                    )
                    decode_snapshot(
                        candidate,
                        expected_app=self._config.app,
                        max_bytes=self._config.max_size_bytes,
                    )
                    previous = candidate
                except (OSError, SnapshotError) as error:
                    diagnostics.append(
                        StorageDiagnostic(
                            StorageDiagnosticCode.PRIMARY_INVALID,
                            "previous primary was not valid and did not replace "
                            f"the last-known-good backup: {error}",
                            self._paths.primary,
                        )
                    )
                if previous is not None:
                    _atomic_replace(
                        self._paths.backup,
                        previous,
                        temp_synced=StorageFaultStep.BACKUP_TEMP_SYNCED,
                        before_replace=StorageFaultStep.BEFORE_BACKUP_REPLACE,
                        fault_injector=self._config.fault_injector,
                    )
            _atomic_replace(
                self._paths.primary,
                payload,
                temp_synced=StorageFaultStep.PRIMARY_TEMP_SYNCED,
                before_replace=StorageFaultStep.BEFORE_PRIMARY_REPLACE,
                fault_injector=self._config.fault_injector,
            )
            return WriteResult(WriteStatus.WRITTEN, size, tuple(diagnostics))
        except OSError as error:
            diagnostics.append(
                StorageDiagnostic(
                    StorageDiagnosticCode.IO_ERROR,
                    f"atomic snapshot write failed: {error}",
                    self._paths.primary,
                )
            )
            return WriteResult(WriteStatus.FAILED, size, tuple(diagnostics))


SnapshotWriteCallback = Callable[[SnapshotEnvelope], WriteResult]


class SnapshotSaveCoalescer:
    """Trailing-edge latest-state coalescer driven by a monotonic clock."""

    def __init__(
        self,
        callback: SnapshotWriteCallback,
        *,
        interval_ms: int = DEFAULT_WRITE_INTERVAL_MS,
    ) -> None:
        if not callable(callback):
            raise TypeError("snapshot save callback must be callable")
        if type(interval_ms) is not int or interval_ms < MINIMUM_WRITE_INTERVAL_MS:
            raise ValueError(
                f"snapshot write interval must be at least {MINIMUM_WRITE_INTERVAL_MS} ms"
            )
        self._callback = callback
        self._interval_ms = interval_ms
        self._pending: SnapshotEnvelope | None = None
        self._due_ms: int | None = None
        self._last_now_ms = 0
        self._attempts = 0

    @property
    def pending(self) -> bool:
        return self._pending is not None

    @property
    def due_ms(self) -> int | None:
        return self._due_ms

    @property
    def attempts(self) -> int:
        return self._attempts

    def _observe_time(self, now_ms: int) -> None:
        if type(now_ms) is not int or now_ms < self._last_now_ms:
            raise ValueError("snapshot coalescer requires monotonic integer time")
        self._last_now_ms = now_ms

    def notify(self, snapshot: SnapshotEnvelope, *, now_ms: int) -> None:
        if not isinstance(snapshot, SnapshotEnvelope):
            raise TypeError("snapshot coalescer requires SnapshotEnvelope values")
        self._observe_time(now_ms)
        self._pending = snapshot
        if self._due_ms is None:
            self._due_ms = now_ms + self._interval_ms

    def poll(self, *, now_ms: int) -> WriteResult | None:
        self._observe_time(now_ms)
        if self._pending is None or self._due_ms is None or now_ms < self._due_ms:
            return None
        snapshot = self._pending
        self._pending = None
        self._due_ms = None
        self._attempts += 1
        return self._callback(snapshot)

    def flush_clean_exit(
        self,
        snapshot: SnapshotEnvelope | None = None,
        *,
        now_ms: int,
    ) -> WriteResult | None:
        self._observe_time(now_ms)
        selected = snapshot if snapshot is not None else self._pending
        self._pending = None
        self._due_ms = None
        if selected is None:
            return None
        if not isinstance(selected, SnapshotEnvelope):
            raise TypeError("snapshot coalescer requires SnapshotEnvelope values")
        self._attempts += 1
        return self._callback(selected)


__all__ = [
    "DEFAULT_WRITE_INTERVAL_MS",
    "MINIMUM_MAX_SNAPSHOT_BYTES",
    "MINIMUM_WRITE_INTERVAL_MS",
    "LoadResult",
    "LoadSource",
    "MultiInstancePolicy",
    "SnapshotPaths",
    "SnapshotSaveCoalescer",
    "SnapshotStorageConfig",
    "SnapshotStore",
    "StorageDiagnostic",
    "StorageDiagnosticCode",
    "StorageFaultInjector",
    "StorageFaultStep",
    "StoragePlatform",
    "WriteResult",
    "WriteStatus",
    "resolve_snapshot_paths",
]

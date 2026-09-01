"""Guarded worker-backed control-plane snapshot capture and live restore."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from threading import Event, Lock
from types import MappingProxyType
from typing import cast

from avui.core import canonicalize_address, parse_address
from avui.core.persistence import JsonValue
from avui.persistence import (
    SnapshotEnvelope,
    SnapshotStore,
    decode_snapshot,
    encode_snapshot,
)
from avui.runtime import Lane, Message, PostResult, RuntimeQueue, ThreadExecutor


def _text(value: object, label: str, maximum: int = 4_096) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > maximum
    ):
        raise ValueError(f"{label} must be bounded non-empty text")
    return value


def _diagnostic(value: object, fallback: str) -> str:
    selected = str(value).replace("\x00", " ").replace("\r", " ").replace("\n", " ")
    return (selected or fallback)[:1_024]


def _snapshot_address(value: object) -> str:
    selected = _text(value, "snapshot address")
    address = parse_address(selected)
    if canonicalize_address(selected) != selected or address.object_class != "snapshot":
        raise ValueError("snapshot address must be canonical")
    return selected


@dataclass(frozen=True, slots=True)
class SnapshotReference:
    snapshot_address: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "snapshot_address", _snapshot_address(self.snapshot_address)
        )

    def to_json(self) -> dict[str, str]:
        return {"snapshot": self.snapshot_address}


@dataclass(frozen=True, slots=True)
class SnapshotRestoreResult:
    snapshot_address: str
    generation: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "snapshot_address", _snapshot_address(self.snapshot_address)
        )
        if type(self.generation) is not int or self.generation <= 0:
            raise ValueError("snapshot restore generation must be positive")

    def to_json(self) -> dict[str, object]:
        return {"snapshot": self.snapshot_address, "generation": self.generation}


@dataclass(frozen=True, slots=True)
class SnapshotOperationResult:
    status: str
    correlation_id: str
    result: Mapping[str, JsonValue] | None = None
    diagnostic: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"completed", "failed", "cancelled"}:
            raise ValueError("snapshot operation status is invalid")
        object.__setattr__(
            self,
            "correlation_id",
            _text(self.correlation_id, "snapshot correlation id", 256),
        )
        if self.status == "completed":
            if self.result is None or self.diagnostic is not None:
                raise ValueError(
                    "completed snapshot operation requires only an object result"
                )
            object.__setattr__(
                self,
                "result",
                MappingProxyType(deepcopy(dict(self.result))),
            )
        elif self.result is not None or self.diagnostic is None:
            raise ValueError("failed snapshot operation requires only a diagnostic")
        else:
            object.__setattr__(
                self,
                "diagnostic",
                _text(self.diagnostic, "snapshot diagnostic", 1_024),
            )


@dataclass(frozen=True, slots=True)
class SnapshotStart:
    correlation_id: str
    terminal: SnapshotOperationResult | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "correlation_id",
            _text(self.correlation_id, "snapshot correlation id", 256),
        )
        if (
            self.terminal is not None
            and self.terminal.correlation_id != self.correlation_id
        ):
            raise ValueError("snapshot start terminal correlation does not match")


SnapshotCapture = Callable[[str], SnapshotEnvelope]
SnapshotAddress = Callable[[SnapshotEnvelope], str]
SnapshotRemember = Callable[[SnapshotEnvelope, str], None]
SnapshotResolve = Callable[[str, str], SnapshotEnvelope | None]
SnapshotRestore = Callable[[str, str, SnapshotEnvelope], SnapshotRestoreResult]
SnapshotCompletion = Callable[[SnapshotOperationResult], None]


@dataclass(frozen=True, slots=True)
class SnapshotControlHooks:
    capture: SnapshotCapture
    address: SnapshotAddress
    remember: SnapshotRemember
    resolve: SnapshotResolve
    restore: SnapshotRestore

    def __post_init__(self) -> None:
        if not all(
            callable(value)
            for value in (
                self.capture,
                self.address,
                self.remember,
                self.resolve,
                self.restore,
            )
        ):
            raise TypeError("snapshot control hooks must be callable")


@dataclass(slots=True)
class _Token:
    cancelled: Event
    committed: Event
    reason: str = ""


class SnapshotControlService:
    """Capture on the writer, persist on a worker, and restore on the writer."""

    def __init__(
        self,
        queue: RuntimeQueue,
        store: SnapshotStore | None,
        hooks: SnapshotControlHooks,
        executor: ThreadExecutor | None = None,
    ) -> None:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("snapshot control service requires a RuntimeQueue")
        if store is not None and not isinstance(store, SnapshotStore):
            raise TypeError("snapshot control service store has the wrong type")
        if not isinstance(hooks, SnapshotControlHooks):
            raise TypeError("snapshot control service hooks have the wrong type")
        if executor is not None and not isinstance(executor, ThreadExecutor):
            raise TypeError("snapshot control executor has the wrong type")
        self._queue = queue
        self._store = store
        self._hooks = hooks
        self._executor = executor or ThreadExecutor(1, 32)
        self._owns_executor = executor is None
        self._lock = Lock()
        self._active: dict[str, _Token] = {}
        self._closed = False

    @staticmethod
    def _failed(correlation_id: str, error: object) -> SnapshotOperationResult:
        return SnapshotOperationResult(
            "failed",
            correlation_id,
            diagnostic=_diagnostic(error, "snapshot operation failed"),
        )

    def _cancelled(self, correlation_id: str, token: _Token) -> SnapshotOperationResult:
        with self._lock:
            reason = token.reason
        return SnapshotOperationResult(
            "cancelled",
            correlation_id,
            diagnostic=_diagnostic(reason, "snapshot operation cancelled"),
        )

    def _reserve(self, correlation_id: str) -> tuple[_Token | None, SnapshotStart]:
        probe = SnapshotStart(correlation_id)
        with self._lock:
            if self._closed:
                return None, SnapshotStart(
                    correlation_id,
                    self._failed(correlation_id, "snapshot service is closed"),
                )
            if correlation_id in self._active:
                raise ValueError("snapshot correlation id is already active")
            token = _Token(Event(), Event())
            self._active[correlation_id] = token
        return token, probe

    def _retire(self, correlation_id: str, token: _Token) -> bool:
        with self._lock:
            if self._active.get(correlation_id) is not token:
                return False
            del self._active[correlation_id]
            return True

    def _complete(
        self,
        correlation_id: str,
        token: _Token,
        completion: SnapshotCompletion,
        terminal: SnapshotOperationResult,
    ) -> None:
        if self._retire(correlation_id, token):
            completion(terminal)

    def capture(
        self,
        target: str,
        correlation_id: str,
        completion: SnapshotCompletion,
    ) -> SnapshotStart:
        target = _text(target, "snapshot target")
        correlation_id = _text(correlation_id, "snapshot correlation id", 256)
        if not callable(completion):
            raise TypeError("snapshot completion must be callable")
        token, start = self._reserve(correlation_id)
        if token is None:
            return start
        try:
            if self._store is None or not self._store.active:
                raise RuntimeError("snapshot persistence is unavailable")
            snapshot = self._hooks.capture(target)
            if not isinstance(snapshot, SnapshotEnvelope):
                raise TypeError("snapshot capture hook returned the wrong type")
            address = SnapshotReference(self._hooks.address(snapshot)).snapshot_address
        except Exception as error:
            self._retire(correlation_id, token)
            return SnapshotStart(correlation_id, self._failed(correlation_id, error))

        def run() -> None:
            if token.cancelled.is_set():
                self._complete(
                    correlation_id,
                    token,
                    completion,
                    self._cancelled(correlation_id, token),
                )
                return
            try:
                assert self._store is not None
                write = self._store.write(snapshot)
                if not write.written:
                    message = (
                        write.diagnostics[-1].message
                        if write.diagnostics
                        else "snapshot write failed"
                    )
                    raise RuntimeError(message)
            except Exception as error:
                self._complete(
                    correlation_id,
                    token,
                    completion,
                    self._failed(correlation_id, error),
                )
                return
            token.committed.set()

            def finish() -> None:
                with self._lock:
                    closed = self._closed
                if closed:
                    self._complete(
                        correlation_id,
                        token,
                        completion,
                        self._cancelled(correlation_id, token),
                    )
                    return
                try:
                    self._hooks.remember(snapshot, target)
                    terminal = SnapshotOperationResult(
                        "completed",
                        correlation_id,
                        SnapshotReference(address).to_json(),
                    )
                except Exception as error:
                    terminal = self._failed(correlation_id, error)
                self._complete(correlation_id, token, completion, terminal)

            if self._queue.post(Message(Lane.PROVIDER, finish)) is PostResult.REJECTED:
                self._complete(
                    correlation_id,
                    token,
                    completion,
                    self._failed(correlation_id, "snapshot completion queue is full"),
                )

        if not self._executor.try_submit(run):
            self._retire(correlation_id, token)
            return SnapshotStart(
                correlation_id,
                self._failed(correlation_id, "snapshot worker queue is full"),
            )
        return start

    def restore(
        self,
        target: str,
        snapshot_address: str,
        correlation_id: str,
        completion: SnapshotCompletion,
    ) -> SnapshotStart:
        target = _text(target, "snapshot target")
        snapshot_address = _snapshot_address(snapshot_address)
        correlation_id = _text(correlation_id, "snapshot correlation id", 256)
        if not callable(completion):
            raise TypeError("snapshot completion must be callable")
        token, start = self._reserve(correlation_id)
        if token is None:
            return start
        try:
            snapshot = self._hooks.resolve(target, snapshot_address)
        except Exception as error:
            self._retire(correlation_id, token)
            return SnapshotStart(correlation_id, self._failed(correlation_id, error))
        if snapshot is None:
            self._retire(correlation_id, token)
            return SnapshotStart(
                correlation_id,
                self._failed(
                    correlation_id,
                    "snapshot address is not retained for this target",
                ),
            )

        def run() -> None:
            try:
                if token.cancelled.is_set():
                    self._complete(
                        correlation_id,
                        token,
                        completion,
                        self._cancelled(correlation_id, token),
                    )
                    return
                validated = decode_snapshot(
                    encode_snapshot(snapshot), expected_app=snapshot.app
                )
            except Exception as error:
                self._complete(
                    correlation_id,
                    token,
                    completion,
                    self._failed(correlation_id, error),
                )
                return

            def finish() -> None:
                if token.cancelled.is_set():
                    self._complete(
                        correlation_id,
                        token,
                        completion,
                        self._cancelled(correlation_id, token),
                    )
                    return
                with self._lock:
                    closed = self._closed
                if closed:
                    self._complete(
                        correlation_id,
                        token,
                        completion,
                        self._cancelled(correlation_id, token),
                    )
                    return
                token.committed.set()
                try:
                    result = self._hooks.restore(target, snapshot_address, validated)
                    if not isinstance(result, SnapshotRestoreResult):
                        raise TypeError("snapshot restore hook returned the wrong type")
                    terminal = SnapshotOperationResult(
                        "completed",
                        correlation_id,
                        cast(dict[str, JsonValue], result.to_json()),
                    )
                except Exception as error:
                    terminal = self._failed(correlation_id, error)
                self._complete(correlation_id, token, completion, terminal)

            if self._queue.post(Message(Lane.PROVIDER, finish)) is PostResult.REJECTED:
                self._complete(
                    correlation_id,
                    token,
                    completion,
                    self._failed(correlation_id, "snapshot restore queue is full"),
                )

        if not self._executor.try_submit(run):
            self._retire(correlation_id, token)
            return SnapshotStart(
                correlation_id,
                self._failed(correlation_id, "snapshot worker queue is full"),
            )
        return start

    def cancel(self, correlation_id: str, reason: str = "") -> bool:
        with self._lock:
            token = self._active.get(correlation_id)
            if token is None or token.committed.is_set():
                return False
            token.reason = _diagnostic(reason, "snapshot operation cancelled")
            token.cancelled.set()
            return True

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            tokens = tuple(self._active.values())
            for token in tokens:
                if not token.committed.is_set():
                    token.reason = "snapshot service closed"
                    token.cancelled.set()
        if self._owns_executor:
            self._executor.shutdown()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


__all__ = [
    "SnapshotControlHooks",
    "SnapshotControlService",
    "SnapshotOperationResult",
    "SnapshotReference",
    "SnapshotRestoreResult",
    "SnapshotStart",
]

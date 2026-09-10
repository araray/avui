"""Bounded off-writer file read and tail providers (AVUI-DAT-010/013/023)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from enum import Enum
import os
import threading
import time
from typing import BinaryIO, cast

from avui.errors import ArgumentError
from avui.i18n import Argument
from avui.runtime import BlockingWorkRejectedError, Lane, Message, PostResult
from avui.secrets import (
    SecretError,
    SecretProvider,
    SecretResolutionFailure,
    SecretResolutionLimits,
    SecretResolver,
)

from .buffers import (
    DEFAULT_RECORD_CAPACITY,
    EvictionPolicy,
    IngestResult,
    RecordBuffer,
)
from .command_stream import (
    StreamBatch,
    StreamBatcher,
    StreamBufferSnapshot,
)
from .execution import ProcessCancellation
from .messages import translate
from .models import JsonObject
from .parsers import (
    DEFAULT_MAX_PARSE_BYTES,
    MAX_PARSE_BYTES,
    ParserPipeline,
    ParserSpec,
)
from .provider import (
    CoalesceMode,
    OverlapPolicy,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
    ProviderRefreshResult,
    ProviderState,
)
from .redaction import RedactionPolicy, Redactor


DEFAULT_MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 2**31 - 1
FILE_READ_CHUNK_BYTES = 64 * 1024
DEFAULT_TAIL_INTERVAL_MS = 1_000


def _file_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


class FileMode(str, Enum):
    READ = "read"
    TAIL = "tail"


@dataclass(frozen=True, slots=True)
class FileSpec:
    path: str
    mode: FileMode = FileMode.READ
    max_bytes: int = DEFAULT_MAX_FILE_BYTES
    parser: ParserSpec = ParserSpec()
    encoding: str = "utf-8"
    errors: str = "replace"
    tab_width: int = 8
    max_parse_bytes: int = DEFAULT_MAX_PARSE_BYTES
    max_parallel: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path or "\x00" in self.path:
            raise _file_argument(
                "file path must be non-empty NUL-free text",
                "path",
                "avui.data.FileSpec",
            )
        if not isinstance(self.mode, FileMode):
            raise _file_argument(
                "file mode must be a FileMode", "mode", "avui.data.FileSpec"
            )
        if type(self.max_bytes) is not int or not 1 <= self.max_bytes <= MAX_FILE_BYTES:
            raise _file_argument(
                f"file max_bytes must be in range 1..{MAX_FILE_BYTES}",
                "max_bytes",
                "avui.data.FileSpec",
                context={"minimum": 1, "maximum": MAX_FILE_BYTES},
            )
        if not isinstance(self.parser, ParserSpec):
            raise _file_argument(
                "file parser must be a ParserSpec", "parser", "avui.data.FileSpec"
            )
        if not isinstance(self.encoding, str) or not self.encoding:
            raise _file_argument(
                "file encoding must be non-empty text",
                "encoding",
                "avui.data.FileSpec",
            )
        if not isinstance(self.errors, str) or self.errors not in {
            "strict",
            "replace",
            "ignore",
        }:
            raise _file_argument(
                "file errors must be strict, replace, or ignore",
                "errors",
                "avui.data.FileSpec",
            )
        if type(self.tab_width) is not int or not 0 <= self.tab_width <= 255:
            raise _file_argument(
                "file tab_width must be in range 0..255",
                "tab_width",
                "avui.data.FileSpec",
                context={"minimum": 0, "maximum": 255},
            )
        if (
            type(self.max_parse_bytes) is not int
            or not 1 <= self.max_parse_bytes <= MAX_PARSE_BYTES
        ):
            raise _file_argument(
                f"file max_parse_bytes must be in range 1..{MAX_PARSE_BYTES}",
                "max_parse_bytes",
                "avui.data.FileSpec",
                context={"minimum": 1, "maximum": MAX_PARSE_BYTES},
            )
        if self.max_parallel is not None and (
            type(self.max_parallel) is not int or self.max_parallel <= 0
        ):
            raise _file_argument(
                "file max_parallel must be positive or None",
                "max_parallel",
                "avui.data.FileSpec",
                context={"minimum": 1},
            )
        # Declaration-time codec/parser validation; the state is intentionally
        # discarded because each read or tail generation owns a fresh pipeline.
        try:
            _new_pipeline(self)
        except (LookupError, TypeError, ValueError) as error:
            raise _file_argument(
                f"file parser or codec configuration is invalid: {error}",
                "parser/encoding/errors",
                "avui.data.FileSpec",
            ) from error


@dataclass(frozen=True, slots=True)
class FileSweepFacts:
    path: str
    offset_before: int = 0
    bytes_read: int = 0
    rotated: bool = False
    truncated: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path:
            raise _file_argument(
                "file sweep path must be non-empty",
                "path",
                "avui.data.FileSweepFacts",
            )
        for name in ("offset_before", "bytes_read"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _file_argument(
                    f"file sweep {name} must be non-negative",
                    name,
                    "avui.data.FileSweepFacts",
                    context={"minimum": 0},
                )
        if type(self.rotated) is not bool or type(self.truncated) is not bool:
            parameter = "rotated" if type(self.rotated) is not bool else "truncated"
            raise _file_argument(
                "file sweep flags must be boolean",
                parameter,
                "avui.data.FileSweepFacts",
            )


@dataclass(frozen=True, slots=True)
class FileStreamBatch:
    batch: StreamBatch
    facts: FileSweepFacts

    def __post_init__(self) -> None:
        if not isinstance(self.batch, StreamBatch):
            raise _file_argument(
                "file stream batch must contain a StreamBatch",
                "batch",
                "avui.data.FileStreamBatch",
            )
        if not isinstance(self.facts, FileSweepFacts):
            raise _file_argument(
                "file stream batch facts must be typed",
                "facts",
                "avui.data.FileStreamBatch",
            )


FileBatchSink = Callable[[FileStreamBatch], None]


@dataclass(frozen=True, slots=True)
class FileRunResult:
    poll: PollResult | None = None
    cancelled: bool = False
    facts: FileSweepFacts | None = None

    def __post_init__(self) -> None:
        if self.poll is not None and not isinstance(self.poll, PollResult):
            raise _file_argument(
                "file run poll must be typed or None",
                "poll",
                "avui.data.FileRunResult",
            )
        if type(self.cancelled) is not bool:
            raise _file_argument(
                "file run cancellation flag must be boolean",
                "cancelled",
                "avui.data.FileRunResult",
            )
        if self.facts is not None and not isinstance(self.facts, FileSweepFacts):
            raise _file_argument(
                "file run facts must be typed or None",
                "facts",
                "avui.data.FileRunResult",
            )


def _new_pipeline(spec: FileSpec) -> ParserPipeline:
    return ParserPipeline(
        spec.parser,
        encoding=spec.encoding,
        errors=spec.errors,
        tab_width=spec.tab_width,
        max_bytes=spec.max_parse_bytes,
    )


def _failure(error: str, metadata: dict[str, object]) -> PollResult:
    result = PollResult.failure(error)
    result.metadata.update(metadata)
    return result


def _path_failure(path: str, error: BaseException) -> PollResult:
    reason = "filesystem operation failed"
    if isinstance(error, OSError) and error.errno is not None:
        try:
            reason = os.strerror(error.errno)
        except ValueError:
            pass
    return _failure(f"cannot open {path!r}: {reason}", {"path": path})


def _resolve_path(
    spec: FileSpec,
    secret_provider: SecretProvider | None,
    secret_limits: SecretResolutionLimits,
) -> tuple[str, tuple[str, ...], PollResult | None]:
    resolver = SecretResolver(secret_provider, secret_limits)
    try:
        path = resolver.resolve_text(spec.path)
    except SecretResolutionFailure as error:
        kind = (
            SecretError.INTERNAL
            if error.detail.kind is SecretError.NONE
            else error.detail.kind
        )
        return (
            "",
            (),
            _failure(
                str(error),
                {"path": spec.path, "secret_error": kind.value},
            ),
        )
    if not path or "\x00" in path:
        return (
            "",
            (),
            _failure(
                "resolved file path is empty or invalid",
                {"path": spec.path},
            ),
        )
    return path, resolver.resolved_values, None


def _redactor(values: tuple[str, ...]) -> Redactor:
    return Redactor(RedactionPolicy(secret_values=values))


def _redact_records(
    records: tuple[JsonObject, ...] | list[JsonObject], redactor: Redactor
) -> list[JsonObject]:
    output: list[JsonObject] = []
    for record in records:
        value = redactor.redact_explicit(record)
        if not isinstance(value, dict):
            raise AssertionError("file record redaction changed object shape")
        output.append(value)
    return output


def _parse_metadata(
    *, skipped: int, short_rows: int, path: str, bytes_read: int
) -> dict[str, object]:
    metadata: dict[str, object] = {"path": path, "bytes": bytes_read}
    if skipped:
        metadata["skipped"] = skipped
    if short_rows:
        metadata["short_rows"] = short_rows
    return metadata


def run_file_read(
    spec: FileSpec,
    *,
    cancellation: ProcessCancellation | None = None,
    secret_provider: SecretProvider | None = None,
    secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
) -> FileRunResult:
    """Perform one bounded, parsed whole-file snapshot on the caller's worker."""

    if not isinstance(spec, FileSpec) or spec.mode is not FileMode.READ:
        raise _file_argument(
            "run_file_read requires a read-mode FileSpec",
            "spec",
            "avui.data.run_file_read",
        )
    token = ProcessCancellation() if cancellation is None else cancellation
    if not isinstance(token, ProcessCancellation):
        raise _file_argument(
            "file cancellation token has the wrong type",
            "cancellation",
            "avui.data.run_file_read",
            context={"path": spec.path},
        )
    if secret_provider is not None and not isinstance(secret_provider, SecretProvider):
        raise _file_argument(
            "file secret service has the wrong type",
            "secret_provider",
            "avui.data.run_file_read",
            context={"path": spec.path},
        )
    if not isinstance(secret_limits, SecretResolutionLimits):
        raise _file_argument(
            "file secret limits have the wrong type",
            "secret_limits",
            "avui.data.run_file_read",
            context={"path": spec.path},
        )
    if token.requested:
        return FileRunResult(cancelled=True)
    path, values, failure = _resolve_path(spec, secret_provider, secret_limits)
    if failure is not None:
        return FileRunResult(failure)
    selected_redactor = _redactor(values)
    pipeline = _new_pipeline(spec)
    records: list[JsonObject] = []
    bytes_read = 0
    try:
        with open(path, "rb", buffering=0) as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > spec.max_bytes:
                return FileRunResult(
                    _failure(
                        f"file {spec.path!r} size {size} exceeds max_bytes "
                        f"{spec.max_bytes}",
                        {
                            "path": spec.path,
                            "bytes": size,
                            "truncated": True,
                        },
                    )
                )
            while True:
                if token.requested:
                    return FileRunResult(cancelled=True)
                room = spec.max_bytes - bytes_read
                chunk = stream.read(min(FILE_READ_CHUNK_BYTES, room + 1))
                if not chunk:
                    break
                bytes_read += len(chunk)
                if bytes_read > spec.max_bytes:
                    return FileRunResult(
                        _failure(
                            f"file {spec.path!r} exceeds max_bytes {spec.max_bytes}",
                            {
                                "path": spec.path,
                                "bytes": bytes_read,
                                "truncated": True,
                            },
                        )
                    )
                pipeline.feed_bytes(chunk)
                records.extend(
                    _redact_records(pipeline.take_records(), selected_redactor)
                )
                if pipeline.parser.run_error:
                    break
    except (OSError, ValueError) as error:
        return FileRunResult(_path_failure(spec.path, error))
    outcome = pipeline.finish()
    records.extend(_redact_records(outcome.records, selected_redactor))
    metadata = _parse_metadata(
        skipped=outcome.skipped,
        short_rows=outcome.short_rows,
        path=spec.path,
        bytes_read=bytes_read,
    )
    facts = FileSweepFacts(spec.path, bytes_read=bytes_read)
    if outcome.run_error:
        return FileRunResult(
            PollResult(
                ok=False,
                error=selected_redactor.redact_text(outcome.error),
                malformed=outcome.malformed,
                metadata=metadata,
            ),
            facts=facts,
        )
    return FileRunResult(
        PollResult(
            value=records,
            replace=True,
            malformed=outcome.malformed,
            metadata=metadata,
        ),
        facts=facts,
    )


class FileTailCursor:
    """One generation's identity, offset, and incremental parser state."""

    def __init__(self, spec: FileSpec) -> None:
        if not isinstance(spec, FileSpec) or spec.mode is not FileMode.TAIL:
            raise _file_argument(
                "file tail cursor requires a tail-mode FileSpec",
                "spec",
                "avui.data.FileTailCursor",
            )
        self._spec = spec
        self._pipeline = _new_pipeline(spec)
        self._counted_malformed = 0
        self._counted_skipped = 0
        self._counted_short_rows = 0
        self._offset = 0
        self._device = 0
        self._inode = 0
        self._identity_known = False
        self._redaction_values: tuple[str, ...] = ()
        self._lock = threading.Lock()

    @property
    def offset(self) -> int:
        return self._offset

    @property
    def identity_known(self) -> bool:
        return self._identity_known

    def _reset_pipeline(self) -> None:
        self._pipeline = _new_pipeline(self._spec)
        self._counted_malformed = 0
        self._counted_skipped = 0
        self._counted_short_rows = 0

    def _drain(self, batcher: StreamBatcher, redactor: Redactor, now_ms: int) -> None:
        records = _redact_records(self._pipeline.take_records(), redactor)
        parser = self._pipeline.parser
        malformed = parser.malformed - self._counted_malformed
        skipped = parser.skipped - self._counted_skipped
        short_rows = parser.short_rows - self._counted_short_rows
        self._counted_malformed = parser.malformed
        self._counted_skipped = parser.skipped
        self._counted_short_rows = parser.short_rows
        batcher.feed(
            records,
            now_ms,
            malformed=malformed,
            skipped=skipped,
            short_rows=short_rows,
        )
        if (records or malformed or skipped or short_rows) and not parser.run_error:
            self._pipeline.checkpoint_stream_progress()

    def _finish_identity(
        self, batcher: StreamBatcher, redactor: Redactor, now_ms: int
    ) -> str:
        outcome = self._pipeline.finish()
        records = _redact_records(outcome.records, redactor)
        batcher.feed(
            records,
            now_ms,
            malformed=outcome.malformed - self._counted_malformed,
            skipped=outcome.skipped - self._counted_skipped,
            short_rows=outcome.short_rows - self._counted_short_rows,
        )
        error = outcome.error if outcome.run_error else ""
        self._reset_pipeline()
        return error

    def sweep(
        self,
        batch_sink: FileBatchSink,
        *,
        cancellation: ProcessCancellation | None = None,
        secret_provider: SecretProvider | None = None,
        secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
        now_ms: Callable[[], int],
    ) -> FileRunResult:
        if not callable(batch_sink):
            raise _file_argument(
                "file tail batch sink must be callable",
                "batch_sink",
                "avui.data.FileTailCursor.sweep",
                context={"path": self._spec.path},
            )
        if not callable(now_ms):
            raise _file_argument(
                "file tail clock must be callable",
                "now_ms",
                "avui.data.FileTailCursor.sweep",
                context={"path": self._spec.path},
            )
        token = ProcessCancellation() if cancellation is None else cancellation
        if not isinstance(token, ProcessCancellation):
            raise _file_argument(
                "file cancellation token has the wrong type",
                "cancellation",
                "avui.data.FileTailCursor.sweep",
                context={"path": self._spec.path},
            )
        if secret_provider is not None and not isinstance(
            secret_provider, SecretProvider
        ):
            raise _file_argument(
                "file secret service has the wrong type",
                "secret_provider",
                "avui.data.FileTailCursor.sweep",
                context={"path": self._spec.path},
            )
        if not isinstance(secret_limits, SecretResolutionLimits):
            raise _file_argument(
                "file secret limits have the wrong type",
                "secret_limits",
                "avui.data.FileTailCursor.sweep",
                context={"path": self._spec.path},
            )
        if not self._lock.acquire(blocking=False):
            return FileRunResult(PollResult.failure("file tail sweep overlapped"))
        try:
            return self._sweep_locked(
                batch_sink,
                token,
                secret_provider,
                secret_limits,
                now_ms,
            )
        finally:
            self._lock.release()

    def _sweep_locked(
        self,
        batch_sink: FileBatchSink,
        token: ProcessCancellation,
        secret_provider: SecretProvider | None,
        secret_limits: SecretResolutionLimits,
        now_ms: Callable[[], int],
    ) -> FileRunResult:
        if token.requested:
            return FileRunResult(cancelled=True)
        path, values, failure = _resolve_path(
            self._spec, secret_provider, secret_limits
        )
        if failure is not None:
            return FileRunResult(failure)
        try:
            stream: BinaryIO = open(path, "rb", buffering=0)
        except (OSError, ValueError) as error:
            return FileRunResult(_path_failure(self._spec.path, error))
        with stream:
            try:
                stat_result = os.fstat(stream.fileno())
                size = max(0, stat_result.st_size)
            except OSError as error:
                return FileRunResult(_path_failure(self._spec.path, error))
            device = int(stat_result.st_dev)
            inode = int(stat_result.st_ino)
            rotated = self._identity_known and (
                self._device != device or self._inode != inode
            )
            rotated = rotated or (self._identity_known and size < self._offset)
            offset_before = 0 if rotated else self._offset
            wanted = max(0, size - offset_before)
            grant = min(wanted, self._spec.max_bytes)
            truncated = wanted > grant
            bytes_read = 0

            current_values = tuple(dict.fromkeys((*self._redaction_values, *values)))
            old_redactor = _redactor(self._redaction_values)
            current_redactor = _redactor(current_values)
            facts = FileSweepFacts(
                self._spec.path,
                offset_before,
                bytes_read,
                rotated,
                truncated,
            )

            def emit(batch: StreamBatch) -> None:
                live_facts = replace(facts, bytes_read=bytes_read)
                batch_sink(FileStreamBatch(batch, live_facts))

            batcher = StreamBatcher(emit)
            parse_error = ""
            try:
                selected_now = now_ms()
                if type(selected_now) is not int or selected_now < 0:
                    raise _file_argument(
                        "file tail clock returned invalid monotonic ms",
                        "now_ms",
                        "avui.data.FileTailCursor.sweep",
                        context={"path": self._spec.path},
                    )
                if rotated:
                    parse_error = self._finish_identity(
                        batcher, old_redactor, selected_now
                    )
                    self._offset = 0
                    self._redaction_values = values
                    current_values = values
                    current_redactor = _redactor(current_values)
                elif not self._identity_known:
                    self._redaction_values = values
                    current_values = values
                    current_redactor = _redactor(current_values)
                else:
                    self._redaction_values = current_values
                self._device = device
                self._inode = inode
                self._identity_known = True

                stream.seek(self._offset)
                remaining = grant
                while remaining > 0:
                    if token.requested:
                        return FileRunResult(cancelled=True)
                    chunk = stream.read(min(FILE_READ_CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    read_count = len(chunk)
                    bytes_read += read_count
                    remaining -= read_count
                    self._offset += read_count
                    self._pipeline.feed_bytes(chunk)
                    selected_now = now_ms()
                    if type(selected_now) is not int or selected_now < 0:
                        raise _file_argument(
                            "file tail clock returned invalid monotonic ms",
                            "now_ms",
                            "avui.data.FileTailCursor.sweep",
                            context={"path": self._spec.path},
                        )
                    self._drain(batcher, current_redactor, selected_now)
                    if self._pipeline.parser.run_error:
                        parse_error = self._pipeline.parser.error
                        self._reset_pipeline()
                        break
                selected_now = now_ms()
                if type(selected_now) is not int or selected_now < 0:
                    raise _file_argument(
                        "file tail clock returned invalid monotonic ms",
                        "now_ms",
                        "avui.data.FileTailCursor.sweep",
                        context={"path": self._spec.path},
                    )
                batcher.finish(selected_now)
            except BaseException:
                token.request()
                return FileRunResult(
                    PollResult.failure(
                        "file tail batch/parser callback failed: internal"
                    )
                )
        final_facts = replace(facts, bytes_read=bytes_read)
        if token.requested:
            return FileRunResult(cancelled=True, facts=final_facts)
        if parse_error:
            return FileRunResult(
                _failure(
                    current_redactor.redact_text(parse_error),
                    {
                        "path": self._spec.path,
                        "offset_before": offset_before,
                        "bytes": bytes_read,
                        "rotated": rotated,
                        "truncated": truncated,
                    },
                ),
                facts=final_facts,
            )
        return FileRunResult(
            PollResult(no_sample=True),
            facts=final_facts,
        )


FileWork = Callable[[], FileRunResult]


@dataclass(frozen=True, slots=True)
class FileTask:
    future: Future[FileRunResult]
    cancellation: ProcessCancellation

    def __post_init__(self) -> None:
        if not isinstance(self.future, Future):
            raise _file_argument(
                "file task future must be typed",
                "future",
                "avui.data.FileTask",
            )
        if not isinstance(self.cancellation, ProcessCancellation):
            raise _file_argument(
                "file task cancellation must be typed",
                "cancellation",
                "avui.data.FileTask",
            )

    def cancel(self) -> None:
        self.cancellation.request()


class FileExecutor:
    """Dedicated bounded pool for blocking filesystem and parser work."""

    def __init__(
        self,
        max_workers: int | None = None,
        max_pending: int | None = None,
    ) -> None:
        if max_workers is not None and (
            type(max_workers) is not int or max_workers <= 0
        ):
            raise _file_argument(
                "file executor max_workers must be positive",
                "max_workers",
                "avui.data.FileExecutor",
                context={"minimum": 1},
            )
        workers = (
            min(32, max(1, (os.cpu_count() or 1) * 2))
            if max_workers is None
            else max_workers
        )
        if max_pending is not None and (
            type(max_pending) is not int or max_pending < workers
        ):
            raise _file_argument(
                "file executor max_pending must cover all workers",
                "max_pending",
                "avui.data.FileExecutor",
                context={"minimum": workers},
            )
        pending = workers * 4 if max_pending is None else max_pending
        self.max_workers = workers
        self.max_pending = pending
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="avui-file"
        )
        self._capacity = threading.BoundedSemaphore(pending)
        self._lock = threading.RLock()
        self._active: dict[Future[FileRunResult], ProcessCancellation] = {}
        self._shutdown = False

    def submit(
        self,
        work: FileWork,
        cancellation: ProcessCancellation | None = None,
    ) -> FileTask | None:
        if not callable(work):
            raise _file_argument(
                "file executor work must be callable",
                "work",
                "avui.data.FileExecutor.submit",
            )
        if cancellation is not None and not isinstance(
            cancellation, ProcessCancellation
        ):
            raise _file_argument(
                "file executor cancellation must be typed",
                "cancellation",
                "avui.data.FileExecutor.submit",
            )
        if not self._capacity.acquire(blocking=False):
            return None
        token = ProcessCancellation() if cancellation is None else cancellation
        with self._lock:
            if self._shutdown:
                self._capacity.release()
                return None
            try:
                future = self._pool.submit(work)
            except RuntimeError:
                self._capacity.release()
                return None
            self._active[future] = token

        def completed(selected: Future[FileRunResult]) -> None:
            with self._lock:
                self._active.pop(selected, None)
            self._capacity.release()

        future.add_done_callback(completed)
        return FileTask(future, token)

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._active)

    def shutdown(self, *, wait: bool = True, cancel: bool = True) -> None:
        if type(wait) is not bool or type(cancel) is not bool:
            parameter = "wait" if type(wait) is not bool else "cancel"
            raise _file_argument(
                "file executor shutdown flags must be boolean",
                parameter,
                "avui.data.FileExecutor.shutdown",
            )
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            tokens = tuple(self._active.values())
        if cancel:
            for token in tokens:
                token.request()
        self._pool.shutdown(wait=wait, cancel_futures=True)


@dataclass(frozen=True, slots=True)
class FileProviderCounters:
    sweeps: int = 0
    bytes_read: int = 0
    records: int = 0
    batches: int = 0
    rotations: int = 0
    truncated_sweeps: int = 0
    skipped: int = 0
    queued: int = 0
    collapsed: int = 0
    killed_overlap: int = 0
    executor_rejected: int = 0
    queue_rejected: int = 0
    timed_out: int = 0
    late_discarded: int = 0
    active: int = 0

    def __post_init__(self) -> None:
        for name in (
            "sweeps",
            "bytes_read",
            "records",
            "batches",
            "rotations",
            "truncated_sweeps",
            "skipped",
            "queued",
            "collapsed",
            "killed_overlap",
            "executor_rejected",
            "queue_rejected",
            "timed_out",
            "late_discarded",
            "active",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _file_argument(
                    f"file provider counter {name} must be non-negative",
                    name,
                    "avui.data.FileProviderCounters",
                    context={"minimum": 0},
                )

    def to_json(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class _AsyncFileTask:
    future: asyncio.Task[FileRunResult]
    cancellation: ProcessCancellation

    def cancel(self) -> None:
        self.cancellation.request()
        self.future.cancel()


@dataclass(frozen=True, slots=True)
class _FileRunState:
    task: FileTask | _AsyncFileTask
    generation: int
    timeout_timer: int | asyncio.TimerHandle


_DEFAULT_FILE_EXECUTOR_LOCK = threading.Lock()
_DEFAULT_FILE_EXECUTOR: FileExecutor | None = None


def default_file_executor() -> FileExecutor:
    global _DEFAULT_FILE_EXECUTOR
    with _DEFAULT_FILE_EXECUTOR_LOCK:
        if _DEFAULT_FILE_EXECUTOR is None:
            _DEFAULT_FILE_EXECUTOR = FileExecutor()
        return _DEFAULT_FILE_EXECUTOR


def _steady_ms() -> int:
    return time.monotonic_ns() // 1_000_000


class FileProvider(Provider):
    """Whole-file snapshots or parsed append tails, always off the writer."""

    def __init__(
        self,
        config: ProviderConfig,
        spec: FileSpec,
        *,
        executor: FileExecutor | None = None,
        buffer_capacity: int = DEFAULT_RECORD_CAPACITY,
        eviction: EvictionPolicy = EvictionPolicy.DROP_OLDEST,
        secret_provider: SecretProvider | None = None,
        secret_limits: SecretResolutionLimits = SecretResolutionLimits(),
        now_ms: Callable[[], int] = _steady_ms,
    ) -> None:
        if not isinstance(config, ProviderConfig):
            raise _file_argument(
                "file provider requires a ProviderConfig",
                "config",
                "avui.data.FileProvider",
            )
        if not isinstance(spec, FileSpec):
            raise _file_argument(
                "file provider requires a FileSpec",
                "spec",
                "avui.data.FileProvider",
                context={"provider_id": config.id},
            )
        if executor is not None and not isinstance(executor, FileExecutor):
            raise _file_argument(
                "file provider executor has the wrong type",
                "executor",
                "avui.data.FileProvider",
                context={"provider_id": config.id, "path": spec.path},
            )
        if secret_provider is not None and not isinstance(
            secret_provider, SecretProvider
        ):
            raise _file_argument(
                "file provider secret service has the wrong type",
                "secret_provider",
                "avui.data.FileProvider",
                context={"provider_id": config.id, "path": spec.path},
            )
        if not isinstance(secret_limits, SecretResolutionLimits):
            raise _file_argument(
                "file provider secret limits have the wrong type",
                "secret_limits",
                "avui.data.FileProvider",
                context={"provider_id": config.id, "path": spec.path},
            )
        if not callable(now_ms):
            raise _file_argument(
                "file provider clock must be callable",
                "now_ms",
                "avui.data.FileProvider",
                context={"provider_id": config.id, "path": spec.path},
            )
        if config.overlap is OverlapPolicy.PARALLEL and spec.max_parallel is None:
            raise ProviderError(
                ProviderState.CREATED,
                "configure parallel file overlap without max_parallel",
                config.id,
            )
        if spec.mode is FileMode.TAIL and config.interval_ms is None:
            config = replace(config, interval_ms=DEFAULT_TAIL_INTERVAL_MS)
        coalesce = config.coalesce
        if spec.mode is FileMode.TAIL and coalesce is CoalesceMode.LATEST_VALUE:
            coalesce = CoalesceMode.APPEND_CONCAT
        super().__init__(
            replace(
                config,
                mode=(
                    ProviderMode.PULL
                    if spec.mode is FileMode.READ
                    else ProviderMode.PUSH
                ),
                coalesce=(
                    CoalesceMode.LATEST_VALUE
                    if spec.mode is FileMode.READ
                    else coalesce
                ),
                default_merge=("replace" if spec.mode is FileMode.READ else "append"),
            )
        )
        self._spec = spec
        self._executor = executor
        self._async_worker = executor is None
        self._secret_provider = secret_provider
        self._secret_limits = secret_limits
        self._now_ms = now_ms
        self._buffer = RecordBuffer(buffer_capacity, eviction)
        self._condition = threading.Condition(threading.RLock())
        self._cursor = FileTailCursor(spec) if spec.mode is FileMode.TAIL else None
        self._generation = 0
        self._accepting_generation = 0
        self._runs: dict[int, _FileRunState] = {}
        self._superseded_runs: set[int] = set()
        self._next_run_id = 1
        self._tail_timer = 0
        self._loop_poll_timer: asyncio.TimerHandle | None = None
        self._loop_tail_timer: asyncio.TimerHandle | None = None
        self._queued_read = False
        self._flush_posted = False
        self._pending_malformed = 0
        self._pending_skipped = 0
        self._pending_short_rows = 0
        self._pending_offset: int | None = None
        self._pending_path = spec.path
        self._pending_bytes = 0
        self._pending_rotated = False
        self._pending_truncated = False
        self._file_counters = FileProviderCounters()
        self._flush_key = f"file-flush:{config.id}"
        self._completion_key = f"file-complete:{config.id}"

    @property
    def file_spec(self) -> FileSpec:
        return self._spec

    @property
    def file_counters(self) -> FileProviderCounters:
        with self._condition:
            return self._file_counters

    @property
    def buffer(self) -> StreamBufferSnapshot:
        with self._condition:
            return StreamBufferSnapshot(
                self._buffer.capacity,
                self._buffer.policy,
                self._buffer.records,
                self._buffer.dropped,
                self._buffer.ingested,
                self._buffer.summarized,
            )

    def self_scheduled(self) -> bool:
        return True

    def supports_manual_refresh(self) -> bool:
        return self._spec.mode is FileMode.READ

    def request_refresh(self) -> ProviderRefreshResult:
        if not self.supports_manual_refresh():
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.not_manually_refreshable",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
            ProviderState.FAILED,
        }:
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.refresh.invalid_state",
                    {
                        "provider": Argument.text(repr(self.id)),
                        "state": Argument.text(self.state.value),
                    },
                )
            )
        self._cancel_poll_timer()
        return self._run_read_due()

    def poll(self) -> PollResult:
        if self._spec.mode is not FileMode.READ:
            raise ProviderError(self.state, "poll push file tail", self.id)
        result = run_file_read(
            self._spec,
            secret_provider=self._secret_provider,
            secret_limits=self._secret_limits,
        )
        return result.poll or PollResult(no_sample=True)

    def on_start(self) -> None:
        self._generation += 1
        self._accepting_generation = self._generation
        self._queued_read = False
        if self._spec.mode is FileMode.TAIL:
            self._cursor = FileTailCursor(self._spec)
            interval = self.config.interval_ms
            assert interval is not None
            self._schedule_tail_due(interval)
        else:
            delay = 0 if self.config.run_on_start else self.config.initial_delay_ms
            self._schedule_read_due(delay)

    def on_stop(self) -> None:
        if self._loop_tail_timer is not None:
            self._cancel_loop_timer(self._loop_tail_timer)
            self._loop_tail_timer = None
        if self._tail_timer and self._context is not None:
            self.provider_scheduler.cancel(self._tail_timer)
            self._tail_timer = 0
        for run in tuple(self._runs.values()):
            run.task.cancel()
            self._cancel_run_timer(run.timeout_timer)
        discarded = len(self._runs)
        self._runs.clear()
        self._superseded_runs.clear()
        self._queued_read = False
        self._generation += 1
        with self._condition:
            self._accepting_generation = self._generation
            self._flush_posted = False
            self._clear_pending_locked()
            self._buffer.clear()
            self._file_counters = replace(
                self._file_counters,
                active=0,
                late_discarded=(self._file_counters.late_discarded + discarded),
            )
            self._condition.notify_all()

    def _cancel_poll_timer(self) -> None:
        if self._loop_poll_timer is not None:
            self._cancel_loop_timer(self._loop_poll_timer)
            self._loop_poll_timer = None
        if self._poll_timer and self._context is not None:
            self.provider_scheduler.cancel(self._poll_timer)
            self._poll_timer = 0

    def _cancel_run_timer(self, timer: int | asyncio.TimerHandle) -> None:
        if isinstance(timer, asyncio.TimerHandle):
            self._cancel_loop_timer(timer)
        elif timer and self._context is not None:
            self.provider_scheduler.cancel(timer)

    def _cancel_loop_timer(self, timer: asyncio.TimerHandle) -> None:
        context = self._context
        if context is not None and context._cancel_timer is not None:
            context._cancel_timer(timer)
        else:
            timer.cancel()

    def _schedule_run_timer(
        self,
        delay_ms: int,
        callback: Callable[[], None],
    ) -> int | asyncio.TimerHandle:
        context = self._context
        if context is not None and context._call_later is not None:
            return context._call_later(delay_ms / 1000, callback)
        return self.provider_scheduler.call_later(
            delay_ms,
            callback,
            self.provider_scope,
        )

    def _schedule_read_due(self, delay_ms: int) -> None:
        self._cancel_poll_timer()
        generation = self._generation

        def due() -> None:
            self._poll_timer = 0
            self._loop_poll_timer = None
            if generation == self._generation:
                self._run_read_due()

        context = self._context
        if context is not None and context._call_later is not None:
            self._loop_poll_timer = context._call_later(delay_ms / 1000, due)
        else:
            self._poll_timer = self.provider_scheduler.call_later(
                delay_ms, due, self.provider_scope
            )

    def _schedule_tail_due(self, delay_ms: int) -> None:
        if self._loop_tail_timer is not None:
            self._cancel_loop_timer(self._loop_tail_timer)
            self._loop_tail_timer = None
        if self._tail_timer and self._context is not None:
            self.provider_scheduler.cancel(self._tail_timer)
            self._tail_timer = 0
        generation = self._generation

        def due() -> None:
            self._tail_timer = 0
            self._loop_tail_timer = None
            if generation == self._generation:
                self._run_tail_due()

        context = self._context
        if context is not None and context._call_later is not None:
            self._loop_tail_timer = context._call_later(delay_ms / 1000, due)
        else:
            self._tail_timer = self.provider_scheduler.call_later(
                delay_ms, due, self.provider_scope
            )

    def _run_read_due(self) -> ProviderRefreshResult:
        if self.state is ProviderState.FAILED:
            self.note_probe_entered()
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
        }:
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.refresh.not_refreshable",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        self._increment_counter("polls")
        if self.config.interval_from_start and self.config.interval_ms is not None:
            self._schedule_read_due(self._jittered_interval_ms())
        active = self._current_runs()
        if active:
            policy = self.config.overlap
            if policy is OverlapPolicy.SKIP:
                self._bump("skipped")
                return ProviderRefreshResult.skipped(
                    translate(
                        "data.provider.refresh.skipped_overlap",
                        {"provider": Argument.text(repr(self.id))},
                    )
                )
            if policy is OverlapPolicy.QUEUE:
                if self._queued_read:
                    self._bump("collapsed")
                else:
                    self._queued_read = True
                    self._bump("queued")
                return ProviderRefreshResult.accepted(
                    translate(
                        "data.provider.refresh.queued_overlap",
                        {"provider": Argument.text(repr(self.id))},
                    )
                )
            if policy is OverlapPolicy.PARALLEL:
                assert self._spec.max_parallel is not None
                if len(active) >= self._spec.max_parallel:
                    self._bump("skipped")
                    return ProviderRefreshResult.skipped(
                        translate(
                            "data.provider.refresh.skipped_parallel_cap",
                            {"provider": Argument.text(repr(self.id))},
                        )
                    )
            elif policy is OverlapPolicy.KILL:
                for run_id, run in self._runs.items():
                    if run.generation != self._generation:
                        continue
                    self._superseded_runs.add(run_id)
                    run.task.cancel()
                    self._bump("killed_overlap")
        if self._start_run():
            return ProviderRefreshResult.accepted(
                translate(
                    "data.provider.refresh.accepted",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        return ProviderRefreshResult.failed(
            translate(
                "data.provider.refresh.rejected_executor",
                {"provider": Argument.text(repr(self.id))},
            )
        )

    def _run_tail_due(self) -> None:
        if self.state is ProviderState.FAILED:
            self.note_probe_entered()
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
        }:
            return
        self._increment_counter("polls")
        if self.config.interval_from_start:
            self._schedule_tail_due(self._jittered_interval_ms())
        if self._current_runs():
            self._bump("skipped")
            return
        self._start_run()

    def _start_run(self) -> bool:
        generation = self._generation
        token = ProcessCancellation()
        if self._spec.mode is FileMode.READ:

            def work() -> FileRunResult:
                return run_file_read(
                    self._spec,
                    cancellation=token,
                    secret_provider=self._secret_provider,
                    secret_limits=self._secret_limits,
                )
        else:
            cursor = self._cursor
            assert cursor is not None

            def work() -> FileRunResult:
                return cursor.sweep(
                    lambda batch: self._accept_tail_batch(generation, token, batch),
                    cancellation=token,
                    secret_provider=self._secret_provider,
                    secret_limits=self._secret_limits,
                    now_ms=self._now_ms,
                )

        context = self._context
        task: FileTask | _AsyncFileTask | None
        if (
            self._async_worker
            and context is not None
            and context._spawn_task is not None
            and context._run_blocking is not None
        ):
            future = cast(
                asyncio.Task[FileRunResult],
                context._spawn_task(
                    context._run_blocking(work),
                    f"avui-provider-file:{self.id}:{self._next_run_id}",
                ),
            )
            task = _AsyncFileTask(future, token)
        else:
            executor = self._executor or default_file_executor()
            task = executor.submit(work, token)
        if task is None:
            self._bump("executor_rejected")
            self._deliver(
                PollResult.failure(
                    "executor submission queue full (AVUI-RUN-040 bounded skip)"
                )
            )
            if self._spec.mode is FileMode.READ:
                self._schedule_read_after(False)
            else:
                self._schedule_tail_after(False)
            return False
        run_id = self._next_run_id
        self._next_run_id += 1
        timeout_timer = self._schedule_run_timer(
            self.config.timeout_ms,
            lambda: self._on_run_timeout(run_id),
        )
        self._runs[run_id] = _FileRunState(task, generation, timeout_timer)
        self._update_active()

        def completed(_future: object) -> None:
            context = self._context
            if context is None:
                return
            result = context.queue.post(
                Message(
                    Lane.PROVIDER,
                    self._drain_completed_runs,
                    coalesce_key=self._completion_key,
                    replace_on_coalesce=True,
                )
            )
            if result is PostResult.REJECTED:
                self._bump("queue_rejected")

        task.future.add_done_callback(completed)
        return True

    def _accept_tail_batch(
        self,
        generation: int,
        token: ProcessCancellation,
        item: FileStreamBatch,
    ) -> None:
        batch = item.batch
        with self._condition:
            if generation != self._accepting_generation or token.requested:
                return
            for record in batch.records:
                if self._buffer.policy is EvictionPolicy.BLOCK:
                    while (
                        self._buffer.size >= self._buffer.capacity
                        and generation == self._accepting_generation
                        and not token.requested
                    ):
                        self._post_flush_locked(generation)
                        self._condition.wait(timeout=0.005)
                    if generation != self._accepting_generation or token.requested:
                        return
                result = self._buffer.ingest(record)
                if result is IngestResult.WOULD_BLOCK:
                    raise AssertionError("file block buffer admitted without capacity")
            self._pending_malformed += batch.malformed
            self._pending_skipped += batch.skipped
            self._pending_short_rows += batch.short_rows
            self._pending_path = item.facts.path
            self._pending_offset = (
                item.facts.offset_before
                if self._pending_offset is None
                else min(self._pending_offset, item.facts.offset_before)
            )
            self._pending_bytes = max(self._pending_bytes, item.facts.bytes_read)
            self._pending_rotated = self._pending_rotated or item.facts.rotated
            self._pending_truncated = self._pending_truncated or item.facts.truncated
            self._file_counters = replace(
                self._file_counters,
                batches=self._file_counters.batches + 1,
                records=self._file_counters.records + len(batch.records),
            )
            self._post_flush_locked(generation)

    def _post_flush_locked(self, generation: int) -> None:
        if self._flush_posted or self._context is None:
            return
        self._flush_posted = True
        result = self._context.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: self._drain_tail_records(generation),
                coalesce_key=self._flush_key,
                replace_on_coalesce=True,
            )
        )
        if result is PostResult.REJECTED:
            self._flush_posted = False
            self._file_counters = replace(
                self._file_counters,
                queue_rejected=self._file_counters.queue_rejected + 1,
            )

    def _drain_tail_records(self, generation: int) -> None:
        with self._condition:
            if generation != self._accepting_generation:
                return
            records = [item.record for item in self._buffer.records]
            self._buffer.consume_oldest(self._buffer.size)
            malformed = self._pending_malformed
            skipped = self._pending_skipped
            short_rows = self._pending_short_rows
            metadata: dict[str, object] = {
                "path": self._pending_path,
                "offset_before": self._pending_offset or 0,
                "bytes": self._pending_bytes,
                "rotated": self._pending_rotated,
                "truncated": self._pending_truncated,
                "buffer_dropped": self._buffer.dropped,
                "buffer_ingested": self._buffer.ingested,
                "records": len(records),
            }
            if skipped:
                metadata["skipped"] = skipped
            if short_rows:
                metadata["short_rows"] = short_rows
            self._clear_pending_locked()
            self._flush_posted = False
            self._condition.notify_all()
        if self.state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            return
        if not records and not malformed and not skipped and not short_rows:
            return
        self._deliver(
            PollResult(
                value=records,
                replace=False,
                malformed=malformed,
                metadata=metadata,
            )
        )

    def _clear_pending_locked(self) -> None:
        self._pending_malformed = 0
        self._pending_skipped = 0
        self._pending_short_rows = 0
        self._pending_offset = None
        self._pending_bytes = 0
        self._pending_rotated = False
        self._pending_truncated = False

    def _drain_completed_runs(self) -> None:
        ready = tuple(
            run_id
            for run_id, state in sorted(self._runs.items())
            if state.task.future.done()
        )
        completed = tuple(self._runs.pop(run_id) for run_id in ready)
        self._superseded_runs.difference_update(ready)
        self._update_active()
        for state in completed:
            self._cancel_run_timer(state.timeout_timer)
            try:
                result = state.task.future.result()
            except (CancelledError, asyncio.CancelledError):
                result = FileRunResult(cancelled=True)
            except BlockingWorkRejectedError:
                self._bump("executor_rejected")
                result = FileRunResult(
                    PollResult.failure(
                        "executor submission queue full (AVUI-RUN-040 bounded skip)"
                    )
                )
            except BaseException:
                result = FileRunResult(
                    PollResult.failure("file worker failed: internal")
                )
            self._on_run_complete(state.generation, result)

    def _on_run_timeout(self, run_id: int) -> None:
        run = self._runs.pop(run_id, None)
        if run is None:
            return
        already_cancelled = run_id in self._superseded_runs
        self._superseded_runs.discard(run_id)
        run.task.cancel()
        self._update_active()
        self._bump("late_discarded")
        if already_cancelled:
            if self._queued_read and not self._current_runs():
                self._queued_read = False
                self._start_run()
            return

        self._bump("timed_out")
        failure = PollResult.failure(
            f"file operation timed out after {self.config.timeout_ms} ms"
        )
        failure.metadata["timeout"] = True
        self._deliver(failure)
        if self._spec.mode is FileMode.READ:
            self._schedule_read_after(False)
        else:
            self._schedule_tail_after(False)

    def _on_run_complete(self, generation: int, result: FileRunResult) -> None:
        if generation != self._generation or self.state in {
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }:
            self._bump("late_discarded")
            return
        if result.cancelled:
            self._bump("late_discarded")
            if self._queued_read and not self._current_runs():
                self._queued_read = False
                self._start_run()
            return
        facts = result.facts
        with self._condition:
            updates: dict[str, int] = {
                "sweeps": self._file_counters.sweeps + 1,
            }
            if facts is not None:
                updates.update(
                    bytes_read=self._file_counters.bytes_read + facts.bytes_read,
                    rotations=(self._file_counters.rotations + int(facts.rotated)),
                    truncated_sweeps=(
                        self._file_counters.truncated_sweeps + int(facts.truncated)
                    ),
                )
            self._file_counters = replace(self._file_counters, **updates)
        poll = result.poll or PollResult(no_sample=True)
        ok = poll.ok
        self._deliver(poll)
        if self._spec.mode is FileMode.READ:
            self._schedule_read_after(ok)
        else:
            self._schedule_tail_after(ok)

    def _schedule_read_after(self, ok: bool) -> None:
        if self._context is None or self.state in {
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }:
            return
        if self._queued_read:
            self._queued_read = False
            self._schedule_read_due(0)
            return
        if self.config.interval_ms is None and self.state not in {
            ProviderState.DEGRADED,
            ProviderState.FAILED,
        }:
            return
        if self.state is ProviderState.FAILED:
            delay = self.config.retry.cap_ms
        elif not ok:
            delay = self._backoff_delay_ms()
        elif self.config.interval_from_start:
            return
        else:
            delay = self._jittered_interval_ms()
        self._schedule_read_due(delay)

    def _schedule_tail_after(self, ok: bool) -> None:
        if self._context is None or self.state in {
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }:
            return
        if self.state is ProviderState.FAILED:
            delay = self.config.retry.cap_ms
        elif not ok:
            delay = self._backoff_delay_ms()
        elif self.config.interval_from_start:
            return
        else:
            delay = self._jittered_interval_ms()
        self._schedule_tail_due(delay)

    def _current_runs(self) -> tuple[_FileRunState, ...]:
        return tuple(
            state
            for state in self._runs.values()
            if state.generation == self._generation
        )

    def _update_active(self) -> None:
        with self._condition:
            self._file_counters = replace(
                self._file_counters, active=len(self._current_runs())
            )

    def _bump(self, name: str) -> None:
        with self._condition:
            self._file_counters = replace(
                self._file_counters,
                **{name: getattr(self._file_counters, name) + 1},
            )


__all__ = [
    "DEFAULT_MAX_FILE_BYTES",
    "DEFAULT_TAIL_INTERVAL_MS",
    "FILE_READ_CHUNK_BYTES",
    "MAX_FILE_BYTES",
    "FileBatchSink",
    "FileExecutor",
    "FileMode",
    "FileProvider",
    "FileProviderCounters",
    "FileRunResult",
    "FileSpec",
    "FileStreamBatch",
    "FileSweepFacts",
    "FileTailCursor",
    "FileTask",
    "default_file_executor",
    "run_file_read",
]

"""Safe worker-side model export with atomic destination replacement."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum
import errno
import json
import os
from pathlib import Path
from threading import Event, Lock
import tempfile
from typing import Final

from avui.core.persistence import JsonValue, exact_json_value
from avui.data.redaction import RedactionPolicy, Redactor
from avui.data.transforms import TransformRegistry
from avui.runtime import ThreadExecutor


class ExportFormat(str, Enum):
    CSV = "csv"
    TSV = "tsv"
    JSON = "json"
    JSONL = "jsonl"
    MARKDOWN = "markdown"
    TEXT = "text"


class ExportScope(str, Enum):
    WHAT_I_SEE = "export-what-I-see"
    ALL = "export-all"


@dataclass(frozen=True, slots=True)
class ExportRequest:
    format: ExportFormat
    destination: Path
    scope: ExportScope
    force: bool = False
    presentation: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.format, ExportFormat):
            raise TypeError("export format must be an ExportFormat")
        if not isinstance(self.destination, Path):
            raise TypeError("export destination must be a Path")
        spelling = os.fspath(self.destination)
        if (
            not spelling
            or "\x00" in spelling
            or len(os.fsencode(spelling)) > 4_096
            or self.destination.name in {"", ".", ".."}
        ):
            raise ValueError("export destination must name a bounded file path")
        absolute = Path(os.path.abspath(spelling))
        object.__setattr__(self, "destination", absolute)
        if not isinstance(self.scope, ExportScope):
            raise TypeError("export scope must be an ExportScope")
        if type(self.force) is not bool:
            raise TypeError("export force flag must be a boolean")
        if self.presentation is not None and (
            not isinstance(self.presentation, str)
            or not self.presentation
            or "\x00" in self.presentation
            or len(self.presentation.encode("utf-8")) > 4_096
        ):
            raise ValueError("export presentation must be a bounded address")


@dataclass(frozen=True, slots=True)
class ExportDataset:
    records: tuple[JsonValue, ...]
    columns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.records, tuple):
            raise TypeError("export records must be a tuple")
        records = tuple(
            exact_json_value(value, context=f"export record {index}")
            for index, value in enumerate(self.records)
        )
        if (
            not isinstance(self.columns, tuple)
            or not all(
                isinstance(column, str)
                and column
                and "\x00" not in column
                and len(column.encode("utf-8")) <= 1_024
                for column in self.columns
            )
            or len(set(self.columns)) != len(self.columns)
        ):
            raise ValueError("export columns must be unique bounded names")
        object.__setattr__(self, "records", records)


@dataclass(frozen=True, slots=True)
class ExportRedactionSummary:
    fields_excluded: int = 0
    values_redacted: int = 0

    def to_json(self) -> dict[str, int]:
        return {
            "fieldsExcluded": self.fields_excluded,
            "valuesRedacted": self.values_redacted,
        }


@dataclass(frozen=True, slots=True)
class ExportResult:
    format: ExportFormat
    size_bytes: int
    row_count: int
    redaction: ExportRedactionSummary

    def to_json(self) -> dict[str, object]:
        return {
            "format": self.format.value,
            "sizeBytes": self.size_bytes,
            "rowCount": self.row_count,
            "redaction": self.redaction.to_json(),
        }


@dataclass(frozen=True, slots=True)
class ExportOperationResult:
    status: str
    correlation_id: str
    result: ExportResult | None = None
    diagnostic: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"completed", "failed", "cancelled"}:
            raise ValueError("export operation status is invalid")
        if (
            not isinstance(self.correlation_id, str)
            or not self.correlation_id
            or "\x00" in self.correlation_id
            or len(self.correlation_id.encode("utf-8")) > 256
        ):
            raise ValueError("export correlation id must be bounded text")
        if self.status == "completed":
            if not isinstance(self.result, ExportResult) or self.diagnostic is not None:
                raise ValueError("completed export requires only an export result")
        elif (
            self.result is not None
            or not isinstance(self.diagnostic, str)
            or not self.diagnostic
            or "\x00" in self.diagnostic
            or len(self.diagnostic.encode("utf-8")) > 1_024
        ):
            raise ValueError("failed export requires only a bounded diagnostic")


@dataclass(frozen=True, slots=True)
class ExportStart:
    correlation_id: str
    terminal: ExportOperationResult | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.correlation_id, str)
            or not self.correlation_id
            or "\x00" in self.correlation_id
            or len(self.correlation_id.encode("utf-8")) > 256
        ):
            raise ValueError("export correlation id must be bounded text")
        if (
            self.terminal is not None
            and self.terminal.correlation_id != self.correlation_id
        ):
            raise ValueError("export start terminal correlation does not match")


class _Cancelled(RuntimeError):
    pass


class _AtomicExportWriter:
    def __init__(self, target: Path, force: bool, cancelled: Event) -> None:
        if not target.parent.is_dir():
            raise FileNotFoundError(
                errno.ENOENT, "export parent directory is absent", target.parent
            )
        descriptor, name = tempfile.mkstemp(
            prefix=f".{target.name}.tmp-", dir=target.parent
        )
        self._descriptor = descriptor
        self._temporary = Path(name)
        self._target = target
        self._force = force
        self._cancelled = cancelled
        self.size = 0
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)

    def write(self, payload: str | bytes) -> None:
        if self._cancelled.is_set():
            raise _Cancelled("export was cancelled")
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        offset = 0
        while offset < len(data):
            if self._cancelled.is_set():
                raise _Cancelled("export was cancelled")
            written = os.write(self._descriptor, data[offset : offset + 65_536])
            if written <= 0:
                raise OSError(errno.EIO, "export temporary write made no progress")
            offset += written
            self.size += written

    def commit(self) -> None:
        if self._cancelled.is_set():
            raise _Cancelled("export was cancelled")
        os.fsync(self._descriptor)
        os.close(self._descriptor)
        self._descriptor = -1
        _sync_directory(self._target.parent)
        if self._force:
            os.replace(self._temporary, self._target)
        elif os.name == "posix":
            os.link(self._temporary, self._target, follow_symlinks=False)
            self._temporary.unlink()
        else:
            # rename() is a no-clobber operation on Windows.
            self._temporary.rename(self._target)
        _sync_directory(self._target.parent)

    def close(self) -> None:
        if self._descriptor >= 0:
            os.close(self._descriptor)
            self._descriptor = -1
        try:
            self._temporary.unlink()
        except FileNotFoundError:
            pass


def _sync_directory(directory: Path) -> None:
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _columns(
    records: tuple[JsonValue, ...], declared: tuple[str, ...]
) -> tuple[str, ...]:
    if declared:
        return declared
    names: set[str] = set()
    for record in records:
        if isinstance(record, dict):
            names.update(record)
    return tuple(sorted(names)) if names else ("value",)


def _redact_leaf(value: JsonValue, redactor: Redactor) -> tuple[JsonValue, int, int]:
    if isinstance(value, dict):
        output: dict[str, JsonValue] = {}
        fields = 0
        values = 0
        for key in sorted(value):
            redacted_key = redactor.redact_explicit_text(key)
            if redactor.key_is_sensitive(key) or redacted_key != key:
                fields += 1
                continue
            selected, nested_fields, nested_values = _redact_leaf(value[key], redactor)
            output[key] = selected
            fields += nested_fields
            values += nested_values
        return output, fields, values
    if isinstance(value, list):
        output_list: list[JsonValue] = []
        fields = 0
        values = 0
        for item in value:
            selected, nested_fields, nested_values = _redact_leaf(item, redactor)
            output_list.append(selected)
            fields += nested_fields
            values += nested_values
        return output_list, fields, values
    redacted = redactor.redact_explicit(value)
    return redacted, 0, int(redacted != value)


def _cell(value: JsonValue) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if type(value) is bool:
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


_PRETTY_REGISTRY: Final = TransformRegistry.with_builtins()


def _pretty_cell(value: JsonValue) -> str:
    """Container cells render through the `pretty` transform (OBS-033);
    scalars keep the plain cell rendering."""
    if isinstance(value, (dict, list)):
        result = _PRETTY_REGISTRY.apply("pretty", value)
        if result.ok and isinstance(result.value, str):
            return result.value
    return _cell(value)


def _record_cells(
    record: JsonValue,
    columns: tuple[str, ...],
    cell: Callable[[JsonValue], str] = _cell,
) -> tuple[str, ...]:
    if isinstance(record, dict):
        return tuple(cell(record.get(column)) for column in columns)
    return (cell(record),) + ("",) * max(0, len(columns) - 1)


def _formula_safe(value: str) -> str:
    probe = value.lstrip()
    return f"'{value}" if probe[:1] in {"=", "+", "-", "@"} else value


def _delimited_cell(value: str, delimiter: str) -> str:
    selected = _formula_safe(value)
    if any(character in selected for character in (delimiter, '"', "\r", "\n")):
        return '"' + selected.replace('"', '""') + '"'
    return selected


def _markdown_cell(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("\r\n", "<br>")
        .replace("\r", "<br>")
        .replace("\n", "<br>")
    )


def _write_export(
    request: ExportRequest,
    dataset: ExportDataset,
    policy: RedactionPolicy,
    cancelled: Event,
) -> ExportResult:
    redactor = Redactor(policy)
    source_columns = _columns(dataset.records, dataset.columns)
    columns = tuple(
        column
        for column in source_columns
        if not redactor.key_is_sensitive(column)
        and redactor.redact_explicit_text(column) == column
    )
    fields_excluded = len(source_columns) - len(columns)
    values_redacted = 0

    def records() -> Iterator[JsonValue]:
        nonlocal fields_excluded, values_redacted
        for record in dataset.records:
            if cancelled.is_set():
                raise _Cancelled("export was cancelled")
            selected, nested_fields, nested_values = _redact_leaf(record, redactor)
            fields_excluded += nested_fields
            values_redacted += nested_values
            if isinstance(selected, dict):
                selected = {
                    column: selected[column]
                    for column in columns
                    if column in selected
                }
            yield selected

    writer = _AtomicExportWriter(request.destination, request.force, cancelled)
    try:
        if request.format in {ExportFormat.CSV, ExportFormat.TSV}:
            delimiter = "," if request.format is ExportFormat.CSV else "\t"
            writer.write(
                delimiter.join(_delimited_cell(column, delimiter) for column in columns)
                + "\r\n"
            )
            for record in records():
                writer.write(
                    delimiter.join(
                        _delimited_cell(value, delimiter)
                        for value in _record_cells(record, columns)
                    )
                    + "\r\n"
                )
        elif request.format is ExportFormat.JSON:
            writer.write("[")
            for index, record in enumerate(records()):
                if index:
                    writer.write(",")
                writer.write(
                    json.dumps(
                        record,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    )
                )
            writer.write("]\n")
        elif request.format is ExportFormat.JSONL:
            for record in records():
                writer.write(
                    json.dumps(
                        record,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    )
                    + "\n"
                )
        elif request.format is ExportFormat.MARKDOWN:
            writer.write(
                "| " + " | ".join(_markdown_cell(column) for column in columns) + " |\n"
            )
            writer.write("| " + " | ".join("---" for _ in columns) + " |\n")
            for record in records():
                writer.write(
                    "| "
                    + " | ".join(
                        _markdown_cell(value)
                        for value in _record_cells(record, columns, cell=_pretty_cell)
                    )
                    + " |\n"
                )
        else:
            writer.write("\t".join(columns) + "\n")
            for record in records():
                writer.write(
                    "\t".join(
                        value.replace("\r", " ").replace("\n", " ")
                        for value in _record_cells(record, columns, cell=_pretty_cell)
                    )
                    + "\n"
                )
        writer.commit()
        return ExportResult(
            request.format,
            writer.size,
            len(dataset.records),
            ExportRedactionSummary(fields_excluded, values_redacted),
        )
    finally:
        writer.close()


ExportCompletion = Callable[[ExportOperationResult], None]


class ExportService:
    """Snapshot on the writer, then stream one export on a bounded worker."""

    def __init__(
        self,
        executor: ThreadExecutor | None = None,
        redaction: RedactionPolicy | None = None,
    ) -> None:
        if executor is not None and not isinstance(executor, ThreadExecutor):
            raise TypeError("export executor must be a ThreadExecutor")
        if redaction is not None and not isinstance(redaction, RedactionPolicy):
            raise TypeError("export redaction must be a RedactionPolicy")
        self._executor = executor or ThreadExecutor(1, 32)
        self._owns_executor = executor is None
        self._policy = redaction or RedactionPolicy()
        self._lock = Lock()
        self._active: dict[str, Event] = {}
        self._closed = False

    def start(
        self,
        request: ExportRequest,
        dataset: ExportDataset,
        correlation_id: str,
        completion: ExportCompletion,
    ) -> ExportStart:
        if not isinstance(request, ExportRequest) or not isinstance(
            dataset, ExportDataset
        ):
            raise TypeError("export service requires a request and dataset")
        if not callable(completion):
            raise TypeError("export completion must be callable")
        probe = ExportStart(correlation_id)
        cancelled = Event()
        with self._lock:
            if self._closed:
                return ExportStart(
                    correlation_id,
                    ExportOperationResult(
                        "failed", correlation_id, diagnostic="export service is closed"
                    ),
                )
            if correlation_id in self._active:
                raise ValueError("export correlation id is already active")
            self._active[correlation_id] = cancelled

        def run() -> None:
            try:
                result = _write_export(request, dataset, self._policy, cancelled)
                terminal = ExportOperationResult("completed", correlation_id, result)
            except _Cancelled as error:
                terminal = ExportOperationResult(
                    "cancelled", correlation_id, diagnostic=str(error)
                )
            except FileExistsError:
                terminal = ExportOperationResult(
                    "failed",
                    correlation_id,
                    diagnostic="export destination already exists; set force to overwrite",
                )
            except Exception as error:
                diagnostic = (
                    str(error)
                    .replace("\x00", " ")
                    .replace("\r", " ")
                    .replace("\n", " ")[:1_024]
                )
                terminal = ExportOperationResult(
                    "failed", correlation_id, diagnostic=diagnostic or "export failed"
                )
            with self._lock:
                if self._active.pop(correlation_id, None) is None:
                    return
            completion(terminal)

        if not self._executor.try_submit(run):
            with self._lock:
                self._active.pop(correlation_id, None)
            return ExportStart(
                correlation_id,
                ExportOperationResult(
                    "failed", correlation_id, diagnostic="export worker queue is full"
                ),
            )
        return probe

    def cancel(self, correlation_id: str, _reason: str = "export cancelled") -> bool:
        with self._lock:
            token = self._active.get(correlation_id)
            if token is None:
                return False
            token.set()
            return True

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            active = tuple(self._active.values())
        for token in active:
            token.set()
        if self._owns_executor:
            self._executor.shutdown()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


__all__ = [
    "ExportDataset",
    "ExportFormat",
    "ExportOperationResult",
    "ExportRedactionSummary",
    "ExportRequest",
    "ExportResult",
    "ExportScope",
    "ExportService",
    "ExportStart",
]

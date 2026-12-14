"""Bounded, sanitized fatal crash reports and safe-mode diagnostics."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform as platform_module
import math
import tempfile
from typing import Any, Final, cast

from avui import __version__
from avui.data.redaction import RedactionPolicy, Redactor
from avui.data.transforms import TransformRegistry
from avui.text import ControlPolicy, SanitizeOptions, sanitize

from .export import ExportFormat
from .storage import StoragePlatform, resolve_snapshot_paths


CRASH_REPORT_SCHEMA: Final = "avui.crash/v1"
DIAGNOSTICS_EXPORT_SCHEMA: Final = "avui.diagnostics/v1"
DEFAULT_MAX_CRASH_REPORT_BYTES: Final = 256 * 1024
MAX_EXCEPTION_CHAIN: Final = 16
MAX_RECENT_EVENTS: Final = 64
MAX_TEXT_BYTES: Final = 4 * 1024
CRASH_TRACEBACK_TRANSFORM: Final = "traceback"

_DROP_CONTROLS = SanitizeOptions(control=ControlPolicy.DROP)


@dataclass(frozen=True, slots=True)
class CrashReportSummary:
    path: Path
    kind: str
    summary: str
    created_at: str


def _bounded_text(value: object, maximum: int = MAX_TEXT_BYTES) -> str:
    safe = sanitize(str(value), _DROP_CONTROLS).replace("\r", " ")
    encoded = safe.encode("utf-8")
    if len(encoded) <= maximum:
        return safe
    clipped = encoded[:maximum]
    while clipped:
        try:
            return clipped.decode("utf-8") + "…"
        except UnicodeDecodeError:
            clipped = clipped[:-1]
    return "…"


def _single_line(value: object, maximum: int = 512) -> str:
    return _bounded_text(value, maximum).replace("\n", " ").strip()


def resolve_crash_report_path(
    app: str,
    *,
    state_path: str | os.PathLike[str] | None = None,
    platform: StoragePlatform | None = None,
    environment: Mapping[str, str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> Path:
    paths = resolve_snapshot_paths(
        app,
        state_path=state_path,
        platform=platform,
        environment=environment,
        home=home,
    )
    return paths.directory / f"{app}.crash.json"


def _exception_record(error: BaseException) -> dict[str, object]:
    summary = getattr(error, "summary", None)
    if not isinstance(summary, str) or not summary:
        summary = str(error) or error.__class__.__name__
    detail = getattr(error, "detail", None)
    if not isinstance(detail, str) or not detail:
        detail = str(error)
    code = getattr(error, "code", None)
    category = getattr(error, "category", None)
    source = getattr(error, "source", None)
    remediation = getattr(error, "remediation", None)
    context = getattr(error, "context", None)
    retry_safe = getattr(error, "retry_safe", None)
    record: dict[str, object] = {
        "type": _single_line(error.__class__.__name__, 256),
        "code": _single_line(code if code is not None else "runtime.failure", 256),
        "category": _single_line(
            category if category is not None else "runtime", 256
        ),
        "summary": _single_line(summary),
        "detail": _bounded_text(detail),
        "context": _bounded_context(context),
        "source": _single_line(
            source if source is not None else error.__class__.__module__, 512
        ),
        "retrySafe": retry_safe if isinstance(retry_safe, bool) else False,
        "remediation": _bounded_text(remediation) if remediation is not None else "",
        "sanitized": True,
    }
    notes = getattr(error, "__notes__", ())
    if notes:
        record["notes"] = [_single_line(note, 256) for note in notes]
    return record


def _exception_chain(error: BaseException) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending and len(records) < MAX_EXCEPTION_CHAIN:
        current = pending.pop(0)
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        records.append(_exception_record(current))
        nested = getattr(current, "exceptions", ())
        if isinstance(nested, tuple):
            remaining = MAX_EXCEPTION_CHAIN - len(records)
            pending[0:0] = [
                item for item in nested[:remaining] if isinstance(item, BaseException)
            ]
        cause = current.__cause__ or current.__context__
        if cause is not None:
            pending.append(cause)
    return records


def _safe_events(events: Iterable[object]) -> list[dict[str, object]]:
    selected = deque(events, maxlen=MAX_RECENT_EVENTS)
    output: list[dict[str, object]] = []
    for event in selected:
        if isinstance(event, Mapping):
            event_type = event.get("type", "event")
            summary = event.get("summary", "")
            timestamp = event.get("timestamp", "")
        else:
            event_type = "diagnostic"
            summary = event
            timestamp = ""
        output.append(
            {
                "type": _single_line(event_type, 256),
                "summary": _single_line(summary),
                "timestamp": _single_line(timestamp, 128),
            }
        )
    return output


def _bounded_context(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return {}
    output: dict[str, object] = {}
    for raw_key in sorted(value, key=lambda item: str(item))[:32]:
        key = _single_line(raw_key, 256)
        selected = value[raw_key]
        if selected is None or isinstance(selected, (bool, int)):
            output[key] = selected
        elif isinstance(selected, float):
            output[key] = selected if math.isfinite(selected) else str(selected)
        elif isinstance(selected, str):
            output[key] = _bounded_text(selected, 1024)
        else:
            output[key] = "[complex value omitted]"
    return output


def build_crash_report(
    *,
    application_id: str,
    application_version: str,
    lifecycle_state: str,
    error: BaseException,
    terminal_profile: str = "unknown",
    recent_events: Iterable[object] = (),
    redaction_policy: RedactionPolicy | None = None,
    created_at: str | None = None,
    platform_info: Mapping[str, str] | None = None,
) -> dict[str, object]:
    selected_platform = platform_info or {
        "system": platform_module.system(),
        "release": platform_module.release(),
        "machine": platform_module.machine(),
    }
    report: dict[str, object] = {
        "schema": CRASH_REPORT_SCHEMA,
        "createdAt": _single_line(
            created_at
            or datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            128,
        ),
        "application": {
            "id": _single_line(application_id, 128),
            "version": _single_line(application_version, 128),
        },
        "framework": {"name": "avui", "version": __version__},
        "platform": {
            key: _single_line(value, 512)
            for key, value in sorted(selected_platform.items())
        },
        "terminal": {
            "profile": _single_line(terminal_profile, 512),
            "term": _single_line(os.environ.get("TERM", "unknown"), 256),
        },
        "lifecycleState": _single_line(lifecycle_state, 128),
        "recentEvents": _safe_events(recent_events),
        "exceptionChain": _exception_chain(error),
        "retention": {
            "eventLimit": MAX_RECENT_EVENTS,
            "exceptionLimit": MAX_EXCEPTION_CHAIN,
            "payloadPolicy": "metadata-only",
        },
    }
    redacted = Redactor(redaction_policy).redact(report)
    if not isinstance(redacted, dict):
        raise AssertionError("crash report redaction changed the document shape")
    return cast(dict[str, object], redacted)


def _secure_directory(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise OSError("crash-report directory must be a real directory")
    if os.name == "posix":
        directory.chmod(0o700)


def _atomic_write(path: Path, payload: bytes) -> None:
    _secure_directory(path.parent)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.tmp-", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as output:
            descriptor = -1
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            path.chmod(0o600)
            directory_fd = os.open(
                path.parent,
                os.O_RDONLY
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def write_crash_report(
    path: str | os.PathLike[str],
    report: Mapping[str, object],
    *,
    max_size_bytes: int = DEFAULT_MAX_CRASH_REPORT_BYTES,
) -> Path:
    selected = Path(path).expanduser().absolute()
    payload = (
        json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")
    if len(payload) > max_size_bytes:
        raise ValueError("crash report exceeds the configured size ceiling")
    _atomic_write(selected, payload)
    return selected


def load_crash_report(
    path: str | os.PathLike[str],
    *,
    max_size_bytes: int = DEFAULT_MAX_CRASH_REPORT_BYTES,
) -> dict[str, object]:
    selected = Path(path)
    if selected.stat().st_size > max_size_bytes:
        raise ValueError("crash report exceeds the configured size ceiling")
    value: Any = json.loads(selected.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema") != CRASH_REPORT_SCHEMA:
        raise ValueError("unsupported crash report schema")
    redacted = Redactor().redact(value)
    if not isinstance(redacted, dict):
        raise ValueError("crash report must be an object")
    return cast(dict[str, object], redacted)


def summarize_crash_report(
    path: str | os.PathLike[str], report: Mapping[str, object]
) -> CrashReportSummary:
    chain = report.get("exceptionChain")
    first = chain[0] if isinstance(chain, list) and chain else {}
    if not isinstance(first, Mapping):
        first = {}
    return CrashReportSummary(
        Path(path),
        _single_line(first.get("type", "unknown"), 256),
        _single_line(first.get("summary", "no summary")),
        _single_line(report.get("createdAt", "unknown"), 128),
    )


def write_diagnostics_export(
    path: str | os.PathLike[str],
    *,
    application: Mapping[str, object],
    configuration: Mapping[str, object],
    crash_report: Mapping[str, object] | None,
) -> Path:
    document: dict[str, object] = {
        "schema": DIAGNOSTICS_EXPORT_SCHEMA,
        "application": dict(application),
        "configuration": dict(configuration),
        "crashReport": dict(crash_report) if crash_report is not None else None,
        "runtimeServices": "disabled",
        "terminal": "not-acquired",
    }
    redacted = Redactor().redact(document)
    if not isinstance(redacted, dict):
        raise AssertionError("diagnostics redaction changed the document shape")
    payload = (
        json.dumps(redacted, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")
    if len(payload) > DEFAULT_MAX_CRASH_REPORT_BYTES:
        raise ValueError("diagnostics export exceeds the configured size ceiling")
    selected = Path(path).expanduser().absolute()
    _atomic_write(selected, payload)
    return selected


def render_crash_chain(
    report: Mapping[str, object],
    registry: TransformRegistry | None = None,
) -> str:
    """Render the crash report's exception chain (OBS-037).

    The chain is routed through the registered ``traceback`` transform so the
    exported artifact and the displayed safe-mode surface share exactly one
    renderer. There is no local fallback: when the transform is absent the
    registry's typed ``transform.unknown`` failure surfaces as ValueError.
    """

    if not isinstance(report, Mapping):
        raise ValueError("crash chain rendering requires a crash report object")
    selected = (
        TransformRegistry.with_builtins() if registry is None else registry
    )
    if not isinstance(selected, TransformRegistry):
        raise TypeError("crash chain rendering requires a TransformRegistry")
    chain = report.get("exceptionChain", [])
    if not isinstance(chain, list):
        chain = []
    result = selected.apply(CRASH_TRACEBACK_TRANSFORM, chain)
    if not result.ok:
        raise ValueError(f"crash traceback rendering failed: {result.error}")
    if not isinstance(result.value, str):
        raise ValueError(
            "crash traceback transform must render text, got "
            f"{type(result.value).__name__}"
        )
    return result.value


def write_crash_text_export(
    path: str | os.PathLike[str],
    report: Mapping[str, object],
    registry: TransformRegistry | None = None,
    *,
    format: ExportFormat = ExportFormat.TEXT,
    max_size_bytes: int = DEFAULT_MAX_CRASH_REPORT_BYTES,
) -> Path:
    """Write the crash chain as text or markdown (OBS-037).

    Both sanctioned formats carry the identical ``render_crash_chain``
    rendering — one renderer, one presentation — so the artifact equals
    the displayed safe-mode surface byte-for-byte.
    """

    if not isinstance(format, ExportFormat):
        raise TypeError("crash text export format must be an ExportFormat")
    if format not in {ExportFormat.TEXT, ExportFormat.MARKDOWN}:
        raise ValueError(
            "crash text export supports only text and markdown formats"
        )
    if type(max_size_bytes) is not int or max_size_bytes <= 0:
        raise ValueError("crash text export size ceiling must be positive")
    payload = render_crash_chain(report, registry).encode("utf-8")
    if len(payload) > max_size_bytes:
        raise ValueError("crash text export exceeds the configured size ceiling")
    selected = Path(path).expanduser().absolute()
    _atomic_write(selected, payload)
    return selected


__all__ = [
    "CRASH_REPORT_SCHEMA",
    "CRASH_TRACEBACK_TRANSFORM",
    "DEFAULT_MAX_CRASH_REPORT_BYTES",
    "DIAGNOSTICS_EXPORT_SCHEMA",
    "CrashReportSummary",
    "build_crash_report",
    "load_crash_report",
    "render_crash_chain",
    "resolve_crash_report_path",
    "summarize_crash_report",
    "write_crash_report",
    "write_crash_text_export",
    "write_diagnostics_export",
]

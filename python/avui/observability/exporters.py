"""Shipped observability exporter artifacts (AVUI-OBS-018 seam realization).

The only extension path for audit exporters is the unified registry's
``serializers`` kind (:mod:`avui.observability.export_seam`); this module
is the set of exporter artifacts AVUI itself ships through that seam, so a
host can attach a working exporter without writing one:

- :func:`make_jsonl_audit_sink` — the JSONL audit exporter. It appends the
  canonical serialization of every delivered record as one line per record.
  The destination is host-chosen and never created implicitly: the parent
  directory must already exist (the same no-path-creation posture as
  ``doctor``), and the sink is delivery, not storage — it flushes per
  batch, raises on I/O failure, and the producer boundary contains such
  failures with the bounded ``observability.audit_write_contained``
  diagnostics. Retention of the exported file is host policy, exactly like
  the CSV/TSV export destinations of the AVUI-SER export family.
- :func:`register_builtin_exporters` — registers the JSONL exporter under
  the shipped name ``serializer:avui.export.audit-jsonl`` through the
  ordinary seam (origin package ``avui-core`` (the framework-builtin origin, AVUI-CFG-021)) with its factory bound to the
  host-chosen destination; :func:`attach_audit_sink` from the seam resolves
  it like any third-party sink.

Records reaching a sink are already redacted and digest-committed by the
audit log (AVUI-OBS-020); the exporter adds no transformation beyond
canonical serialization.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final, Union
import json

from avui.errors import AvuiError

from avui.plugins.registry import UnifiedPluginRegistry

from .export_seam import AuditRecordSink, register_audit_sink

JSONL_EXPORTER_NAME: Final = "serializer:avui.export.audit-jsonl"
_MAX_EXPORT_PATH_BYTES: Final = 4096


def _canonical_line(record: object) -> str:
    return (
        json.dumps(
            record.to_json(),  # type: ignore[attr-defined]
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    )


def make_jsonl_audit_sink(destination: Union[str, Path]) -> AuditRecordSink:
    """Build the shipped JSONL audit exporter sink for ``destination``.

    Fails fast — before any record is accepted — when the destination is
    not a usable append target (empty path, over-long path, missing parent
    directory, or an existing directory at the destination). Batch writes
    append, flush, and close; I/O failures propagate to the emitter, whose
    producer boundary contains them.
    """

    path = Path(destination)
    if not str(path) or len(str(path).encode("utf-8")) > _MAX_EXPORT_PATH_BYTES:
        raise AvuiError(
            "audit export destination is empty or exceeds the path bound",
            code="observability.export_destination_invalid",
            context={"destination": str(path)[:256]},
            remediation="Pass an explicit, bounded file destination.",
        )
    if not path.parent.exists():
        raise AvuiError(
            "audit export destination parent directory does not exist",
            code="observability.export_destination_invalid",
            context={"parent": str(path.parent)[:256]},
            remediation=(
                "Create the destination directory explicitly; the exporter "
                "never creates paths."
            ),
        )
    if path.is_dir():
        raise AvuiError(
            "audit export destination is a directory",
            code="observability.export_destination_invalid",
            context={"destination": str(path)[:256]},
            remediation="Pass a file destination.",
        )

    def sink(records: Sequence[object]) -> None:
        if not records:
            return
        payload = "".join(_canonical_line(record) for record in records)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()

    return sink


def register_builtin_exporters(
    registry: UnifiedPluginRegistry,
    *,
    jsonl_destination: Union[str, Path],
) -> None:
    """Register the shipped exporter set through the ordinary seam.

    The JSONL audit exporter is registered under
    :data:`JSONL_EXPORTER_NAME` with origin package ``avui-core`` (the framework-builtin origin, AVUI-CFG-021); the factory is
    bound to ``jsonl_destination`` and first validates the destination when
    the entry is resolved, not at registration (registration never runs
    factories, AVUI-PLG-003/004).
    """

    factory: Callable[[], AuditRecordSink] = lambda: make_jsonl_audit_sink(
        jsonl_destination
    )
    register_audit_sink(
        registry,
        name=JSONL_EXPORTER_NAME,
        factory=factory,
        origin_package="avui-core",
        origin_path="avui/observability/exporters.py",
        summary="shipped JSONL audit exporter (canonical avui.audit/v1 lines)",
    )


__all__ = [
    "JSONL_EXPORTER_NAME",
    "make_jsonl_audit_sink",
    "register_builtin_exporters",
]

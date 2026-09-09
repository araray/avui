"""Bounded-retention store for local benchmark result records.

Records accumulate under one directory with newest-first precedence; when the
store exceeds its retention cap the oldest records are deleted. Nothing in
this module grows without bound (AVUI-TEST-039 housekeeping; no CI).
"""

from __future__ import annotations

import datetime as _datetime
from pathlib import Path

from .result import write_result

DEFAULT_KEEP = 32
_MAX_KEEP = 4096


class ResultStore:
    """Write canonical result records and prune to a bounded history."""

    def __init__(self, directory: str | Path, *, keep: int = DEFAULT_KEEP) -> None:
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
            raise ValueError("result store retention must be a positive integer")
        if keep > _MAX_KEEP:
            raise ValueError(
                f"result store retention exceeds the {_MAX_KEEP}-record ceiling"
            )
        self._directory = Path(directory)
        self._keep = keep

    @property
    def directory(self) -> Path:
        return self._directory

    @property
    def keep(self) -> int:
        return self._keep

    def write(self, document: dict[str, object]) -> Path:
        """Persist one canonical record; return its path (retention applied)."""

        benchmark = document.get("benchmark")
        if not isinstance(benchmark, str) or not benchmark:
            raise ValueError("result records must carry a benchmark identifier")
        self._directory.mkdir(parents=True, exist_ok=True)
        stamp = (
            _datetime.datetime.now(_datetime.timezone.utc)
            .replace(microsecond=0)
            .strftime("%Y%m%dT%H%M%SZ")
        )
        target = self._directory / f"{stamp}-{benchmark}.json"
        write_result(document, target)
        self.prune()
        return target

    def records(self) -> list[Path]:
        if not self._directory.is_dir():
            return []
        return sorted(self._directory.glob("*.json"))

    def prune(self) -> int:
        """Delete records beyond the retention cap; return how many."""

        records = self.records()
        excess = len(records) - self._keep
        for path in records[: max(0, excess)]:
            path.unlink()
        return max(0, excess)


__all__ = ["DEFAULT_KEEP", "ResultStore"]

"""Bounded local artifact directory for acceptance evidence.

Every artifact written during a scenario run is counted and sized against an
explicit budget, so a local evidence directory cannot grow without bound.
The manifest entries feed the closed ``artifacts`` array of the result
record, each with its own sha256 digest.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .errors import ArtifactBudgetError

_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class BoundedArtifactDir:
    """A local artifact directory with hard file-count and byte budgets."""

    def __init__(
        self,
        root: Path | str,
        *,
        max_files: int = 64,
        max_bytes: int = 1_048_576,
    ) -> None:
        if type(max_files) is not int or max_files < 1:
            raise ArtifactBudgetError("max_files must be a positive integer")
        if type(max_bytes) is not int or max_bytes < 1:
            raise ArtifactBudgetError("max_bytes must be a positive integer")
        self.root = Path(root)
        self.max_files = max_files
        self.max_bytes = max_bytes
        self.root.mkdir(parents=True, exist_ok=True)
        self._entries: list[dict[str, Any]] = []

    @property
    def manifest(self) -> tuple[dict[str, Any], ...]:
        """Return the entries written so far, in write order."""

        return tuple(self._entries)

    def write_text(self, name: str, content: str) -> dict[str, Any]:
        """Write one bounded artifact and return its manifest entry."""

        if not _NAME_PATTERN.fullmatch(name):
            raise ArtifactBudgetError(
                f"artifact name must match {_NAME_PATTERN.pattern!r}, got {name!r}",
            )
        payload = content.encode("utf-8")
        if len(self._entries) + 1 > self.max_files:
            raise ArtifactBudgetError(
                f"artifact budget exhausted: more than {self.max_files} files",
            )
        if sum(entry["bytes"] for entry in self._entries) + len(payload) > self.max_bytes:
            raise ArtifactBudgetError(
                f"artifact budget exhausted: more than {self.max_bytes} bytes",
            )
        target = self.root / name
        target.write_bytes(payload)
        entry = {
            "name": name,
            "bytes": len(payload),
            "sha256": f"sha256:{hashlib.sha256(payload).hexdigest()}",
        }
        self._entries.append(entry)
        return entry

    def write_json(self, name: str, document: Any) -> dict[str, Any]:
        """Write one artifact in canonical JSON form."""

        from .result import canonical_result_json

        return self.write_text(name, canonical_result_json(document) + "\n")

    def record_file(self, name: str) -> dict[str, Any]:
        """Admit an already-written file into the manifest under the budget."""

        if not _NAME_PATTERN.fullmatch(name):
            raise ArtifactBudgetError(
                f"artifact name must match {_NAME_PATTERN.pattern!r}, got {name!r}",
            )
        payload = (self.root / name).read_bytes()
        if len(self._entries) + 1 > self.max_files:
            raise ArtifactBudgetError(
                f"artifact budget exhausted: more than {self.max_files} files",
            )
        if sum(entry["bytes"] for entry in self._entries) + len(payload) > self.max_bytes:
            raise ArtifactBudgetError(
                f"artifact budget exhausted: more than {self.max_bytes} bytes",
            )
        entry = {
            "name": name,
            "bytes": len(payload),
            "sha256": f"sha256:{hashlib.sha256(payload).hexdigest()}",
        }
        self._entries.append(entry)
        return entry


__all__ = ["BoundedArtifactDir"]

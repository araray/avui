"""Bounded, manifest-tracked retention for security-probe evidence.

Minimized crashers, hostile inputs, and security-probe evidence accumulate
under one directory with a per-kind retention cap: no evidence class can
evict another. Every retained artifact is manifest-tracked, tagged with the
requirement IDs it evidences, and digest-stamped; eviction is counted in a
persistent ``overflow`` counter that pruning never resets, so bounded
retention is always visible and never a silent deletion (AVUI-TEST-054).
"""

from __future__ import annotations

import datetime as _datetime
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from avui.errors import AvuiError, ValidationError

SCHEMA_ID = "avui.test-evidence/v1"
MANIFEST_SCHEMA_ID = "avui.test-evidence-manifest/v1"

KINDS = (
    "hostile-input",
    "minimized-crasher",
    "security-probe",
)

DEFAULT_KEEP = 32
DEFAULT_DIRECTORY = "local/test-evidence"

_MAX_KEEP = 4096
_MAX_PAYLOAD_CHARS = 65536
_MAX_STRING_LENGTH = 1024
_MAX_REQUIREMENT_IDS = 64

_REQUIREMENT_ID_RE = re.compile(r"AVUI-[A-Z][A-Z0-9]{1,4}-\d{3}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_STAMP_RE = re.compile(r"\d{8}T\d{6}Z")

_ARTIFACT_FIELDS = (
    "created_at",
    "description",
    "kind",
    "payload",
    "payload_truncated",
    "requirement_ids",
    "schema",
    "sha256",
    "source",
)
_MANIFEST_FIELDS = (
    "artifacts",
    "keep",
    "overflow",
    "schema",
    "seq",
)
_ENTRY_FIELDS = (
    "created_at",
    "kind",
    "path",
    "requirement_ids",
)
_MANIFEST_NAME = "manifest.json"


class RetentionError(AvuiError, ValueError):
    """Raised for invalid retention inputs or a corrupt evidence manifest."""


def canonical_evidence_json(document: dict[str, Any]) -> str:
    """Serialize one evidence document canonically (byte-stable)."""

    if not isinstance(document, dict):
        raise ValidationError(
            "evidence document must be an object",
            code="testing.test_evidence_not_object",
            context={"actual_type": type(document).__name__},
        )
    return (
        json.dumps(
            document,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    )


def _validate_string(
    document: dict[str, Any], field: str, failures: list[str], *, allow_empty: bool
) -> None:
    value = document.get(field)
    if not isinstance(value, str):
        failures.append(f"{field}: expected string")
    elif not value and not allow_empty:
        failures.append(f"{field}: expected non-empty string")
    elif len(value) > _MAX_STRING_LENGTH:
        failures.append(f"{field}: exceeds the {_MAX_STRING_LENGTH}-character bound")


def validate_evidence(document: Any) -> list[str]:
    """Validate the closed ``avui.test-evidence/v1`` shape; return failures."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["document: expected object"]
    if document.get("schema") != SCHEMA_ID:
        failures.append(f"schema: expected {SCHEMA_ID!r}")
    unknown = sorted(set(document) - set(_ARTIFACT_FIELDS))
    if unknown:
        failures.append(f"document: unknown fields {unknown}")
    missing = sorted(set(_ARTIFACT_FIELDS) - set(document))
    if missing:
        failures.append(f"document: missing fields {missing}")
    if document.get("kind") not in KINDS:
        failures.append(f"kind: expected one of {list(KINDS)}")
    requirement_ids = document.get("requirement_ids")
    if (
        not isinstance(requirement_ids, list)
        or not requirement_ids
        or any(not isinstance(item, str) for item in requirement_ids)
    ):
        failures.append("requirement_ids: expected non-empty string array")
    elif requirement_ids != sorted(set(requirement_ids)):
        failures.append("requirement_ids: expected sorted unique IDs")
    elif any(not _REQUIREMENT_ID_RE.fullmatch(item) for item in requirement_ids):
        failures.append("requirement_ids: expected canonical AVUI-AREA-NNN IDs")
    elif len(requirement_ids) > _MAX_REQUIREMENT_IDS:
        failures.append(
            f"requirement_ids: exceeds the {_MAX_REQUIREMENT_IDS}-tag bound"
        )
    if not isinstance(document.get("payload"), str):
        failures.append("payload: expected string")
    truncated = document.get("payload_truncated")
    if not isinstance(truncated, bool):
        failures.append("payload_truncated: expected boolean")
    elif truncated and len(document.get("payload", "")) != _MAX_PAYLOAD_CHARS:
        failures.append(
            "payload_truncated: truncated payloads must sit exactly at the "
            f"{_MAX_PAYLOAD_CHARS}-character bound"
        )
    digest = document.get("sha256")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        failures.append("sha256: expected a 64-character hex digest")
    if not isinstance(document.get("created_at"), str) or not _STAMP_RE.fullmatch(
        document.get("created_at", "")
    ):
        failures.append("created_at: expected a UTC YYYYMMDDTHHMMSSZ stamp")
    _validate_string(document, "description", failures, allow_empty=True)
    _validate_string(document, "source", failures, allow_empty=True)
    return failures


def validate_manifest(document: Any) -> list[str]:
    """Validate the closed manifest shape; return failures."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["manifest: expected object"]
    if document.get("schema") != MANIFEST_SCHEMA_ID:
        failures.append(f"schema: expected {MANIFEST_SCHEMA_ID!r}")
    unknown = sorted(set(document) - set(_MANIFEST_FIELDS))
    if unknown:
        failures.append(f"manifest: unknown fields {unknown}")
    missing = sorted(set(_MANIFEST_FIELDS) - set(document))
    if missing:
        failures.append(f"manifest: missing fields {missing}")
    keep = document.get("keep")
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
        failures.append("keep: expected positive integer")
    elif keep > _MAX_KEEP:
        failures.append(f"keep: exceeds the {_MAX_KEEP}-artifact ceiling")
    for field in ("seq", "overflow"):
        value = document.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            failures.append(f"{field}: expected non-negative integer")
    artifacts = document.get("artifacts")
    if not isinstance(artifacts, list):
        failures.append("artifacts: expected array")
        return failures
    for index, entry in enumerate(artifacts):
        if not isinstance(entry, dict):
            failures.append(f"artifacts[{index}]: expected object")
            continue
        entry_unknown = sorted(set(entry) - set(_ENTRY_FIELDS))
        if entry_unknown:
            failures.append(
                f"artifacts[{index}]: unknown fields {entry_unknown}"
            )
        entry_missing = sorted(set(_ENTRY_FIELDS) - set(entry))
        if entry_missing:
            failures.append(f"artifacts[{index}]: missing fields {entry_missing}")
        path = entry.get("path")
        if not isinstance(path, str) or not path.endswith(".json"):
            failures.append(f"artifacts[{index}].path: expected .json file name")
        if entry.get("kind") not in KINDS:
            failures.append(f"artifacts[{index}].kind: expected one of {list(KINDS)}")
        entry_ids = entry.get("requirement_ids")
        if (
            not isinstance(entry_ids, list)
            or not entry_ids
            or any(not isinstance(item, str) for item in entry_ids)
        ):
            failures.append(
                f"artifacts[{index}].requirement_ids: "
                "expected non-empty string array"
            )
        created_at = entry.get("created_at")
        if (
            not isinstance(created_at, str)
            or not _STAMP_RE.fullmatch(created_at)
        ):
            failures.append(
                f"artifacts[{index}].created_at: "
                "expected a UTC YYYYMMDDTHHMMSSZ stamp"
            )
    return failures


def _new_manifest(keep: int) -> dict[str, Any]:
    return {
        "schema": MANIFEST_SCHEMA_ID,
        "keep": keep,
        "seq": 0,
        "overflow": 0,
        "artifacts": [],
    }


def load_manifest(directory: str | Path) -> dict[str, Any] | None:
    """Load the store manifest, or ``None`` when the store is uninitialized."""

    path = Path(directory) / _MANIFEST_NAME
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return document if isinstance(document, dict) else None


def _write_manifest(directory: Path, manifest: dict[str, Any]) -> None:
    target = directory / _MANIFEST_NAME
    target.write_text(
        canonical_evidence_json(manifest), encoding="utf-8", newline="\n"
    )


def _stamp(now: _datetime.datetime) -> str:
    moment = now
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_datetime.timezone.utc)
    moment = moment.astimezone(_datetime.timezone.utc).replace(microsecond=0)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def digest_payload(payload: str) -> str:
    """Return the sha256 hexdigest of one stored payload."""

    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class EvidenceStore:
    """Retain bounded, manifest-tracked evidence per kind (AVUI-TEST-054)."""

    def __init__(
        self, directory: str | Path, *, keep: int = DEFAULT_KEEP
    ) -> None:
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
            raise RetentionError("evidence retention must be a positive integer")
        if keep > _MAX_KEEP:
            raise RetentionError(
                f"evidence retention exceeds the {_MAX_KEEP}-artifact ceiling"
            )
        self._directory = Path(directory)
        self._keep = keep

    @property
    def directory(self) -> Path:
        return self._directory

    @property
    def keep(self) -> int:
        return self._keep

    def manifest(self) -> dict[str, Any] | None:
        manifest = load_manifest(self._directory)
        if manifest is None:
            return None
        failures = validate_manifest(manifest)
        if failures:
            raise RetentionError(
                "evidence manifest is corrupt: " + "; ".join(failures)
            )
        return manifest

    def artifacts(self) -> list[Path]:
        if not self._directory.is_dir():
            return []
        return sorted(
            path
            for path in self._directory.glob("*.json")
            if path.name != _MANIFEST_NAME
        )

    def retain(
        self,
        kind: str,
        *,
        requirement_ids: list[str],
        payload: str,
        description: str = "",
        source: str = "",
        now: _datetime.datetime | None = None,
    ) -> Path:
        """Persist one tagged evidence artifact; return its path (bounded)."""

        if kind not in KINDS:
            raise RetentionError(
                f"evidence kind must be one of {list(KINDS)}, got {kind!r}"
            )
        if (
            not isinstance(requirement_ids, list)
            or not requirement_ids
            or any(not isinstance(item, str) for item in requirement_ids)
        ):
            raise RetentionError(
                "evidence artifacts must cite at least one requirement ID"
            )
        if any(not _REQUIREMENT_ID_RE.fullmatch(item) for item in requirement_ids):
            raise RetentionError(
                "requirement IDs must be canonical AVUI-AREA-NNN identifiers"
            )
        if len(set(requirement_ids)) > _MAX_REQUIREMENT_IDS:
            raise RetentionError(
                f"evidence artifacts cite at most {_MAX_REQUIREMENT_IDS} "
                "requirement IDs"
            )
        if not isinstance(payload, str):
            raise RetentionError("evidence payload must be a string")
        for field, value in (("description", description), ("source", source)):
            if not isinstance(value, str):
                raise RetentionError(f"evidence {field} must be a string")
            if len(value) > _MAX_STRING_LENGTH:
                raise RetentionError(
                    f"evidence {field} exceeds the "
                    f"{_MAX_STRING_LENGTH}-character bound"
                )
        self._directory.mkdir(parents=True, exist_ok=True)
        manifest = load_manifest(self._directory)
        if manifest is None:
            manifest = _new_manifest(self._keep)
        else:
            failures = validate_manifest(manifest)
            if failures:
                raise RetentionError(
                    "evidence manifest is corrupt: " + "; ".join(failures)
                )
        truncated = len(payload) > _MAX_PAYLOAD_CHARS
        if truncated:
            payload = payload[:_MAX_PAYLOAD_CHARS]
        stamp = _stamp(
            now if now is not None else _datetime.datetime.now(
                _datetime.timezone.utc
            )
        )
        seq = manifest["seq"]
        name = f"{stamp}-{kind}-{seq:06d}.json"
        document: dict[str, Any] = {
            "schema": SCHEMA_ID,
            "kind": kind,
            "requirement_ids": sorted(set(requirement_ids)),
            "payload": payload,
            "payload_truncated": truncated,
            "sha256": digest_payload(payload),
            "description": description,
            "source": source,
            "created_at": stamp,
        }
        (self._directory / name).write_text(
            canonical_evidence_json(document), encoding="utf-8", newline="\n"
        )
        manifest["artifacts"].insert(
            0,
            {
                "path": name,
                "kind": kind,
                "requirement_ids": list(document["requirement_ids"]),
                "created_at": stamp,
            },
        )
        manifest["seq"] = seq + 1
        self._prune_kind(manifest, kind)
        _write_manifest(self._directory, manifest)
        return self._directory / name

    def prune(self, kind: str) -> int:
        """Drop the oldest ``kind`` artifacts beyond the cap; return how many."""

        if kind not in KINDS:
            raise RetentionError(
                f"evidence kind must be one of {list(KINDS)}, got {kind!r}"
            )
        manifest = self.manifest()
        if manifest is None:
            return 0
        evicted = self._prune_kind(manifest, kind)
        _write_manifest(self._directory, manifest)
        return evicted

    def _prune_kind(self, manifest: dict[str, Any], kind: str) -> int:
        manifest["keep"] = self._keep
        entries = [
            entry
            for entry in manifest["artifacts"]
            if entry.get("kind") == kind
        ]
        excess = len(entries) - self._keep
        if excess <= 0:
            return 0
        evicted = entries[len(entries) - excess:]
        for entry in evicted:
            (self._directory / entry["path"]).unlink(missing_ok=True)
        manifest["artifacts"] = [
            entry
            for entry in manifest["artifacts"]
            if entry not in evicted
        ]
        manifest["overflow"] = manifest["overflow"] + len(evicted)
        return len(evicted)


def check_store(directory: str | Path) -> list[str]:
    """Audit one evidence store; return every visible issue (never silent)."""

    base = Path(directory)
    manifest = load_manifest(base)
    if manifest is None:
        return [f"manifest: {base / _MANIFEST_NAME} is missing or unreadable"]
    issues = [f"manifest: {failure}" for failure in validate_manifest(manifest)]
    entries: dict[str, Any] = {}
    for entry in manifest.get("artifacts", []):
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if isinstance(path, str):
            entries[path] = entry
    keep = manifest.get("keep")
    for kind in KINDS:
        retained = sum(1 for entry in entries.values() if entry.get("kind") == kind)
        if isinstance(keep, int) and not isinstance(keep, bool) and retained > keep:
            issues.append(
                f"retention: {retained} {kind} artifacts exceed the "
                f"recorded cap of {keep}"
            )
    on_disk = {
        path.name
        for path in base.glob("*.json")
        if path.name != _MANIFEST_NAME
    } if base.is_dir() else set()
    for name in sorted(on_disk - set(entries)):
        issues.append(f"stray: {name} is retained on disk but not in the manifest")
    for name in sorted(set(entries) - on_disk):
        issues.append(f"missing: {name} is manifest-tracked but absent on disk")
    for name, entry in sorted(entries.items()):
        if name not in on_disk:
            continue
        try:
            document = json.loads(
                (base / name).read_text(encoding="utf-8")
            )
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            issues.append(f"artifact: {name} is unreadable: {error}")
            continue
        for failure in validate_evidence(document):
            issues.append(f"artifact {name}: {failure}")
        if not isinstance(document, dict):
            continue
        payload = document.get("payload")
        if isinstance(payload, str) and isinstance(
            document.get("sha256"), str
        ) and digest_payload(payload) != document["sha256"]:
            issues.append(f"artifact {name}: payload digest mismatch (tampered?)")
        entry_ids = entry.get("requirement_ids")
        if isinstance(entry_ids, list) and document.get(
            "requirement_ids"
        ) != entry_ids:
            issues.append(
                f"artifact {name}: manifest tags disagree with the artifact"
            )
    return issues


def schema_document() -> dict[str, Any]:
    """Return the canonical JSON Schema for ``avui.test-evidence/v1``."""

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "AVUI retained test evidence artifact",
        "type": "object",
        "additionalProperties": False,
        "required": list(_ARTIFACT_FIELDS),
        "properties": {
            "schema": {"const": SCHEMA_ID},
            "kind": {"enum": list(KINDS)},
            "requirement_ids": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAX_REQUIREMENT_IDS,
                "items": {"type": "string"},
            },
            "payload": {"type": "string"},
            "payload_truncated": {"type": "boolean"},
            "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "description": {"type": "string"},
            "source": {"type": "string"},
            "created_at": {
                "type": "string",
                "pattern": "^\\d{8}T\\d{6}Z$",
            },
        },
    }


def schema_json() -> str:
    return (
        json.dumps(
            schema_document(),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


__all__ = [
    "DEFAULT_DIRECTORY",
    "DEFAULT_KEEP",
    "KINDS",
    "MANIFEST_SCHEMA_ID",
    "SCHEMA_ID",
    "EvidenceStore",
    "RetentionError",
    "canonical_evidence_json",
    "check_store",
    "digest_payload",
    "load_manifest",
    "schema_document",
    "schema_json",
    "validate_evidence",
    "validate_manifest",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(1 if check_store(DEFAULT_DIRECTORY) else 0)

"""Dependency-free golden assertions for headless AVUI tests.

The shared display-list corpus lives under a versioned manifest
(``avui.golden-manifest/v1``, committed at cpp/tests/golden/golden_manifest.json)
that maps golden name -> corpus file -> schema id -> digest. Both runtimes
read and write the manifest identically (canonical sorted-key JSON with a
two-space indent, byte-for-byte the same on either side), normalization is
closed (a frame field is suppressed only when the manifest declares it in
`normalization.suppressed``, otherwise the comparison fails), and
regeneration goes through the explicit update flow: `avui-test-golden
update`` on the Python side or `AVUI_TEST_GOLDEN_UPDATE=1`` on the
C++-shared path, with `AVUI_UPDATE_GOLDEN=1`` kept as a deprecated
alias for one release (AVUI-TEST-046/047).
"""

from __future__ import annotations

import argparse
import difflib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

from avui.backend.headless import HeadlessBackend, TrailingSpacePolicy
from avui.errors import ArgumentError, AvuiError
from avui.render.display_list import DisplayList

_GOLDEN_SOURCE = "avui.testing.golden"

# ---------------------------------------------------------------------------
# Manifest contract (AVUI-TEST-046)
# ---------------------------------------------------------------------------

GOLDEN_MANIFEST_SCHEMA = "avui.golden-manifest/v1"
GOLDEN_SCHEMA = "avui.display/v1"
PLAIN_TEXT_SCHEMA = "avui.plain-text/v1"
CELL_MATRIX_SCHEMA = "avui.cell-matrix/v1"
FIRST_DIFFERENCE_SCHEMA = "avui.golden-first-difference/v1"
UPDATE_DIFF_SCHEMA = "avui.golden-update-diff/v1"

# The sanctioned visual-artifact kinds (AVUI-TEST-048); SVG/HTML and any
# other kind are out of contract.
VISUAL_ARTIFACT_KINDS: Mapping[str, str] = {
    "plain-text": PLAIN_TEXT_SCHEMA,
    "cell-matrix": CELL_MATRIX_SCHEMA,
}

# The explicit update flow (AVUI-TEST-046): the canonical spelling and the
# legacy alias that stays accepted for one release.
UPDATE_ENV = "AVUI_TEST_GOLDEN_UPDATE"
LEGACY_UPDATE_ENV = "AVUI_UPDATE_GOLDEN"
UPDATE_REMEDIATION = (
    "regenerate via the explicit update flow: `avui-test-golden update` "
    "(python) or `AVUI_TEST_GOLDEN_UPDATE=1` (C++-shared path); the "
    "legacy `AVUI_UPDATE_GOLDEN=1` spelling is a deprecated alias for one "
    "release"
)
DEPRECATED_ALIAS_NOTE = (
    "AVUI_UPDATE_GOLDEN=1 is a deprecated alias for one release; prefer "
    "AVUI_TEST_GOLDEN_UPDATE=1 or `avui-test-golden update`"
)

MANIFEST_ENV = "AVUI_GOLDEN_MANIFEST"
ARTIFACT_DIR_ENV = "AVUI_GOLDEN_ARTIFACT_DIR"
# Headroom for three bounded artifact files (previous snapshot, update diff,
# first difference) per golden plus transient failure evidence.
DEFAULT_MAX_ARTIFACT_FILES = 256

_TOP_LEVEL_FIELDS = (
    "$schema",
    "corpus",
    "description",
    "entries",
    "normalization",
    "retention",
)
_CORPUS_FIELDS = ("path",)
_ENTRY_FIELDS = ("artifacts", "digest", "file", "schema")
_ARTIFACT_FIELDS = ("digest", "file", "region", "schema", "trailing")
_RETENTION_FIELDS = ("max_artifact_files",)
_DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
_GOLDEN_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_OPS_PATH_PATTERN = re.compile(r"^ops\[(\d+)\]")
_CELLS_PATH_PATTERN = re.compile(r"cells\[(\d+)\]")

MAX_DIFF_LINES = 400


class UpdateMode(Enum):
    """How the update flow was requested."""

    EXPLICIT = "explicit"
    DEPRECATED_ALIAS = "deprecated-alias"


class GoldenManifestError(AvuiError, ValueError):
    """The golden manifest violates the closed avui.golden-manifest/v1 shape."""


class GoldenMismatchError(AssertionError):
    """A golden comparison failed; carries the first-difference evidence."""

    def __init__(
        self,
        message: str,
        *,
        first_difference: Mapping[str, Any] | None = None,
        artifact: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.first_difference = dict(first_difference or {})
        self.artifact = artifact


def canonical_json_bytes(document: Any) -> bytes:
    """Serialize one document in the cross-runtime canonical form.

    Both runtimes write the manifest and its artifacts with sorted keys, a
    two-space indent, raw UTF-8 and a trailing newline; the C++ mirror in
    cpp/tests/golden/golden_manifest.hpp produces identical bytes.
    """

    if not isinstance(document, dict):
        raise GoldenManifestError("canonical document must be an object")
    try:
        text = json.dumps(
            document,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise GoldenManifestError(
            "canonical document must be exact finite JSON",
        ) from error
    return (text + "\n").encode("utf-8")


def file_digest(path: Path | str) -> str:
    """Return the `sha256:<hex>` digest of one file's exact bytes."""

    return f"sha256:{hashlib.sha256(Path(path).read_bytes()).hexdigest()}"


def repository_root() -> Path:
    """Return the repository root that hosts this package."""

    return Path(__file__).resolve().parents[3]


def default_manifest_path() -> Path:
    """Return the committed golden-manifest location (env-overridable)."""

    override = os.environ.get(MANIFEST_ENV)
    if override:
        return Path(override)
    return repository_root() / "cpp" / "tests" / "golden" / "golden_manifest.json"


def default_artifact_dir(manifest_path: Path | str | None = None) -> Path:
    """Return the bounded artifact directory for review evidence."""

    override = os.environ.get(ARTIFACT_DIR_ENV)
    if override:
        return Path(override)
    base = Path(manifest_path) if manifest_path is not None else default_manifest_path()
    return base.parent / "artifacts"


def _require_str(document: Mapping[str, Any], key: str, where: str) -> str:
    if key not in document:
        raise GoldenManifestError(f"{where}: missing field {key!r}")
    value = document[key]
    if not isinstance(value, str) or not value:
        raise GoldenManifestError(f"{where}.{key}: expected non-empty text")
    return value


@dataclass(frozen=True)
class GoldenEntry:
    """One manifest row: golden name -> file -> schema id -> digest."""

    name: str
    file: str
    schema: str
    digest: str
    artifacts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class GoldenManifest:
    """The loaded, validated avui.golden-manifest/v1 document."""

    path: Path
    corpus_dir: Path
    corpus_path: str
    entries: Mapping[str, GoldenEntry]
    suppressed: tuple[str, ...]
    max_artifact_files: int

    def entry(self, name: str) -> GoldenEntry:
        try:
            return self.entries[name]
        except KeyError:
            raise GoldenManifestError(
                f"golden {name!r} is not declared in the manifest "
                f"{self.path}; {UPDATE_REMEDIATION}",
            ) from None

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self.entries))

    def document(self) -> dict[str, Any]:
        return {
            "$schema": GOLDEN_MANIFEST_SCHEMA,
            "corpus": {"path": self.corpus_path},
            "description": (
                "Versioned index of the shared display-list golden corpus "
                "(AVUI-TEST-046): golden name -> corpus file -> schema id "
                "-> digest, with the closed normalization declaration and the "
                "bounded review-artifact retention. Both runtimes read and "
                "write this file identically."
            ),
            "entries": {
                name: {
                    "digest": entry.digest,
                    "file": entry.file,
                    "schema": entry.schema,
                    **({"artifacts": dict(entry.artifacts)} if entry.artifacts else {}),
                }
                for name, entry in sorted(self.entries.items())
            },
            "normalization": {"suppressed": list(self.suppressed)},
            "retention": {"max_artifact_files": self.max_artifact_files},
        }

    def canonical_bytes(self) -> bytes:
        return canonical_json_bytes(self.document())

    def write(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(self.canonical_bytes())
        return self.path

    def with_entry(self, entry: GoldenEntry) -> GoldenManifest:
        entries = dict(self.entries)
        entries[entry.name] = entry
        return replace(self, entries=entries)

    def without_entry(self, name: str) -> GoldenManifest:
        entries = dict(self.entries)
        entries.pop(name, None)
        return replace(self, entries=entries)


def validate_manifest_document(document: Any) -> list[str]:
    """Validate the closed manifest shape; return human-readable failures."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["manifest: expected object"]
    if document.get("$schema") != GOLDEN_MANIFEST_SCHEMA:
        failures.append(f"$schema: expected {GOLDEN_MANIFEST_SCHEMA!r}")
    unknown = sorted(set(document) - set(_TOP_LEVEL_FIELDS))
    if unknown:
        failures.append(f"manifest: unknown top-level fields {unknown}")
    missing = sorted(set(_TOP_LEVEL_FIELDS) - set(document))
    if missing:
        failures.append(f"manifest: missing top-level fields {missing}")

    corpus = document.get("corpus")
    if not isinstance(corpus, dict) or set(corpus) != set(_CORPUS_FIELDS):
        failures.append("corpus: expected exactly a path field")
    elif not isinstance(corpus["path"], str) or not corpus["path"]:
        failures.append("corpus.path: expected non-empty text")

    normalization = document.get("normalization")
    if not isinstance(normalization, dict) or set(normalization) != {"suppressed"}:
        failures.append("normalization: expected exactly a suppressed field")
    elif not isinstance(normalization["suppressed"], list) or any(
        not isinstance(item, str) for item in normalization["suppressed"]
    ):
        failures.append("normalization.suppressed: expected an array of field names")
    elif len(set(normalization["suppressed"])) != len(normalization["suppressed"]):
        failures.append("normalization.suppressed: names must be unique")

    retention = document.get("retention")
    if not isinstance(retention, dict) or set(retention) != set(_RETENTION_FIELDS):
        failures.append("retention: expected exactly a max_artifact_files field")
    else:
        bound = retention["max_artifact_files"]
        if type(bound) is not int or bound < 1:
            failures.append("retention.max_artifact_files: expected integer >= 1")

    entries = document.get("entries")
    if not isinstance(entries, dict):
        failures.append("entries: expected an object keyed by golden name")
        return failures
    for name, entry in sorted(entries.items()):
        where = f"entries.{name}"
        if not _GOLDEN_NAME_PATTERN.fullmatch(name):
            failures.append(f"{where}: golden name must be bounded identifier text")
        if not isinstance(entry, dict):
            failures.append(f"{where}: expected an object")
            continue
        unknown = sorted(set(entry) - set(_ENTRY_FIELDS))
        if unknown:
            failures.append(f"{where}: unknown fields {unknown}")
        missing = sorted(set(_ENTRY_FIELDS) - {"artifacts"} - set(entry))
        if missing:
            failures.append(f"{where}: missing fields {missing}")
            continue
        if not _DIGEST_PATTERN.fullmatch(str(entry["digest"])):
            failures.append(f"{where}.digest: expected a sha256: prefixed digest")
        if not isinstance(entry["file"], str) or not entry["file"].endswith(".jsonl"):
            failures.append(f"{where}.file: expected a corpus .jsonl file name")
        elif "/" in entry["file"]:
            failures.append(f"{where}.file: expected a corpus-relative file name")
        if entry["schema"] != GOLDEN_SCHEMA:
            failures.append(f"{where}.schema: expected {GOLDEN_SCHEMA!r}")
        artifacts = entry.get("artifacts")
        if artifacts is None:
            continue
        if not isinstance(artifacts, dict):
            failures.append(f"{where}.artifacts: expected an object")
            continue
        for kind, artifact in sorted(artifacts.items()):
            _validate_artifact_entry(kind, artifact, f"{where}.artifacts.{kind}", failures)
    return failures


def _validate_artifact_entry(
    kind: Any,
    artifact: Any,
    where: str,
    failures: list[str],
) -> None:
    if not isinstance(kind, str) or kind not in VISUAL_ARTIFACT_KINDS:
        failures.append(
            f"{where}: visual-artifact kind must be one of "
            f"{sorted(VISUAL_ARTIFACT_KINDS)} (SVG/HTML are out of contract)",
        )
        return
    if not isinstance(artifact, dict):
        failures.append(f"{where}: expected an object")
        return
    unknown = sorted(set(artifact) - set(_ARTIFACT_FIELDS))
    if unknown:
        failures.append(f"{where}: unknown fields {unknown}")
    missing = sorted(
        {"digest", "file", "schema"}
        - set(artifact),
    )
    if missing:
        failures.append(f"{where}: missing fields {missing}")
        return
    if not _DIGEST_PATTERN.fullmatch(str(artifact["digest"])):
        failures.append(f"{where}.digest: expected a sha256: prefixed digest")
    if not isinstance(artifact["file"], str) or not artifact["file"]:
        failures.append(f"{where}.file: expected non-empty text")
    if artifact["schema"] != VISUAL_ARTIFACT_KINDS[kind]:
        failures.append(
            f"{where}.schema: expected {VISUAL_ARTIFACT_KINDS[kind]!r}",
        )
    if kind == "plain-text":
        if artifact.get("trailing") not in ("trim", "preserve"):
            failures.append(f"{where}.trailing: expected 'trim' or 'preserve'")
    else:
        region = artifact.get("region")
        if (
            not isinstance(region, dict)
            or set(region) != {"height", "width", "x", "y"}
            or any(type(region[key]) is not int for key in region)
        ):
            failures.append(f"{where}.region: expected an integer x/y/width/height")


def _resolve_corpus_dir(manifest_path: Path, document: Mapping[str, Any]) -> Path:
    raw = Path(document["corpus"]["path"])
    if raw.is_absolute():
        return raw
    candidates = (
        repository_root() / raw,
        manifest_path.parent / raw,
        manifest_path.parent.parent / raw,
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def build_golden_manifest(
    corpus_dir: Path | str,
    path: Path | str,
    *,
    corpus_path: str | None = None,
    suppressed: Sequence[str] = (),
    max_artifact_files: int = DEFAULT_MAX_ARTIFACT_FILES,
) -> GoldenManifest:
    """Build a fresh manifest indexing every golden in a corpus directory."""

    directory = Path(corpus_dir)
    manifest_path = Path(path)
    entries = {
        target.name[: -len(".jsonl")]: GoldenEntry(
            name=target.name[: -len(".jsonl")],
            file=target.name,
            schema=GOLDEN_SCHEMA,
            digest=file_digest(target),
        )
        for target in sorted(directory.glob("*.jsonl"))
    }
    relative = corpus_path if corpus_path is not None else str(directory)
    manifest = GoldenManifest(
        path=manifest_path,
        corpus_dir=directory,
        corpus_path=relative,
        entries=entries,
        suppressed=tuple(suppressed),
        max_artifact_files=max_artifact_files,
    )
    failures = validate_manifest_document(manifest.document())
    if failures:
        raise GoldenManifestError(
            f"built golden manifest is malformed: {failures[0]}",
        )
    return manifest


def load_golden_manifest(
    path: Path | str | None = None,
) -> GoldenManifest:
    """Load and validate the golden manifest (closed shape)."""

    manifest_path = Path(path) if path is not None else default_manifest_path()
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise GoldenManifestError(
            f"golden manifest not found at {manifest_path}",
        ) from error
    except json.JSONDecodeError as error:
        raise GoldenManifestError(
            f"golden manifest {manifest_path} is not valid JSON: {error}",
        ) from error
    failures = validate_manifest_document(document)
    if failures:
        raise GoldenManifestError(
            f"golden manifest {manifest_path} is malformed: {failures[0]}",
        )
    entries: dict[str, GoldenEntry] = {}
    for name, entry in document["entries"].items():
        entries[name] = GoldenEntry(
            name=name,
            file=entry["file"],
            schema=entry["schema"],
            digest=entry["digest"],
            artifacts={
                kind: dict(artifact)
                for kind, artifact in (entry.get("artifacts") or {}).items()
            },
        )
    return GoldenManifest(
        path=manifest_path,
        corpus_dir=_resolve_corpus_dir(manifest_path, document),
        corpus_path=document["corpus"]["path"],
        entries=entries,
        suppressed=tuple(document["normalization"]["suppressed"]),
        max_artifact_files=document["retention"]["max_artifact_files"],
    )


def verify_golden_manifest(manifest: GoldenManifest) -> list[str]:
    """Return integrity findings: missing files, digest drift, orphan goldens."""

    failures: list[str] = []
    for name in sorted(manifest.entries):
        entry = manifest.entries[name]
        target = manifest.corpus_dir / entry.file
        if not target.is_file():
            failures.append(f"{name}: golden file {entry.file} is missing")
            continue
        if file_digest(target) != entry.digest:
            failures.append(
                f"{name}: golden file {entry.file} digest drifted from "
                f"the manifest; {UPDATE_REMEDIATION}",
            )
    corpus_names = {
        path.name[: -len(".jsonl")] for path in manifest.corpus_dir.glob("*.jsonl")
    }
    for orphan in sorted(corpus_names - set(manifest.entries)):
        failures.append(
            f"{orphan}: corpus file is not declared in the manifest "
            f"(orphan golden); {UPDATE_REMEDIATION}",
        )
    for name, entry in sorted(manifest.entries.items()):
        if entry.file not in {f"{corpus}.jsonl" for corpus in corpus_names}:
            failures.append(f"{name}: manifest entry has no corpus file")
        for kind, artifact in sorted(entry.artifacts.items()):
            target = manifest.corpus_dir / str(artifact["file"])
            if not target.is_file():
                failures.append(f"{name}: {kind} artifact file is missing")
            elif file_digest(target) != artifact["digest"]:
                failures.append(f"{name}: {kind} artifact digest drifted")
    return failures


# ---------------------------------------------------------------------------
# Update flow (AVUI-TEST-046/047)
# ---------------------------------------------------------------------------


def update_requested() -> UpdateMode | None:
    """Return how the update flow was requested, or None for a bare run.

    `AVUI_TEST_GOLDEN_UPDATE=1`` is the explicit spelling; the legacy
    `AVUI_UPDATE_GOLDEN=1`` stays a deprecated alias for one release.
    """

    if os.environ.get(UPDATE_ENV) == "1":
        return UpdateMode.EXPLICIT
    if os.environ.get(LEGACY_UPDATE_ENV) == "1":
        return UpdateMode.DEPRECATED_ALIAS
    return None


def _bounded_diff(old_text: str, new_text: str, name: str) -> str:
    difference = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"old-{name}",
            tofile=f"new-{name}",
        )
    )
    lines = difference.splitlines(keepends=True)
    if len(lines) > MAX_DIFF_LINES:
        lines = lines[:MAX_DIFF_LINES]
        lines.append(f"... diff truncated at {MAX_DIFF_LINES} lines ...\n")
    return "".join(lines)


def _enforce_retention(artifact_dir: Path, keep: int) -> list[Path]:
    """Prune the oldest artifacts beyond the retention bound (TEST-047)."""

    if not artifact_dir.is_dir():
        return []
    artifacts = sorted(
        (path for path in artifact_dir.iterdir() if path.is_file()),
        key=lambda path: path.stat().st_mtime,
    )
    removed: list[Path] = []
    for stale in artifacts[:-keep] if len(artifacts) > keep else []:
        stale.unlink()
        removed.append(stale)
    return removed


def previous_snapshot_path(artifact_dir: Path | str, name: str) -> Path:
    """Return the bounded previous-content snapshot path for one golden.

    The regeneration-time flow snapshots the old content before
    overwriting, so the explicit update flow can always emit a true
    canonical old/new content diff as its review artifact.
    """

    return Path(artifact_dir) / f"{name}.previous.jsonl"


def _write_previous_snapshot(
    artifact_dir: Path,
    name: str,
    old_text: str,
    *,
    max_files: int,
) -> Path:
    """Snapshot the pre-regeneration content (one bounded file per golden)."""

    artifact_dir.mkdir(parents=True, exist_ok=True)
    target = previous_snapshot_path(artifact_dir, name)
    target.write_text(old_text, encoding="utf-8")
    _enforce_retention(artifact_dir, max_files)
    return target


def _write_artifact(
    artifact_dir: Path,
    filename: str,
    document: Mapping[str, Any],
    *,
    max_files: int,
) -> Path:
    artifact_dir.mkdir(parents=True, exist_ok=True)
    target = artifact_dir / filename
    target.write_bytes(canonical_json_bytes(document))
    _enforce_retention(artifact_dir, max_files)
    return target


@dataclass(frozen=True)
class GoldenUpdateRecord:
    """What one explicit update did to the manifest (review evidence)."""

    golden: str
    old_digest: str
    new_digest: str
    changed: bool
    diff_artifact: Path | None
    manifest_path: Path
    deprecated_alias: bool


@dataclass(frozen=True)
class GoldenUpdateReport:
    """The full result of `avui-test-golden update` over the corpus."""

    manifest: GoldenManifest
    changed: tuple[str, ...]
    added: tuple[str, ...]
    removed: tuple[str, ...]
    unchanged: tuple[str, ...]
    diff_artifacts: tuple[Path, ...]
    deprecated_alias: bool

    def summary(self) -> str:
        lines = [
            f"golden manifest {self.manifest.path}:",
            f"  changed {len(self.changed)}: {', '.join(self.changed) or '-'}",
            f"  added {len(self.added)}: {', '.join(self.added) or '-'}",
            f"  removed {len(self.removed)}: {', '.join(self.removed) or '-'}",
            f"  unchanged {len(self.unchanged)}",
        ]
        if self.deprecated_alias:
            lines.append(f"note: {DEPRECATED_ALIAS_NOTE}")
        return "\n".join(lines)


def _record_entry_update(
    manifest: GoldenManifest,
    name: str,
    *,
    artifact_dir: Path,
    old_text: str | None,
    new_text: str | None,
    deprecated_alias: bool,
) -> tuple[GoldenManifest, GoldenUpdateRecord]:
    """Refresh one entry's digest and emit the old/new review diff.

    ``old_text``/``new_text`` are the pre-/post-regeneration contents
    when the flow itself regenerated the golden; when the CLI only
    reconciles an out-of-band change, the old content comes from the
    bounded previous-content snapshot, and a missing snapshot is recorded
    honestly instead of silently producing an empty diff.
    """

    entry = manifest.entries.get(name)
    old_digest = entry.digest if entry is not None else "sha256:" + "0" * 64
    target = manifest.corpus_dir / f"{name}.jsonl"
    new_digest = file_digest(target)
    changed = entry is None or old_digest != new_digest
    diff_artifact: Path | None = None
    if changed:
        snapshot = previous_snapshot_path(artifact_dir, name)
        available = old_text if old_text is not None else (
            snapshot.read_text(encoding="utf-8") if snapshot.is_file() else None
        )
        diff: str | None = None
        reason: str | None = None
        if available is not None:
            diff = _bounded_diff(available, new_text or "", name)
        else:
            reason = (
                "previous content snapshot unavailable: the golden changed "
                "outside the explicit update flow"
            )
        document: dict[str, Any] = {
            "schema": UPDATE_DIFF_SCHEMA,
            "golden": name,
            "old_digest": old_digest,
            "new_digest": new_digest,
            "diff": diff,
        }
        if reason is not None:
            document["reason"] = reason
        if deprecated_alias:
            document["note"] = DEPRECATED_ALIAS_NOTE
        diff_artifact = _write_artifact(
            artifact_dir,
            f"{name}.update-diff.json",
            document,
            max_files=manifest.max_artifact_files,
        )
    new_entry = GoldenEntry(
        name=name,
        file=f"{name}.jsonl",
        schema=GOLDEN_SCHEMA,
        digest=new_digest,
        artifacts=dict(entry.artifacts) if entry is not None else {},
    )
    updated = manifest.with_entry(new_entry)
    return updated, GoldenUpdateRecord(
        golden=name,
        old_digest=old_digest,
        new_digest=new_digest,
        changed=changed,
        diff_artifact=diff_artifact,
        manifest_path=manifest.path,
        deprecated_alias=deprecated_alias,
    )


def update_golden_manifest(
    manifest: GoldenManifest,
    *,
    artifact_dir: Path | str | None = None,
    mode: UpdateMode = UpdateMode.EXPLICIT,
    names: Sequence[str] | None = None,
) -> GoldenUpdateReport:
    """Run the explicit update flow over the manifest.

    Re-indexes the corpus directory so no orphan golden files remain,
    records every digest change, and emits a canonical old/new diff as the
    review artifact for each changed golden (AVUI-TEST-046/047).
    """

    selected = set(names) if names is not None else None
    artifact_path = Path(
        artifact_dir if artifact_dir is not None else default_artifact_dir(manifest.path),
    )
    deprecated = mode is UpdateMode.DEPRECATED_ALIAS
    corpus_files = sorted(path.name for path in manifest.corpus_dir.glob("*.jsonl"))
    corpus_names = {name[: -len(".jsonl")] for name in corpus_files}
    current = manifest
    changed: list[str] = []
    added: list[str] = []
    removed: list[str] = []
    unchanged: list[str] = []
    diff_artifacts: list[Path] = []

    for name in sorted(corpus_names | set(manifest.entries)):
        if selected is not None and name not in selected:
            continue
        entry = manifest.entries.get(name)
        if name not in corpus_names:
            if entry is not None:
                current = current.without_entry(name)
                removed.append(name)
            continue
        current, record = _record_entry_update(
            current,
            name,
            artifact_dir=artifact_path,
            old_text=None,
            new_text=None,
            deprecated_alias=deprecated,
        )
        if entry is None:
            added.append(name)
        elif record.changed:
            changed.append(name)
        else:
            unchanged.append(name)
        if record.diff_artifact is not None:
            diff_artifacts.append(record.diff_artifact)

    current.write()
    _enforce_retention(artifact_path, current.max_artifact_files)
    return GoldenUpdateReport(
        manifest=current,
        changed=tuple(changed),
        added=tuple(added),
        removed=tuple(removed),
        unchanged=tuple(unchanged),
        diff_artifacts=tuple(diff_artifacts),
        deprecated_alias=deprecated,
    )


def write_golden_stream(
    name: str,
    frames: Sequence[DisplayList | str],
    *,
    manifest: GoldenManifest | None = None,
    artifact_dir: Path | str | None = None,
    mode: UpdateMode | None = None,
) -> GoldenUpdateRecord:
    """Regenerate one golden file and record the digest change.

    This is the env-driven Python half of the explicit update flow: the
    content is rewritten, the old content is snapshotted, the manifest
    entry's digest is updated, and the canonical old/new diff is emitted
    as the review artifact.
    """

    if mode is None:
        requested = update_requested()
        mode = requested if requested is not None else UpdateMode.EXPLICIT
    current = manifest if manifest is not None else load_golden_manifest()
    artifact_path = Path(
        artifact_dir if artifact_dir is not None else default_artifact_dir(current.path),
    )
    current.entry(name)
    target = current.corpus_dir / f"{name}.jsonl"
    old_text = target.read_text(encoding="utf-8") if target.is_file() else None
    payload = serialize_stream(frames)
    current.corpus_dir.mkdir(parents=True, exist_ok=True)
    if old_text is not None:
        _write_previous_snapshot(
            artifact_path,
            name,
            old_text,
            max_files=current.max_artifact_files,
        )
    target.write_text(payload, encoding="utf-8")
    updated, record = _record_entry_update(
        current,
        name,
        artifact_dir=artifact_path,
        old_text=old_text,
        new_text=payload,
        deprecated_alias=mode is UpdateMode.DEPRECATED_ALIAS,
    )
    updated.write()
    _enforce_retention(artifact_path, updated.max_artifact_files)
    return record


# ---------------------------------------------------------------------------
# Closed-normalization comparison + first-difference evidence (TEST-047)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FirstDifference:
    """The first divergence between expected and actual golden streams."""

    frame_index: int
    path: str
    cell: tuple[int, int] | None
    expected_run: Any
    actual_run: Any

    def document(self, golden: str) -> dict[str, Any]:
        return {
            "schema": FIRST_DIFFERENCE_SCHEMA,
            "golden": golden,
            "frame_index": self.frame_index,
            "path": self.path,
            "cell": (
                None
                if self.cell is None
                else {"x": self.cell[0], "y": self.cell[1]}
            ),
            "expected_run": self.expected_run,
            "actual_run": self.actual_run,
            "remediation": UPDATE_REMEDIATION,
        }


def _suppress(document: Mapping[str, Any], suppressed: Sequence[str]) -> dict[str, Any]:
    if not suppressed:
        return dict(document)
    selected: dict[str, Any] = json.loads(json.dumps(document))
    for field_path in suppressed:
        cursor: Any = selected
        parts = field_path.split(".")
        for part in parts[:-1]:
            if not isinstance(cursor, dict) or part not in cursor:
                break
            cursor = cursor[part]
        else:
            if isinstance(cursor, dict):
                cursor.pop(parts[-1], None)
    return selected


def _canonical_frame(document: Mapping[str, Any]) -> str:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _first_path(expected: Any, observed: Any, prefix: str = "") -> str | None:
    if isinstance(expected, dict) and isinstance(observed, dict):
        for key in sorted(set(expected) | set(observed)):
            child = f"{prefix}.{key}" if prefix else str(key)
            difference = _first_path(
                expected.get(key),
                observed.get(key),
                child,
            )
            if difference is not None:
                return difference
        return None
    if isinstance(expected, list) and isinstance(observed, list):
        for index in range(max(len(expected), len(observed))):
            difference = _first_path(
                expected[index] if index < len(expected) else None,
                observed[index] if index < len(observed) else None,
                f"{prefix}[{index}]",
            )
            if difference is not None:
                return difference
        return None
    if expected == observed:
        return None
    return prefix or "$"


def _cell_coordinates(frame: Any, path: str) -> tuple[int, int] | None:
    """Best-effort cell coordinates for a differing frame path."""

    match = _OPS_PATH_PATTERN.match(path)
    if match is None or not isinstance(frame, dict):
        return None
    operations = frame.get("ops")
    if not isinstance(operations, list):
        return None
    index = int(match.group(1))
    if index >= len(operations) or not isinstance(operations[index], dict):
        return None
    operation = operations[index]
    if operation.get("op") == "run":
        at = operation.get("at")
        if not isinstance(at, dict):
            return None
        base_x, base_y = int(at["x"]), int(at["y"])
        cells = operation.get("cells")
        cell_match = _CELLS_PATH_PATTERN.search(path)
        if cell_match is not None and isinstance(cells, list):
            offset = 0
            for cell in cells[: int(cell_match.group(1))]:
                offset += int(cell.get("w", 1)) if isinstance(cell, dict) else 1
            return base_x + offset, base_y
        return base_x, base_y
    if operation.get("op") == "clear":
        rect = operation.get("rect")
        if isinstance(rect, dict):
            return int(rect["x"]), int(rect["y"])
    return None


def _leaf(document: Any, path: str) -> Any:
    match = re.fullmatch(r"ops\[(\d+)\](?:\..*)?", path)
    if match is not None and isinstance(document, dict):
        operations = document.get("ops")
        if isinstance(operations, list):
            index = int(match.group(1))
            return operations[index] if index < len(operations) else None
    cursor: Any = document
    for part in re.split(r"\.(?![^\[]*\])", path):
        token = re.match(r"^[^\[]+", part)
        index_match = re.search(r"\[(\d+)\]$", part)
        if token is not None:
            if not isinstance(cursor, dict) or token.group(0) not in cursor:
                return None
            cursor = cursor[token.group(0)]
        if index_match is not None:
            index = int(index_match.group(1))
            if not isinstance(cursor, list) or index >= len(cursor):
                return None
            cursor = cursor[index]
    return cursor


def find_first_difference(
    expected_text: str,
    actual_text: str,
    *,
    suppressed: Sequence[str] = (),
) -> FirstDifference | None:
    """Locate the first divergence between two golden streams.

    A frame field counts as different unless the manifest declares it
    suppressed; the reported evidence names the frame index, the cell
    coordinates when the difference sits inside a run/clear operation, and
    the expected/actual run at that point (AVUI-TEST-047).
    """

    expected_lines = expected_text.splitlines()
    actual_lines = actual_text.splitlines()
    limit = min(len(expected_lines), len(actual_lines))
    for index in range(limit):
        expected_frame = json.loads(expected_lines[index])
        actual_frame = json.loads(actual_lines[index])
        expected_norm = _suppress(expected_frame, suppressed)
        actual_norm = _suppress(actual_frame, suppressed)
        if _canonical_frame(expected_norm) == _canonical_frame(actual_norm):
            continue
        path = _first_path(expected_norm, actual_norm)
        if path is None:
            path = "$"
        return FirstDifference(
            frame_index=index,
            path=path,
            cell=_cell_coordinates(expected_norm, path),
            expected_run=_leaf(expected_norm, path),
            actual_run=_leaf(actual_norm, path),
        )
    if len(expected_lines) == len(actual_lines):
        return None
    path = "frames"
    first_missing = expected_lines[limit] if limit < len(expected_lines) else None
    return FirstDifference(
        frame_index=limit,
        path=path,
        cell=None,
        expected_run=json.loads(first_missing) if first_missing else None,
        actual_run=(
            json.loads(actual_lines[limit]) if limit < len(actual_lines) else None
        ),
    )


def serialize_stream(frames: Sequence[DisplayList | str]) -> str:
    """Render a frame sequence as the canonical golden stream text."""

    pieces: list[str] = []
    for frame in frames:
        line = frame.serialize() if isinstance(frame, DisplayList) else frame
        pieces.append(line.rstrip("\n") + "\n")
    return "".join(pieces)


def assert_golden_stream(
    name: str,
    actual: Sequence[DisplayList | str] | str,
    *,
    manifest: GoldenManifest | None = None,
    artifact_dir: Path | str | None = None,
) -> None:
    """Compare a frame stream against the manifest-declared golden.

    Normalization is closed: only fields the manifest declares suppressed
    are ignored, any other difference fails the golden. A failure writes
    the first-difference artifact and names the explicit update flow as the
    remediation (AVUI-TEST-046/047).
    """

    current = manifest if manifest is not None else load_golden_manifest()
    entry = current.entry(name)
    target = current.corpus_dir / entry.file
    expected_text = target.read_text(encoding="utf-8")
    actual_text = actual if isinstance(actual, str) else serialize_stream(actual)
    difference = find_first_difference(
        expected_text,
        actual_text,
        suppressed=current.suppressed,
    )
    if difference is None:
        return
    artifact_path = Path(
        artifact_dir if artifact_dir is not None else default_artifact_dir(current.path),
    )
    document = difference.document(name)
    artifact: Path | None = None
    try:
        artifact = _write_artifact(
            artifact_path,
            f"{name}.first-difference.json",
            document,
            max_files=current.max_artifact_files,
        )
    except OSError:
        artifact = None
    cell = (
        "none"
        if difference.cell is None
        else f"({difference.cell[0]},{difference.cell[1]})"
    )
    raise GoldenMismatchError(
        f"golden {name!r} diverged at frame {difference.frame_index} "
        f"path {difference.path} (cell {cell}); first-difference artifact "
        f"{artifact if artifact else 'unavailable'}; {UPDATE_REMEDIATION}",
        first_difference=document,
        artifact=artifact,
    )


# ---------------------------------------------------------------------------
# Legacy assertion helpers (unchanged behavior)
# ---------------------------------------------------------------------------


def _display(value: DisplayList | str) -> DisplayList:
    if isinstance(value, DisplayList):
        return value
    if isinstance(value, str):
        return DisplayList.deserialize(value)
    raise ArgumentError(
        "display-list golden must be a DisplayList or serialized text",
        parameter="expected",
        source=_GOLDEN_SOURCE,
    )


def _pretty(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _assert_equal(expected: str, actual: str, label: str) -> None:
    if actual == expected:
        return
    difference = "".join(
        difflib.unified_diff(
            expected.splitlines(keepends=True),
            actual.splitlines(keepends=True),
            fromfile=f"expected-{label}",
            tofile=f"actual-{label}",
        )
    )
    raise AssertionError(f"{label} differs:\n{difference}")


def assert_plain_text(
    actual: HeadlessBackend | str,
    expected: str,
    *,
    trailing: TrailingSpacePolicy = TrailingSpacePolicy.TRIM,
) -> None:
    """Assert a headless canvas projection with a readable unified diff."""

    if not isinstance(expected, str):
        raise ArgumentError(
            "plain-text golden must be text",
            parameter="expected",
            source=_GOLDEN_SOURCE,
        )
    if isinstance(actual, HeadlessBackend):
        rendered = actual.plain_text(trailing)
    elif isinstance(actual, str):
        rendered = actual
    else:
        raise ArgumentError(
            "plain-text actual value must be a HeadlessBackend or text",
            parameter="actual",
            source=_GOLDEN_SOURCE,
        )
    _assert_equal(expected, rendered, "plain-text")


def assert_display_list(
    actual: DisplayList,
    expected: DisplayList | str,
    *,
    ignore_sequence: bool = False,
) -> None:
    """Assert one canonical display list, optionally ignoring frame identity."""

    if not isinstance(actual, DisplayList):
        raise ArgumentError(
            "display-list actual value must be a DisplayList",
            parameter="actual",
            source=_GOLDEN_SOURCE,
        )
    if type(ignore_sequence) is not bool:
        raise ArgumentError(
            "ignore_sequence must be a boolean",
            parameter="ignore_sequence",
            source=_GOLDEN_SOURCE,
        )
    actual_json = actual.to_json()
    expected_json = _display(expected).to_json()
    if ignore_sequence:
        actual_json["seq"] = 0
        expected_json["seq"] = 0
    _assert_equal(_pretty(expected_json), _pretty(actual_json), "display-list")


def assert_frame_sequence(
    actual: Sequence[DisplayList],
    expected: Sequence[DisplayList | str],
    *,
    ignore_sequence: bool = False,
) -> None:
    """Assert a complete ordered headless frame history."""

    if isinstance(actual, (str, bytes)) or any(
        not isinstance(frame, DisplayList) for frame in actual
    ):
        raise ArgumentError(
            "actual frames must contain DisplayList values",
            parameter="actual",
            source=_GOLDEN_SOURCE,
        )
    if isinstance(expected, (str, bytes)):
        raise ArgumentError(
            "expected frames must be a display-list sequence",
            parameter="expected",
            source=_GOLDEN_SOURCE,
        )
    if len(actual) != len(expected):
        raise AssertionError(
            f"frame count differs: expected {len(expected)}, got {len(actual)}"
        )
    for index, (actual_frame, expected_frame) in enumerate(zip(actual, expected)):
        try:
            assert_display_list(
                actual_frame,
                expected_frame,
                ignore_sequence=ignore_sequence,
            )
        except AssertionError as error:
            raise AssertionError(f"frame {index}: {error}") from error


# ---------------------------------------------------------------------------
# avui-test-golden CLI (AVUI-TEST-046)
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="avui-test-golden",
        description=(
            "Explicit golden-manifest update flow for the shared "
            "display-list corpus (AVUI-TEST-046/047)."
        ),
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="golden manifest path (default: env or the committed location)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    update = subparsers.add_parser(
        "update",
        help="record digest changes and emit the old/new review diffs",
    )
    update.add_argument(
        "names",
        nargs="*",
        help="optional golden names to update (default: the whole corpus)",
    )

    subparsers.add_parser(
        "check",
        help="verify manifest digests, coverage and orphan goldens",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for `avui-test-golden` (and `python -m avui.testing.golden`)."""

    args = _build_parser().parse_args(argv)
    try:
        manifest = load_golden_manifest(args.manifest)
    except GoldenManifestError as error:
        print(f"FAIL {error}")
        return 1
    if args.command == "check":
        findings = verify_golden_manifest(manifest)
        for finding in findings:
            print(f"FAIL {finding}")
        if findings:
            return 1
        print(
            f"golden manifest OK: {len(manifest.entries)} goldens, "
            f"{len(manifest.suppressed)} suppressed fields, "
            f"retention {manifest.max_artifact_files} artifact files"
        )
        return 0
    report = update_golden_manifest(
        manifest,
        names=args.names or None,
        mode=update_requested() or UpdateMode.EXPLICIT,
    )
    print(report.summary())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "CELL_MATRIX_SCHEMA",
    "DEPRECATED_ALIAS_NOTE",
    "DEFAULT_MAX_ARTIFACT_FILES",
    "FIRST_DIFFERENCE_SCHEMA",
    "GOLDEN_MANIFEST_SCHEMA",
    "GOLDEN_SCHEMA",
    "GoldenEntry",
    "GoldenManifest",
    "GoldenManifestError",
    "GoldenMismatchError",
    "GoldenUpdateRecord",
    "GoldenUpdateReport",
    "PLAIN_TEXT_SCHEMA",
    "UPDATE_DIFF_SCHEMA",
    "UPDATE_ENV",
    "UPDATE_REMEDIATION",
    "LEGACY_UPDATE_ENV",
    "UpdateMode",
    "VISUAL_ARTIFACT_KINDS",
    "assert_display_list",
    "assert_frame_sequence",
    "assert_golden_stream",
    "assert_plain_text",
    "build_golden_manifest",
    "canonical_json_bytes",
    "default_artifact_dir",
    "default_manifest_path",
    "file_digest",
    "find_first_difference",
    "load_golden_manifest",
    "main",
    "previous_snapshot_path",
    "repository_root",
    "serialize_stream",
    "update_golden_manifest",
    "update_requested",
    "validate_manifest_document",
    "verify_golden_manifest",
    "write_golden_stream",
]

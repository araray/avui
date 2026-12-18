"""Golden display-list manifest contract (AVUI-TEST-046/047).

The shared corpus lives under the versioned avui.golden-manifest/v1 manifest
committed at cpp/tests/golden/golden_manifest.json. These tests pin the
Python half of the contract: the committed manifest is integral and written
in the same canonical form the C++ mirror produces, normalization is closed
(a field is suppressed only when the manifest declares it), a bare-run
failure emits the first-difference artifact (frame index, cell coordinates,
expected/actual run) with the remediation naming the explicit update
flow, the update flow records digest changes and leaves no orphan goldens,
and artifact retention stays bounded.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from avui.core import Point, Size
from avui.render import Cell, Cursor, DisplayList, RunOp, Style
from avui.render.display_list import CursorShape
from avui.testing.golden import (
    DEFAULT_MAX_ARTIFACT_FILES,
    FIRST_DIFFERENCE_SCHEMA,
    GOLDEN_MANIFEST_SCHEMA,
    GOLDEN_SCHEMA,
    GoldenManifestError,
    GoldenMismatchError,
    LEGACY_UPDATE_ENV,
    UPDATE_DIFF_SCHEMA,
    UPDATE_ENV,
    UpdateMode,
    assert_golden_stream,
    build_golden_manifest,
    canonical_json_bytes,
    file_digest,
    find_first_difference,
    load_golden_manifest,
    main,
    previous_snapshot_path,
    serialize_stream,
    update_golden_manifest,
    update_requested,
    validate_manifest_document,
    verify_golden_manifest,
    write_golden_stream,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
COMMITTED_MANIFEST = (
    REPOSITORY_ROOT / "cpp" / "tests" / "golden" / "golden_manifest.json"
)
CORPUS_DIR = REPOSITORY_ROOT / "tests" / "golden" / "display-lists"


def _frames(*, seqs: tuple[int, ...] = (1, 2), text: str = "hello") -> list[DisplayList]:
    return [
        DisplayList(
            seq=seq,
            size=Size(20, 5),
            ops=(
                RunOp(
                    Point(0, 0),
                    Style(),
                    tuple(Cell(character, style=Style()) for character in text),
                ),
            ),
            cursor=Cursor(Point(len(text), 0), CursorShape.BLOCK, True, False),
            title="golden-demo",
        )
        for seq in seqs
    ]


def _sandbox(tmp_path: Path, *, suppressed: tuple[str, ...] = ()) -> tuple[Path, Path]:
    """A tmp corpus with one two-frame golden plus its manifest."""

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    manifest_path = tmp_path / "golden_manifest.json"
    frames = _frames()
    (corpus / "demo.jsonl").write_text(serialize_stream(frames), encoding="utf-8")
    manifest = build_golden_manifest(
        corpus,
        manifest_path,
        corpus_path=str(corpus),
        suppressed=suppressed,
        max_artifact_files=8,
    )
    manifest.write()
    return corpus, manifest_path


def _artifact_dir(manifest_path: Path) -> Path:
    return manifest_path.parent / "artifacts"


# ---------------------------------------------------------------------------
# Committed manifest integrity (AVUI-TEST-046)
# ---------------------------------------------------------------------------


def test_committed_manifest_is_valid_closed_and_canonical() -> None:
    document = json.loads(COMMITTED_MANIFEST.read_text(encoding="utf-8"))
    assert document["$schema"] == GOLDEN_MANIFEST_SCHEMA
    assert validate_manifest_document(document) == []
    # Canonical form: sorted keys, two-space indent, raw UTF-8, trailing
    # newline — the exact form the C++ mirror in cpp/tests/golden
    # reproduces byte-for-byte, so both runtimes write identical bytes.
    canonical = (
        json.dumps(
            document,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    assert COMMITTED_MANIFEST.read_bytes() == canonical
    assert canonical == canonical_json_bytes(document)


def test_committed_manifest_covers_the_corpus_without_orphans() -> None:
    manifest = load_golden_manifest(COMMITTED_MANIFEST)
    corpus_names = sorted(
        path.name[: -len(".jsonl")] for path in CORPUS_DIR.glob("*.jsonl")
    )
    assert manifest.names() == tuple(corpus_names)
    assert verify_golden_manifest(manifest) == []
    for name in manifest.names():
        entry = manifest.entry(name)
        assert entry.schema == GOLDEN_SCHEMA
        assert entry.file == f"{name}.jsonl"
        assert entry.digest == file_digest(CORPUS_DIR / entry.file)


def test_committed_manifest_declares_no_suppression() -> None:
    manifest = load_golden_manifest(COMMITTED_MANIFEST)
    assert manifest.suppressed == ()
    assert manifest.max_artifact_files == DEFAULT_MAX_ARTIFACT_FILES


def test_manifest_rejects_unknown_and_malformed_shapes() -> None:
    manifest = load_golden_manifest(COMMITTED_MANIFEST)
    document = manifest.document()
    document["surprise"] = True
    assert "unknown top-level fields ['surprise']" in (
        validate_manifest_document(document)[0]
    )
    broken = manifest.document()
    broken["entries"]["demo"] = {
        "digest": "not-a-digest",
        "file": "demo.jsonl",
        "schema": GOLDEN_SCHEMA,
    }
    failures = validate_manifest_document(broken)
    assert any(
        "digest: expected a sha256: prefixed digest" in failure
        for failure in failures
    )
    svg = json.loads(json.dumps(manifest.document()))
    svg["entries"]["demo"] = {
        "digest": "sha256:" + "0" * 64,
        "file": "demo.jsonl",
        "schema": GOLDEN_SCHEMA,
        "artifacts": {
            "screenshot": {
                "digest": "sha256:" + "0" * 64,
                "file": "demo.svg",
                "schema": "avui.svg/v1",
            },
        },
    }
    failures = validate_manifest_document(svg)
    assert any(
        "SVG/HTML are out of contract" in failure for failure in failures
    ), failures


def test_undeclared_golden_name_fails_closed() -> None:
    manifest = load_golden_manifest(COMMITTED_MANIFEST)
    try:
        manifest.entry("no_such_golden")
    except GoldenManifestError as error:
        assert "not declared in the manifest" in str(error)
        assert "avui-test-golden update" in str(error)
    else:
        raise AssertionError("undeclared golden must fail")


# ---------------------------------------------------------------------------
# Closed normalization (AVUI-TEST-046)
# ---------------------------------------------------------------------------


def test_only_manifest_declared_fields_are_suppressed() -> None:
    baseline = serialize_stream(_frames())
    bumped = serialize_stream(_frames(seqs=(2, 3)))
    assert find_first_difference(baseline, bumped, suppressed=()) is not None
    difference = find_first_difference(baseline, bumped, suppressed=())
    assert difference is not None
    assert difference.frame_index == 0
    assert difference.path == "seq"
    assert find_first_difference(baseline, bumped, suppressed=("seq",)) is None


def test_bare_run_fails_on_undeclared_field_difference(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    bumped = _frames(seqs=(2, 3))
    try:
        assert_golden_stream("demo", bumped, manifest=load_golden_manifest(manifest_path))
    except GoldenMismatchError as error:
        assert "frame 0" in str(error)
        assert error.first_difference["path"] == "seq"
    else:
        raise AssertionError("undeclared seq difference must fail the golden")


def test_declared_suppression_passes_the_same_difference(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path, suppressed=("seq",))
    bumped = _frames(seqs=(2, 3))
    assert_golden_stream("demo", bumped, manifest=load_golden_manifest(manifest_path))


def test_cell_content_difference_reports_cell_coordinates(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    mutated = _frames()
    mutated_ops = list(mutated[1].ops)
    cells = list(mutated_ops[0].cells)
    cells[2] = Cell("L", style=Style())
    mutated_ops[0] = RunOp(Point(0, 0), Style(), tuple(cells))
    mutated[1] = DisplayList(
        seq=mutated[1].seq,
        size=mutated[1].size,
        ops=tuple(mutated_ops),
        cursor=mutated[1].cursor,
        title=mutated[1].title,
    )
    try:
        assert_golden_stream(
            "demo",
            mutated,
            manifest=load_golden_manifest(manifest_path),
        )
    except GoldenMismatchError as error:
        first = error.first_difference
        assert first["frame_index"] == 1
        assert first["path"] == "ops[0].cells[2].g"
        assert first["cell"] == {"x": 2, "y": 0}
        assert first["expected_run"]["at"] == {"x": 0, "y": 0}
        assert first["actual_run"]["cells"][2]["g"] == "L"
    else:
        raise AssertionError("cell content difference must fail the golden")


# ---------------------------------------------------------------------------
# First-difference artifact on a bare-run failure (AVUI-TEST-047)
# ---------------------------------------------------------------------------


def test_bare_run_failure_emits_first_difference_artifact(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    artifact_dir = _artifact_dir(manifest_path)
    mutated = _frames(seqs=(1, 2), text="world")
    try:
        assert_golden_stream(
            "demo",
            mutated,
            manifest=load_golden_manifest(manifest_path),
        )
    except GoldenMismatchError:
        pass
    else:
        raise AssertionError("changed golden must fail on a bare run")
    artifact = artifact_dir / "demo.first-difference.json"
    assert artifact.is_file()
    document = json.loads(artifact.read_text(encoding="utf-8"))
    assert document["schema"] == FIRST_DIFFERENCE_SCHEMA
    assert document["golden"] == "demo"
    assert document["frame_index"] == 0
    assert document["path"] == "ops[0].cells[0].g"
    assert document["cell"] == {"x": 0, "y": 0}
    assert document["expected_run"]["cells"][0]["g"] == "h"
    assert document["actual_run"]["cells"][0]["g"] == "w"
    remediation = document["remediation"]
    assert "avui-test-golden update" in remediation
    assert "AVUI_TEST_GOLDEN_UPDATE=1" in remediation
    assert "deprecated alias" in remediation


def test_frame_count_mismatch_reports_first_missing_frame(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    shorter = _frames()[:1]
    difference = find_first_difference(
        (corpus / "demo.jsonl").read_text(encoding="utf-8"),
        serialize_stream(shorter),
        suppressed=(),
    )
    assert difference is not None
    assert difference.frame_index == 1
    assert difference.path == "frames"
    assert difference.cell is None
    assert difference.expected_run is not None
    assert difference.actual_run is None
    try:
        assert_golden_stream(
            "demo",
            shorter,
            manifest=load_golden_manifest(manifest_path),
        )
    except GoldenMismatchError as error:
        assert error.first_difference["path"] == "frames"
    else:
        raise AssertionError("frame-count mismatch must fail")


# ---------------------------------------------------------------------------
# Explicit update flow (AVUI-TEST-046/047)
# ---------------------------------------------------------------------------


def test_update_flow_records_digest_change_and_emits_review_diff(
    tmp_path: Path,
) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    artifact_dir = _artifact_dir(manifest_path)
    old_digest = load_golden_manifest(manifest_path).entry("demo").digest
    record = write_golden_stream(
        "demo",
        _frames(text="changed"),
        manifest=load_golden_manifest(manifest_path),
    )
    assert record.changed is True
    assert record.old_digest == old_digest
    manifest = load_golden_manifest(manifest_path)
    assert manifest.entry("demo").digest == record.new_digest
    assert manifest.entry("demo").digest == file_digest(corpus / "demo.jsonl")
    assert verify_golden_manifest(manifest) == []

    diff_path = artifact_dir / "demo.update-diff.json"
    assert diff_path.is_file()
    document = json.loads(diff_path.read_text(encoding="utf-8"))
    assert document["schema"] == UPDATE_DIFF_SCHEMA
    assert document["golden"] == "demo"
    assert document["old_digest"] == old_digest
    assert document["new_digest"] == record.new_digest
    assert document["diff"].startswith("--- old-demo")
    assert "+++ new-demo" in document["diff"]
    assert '"g":"a"' in document["diff"]
    assert previous_snapshot_path(artifact_dir, "demo").is_file()
    assert previous_snapshot_path(artifact_dir, "demo").read_text(
        encoding="utf-8",
    ).startswith("{\"cursor\"")


def test_unchanged_regeneration_records_no_change(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    before = load_golden_manifest(manifest_path)
    record = write_golden_stream(
        "demo",
        _frames(),
        manifest=before,
    )
    assert record.changed is False
    assert record.diff_artifact is None
    assert (
        load_golden_manifest(manifest_path).canonical_bytes()
        == before.canonical_bytes()
    )


def test_update_flow_leaves_no_orphan_goldens(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    (corpus / "orphan.jsonl").write_text(
        serialize_stream(_frames(seqs=(1,))),
        encoding="utf-8",
    )
    report = update_golden_manifest(load_golden_manifest(manifest_path))
    assert report.added == ("orphan",)
    assert verify_golden_manifest(report.manifest) == []

    (corpus / "demo.jsonl").unlink()
    report = update_golden_manifest(load_golden_manifest(manifest_path))
    assert report.removed == ("demo",)
    assert "demo" not in report.manifest.entries
    assert verify_golden_manifest(report.manifest) == []
    # No manifest entry may outlive its corpus file.
    assert set(report.manifest.entries) == {"orphan"}


def test_cli_update_reconciles_and_check_gates(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    (corpus / "demo.jsonl").write_text(
        serialize_stream(_frames(text="regenerated")),
        encoding="utf-8",
    )
    # argparse takes global options before the subcommand.
    assert main(["--manifest", str(manifest_path), "check"]) == 1
    assert main(["--manifest", str(manifest_path), "update"]) == 0
    assert main(["--manifest", str(manifest_path), "check"]) == 0
    manifest = load_golden_manifest(manifest_path)
    assert manifest.entry("demo").digest == file_digest(corpus / "demo.jsonl")
    diff_path = _artifact_dir(manifest_path) / "demo.update-diff.json"
    assert diff_path.is_file()
    document = json.loads(diff_path.read_text(encoding="utf-8"))
    assert document["diff"] is None
    assert "outside the explicit update flow" in document["reason"]


def test_update_requested_modes(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv(UPDATE_ENV, raising=False)
    monkeypatch.delenv(LEGACY_UPDATE_ENV, raising=False)
    assert update_requested() is None
    monkeypatch.setenv(UPDATE_ENV, "1")
    assert update_requested() is UpdateMode.EXPLICIT
    monkeypatch.delenv(UPDATE_ENV)
    monkeypatch.setenv(LEGACY_UPDATE_ENV, "1")
    assert update_requested() is UpdateMode.DEPRECATED_ALIAS


def test_legacy_alias_still_updates_with_deprecation_note(
    tmp_path: Path,
    monkeypatch,  # noqa: ANN001
) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    monkeypatch.delenv(UPDATE_ENV, raising=False)
    monkeypatch.setenv(LEGACY_UPDATE_ENV, "1")
    record = write_golden_stream(
        "demo",
        _frames(text="via-alias"),
        manifest=load_golden_manifest(manifest_path),
    )
    assert record.changed is True
    assert record.deprecated_alias is True
    document = json.loads(
        record.diff_artifact.read_text(encoding="utf-8"),
    ) if record.diff_artifact else None
    assert document is not None
    assert "deprecated alias for one release" in document["note"]
    assert verify_golden_manifest(load_golden_manifest(manifest_path)) == []


def test_module_entry_point_runs_check() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "avui.testing.golden",
            "check",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert "golden manifest OK" in completed.stdout


# ---------------------------------------------------------------------------
# Bounded retention (AVUI-TEST-047)
# ---------------------------------------------------------------------------


def test_artifact_retention_is_bounded(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    artifact_dir = _artifact_dir(manifest_path)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    for index in range(20):
        (artifact_dir / f"stale-{index:02d}.json").write_text("{}", encoding="utf-8")
    assert len(list(artifact_dir.iterdir())) == 20
    try:
        assert_golden_stream(
            "demo",
            _frames(text="mutated"),
            manifest=load_golden_manifest(manifest_path),
        )
    except GoldenMismatchError:
        pass
    else:
        raise AssertionError("expected a failure to trigger the artifact write")
    retained = list(artifact_dir.iterdir())
    assert len(retained) <= 8
    assert (artifact_dir / "demo.first-difference.json") in retained


def test_manifest_entries_are_bounded_by_corpus_size(tmp_path: Path) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    report = update_golden_manifest(load_golden_manifest(manifest_path))
    corpus_files = {path.name for path in corpus.glob("*.jsonl")}
    assert len(report.manifest.entries) == len(corpus_files)
    assert set(report.manifest.entries) == {
        name[: -len(".jsonl")] for name in corpus_files
    }

"""Sanctioned visual review artifacts (AVUI-TEST-048).

Exactly two artifact kinds are in contract — plain-text rows carrying the
declared TrailingSpacePolicy and region-scoped cell-matrix renders — and
both are generated from the committed headless frame: a committed
HeadlessBackend, a Canvas, or a DisplayList replayed with the backend's
own write semantics (never a second render pipeline). Both kinds are stored
beside their golden and registered in the same golden manifest, so the
manifest's digest gates cover them. SVG/HTML renders fail closed.

Scenarios that assert real terminal output declare the visible-terminal
capability in the shared acceptance framework registry; where the
environment cannot allocate a PTY the scenario skips with a permitted
reason, and the environment identity travels in the result record.

The registry/runner/result round-trip here also covers the acceptance
framework contract: AVUI-TEST-033 (new scenarios register with family,
fixture steps, and exact requirement IDs) and AVUI-TEST-056 (canonical,
integrity-checked results under the closed pass/skip state set with
permitted reasons).
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys

import pytest

from avui.backend.headless import HeadlessBackend, HeadlessConfig, TrailingSpacePolicy
from avui.core import Point, Rect, Size
from avui.errors import ArgumentError
from avui.render import Cell, Style, display_list_from_canvas
from avui.testing.artifacts import (
    CELL_MATRIX_SCHEMA,
    PLAIN_TEXT_SCHEMA,
    cell_matrix,
    committed_canvas,
    plain_text_rows,
    register_visual_artifacts,
    render_visual_artifact,
    visible_terminal_available,
    visible_terminal_capabilities,
)
from avui.testing.golden import (
    GoldenManifestError,
    build_golden_manifest,
    file_digest,
    load_golden_manifest,
    serialize_stream,
    verify_golden_manifest,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.acceptance.framework.environment import (  # noqa: E402
    capture_local_environment,
    environment_id,
)
from tests.acceptance.framework.errors import RegistrationError  # noqa: E402
from tests.acceptance.framework.registry import (  # noqa: E402
    SUPPORTED_CAPABILITIES,
    ScenarioDefinition,
    ScenarioRegistry,
    Step,
)
from tests.acceptance.framework.result import (  # noqa: E402
    STATUS_PASS,
    STATUS_SKIP,
    validate_result,
)
from tests.acceptance.framework.runner import run_scenario  # noqa: E402


def _committed_backend(*writes: tuple[Point, str]) -> HeadlessBackend:
    """A committed 5x2 headless frame with the given text runs."""

    backend = HeadlessBackend(HeadlessConfig(size=Size(5, 2)))
    backend.initialize()
    backend.begin_transaction()
    for at, text in writes:
        backend.write_run(
            at,
            Style(),
            tuple(Cell(character, style=Style()) for character in text),
        )
    assert backend.commit() is True
    return backend


def _sandbox(tmp_path: Path) -> tuple[Path, Path]:
    """A tmp corpus with one one-frame golden plus its manifest."""

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    manifest_path = tmp_path / "golden_manifest.json"
    backend = _committed_backend((Point(0, 0), "ab"))
    (corpus / "alpha.jsonl").write_text(
        serialize_stream([display_list_from_canvas(backend.committed_canvas)]),
        encoding="utf-8",
    )
    manifest = build_golden_manifest(
        corpus,
        manifest_path,
        corpus_path=str(corpus),
        max_artifact_files=8,
    )
    manifest.write()
    return corpus, manifest_path


# ---------------------------------------------------------------------------
# Plain-text rows carry the declared trailing policy (AVUI-TEST-048)
# ---------------------------------------------------------------------------


def test_plain_text_rows_declare_the_trailing_policy() -> None:
    backend = _committed_backend((Point(0, 0), "ab"))
    trimmed = plain_text_rows(backend, trailing=TrailingSpacePolicy.TRIM)
    assert trimmed["schema"] == PLAIN_TEXT_SCHEMA
    assert trimmed["trailing"] == "trim"
    assert trimmed["rows"] == ["ab", ""]
    preserved = plain_text_rows(backend, trailing=TrailingSpacePolicy.PRESERVE)
    assert preserved["schema"] == PLAIN_TEXT_SCHEMA
    assert preserved["trailing"] == "preserve"
    assert preserved["rows"] == ["ab   ", "     "]


@pytest.mark.parametrize(
    "policy",
    [TrailingSpacePolicy.TRIM, TrailingSpacePolicy.PRESERVE],
)
def test_plain_text_rows_match_the_backend_renderer(
    policy: TrailingSpacePolicy,
) -> None:
    backend = _committed_backend((Point(0, 0), "ab"), (Point(2, 1), "cd"))
    document = plain_text_rows(backend, trailing=policy)
    assert "\n".join(document["rows"]) == backend.plain_text(policy)


# ---------------------------------------------------------------------------
# Cell-matrix renders are region-scoped (AVUI-TEST-048)
# ---------------------------------------------------------------------------


def test_cell_matrix_is_region_scoped() -> None:
    backend = _committed_backend((Point(2, 1), "ab"))
    document = cell_matrix(backend, region=Rect.from_xywh(1, 0, 3, 2))
    assert document["schema"] == CELL_MATRIX_SCHEMA
    assert document["region"] == {"x": 1, "y": 0, "width": 3, "height": 2}
    rows = document["rows"]
    assert len(rows) == 2
    assert all(len(row) == 3 for row in rows)
    # The render covers exactly the declared region: (2,1) sits at row 1,
    # column 1, and cells outside the region never appear.
    assert rows[1][1]["g"] == "a"
    assert rows[1][2]["g"] == "b"
    assert rows[1][0]["g"] == " "
    assert all(cell["g"] == " " for cell in rows[0])


def test_cell_matrix_requires_a_fully_inside_region() -> None:
    backend = _committed_backend((Point(0, 0), "ab"))
    with pytest.raises(ArgumentError, match="beyond the committed frame"):
        cell_matrix(backend, region=Rect.from_xywh(3, 0, 3, 2))
    with pytest.raises(ArgumentError, match="require a region"):
        cell_matrix(backend, region=Size(5, 2))


def test_display_list_source_is_the_same_committed_frame() -> None:
    backend = _committed_backend((Point(0, 0), "ab"), (Point(2, 1), "cd"))
    display_list = display_list_from_canvas(backend.committed_canvas)
    assert committed_canvas(display_list) == backend.committed_canvas
    for policy in (TrailingSpacePolicy.TRIM, TrailingSpacePolicy.PRESERVE):
        assert plain_text_rows(display_list, trailing=policy) == plain_text_rows(
            backend,
            trailing=policy,
        )
    region = Rect.from_xywh(0, 0, 5, 2)
    assert cell_matrix(display_list, region=region) == cell_matrix(
        backend,
        region=region,
    )


# ---------------------------------------------------------------------------
# Artifacts live beside their golden in the same manifest (AVUI-TEST-048)
# ---------------------------------------------------------------------------


def test_register_visual_artifacts_stores_both_kinds_beside_the_golden(
    tmp_path: Path,
) -> None:
    corpus, manifest_path = _sandbox(tmp_path)
    backend = _committed_backend((Point(0, 0), "ab"), (Point(2, 1), "cd"))
    updated = register_visual_artifacts(
        load_golden_manifest(manifest_path),
        "alpha",
        backend,
        trailing=TrailingSpacePolicy.TRIM,
        region=Rect.from_xywh(1, 0, 3, 2),
    )
    entry = updated.entry("alpha")
    plain = entry.artifacts["plain-text"]
    matrix = entry.artifacts["cell-matrix"]
    assert plain["file"] == "alpha.plain-text.json"
    assert plain["schema"] == PLAIN_TEXT_SCHEMA
    assert plain["trailing"] == "trim"
    assert plain["digest"] == file_digest(corpus / "alpha.plain-text.json")
    assert matrix["file"] == "alpha.cell-matrix.json"
    assert matrix["schema"] == CELL_MATRIX_SCHEMA
    assert matrix["region"] == {"x": 1, "y": 0, "width": 3, "height": 2}
    assert matrix["digest"] == file_digest(corpus / "alpha.cell-matrix.json")
    assert verify_golden_manifest(updated) == []

    # The manifest on disk carries the artifacts, and a reload keeps them.
    reloaded = load_golden_manifest(manifest_path)
    assert reloaded.entry("alpha").artifacts == entry.artifacts

    # Re-registering overwrites the stored artifacts in place.
    changed = register_visual_artifacts(
        reloaded,
        "alpha",
        backend,
        trailing=TrailingSpacePolicy.PRESERVE,
        region=Rect.from_xywh(0, 0, 5, 2),
    )
    new_entry = changed.entry("alpha")
    assert new_entry.artifacts["plain-text"]["trailing"] == "preserve"
    assert new_entry.artifacts["plain-text"]["digest"] != plain["digest"]
    assert verify_golden_manifest(changed) == []

    # An undeclared golden name fails closed.
    with pytest.raises(GoldenManifestError, match="not declared"):
        register_visual_artifacts(
            changed,
            "no_such_golden",
            backend,
            trailing=TrailingSpacePolicy.TRIM,
            region=Rect.from_xywh(0, 0, 5, 2),
        )


def test_out_of_contract_kinds_and_missing_parameters_fail_closed() -> None:
    backend = _committed_backend((Point(0, 0), "ab"))
    for kind in ("svg", "html", "screenshot"):
        with pytest.raises(ArgumentError, match="out of contract"):
            render_visual_artifact(
                kind,
                backend,
                trailing=TrailingSpacePolicy.TRIM,
                region=Rect.from_xywh(0, 0, 5, 2),
            )
    with pytest.raises(ArgumentError, match="declared trailing space policy"):
        render_visual_artifact("plain-text", backend)
    with pytest.raises(ArgumentError, match="require a region"):
        render_visual_artifact("cell-matrix", backend)
    with pytest.raises(ArgumentError, match="committed headless frame"):
        render_visual_artifact(
            "plain-text",
            "not-a-source",
            trailing=TrailingSpacePolicy.TRIM,
        )


# ---------------------------------------------------------------------------
# The visible-terminal capability gate (AVUI-TEST-048)
# ---------------------------------------------------------------------------


def test_visible_terminal_probe_matches_a_direct_pty_allocation() -> None:
    try:
        master, slave = os.openpty()
    except OSError:
        available = False
    else:
        os.close(master)
        os.close(slave)
        available = True
    assert visible_terminal_available() is available
    capabilities = visible_terminal_capabilities()
    if available:
        assert capabilities == frozenset({"visible-terminal"})
    else:
        assert capabilities == frozenset()


def test_registry_supports_the_visible_terminal_capability() -> None:
    assert "visible-terminal" in SUPPORTED_CAPABILITIES
    scenario = ScenarioDefinition(
        id="AC-VISUAL-ARTIFACTS-1",
        title="visible-terminal artifact gate",
        family="golden-artifacts",
        requirements=("AVUI-TEST-048",),
        profile="TP-LOCAL",
        capabilities=("visible-terminal",),
        steps=(Step(id="probe", run=lambda context: None),),
    )
    registry = ScenarioRegistry()
    registry.register(scenario)
    assert registry.scenario_ids() == ("AC-VISUAL-ARTIFACTS-1",)
    with pytest.raises(RegistrationError, match="unsupported capability 'svg'"):
        ScenarioRegistry().register(
            ScenarioDefinition(
                id="AC-VISUAL-ARTIFACTS-2",
                title="out-of-contract capability",
                family="golden-artifacts",
                requirements=("AVUI-TEST-048",),
                profile="TP-LOCAL",
                capabilities=("svg",),
                steps=(Step(id="render", run=lambda context: None),),
            ),
        )


def test_scenario_skips_without_a_terminal_and_passes_with_one() -> None:
    scenario = ScenarioDefinition(
        id="AC-VISUAL-ARTIFACTS-3",
        title="visible-terminal scenario gate",
        family="golden-artifacts",
        requirements=("AVUI-TEST-048",),
        profile="TP-LOCAL",
        capabilities=("visible-terminal",),
        steps=(Step(id="probe", run=lambda context: None),),
    )
    registry = ScenarioRegistry()
    registry.register(scenario)
    environment = capture_local_environment(
        hardware_class="workstation",
        memory_mib=32768,
        terminal_profile="TP-LOCAL",
    )
    skipped = run_scenario(
        registry,
        "AC-VISUAL-ARTIFACTS-3",
        environment=environment,
        current_milestone="M6",
        supported_capabilities=(),
    )
    assert skipped["status"] == STATUS_SKIP
    assert skipped["skip_reason"] == "unsupported-capability"
    assert skipped["steps"] == []
    assert skipped["environment"]["environment_id"] == environment_id(environment)
    assert re.fullmatch(r"env-[0-9a-f]{12}", skipped["environment"]["environment_id"])
    assert validate_result(skipped) == []

    if visible_terminal_available():
        passed = run_scenario(
            registry,
            "AC-VISUAL-ARTIFACTS-3",
            environment=environment,
            current_milestone="M6",
            supported_capabilities=visible_terminal_capabilities(),
        )
        assert passed["status"] == STATUS_PASS
        assert [step["status"] for step in passed["steps"]] == ["pass"]
        assert validate_result(passed) == []

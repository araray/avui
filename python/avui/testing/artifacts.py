"""Sanctioned visual review artifacts (AVUI-TEST-048).

Exactly two artifact kinds are in contract: plain-text rows (carrying the
declared TrailingSpacePolicy) and region-scoped cell-matrix renders.
Both are generated from the committed headless frame — a Canvas replay
of the committed DisplayList writes, never a second render pipeline —
and both are stored beside their golden, registered in the same golden
manifest. SVG/HTML renders are out of contract and fail closed.

Scenarios that assert real terminal output declare the ``visible-terminal``
capability in the shared acceptance framework registry; the probe here
reports whether the environment can provide it (an allocatable
pseudo-terminal), and the environment identity travels in the result
record (see tests/acceptance/framework/environment.py).
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

from avui.backend.headless import HeadlessBackend, TrailingSpacePolicy
from avui.core import Point, Rect
from avui.errors import ArgumentError
from avui.render import Canvas, Cell, ClearOp, DisplayList, RunOp, cell_to_json

from .golden import (
    CELL_MATRIX_SCHEMA,
    PLAIN_TEXT_SCHEMA,
    VISUAL_ARTIFACT_KINDS,
    GoldenManifest,
    GoldenManifestError,
    canonical_json_bytes,
    file_digest,
)

__all__ = [
    "CELL_MATRIX_SCHEMA",
    "PLAIN_TEXT_SCHEMA",
    "committed_canvas",
    "replay_display_list",
    "register_visual_artifacts",
    "render_visual_artifact",
    "cell_matrix",
    "plain_text_rows",
    "visible_terminal_available",
    "visible_terminal_capabilities",
]


def replay_display_list(display_list: DisplayList) -> Canvas:
    """Replay a committed DisplayList into a Canvas.

    The writes mirror ``HeadlessBackend.write_run`` and
    ``HeadlessBackend.clear_region`` exactly, so the replay is the
    committed headless frame — never a second render pipeline.
    """

    canvas = Canvas(display_list.size)
    for operation in display_list.ops:
        if isinstance(operation, RunOp):
            for offset, cell in enumerate(operation.cells):
                if cell.continuation:
                    continue
                point = Point(operation.at.x + offset, operation.at.y)
                if canvas.in_bounds(point):
                    canvas.set_cell(
                        point,
                        replace(cell, style=operation.style),
                    )
        elif isinstance(operation, ClearOp):
            clip = operation.rect.intersection(canvas.bounds)
            for y in range(clip.top, clip.bottom):
                for x in range(clip.left, clip.right):
                    canvas.set_cell(Point(x, y), Cell.blank(operation.style))
    return canvas


def committed_canvas(source: Any) -> Canvas:
    """The committed headless frame for any supported source.

    ``source`` may be a :class:`HeadlessBackend` (its committed
    canvas), a :class:`Canvas` (already committed content), or a
    :class:`DisplayList` (replayed deterministically — see
    :func:`replay_display_list`).
    """

    if isinstance(source, HeadlessBackend):
        return source.committed_canvas
    if isinstance(source, Canvas):
        return source
    if isinstance(source, DisplayList):
        return replay_display_list(source)
    raise ArgumentError(
        "visual artifacts are generated from the committed headless "
        "frame: expected a HeadlessBackend, Canvas, or DisplayList",
        parameter="source",
        source="avui.testing.artifacts",
    )


def plain_text_rows(
    source: Any,
    *,
    trailing: TrailingSpacePolicy,
) -> dict[str, Any]:
    """Plain-text rows from the committed frame, with the declared policy."""

    if not isinstance(trailing, TrailingSpacePolicy):
        raise ArgumentError(
            "plain-text rows require a declared trailing space policy",
            parameter="trailing",
            source="avui.testing.artifacts",
        )
    canvas = committed_canvas(source)
    rows: list[str] = []
    for row in canvas.rows():
        line = "".join(cell.grapheme for cell in row if not cell.continuation)
        if trailing is TrailingSpacePolicy.TRIM:
            line = line.rstrip(" ")
        rows.append(line)
    return {
        "schema": PLAIN_TEXT_SCHEMA,
        "trailing": trailing.value,
        "rows": rows,
    }


def cell_matrix(source: Any, *, region: Rect) -> dict[str, Any]:
    """Region-scoped cell-matrix render from the committed frame.

    The region must lie fully inside the frame (closed semantics: a
    render always covers exactly the declared region).
    """

    if not isinstance(region, Rect):
        raise ArgumentError(
            "cell-matrix renders require a region",
            parameter="region",
            source="avui.testing.artifacts",
        )
    canvas = committed_canvas(source)
    if not canvas.bounds.contains_rect(region):
        raise ArgumentError(
            "cell-matrix region extends beyond the committed frame",
            parameter="region",
            source="avui.testing.artifacts",
        )
    rows: list[list[dict[str, Any]]] = []
    for y in range(region.top, region.bottom):
        rows.append(
            [
                cell_to_json(canvas.cell(Point(x, y)))
                for x in range(region.left, region.right)
            ]
        )
    return {
        "schema": CELL_MATRIX_SCHEMA,
        "region": {
            "x": region.left,
            "y": region.top,
            "width": region.size.width,
            "height": region.size.height,
        },
        "rows": rows,
    }


def render_visual_artifact(
    kind: str,
    source: Any,
    *,
    trailing: TrailingSpacePolicy | None = None,
    region: Rect | None = None,
) -> dict[str, Any]:
    """Render one sanctioned visual artifact; anything else fails closed."""

    if kind not in VISUAL_ARTIFACT_KINDS:
        raise ArgumentError(
            f"visual-artifact kind {kind!r} is out of contract; the "
            "sanctioned kinds are plain-text rows and region-scoped "
            "cell-matrix renders (SVG/HTML are out of contract)",
            parameter="kind",
            source="avui.testing.artifacts",
        )
    if kind == "plain-text":
        if not isinstance(trailing, TrailingSpacePolicy):
            raise ArgumentError(
                "plain-text rows require a declared trailing space policy",
                parameter="trailing",
                source="avui.testing.artifacts",
            )
        return plain_text_rows(source, trailing=trailing)
    if not isinstance(region, Rect):
        raise ArgumentError(
            "cell-matrix renders require a region",
            parameter="region",
            source="avui.testing.artifacts",
        )
    return cell_matrix(source, region=region)


def register_visual_artifacts(
    manifest: GoldenManifest,
    name: str,
    source: Any,
    *,
    trailing: TrailingSpacePolicy,
    region: Rect,
) -> GoldenManifest:
    """Render + store both sanctioned artifact kinds beside the golden.

    The artifact files are written next to ``<name>.jsonl`` in the
    corpus directory and registered under ``entries[name].artifacts`` in
    the same golden manifest, so both runtimes verify them with the
    manifest's digest gates.
    """

    entry = manifest.entries.get(name)
    if entry is None:
        raise GoldenManifestError(
            f"golden '{name}' is not declared in the manifest",
        )
    documents = {
        "plain-text": render_visual_artifact(
            "plain-text",
            source,
            trailing=trailing,
        ),
        "cell-matrix": render_visual_artifact(
            "cell-matrix",
            source,
            region=region,
        ),
    }
    artifacts: dict[str, dict[str, Any]] = {}
    for kind, document in documents.items():
        filename = f"{name}.{kind}.json"
        target = manifest.corpus_dir / filename
        target.write_bytes(canonical_json_bytes(document))
        artifact: dict[str, Any] = {
            "digest": file_digest(target),
            "file": filename,
            "schema": document["schema"],
        }
        if kind == "plain-text":
            artifact["trailing"] = document["trailing"]
        else:
            artifact["region"] = document["region"]
        artifacts[kind] = artifact
    updated = manifest.with_entry(replace(entry, artifacts=artifacts))
    updated.write()
    return updated


def visible_terminal_available() -> bool:
    """True when a pseudo-terminal can be allocated for a scenario."""

    try:
        master, slave = os.openpty()
    except OSError:
        return False
    os.close(master)
    os.close(slave)
    return True


def visible_terminal_capabilities() -> frozenset[str]:
    """The ``visible-terminal`` capability when the environment has a PTY."""

    if visible_terminal_available():
        return frozenset({"visible-terminal"})
    return frozenset()

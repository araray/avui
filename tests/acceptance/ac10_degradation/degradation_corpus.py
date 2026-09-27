"""AC-10 capability-degradation corpus driver (B07-S2).

Drives the AC-10 profile sweep from the committed B06 degraded-profile
corpus (``tests/a11y/corpus/profiles/profiles.json`` — the closed AC-10
color ladder; reused, not rebuilt) and the committed AC-10 fixtures:

* one deterministic headless render per ladder rung through the public
  construction path (the same loader the CLI uses), returning the canonical
  ``avui.display/v1`` bytes, the plain-text projection, the semantic
  digest, per-widget painted-cell evidence, and the ordered teardown steps;
* one subprocess probe per environment profile through the real ``avui``
  console script with the profile's environment variables set on the
  subprocess and recorded in the evidence (render-once/refusal behavior per
  AVUI-PORT-005; ``NO_COLOR``/``TERM``/``LC_ALL`` discovery per
  AVUI-STY-004).

Every helper is deterministic: virtual clock only, headless backend, no
terminal acquisition, exhaustive ordered teardown.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.backend.capabilities import (
    AttributeCapabilities,
    BackendInfo,
    CapabilityProfile,
    ColorCapabilities,
    ColorLevel,
    UnicodeCapabilities,
)
from avui.config.binding_runtime import instantiate_binding_graph
from avui.config.construction import (
    CompositionOptions,
    ConstructionPlanOptions,
    RegistryValidationOptions,
    SecurityValidationOptions,
    SemanticValidationOptions,
    load_fully_validated_app,
)
from avui.config.model_runtime import instantiate_model_graph
from avui.config.provider_runtime import instantiate_provider_graph
from avui.config.widget_runtime import instantiate_widget_forest
from avui.core import Point, Size
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter, PipelineConfig
from avui.render.display_list import DisplayList, cell_to_json, style_to_json
from avui.runtime import Application, VirtualClock
from avui.style import GlyphSet, GlyphSetKind, StyleEngine, Theme, compile_theme
from avui.tags import TagIndex
from avui.widget import SemanticTree, WidgetTree, WidgetTreeConfig
from avui.widget.widget import Widget

PACK_ROOT = Path(__file__).resolve().parent
FIXTURES = PACK_ROOT / "fixtures"

# The B06 degraded-profile corpus owns the closed AC-10 color ladder
# (AVUI-A11Y-002/006/007); AC-10 consumes it, never redefines it.
B06_LADDER_PATH = (
    PACK_ROOT.parents[2] / "tests" / "a11y" / "corpus" / "profiles" / "profiles.json"
)

REPO_ROOT = PACK_ROOT.parents[2]

# Ladder colorLevel bit counts from the B06 corpus mapped to backend levels.
_LEVEL_BITS = {
    24: ColorLevel.TRUECOLOR,
    8: ColorLevel.COLORS_256,
    4: ColorLevel.COLORS_16,
    3: ColorLevel.COLORS_8,
    1: ColorLevel.MONO,
}

# Ordered teardown asserted after every render session (cleanup evidence).
TEARDOWN_ORDER = (
    "bindings",
    "providers",
    "tree-unmount",
    "tree-close",
    "forest",
    "models",
    "backend",
)

# Rungs that render headlessly. The ``dumb`` rung is a subprocess-only path
# (render-once, AVUI-PORT-005) and is excluded from display-list renders.
RENDERABLE_RUNGS = ("truecolor", "256", "16", "8", "mono", "ascii")

DEFAULT_THEME_NAME = "avui-default"

# Module-level singleton: the pack renders every fixture at 80x24.
DEFAULT_VIEWPORT = Size(80, 24)


def fixture_path(name: str) -> Path:
    return FIXTURES / name


@dataclass(frozen=True, slots=True)
class LadderRung:
    """One entry of the shared B06 AC-10 color ladder."""

    name: str
    level: ColorLevel
    env: dict[str, str]
    ascii_glyphs: bool


def load_ladder() -> tuple[LadderRung, ...]:
    """Load the closed ladder from the B06 degraded-profile corpus."""

    document = json.loads(B06_LADDER_PATH.read_text(encoding="utf-8"))
    if document.get("$schema") != "avui.a11y-corpus/v1":
        raise ValueError("B06 degraded-profile corpus schema mismatch")
    rungs = []
    for entry in document["colorLadder"]:
        bits = entry["colorLevel"]
        if bits not in _LEVEL_BITS:
            raise ValueError(f"unknown ladder color level {bits!r}")
        rungs.append(
            LadderRung(
                name=entry["profile"],
                level=_LEVEL_BITS[bits],
                env=dict(entry.get("environment", {})),
                ascii_glyphs=entry.get("unicode") == "ascii",
            )
        )
    names = [rung.name for rung in rungs]
    if names != list(RENDERABLE_RUNGS) + ["dumb"]:
        raise ValueError(f"B06 ladder rungs drifted: {names}")
    return tuple(rungs)


def renderable_rungs() -> tuple[LadderRung, ...]:
    return tuple(rung for rung in load_ladder() if rung.name in RENDERABLE_RUNGS)


def dumb_rung() -> LadderRung:
    for rung in load_ladder():
        if rung.name == "dumb":
            return rung
    raise ValueError("B06 ladder declares no dumb rung")


def capability_profile(rung: LadderRung, size: Size) -> CapabilityProfile:
    """The immutable per-frame profile the ladder rung declares."""

    ascii_only = rung.ascii_glyphs or rung.name == "dumb"
    utf8 = not ascii_only
    return CapabilityProfile(
        backend=BackendInfo("headless", "1.0"),
        size=size,
        color=ColorCapabilities(
            level=rung.level,
            no_color="NO_COLOR" in rung.env,
        ),
        unicode=UnicodeCapabilities(utf8=utf8, emoji_wide=utf8),
        attributes=AttributeCapabilities(),
    )


def _canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )


@dataclass(slots=True)
class _RenderSession:
    """Live construction objects for one render, closed in fixed order."""

    application: Any
    graph: Any
    forest: Any
    providers: Any
    bindings: Any
    backend: HeadlessBackend
    tree: WidgetTree
    closed_steps: list[str] = field(default_factory=list)

    def close(self) -> None:
        for name, closer in (
            ("bindings", self.bindings.close),
            ("providers", self.providers.close),
            ("tree-unmount", self.tree.shutdown_unmount_all),
            ("tree-close", self.tree.close),
            ("forest", self.forest.close),
            ("models", self.graph.close),
            ("backend", self.backend.shutdown),
        ):
            try:
                closer()
            finally:
                self.closed_steps.append(name)


@dataclass(frozen=True, slots=True)
class ProbeEvidence:
    """Everything one deterministic AC-10 render observes."""

    rung: LadderRung
    display: DisplayList
    display_canonical: str
    plain_text: str
    semantic: str
    widget_rows: dict[str, list[list[Any]]]
    widget_semantics: dict[str, str]
    color_kinds: dict[str, Any]
    closed_steps: tuple[str, ...]


def _classify_colors(document: Any) -> dict[str, Any]:
    """Classify every non-default fg/bg color in a display-list document."""

    kinds: dict[str, int] = {}
    indexes: list[int] = []
    distinct: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("fg", "bg"):
                if key in node and node[key] is not None:
                    color = node[key]
                    if "r" in color:
                        kind = "rgb"
                    elif "i" in color:
                        kind = "indexed"
                        indexes.append(color["i"])
                    elif "n" in color:
                        kind = "named"
                        indexes.append(color["n"])
                    else:  # pragma: no cover - closed color JSON shape
                        kind = "unknown"
                    kinds[kind] = kinds.get(kind, 0) + 1
                    distinct.add(_canonical(color))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(document)
    return {
        "kinds": dict(sorted(kinds.items())),
        "color_count": sum(kinds.values()),
        "distinct_colors": len(distinct),
        "max_index": max(indexes) if indexes else None,
    }


def _paint_rows(widget: Widget) -> list[list[Any]]:
    """Glyph+style rows of one widget painted alone (identity probe)."""

    content = widget.content_rect
    if content.size.width <= 0 or content.size.height <= 0:
        return []
    canvas = Canvas(content.size)
    painter = Painter(canvas, canvas.bounds)
    widget.paint(painter)
    return [
        [
            cell_to_json(canvas.cell(Point(x, y)))["g"]
            for x in range(canvas.size.width)
        ]
        + [style_to_json(canvas.cell(Point(0, y)).style)]
        for y in range(canvas.size.height)
    ]


def _compile_theme(
    document: Any,
    rung: LadderRung,
    types: Any,
    *,
    theme_name: str | None,
) -> Any:
    """Compile the document's inline theme or the default theme."""

    if theme_name is None:
        theme = Theme(name=DEFAULT_THEME_NAME, version="1.0.0")
        theme.glyph_sets = [GlyphSet.ascii(), GlyphSet.light()]
    else:
        themes = document.value.get("themes") if document is not None else None
        found = None
        if isinstance(themes, list):
            for candidate in themes:
                if (
                    isinstance(candidate, dict)
                    and candidate.get("name") == theme_name
                ):
                    found = candidate
                    break
        if found is None:
            raise ValueError(f"document declares no inline theme {theme_name!r}")
        styles = dict(found.get("styles", {}))
        styles["schema"] = Theme.SCHEMA
        styles["name"] = theme_name
        styles["version"] = str(found.get("version", "1.0.0"))
        theme = Theme.from_json(styles)
        theme.glyph_sets = [GlyphSet.ascii(), GlyphSet.light()]
    theme.requested_glyph_set = (
        GlyphSetKind.ASCII if rung.ascii_glyphs else GlyphSetKind.LIGHT
    )
    compiled = compile_theme(theme, types)
    if compiled.theme is None:
        raise ValueError(f"theme failed to compile: {compiled.diagnostics}")
    return compiled.theme


def render_probe(
    document_path: Path,
    rung: LadderRung,
    *,
    size: Size = DEFAULT_VIEWPORT,
    theme_name: str | None = None,
    profile_override: str | None = None,
) -> ProbeEvidence:
    """Render one fixture under one ladder rung, headless and deterministic."""

    result = load_fully_validated_app(
        document_path,
        CompositionOptions(),
        registry_options=RegistryValidationOptions(
            profile_override=profile_override
        ),
        semantic_options=SemanticValidationOptions(),
        security_options=SecurityValidationOptions(),
        construction_options=ConstructionPlanOptions(),
    )
    if not result.ok or result.plan is None or result.source.document is None:
        diagnostics = [
            f"{item.code}: {item.message}" for item in result.source.diagnostics
        ]
        raise ValueError(f"fixture {document_path.name} failed to load: {diagnostics[:4]}")
    plan = result.plan
    application_value = plan.value["application"]
    application = Application(application_value["id"])
    graph = instantiate_model_graph(plan, application)
    forest = instantiate_widget_forest(plan, models=graph.registry)
    providers = instantiate_provider_graph(plan, application)
    bindings = instantiate_binding_graph(
        plan, application, graph.registry, forest, providers.manager
    )
    if not forest.views or not forest.views[0].roots:
        raise ValueError(f"fixture {document_path.name} has no renderable root")

    backend = HeadlessBackend(
        HeadlessConfig(size), profile=capability_profile(rung, size)
    )
    capabilities = backend.initialize()
    tags = TagIndex()
    for identifier in forest.widget_ids:
        widget = forest.find(identifier)
        if widget is None or not tags.types.register_type(widget.type_name):
            raise ValueError(f"widget type for {identifier!r} not registerable")
    compiled_theme = _compile_theme(
        result.source.document, rung, tags.types, theme_name=theme_name
    )
    pipeline = FramePipeline(
        backend, VirtualClock(), PipelineConfig(target_fps=30)
    )
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=tags,
            style_engine=StyleEngine(compiled_theme, capabilities),
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            scheduler=application.scheduler,
        )
    )
    session = _RenderSession(
        application=application,
        graph=graph,
        forest=forest,
        providers=providers,
        bindings=bindings,
        backend=backend,
        tree=tree,
    )
    try:
        for root in forest.views[0].roots:
            tree.mount_root(root)
        application.queue.drain()
        metrics = pipeline.render_frame_now()
        if metrics is None or not metrics.commit_succeeded:
            raise ValueError(f"headless frame did not commit for rung {rung.name}")
        display = backend.snapshot()
        widget_rows = {
            identifier: _paint_rows(widget)
            for identifier in sorted(forest.widget_ids)
            if (widget := forest.find(identifier)) is not None
        }
        widget_semantics = {
            identifier: _canonical(widget.inspect())
            for identifier in sorted(forest.widget_ids)
            if (widget := forest.find(identifier)) is not None
        }
        document = display.to_json()
        evidence = ProbeEvidence(
            rung=rung,
            display=display,
            display_canonical=_canonical(document),
            plain_text=backend.plain_text(),
            semantic=SemanticTree(tree).serialize(),
            widget_rows=widget_rows,
            widget_semantics=widget_semantics,
            color_kinds=_classify_colors(document),
            closed_steps=(),
        )
    finally:
        session.close()
    return ProbeEvidence(
        rung=rung,
        display=evidence.display,
        display_canonical=evidence.display_canonical,
        plain_text=evidence.plain_text,
        semantic=evidence.semantic,
        widget_rows=evidence.widget_rows,
        widget_semantics=evidence.widget_semantics,
        color_kinds=evidence.color_kinds,
        closed_steps=tuple(session.closed_steps),
    )


# -- subprocess probes -------------------------------------------------------


def avui_binary() -> str:
    """Resolve the ``avui`` console script of the environment under test."""

    exe = Path(sys.executable)
    candidates = [exe.with_name("avui")]
    which = shutil.which("avui")
    if which:
        candidates.append(Path(which))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise FileNotFoundError(
        "avui console script not found next to sys.executable"
    )


@dataclass(frozen=True, slots=True)
class CliOutcome:
    """One recorded subprocess probe (env profile is part of the evidence)."""

    argv: tuple[str, ...]
    env: dict[str, str]
    returncode: int
    stdout_bytes: bytes
    stderr_bytes: bytes

    @property
    def stdout_ascii(self) -> bool:
        return all(byte < 128 for byte in self.stdout_bytes)

    def stdout_text(self) -> str:
        return self.stdout_bytes.decode("utf-8", errors="replace")

    def stderr_text(self) -> str:
        return self.stderr_bytes.decode("utf-8", errors="replace")


def run_cli(
    args: tuple[str, ...],
    env: dict[str, str],
    *,
    timeout_s: int = 120,
) -> CliOutcome:
    """Run the real CLI in a subprocess with exactly the given environment."""

    binary = avui_binary()
    argv = (binary, *args)
    completed = subprocess.run(
        argv,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        cwd=str(REPO_ROOT),
        timeout=timeout_s,
        check=False,
    )
    return CliOutcome(
        argv=argv,
        env=dict(env),
        returncode=completed.returncode,
        stdout_bytes=completed.stdout,
        stderr_bytes=completed.stderr,
    )


def doctor_capabilities(env: dict[str, str]) -> dict[str, Any]:
    """Discover the terminal capability profile via ``avui doctor`` JSON."""

    outcome = run_cli(("doctor", "--format", "json"), env)
    if outcome.returncode != 0:
        raise ValueError(
            "avui doctor failed: " + outcome.stderr_text()[:400]
        )
    document = json.loads(outcome.stdout_text())
    for check in document.get("checks", []):
        if check.get("id") == "terminal.capabilities":
            return check["details"]["capabilities"]
    raise ValueError("doctor report carries no terminal.capabilities check")


__all__ = [
    "B06_LADDER_PATH",
    "FIXTURES",
    "RENDERABLE_RUNGS",
    "REPO_ROOT",
    "TEARDOWN_ORDER",
    "CliOutcome",
    "LadderRung",
    "ProbeEvidence",
    "avui_binary",
    "capability_profile",
    "doctor_capabilities",
    "dumb_rung",
    "fixture_path",
    "load_ladder",
    "render_probe",
    "renderable_rungs",
    "run_cli",
]

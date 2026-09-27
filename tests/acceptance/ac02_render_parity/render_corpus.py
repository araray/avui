"""AC-02 render-parity corpus driver (B07-S2).

Renders one implementation-neutral ``avui.app/v1`` composition under one
declared capability profile through the real Python frame pipeline — the same
public construction path the CLI uses — and returns the canonical
``avui.display/v1`` bytes, the semantic-tree digest, and widget-level
paint-twice/state-digest evidence (AVUI-REN-003/005/006, AVUI-BCK-006,
AVUI-TEST-031).

Every helper here is deterministic: no wall clock (``VirtualClock``), no
terminal acquisition (``HeadlessBackend``), providers constructed but inert
for the rendered frame, and exhaustive ordered teardown whose completed steps
are recorded so scenarios can assert cleanup (``closed_steps``).
"""

from __future__ import annotations

import json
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

PACK_ROOT = Path(__file__).resolve().parent
FIXTURES = PACK_ROOT / "fixtures"
GOLDENS = PACK_ROOT / "goldens"

_LEVELS = {
    "mono": ColorLevel.MONO,
    "8": ColorLevel.COLORS_8,
    "16": ColorLevel.COLORS_16,
    "256": ColorLevel.COLORS_256,
    "truecolor": ColorLevel.TRUECOLOR,
}

# One render commits this many frames: an initial frame plus repaints after a
# full-damage promotion, giving the recording envelope a strictly increasing
# frame sequence and the scenario a pipeline-level paint-twice observation.
FRAMES_PER_RENDER = 3

TEARDOWN_ORDER = (
    "bindings",
    "providers",
    "tree-unmount",
    "tree-close",
    "forest",
    "models",
    "backend",
)


def load_corpus() -> dict[str, Any]:
    """Load and structurally check the committed corpus catalog."""

    document = json.loads((FIXTURES / "corpus.json").read_text(encoding="utf-8"))
    if document.get("$schema") != "avui.ac02-corpus/v1":
        raise ValueError("corpus catalog schema mismatch")
    for composition in document["compositions"]:
        path = FIXTURES / composition["document"]
        if not path.is_file():
            raise ValueError(f"missing composition document {path}")
    for profile in document["profiles"]:
        if profile["colorLevel"] not in _LEVELS:
            raise ValueError(f"unknown color level {profile['colorLevel']!r}")
    return document


def golden_path(composition_id: str, profile_id: str) -> Path:
    return GOLDENS / f"{composition_id}.{profile_id}.json"


def semantic_golden_path(composition_id: str) -> Path:
    return GOLDENS / f"{composition_id}.semantic.json"


@dataclass(frozen=True, slots=True)
class CorpusPair:
    """One composition x profile cell of the AC-02 corpus."""

    composition_id: str
    document: Path
    profile_id: str
    profile: dict[str, Any]
    theme: str
    viewport: Size


def corpus_pairs(corpus: dict[str, Any]) -> tuple[CorpusPair, ...]:
    viewport = Size(corpus["viewport"]["width"], corpus["viewport"]["height"])
    pairs = [
        CorpusPair(
            composition_id=composition["id"],
            document=FIXTURES / composition["document"],
            profile_id=profile["id"],
            profile=profile,
            theme=corpus["theme"],
            viewport=viewport,
        )
        for composition in corpus["compositions"]
        for profile in corpus["profiles"]
    ]
    return tuple(sorted(pairs, key=lambda pair: (pair.composition_id, pair.profile_id)))


def capability_profile(pair: CorpusPair) -> CapabilityProfile:
    """Build the immutable per-frame profile the corpus entry declares."""

    entry = pair.profile
    level = _LEVELS[entry["colorLevel"]]
    utf8 = bool(entry["utf8"])
    return CapabilityProfile(
        backend=BackendInfo("headless", "1.0"),
        size=pair.viewport,
        color=ColorCapabilities(level=level, no_color=bool(entry["noColor"])),
        unicode=UnicodeCapabilities(utf8=utf8, emoji_wide=utf8),
        attributes=AttributeCapabilities(),
    )


def _compile_theme(pair: CorpusPair, types: Any) -> Any:
    """Compile the corpus theme with the profile's glyph-set request."""

    theme = Theme(name="avui-default", version="1.0.0")
    theme.glyph_sets.append(GlyphSet.ascii())
    theme.glyph_sets.append(GlyphSet.light())
    requested = pair.profile.get("glyphs", "light")
    theme.requested_glyph_set = GlyphSetKind(requested)
    if pair.theme != "parity-truecolor":
        raise ValueError(f"corpus references unknown theme {pair.theme!r}")
    # Inline theme defaults: the corpus documents carry the theme inline; the
    # default-theme branch below is only for documents without one.
    compiled = compile_theme(theme, types)
    if compiled.theme is None:
        raise ValueError(f"corpus theme failed to compile: {compiled.diagnostics}")
    return compiled.theme


def _inline_compiled_theme(
    pair: CorpusPair, document: Any, types: Any
) -> Any:
    """Compile the document's declared inline theme (parity-truecolor)."""

    themes = document.value.get("themes") if document is not None else None
    if not isinstance(themes, list):
        return _compile_theme(pair, types)
    for candidate in themes:
        if not isinstance(candidate, dict) or candidate.get("name") != pair.theme:
            continue
        styles = dict(candidate.get("styles", {}))
        styles["schema"] = Theme.SCHEMA
        styles["name"] = pair.theme
        styles["version"] = str(candidate.get("version", "1.0.0"))
        theme = Theme.from_json(styles)
        theme.glyph_sets = [GlyphSet.ascii(), GlyphSet.light()]
        requested = pair.profile.get("glyphs", "light")
        theme.requested_glyph_set = GlyphSetKind(requested)
        compiled = compile_theme(theme, types)
        if compiled.theme is None:
            raise ValueError(
                f"inline theme failed to compile: {compiled.diagnostics}"
            )
        return compiled.theme
    raise ValueError(f"document declares no inline theme {pair.theme!r}")


def _widget_evidence(
    session: _RenderSession,
) -> tuple[dict[str, str], dict[str, dict[str, bool]]]:
    """Per-widget paint-twice, measure-twice, and state digests."""

    digests: dict[str, str] = {}
    purity: dict[str, dict[str, bool]] = {}
    for widget_id in sorted(session.forest.widget_ids):
        widget = session.forest.find(widget_id)
        if widget is None:
            continue
        address = widget.address
        content = widget.content_rect
        measure_first = widget.measure(session.viewport)
        measure_second = widget.measure(session.viewport)
        state_before = _canonical(widget.inspect())
        rows: list[list[Any]] = []
        if content.size.width > 0 and content.size.height > 0:
            for _ in range(2):
                canvas = Canvas(content.size)
                painter = Painter(canvas, canvas.bounds)
                widget.paint(painter)
                rows.append(_canvas_digest_rows(canvas))
        else:
            rows = [[], []]
        state_after = _canonical(widget.inspect())
        digests[address] = _canonical(
            {
                "measure": [measure_first.width, measure_first.height],
                "measure_twice": [measure_second.width, measure_second.height],
                "paint_rows_first": rows[0] if rows else [],
                "paint_rows_second": rows[1] if len(rows) > 1 else [],
                "state_before": state_before,
                "state_after": state_after,
            }
        )
        purity[address] = {
            "measure_twice": measure_first == measure_second,
            "paint_twice": (rows[0] if rows else []) == (rows[1] if len(rows) > 1 else []),
            "state_stable": state_before == state_after,
        }
    return digests, purity


def _canvas_digest_rows(canvas: Canvas) -> list[list[Any]]:
    return [
        [
            cell_to_json(canvas.cell(Point(x, y)))["g"]
            for x in range(canvas.size.width)
        ]
        + [style_to_json(canvas.cell(Point(0, y)).style)]
        for y in range(canvas.size.height)
    ]


def _canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )


@dataclass(slots=True)
class _RenderSession:
    plan: Any
    application: Any
    graph: Any
    forest: Any
    providers: Any
    bindings: Any
    backend: HeadlessBackend
    tree: WidgetTree
    pipeline: FramePipeline
    viewport: Size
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
class FrameEvidence:
    """Everything one deterministic corpus render observes."""

    pair: CorpusPair
    display: DisplayList
    display_canonical: str
    frames: tuple[DisplayList, ...]
    semantic: str
    plain_text: str
    widget_digests: dict[str, str]
    widget_purity: dict[str, dict[str, bool]]
    closed_steps: tuple[str, ...]


def render_pair(pair: CorpusPair) -> FrameEvidence:
    """Render one corpus cell headlessly under the declared profile."""

    result = load_fully_validated_app(
        pair.document,
        CompositionOptions(),
        registry_options=RegistryValidationOptions(),
        semantic_options=SemanticValidationOptions(),
        security_options=SecurityValidationOptions(),
        construction_options=ConstructionPlanOptions(),
    )
    if not result.ok or result.plan is None or result.source.document is None:
        diagnostics = [
            f"{item.code}: {item.message}" for item in result.source.diagnostics
        ]
        raise ValueError(f"corpus document failed to load: {diagnostics[:4]}")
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
        raise ValueError("corpus document has no renderable root")

    backend = HeadlessBackend(
        HeadlessConfig(pair.viewport), profile=capability_profile(pair)
    )
    capabilities = backend.initialize()
    tags = TagIndex()
    for identifier in forest.widget_ids:
        widget = forest.find(identifier)
        if widget is None or not tags.types.register_type(widget.type_name):
            raise ValueError(f"widget type for {identifier!r} not registerable")
    compiled_theme = _inline_compiled_theme(pair, result.source.document, tags.types)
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
        plan=plan,
        application=application,
        graph=graph,
        forest=forest,
        providers=providers,
        bindings=bindings,
        backend=backend,
        tree=tree,
        pipeline=pipeline,
        viewport=pair.viewport,
    )
    committed = 0
    try:
        for root in forest.views[0].roots:
            tree.mount_root(root)
        application.queue.drain()
        for index in range(FRAMES_PER_RENDER):
            if index:
                pipeline.invalidate_all()
            metrics = pipeline.render_frame_now()
            if metrics is None or not metrics.commit_succeeded:
                raise ValueError(f"headless frame {index} did not commit")
            committed += 1
        display = backend.snapshot()
        frames = backend.recorded_frames
        if len(frames) != committed:
            raise ValueError(
                f"backend recorded {len(frames)} frames for {committed} commits"
            )
        digests, purity = _widget_evidence(session)
        evidence = FrameEvidence(
            pair=pair,
            display=display,
            display_canonical=_canonical(display.to_json()),
            frames=frames,
            semantic=SemanticTree(tree).serialize(),
            plain_text=backend.plain_text(),
            widget_digests=digests,
            widget_purity=purity,
            closed_steps=(),
        )
    finally:
        session.close()
    return FrameEvidence(
        pair=pair,
        display=evidence.display,
        display_canonical=evidence.display_canonical,
        frames=evidence.frames,
        semantic=evidence.semantic,
        plain_text=evidence.plain_text,
        widget_digests=evidence.widget_digests,
        widget_purity=evidence.widget_purity,
        closed_steps=tuple(session.closed_steps),
    )


def write_goldens() -> list[Path]:
    """Regenerate every committed golden artifact from live renders.

    Determinism contract: running this against an unchanged implementation
    rewrites byte-identical files (``git diff`` stays empty). The committed
    goldens are the corpus artifacts of AVUI-TEST-031; regeneration is a
    conscious corpus change, never a silent retry.
    """

    corpus = load_corpus()
    written: list[Path] = []
    semantics: dict[str, str] = {}
    for pair in corpus_pairs(corpus):
        evidence = render_pair(pair)
        path = golden_path(pair.composition_id, pair.profile_id)
        path.write_text(evidence.display_canonical + "\n", encoding="utf-8")
        written.append(path)
        semantics.setdefault(pair.composition_id, evidence.semantic)
    for composition_id, semantic in sorted(semantics.items()):
        path = semantic_golden_path(composition_id)
        path.write_text(semantic + "\n", encoding="utf-8")
        written.append(path)
    return written


__all__ = [
    "FIXTURES",
    "FRAMES_PER_RENDER",
    "GOLDENS",
    "TEARDOWN_ORDER",
    "CorpusPair",
    "FrameEvidence",
    "capability_profile",
    "corpus_pairs",
    "golden_path",
    "load_corpus",
    "render_pair",
    "semantic_golden_path",
    "write_goldens",
]

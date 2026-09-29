"""The local Python benchmark suite.

Setup happens once per case build; ``sample()`` measures only the declared
operation. Every case measures an exact dataset (declared verbatim in its
``dataset`` field) and carries an honestly labeled provisional threshold
(AVUI-PERF-006, AVUI-TEST-040): local evidence, never release gates.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.control import (
    ControlEnvelope,
    decode_control_envelope,
    encode_control_envelope,
)
from avui.core import Point, Rect, Size, Visibility
from avui.data import ObjectModel
from avui.data import BindingDeclaration
from avui.data.binding_engine import BindingEngine
from avui.data.binding_resolution import BindingContext
from avui.data.binding import WidgetBindingRegistry
from avui.data.manager import ProviderManager
from avui.data.models import ModelRegistry
from avui.data.transforms import TransformRegistry
from avui.layout import (
    Axis,
    BoxModel,
    LayoutContext,
    LayoutNode,
    Length,
    OverflowPolicy,
    StackLayout,
)
from avui.observability import ObservabilitySession
from avui.persistence import (
    SnapshotEnvelope,
    SnapshotSection,
    encode_snapshot,
)
from avui.render import (
    Canvas,
    FramePipeline,
    Paintable,
    Painter,
    PipelineConfig,
    Style,
    diff_frames,
)
from avui.runtime import Application, Lane, Message, RuntimeQueue, VirtualClock
from avui.tags import Tag, TagAssignment, TagIndex, Provenance
from avui.tags.predicate import compile_query
from avui.widgets import visible_rows, compute_visible_range

_REPO_ROOT = Path(__file__).resolve().parents[4]
_ENVELOPE_CORPUS = _REPO_ROOT / "tests" / "control" / "envelopes.json"

# --- dataset constants (declared verbatim in each record) -------------------

_FULL_FRAME_SIZE = Size(80, 24)
_FULL_FRAME_WIDGETS = 5
_INCREMENTAL_SIZE = Size(120, 40)
_INCREMENTAL_WIDGETS = 12
_LAYOUT_CONTAINERS = 10
_LAYOUT_LEAVES = 20
_TAG_NODES = 10_000
_TAG_FANOUT = 4
_PARSER_DOCUMENT_BYTES = 32 * 1024
_QUEUE_MESSAGES = 4096
_QUEUE_BATCH = 256
_QUEUE_ROUNDS = 16
_QUEUE_BATCH_CAP = 64
_VIRTUALIZATION_ROWS = 100_000
_VIRTUALIZATION_VIEWPORT = 40
_VIRTUALIZATION_OVERSCAN = 2
_VIRTUALIZATION_SAMPLES = 1000
_SNAPSHOT_SECTIONS = 1_024
_BINDING_TARGETS = 10
_BINDING_UPDATES = 1_000
_OVERHEAD_FRAMES = 20

# Provisional ceilings (Table 15.15 rows and legacy baselines; never
# gates). Recalibrated 2026-09-29 to the measured reality of the Python
# realization after the commit-path deep-copy elimination (ADR-0010,
# owner decision P2=revise); still provisional, still revisable.
_FRAME_5W_P95 = 0.100
_FRAME_INCREMENTAL_P95 = 0.150
_FRAME_FULL_P95 = 0.050
_PARSER_YAML_P95 = 0.500
_FRAME_DIFF_P95 = 0.030
_TAGS_P95 = 0.020
_LAYOUT_P95 = 0.010
_DERIVED = (
    "provisional: local engineering budget derived from the Table 15.15 "
    "provisional ceilings; not a release gate (AVUI-PERF-006, TEST-040)"
)
_LEGACY = (
    "provisional: legacy source-draft baseline [SRC-B 4.6]; forbidden as a "
    "gate until reproduced in a recorded Table 16.10 environment"
)


class _TextWidget(Paintable):
    """A minimal text-painting node whose content can change per frame."""

    def __init__(self, text: str, at: Point, style: Style = Style()) -> None:
        self.text = text
        self.at = at
        self.style = style

    def measure(self, available: Size) -> Size:
        return Size(min(len(self.text), available.width), min(1, available.height))

    def arrange(self, final_rect: Rect) -> None:
        del final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(self.at, self.text, self.style)


def _pipeline(
    size: Size, widgets: int, text: str
) -> tuple[VirtualClock, HeadlessBackend, FramePipeline, list[_TextWidget]]:
    backend = HeadlessBackend(HeadlessConfig(size=size))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock, PipelineConfig(target_fps=120))
    nodes: list[_TextWidget] = []
    for index in range(widgets):
        row = index % (size.height - 1)
        column = (index * 13) % max(1, size.width - len(text))
        node = _TextWidget(f"{text}{index:02d}", Point(column, row))
        nodes.append(node)
        pipeline.mount(f"w{index}", node)
    pipeline.invalidate_all()
    metrics = pipeline.render_frame()
    if metrics is None or not metrics.commit_succeeded:
        raise RuntimeError("benchmark frame pipeline failed to warm up")
    return clock, backend, pipeline, nodes


def _canvas(size: Size, seed: int) -> Canvas:
    canvas = Canvas(size)
    painter = Painter(canvas, Rect.from_xywh(0, 0, size.width, size.height))
    for row in range(size.height):
        painter.write_text(Point(0, row), f"row-{row:04d}-{seed:03d}", Style())
    painter.write_text(Point(0, 0), "x" * min(4, size.width), Style())
    return canvas


class _LayoutLeaf(LayoutNode):
    def __init__(self, identifier: str, intrinsic: Size) -> None:
        self._identifier = identifier
        self.intrinsic = intrinsic
        self.visibility_value = Visibility.VISIBLE
        self.box = BoxModel()
        self._measured = Size()
        self._arranged = Rect()

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def visibility(self) -> Visibility:
        return self.visibility_value

    def measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        self._measured = Size(
            min(self.intrinsic.width, available.width),
            min(self.intrinsic.height, available.height),
        )
        return self._measured

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        del context
        self._arranged = frame

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._arranged

    @property
    def children(self) -> tuple[LayoutNode, ...]:
        return ()

    @property
    def box_model(self) -> BoxModel:
        return self.box

    def overflow_policy(self, axis: Axis) -> OverflowPolicy:
        del axis
        return OverflowPolicy.CLIP


class _LayoutBox(LayoutNode):
    def __init__(self, identifier: str, policy: StackLayout) -> None:
        self._identifier = identifier
        self.policy = policy
        self.visibility_value = Visibility.VISIBLE
        self.box = BoxModel()
        self._children: list[LayoutNode] = []
        self._measured = Size()
        self._arranged = Rect()

    def add(self, child: LayoutNode) -> None:
        self._children.append(child)

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def visibility(self) -> Visibility:
        return self.visibility_value

    def measure(self, context: LayoutContext, available: Size) -> Size:
        self._measured = self.policy.measure(context, self, available)
        return self._measured

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        self._arranged = frame
        self.policy.arrange(context, self, frame)

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._arranged

    @property
    def children(self) -> tuple[LayoutNode, ...]:
        return tuple(self._children)

    @property
    def box_model(self) -> BoxModel:
        return self.box

    def overflow_policy(self, axis: Axis) -> OverflowPolicy:
        del axis
        return OverflowPolicy.CLIP


def _layout_tree(containers: int, leaves: int) -> _LayoutBox:
    root = _LayoutBox(
        "root", StackLayout(Axis.VERTICAL, [Length.fr(1)] * containers, gap=0)
    )
    for container in range(containers):
        row = _LayoutBox(
            f"row{container}",
            StackLayout(Axis.HORIZONTAL, [Length.fr(1)] * leaves, gap=0),
        )
        for leaf in range(leaves):
            row.add(_LayoutLeaf(f"n{container}-{leaf}", Size(4, 1)))
        root.add(row)
    return root


class _BenchNode:
    """A minimal TaggableNode over a synthetic tagged tree."""

    __slots__ = (
        "identifier",
        "type_name",
        "tag_assignments",
        "parent",
        "children",
        "_states",
    )

    def __init__(self, identifier: str, type_name: str) -> None:
        self.identifier = identifier
        self.type_name = type_name
        self.tag_assignments: list[TagAssignment] = []
        self.parent: _BenchNode | None = None
        self.children: list[_BenchNode] = []
        self._states: set[str] = set()

    def add(self, identifier: str, type_name: str) -> "_BenchNode":
        child = _BenchNode(identifier, type_name)
        child.parent = self
        self.children.append(child)
        return child

    def assign(self, raw: str) -> None:
        self.tag_assignments.append(TagAssignment(Tag.parse(raw), Provenance.CONFIG))

    def pseudo_state(self, name: str) -> bool:
        return name in self._states


def _tag_tree(nodes: int, fanout: int) -> _BenchNode:
    root = _BenchNode("root", "View")
    frontier = [root]
    created = 1
    while created < nodes:
        parent = frontier.pop(0)
        for _ in range(fanout):
            if created >= nodes:
                break
            child = parent.add(f"n{created}", "Label")
            if created % 3 == 0:
                child.assign("prod")
            if created % 7 == 0:
                child.assign("deprecated")
            frontier.append(child)
            created += 1
    return root


def _mounted_index(tree: _BenchNode) -> TagIndex:
    index = TagIndex()
    for name in ("View", "Label", "Table", "Button", "Dialog"):
        if not index.types.register_type(name):
            raise RuntimeError("tag index type registration failed")
    index.notify_mounted(tree)
    return index


def _parser_document(total_bytes: int) -> str:
    lines = ["records:"]
    size = sum(len(line) + 1 for line in lines)
    index = 0
    while size < total_bytes:
        line = (
            f"  - id: r{index:06d}\n"
            f"    name: item-{index:06d}\n"
            f"    value: {index * 7 % 100000}\n"
            f"    tags: [prod, wave{index % 8}]\n"
        )
        lines.append(line)
        size += len(line) + 1
        index += 1
    return "\n".join(lines)


def _snapshot_envelope(sections: int) -> SnapshotEnvelope:
    return SnapshotEnvelope(
        snapshot_id="bench-snapshot",
        app="bench",
        created_ms=1,
        app_version="1.0.0",
        sections={
            f"section-{index:04d}": SnapshotSection(
                "avui.widgets/v1",
                1,
                {"count": 2, "label": f"widget-{index:04d}", "ratio": index / 1000},
            )
            for index in range(sections)
        },
    )


def _control_document() -> dict[str, Any]:
    corpus = json.loads(_ENVELOPE_CORPUS.read_text(encoding="utf-8"))
    valid = corpus["valid"]
    if not isinstance(valid, list) or not valid:
        raise RuntimeError("control envelope corpus is empty")
    document = valid[0]["document"]
    if not isinstance(document, dict):
        raise RuntimeError("control envelope corpus fixture is malformed")
    return document


# --- per-case setup + sample builders ---------------------------------------


def _full_frame_case() -> Any:
    clock, _backend, pipeline, nodes = _pipeline(
        _FULL_FRAME_SIZE, _FULL_FRAME_WIDGETS, "payload-0123456789"
    )
    counter = [0]

    def sample() -> float:
        counter[0] += 1
        clock.advance(16)
        for index, node in enumerate(nodes):
            node.text = f"payload-{counter[0]:06d}-{index:02d}"
        start = _perf()
        pipeline.invalidate_all()
        metrics = pipeline.render_frame()
        if metrics is None or not metrics.commit_succeeded:
            raise RuntimeError("frame benchmark failed to commit a full frame")
        return _perf() - start

    return _case(
        "py.frame.full.5w.80x24",
        "Full frame, five text widgets, 80x24 headless",
        ("AVUI-PERF-004", "AVUI-PERF-005", "AVUI-PERF-006"),
        sample,
        1,
        _FRAME_5W_P95,
        _LEGACY,
        "Full-pipeline frame cost over the legacy five-widget 80x24 workload "
        "with changing content: invalidation-driven (AVUI-PERF-001), measured "
        "per commit through the real ten-stage pipeline.",
        {"size": "80x24", "widgets": _FULL_FRAME_WIDGETS, "backend": "headless"},
    )


def _incremental_frame_case() -> Any:
    clock, _backend, pipeline, nodes = _pipeline(
        _INCREMENTAL_SIZE, _INCREMENTAL_WIDGETS, "steady-0123456789"
    )
    counter = [0]
    damage_width = max(1, _INCREMENTAL_SIZE.width // 10)
    damaged = nodes[: max(1, len(nodes) // 4)]

    def sample() -> float:
        counter[0] += 1
        clock.advance(16)
        for index, node in enumerate(damaged):
            node.text = f"steady-{counter[0]:06d}-{index:02d}"
        start = _perf()
        pipeline.invalidate(Rect.from_xywh(0, 0, damage_width, 4))
        metrics = pipeline.render_frame()
        if metrics is None or not metrics.commit_succeeded:
            raise RuntimeError("incremental frame benchmark failed to commit")
        return _perf() - start

    return _case(
        "py.frame.incremental.120x40",
        "Incremental frame, <=10% changed cells, 120x40",
        ("AVUI-PERF-005", "AVUI-PERF-006"),
        sample,
        1,
        _FRAME_INCREMENTAL_P95,
        "provisional: Table 15.15 incremental-frame p95 ceiling",
        "Incremental frame with bounded damage after a warm full frame; the "
        "16 ms p95 ceiling is provisional until reference-environment "
        "measurement.",
        {
            "size": "120x40",
            "widgets": _INCREMENTAL_WIDGETS,
            "damage": "10% width x 4 rows",
        },
        mode="normative",
    )


def _diff_case() -> Any:
    old = _canvas(_INCREMENTAL_SIZE, 1)
    new = _canvas(_INCREMENTAL_SIZE, 2)

    def sample() -> float:
        start = _perf()
        transaction = diff_frames(old, new)
        if not transaction.runs:
            raise RuntimeError("diff benchmark produced no runs")
        return _perf() - start

    return _case(
        "py.frame.diff.120x40",
        "Frame diff, 120x40 canvases with per-row churn",
        ("AVUI-PERF-005", "AVUI-PERF-006"),
        sample,
        1,
        _FRAME_DIFF_P95,
        _DERIVED,
        "diff_frames over two 120x40 canvases whose rows differ, the "
        "dominant cost of low-damage commits.",
        {"size": "120x40", "changed_rows": "all", "changed_cells": 4},
    )


def _layout_case() -> Any:
    root = _layout_tree(_LAYOUT_CONTAINERS, _LAYOUT_LEAVES)
    context = LayoutContext(epoch=1, pass_number=1)

    def sample() -> float:
        start = _perf()
        root.measure(context, Size(120, 40))
        root.arrange(context, Rect.from_xywh(0, 0, 120, 40))
        if root.arranged_rect.size.width != 120:
            raise RuntimeError("layout benchmark produced unexpected geometry")
        return _perf() - start

    return _case(
        "py.layout.nested.10x20",
        "Layout measure+arrange, 10 containers x 20 leaves",
        ("AVUI-PERF-005", "AVUI-PERF-006"),
        sample,
        1,
        _LAYOUT_P95,
        _DERIVED,
        "One full measure/arrange pass of a 210-node nested stack tree, the "
        "layout-stage share of the frame budget.",
        {"containers": _LAYOUT_CONTAINERS, "leaves": _LAYOUT_LEAVES},
    )


def _tag_query_case() -> Any:
    tree = _tag_tree(_TAG_NODES, _TAG_FANOUT)
    index = _mounted_index(tree)
    result = compile_query("prod,!deprecated", index.types)
    matcher = result.matcher
    if matcher is None:
        raise RuntimeError("tag query compilation failed")

    def sample() -> float:
        start = _perf()
        matched = index.query(matcher).ids
        if not matched:
            raise RuntimeError("tag query benchmark matched nothing")
        return _perf() - start

    return _case(
        "py.tags.query.10k",
        "Selector query over a 10,000-node tagged tree",
        ("AVUI-PERF-003", "AVUI-PERF-006"),
        sample,
        1,
        _TAGS_P95,
        _DERIVED,
        "compile-once/query-many selector evaluation over a fanout-4 "
        "10,000-node tree with prod/deprecated assignments; per AVUI-PERF-003 "
        "lookup and routing stay sublinear.",
        {"nodes": _TAG_NODES, "fanout": _TAG_FANOUT, "query": "prod,!deprecated"},
    )


def _parser_case() -> Any:
    from avui.config.source import parse_data_source

    document = _parser_document(_PARSER_DOCUMENT_BYTES)

    def sample() -> float:
        start = _perf()
        result = parse_data_source(document, "<bench>")
        if not result.ok:
            raise RuntimeError("parser benchmark document failed to parse")
        return _perf() - start

    return _case(
        "py.parser.yaml.32k",
        "Bounded YAML 1.2 source parse, ~32 KiB document",
        ("AVUI-PERF-006",),
        sample,
        1,
        _PARSER_YAML_P95,
        _DERIVED,
        "parse_data_source over a fixed ~32 KiB generated records document; "
        "parser throughput is informational workload evidence with no "
        "dedicated Table 15.15 row.",
        {"document_bytes": _PARSER_DOCUMENT_BYTES, "shape": "records list"},
    )


def _binding_case() -> Any:
    clock = VirtualClock()
    application = Application("bench", clock)
    providers = ProviderManager(application)
    models = ModelRegistry(application)
    widgets = WidgetBindingRegistry()
    transforms = TransformRegistry.with_builtins()
    engine = BindingEngine(
        application, BindingContext(providers, models, widgets), transforms
    )
    source = ObjectModel("source", {"value": 0})
    models.add(source)
    for index in range(_BINDING_TARGETS):
        target = ObjectModel(f"target{index}", {"value": 0})
        models.add(target)
        engine.add(
            BindingDeclaration(
                f"binding{index}",
                "model:source.value",
                f"model:{target.identifier}.value",
                type="int",
            )
        )

    def sample() -> float:
        start = _perf()
        for update in range(_BINDING_UPDATES):
            source.set_field("value", update)
        drained = application.drain(4096)
        if drained == 0:
            raise RuntimeError("binding benchmark drained nothing")
        return _perf() - start

    return _case(
        "py.binding.fanout.10x1000",
        "Binding fan-out, 1 source -> 10 targets, 1000 updates",
        ("AVUI-PERF-006",),
        sample,
        _BINDING_UPDATES,
        _FRAME_FULL_P95 / _BINDING_UPDATES,
        _DERIVED,
        "One thousand source mutations drained through the binding engine "
        "into ten int targets; per-update amortized cost including the "
        "engine's bounded drain cycle. The provisional budget gives the "
        "whole fan-out 1/1000 of the 50 ms off-UI-path operation ceiling.",
        {"targets": _BINDING_TARGETS, "updates": _BINDING_UPDATES},
    )


def _queue_case() -> Any:
    from avui.runtime.queue import PostResult

    queue = RuntimeQueue()

    def sample() -> float:
        start = _perf()
        posted = 0
        drained_total = 0
        for _round in range(_QUEUE_ROUNDS):
            for _ in range(_QUEUE_BATCH):
                result = queue.post(Message(lane=Lane.INPUT))
                if result is not PostResult.ACCEPTED:
                    raise RuntimeError(f"queue benchmark post was {result!r}")
                posted += 1
            while True:
                executed = queue.drain(_QUEUE_BATCH_CAP)
                if executed == 0:
                    break
                drained_total += executed
        if drained_total != posted:
            raise RuntimeError("queue benchmark did not drain its batch")
        return _perf() - start

    return _case(
        "py.queue.postdrain.4096",
        "Runtime queue post+drain amortized latency, 4096 INPUT messages",
        ("AVUI-PERF-005", "AVUI-PERF-007"),
        sample,
        _QUEUE_MESSAGES,
        _FRAME_INCREMENTAL_P95 / 256,
        _DERIVED,
        "Amortized post-plus-drain cost per message over 16 bounded INPUT "
        "rounds at the declared 256-message lane capacity and 64-message "
        "per-cycle batch cap; frame-path queues must stay bounded per "
        "AVUI-PERF-007.",
        {
            "messages": _QUEUE_MESSAGES,
            "lane": "input",
            "lane_capacity": _QUEUE_BATCH,
            "rounds": _QUEUE_ROUNDS,
            "batch_cap_per_cycle": _QUEUE_BATCH_CAP,
        },
        mode="normative",
    )


def _virtualization_case() -> Any:
    rows = _VIRTUALIZATION_ROWS
    stride = max(1, rows // _VIRTUALIZATION_SAMPLES)

    def visit_all() -> int:
        visited = 0
        for offset in range(0, rows, stride):
            window = compute_visible_range(
                rows, offset, _VIRTUALIZATION_VIEWPORT, _VIRTUALIZATION_OVERSCAN
            )
            visited += len(list(visible_rows(window, rows)))
        return visited

    expected = visit_all()
    if expected <= 0:
        raise RuntimeError("virtualization benchmark visited nothing")

    def sample() -> float:
        start = _perf()
        visited = visit_all()
        if visited != expected:
            raise RuntimeError("virtualization benchmark window size drifted")
        return _perf() - start

    return _case(
        "py.virtualization.window.100k",
        "Virtualization window iteration across a 100,000-row domain",
        ("AVUI-PERF-002",),
        sample,
        _VIRTUALIZATION_SAMPLES,
        _FRAME_INCREMENTAL_P95,
        _DERIVED,
        "One thousand visible-window computations spread head-to-tail over a "
        "100,000-row domain at viewport 40 (+overscan 2); cost is O(visible "
        "rows) by construction, verified by the fixed visited-row count "
        "regardless of domain size.",
        {
            "rows": _VIRTUALIZATION_ROWS,
            "viewport": _VIRTUALIZATION_VIEWPORT,
            "overscan": _VIRTUALIZATION_OVERSCAN,
            "windows": _VIRTUALIZATION_SAMPLES,
        },
        mode="normative",
    )


def _snapshot_case() -> Any:
    snapshot = _snapshot_envelope(_SNAPSHOT_SECTIONS)

    def sample() -> float:
        start = _perf()
        encoded = encode_snapshot(snapshot)
        if not encoded.startswith(b'{"$schema":"avui.snapshot/v1"'):
            raise RuntimeError("snapshot benchmark encoding drifted")
        return _perf() - start

    return _case(
        "py.snapshot.encode.1k",
        "Snapshot envelope encoding, 1024 sections",
        ("AVUI-PERF-006",),
        sample,
        1,
        _FRAME_FULL_P95,
        _DERIVED,
        "encode_snapshot canonicalization plus digest of a 1024-section "
        "widget-state envelope; snapshot cost is informational workload "
        "evidence.",
        {"sections": _SNAPSHOT_SECTIONS, "max_sections": 1024},
    )


def _control_case() -> Any:
    document = _control_document()

    def sample() -> float:
        start = _perf()
        envelope = ControlEnvelope.from_json(document)
        round_trip = decode_control_envelope(encode_control_envelope(envelope))
        if round_trip.to_json() != envelope.to_json():
            raise RuntimeError("control envelope round trip drifted")
        return _perf() - start

    return _case(
        "py.control.envelope.roundtrip",
        "Control envelope encode/decode round trip",
        ("AVUI-PERF-006",),
        sample,
        1,
        _FRAME_INCREMENTAL_P95 / 4,
        _DERIVED,
        "Full encode_control_envelope/decode_control_envelope round trip of "
        "one shared-corpus operation envelope.",
        {"corpus": "tests/control/envelopes.json#valid[0]"},
    )


def _observability_case(enabled: bool) -> Any:
    clock, _backend, pipeline, nodes = _pipeline(
        _INCREMENTAL_SIZE, _INCREMENTAL_WIDGETS, "steady-0123456789"
    )
    session = ObservabilitySession(clock=clock) if enabled else None
    damage_width = max(1, _INCREMENTAL_SIZE.width // 10)
    damaged = nodes[: max(1, len(nodes) // 4)]
    counter = [0]

    def sample() -> float:
        start = _perf()
        for _ in range(_OVERHEAD_FRAMES):
            counter[0] += 1
            clock.advance(8)
            for index, node in enumerate(damaged):
                node.text = f"steady-{counter[0]:06d}-{index:02d}"
            pipeline.invalidate(Rect.from_xywh(0, 0, damage_width, 4))
            metrics = pipeline.render_frame()
            if metrics is None or not metrics.commit_succeeded:
                raise RuntimeError("observability frame loop failed to render")
            if session is not None:
                session.record_frame(
                    durations={
                        "style": metrics.stages.style_ms,
                        "layout": metrics.stages.measure_ms
                        + metrics.stages.arrange_ms,
                        "paint": metrics.stages.paint_ms,
                        "diff": metrics.stages.diff_ms,
                        "commit": metrics.stages.commit_ms,
                    },
                    changed_cells=metrics.cells_written,
                    damage_regions=metrics.damage_rects,
                    full_frame=False,
                )
        return _perf() - start

    return _case(
        "py.observability.frame.enabled"
        if enabled
        else "py.observability.frame.disabled",
        (
            "Frame loop with observability recording enabled"
            if enabled
            else "Frame loop with observability disabled (baseline)"
        ),
        ("AVUI-PERF-005", "AVUI-PERF-006"),
        sample,
        _OVERHEAD_FRAMES,
        _FRAME_INCREMENTAL_P95 * 6,
        _DERIVED,
        (
            "Enabled arm of the observability overhead pair: identical frame "
            "loop with an ObservabilitySession.record_frame observer; the "
            "comparison field reports per-frame overhead against the disabled "
            "baseline."
            if enabled
            else
            "Baseline arm of the observability overhead pair: 120 incremental "
            "frames with no frame observer attached."
        ),
        {
            "size": "120x40",
            "frames": _OVERHEAD_FRAMES,
            "observability": "enabled" if enabled else "disabled",
        },
        baseline="py.observability.frame.disabled" if enabled else None,
    )


def _perf() -> float:
    import time

    return time.perf_counter()


def _case(
    identifier: str,
    title: str,
    requirement_ids: tuple[str, ...],
    sample: Callable[[], float],
    ops: int,
    threshold: float,
    basis: str,
    rationale: str,
    dataset: dict[str, Any],
    mode: str = "developer",
    baseline: str | None = None,
) -> Any:
    from .runner import BenchmarkCase

    return BenchmarkCase(
        identifier=identifier,
        title=title,
        requirement_ids=requirement_ids,
        unit="s/op",
        ops_per_sample=ops,
        sample=sample,
        threshold_p95_s=threshold,
        threshold_basis=basis,
        rationale=rationale,
        dataset=dataset,
        mode=mode,
        baseline_identifier=baseline,
    )


def build_python_cases() -> list[Any]:
    """Return the local Python benchmark suite in stable order."""

    return [
        _full_frame_case(),
        _incremental_frame_case(),
        _diff_case(),
        _layout_case(),
        _tag_query_case(),
        _parser_case(),
        _binding_case(),
        _queue_case(),
        _virtualization_case(),
        _snapshot_case(),
        _control_case(),
        _observability_case(False),
        _observability_case(True),
    ]


__all__ = ["build_python_cases"]

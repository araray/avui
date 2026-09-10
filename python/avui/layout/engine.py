"""Bounded fixed-point layout driver (AVUI-LAY-006/007/009/010)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from avui._messages import translate
from avui.core import Point, Rect, Size
from avui.errors import ArgumentError, LayoutError

from .box import CollapseTracker, resolve_box
from .fallback import DEFAULT_MIN_SIZE, below_min_size
from .inspect import LayoutRecord
from .node import Axis, LayoutContext, LayoutNode
from .overflow import resolve_overflow


@dataclass(frozen=True, slots=True)
class PassSample:
    pass_number: int = 0
    measured: Size = Size()
    arranged: Rect = Rect()

    def to_json(self) -> dict[str, Any]:
        return {
            "pass": self.pass_number,
            "measured": {
                "width": self.measured.width,
                "height": self.measured.height,
            },
            "arranged": {
                "origin": {
                    "x": self.arranged.origin.x,
                    "y": self.arranged.origin.y,
                },
                "size": {
                    "width": self.arranged.size.width,
                    "height": self.arranged.size.height,
                },
            },
        }


@dataclass(frozen=True, slots=True)
class OscillationParticipant:
    node_id: str
    samples: tuple[PassSample, ...]


@dataclass(frozen=True, slots=True)
class OscillationDiagnostic:
    epoch: int
    passes: int
    participants: tuple[OscillationParticipant, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "epoch": self.epoch,
            "passes": self.passes,
            "participants": [
                {
                    "node": participant.node_id,
                    "samples": [sample.to_json() for sample in participant.samples],
                }
                for participant in self.participants
            ],
        }


@dataclass(frozen=True, slots=True)
class LayoutResult:
    too_small: bool = False
    passes: int = 0
    settled: bool = False
    oscillated: bool = False
    epoch: int = 0
    geometry: dict[str, Rect] = field(default_factory=dict)
    collapsed_nodes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LayoutEngineConfig:
    max_passes: int = 4
    min_size: Size | None = DEFAULT_MIN_SIZE

    def __post_init__(self) -> None:
        if type(self.max_passes) is not int or self.max_passes < 0:
            raise ArgumentError(
                translate("layout.max_passes.invalid"),
                parameter="max_passes",
                source="avui.layout.LayoutEngineConfig",
                context={"minimum": 0},
            )
        if self.min_size is not None and not isinstance(self.min_size, Size):
            raise ArgumentError(
                "layout min_size must be a Size or None",
                parameter="min_size",
                source="avui.layout.LayoutEngineConfig",
            )


Snapshot = dict[str, PassSample]


def _snapshot(node: LayoutNode, output: Snapshot) -> None:
    if node.identifier in output:
        raise LayoutError(
            translate("layout.node.duplicate"),
            context={"identifier": node.identifier},
            source="avui.layout.LayoutEngine.run",
            remediation="Assign a unique identifier to every node in the layout tree.",
        )
    output[node.identifier] = PassSample(0, node.measured_size, node.arranged_rect)
    for child in node.children:
        _snapshot(child, output)


def _same_geometry(first: Snapshot, second: Snapshot) -> bool:
    return first == second


def _collapsed(node: LayoutNode, output: list[str]) -> None:
    if node.collapsed:
        output.append(node.identifier)
    for child in node.children:
        _collapsed(child, output)


def _record_root(
    context: LayoutContext, root: LayoutNode, constraint: Size, frame: Rect
) -> None:
    if context.recorder is None:
        return
    box = resolve_box(frame, root.box_model)
    overflow = resolve_overflow(
        root.overflow_policy(Axis.HORIZONTAL),
        root.overflow_policy(Axis.VERTICAL),
        root.measured_size,
        box.content.size,
        root.ellipsis_placement,
        context.reduced_motion,
    )
    context.recorder.record(
        LayoutRecord(
            root.identifier,
            "root",
            None,
            constraint,
            root.measured_size,
            frame,
            box.content,
            root.box_model,
            box.collapsed,
            overflow.clipped_x or overflow.clipped_y,
            overflow,
            context.cause,
            root.source_location,
            context.epoch,
            context.pass_number,
        )
    )


class LayoutEngine:
    def __init__(self, config: LayoutEngineConfig | None = None) -> None:
        self._config = config or LayoutEngineConfig()
        self._oscillation_sink: Callable[[OscillationDiagnostic], None] | None = None
        self._collapse_sink: Callable[[str, int], None] | None = None
        self._last_stable: dict[str, Rect] = {}
        self._collapse_tracker = CollapseTracker()

    @property
    def config(self) -> LayoutEngineConfig:
        return self._config

    @property
    def last_stable(self) -> dict[str, Rect]:
        return dict(self._last_stable)

    def set_oscillation_sink(
        self, sink: Callable[[OscillationDiagnostic], None] | None
    ) -> None:
        if sink is not None and not callable(sink):
            raise ArgumentError(
                "oscillation sink must be callable or None",
                parameter="sink",
                source="avui.layout.LayoutEngine.set_oscillation_sink",
            )
        self._oscillation_sink = sink

    def clear_oscillation_sink_if(
        self, sink: Callable[[OscillationDiagnostic], None]
    ) -> bool:
        if not callable(sink):
            raise ArgumentError(
                "oscillation sink must be callable",
                parameter="sink",
                source="avui.layout.LayoutEngine.clear_oscillation_sink_if",
            )
        if self._oscillation_sink is not sink:
            return False
        self._oscillation_sink = None
        return True

    def set_collapse_sink(self, sink: Callable[[str, int], None] | None) -> None:
        if sink is not None and not callable(sink):
            raise ArgumentError(
                "collapse sink must be callable or None",
                parameter="sink",
                source="avui.layout.LayoutEngine.set_collapse_sink",
            )
        self._collapse_sink = sink

    def clear_collapse_sink_if(self, sink: Callable[[str, int], None]) -> bool:
        if not callable(sink):
            raise ArgumentError(
                "collapse sink must be callable",
                parameter="sink",
                source="avui.layout.LayoutEngine.clear_collapse_sink_if",
            )
        if self._collapse_sink is not sink:
            return False
        self._collapse_sink = None
        return True

    def run(
        self, context: LayoutContext, root: LayoutNode, viewport: Size
    ) -> LayoutResult:
        if not isinstance(context, LayoutContext):
            raise ArgumentError(
                "layout run requires a LayoutContext",
                parameter="context",
                source="avui.layout.LayoutEngine.run",
            )
        if not isinstance(root, LayoutNode):
            raise ArgumentError(
                "layout root must be a LayoutNode",
                parameter="root",
                source="avui.layout.LayoutEngine.run",
            )
        if not isinstance(viewport, Size):
            raise ArgumentError(
                "layout viewport must be a Size",
                parameter="viewport",
                source="avui.layout.LayoutEngine.run",
            )
        if self._config.min_size is not None and below_min_size(
            viewport, self._config.min_size
        ):
            return LayoutResult(too_small=True, epoch=context.epoch)

        max_passes = max(self._config.max_passes, 1)
        snapshots: list[Snapshot] = []
        settled = False
        root_frame = Rect(Point(), viewport)
        for pass_number in range(1, max_passes + 1):
            context.pass_number = pass_number
            if context.recorder is not None:
                context.recorder.clear()
            root.measure(context, viewport)
            _record_root(context, root, viewport, root_frame)
            root.arrange(context, root_frame)
            snapshot: Snapshot = {}
            _snapshot(root, snapshot)
            if snapshots and _same_geometry(snapshot, snapshots[-1]):
                settled = True
                snapshots.append(snapshot)
                break
            snapshots.append(snapshot)

        geometry: dict[str, Rect]
        oscillated = not settled
        if settled:
            geometry = {
                identifier: sample.arranged
                for identifier, sample in sorted(snapshots[-1].items())
            }
            self._last_stable = dict(geometry)
        elif self._last_stable:
            geometry = dict(self._last_stable)
        else:
            geometry = {
                identifier: sample.arranged
                for identifier, sample in sorted(snapshots[0].items())
            }

        if oscillated:
            participants: list[OscillationParticipant] = []
            final = snapshots[-1]
            for identifier, sample in sorted(final.items()):
                differs = any(
                    identifier not in prior
                    or prior[identifier].measured != sample.measured
                    or prior[identifier].arranged != sample.arranged
                    for prior in snapshots[:-1]
                )
                if not differs:
                    continue
                samples = tuple(
                    PassSample(
                        index + 1,
                        snapshot[identifier].measured,
                        snapshot[identifier].arranged,
                    )
                    for index, snapshot in enumerate(snapshots)
                    if identifier in snapshot
                )
                participants.append(OscillationParticipant(identifier, samples))
            diagnostic = OscillationDiagnostic(
                context.epoch, max_passes, tuple(participants)
            )
            sink = self._oscillation_sink
            if sink is not None:
                sink(diagnostic)

        currently_collapsed: list[str] = []
        _collapsed(root, currently_collapsed)
        reported: list[str] = []
        for identifier in currently_collapsed:
            if self._collapse_tracker.note(identifier, context.epoch, True):
                reported.append(identifier)
                collapse_sink = self._collapse_sink
                if collapse_sink is not None:
                    collapse_sink(identifier, context.epoch)
        return LayoutResult(
            False,
            len(snapshots),
            settled,
            oscillated,
            context.epoch,
            geometry,
            tuple(reported),
        )

"""Deterministic fixtures and the exact environment record for AC-09.

Every scenario in this pack runs against the same fixed tagged tree shape
("fleet" monitoring dashboard of [file 08, §9.5.2]), a real mounted
``WidgetTree`` with a live ``TagIndex``, virtual time, and a fixed
environment record so two runs of the same scenario emit byte-identical
canonical result records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from framework.environment import capture_local_environment

from avui.core import Enablement
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import (
    Application,
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
)
from avui.tags import (
    GroupOperations,
    Provenance,
    SelectionAddressResolver,
    SelectionManager,
    TagIndex,
)
from avui.widget import (
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)

# The batch base commit the pack was authored against; cited as the evidence
# commit of every result record (AVUI-TEST-032 records cite a commit).
EVIDENCE_COMMIT = "9a8b730"
EVIDENCE_MILESTONE = "M6"
TERMINAL_PROFILE = "TP-HEADLESS-80x24"
ARTIFACT_MAX_BYTES = 4_194_304

_MEMORY_MIB = 32_768


def acceptance_environment() -> dict[str, Any]:
    """One complete, locally truthful, run-stable environment record."""

    return capture_local_environment(
        hardware_class="swarm-b07-s5-acceptance-host",
        memory_mib=_MEMORY_MIB,
        terminal_profile=TERMINAL_PROFILE,
        limits={
            "artifact_max_bytes": ARTIFACT_MAX_BYTES,
            "artifact_max_files": 64,
            "step_timeout_ms": 30_000,
        },
    )


def _widget(
    identifier: str,
    type_name: str,
    *,
    focusable: bool = False,
) -> Widget:
    return Widget(WidgetConfig(identifier, type_name=type_name, focusable=focusable))


def _reject_forbidden(value: str) -> str:
    if value == "forbidden":
        raise ValueError("accent value is rejected by the declaration")
    return value


@dataclass(slots=True)
class TagFixture:
    """A mounted, tagged tree plus its selection/group services."""

    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    index: TagIndex
    tree: WidgetTree
    focus: FocusManager
    app: Application
    selections: SelectionManager
    groups: GroupOperations
    root: Widget
    header: Widget
    main: Widget
    metrics: Widget
    alerts: Widget
    staging: Widget
    refresh: Widget
    help_button: Widget
    footer: Widget
    header_accent: Property[str] | None
    metrics_accent: Property[str] | None
    diagnostics: list[str] = field(default_factory=list)
    invalidations: list[tuple[str, str]] = field(default_factory=list)

    def drain(self) -> None:
        for _pass in range(10):
            self.queue.drain()

    def close(self) -> None:
        self.tree.shutdown_unmount_all()
        self.drain()
        self.selections.close()
        self.tree.close()


def widget_address(node: object) -> str:
    if not isinstance(node, Widget):
        raise TypeError("selection resolver requires a Widget")
    return node.address


def _assemble(fixture_parts: dict[str, Any], *, full: bool) -> TagFixture:
    queue: RuntimeQueue = fixture_parts["queue"]
    clock: VirtualClock = fixture_parts["clock"]
    scheduler: Scheduler = fixture_parts["scheduler"]
    emitter: EventEmitter = fixture_parts["emitter"]
    index: TagIndex = fixture_parts["index"]
    focus: FocusManager = fixture_parts["focus"]
    diagnostics: list[str] = fixture_parts["diagnostics"]
    invalidations: list[tuple[str, str]] = fixture_parts["invalidations"]

    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            tag_index=index,
            scheduler=scheduler,
            focus_manager=focus if full else None,
            address_prefix="avui://app/fleet/view/main/widget/",
            diagnostic_sink=diagnostics.append,
            invalidation_sink=(
                lambda invalidation, identifier: invalidations.append(
                    (invalidation, identifier)
                )
            ),
        )
    )
    app = Application("fleet", clock)
    address_resolver: SelectionAddressResolver = widget_address
    selections = SelectionManager(app, index, address_resolver)
    groups = GroupOperations(tree)
    fixture = TagFixture(
        queue=queue,
        clock=clock,
        scheduler=scheduler,
        emitter=emitter,
        index=index,
        tree=tree,
        focus=focus,
        app=app,
        selections=selections,
        groups=groups,
        diagnostics=diagnostics,
        invalidations=invalidations,
        **fixture_parts["widgets"],
    )
    tree.mount_root(fixture.root)
    fixture.drain()
    if full:
        focus.push_scope(ScopeConfig("main", fixture.root, fixture.metrics), "main")
        assert focus.request_focus(fixture.metrics, "fixture-init")
    return fixture


def make_tag_fixture() -> TagFixture:
    """Build the fixed tagged tree of the AC-09 fixture.

    Document order (preorder): root, header, main, metrics, alerts, staging,
    refresh, help, footer. Tag provenance is mixed across authorities so the
    corpus exercises ``from(...)``, multi-authority assignment, and the
    ``*@prod,!deprecated`` worked example of [file 08, §9.5.2].
    """

    queue = RuntimeQueue()
    clock = VirtualClock(1_000)
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "ac09-acceptance")

    root = _widget("root", "Stack")
    header = _widget("header", "Label")
    header.assign_tag("prod", Provenance.CONFIG)
    main = _widget("main", "Stack")
    metrics = _widget("metrics", "Table", focusable=True)
    metrics.assign_tag("prod", Provenance.CONFIG)
    metrics.assign_tag("metrics", Provenance.CODE)
    alerts = _widget("alerts", "Table", focusable=True)
    alerts.assign_tag("prod", Provenance.CONFIG)
    alerts.assign_tag("alerts", Provenance.CODE)
    alerts.assign_tag("deprecated", Provenance.THEME)
    alerts.set_enablement(Enablement.DISABLED)
    staging = _widget("staging", "Table")
    staging.assign_tag("staging", Provenance.CONFIG)
    refresh = _widget("refresh", "Button", focusable=True)
    refresh.assign_tag("prod", Provenance.PLUGIN)
    refresh.assign_tag("agent:planner", Provenance.PLUGIN)
    help_button = _widget("help", "Button", focusable=True)
    footer = _widget("footer", "Label")
    footer.assign_tag("agent:runner", Provenance.CONFIG)

    header_accent = Property(
        header.properties,
        "accent",
        PropertyDeclaration(str, "none", normalize=_reject_forbidden),
    )
    metrics_accent = Property(
        metrics.properties,
        "accent",
        PropertyDeclaration(str, "none"),
    )

    main.add_child(metrics)
    main.add_child(alerts)
    main.add_child(staging)
    main.add_child(refresh)
    main.add_child(help_button)
    root.add_child(header)
    root.add_child(main)
    root.add_child(footer)

    return _assemble(
        {
            "queue": queue,
            "clock": clock,
            "scheduler": scheduler,
            "emitter": emitter,
            "index": TagIndex(),
            "focus": FocusManager(emitter),
            "diagnostics": [],
            "invalidations": [],
            "widgets": {
                "root": root,
                "header": header,
                "main": main,
                "metrics": metrics,
                "alerts": alerts,
                "staging": staging,
                "refresh": refresh,
                "help_button": help_button,
                "footer": footer,
                "header_accent": header_accent,
                "metrics_accent": metrics_accent,
            },
        },
        full=True,
    )


def make_bare_widget_fixture() -> TagFixture:
    """A minimal single-widget tree for tag model/provenance truth steps."""

    queue = RuntimeQueue()
    clock = VirtualClock(500)
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "ac09-model-acceptance")
    panel = _widget("panel", "Label")
    return _assemble(
        {
            "queue": queue,
            "clock": clock,
            "scheduler": scheduler,
            "emitter": emitter,
            "index": TagIndex(),
            "focus": FocusManager(emitter),
            "diagnostics": [],
            "invalidations": [],
            "widgets": {
                "root": panel,
                "header": panel,
                "main": panel,
                "metrics": panel,
                "alerts": panel,
                "staging": panel,
                "refresh": panel,
                "help_button": panel,
                "footer": panel,
                "header_accent": None,  # type: ignore[typeddict-item]
                "metrics_accent": None,  # type: ignore[typeddict-item]
            },
        },
        full=False,
    )


__all__ = [
    "ARTIFACT_MAX_BYTES",
    "EVIDENCE_COMMIT",
    "EVIDENCE_MILESTONE",
    "TERMINAL_PROFILE",
    "TagFixture",
    "acceptance_environment",
    "make_bare_widget_fixture",
    "make_tag_fixture",
    "widget_address",
]

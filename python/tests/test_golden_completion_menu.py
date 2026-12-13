"""Cross-runtime golden parity for the completion menu (AVUI-WID-060/061).

Mirrors cpp/tests/golden/test_golden_completion_menu.cpp step for step — the
same harness construction, the same service/adapter wiring, and the same
closed → open → scrolled → accepted frame scenario — and compares the
committed DisplayList stream byte-for-byte against the shared golden
tests/golden/display-lists/completion_menu.jsonl (AVUI-TEST-035).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from avui.backend import (
    CapabilityProfile,
    ColorLevel,
    HeadlessBackend,
    HeadlessConfig,
)
from avui.commands import CommandRegistry
from avui.core import Size
from avui.data import TransformRegistry
from avui.events import EventRouter
from avui.focus import FocusManager
from avui.input import (
    CompletionCandidate,
    CompletionRegistration,
    CompletionRegistry,
    CompletionResult,
    CompletionService,
)
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import Color, FramePipeline
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.style import ColorRef, StyleEngine, StylePatch, Theme, compile_theme
from avui.tags import TagIndex
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import CompletionMenu, CompletionMenuConfig

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests/golden/display-lists/completion_menu.jsonl"


def _caps() -> CapabilityProfile:
    profile = CapabilityProfile()
    return replace(
        profile,
        color=replace(profile.color, level=ColorLevel.TRUECOLOR),
        unicode=replace(profile.unicode, utf8=True),
    )


def _capture(calls: list[tuple[Any, Any]]) -> Any:
    def adapter(request: Any, sink: Any) -> None:
        calls.append((request, sink))

    return adapter


def test_completion_menu_stream_is_byte_identical_to_cpp_golden() -> None:
    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(size=Size(48, 14)))
    backend.initialize()
    application = Application("golden", clock)
    pipeline = FramePipeline(backend, clock)
    frames: list[str] = []
    pipeline.set_sequence_source(application.next_sequence)
    pipeline.set_frame_observer(lambda frame: frames.append(frame.serialize()))
    emitter = EventEmitter(application.next_sequence, clock, "backend:headless")

    capture_calls: list[tuple[Any, Any]] = []
    registry = CompletionRegistry()
    registry.add(
        CompletionRegistration(
            "golden.capture", "golden.provider", _capture(capture_calls)
        )
    )
    service = CompletionService(registry)

    theme = Theme(
        name="completion-menu-golden",
        version="1.0.0",
        defaults=StylePatch(fg=ColorRef(color=Color.rgb(210, 220, 230))),
    )
    compiled = compile_theme(theme)
    assert compiled.ok and compiled.theme is not None
    styles = StyleEngine(compiled.theme, _caps())
    layout_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)

    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            scheduler=application.scheduler,
            tag_index=TagIndex(),
            style_engine=styles,
            pipeline=pipeline,
            layout_engine=layout_engine,
            address_prefix="avui://app/golden/view/main/widget/",
            command_registry=commands,
            focus_manager=focus,
            router=router,
            transform_registry=TransformRegistry.with_builtins(),
            completion_service=service,
        )
    )
    menu = CompletionMenu(
        WidgetConfig("completion-menu"),
        None,
        CompletionMenuConfig(completion_adapter="golden.capture"),
    )
    tree.mount_root(menu)
    pipeline.set_style_engine(styles)
    pipeline.set_layout_root(menu.layout_node(), layout_engine)
    application.drain(128)

    # Frame 1: the closed menu.
    assert pipeline.render_frame() is not None
    tree.note_frame_committed()
    application.drain(128)

    # Source one budgeted request and deliver 16 candidates through the
    # captured provider sink; the popup reopens bounded to 12 rows.
    assert menu.request_completion("item")
    assert len(capture_calls) == 1
    sink = capture_calls[0][1]
    sink(
        CompletionResult.success(
            [CompletionCandidate(f"item-{index:02d}") for index in range(16)]
        )
    )
    application.drain(128)
    application.drain(128)

    # Frame 2: popup open, rows 0-11 visible.
    clock.advance(34)
    assert pipeline.render_frame() is not None
    tree.note_frame_committed()
    application.drain(128)

    # Frame 3: 15 cursor moves scroll the bounded window to the tail.
    for _ in range(15):
        assert menu.move_cursor(1)
    clock.advance(34)
    assert pipeline.render_frame() is not None
    tree.note_frame_committed()
    application.drain(128)

    # Frame 4: the accepted item dismisses the popup again.
    assert menu.choose_cursor()
    clock.advance(34)
    assert pipeline.render_frame() is not None
    tree.note_frame_committed()
    application.drain(128)

    assert "\n".join(frames) + "\n" == GOLDEN.read_text(encoding="utf-8")

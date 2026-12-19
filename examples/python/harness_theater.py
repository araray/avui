"""AVUI harness theater — the testing harness demonstrated on itself.

The meta showpiece of the example gallery: the first example built on
the AVUI testing harness itself. A small composed scene (title, the
script TextView, a counting Label, a focusable TextInput, a StatusBar)
is driven through ``avui.testing.HeadlessHarness`` — the same
deterministic harness the test trees use — and every harness verb gets
its printed verdict or frame:

* mount + settle: ``HeadlessHarness.start()`` mounts the scene and
  waits for the first committed frame; ``settle()`` then drains every
  queue lane, awaits one frame commit, and ticks the virtual clock
  (AVUI-TEST-043). The scene's only focusable widget (the echo
  TextInput) is auto-focused when the focus scope is pushed.
* input injection: ``inject_key("x")`` and ``inject_text("hi")``
  ride the real backend event path (backend push → session pump →
  queue input lane → Router.dispatch_input) into the focused
  TextInput, and a capture-phase router handler on the root counts
  every key press onto the ``counter`` Label.
* settle until quiet: after the ``Backspace`` injection a second
  ``settle()`` finds the runtime quiescent — no pending backend
  events, no further frame commits.
* observation: the scoped event tap (``harness.observe_events()``,
  AVUI-TEST-044) records each injected event, and the widget
  observations read the Label/TextInput state back after the keypress
  (``observe ok widget=counter text="counted 1"``).
* golden: the whole scenario runs twice on fresh harnesses; the
  replay's final frame is asserted against the first run's final
  frame — plain text through ``assert_plain_text`` and the display
  list through ``assert_display_list(..., ignore_sequence=True)``
  (frame identity normalized). An in-program golden: record once,
  assert the replay; the fixture file is only the whole stdout.

Run it:

    PYTHONPATH=python python examples/python/harness_theater.py

The headless run is byte-deterministic (VirtualClock, no wall-clock in
the output), and its stdout is the golden fixture
``examples/fixtures/harness-theater-frame.txt`` that the C++ twin
``./build/cpp/avui-example-harness-theater`` compares itself against
byte-for-byte. Pass ``--live`` to walk the same three beats on the
real terminal through ``AnsiVtBackend``; both stdin and stdout must
be terminals.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass

from avui.core import Size
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import DisplayList
from avui.testing import (
    HeadlessHarness,
    assert_display_list,
    assert_plain_text,
)
from avui.widget import WidgetConfig
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    Stack,
    StatusBar,
    TextInput,
    TextView,
)

APP_ID = "avui-harness-theater"
HEADER = "AVUI harness theater — the test harness demonstrated on itself"
TITLE_TEXT = "AVUI harness theater — mount · inject · settle · observe"
ADDRESS_PREFIX = f"avui://app/{APP_ID}/view/main/widget/"

SCREEN = Size(120, 30)

SCRIPT_TEXT = "\n".join(
    (
        "the scenario the harness plays on this stage",
        "  1. mount the scene, settle, first frame commits",
        "  2. inject key x, inject text hi",
        "  3. inject Backspace, settle until quiet",
        "  4. observe the widgets, assert the golden frame",
    )
)


class Scene:
    """The composed stage plus the widget handles the scenario drives."""

    def __init__(self) -> None:
        self.root, self.script_view, self.counter, self.echo, self.status = (
            self._compose()
        )

    def _compose(self):
        root = Dock(WidgetConfig("root"))
        title = Label(WidgetConfig("title"))
        title.set_text(TITLE_TEXT)
        title.set_align(LabelAlign.CENTER)

        script_view = TextView(WidgetConfig("script-view"))
        script_view.set_text(SCRIPT_TEXT)
        script_view.set_focusable(False)

        counter = Label(WidgetConfig("counter"))
        counter.set_text("counted 0")

        echo = TextInput(WidgetConfig("keyecho"))
        echo.set_placeholder("keys land here when the harness injects")

        stage_body = Stack(WidgetConfig("stage-body"), Axis.VERTICAL)
        stage_body.set_tracks([Length.fill(), Length.cells(1), Length.cells(1)])
        stage_body.add_child(script_view)
        stage_body.add_child(counter)
        stage_body.add_child(echo)

        stage = Frame(WidgetConfig("stage"))
        stage.set_title("Stage — the harness drives the scene")
        stage.set_footer("capture-phase key counter · focused echo input")
        stage.set_padding(1)
        stage.add_child(stage_body)

        status = StatusBar(WidgetConfig("status"))
        status.set_fields(
            [
                {"id": "app", "text": "harness theater", "width": "auto"},
                {"id": "phase", "text": "mounted", "width": "flex"},
                {
                    "id": "clock",
                    "text": "virtual clock",
                    "width": "auto",
                    "align": "right",
                },
            ]
        )

        root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
        root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
        root.add_child(title)
        root.add_child(stage)
        root.add_child(status)
        return root, script_view, counter, echo, status


@dataclass(frozen=True)
class ScenarioRun:
    """One full harness scenario: the printed blocks plus the final frame."""

    blocks: list[str]
    snapshot: DisplayList
    plain_text: str


async def run_scenario() -> ScenarioRun:
    """Play the harness scenario once on a fresh harness."""

    scene = Scene()
    harness = HeadlessHarness(scene.root, id=APP_ID, size=SCREEN)
    blocks: list[str] = []

    def block(label: str, *verdicts: str) -> None:
        lines = [f"=== harness: {label} ===", harness.plain_text]
        lines.extend(verdicts)
        blocks.append("\n".join(lines))

    async with harness:
        tree = scene.root.tree
        if tree is None or tree.router is None:
            raise RuntimeError("harness theater tree did not mount")
        counts = [0]

        def count_key_press(_context) -> None:
            counts[0] += 1
            scene.counter.set_text(f"counted {counts[0]}")

        tree.router.add_handler(
            scene.root, "input.key.pressed", count_key_press, capture=True
        )

        # --- mount + settle --------------------------------------------
        await harness.settle()
        if tree.focused_widget is not scene.echo:
            raise RuntimeError("harness theater echo input was not auto-focused")
        block(
            "mounted",
            'observe ok widget=counter text="counted 0"',
            "observe ok widget=keyecho focus=focused",
        )

        # --- input injection + settle-until-quiet ------------------------
        with harness.observe_events() as tap:
            harness.inject_key("x")
            harness.inject_text("hi")
            scene.status.set_field_text("phase", "injected key")
            await harness.settle()
            block(
                "injected key",
                'observe ok widget=counter text="counted 1"',
                'observe ok widget=keyecho text="hi"',
                "observe ok tap=" + ",".join(
                    record["type"] for record in tap.events
                ),
            )

            harness.inject_key("Backspace")
            scene.status.set_field_text("phase", "quiet")
            await harness.settle()
            await harness.settle()
        if harness.backend.pending_events:
            raise RuntimeError("harness theater never settled to quiet")
        block(
            "settled",
            'observe ok widget=counter text="counted 2"',
            'observe ok widget=keyecho text="h"',
            "observe ok tap=" + ",".join(
                record["type"] for record in tap.events
            ),
            "observe ok settle=quiet",
        )

        snapshot = harness.snapshot
        plain_text = harness.plain_text

    return ScenarioRun(blocks, snapshot, plain_text)


async def _headless_flow() -> None:
    first = await run_scenario()
    replay = await run_scenario()
    if replay.blocks != first.blocks:
        raise RuntimeError(
            "harness theater replay printed different bytes than run one"
        )
    assert_plain_text(replay.plain_text, first.plain_text)
    assert_display_list(
        replay.snapshot, first.snapshot.serialize(), ignore_sequence=True
    )
    golden_line = (
        f"golden ok frame={first.snapshot.size.width}"
        f"x{first.snapshot.size.height}"
    )
    sys.stdout.write(
        HEADER + "\n\n" + "\n\n".join(first.blocks) + "\n" + golden_line + "\n"
    )


def run_headless() -> None:
    asyncio.run(_headless_flow())


def run_live() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("live=skipped reason=stdin-and-stdout-must-be-terminals")
        return
    from avui.backend import (
        AnsiVtBackend,
        AnsiVtConfig,
        make_posix_terminal_transport,
    )
    from avui.render import FramePipeline
    from avui.runtime import Application
    from avui.widget import WidgetTree, WidgetTreeConfig

    application = Application(APP_ID)
    backend = AnsiVtBackend(
        make_posix_terminal_transport(),
        AnsiVtConfig(),
        clock=application.clock,
        seq_source=application.next_sequence,
    )
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix=ADDRESS_PREFIX,
        )
    )
    scene = Scene()
    tree.mount_root(scene.root)
    application.drain(4096)

    def beat(label: str) -> None:
        frame = pipeline.render_frame()
        if frame is None or not frame.commit_succeeded:
            raise RuntimeError(f"harness theater live beat failed: {label}")
        print(f"=== live: {label} ===")
        print(backend.plain_text())

    def wait_out(milliseconds: int) -> None:
        remaining = milliseconds
        while remaining > 0:
            chunk = min(200, remaining)
            backend.wait_for_event(chunk)
            application.drain(4096)
            remaining -= chunk

    beat("mounted")
    wait_out(600)
    scene.counter.set_text("counted 1")
    scene.echo.set_value("hi")
    scene.status.set_field_text("phase", "injected key")
    application.drain(4096)
    beat("injected key")
    wait_out(600)
    scene.counter.set_text("counted 2")
    scene.echo.set_value("h")
    scene.status.set_field_text("phase", "quiet")
    application.drain(4096)
    beat("quiet")
    backend.shutdown()
    print("live: played the harness theater beats on the real terminal; clean exit")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Demonstrate the AVUI testing harness on a live stage."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="play the same beats on the real terminal (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()

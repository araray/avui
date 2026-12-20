"""Run one built-in widget in isolation. Pass its registry name or 'all'."""

import argparse
from dataclasses import replace
from itertools import count

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.backend.capabilities import ColorLevel
from avui.commands import CommandRegistry
from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
)
from avui.core import Point, Size
from avui.data import ColumnMeta, KeyedListModel, MergePolicy, TableModel, TreeModel
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import (
    DockEdge,
    FlexItem,
    GridPlacement,
    LayoutEngine,
    LayoutEngineConfig,
    Length,
    OverlayPlacement,
)
from avui.render import Color, FramePipeline, Style
from avui.style import StyleEngine, load_builtin_theme
from avui.runtime import EventEmitter, RuntimeQueue, Scheduler, VirtualClock
from avui.widget import WidgetConfig as C, WidgetTree, WidgetTreeConfig
from avui import widgets as w


# Every builder returns its root. Popups can also return a post-mount callback.
def label():
    return w.Label("Bom dia, Porto Alegre!", id="welcome")


def button():
    v = w.Button(C("play"))
    v.set_text("Play next track")
    return v


def checkbox():
    v = w.Checkbox(C("picnic"))
    v.set_label("Pack the picnic basket")
    v.set_checked(True)
    return v


def toggle():
    v = w.Toggle(C("radio"))
    v.set_label("Radio Sul")
    v.set_checked(True)
    return v


def radio_group():
    v = w.RadioGroup(C("drink"))
    v.set_options(
        [w.RadioOption("tea", "Mate"), w.RadioOption("juice", "Orange juice")]
    )
    v.set_value("juice")
    return v


def text_input():
    v = w.TextInput(C("name"))
    v.set_placeholder("Station name")
    v.set_value("Rádio Guaíba")
    return v


def text_area():
    v = w.TextArea(C("draft"))
    v.set_line_numbers(True)
    v.set_text(
        "Things for the trail\nWater, map, bergamotas\nMeet at the pier at 09:00"
    )
    return v


def text_view():
    v = w.TextView(C("log"))
    v.set_text("08:15   Opened the studio\n08:18   Tuned to Radio Sul\n08:20   On air!")
    return v


def markdown_view():
    v = w.MarkdownView(C("notes"))
    v.set_markdown(
        "# Weekend in the south\n\n* Bring **fruit**\n* Take the ferry\n\n`meet 09:00`"
    )
    return v


def progress_bar():
    v = w.ProgressBar(C("mix"))
    v.set_range(0, 12)
    v.set_value(9)
    v.set_label("Mixing 9 of 12")
    return v


def status_bar():
    v = w.StatusBar(C("status"))
    v.set_fields(
        [
            {"id": "track", "text": "Side A  /  Doce de sol", "width": "flex"},
            {"id": "time", "text": "02:31", "width": "auto", "align": "right"},
        ]
    )
    return v


def frame():
    v = w.Frame(C("sleeve"))
    v.set_title("Vinyl club")
    v.set_footer("Side B")
    v.set_padding(1)
    v.add_child(w.Label("Samba lunar", id="artist"))
    return v


def stack():
    v = w.Stack(id="shelf")
    v.set_gap(1)
    v.add_child(w.Label("01  Dawn at the pier", id="first"))
    v.add_child(w.Label("02  Sunset in the hills", id="second"))
    return v


def flex():
    v = w.Flex(C("line"))
    v.set_gap(2)
    for i, title in enumerate(("Track", "Artist", "Time")):
        v.add_child(w.Label(title, id=f"field-{i}"))
    v.set_items([FlexItem(grow=2), FlexItem(grow=1), FlexItem()])
    return v


def grid():
    v = w.Grid(C("squares"))
    v.set_columns([Length.cells(18), Length.fill()])
    v.set_rows([Length.cells(2), Length.cells(2)])
    for i, title in enumerate(
        ("North  /  24 C", "East  /  22 C", "South  /  20 C", "West  /  29 C")
    ):
        v.add_child(w.Label(title, id=f"zone-{i}"))
    v.set_placements([GridPlacement(i // 2, i % 2) for i in range(4)])
    return v


def dock():
    v = w.Dock(C("page"))
    v.set_edges([DockEdge.TOP, DockEdge.BOTTOM, DockEdge.FILL])
    v.set_extents([Length.cells(1), Length.cells(1), Length.fill()])
    for key, text in [
        ("title", "ORLA"),
        ("footer", "Last boat  18:30"),
        ("body", "  Cais  >  Centro  >  Cristal"),
    ]:
        v.add_child(w.Label(text, id=key))
    return v


def split():
    v = w.SplitPane(C("splitter"))
    v.set_weights([1, 2])
    v.add_child(w.Label("01  Pampa", id="item"))
    v.add_child(w.Label("A walk in the morning sun", id="preview"))
    return v


def overlay():
    v = w.Overlay(C("layers"))
    v.add_child(w.Label("Street market ............................", id="base"))
    v.add_child(w.Label("[ Open now ]", id="badge"))
    v.set_placements(
        [
            OverlayPlacement(Point(0, 0), Size(46, 1)),
            OverlayPlacement(Point(22, 0), Size(12, 1)),
        ]
    )
    return v


def tabs():
    v = w.Tabs(C("albums"))
    v.add_child(w.Label("Sunrise at the pier", id="first"))
    v.add_child(w.Label("Now playing   /   Samba lunar", id="second"))
    v.set_active_index(1)
    return v


def scroll_view():
    v = w.ScrollView(C("viewport"))
    v.add_child(
        w.Stack(
            *(
                w.Label(f"Stop {i:02}   Tram line B", id=f"stop-{i}")
                for i in range(1, 21)
            ),
            id="stations",
        )
    )
    return v


def list_view():
    model = KeyedListModel("fruit", "id")
    model.replace_all(
        [
            {"id": str(i), "label": name, "text": name}
            for i, name in enumerate(("Bergamota", "Pitanga", "Goiaba"))
        ]
    )
    return w.ListView(C("list"), model)


def table():
    model = TableModel(
        "mixes",
        "name",
        (
            ColumnMeta("name", "string", "fixed(19)"),
            ColumnMeta("bpm", "int", "fixed(7)"),
        ),
    )
    model.apply_merge(
        [{"name": "Samba lunar", "bpm": 106}, {"name": "Vem dançar", "bpm": 122}],
        MergePolicy.REPLACE,
    )
    return w.Table(C("songs"), model)


def tree_view():
    model = TreeModel("music", "id")
    model.add_node({"id": "albums", "label": "Albums"})
    model.add_node({"id": "jazz", "label": "Jazz at the pier"}, "albums")
    model.add_node({"id": "pop", "label": "Pop tropical"}, "albums")
    v = w.TreeView(C("tree"), model)
    v.expand("albums")
    return v


def select():
    v = w.Select(C("path"))
    v.model.replace_all(
        [{"id": "lake", "label": "Lake"}, {"id": "hill", "label": "Hill"}]
    )
    v.set_placeholder("Trail")
    return v, v.open_popup


def menu():
    v = w.Menu(C("file"))
    v.model.replace_all(
        [{"id": "save", "label": "Save mix"}, {"id": "new", "label": "New mix"}]
    )
    return v, v.open_popup


def command_palette():
    v = w.CommandPalette(C("palette"))
    v.model.replace_all(
        [
            {"id": "shuffle", "label": "Shuffle tracks"},
            {"id": "show", "label": "Show queue"},
        ]
    )
    return v, v.open_popup


def dialog():
    v = w.Dialog(C("confirm"))
    v.set_title("Vinyl club")
    v.set_body("Keep this record in your collection?")
    v.set_actions(
        [{"label": "Keep", "role": "default"}, {"label": "Cancel", "role": "cancel"}]
    )
    return v, v.open


def notification_center():
    v = w.NotificationCenter(C("notices"))
    return v, lambda: v.post(
        w.NotificationRequest("Saved 12 tracks", title="Mix ready")
    )


def canvas():
    v = w.CanvasWidget(C("equalizer"))

    def paint(painter, context):
        for x, height in enumerate([2, 3, 4, 2, 5, 4, 1, 3, 4, 2, 1, 3, 2, 5, 3, 2]):
            for y in range(height):
                color = Color.rgb(255, 185, 55) if y >= 3 else Color.rgb(80, 233, 197)
                painter.put(Point(2 * x, 4 - y), "█", 1, Style(fg=color))

    v.set_paint_callback(paint)
    return v


def agent_graph():
    v = w.AgentGraph(C("itinerary"))
    v.model.add_node(
        w.AgentGraphNode("plan", "Plan a picnic", state=w.AgentTaskState.SUCCEEDED)
    )
    v.model.add_node(
        w.AgentGraphNode(
            "pack", "Pack lunch", state=w.AgentTaskState.RUNNING, dependencies=("plan",)
        )
    )
    return v


def agent_composer():
    v = w.AgentComposer(C("draft"))
    v.set_text("Plan a day trip by ferry.\nStart at the public market.")
    return v


def agent_transcript():
    v = w.AgentTranscript(C("messages"))
    v.model.append_block(w.TranscriptRole.USER, "Where do we meet?", 0)
    v.model.append_block(w.TranscriptRole.ASSISTANT, "By the pier, at sunrise.", 300)
    return v


def agent_diff_view():
    v = w.AgentDiffView(C("review"))
    v.model.load_unified(
        "--- a/set.txt\n+++ b/set.txt\n@@ -1 +1 @@\n-Morning\n+Sunrise\n",
        "set.txt",
        "mix-1",
    )
    return v


def agent_tool_inspector():
    v = w.AgentToolInspector(C("calls"))
    v.model.begin_call("c1", "playlist", "music.list", {}, "trace-1", 100)
    v.model.append_stdout("c1", "12 tracks")
    v.model.finish_call("c1", w.ToolCallStatus.SUCCEEDED, 155)
    return v


def agent_approval():
    v = w.AgentApproval(C("approval"))

    def request(registry):
        registry.create(
            ApprovalRequest(
                "export",
                "filesystem.write",
                "save-mix",
                "avui://app/demo/view/main/widget/editor",
                {"path": "mix.txt"},
                ApprovalOrigin(
                    ApprovalOriginKind.EXTERNAL,
                    "radio",
                    "1.0",
                    "stdio",
                    "mcp",
                    "local-process",
                ),
                ApprovalRisk.HIGH,
                "mix-1",
                "Write a playlist to disk",
                timeout_ms=60000,
            )
        )

    return v, request


PAGES = {
    fn.__name__.replace("_", "-"): fn
    for fn in (
        label,
        button,
        checkbox,
        toggle,
        radio_group,
        text_input,
        text_area,
        text_view,
        markdown_view,
        progress_bar,
        status_bar,
        frame,
        stack,
        flex,
        grid,
        dock,
        split,
        overlay,
        tabs,
        scroll_view,
        list_view,
        table,
        tree_view,
        select,
        menu,
        command_palette,
        dialog,
        notification_center,
        canvas,
        agent_graph,
        agent_composer,
        agent_transcript,
        agent_diff_view,
        agent_tool_inspector,
        agent_approval,
    )
}


def render(name):
    """Mount a specimen with the same services a popup or editor would expect."""
    item = PAGES[name]()
    view, action = item if isinstance(item, tuple) else (item, None)
    size = Size(80, 26) if name == "agent-approval" else Size(58, 14)
    if name in ("split", "frame", "dock", "scroll-view"):
        size = Size(54, 7)
    elif name == "agent-tool-inspector":
        size = Size(108, 6)
    config = HeadlessConfig(size)
    base = HeadlessBackend(config).capabilities
    screen = HeadlessBackend(
        config,
        profile=replace(base, color=replace(base.color, level=ColorLevel.TRUECOLOR)),
    )
    screen.initialize()
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    events = EventEmitter(count(1).__next__, clock, "gallery")
    commands = CommandRegistry(events)
    focus = FocusManager(events)
    router = EventRouter(events, commands)
    router.set_focus_manager(focus)
    router.set_view_id_provider(lambda: "main")
    approvals = ApprovalRegistry("avui://app/demo", scheduler, events)
    pipeline = FramePipeline(screen, clock)
    engine = StyleEngine(load_builtin_theme("avui-default"), screen.capabilities)
    pipeline.set_style_engine(engine)

    def tint(widget, index=0):
        swatches = [(255, 210, 107), (106, 235, 209), (255, 147, 123), (158, 195, 255)]
        widget.set_instance_style(Style(fg=Color.rgb(*swatches[index % 4])))
        for n, child in enumerate(widget.children):
            tint(child, index + n + 1)

    tint(view)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            style_engine=engine,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
        )
    )
    tree.attach_approval_services(approvals)
    try:
        tree.mount_root(view)
        queue.drain()
        focus.push_scope(ScopeConfig("main", view), "demo")
        if action:
            action(approvals) if name == "agent-approval" else action()
        queue.drain()
        frame = pipeline.render_frame()
        if frame is None or not frame.commit_succeeded:
            raise RuntimeError(f"No committed frame for {name}")
        return screen
    finally:
        tree.shutdown_unmount_all()
        screen.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page", choices=[*PAGES, "all"])
    args = parser.parse_args()
    for key in PAGES if args.page == "all" else [args.page]:
        print(f"--- {key} ---")
        print(render(key).plain_text().rstrip())

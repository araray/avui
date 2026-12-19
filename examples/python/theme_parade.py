"""AVUI theme parade — one scene under every bundled theme.

The color showpiece of the example gallery: a single composed scene
(Dock/Split/Stack layout, keyed TableModel table, gauges, a markup swatch
panel, instance-styled labels, and a StatusBar) is rendered once per
builtin catalog theme. A ``StyleEngine`` swap through
``apply_theme_change`` re-skins the same widgets without rebuilding the
tree, exactly as a theme change reaches a running application. The markup
panel re-parses its spans against each theme's token table
(``parse_markup`` + ``engine.tokens``, AVUI-STY-012), so themes that
define the ``accent`` token color those spans while the tokenless default
theme renders the words literally — the honest vocabulary difference.
After each frame a one-line palette legend reports the compiled theme's
tokens and RGB values through the public API; since headless text carries
no color, that legend is where the ten palettes become distinguishable.

Run it:

    PYTHONPATH=python python examples/python/theme_parade.py

The headless run is byte-deterministic (VirtualClock, synthetic data), and
its stdout is the golden fixture ``examples/fixtures/theme-parade-frame.txt``
that the C++ twin ``./build/cpp/avui-example-theme-parade`` compares
itself against byte-for-byte. Pass ``--live`` to walk the same ten
themes on the real terminal through ``AnsiVtBackend`` with discovered
ANSI color; both stdin and stdout must be terminals.
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_left

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.data import ColumnMeta, MergePolicy, TableModel
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import Attr, FramePipeline, Style
from avui.runtime import Application, VirtualClock
from avui.style import (
    StyleEngine,
    builtin_theme_names,
    load_builtin_theme,
    parse_markup,
)
from avui.text import grapheme_clusters
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    ProgressBar,
    SplitPane,
    Stack,
    StatusBar,
    Table,
    TextDecorationSpan,
    TextLineDecoration,
    TextView,
)

HEADER = "AVUI theme parade — one deterministic scene, ten builtin themes"

SHARDS: tuple[tuple[str, int, str], ...] = (
    ("shard-1", 12582912, "ready"),
    ("shard-2", 40263193, "ready"),
    ("shard-3", 9327104, "degraded"),
    ("shard-4", 28311552, "migrating"),
    ("shard-5", 7340032, "draining"),
)

GAUGES: tuple[tuple[str, str, float], ...] = (
    ("gauge-cpu", "fleet CPU", 64.0),
    ("gauge-warm", "warm shards", 25.0),
    ("gauge-health", "fleet health", 90.0),
)

MARKUP_LINES: tuple[str, ...] = (
    "[bold]bold[/] [italic]italic[/] attrs",
    "[accent]accent[/] [text]text[/] tokens",
    "[bold accent]bold + accent[/] combo",
)

LABELS: tuple[tuple[str, str, Style | None], ...] = (
    ("label-plain", "instance style: plain", None),
    ("label-bold", "instance style: bold", Style(attrs=Attr.BOLD)),
    (
        "label-dim-italic",
        "instance style: dim + italic",
        Style(attrs=Attr.DIM | Attr.ITALIC),
    ),
    ("label-reverse", "instance style: reverse", Style(attrs=Attr.REVERSE)),
)


def _framed(
    identifier: str,
    title: str,
    child: Widget,
    footer: str = "",
) -> Frame:
    frame = Frame(WidgetConfig(identifier))
    frame.set_title(title)
    if footer:
        frame.set_footer(footer)
    frame.set_padding(1)
    frame.add_child(child)
    return frame


def compose_scene() -> tuple[Dock, TextView]:
    """Build the theme-independent parade document; return root + swatch view."""
    root = Dock(WidgetConfig("root"))
    title = Label(WidgetConfig("title"))
    title.set_text("AVUI theme parade — one scene, ten builtin themes")
    title.set_align(LabelAlign.CENTER)

    # --- fleet table (keyed model, fixed-width string/int columns) ------------
    shards = TableModel(
        "shards",
        "shard",
        (
            ColumnMeta("shard", "string", "fixed(8)"),
            ColumnMeta("resident", "int", "fixed(11)", sortable=False),
            ColumnMeta("state", "string", "fixed(10)"),
        ),
    )
    shards.apply_merge(
        [
            {"shard": name, "resident": resident, "state": state}
            for name, resident, state in SHARDS
        ],
        MergePolicy.REPLACE,
    )
    fleet = Table(WidgetConfig("fleet-table"), shards)
    fleet_frame = _framed(
        "fleet",
        "Fleet — keyed table model",
        fleet,
        f"{len(SHARDS)} shards · identity stable across merges",
    )

    # --- gauges (static synthetic values) ------------------------------------
    gauges = Stack(WidgetConfig("gauges"), Axis.VERTICAL)
    gauges.set_tracks([Length.cells(4)] * 3)
    for identifier, label, value in GAUGES:
        bar = ProgressBar(WidgetConfig(identifier))
        bar.set_range(0, 100)
        bar.set_value(value)
        bar.set_label(label)
        gauges.add_child(bar)
    gauges_frame = _framed("gauges-frame", "SLOs", gauges)

    # --- markup swatch panel (spans re-parsed per theme) ----------------------
    markup_view = TextView(WidgetConfig("markup-view"))
    markup_frame = _framed(
        "markup",
        "Markup — spans via parse_markup",
        markup_view,
        "attribute words + theme tokens",
    )

    # --- instance-styled labels ------------------------------------------------
    labels = Stack(WidgetConfig("instance-labels"), Axis.VERTICAL)
    labels.set_tracks([Length.cells(2)] * 4)
    for identifier, text, style in LABELS:
        label = Label(WidgetConfig(identifier))
        label.set_text(text)
        if style is not None:
            label.set_instance_style(style)
        labels.add_child(label)
    labels_frame = _framed(
        "labels-frame",
        "Instance styles",
        labels,
        "per-widget Style overrides",
    )

    left = SplitPane(WidgetConfig("left"), Axis.VERTICAL)
    left.set_weights([3, 2])
    left.add_child(fleet_frame)
    left.add_child(gauges_frame)

    center = SplitPane(WidgetConfig("center"), Axis.VERTICAL)
    center.set_weights([1, 1])
    center.add_child(markup_frame)
    center.add_child(labels_frame)

    workspace = SplitPane(WidgetConfig("workspace"), Axis.HORIZONTAL)
    workspace.set_weights([3, 2])
    workspace.set_minima([64, 48])
    workspace.add_child(left)
    workspace.add_child(center)

    status = StatusBar(WidgetConfig("status"))
    status.set_fields(
        [
            {"id": "view", "text": "theme parade", "width": "auto"},
            {
                "id": "themes",
                "text": "10 builtin themes · one composed scene",
                "width": "flex",
            },
            {
                "id": "engine",
                "text": "headless transaction",
                "width": "auto",
                "align": "right",
            },
        ]
    )

    root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
    root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
    root.add_child(title)
    root.add_child(workspace)
    root.add_child(status)
    return root, markup_view


def _span_part(style: Style) -> str | None:
    """Map one parsed markup span to a TextView style part."""
    if style.attrs & Attr.BOLD:
        return "swatch-bold"
    if style.attrs & Attr.ITALIC:
        return "swatch-italic"
    if style.fg is not None:
        return "swatch-accent"
    return None


def _apply_markup(view: TextView, tokens) -> None:
    """Project the markup swatch lines onto the view against `tokens`."""
    texts: list[str] = []
    decorations: list[TextLineDecoration] = []
    for markup in MARKUP_LINES:
        result = parse_markup(markup, tokens)
        offsets = tuple(
            cluster.byte_offset for cluster in grapheme_clusters(result.text)
        )
        spans: list[TextDecorationSpan] = []
        for span in result.spans:
            part = _span_part(span.style)
            if part is None:
                continue
            begin = bisect_left(offsets, span.start)
            end = bisect_left(offsets, span.end)
            if begin >= end:
                continue
            spans.append(TextDecorationSpan(begin, end, part))
        texts.append(result.text)
        if spans:
            decorations.append((len(texts) - 1, spans))

    view.set_text("\n".join(texts))
    applied: list[TextLineDecoration] = []
    for line_index, spans in decorations:
        line_id = view.buffer.line(line_index).id
        applied.append(TextLineDecoration(line_id, "swatch", tuple(spans)))
    if not view.set_line_decorations(applied):
        raise RuntimeError("theme parade markup decorations were rejected")


def _legend(theme) -> str:
    """One compact palette line derived from the compiled theme."""
    prefix = (
        f"palette: {theme.name} · {theme.version}"
        f" · glyphs: {theme.requested_glyph_set.value} · "
    )
    names = theme.tokens.names
    if not names:
        return prefix + "tokens: none (markup words render literally)"
    fields = []
    for name in names:
        style = theme.tokens.find(name)
        rendered = []
        if style.fg is not None:
            rendered.append(
                f"rgb({style.fg.red},{style.fg.green},{style.fg.blue})"
            )
        if style.bg is not None:
            rendered.append(
                f"bg:rgb({style.bg.red},{style.bg.green},{style.bg.blue})"
            )
        fields.append(f"{name}=" + " ".join(rendered))
    return prefix + " ".join(fields)


def _parade(
    application: Application,
    backend,
    pipeline: FramePipeline,
    engine,
    *,
    strict: bool,
) -> list[str]:
    """Render the scene once per builtin theme; return the output blocks."""
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            style_engine=engine,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix="avui://app/avui-theme-parade/view/main/widget/",
        )
    )
    root, markup_view = compose_scene()
    tree.mount_root(root)
    application.drain(4096)

    names = builtin_theme_names()
    blocks: list[str] = []
    capture = isinstance(backend, HeadlessBackend)
    for index, name in enumerate(names):
        theme = load_builtin_theme(name)
        if index:
            engine.apply_theme_change(theme)
        _apply_markup(markup_view, engine.tokens)
        application.drain(4096)
        if index:
            if isinstance(application.clock, VirtualClock):
                application.clock.advance(1000)
            else:
                backend.wait_for_event(60)
        frame = pipeline.render_frame()
        if frame is None or not frame.commit_succeeded:
            if strict:
                raise RuntimeError(
                    f"theme parade frame did not commit for {name!r}"
                )
        elif capture:
            blocks.append(backend.plain_text() + "\n" + _legend(theme))
    backend.shutdown()
    return blocks


def run_headless() -> None:
    clock = VirtualClock()
    application = Application("avui-theme-parade", clock)
    backend = HeadlessBackend(HeadlessConfig(Size(120, 30)))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    engine = StyleEngine(
        load_builtin_theme(builtin_theme_names()[0]), backend.capabilities
    )
    blocks = _parade(application, backend, pipeline, engine, strict=True)
    sys.stdout.write(HEADER + "\n\n" + "\n\n".join(blocks) + "\n")


def run_live() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("live=skipped reason=stdin-and-stdout-must-be-terminals")
        return
    from avui.backend import (
        AnsiVtBackend,
        AnsiVtConfig,
        make_posix_terminal_transport,
    )

    application = Application("avui-theme-parade")
    backend = AnsiVtBackend(
        make_posix_terminal_transport(),
        AnsiVtConfig(),
        clock=application.clock,
        seq_source=application.next_sequence,
    )
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    engine = StyleEngine(
        load_builtin_theme(builtin_theme_names()[0]), backend.capabilities
    )
    _parade(application, backend, pipeline, engine, strict=False)
    print("live: walked ten themed scenes with terminal color; clean exit")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render one scene under each of the ten builtin themes."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="render on the real terminal with ANSI color (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()
